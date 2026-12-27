"""Change the cluster while 20 users buy tickets. No order may fail or wait out a claim."""

import asyncio
import contextlib
import random
import subprocess
import tempfile
import threading
import time
import uuid
from collections import Counter
from pathlib import Path

import httpx
from cluster import Cluster
from waiting import wait_until

cluster = Cluster()


class Traffic:
    """Users who retry once with the same key when a connection breaks or the API answers 5xx."""

    def __init__(self, event: int):
        self.event = event
        self.first_try, self.final = Counter(), Counter()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=lambda: asyncio.run(self._users()))

    def __enter__(self):
        self._thread.start()
        time.sleep(2)
        return self

    def __exit__(self, *_):
        time.sleep(2)
        self._stop.set()
        self._thread.join()

    async def _users(self):
        await asyncio.gather(*(self._user() for _ in range(20)))

    async def _user(self):
        async with httpx.AsyncClient(base_url=cluster.url, timeout=10) as client:
            while not self._stop.is_set():
                key = str(uuid.uuid4())
                result = await self._buy(client, key)
                self.first_try[result] += 1
                if not isinstance(result, int) or result >= 500:
                    result = await self._buy(client, key)
                self.final[result] += 1
                await asyncio.sleep(random.uniform(0.05, 0.15))

    async def _buy(self, client: httpx.AsyncClient, key: str) -> int | str:
        try:
            response = await client.post(
                "/orders",
                json={"event_id": self.event, "user_id": "load"},
                headers={"Idempotency-Key": key},
            )
            return response.status_code
        except httpx.HTTPError as error:
            return type(error).__name__


@contextlib.contextmanager
def during_traffic(name: str):
    print(f"== {name}")
    event = cluster.new_event(1_000_000)
    slowest = 0.0
    stop = threading.Event()

    def watch():
        nonlocal slowest
        while not stop.wait(0.5):
            age = cluster.query(
                "SELECT coalesce(extract(epoch FROM now() - min(created_at)), 0)"
                " FROM orders WHERE status = 'pending'"
            )[0][0]
            slowest = max(slowest, float(age))

    watcher = threading.Thread(target=watch)
    watcher.start()
    started = time.monotonic()
    try:
        with Traffic(event) as traffic:
            yield
            took = time.monotonic() - started - 2
        wait_until(lambda: orders_by_state(event).keys() == {("confirmed", "1")}, 10)
    finally:
        stop.set()
        watcher.join()
        print(f"   orders by (status, attempts): {orders_by_state(event)}")
    stored = sum(orders_by_state(event).values())
    print(f"   change took {took:.0f} s, first try {dict(traffic.first_try)}")
    print(f"   after one retry {dict(traffic.final)}, stored {stored}")
    print(f"   oldest pending order seen: {slowest:.2f} s")
    assert set(traffic.final) <= {200, 201}
    assert stored == traffic.final.total()
    assert slowest < 5
    cluster.check_seats()


def orders_by_state(event: int) -> dict[tuple[str, ...], int]:
    rows = cluster.query(
        f"SELECT status, attempts, count(*) FROM orders WHERE event_id = {event} GROUP BY 1, 2"
    )
    return {(status, attempts): int(count) for status, attempts, count in rows}


def schema_version() -> int:
    return int(cluster.query("SELECT max(version) FROM schema_migrations")[0][0])


def load_image(tag: str) -> None:
    subprocess.run(
        ["kind", "load", "docker-image", f"tickets:{tag}", "--name", "tickets"],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )  # fmt: skip


def next_release_image(tag: str) -> None:
    """The current image plus one backward compatible migration."""
    with tempfile.TemporaryDirectory() as folder:
        Path(folder, "0002_check.sql").write_text(
            "ALTER TABLE orders ADD COLUMN IF NOT EXISTS note text"
        )
        Path(folder, "Dockerfile").write_text(
            "FROM tickets:local\nCOPY --chmod=644 0002_check.sql"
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
with during_traffic("deploy with a migration, then helm rollback"):
    cluster.configure(f"image.tag=next-{run_id}")
    upgraded = schema_version()
    cluster.helm("rollback", "tickets", revision, "--wait", "--wait-for-jobs", "--timeout", "3m")
image = cluster.kubectl("get", "deploy/api", "-o", "jsonpath={..containers[0].image}")
jobs = cluster.kubectl("get", "jobs", "-o", "jsonpath={.items[*].status.succeeded}")
print(f"   schema before {before}, after deploy {upgraded}, after rollback {schema_version()}")
print(f"   running image after rollback: {image}, migration job succeeded: {jobs}")
assert upgraded == 2
assert schema_version() == 2
assert image == f"tickets:deploy-{run_id}"
assert jobs == "1"
print("PASS")
