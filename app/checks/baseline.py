"""Latency of POST /orders for 20 users, 3 runs. Fails if the median p95 is above 500 ms."""

import asyncio
import random
import statistics
import time
import uuid
from collections import Counter

import httpx
from stack import running

USERS, RUNS, WARMUP, SECONDS, LIMIT_MS = 20, 3, 3, 15, 500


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


with running("baseline", 18003, 55435) as stack:
    results = []
    for number in range(1, RUNS + 1):
        event = stack.new_event(1_000_000)
        cpu = time.process_time()
        times, codes = asyncio.run(run(stack.url, event))
        cpu = (time.process_time() - cpu) / (WARMUP + SECONDS)
        stored = stack.query("SELECT count(*) FROM orders WHERE event_id = %s", event)[0][0]
        cuts = statistics.quantiles(times, n=100)
        results.append(cuts[94])
        print(
            f"run {number}: p50 {cuts[49]:.1f} ms, p95 {cuts[94]:.1f} ms, p99 {cuts[98]:.1f} ms,"
            f" {len(times) / SECONDS:.0f} orders/s, {len(times)} samples, replies {dict(codes)},"
            f" stored {stored}, load script CPU {cpu:.0%} of one core"
        )
        assert codes == {201: stored}
    stack.check_seats()
    p95 = statistics.median(results)
    print(f"median p95 {p95:.1f} ms, range {min(results):.1f} to {max(results):.1f} ms")
    assert p95 < LIMIT_MS
print("PASS")
