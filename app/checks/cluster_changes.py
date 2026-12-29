"""Change the cluster while 20 users buy tickets. No order may fail or wait out a claim."""

import contextlib
import json
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

from cluster import Cluster, load_image
from traffic import Traffic
from waiting import wait_until
from watching import watching

cluster = Cluster()


@contextlib.contextmanager
def during_traffic(name: str):
    print(f"== {name}")
    event = cluster.new_event(1_000_000)
    started = time.monotonic()
    with watching(oldest_pending, every=0.5) as ages:
        with Traffic(event) as traffic:
            yield
            took = time.monotonic() - started - 2
        try:
            wait_until(lambda: orders_by_state(event).keys() == {("confirmed", "1")}, 10)
        except TimeoutError:
            print(f"   orders by (status, attempts): {orders_by_state(event)}")
            raise
    stored = sum(orders_by_state(event).values())
    sent = traffic.first_try.total()
    accepted = traffic.final[200] + traffic.final[201]
    failed = {k: n for k, n in traffic.first_try.items() if k != 201}
    print(f"   change took {took:.0f} s, orders sent {sent}")
    print(f"   failed requests before any retry: {sum(failed.values())} {failed or ''}")
    print(f"   lost orders after one retry: {sent - accepted}")
    print(f"   accepted {accepted}, stored {stored}, all confirmed on the first claim")
    print(f"   oldest pending order seen: {max(ages):.2f} s")
    assert not failed
    assert accepted == stored == sent
    assert max(ages) < 5
    cluster.check_seats()


def oldest_pending() -> float:
    return float(
        cluster.query(
            "SELECT coalesce(extract(epoch FROM now() - min(created_at)), 0)"
            " FROM orders WHERE status = 'pending' AND event_id <> 0"  # not the test orders
        )[0][0]
    )


def orders_by_state(event: int) -> dict[tuple[str, ...], int]:
    rows = cluster.query(
        f"SELECT status, attempts, count(*) FROM orders WHERE event_id = {event} GROUP BY 1, 2"
    )
    return {(status, attempts): int(count) for status, attempts, count in rows}


def schema_version() -> int:
    return int(cluster.query("SELECT max(version) FROM schema_migrations")[0][0])


def next_release_image(tag: str) -> None:
    """The current image plus one backward compatible migration."""
    with tempfile.TemporaryDirectory() as folder:
        Path(folder, "9001_check.sql").write_text("ALTER TABLE orders ADD COLUMN check_note text")
        Path(folder, "Dockerfile").write_text(
            "FROM tickets:local\nCOPY --chmod=644 9001_check.sql"
            " /app/.venv/lib/python3.14/site-packages/tickets/migrations/\n"
        )
        subprocess.run(["docker", "build", "-q", "-t", f"tickets:{tag}", folder], check=True,
                       stdout=subprocess.DEVNULL)  # fmt: skip
    load_image(tag)


run_id = uuid.uuid4().hex[:8]

with during_traffic("delete one API pod"):
    pod = cluster.kubectl(
        "get", "pods", "-l", "app.kubernetes.io/component=api", "-o", "name"
    ).split()[0]
    cluster.kubectl("delete", pod)
    cluster.kubectl("rollout", "status", "deploy/api", "--timeout=90s")

subprocess.run(["docker", "tag", "tickets:local", f"tickets:deploy-{run_id}"], check=True)
load_image(f"deploy-{run_id}")
with during_traffic("normal deploy of API and workers"):
    cluster.configure(f"image.tag=deploy-{run_id}")

before = schema_version()
revision = cluster.helm("history", "tickets", "--max", "1", "-o", "json").split('"revision":')[1]
revision = revision.split(",")[0].strip()
next_release_image(f"next-{run_id}")
try:
    with during_traffic("deploy with a migration, then helm rollback"):
        cluster.configure(f"image.tag=next-{run_id}")
        upgraded = schema_version()
        cluster.helm(
            "rollback", "tickets", revision, "--wait", "--wait-for-jobs", "--timeout", "3m"
        )
    after = schema_version()
finally:
    # A real rollback keeps the migration. This one is only a test, so take it out again.
    cluster.query(
        "ALTER TABLE orders DROP COLUMN IF EXISTS check_note;"
        "DELETE FROM schema_migrations WHERE version = 9001"
    )
image = cluster.kubectl("get", "deploy/api", "-o", "jsonpath={..containers[0].image}")
jobs = cluster.kubectl("get", "jobs", "-o", "jsonpath={.items[*].status.succeeded}")
print(f"   schema before {before}, after deploy {upgraded}, after rollback {after}")
print(f"   running image after rollback: {image}, migration job succeeded: {jobs}")
assert before < 9001 == upgraded == after
assert image == f"tickets:deploy-{run_id}"
assert jobs == "1"


def newest_release() -> dict:
    return json.loads(cluster.helm("history", "tickets", "--max", "1", "-o", "json"))[0]


def ready_workers() -> set[str]:
    pods = json.loads(
        cluster.kubectl("get", "pods", "-l", "app.kubernetes.io/component=worker", "-o", "json")
    )["items"]
    return {
        pod["metadata"]["name"]
        for pod in pods
        if any(c["type"] == "Ready" and c["status"] == "True" for c in pod["status"]["conditions"])
    }


print("== deploy a worker that crashes on startup")
wanted = int(cluster.kubectl("get", "deploy/worker", "-o", "jsonpath={.spec.replicas}"))
wait_until(lambda: len(ready_workers()) == wanted, 60)
healthy = ready_workers()
good = str(newest_release()["revision"])
try:
    cluster.configure("worker.concurrency=0", timeout="20s")  # longer would raise an alert
    raise AssertionError("Helm reported success for a broken worker")
except subprocess.CalledProcessError:
    print("   Helm reported the failure")
finally:
    still, newest = ready_workers(), newest_release()
    if newest["status"] != "deployed" or not cluster.values("worker")["concurrency"]:
        cluster.helm("rollback", "tickets", good, "--wait", "--wait-for-jobs", "--timeout", "3m")
print(f"   healthy workers before {len(healthy)}, the same ones after it {len(still & healthy)}")
print(f"   newest release: {newest['status']}, {newest['description']}")
assert still == healthy
# Helm rolled back by itself. On a slow machine 20 seconds may be too short for it to finish.
assert newest["revision"] == int(good) + 2, newest
assert newest_release()["status"] == "deployed" and cluster.values("worker")["concurrency"]
print("PASS")
