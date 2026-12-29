"""Orders finished per second for several settings, each written as replicas x payments at once."""

import sys
import time

from cluster import Cluster
from fake_bot import fake_github

BACKLOG, SECONDS = 30_000, 10

cluster = Cluster()
FINISHED = (
    "SELECT extract(epoch FROM clock_timestamp()), count(*) FROM orders WHERE status = 'confirmed'"
)


def finished() -> tuple[float, int]:
    at, count = cluster.query(FINISHED)[0]
    return float(at), int(count)


with fake_github(cluster):  # stopped workers must not open a real issue
    normal = cluster.values("worker")
    try:
        for setting in sys.argv[1:] or ["1x16", "2x16", "3x16"]:
            replicas, concurrency = map(int, setting.split("x"))
            cluster.configure("worker.replicas=0", safe=False)
            cluster.empty_database()
            cluster.query(
                "INSERT INTO events (name, capacity, reserved)"
                f" VALUES ('rate', {BACKLOG}, {BACKLOG});"
                "INSERT INTO orders (event_id, user_id, idempotency_key)"
                " SELECT e.id, 'load', 'k' || n FROM events e,"
                f" generate_series(1, {BACKLOG}) n;"
                "ANALYZE"
            )
            # No test orders. They would delay the measurement.
            cluster.configure(
                f"worker.replicas={replicas}", f"worker.concurrency={concurrency}", safe=False
            )
            start, before = finished()
            time.sleep(SECONDS)
            cpu = cluster.kubectl(
                "exec", "deploy/worker", "-c", "worker", "--", "cat", "/sys/fs/cgroup/cpu.stat"
            )
            end, after = finished()
            assert after < BACKLOG, "the backlog ran out, so the rate is too low"
            throttled = next(line for line in cpu.splitlines() if line.startswith("nr_throttled"))
            print(
                f"{setting}: {(after - before) / (end - start):.0f} orders/s"
                f" over {end - start:.1f} s, slot limit {replicas * concurrency / 0.05:.0f}/s,"
                f" one pod {throttled}"
            )
    finally:
        cluster.configure(
            f"worker.replicas={normal['replicas']}",
            f"worker.concurrency={normal['concurrency']}",
            safe=False,
        )
cluster.check_seats()
