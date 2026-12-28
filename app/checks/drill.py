"""One incident drill: a fault, a real GitHub issue, and a repair with the runbook only.

uv run python -u checks/drill.py NAME          opens a real issue
uv run python -u checks/drill.py NAME --fake   a rehearsal with a fake GitHub

A script acts as the person on call. It waits for the issue, opens the runbook of its alert and
runs commands from there. It reacts at once, so the times do not include a person who thinks.
"""

import json
import os
import re
import sys
import time
import urllib.request
from collections.abc import Callable
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path

import faults
from cluster import Cluster
from fake_bot import clean_up_when_stopped, fake_github
from prometheus import prometheus
from stack import ROOT
from traffic import Traffic

DETECT_LIMIT, RECOVER_LIMIT = 5 * 60, 15 * 60
REHEARSAL = "--fake" in sys.argv
SLOW = 0.5  # seconds, the target for p95
CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
TOKEN = CONFIG / "ticket-sales" / "github-token"
# For each fault the users and the commands of the runbook, with the parts to fill in.
DRILLS = {
    "bad-release": (20, ["helm history tickets",
                         "helm rollback tickets <revision> --wait --wait-for-jobs"]),
    "connections": (200, ["helm history tickets",
                          "helm rollback tickets <revision> --wait --wait-for-jobs"]),
    "worker-stop": (20, ["kubectl get pods -l app.kubernetes.io/component=worker",
                         "kubectl scale deploy/worker --replicas=3"]),
    "node-lost": (20, ["kubectl get nodes", "docker start <node>",
                       "kubectl wait --for=condition=Ready nodes --all --timeout=180s",
                       "kubectl rollout restart deploy/api deploy/worker"]),
}  # fmt: skip

cluster = Cluster()


def clock(at: float) -> str:
    return datetime.fromtimestamp(at, UTC).strftime("%H:%M:%S")


def wait(what: str, condition: Callable[[], object], limit: float) -> float:
    deadline = time.monotonic() + limit
    while not condition():
        assert time.monotonic() < deadline, f"not in time: {what}"
        time.sleep(2)
    return time.time()


def github(method: str, path: str, content: dict | None = None):
    repository = cluster.values("incidentBot")["repository"]
    request = urllib.request.Request(
        f"https://api.github.com/repos/{repository}/issues{path}",
        method=method,
        data=json.dumps(content).encode() if content else None,
        headers={"Authorization": f"Bearer {TOKEN.read_text().strip()}"},
    )
    for attempt in range(10):  # one lost answer must not end the drill
        try:
            with urllib.request.urlopen(request, timeout=20) as reply:
                return json.load(reply)
        except OSError:
            if attempt == 9:
                raise
            time.sleep(3)


def real_incidents() -> list[dict]:
    found = github("GET", "?state=all&labels=incident&per_page=50")
    return [issue for issue in found if "pull_request" not in issue]


def fill_in(command: str) -> str:
    if "<revision>" in command:
        # What the runbook says: the last good one, so not the newest and not a TEST. In a
        # rehearsal the good release is a TEST, because the bot uses the fake GitHub in it.
        history = json.loads(cluster.helm("history", "tickets", "-o", "json"))[:-1]
        good = [
            r["revision"]
            for r in history
            if (REHEARSAL or "TEST" not in r["description"])
            and r["status"] in ("superseded", "deployed")
        ]
        command = command.replace("<revision>", str(good[-1]))
    if "<node>" in command:
        [lost] = [node for node in faults.app_nodes(cluster) if not faults.running(node)]
        command = command.replace("<node>", lost)
    return command


def repair(alert: str, commands: list[str]) -> list[tuple[float, str]]:
    runbook = (ROOT / "docs" / "runbooks" / f"{alert}.md").read_text()
    done = []
    for command in commands:
        assert f"`{command}`" in runbook, f"the runbook {alert} does not have: {command}"
        filled = fill_in(command)
        done.append((time.time(), filled))
        # The same command, but always for the local cluster.
        match filled.split():
            case ["kubectl", *args]:
                cluster.kubectl(*args)
            case ["helm", *args]:
                cluster.helm(*args)
            case ["docker", *args]:
                faults.docker(*args)
    return done


