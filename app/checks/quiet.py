"""No alert may fire during a normal run, a deploy and a rollback. The seat check must stay at 0."""

import subprocess
import time
import uuid

import psycopg
from cluster import Cluster, load_image
from prometheus import forward, prometheus
from traffic import Traffic

from tickets.orders import seat_mismatches

RUN_SECONDS = 60
# Longer than the longest wait before an alert fires, plus two scrapes.
SETTLE_SECONDS = 90

cluster = Cluster()


def compare_seat_checks(event: int, seconds: float) -> None:
    """Read the seat numbers as fast as possible, in one query and in two separate ones."""
    password = cluster.kubectl(
        "get", "secret", "tickets-db", "-o", "go-template={{.data.password | base64decode}}"
    )
    one = two = one_wrong = two_wrong = 0
    with (
        forward("pod/postgres-0", 15440, 5432, namespace="default"),
        psycopg.connect(
            f"postgresql://tickets:{password}@127.0.0.1:15440/tickets", autocommit=True
        ) as conn,
    ):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            one += 1
            one_wrong += bool(seat_mismatches(conn))
            two += 1
            reserved = conn.execute("SELECT reserved FROM events WHERE id = %s", (event,))
            reserved = reserved.fetchone()[0]
            active = conn.execute(
                "SELECT count(*) FROM orders WHERE event_id = %s AND status <> 'failed'", (event,)
            ).fetchone()[0]
            two_wrong += reserved != active
    print(f"   one query (used by the alert): {one} checks, {one_wrong} false mismatches")
    print(f"   two queries (for comparison):  {two} checks, {two_wrong} false mismatches")
    assert one_wrong == 0
    assert two_wrong > 0, "the load was too light to prove anything"


def report(traffic: Traffic) -> None:
    sent = traffic.first_try.total()
    failed = sent - traffic.first_try[201]
    lost = sent - traffic.final[200] - traffic.final[201]
    print(f"   orders sent {sent}, failed requests before any retry {failed}, lost orders {lost}")
    assert failed == lost == 0


with prometheus() as prom:
    assert not prom.firing(), f"already firing: {prom.firing()}"
    began = time.time()

    print(f"== {RUN_SECONDS} seconds with 20 users")
    event = cluster.new_event(1_000_000)
    with Traffic(event) as traffic:
        compare_seat_checks(event, RUN_SECONDS)
    report(traffic)

    print("== normal deploy, then rollback, under load")
    tag = f"quiet-{uuid.uuid4().hex[:8]}"
    subprocess.run(["docker", "tag", "tickets:local", f"tickets:{tag}"], check=True)
    load_image(tag)
    with Traffic(cluster.new_event(1_000_000)) as traffic:
        cluster.configure(f"image.tag={tag}")
        time.sleep(15)
        cluster.helm("rollback", "tickets", "--wait", "--wait-for-jobs", "--timeout", "3m")
        time.sleep(15)
    report(traffic)

    time.sleep(SETTLE_SECONDS)
    window = f"{int(time.time() - began)}s"
    samples = prom.number(f"sum(count_over_time(tickets_seat_check_mismatched_events[{window}]))")
    highest = prom.number(f"max(max_over_time(tickets_seat_check_mismatched_events[{window}]))")
    pending, firing = (prom.alerts_since(began, state) for state in ("pending", "firing"))
    print(f"== Prometheus over the whole {window}")
    print(f"   seat check scrapes {samples:.0f}, highest mismatch {highest:.0f}")
    print(f"   alerts that fired: {firing or 'none'}")
    print(f"   alerts that were pending for a moment: {pending or 'none'}")
    assert samples > 10
    assert highest == 0
    assert not firing
    cluster.check_seats()
print("PASS")
