"""Point the incident bot at a fake GitHub, so faults made on purpose open no real issue."""

import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager

from cluster import Cluster
from prometheus import Prometheus, prometheus
from stack import ROOT

sys.path.append(str(ROOT / "app" / "tests"))
from fake_github import FakeGitHub

TOKEN = "not-a-real-token"
STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
FORGET = """
import sys, time
from pathlib import Path
from tickets.incidents import Store
file = Path('/data', sys.argv[1].replace('/', '_') + '.db')
Store(file).checked_until(time.time())
if sys.argv[2:]:
    with Store(file)._transaction() as db:
        db.execute("DELETE FROM incidents WHERE issue IS NULL")
"""


def refuse_outside_check() -> None:
    command = ["systemctl", "--user", "is-active", "--quiet", "ticket-sales-outside-check"]
    if subprocess.run(command, check=False).returncode == 0:
        sys.exit("The outside check would open a real issue. Run `make outside-check-stop` first.")


@contextmanager
def fake_github(cluster: Cluster) -> Iterator[tuple[FakeGitHub, str]]:
    """The fake GitHub and the name of the repository in it."""
    clean_up_when_stopped()
    normal = cluster.values("incidentBot")
    if normal["repository"].startswith("check/"):
        sys.exit("An earlier check left the bot on a fake GitHub. Run `make up` first.")
    each = "{{range .IPAM.Config}}{{println .Gateway}}{{end}}"
    gateways = subprocess.run(
        ["docker", "network", "inspect", "kind", "-f", each],
        check=True, text=True, stdout=subprocess.PIPE,
    ).stdout.split()  # fmt: skip
    address = next(gateway for gateway in gateways if "." in gateway)
    repository = f"check/{time.time():.0f}"
    github = FakeGitHub(address, TOKEN, repository)
    cluster.kubectl("delete", "secret", "fake-github", "--ignore-not-found")
    cluster.kubectl("create", "secret", "generic", "fake-github", f"--from-literal=token={TOKEN}")
    try:
        cluster.configure(
            f"incidentBot.githubApi={github.url}",
            f"incidentBot.repository={repository}",
            "incidentBot.tokenSecret=fake-github",
            note="TEST, never roll back to this: the incident bot uses a fake GitHub",
            safe=False,  # the bot is not part of the shop, and a fault may still be there
        )
        _wait_until_quiet("GitHubTokenRejected")  # the fake GitHub ends it
        yield github, repository
    finally:
        finish_cleanup()
        try:
            _wait_until_quiet()
        finally:
            # If this fails, the bot stays on the fake GitHub. Otherwise it would find the faults
            # in the history and report them for real.
            forget_faults(cluster, normal["repository"])
            settings = [f"incidentBot.{key}={value}" for key, value in normal.items()]
            cluster.configure(*settings, safe=False)
            cluster.kubectl("delete", "secret", "fake-github")
            github.close()


def forget_faults(cluster: Cluster, repository: str, *also_saved: str) -> None:
    cluster.kubectl("scale", "deploy/incident-bot", "--replicas=1")
    cluster.kubectl("rollout", "status", "deploy/incident-bot", "--timeout=120s")
    cluster.kubectl(
        "exec", "deploy/incident-bot", "--", "python", "-c", FORGET, repository, *also_saved
    )


def clean_up_when_stopped() -> None:
    """Ctrl+C, a closed terminal and a `kill` all run the `finally` blocks, and only once."""
    for name in STOP_SIGNALS:
        signal.signal(name, _stop)


def _stop(*_: object) -> None:
    finish_cleanup()
    sys.exit("stopped")


def finish_cleanup() -> None:
    """From here on, a signal must not stop the cleanup halfway."""
    for name in STOP_SIGNALS:
        signal.signal(name, signal.SIG_IGN)


def _wait_until_quiet(alert: str = "") -> None:
    """Wait until this alert no longer fires, or until no alert fires or is about to."""
    with prometheus() as prom:
        deadline = time.monotonic() + 300
        while active := prom.firing() & {alert} if alert else active_alerts(prom):
            assert time.monotonic() < deadline, f"still active: {active}"
            time.sleep(2)


def active_alerts(prom: Prometheus) -> set[str]:
    names = {metric["alertname"] for metric, _ in prom.query("ALERTS")}
    # Without the heartbeat, Prometheus has not evaluated its rules yet.
    return names - {"AlwaysFiring"} if "AlwaysFiring" in names else {"no heartbeat"}


if __name__ == "__main__":
    # `make up` runs this after the first install, and after a check that could not clean up.
    _wait_until_quiet()
    forget_faults(Cluster(), "ryugA17/ticket-sales-devops", "saved")
