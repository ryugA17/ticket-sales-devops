"""200 buyers press buy at the same moment for 100 tickets."""

import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import httpx
from stack import running
from waiting import wait_until

BUYERS, TICKETS = 200, 100

with running("buyers", 18001, 15433) as stack:
    event = stack.new_event(TICKETS)
    barrier = threading.Barrier(BUYERS)

    def buy(n: int) -> int:
        with httpx.Client(base_url=stack.url, timeout=30) as client:
            client.get("/healthz")
            barrier.wait()
            return client.post(
                "/orders",
                json={"event_id": event, "user_id": f"buyer-{n}"},
                headers={"Idempotency-Key": f"buyer-{n}"},
            ).status_code

    with ThreadPoolExecutor(BUYERS) as pool:
        codes = Counter(pool.map(buy, range(BUYERS)))
    failed = codes.total() - codes[201] - codes[409]
    print(f"replies: {codes[201]} orders, {codes[409]} sold out, {failed} failed (no retries)")

    wait_until(
        lambda: stack.query("SELECT count(*) FROM orders WHERE status = 'pending'") == [(0,)], 40
    )
    rows = stack.query("SELECT status, count(*) FROM orders GROUP BY status")
    reserved = stack.query("SELECT reserved FROM events WHERE id = %s", event)[0][0]
    print(f"database: {dict(rows)}, reserved {reserved} of {TICKETS}")
    stack.check_seats()

    assert codes == {201: TICKETS, 409: BUYERS - TICKETS}
    assert rows == [("confirmed", TICKETS)]
    assert reserved == TICKETS
print("PASS")
