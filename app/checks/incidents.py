"""Real faults become GitHub issues, also when GitHub, the bot or Prometheus stops.

uv run python -u checks/incidents.py           every case, with a fake GitHub on this machine
uv run python -u checks/incidents.py --prometheus  the cases where Prometheus stops
uv run python -u checks/incidents.py --github  two incidents in the real repository
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from cluster import Cluster
from fake_bot import TOKEN, fake_github, refuse_outside_check
from fake_github import FakeGitHub
from prometheus import Prometheus, prometheus
from traffic import Traffic

from tickets.incidents import cluster_heartbeat

LIMIT = 420
TARGET_SECONDS = 60  # from alert to issue
CONFIG = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
TOKEN_FILE = CONFIG / "ticket-sales" / "github-token"

cluster = Cluster()


def wait(what: str, condition: Callable[[], object], limit: float = LIMIT) -> float:
    """The time when the condition became true."""
    deadline = time.monotonic() + limit
    while not condition():
        assert time.monotonic() < deadline, f"not in time: {what}"
        time.sleep(1)
    return time.time()


def scale(workload: str, replicas: int) -> None:
    cluster.kubectl("scale", workload, f"--replicas={replicas}")
    if replicas:
        cluster.kubectl("rollout", "status", workload, "--timeout=120s")


def real_issues() -> list[dict]:
    repository = cluster.values("incidentBot")["repository"]
    request = urllib.request.Request(
        f"https://api.github.com/repos/{repository}/issues?state=all&per_page=30",
        headers={"Authorization": f"Bearer {TOKEN_FILE.read_text().strip()}"},
    )
    with urllib.request.urlopen(request, timeout=20) as reply:
        return json.load(reply)


class Issues:
    """The issues that did not exist when the check began."""

    def __init__(self, read: Callable[[], list[dict]]):
        self._read = read
        self._old = {issue["number"] for issue in read()}

    def about(self, alert: str) -> list[dict]:
        return [i for i in self._read() if i["number"] not in self._old and alert in i["title"]]

    def wait_for(self, alert: str, count: int, state: str) -> float:
        """Wait until there are this many issues and the newest has this state."""

        def there() -> bool:
            found = sorted(self.about(alert), key=lambda issue: issue["number"])
            return len(found) == count and found[-1]["state"] == state

        return wait(f"{count} issues for {alert}, the last {state}", there)


class WrongSeatCount:
    """A fault that fires within seconds and needs no buyers."""

    def __init__(self, prom: Prometheus):
        self._prom = prom
        self._event = cluster.new_event(100)

    def change(self, by: int) -> None:
        cluster.query(f"UPDATE events SET reserved = reserved + {by} WHERE id = {self._event}")

    @contextmanager
    def happening(self) -> Iterator[float]:
        """Give the time of the fault once its alert fires. Repair it at the end in any case."""
        began = time.time()
        self.change(1)
        try:
            wait("SeatCountMismatch", lambda: "SeatCountMismatch" in self._prom.firing())
            yield began
        finally:
            self.change(-1)
        wait("SeatCountMismatch clears", lambda: "SeatCountMismatch" not in self._prom.firing())


def normal_incident(prom: Prometheus, issues: Issues) -> None:
    print("== workers stop")
    with Traffic(cluster.new_event(1_000_000)):
        time.sleep(3)
        began = time.time()
        try:
            scale("deploy/worker", 0)
            alert = wait("OrderBacklog", lambda: "OrderBacklog" in prom.firing())
            opened = issues.wait_for("OrderBacklog", 1, "open")
        finally:
            repaired = time.time()
            scale("deploy/worker", 3)
        closed = issues.wait_for("OrderBacklog", 1, "closed")
    print(
        f"   fault to alert {alert - began:.0f} s, fault to issue {opened - began:.0f} s,"
        f" alert to issue {opened - alert:.0f} s, repair to closed issue {closed - repaired:.0f} s"
    )
    assert opened - alert < TARGET_SECONDS


def github_down(prom: Prometheus, issues: Issues, github: FakeGitHub, fault: WrongSeatCount):
    print("== GitHub is down for a whole incident")
    github.fail_with = 503
    try:
        with fault.happening():
            before = len(github.requests)
            wait("the bot tries GitHub", lambda: len(github.requests) > before + 1)
        time.sleep(90)  # until the bot knows that the alert has cleared
        assert not issues.about("SeatCountMismatch")
    finally:
        github.fail_with = None
    back = time.time()
    done = issues.wait_for("SeatCountMismatch", 1, "closed")
    print(f"   the issue was opened and closed {done - back:.0f} s after GitHub came back")


def bot_down(prom: Prometheus, issues: Issues, fault: WrongSeatCount) -> None:
    print("== the bot is down when an alert fires, and the alert lasts longer")
    scale("deploy/incident-bot", 0)
    with fault.happening() as began:
        time.sleep(60)
        scale("deploy/incident-bot", 1)
        back = time.time()
        opened = issues.wait_for("SeatCountMismatch", 2, "open")
    print(f"   fault to issue {opened - began:.0f} s, {opened - back:.0f} s after the bot was back")
    issues.wait_for("SeatCountMismatch", 2, "closed")

    print("== the bot is down for a whole incident")
    scale("deploy/incident-bot", 0)
    with fault.happening():
        pass
    # Longer than Alertmanager retries before it looks at the alert again.
    time.sleep(90)
    scale("deploy/incident-bot", 1)
    back = time.time()
    done = issues.wait_for("SeatCountMismatch", 3, "closed")
    print(f"   the closed issue was there {done - back:.0f} s after the bot was back")


@contextmanager
def repeating_alert(prom: Prometheus, issues: Issues) -> Iterator[None]:
    """A crashing pod during all other cases. Alertmanager repeats its alert every 10 minutes."""
    image = cluster.kubectl("get", "deploy/api", "-o", "jsonpath={..containers[0].image}")
    cluster.kubectl("create", "deployment", "crash-test", f"--image={image}", "--", "false")
    try:
        yield
        print("== an alert that is repeated")

        def notifications() -> int:
            found = issues.about("PodCrashLooping")
            assert len(found) == 1, f"{len(found)} issues"
            return int(re.search(r"Notifications \| (\d+)", found[0]["body"])[1])

        wait("a repeated notification", lambda: notifications() > 1, limit=900)
        print(f"   one issue after {notifications()} notifications")
    finally:
        cluster.kubectl("delete", "deployment", "crash-test")
    issues.wait_for("PodCrashLooping", 1, "closed")


@contextmanager
def outside_check(**env: str) -> Iterator[None]:
    def beating() -> bool:
        try:
            return cluster_heartbeat() > 0
        except subprocess.CalledProcessError:
            return False

    wait("the first heartbeat after the bot started", beating)
    with tempfile.TemporaryDirectory() as folder, Path(folder, "log").open("w+") as log:
        process = subprocess.Popen(
            ["tickets", "outside-check"],
            env=os.environ | {"DATA_DIR": folder} | env,
            stderr=log,
        )
        try:
            # A check that never gets a heartbeat would report an incident as well.
            time.sleep(200)
            assert not Path(folder, "log").read_text(), "the check has a problem without a fault"
            yield
        except AssertionError:
            print(Path(folder, "log").read_text())
            raise
        finally:
            process.terminate()
            process.wait(timeout=30)


def prometheus_replicas(count: int) -> None:
    cluster.kubectl(
        "patch", "-n", "monitoring", "prometheus/monitoring-kube-prometheus-prometheus",
        "--type=merge", "-p", json.dumps({"spec": {"replicas": count}}),
    )  # fmt: skip


def prometheus_stops(issues: Issues) -> None:
    print("== Prometheus stops")
    began = time.time()
    try:
        prometheus_replicas(0)
        opened = issues.wait_for("MonitoringDown", 1, "open")
    finally:
        prometheus_replicas(1)
        repaired = time.time()
    closed = issues.wait_for("MonitoringDown", 1, "closed")
    print(
        f"   fault to issue {opened - began:.0f} s, repair to closed issue"
        f" {closed - repaired:.0f} s"
    )


def prometheus_stops_during_an_incident(issues: Issues) -> None:
    """Alertmanager then reports after about 4 minutes that the alert is over. It is not."""
    print("== Prometheus stops while an alert fires")
    with prometheus() as prom:
        fault = WrongSeatCount(prom)
    began = time.time()
    fault.change(1)
    try:
        opened = issues.wait_for("SeatCountMismatch", 1, "open")
        try:
            prometheus_replicas(0)
            time.sleep(330)
        finally:
            prometheus_replicas(1)
            cluster.kubectl("rollout", "status", "-n", "monitoring",
                            "statefulset/prometheus-monitoring-kube-prometheus-prometheus",
                            "--timeout=180s")  # fmt: skip
        time.sleep(150)
        found = issues.about("SeatCountMismatch")
        assert [issue["state"] for issue in found] == ["open"], found
    finally:
        fault.change(-1)
    repaired = time.time()
    closed = issues.wait_for("SeatCountMismatch", 1, "closed")
    print(
        f"   fault to issue {opened - began:.0f} s, one issue that stayed open,"
        f" repair to closed issue {closed - repaired:.0f} s"
    )


def with_the_real_github() -> None:
    issues = Issues(real_issues)
    repository = cluster.values("incidentBot")["repository"]
    with prometheus() as prom:
        assert not prom.firing(), f"already firing: {prom.firing()}"
        normal_incident(prom, issues)
    with outside_check(GITHUB_REPOSITORY=repository, GITHUB_TOKEN_FILE=str(TOKEN_FILE)):
        prometheus_stops(issues)
    for alert in ("OrderBacklog", "MonitoringDown"):
        print(f"   {issues.about(alert)[0]['html_url']}")


def with_a_fake_github() -> None:
    with fake_github(cluster) as (github, repository):
        issues = Issues(lambda: github.issues)
        if "--prometheus" not in sys.argv:
            with prometheus() as prom:
                assert not prom.firing(), f"already firing: {prom.firing()}"
                fault = WrongSeatCount(prom)
                with repeating_alert(prom, issues):
                    normal_incident(prom, issues)
                    github_down(prom, issues, github, fault)
                    bot_down(prom, issues, fault)
        else:
            prometheus_stops_during_an_incident(issues)
        with tempfile.NamedTemporaryFile("w") as file:
            file.write(TOKEN)
            file.flush()
            with outside_check(
                GITHUB_API=github.url, GITHUB_REPOSITORY=repository, GITHUB_TOKEN_FILE=file.name
            ):
                prometheus_stops(issues)
    print("issues:", sorted(i["title"] for i in github.issues))
    # Workers, the crashing pod, three seat faults and Prometheus. The stopped workers also raise
    # MonitoringDataMissing, which belongs to the same incident and must not open another issue.
    assert len(github.issues) == (2 if "--prometheus" in sys.argv else 6)
    assert all(issue["state"] == "closed" for issue in github.issues)


refuse_outside_check()
if "--github" in sys.argv:
    with_the_real_github()
else:
    with_a_fake_github()
cluster.check_seats()
print("PASS")
