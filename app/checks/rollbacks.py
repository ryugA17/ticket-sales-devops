"""Roll back 5 times while users buy tickets, with retries off. Lists every failed request."""

import asyncio
import random
import sys
import threading
import time
import uuid
from collections import Counter

import httpx
from cluster import Cluster

ROLLBACKS = 5
# "kept" users reuse one connection. "fresh" users open a new connection for each order.
USERS = {"kept": 20, "fresh": 10}

cluster = Cluster()
stop = threading.Event()
sent: Counter[str] = Counter()
failures: list[tuple[float, str, bool, str]] = []
rollback = 0


async def user(kind: str, event: int) -> None:
    client = httpx.AsyncClient(base_url=cluster.url, timeout=10)
    while not stop.is_set():
        opened = False

        async def trace(name: str, _info: dict) -> None:
            nonlocal opened
            opened = opened or name == "connection.connect_tcp.started"

        if kind == "fresh":
            await client.aclose()
            client = httpx.AsyncClient(base_url=cluster.url, timeout=10)
        started = time.time()
        sent[kind] += 1
        try:
            response = await client.post(
                "/orders",
                json={"event_id": event, "user_id": "load"},
                headers={"Idempotency-Key": str(uuid.uuid4())},
                extensions={"trace": trace},
            )
            problem = "" if response.status_code == 201 else f"HTTP {response.status_code}"
        except httpx.HTTPError as error:
            problem = type(error).__name__
        if problem:
            failures.append((started, kind, opened, f"rollback {rollback}: {problem}"))
        await asyncio.sleep(random.uniform(0.05, 0.15))
    await client.aclose()


async def users(event: int) -> None:
    await asyncio.gather(*(user(kind, event) for kind, n in USERS.items() for _ in range(n)))


# Two releases that differ only in one harmless setting, so each rollback restarts every pod.
normal = [f"{part}.poolSize={cluster.values(part)['poolSize']}" for part in ("api", "worker")]
cluster.configure("api.poolSize=4", "worker.poolSize=2")
cluster.configure(*normal)
event = cluster.new_event(1_000_000)
load = threading.Thread(target=lambda: asyncio.run(users(event)))
load.start()
time.sleep(2)
try:
    for rollback in range(1, ROLLBACKS + 1):  # noqa: B007
        cluster.helm("rollback", "tickets", "--wait", "--wait-for-jobs", "--timeout", "3m")
        # Old pods are still shutting down when Helm returns, so keep the load on them.
        time.sleep(8)
finally:
    stop.set()
    load.join()
    # An odd number of rollbacks ends on the smaller pools.
    cluster.configure(*normal, safe=False)

print(f"{ROLLBACKS} rollbacks, requests sent {dict(sent)}, retries off")
print(f"failed requests: {len(failures)}")
for started, kind, opened, problem in failures:
    clock = time.strftime("%H:%M:%S", time.gmtime(started)) + f"{started % 1:.3f}"[1:]
    print(f"  {clock} {kind} user, {'new' if opened else 'reused'} connection, {problem}")
stored = int(cluster.query(f"SELECT count(*) FROM orders WHERE event_id = {event}")[0][0])
print(f"orders stored {stored}, replies 201 {sent.total() - len(failures)}")
cluster.check_seats()
cluster.check_monitoring_pods()
sys.exit(bool(failures))
