"""How long an order holds its event's row, and what it does in that time.

Postgres logs every statement of a small sample of transactions. The row is locked when the
seat UPDATE ends, and free again when COMMIT ends. When both arrive in one message, Postgres
logs one time for both. It includes the wait for the row, so the row is held for less than that.

    uv run --group load python -u checks/lock_time.py 3000 4000
"""

import re
import statistics
import subprocess
import sys
import tempfile
from collections import defaultdict
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from capacity import cluster, load_test, step
from cluster import CONTEXT

SAMPLED = 0.02
LINE = re.compile(r"^(\d+\.\d+) (\d+) LOG: +duration: ([\d.]+) ms +(\w+)[^:]*: (.*)")


@contextmanager
def sampled_transactions() -> Iterator[None]:
    cluster.query(
        f"ALTER SYSTEM SET log_transaction_sample_rate = {SAMPLED};"
        "ALTER SYSTEM SET log_line_prefix = '%n %p ';"
        "SELECT pg_reload_conf()"
    )
    try:
        yield
    finally:
        cluster.query(
            "ALTER SYSTEM RESET log_transaction_sample_rate;"
            "ALTER SYSTEM RESET log_line_prefix;"
            "SELECT pg_reload_conf()"
        )


@contextmanager
def following_the_log() -> Iterator[Callable[[], str]]:
    """Read along, because Kubernetes rotates the log every 10 MB."""
    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder, "log")
        with file.open("w") as out:
            reader = subprocess.Popen(
                ["kubectl", "--context", CONTEXT, "logs", "-f", "--tail=0", "postgres-0"],
                stdout=out,
            )
            try:
                yield file.read_text
            finally:
                reader.terminate()
                reader.wait()


def report(log: str) -> None:
    """Times in ms. The log has a clock of 1 ms and durations of 1 microsecond."""
    sessions = defaultdict(dict)
    waits, idle, commits, held, together = [], [], [], [], []
    for line in log.splitlines():
        if not (found := LINE.match(line)):
            continue
        at, pid, ms, kind, sql = found.groups()
        end, ms, session = float(at) * 1000, float(ms), sessions[pid]
        if sql.startswith("BEGIN"):
            session.clear()
        elif sql.startswith("COMMIT") and kind in ("execute", "statement") and "update" in session:
            held.append(end - session["update"])
            commits.append(ms)
            idle.append(max(0, held[-1] - ms))
            session.clear()
        elif not sql.startswith("UPDATE events SET reserved = reserved + 1"):
            pass
        elif "COMMIT" in sql:
            together.append(ms)
        elif kind == "execute":
            session["update"] = end
            waits.append(ms)
    print(f"   sampled orders: {len(held) + len(together)}, times in ms")
    for name, values in (
        ("seat UPDATE, waiting for the row included", waits),
        ("row held, from the end of UPDATE to the end of COMMIT", held),
        ("  of that, Postgres waits for the API to send COMMIT", idle),
        ("  of that, COMMIT writes to disk", commits),
        ("wait for the row, seat UPDATE and COMMIT in one message", together),
    ):
        if not values:
            continue
        cuts = statistics.quantiles(values, n=100)
        print(
            f"   {name:<56} mean {statistics.mean(values):6.2f}, p50 {cuts[49]:6.2f},"
            f" p95 {cuts[94]:6.2f}"
        )
    if held:
        print(f"   so one row allows at most {1000 / statistics.mean(held):.0f} orders/s")


if __name__ == "__main__":
    with load_test(1) as (prom, conn, events), sampled_transactions():
        print("== one hot event")
        for users in map(int, sys.argv[1:]):
            step(prom, conn, events, 1000, 30)  # lets the API pods start
            with following_the_log() as read_log:
                step(prom, conn, events, users, 60)
                report(read_log())
