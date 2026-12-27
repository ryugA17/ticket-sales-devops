"""Orders one worker replica finishes per second, for several concurrency settings."""

import json
import sys
import time

from cluster import Cluster

BACKLOG, SECONDS = 12_000, 10

cluster = Cluster()
FINISHED = (
    "SELECT extract(epoch FROM clock_timestamp()), count(*) FROM orders WHERE status = 'confirmed'"
)


def finished() -> tuple[float, int]:
    at, count = cluster.query(FINISHED)[0]
    return float(at), int(count)


normal = json.loads(cluster.helm("get", "values", "tickets", "--all", "-o", "json"))["worker"]
try:
    for concurrency in map(int, sys.argv[1:] or ["1", "8", "16"]):
        cluster.configure("worker.replicas=0")
        cluster.query(
            "TRUNCATE events, orders, payments CASCADE;"
            f"INSERT INTO events (name, capacity, reserved) VALUES ('rate', {BACKLOG}, {BACKLOG});"
            "INSERT INTO orders (event_id, user_id, idempotency_key)"
            " SELECT e.id, 'load', 'k' || n FROM events e,"
            f" generate_series(1, {BACKLOG}) n;"
            "ANALYZE"
        )
        cluster.configure("worker.replicas=1", f"worker.concurrency={concurrency}")
        start, before = finished()
        time.sleep(SECONDS)
        cpu = cluster.kubectl(
            "exec", "deploy/worker", "-c", "worker", "--", "cat", "/sys/fs/cgroup/cpu.stat"
        )
        end, after = finished()
        assert after < BACKLOG, "the backlog ran out, so the rate is too low"
        throttled = next(line for line in cpu.splitlines() if line.startswith("nr_throttled"))
        print(
            f"concurrency {concurrency:>2}: {(after - before) / (end - start):.0f} orders/s"
            f" over {end - start:.1f} s, slot limit {concurrency / 0.05:.0f}/s, {throttled}"
        )
finally:
    cluster.configure(
        f"worker.replicas={normal['replicas']}", f"worker.concurrency={normal['concurrency']}"
    )
cluster.check_seats()
