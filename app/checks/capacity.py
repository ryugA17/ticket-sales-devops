"""Raise the number of users until a service target is missed, and show what is busy then.

uv run python -u checks/capacity.py hot 500 1000 2000
uv run python -u checks/capacity.py many 3000 4000@300
"""

import argparse
import csv
import json
import os
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import psycopg
from cluster import Cluster
from fake_bot import fake_github
from prometheus import Prometheus, forward, prometheus
from watching import watching

P95_MS, FAILED_SHARE, PENDING_SECONDS = 500, 0.005, 30
FREE_MEMORY_MB = 2048
RAMP_SECONDS = 20
LOCUST_PROCESSES = 8
PORTS = (lambda low, high: high - low + 1)(
    *map(int, Path("/proc/sys/net/ipv4/ip_local_port_range").read_text().split())
)
# Enough seats for hours at any rate this laptop can reach.
CAPACITY = 10_000_000
ORDERS = "POST /orders accepted"
SOLD_OUT = "POST /orders sold out"

cluster = Cluster()

WAITS = """
SELECT coalesce(wait_event_type || ':' || wait_event, 'running'), count(*)
FROM pg_stat_activity
WHERE state <> 'idle' AND backend_type = 'client backend' AND pid <> pg_backend_pid()
GROUP BY 1
"""
PENDING = """
SELECT count(*), coalesce(extract(epoch FROM now() - min(created_at)), 0),
  (SELECT count(*) FROM pg_stat_activity WHERE backend_type = 'client backend')
FROM orders WHERE status = 'pending'
"""


@dataclass
class Sample:
    free_mb: int
    locust_cpu: dict[int, float]
    waits: Counter[str]
    pending: int
    oldest: float
    connections: int
    ports: int


def free_mb() -> int:
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemAvailable"):
            return int(line.split()[1]) // 1024
    raise RuntimeError("no MemAvailable")


def swapped_mb() -> float:
    """Memory moved to and from the swap area since the laptop started."""
    lines = Path("/proc/vmstat").read_text().splitlines()
    pages = sum(int(line.split()[1]) for line in lines if line.startswith(("pswpin ", "pswpout ")))
    return pages * os.sysconf("SC_PAGE_SIZE") / 2**20


def laptop_cpu() -> tuple[int, int]:
    """Busy and total CPU ticks of the whole laptop."""
    ticks = list(map(int, Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))
    return sum(ticks) - ticks[3] - ticks[4], sum(ticks)


def ports_in_use() -> int:
    """Local ports held by connections to the busiest address, closed ones included."""
    out = subprocess.run(["ss", "-Htan"], check=True, text=True, stdout=subprocess.PIPE).stdout
    peers = Counter(line.split()[4] for line in out.splitlines() if not line.startswith("LISTEN"))
    return peers.most_common(1)[0][1]


def cpu_seconds(group: int) -> dict[int, float]:
    """CPU time of each process in a process group."""
    found = {}
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            fields = stat.read_text().rpartition(")")[2].split()
        except OSError:
            continue
        if int(fields[2]) == group:
            ticks = int(fields[11]) + int(fields[12])
            found[int(stat.parent.name)] = ticks / os.sysconf("SC_CLK_TCK")
    return found


def read_counts(folder: Path) -> list[Counter[str]]:
    """One counter for each Locust process that bought tickets."""
    counts = [json.loads(file.read_text()) for file in folder.glob("totals.*[0-9]")]
    return [Counter(count) for count in counts if count]


def pod_cpu(prom: Prometheus, seconds: int) -> dict[str, float]:
    """Cores used by each app pod, averaged over the last seconds."""
    query = (
        'sum by (pod) (rate(container_cpu_usage_seconds_total{namespace="default",'
        f'container!=""}}[{seconds}s]))'
    )
    return {m["pod"]: v for m, v in prom.query(query)}


