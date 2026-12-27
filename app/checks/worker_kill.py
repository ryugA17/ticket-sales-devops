"""Kill the worker container while it is taking a payment. Every order must still finish."""

import httpx
from stack import running
from waiting import wait_until

ORDERS = 5

with running("kill", 18002, 55434, PAYMENT_SECONDS="1.5", CLAIM_SECONDS="4") as stack:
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
    wait_until(lambda: stack.query(in_payment), 10)
    stack.compose("kill", "--signal", "KILL", "worker")
    victims = stack.query(in_payment)
    print(f"worker killed during payment of {len(victims)} order: {victims[0][0]}")
    victim = victims[0][0]

    stack.compose("up", "-d", "worker")
    print("worker started again")
    wait_until(
        lambda: stack.query("SELECT count(*) FROM orders WHERE status = 'pending'") == [(0,)], 40
    )

    orders = stack.query("SELECT id, status, attempts FROM orders ORDER BY created_at")
    paid = stack.query("SELECT count(*) FROM payments WHERE result = 'paid'")[0][0]
    for order_id, status, attempts in orders:
        note = "  <- killed during this payment" if order_id == victim else ""
        print(f"{order_id} {status} attempts={attempts}{note}")
    print(f"payments recorded: {paid} for {ORDERS} orders")
    stack.check_seats()

    assert [(s, a) for i, s, a in orders if i == victim] == [("confirmed", 2)]
    assert all((s, a) == ("confirmed", 1) for i, s, a in orders if i != victim)
    assert paid == ORDERS
print("PASS")
