"""Kill the worker container while it takes several payments. Every order must still finish."""

import httpx
from stack import running
from waiting import wait_until

ORDERS, CONCURRENCY = 12, 8

with running(
    "kill",
    18002,
    15434,
    PAYMENT_SECONDS="1.5",
    CLAIM_SECONDS="4",
    WORKER_CONCURRENCY=str(CONCURRENCY),
) as stack:
    event = stack.new_event(ORDERS)
    for n in range(ORDERS):
        httpx.post(
            f"{stack.url}/orders",
            json={"event_id": event, "user_id": f"buyer-{n}"},
            headers={"Idempotency-Key": f"buyer-{n}"},
        ).raise_for_status()

    in_payment = (
        "SELECT o.id FROM orders o LEFT JOIN payments p ON p.order_id = o.id"
        " WHERE o.status = 'pending' AND o.attempts = 1 AND p.order_id IS NULL"
    )
    wait_until(lambda: len(stack.query(in_payment)) == CONCURRENCY, 10)
    stack.compose("kill", "--signal", "KILL", "worker")
    victims = {row[0] for row in stack.query(in_payment)}
    print(f"worker killed during {len(victims)} payments")

    stack.compose("up", "-d", "worker")
    print("worker started again")
    wait_until(
        lambda: stack.query("SELECT count(*) FROM orders WHERE status = 'pending'") == [(0,)], 40
    )

    orders = stack.query("SELECT id, status, attempts FROM orders")
    paid = stack.query("SELECT count(*) FROM payments WHERE result = 'paid'")[0][0]
    interrupted = {(status, attempts) for i, status, attempts in orders if i in victims}
    others = {(status, attempts) for i, status, attempts in orders if i not in victims}
    print(f"{len(victims)} interrupted orders ended as (status, attempts): {interrupted}")
    print(f"{ORDERS - len(victims)} other orders ended as (status, attempts): {others}")
    print(f"payments recorded: {paid} for {ORDERS} orders")
    stack.check_seats()

    assert interrupted == {("confirmed", 2)}
    assert others == {("confirmed", 1)}
    assert paid == ORDERS
print("PASS")