def step(
    prom: Prometheus,
    conn: psycopg.Connection,
    events: list[int],
    users: int,
    seconds: int,
    sell_out: bool = False,
) -> list[str]:
    """Run one load and return the targets it missed."""
    with tempfile.TemporaryDirectory() as folder:
        out = Path(folder)
        command = [
            "locust", "-f", str(Path(__file__).with_name("locustfile.py")), "--headless",
            "--host", cluster.url, "-u", str(users), "-r", str(users / RAMP_SECONDS),
            "--run-time", f"{RAMP_SECONDS + seconds}s", "--stop-timeout", "15",
            "--processes", str(LOCUST_PROCESSES), "--reset-stats", "--csv", str(out / "run"),
            "--only-summary", "--exit-code-on-error", "0",
        ]  # fmt: skip
        env = os.environ | {
            "EVENTS": ",".join(map(str, events)),
            "TOTALS": str(out / "totals.x"),
            "PYTHONWARNINGS": "ignore",
        }
        before = conn.execute("SELECT count(*) FROM orders").fetchone()[0]
        began = time.time()
        with (out / "log").open("w") as log:
            locust = subprocess.Popen(
                command, env=env, stdout=log, stderr=log, start_new_session=True
            )
        last = (time.monotonic(), cpu_seconds(locust.pid))

        def read() -> Sample:
            nonlocal last
            now, cpu = time.monotonic(), cpu_seconds(locust.pid)
            share = {p: (s - last[1].get(p, s)) / (now - last[0]) for p, s in cpu.items()}
            last = (now, cpu)
            free = free_mb()
            if free < FREE_MEMORY_MB:
                locust.terminate()
                raise MemoryError(f"only {free} MB of memory is free")
            waits = Counter(dict(conn.execute(WAITS).fetchall()))
            pending, oldest, connections = conn.execute(PENDING).fetchone()
            return Sample(free, share, waits, pending, float(oldest), connections, ports_in_use())

        try:
            time.sleep(RAMP_SECONDS)
            busy, total = laptop_cpu()
            swapped = swapped_mb()
            with watching(read, every=1) as samples:
                time.sleep(seconds - 3)
            busy, total = (
                after - before for after, before in zip(laptop_cpu(), (busy, total), strict=True)
            )
            swapped = swapped_mb() - swapped
            window = min(seconds - 5, 120)
            pods = pod_cpu(prom, window)
            server_p95 = prom.number(
                "histogram_quantile(0.95, sum by (le) (rate(http_request_duration_seconds_bucket"
                f'{{job="api",method="POST",route="/orders",status="201"}}[{window}s])))'
            )
            seat_check = prom.number("max(tickets_seat_check_duration_seconds)")
            locust.wait(timeout=90)
        finally:
            if locust.poll() is None:
                locust.terminate()
                locust.wait()
        assert locust.returncode == 0, (out / "log").read_text()[-3000:]
        with (out / "run_stats.csv").open() as file:
            stats = {r["Name"]: r for r in csv.DictReader(file) if r["Request Count"] != "0"}
        # The processes write their counts while they exit. A missing file would hide lost orders.
        deadline = time.monotonic() + 30
        while len(counts := read_counts(out)) < LOCUST_PROCESSES:
            assert time.monotonic() < deadline, f"counts from only {len(counts)} Locust processes"
            time.sleep(0.5)
        totals = sum(counts, Counter())

    everything = stats["Aggregated"]
    # There is no row when every seat was sold before the measurement began.
    accepted = stats.get(ORDERS, {"50%": 0, "95%": 0, "99%": 0, "Requests/s": 0})
    requests, failed = int(everything["Request Count"]), int(everything["Failure Count"])
    p50, p95, p99 = (float(accepted[key]) for key in ("50%", "95%", "99%"))
    stored = conn.execute("SELECT count(*) FROM orders").fetchone()[0] - before
    lost = max(0, totals["accepted"] - stored) + totals["accepted but not found"]
    oldest = max(s.oldest for s in samples)
    busiest = max(sum(s.locust_cpu[p] for s in samples[1:] if p in s.locust_cpu) / len(samples[1:])
                  for p in samples[-1].locust_cpu)  # fmt: skip
    all_locust = sum(sum(s.locust_cpu.values()) for s in samples[1:]) / len(samples[1:])
    ports = max(s.ports for s in samples)
    waits = sum((s.waits for s in samples), Counter())
    average = ", ".join(f"{name} {n / len(samples):.1f}" for name, n in waits.most_common(5))

    missed = []
    if p95 >= P95_MS:
        missed.append("p95")
    if failed > requests * FAILED_SHARE:
        missed.append("errors")
    if oldest >= PENDING_SECONDS:
        missed.append("pending orders")
    if ORDERS not in stats and not totals["sold out"]:
        missed.append("no order was accepted")
    print(
        f"{users} users for {seconds} s: {'MISSED ' + ', '.join(missed) if missed else 'pass'}"
        f"  p50 {p50:.0f}, p95 {p95:.0f}, p99 {p99:.0f} ms"
        f" (p95 inside the API {(server_p95 or 0) * 1000:.0f} ms),"
        f" {float(accepted['Requests/s']):.0f} orders/s, {float(everything['Requests/s']):.0f}"
        " requests/s\n"
        f"   failed requests {failed} of {requests} (no retries), whole run:"
        f" orders sent {totals['sent']}, accepted {totals['accepted']},"
        f" sold out (409) {totals['sold out']}, lost {lost}\n"
        f"   most pending {max(s.pending for s in samples)}, oldest pending {oldest:.1f} s,"
        f" most connections {max(s.connections for s in samples)},"
        f" seat check {(seat_check or 0) * 1000:.0f} ms, {stored} new orders\n"
        f"   cores used: {', '.join(f'{pod} {v:.2f}' for pod, v in sorted(pods.items()))}\n"
        f"   database sessions busy or waiting, average: {average}\n"
        f"   Locust: busiest process {busiest:.0%} of one core, all {all_locust:.1f} cores\n"
        f"   laptop: {busy / total:.0%} of all CPU time busy, "
        f"least free memory {min(s.free_mb for s in samples)} MB, swapped {swapped:.0f} MB,"
        f" most ports in use {ports} of {PORTS}"
    )
    time.sleep(16)
    alerts = prom.alerts_since(began, "firing")
    print(f"   alerts that fired: {alerts or 'none'}")
    if sold_out := stats.get(SOLD_OUT):
        print(
            f"   sold out replies (409): p50 {sold_out['50%']}, p95 {sold_out['95%']},"
            f" p99 {sold_out['99%']} ms, {float(sold_out['Requests/s']):.0f} replies/s"
        )
    assert not lost, "orders were lost"
    assert sell_out or not totals["sold out"], "an event sold out, so this step proves nothing"
    assert busiest < 0.8, "Locust itself was too busy, so this step proves nothing"
    assert ports < PORTS * 0.8, "the laptop ran short of ports, so this step proves nothing"
    return missed


