"""Latency of POST /orders for 20 users, 3 runs, on Compose or with --cluster on kind."""

import asyncio
import random
import statistics
import sys
import threading
import time
import uuid
from collections import Counter

import httpx
from cluster import Cluster
from stack import running

USERS, RUNS, WARMUP, SECONDS = 20, 3, 3, 15


async def user(url: str, event: int, start: float, times: list[float], codes: Counter) -> None:
    async with httpx.AsyncClient(base_url=url, timeout=10) as client:
        while (now := time.perf_counter()) < start + WARMUP + SECONDS:
            response = await client.post(
                "/orders",
                json={"event_id": event, "user_id": "load"},
                headers={"Idempotency-Key": str(uuid.uuid4())},
            )
            codes[response.status_code] += 1
            if now > start + WARMUP:
                times.append((time.perf_counter() - now) * 1000)
            await asyncio.sleep(random.uniform(0.05, 0.15))


async def run(url: str, event: int) -> tuple[list[float], Counter]:
    times, codes, start = [], Counter(), time.perf_counter()
    await asyncio.gather(*(user(url, event, start, times, codes) for _ in range(USERS)))
    return times, codes


def watch(stack, stop: threading.Event, samples: list[tuple[int, float, int]]) -> None:
    while not stop.wait(1):
        row = stack.query(
            "SELECT count(*), coalesce(extract(epoch FROM now() - min(created_at)), 0),"
            " (SELECT count(*) FROM pg_stat_activity WHERE client_addr IS NOT NULL)"
            " FROM orders WHERE status = 'pending'"
        )[0]
        samples.append((int(row[0]), float(row[1]), int(row[2])))


def measure(stack, limit_ms: float) -> None:
    results = []
    for number in range(1, RUNS + 1):
        event = stack.new_event(1_000_000)
        samples, stop = [], threading.Event()
        watcher = threading.Thread(target=watch, args=(stack, stop, samples))
        watcher.start()
        cpu = time.process_time()
        times, codes = asyncio.run(run(stack.url, event))
        cpu = (time.process_time() - cpu) / (WARMUP + SECONDS)
        stop.set()
        watcher.join()
        stored = int(stack.query(f"SELECT count(*) FROM orders WHERE event_id = {event}")[0][0])
        cuts = statistics.quantiles(times, n=100)
        results.append(cuts[94])
        backlog, oldest, connections = (max(column) for column in zip(*samples, strict=True))
        print(
            f"run {number}: p50 {cuts[49]:.1f} ms, p95 {cuts[94]:.1f} ms, p99 {cuts[98]:.1f} ms,"
            f" {len(times) / SECONDS:.0f} orders/s offered, replies {dict(codes)},"
            f" stored {stored}\n"
            f"       most pending {backlog}, oldest pending {oldest:.2f} s,"
            f" most database connections {connections}, load script CPU {cpu:.0%} of one core"
        )
        assert codes == {201: stored}
    stack.check_seats()
    p95 = statistics.median(results)
    print(f"median p95 {p95:.1f} ms, range {min(results):.1f} to {max(results):.1f} ms")
    assert p95 <= limit_ms, f"limit is {limit_ms} ms"


if "--cluster" in sys.argv:
    cluster = Cluster()
    for replicas in (1, 2):
        print(f"== kind, {replicas} API replica{'s' if replicas > 1 else ''}")
        cluster.configure(f"api.replicas={replicas}")
        # One replica is compared with PR1: 20.5 ms plus the larger of 25% and 15 ms.
        measure(cluster, 35.5 if replicas == 1 else 500)
else:
    with running("baseline", 18003, 15435) as stack:
        measure(stack, 500)
print("PASS")
