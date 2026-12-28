"""Real faults become GitHub issues, also when GitHub, the bot or Prometheus stops.

uv run python -u checks/incidents.py           every case, with a fake GitHub on this machine
uv run python -u checks/incidents.py --prometheus  only the last case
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
from prometheus import Prometheus, prometheus
from stack import ROOT
from traffic import Traffic

sys.path.append(str(ROOT / "app" / "tests"))
from fake_github import FakeGitHub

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

    def _change(self, by: int) -> None:
        cluster.query(f"UPDATE events SET reserved = reserved + {by} WHERE id = {self._event}")

    def start(self) -> tuple[float, float]:
        began = time.time()
        self._change(1)
        return began, wait("SeatCountMismatch", lambda: "SeatCountMismatch" in self._prom.firing())

    def repair(self) -> None:
        self._change(-1)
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
        fault.start()
        before = len(github.requests)
        wait("the bot tries GitHub", lambda: len(github.requests) > before + 1)
        fault.repair()
        time.sleep(75)  # Alertmanager reports the end after up to a minute
        assert not issues.about("SeatCountMismatch")
    finally:
        github.fail_with = None
    back = time.time()
    done = issues.wait_for("SeatCountMismatch", 1, "closed")
    print(f"   the issue was opened and closed {done - back:.0f} s after GitHub came back")


def bot_down(prom: Prometheus, issues: Issues, fault: WrongSeatCount) -> None:
    print("== the bot is down when an alert fires, and the alert lasts longer")
    scale("deploy/incident-bot", 0)
    began, _ = fault.start()
    time.sleep(60)
    scale("deploy/incident-bot", 1)
    back = time.time()
    opened = issues.wait_for("SeatCountMismatch", 2, "open")
    print(f"   fault to issue {opened - began:.0f} s, {opened - back:.0f} s after the bot was back")
    fault.repair()
    issues.wait_for("SeatCountMismatch", 2, "closed")

    print("== the bot is down for a whole incident")
    scale("deploy/incident-bot", 0)
    fault.start()
    fault.repair()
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


def prometheus_stops(issues: Issues) -> None:
    print("== Prometheus stops")

    def replicas(count: int) -> None:
        cluster.kubectl(
            "patch", "-n", "monitoring", "prometheus/monitoring-kube-prometheus-prometheus",
            "--type=merge", "-p", json.dumps({"spec": {"replicas": count}}),
        )  # fmt: skip

    began = time.time()
    try:
        replicas(0)
        opened = issues.wait_for("MonitoringDown", 1, "open")
    finally:
        replicas(1)
        repaired = time.time()
    closed = issues.wait_for("MonitoringDown", 1, "closed")
    print(
        f"   fault to issue {opened - began:.0f} s, repair to closed issue"
        f" {closed - repaired:.0f} s"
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


def forget_the_faults(repository: str) -> None:
    """Otherwise the bot would find them in the history and report them to the real GitHub."""
    code = (
        "import sys, time; from pathlib import Path; from tickets.incidents import Store;"
        " Store(Path('/data', sys.argv[1].replace('/', '_') + '.db')).checked_until(time.time())"
    )
    scale("deploy/incident-bot", 1)
    cluster.kubectl("exec", "deploy/incident-bot", "--", "python", "-c", code, repository)


def with_a_fake_github() -> None:
    each = "{{range .IPAM.Config}}{{println .Gateway}}{{end}}"
    gateways = subprocess.run(
        ["docker", "network", "inspect", "kind", "-f", each],
        check=True, text=True, stdout=subprocess.PIPE,
    ).stdout.split()  # fmt: skip
    address = next(gateway for gateway in gateways if "." in gateway)
    repository, token = f"check/{time.time():.0f}", "not-a-real-token"
    github = FakeGitHub(address, token, repository)
    issues = Issues(lambda: github.issues)
    normal = cluster.values("incidentBot")
    cluster.kubectl("create", "secret", "generic", "fake-github", f"--from-literal=token={token}")
    try:
        cluster.configure(
            f"incidentBot.githubApi={github.url}",
            f"incidentBot.repository={repository}",
            "incidentBot.tokenSecret=fake-github",
        )
        if "--prometheus" not in sys.argv:
            with prometheus() as prom:
                assert not prom.firing(), f"already firing: {prom.firing()}"
                fault = WrongSeatCount(prom)
                with repeating_alert(prom, issues):
                    normal_incident(prom, issues)
                    github_down(prom, issues, github, fault)
                    bot_down(prom, issues, fault)
        with tempfile.NamedTemporaryFile("w") as file:
            file.write(token)
            file.flush()
            with outside_check(
                GITHUB_API=github.url, GITHUB_REPOSITORY=repository, GITHUB_TOKEN_FILE=file.name
            ):
                prometheus_stops(issues)
    finally:
        forget_the_faults(normal["repository"])
        cluster.configure(*(f"incidentBot.{key}={value}" for key, value in normal.items()))
        cluster.kubectl("delete", "secret", "fake-github")
        github.close()
    print("issues:", sorted(i["title"] for i in github.issues))
    # Workers, the crashing pod, three seat faults and Prometheus. The stopped workers also raise
    # MonitoringDataMissing, which belongs to the same incident and must not open another issue.
    assert len(github.issues) == (1 if "--prometheus" in sys.argv else 6)
    assert all(issue["state"] == "closed" for issue in github.issues)


if "--github" in sys.argv:
    with_the_real_github()
else:
    with_a_fake_github()
cluster.check_seats()
print("PASS")