@contextmanager
def load_test(
    count: int, seats: int = CAPACITY
) -> Iterator[tuple[Prometheus, psycopg.Connection, list[int]]]:
    """An empty database with this many events. Checks the seats afterwards."""
    password = cluster.kubectl(
        "get", "secret", "tickets-db", "-o", "go-template={{.data.password | base64decode}}"
    )
    with (
        fake_github(cluster),  # an overload here must not open a real issue
        prometheus() as prom,
        forward("pod/postgres-0", 15440, 5432, namespace="default"),
        psycopg.connect(
            f"postgresql://tickets:{password}@127.0.0.1:15440/tickets", autocommit=True
        ) as conn,
    ):
        # First, because bad data left by an earlier run may be what keeps an alert active.
        cluster.empty_database()
        # An earlier run may still show in the alerts, because they look back a few minutes.
        deadline = time.monotonic() + 1800
        while alerts := prom.query('ALERTS{severity!="none"}'):
            assert time.monotonic() < deadline, f"alerts that do not clear: {alerts}"
            time.sleep(5)
        ids = conn.execute(
            "INSERT INTO events (name, capacity) SELECT 'load ' || n, %s"
            " FROM generate_series(1, %s) n RETURNING id",
            (seats, count),
        ).fetchall()
        yield prom, conn, [row[0] for row in ids]
        cluster.check_seats()


def account_for_seats(conn: psycopg.Connection) -> None:
    """Where every seat went, once all payments are done."""
    while conn.execute("SELECT count(*) FROM orders WHERE status = 'pending'").fetchone()[0]:
        time.sleep(1)
    capacity, reserved = conn.execute("SELECT sum(capacity), sum(reserved) FROM events").fetchone()
    orders = Counter(dict(conn.execute("SELECT status, count(*) FROM orders GROUP BY 1")))
    payments = Counter(dict(conn.execute("SELECT result, count(*) FROM payments GROUP BY 1")))
    print(
        f"== seats {capacity}, reserved {reserved}, orders: confirmed {orders['confirmed']},"
        f" pending {orders['pending']}, failed {orders['failed']}\n"
        f"   payments: paid {payments['paid']}, declined {payments['declined']},"
        f" cancelled {payments['cancelled']}\n"
        f"   seats sold again after a failed payment: {max(0, orders.total() - capacity)}"
    )
    assert orders["confirmed"] == reserved <= capacity
    assert orders["failed"] == payments["declined"] + payments["cancelled"]


@contextmanager
def payments_failing(share: float) -> Iterator[None]:
    if not share:
        yield
        return
    cluster.configure(f"worker.paymentFailRate={share}")
    try:
        yield
    finally:
        cluster.configure("worker.paymentFailRate=0", safe=False)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("events", choices=["hot", "many"])
    parser.add_argument("steps", nargs="+", help="users, or users@seconds. The default is 60")
    parser.add_argument("--keep-going", action="store_true", help="go on after a missed target")
    parser.add_argument("--seats", type=int, help="seats for each event, to test selling out")
    parser.add_argument("--failing", type=float, default=0, help="share of payments declined")
    args = parser.parse_args()
    count = 1 if args.events == "hot" else 100
    best = None
    with (
        payments_failing(args.failing),
        load_test(count, args.seats or CAPACITY) as (prom, conn, ids),
    ):
        print(f"== {'one hot event' if count == 1 else '100 events'}")
        for users, seconds in (map(int, f"{each}@60".split("@")[:2]) for each in args.steps):
            if not step(prom, conn, ids, users, seconds, sell_out=bool(args.seats)):
                best = users
            elif not args.keep_going:
                break
        print(f"== highest load that passed: {best} users")
        if args.seats:
            account_for_seats(conn)
    sys.exit(best is None)


if __name__ == "__main__":
    main()