def drill(name: str, issues: Callable[[], list[dict]], real: bool) -> None:
    users, commands = DRILLS[name]
    old = {issue["number"] for issue in issues()}
    new = lambda: sorted(  # noqa: E731
        (i for i in issues() if i["number"] not in old), key=lambda i: i["number"]
    )
    timeline: list[tuple[float, str]] = []
    if name == "node-lost":
        faults.spread(cluster)
        both = set(faults.nodes_of(cluster, "api")) == set(faults.app_nodes(cluster))
        assert both, "the lost node may hold no API pod"
    event = cluster.new_event(10_000_000)
    with prometheus() as prom:
        assert not prom.firing(), f"already firing: {prom.firing()}"
        with Traffic(event, users) as traffic:
            time.sleep(20)
            began = time.time()
            timeline.append((began, f"The fault begins: {name}"))
            faults.start(cluster, name)
            opened = wait("an issue", new, limit=600)
            issue = new()[0]
            alert = re.search(r"\w+$", issue["title"])[0]
            timeline.append((opened, f"The issue opens: {issue['title']}"))
            if real:
                github("PATCH", f"/{issue['number']}", {"assignees": ["ryugA17"]})
                timeline.append((time.time(), "Acknowledged: the issue is assigned"))
            if name == "node-lost":
                for pod in faults.pods_of(cluster, "api"):
                    [ready] = [c for c in pod["status"]["conditions"] if c["type"] == "Ready"]
                    since = datetime.fromisoformat(ready["lastTransitionTime"]).timestamp()
                    if ready["status"] == "True" and since > began:
                        where = pod["spec"]["nodeName"]
                        timeline.append((since, f"A new API pod is ready on {where}"))
            timeline += [(at, f"Runs `{command}`") for at, command in repair(alert, commands)]
            timeline.append((time.time(), "The repair is done"))
            cleared = wait("no alert fires", lambda: not prom.firing(), limit=900)
            timeline.append((cleared, "No alert fires any more"))
            closed = wait(
                "every issue closes", lambda: all(i["state"] == "closed" for i in new()), limit=300
            )
            timeline.append((closed, "Every issue is closed"))
            time.sleep(15)
        fired = prom.alerts_since(began, "firing")
        oldest = prom.number(
            f"max(max_over_time(tickets_oldest_pending_order_seconds[{int(time.time() - began)}s]))"
        )
    during = [seen for seen in traffic.seen if seen[0] >= began]
    failed = [at for at, result, _ in during if result != 201]
    slow = [at for at, _, seconds in during if seconds > SLOW]
    hurt = sorted(failed + slow)
    if hurt:
        timeline += [(hurt[0], "The first failed or slow order"), (hurt[-1], "The last one")]
    recovered = max([cleared, *hurt[-1:]])
    before = [seen for seen in traffic.seen if seen[0] < began]
    given_up = sum(n for result, n in traffic.final.items() if result not in (200, 201))
    unpaid = f"SELECT count(*) FROM orders WHERE event_id = {event} AND status <> 'confirmed'"
    wait("every order is paid", lambda: cluster.query(unpaid) == [("0",)], limit=120)
    stored = cluster.query(f"SELECT idempotency_key FROM orders WHERE event_id = {event}")
    lost = traffic.accepted - {key for (key,) in stored}
    print(f"## {name}\n")
    for at, what in sorted(timeline):
        print(f"| {clock(at)} | {what} |")
    print(f"\nalerts that fired: {sorted(fired)}")
    print("issues:", [(i["title"], i.get("html_url", i["number"])) for i in new()])
    print(f"first tries: {len(during)}, failed {len(failed)}, slower than 500 ms {len(slow)}")
    print(
        f"results of first tries: {dict(traffic.first_try)}, no order after one retry: {given_up}"
    )
    print(f"accepted orders {len(traffic.accepted)}, of these lost: {len(lost)}")
    rate = sum(at < opened and result == 201 for at, result, _ in during) / (opened - began)
    print(
        f"orders/s before {len(before) / (began - before[0][0]):.0f}, during the fault {rate:.0f}"
    )
    print(f"oldest pending order: {oldest:.0f} s")
    cluster.check_seats()
    assert not lost
    detect, recover = opened - began, recovered - began
    for what, took, limit in (
        ("detect", detect, DETECT_LIMIT),
        ("recover", recover, RECOVER_LIMIT),
    ):
        print(f"time to {what}: {took:.0f} s, {'ok' if took <= limit else 'MISSED'} ({limit} s)")


def main() -> None:
    name = sys.argv[1] if len(sys.argv) > 1 else ""
    if name not in DRILLS:
        sys.exit(f"usage: make drill NAME={'|'.join(DRILLS)}")
    if not faults.is_normal(cluster):
        sys.exit("A fault is active. Run `make fault-clear` first.")
    clean_up_when_stopped()
    real = not REHEARSAL
    with nullcontext((None, "")) if real else fake_github(cluster) as (fake, _):
        try:
            drill(name, real_incidents if real
                  else (lambda: fake.issues), real)  # fmt: skip
        finally:
            faults.clear(cluster)
    print("PASS")


main()
