"""Point the incident bot at a fake GitHub, so faults made on purpose open no real issue."""

import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager

from cluster import Cluster
from prometheus import prometheus
from stack import ROOT

sys.path.append(str(ROOT / "app" / "tests"))
from fake_github import FakeGitHub

TOKEN = "not-a-real-token"
FORGET = """
import sys, time
from pathlib import Path
from tickets.incidents import Store
Store(Path('/data', sys.argv[1].replace('/', '_') + '.db')).checked_until(time.time())
"""


def refuse_outside_check() -> None:
    command = ["systemctl", "--user", "is-active", "--quiet", "ticket-sales-outside-check"]
    if subprocess.run(command, check=False).returncode == 0:
        sys.exit("The outside check would open a real issue. Run `make outside-check-stop` first.")


@contextmanager
def fake_github(cluster: Cluster) -> Iterator[tuple[FakeGitHub, str]]:
    """The fake GitHub and the name of the repository in it."""
    normal = cluster.values("incidentBot")
    if normal["repository"].startswith("check/"):
        sys.exit(
            "An earlier check left the bot on a fake GitHub. Run this first, so that its faults do"
            " not become real issues:\n  uv run python checks/fake_bot.py && make -C .. up"
        )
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
        )
        yield github, repository
    finally:
        try:
            _wait_until_quiet()
        finally:
            # If this fails, the bot stays on the fake GitHub. Otherwise it would find the faults
            # in the history and report them for real.
            forget_faults(cluster, normal["repository"])
            cluster.configure(*(f"incidentBot.{key}={value}" for key, value in normal.items()))
            cluster.kubectl("delete", "secret", "fake-github")
            github.close()


def forget_faults(cluster: Cluster, repository: str) -> None:
    cluster.kubectl("scale", "deploy/incident-bot", "--replicas=1")
    cluster.kubectl("rollout", "status", "deploy/incident-bot", "--timeout=120s")
    cluster.kubectl("exec", "deploy/incident-bot", "--", "python", "-c", FORGET, repository)


def _wait_until_quiet() -> None:
    with prometheus() as prom:
        deadline = time.monotonic() + 300
        while firing := prom.firing():
            assert time.monotonic() < deadline, f"still firing: {firing}"
            time.sleep(2)


if __name__ == "__main__":
    # After a check that could not clean up. Then `make up` gives the bot its normal settings.
    forget_faults(Cluster(), "ryugA17/ticket-sales-devops")
