"""Orders that a deploy places to test itself. If they fail, Helm rolls the release back.

They take the same way as the orders of buyers, through the API and a worker. They belong to an
event that is not for sale, which the metrics and the seat check leave out.
"""

import json
import time
import urllib.error
import urllib.request
import uuid

import psycopg

from tickets.orders import TEST_EVENT, test_order_key

# Each order opens a new connection, so several API pods get one.
ORDERS = 5


def place_test_orders(database_url: str, api_url: str, seconds: float) -> None:
    deadline = time.monotonic() + seconds
    with psycopg.connect(database_url, autocommit=True, connect_timeout=3) as conn:
        _remove_orders(conn)
        conn.execute(
            "INSERT INTO events (id, name, capacity) OVERRIDING SYSTEM VALUE"
            " VALUES (%s, 'test orders of deploys', 1000000) ON CONFLICT DO NOTHING",
            (TEST_EVENT,),
        )
        try:
            key = test_order_key(database_url)
            orders = [_place_order(api_url, key) for _ in range(ORDERS)]
            # Real orders may be waiting. A deploy that ends a backlog must not fail because of it.
            conn.execute(
                "UPDATE orders SET created_at = 'epoch' WHERE event_id = %s", (TEST_EVENT,)
            )
            for order in orders:
                while (status := _call(f"{api_url}/orders/{order}")["status"]) == "pending":
                    if time.monotonic() > deadline:
                        raise TimeoutError(f"order {order} was not paid in {seconds:.0f} seconds")
                    time.sleep(0.2)
                if status != "confirmed":
                    raise RuntimeError(f"order {order} is {status}")
            reserved = conn.execute(
                "SELECT reserved FROM events WHERE id = %s", (TEST_EVENT,)
            ).fetchone()[0]
            if reserved != ORDERS:
                raise RuntimeError(f"{ORDERS} orders took {reserved} seats")
        finally:
            _remove_orders(conn)


def _place_order(api_url: str, key: str) -> str:
    body = json.dumps({"event_id": TEST_EVENT, "user_id": "deploy"}).encode()
    headers = {
        "Content-Type": "application/json",
        "Idempotency-Key": f"deploy-{uuid.uuid4()}",
        "Test-Order": key,
    }
    return _call(urllib.request.Request(f"{api_url}/orders", body, headers))["id"]  # noqa: S310


def _call(request: str | urllib.request.Request) -> dict:
    """No retry. A release that fails some orders must not pass."""
    try:
        with urllib.request.urlopen(request, timeout=5) as reply:  # noqa: S310
            return json.load(reply)
    except urllib.error.HTTPError as error:
        raise RuntimeError(f"the API answered {error.code}") from None


def _remove_orders(conn: psycopg.Connection) -> None:
    with conn.transaction():
        # The lock keeps a worker from adding a payment in between.
        conn.execute("SELECT FROM orders WHERE event_id = %s FOR UPDATE", (TEST_EVENT,))
        conn.execute(
            "DELETE FROM payments USING orders WHERE order_id = orders.id AND event_id = %s",
            (TEST_EVENT,),
        )
        conn.execute("DELETE FROM orders WHERE event_id = %s", (TEST_EVENT,))
        conn.execute("UPDATE events SET reserved = 0 WHERE id = %s", (TEST_EVENT,))
