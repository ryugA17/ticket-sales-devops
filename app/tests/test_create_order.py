from concurrent.futures import ThreadPoolExecutor

import pytest
from conftest import wait_until


def reserved(db, event_id):
    return db.execute("SELECT reserved FROM events WHERE id = %s", (event_id,)).fetchone()[0]


def order_count(db):
    return db.execute("SELECT count(*) FROM orders").fetchone()[0]


def requests_waiting_on_locks(db):
    return db.execute(
        "SELECT count(*) FROM pg_stat_activity"
        " WHERE datname = current_database() AND wait_event_type = 'Lock'"
    ).fetchone()[0]


def test_buying_a_ticket_reserves_one_seat(buy, client, new_event):
    event = new_event(capacity=2)

    response = buy(event, "k1")

    assert response.status_code == 201
    order = response.json()
    assert (order["event_id"], order["user_id"], order["status"]) == (event, "ana", "pending")
    assert client.get(f"/orders/{order['id']}").json() == order
    assert client.get(f"/events/{event}").json() == {
        "id": event,
        "name": "show",
        "capacity": 2,
        "reserved": 1,
    }


def test_sold_out_event_returns_409_and_keeps_no_order(buy, db, new_event):
    event = new_event(capacity=1)
    assert buy(event, "k1").status_code == 201

    assert buy(event, "k2").status_code == 409
    assert order_count(db) == 1


def test_retry_after_sell_out_returns_the_original_order(buy, db, new_event):
    event = new_event(capacity=1)
    first = buy(event, "k1")
    assert buy(event, "k2").status_code == 409

    retry = buy(event, "k1")

    assert retry.status_code == 200
    assert retry.json() == first.json()
    assert reserved(db, event) == 1


@pytest.mark.parametrize(
    ("capacity", "statuses", "orders"), [(5, [200, 201], 1), (0, [409, 409], 0)]
)
def test_two_simultaneous_requests_with_one_key(
    buy, connect, db, new_event, capacity, statuses, orders
):
    event = new_event(capacity=capacity)
    blocker = connect()
    with ThreadPoolExecutor(2) as pool:
        with blocker.transaction():
            blocker.execute("SELECT 1 FROM events WHERE id = %s FOR UPDATE", (event,))
            calls = [pool.submit(buy, event, "same") for _ in range(2)]
            wait_until(lambda: requests_waiting_on_locks(db) == 2)
        responses = [call.result(timeout=10) for call in calls]

    assert sorted(r.status_code for r in responses) == statuses
    assert order_count(db) == reserved(db, event) == orders
    if orders:
        assert responses[0].json() == responses[1].json()


def test_parallel_buyers_never_oversell(buy, db, new_event):
    event = new_event(capacity=10)
    with ThreadPoolExecutor(30) as pool:
        codes = list(pool.map(lambda n: buy(event, f"k{n}").status_code, range(30)))

    assert (codes.count(201), codes.count(409)) == (10, 20)
    assert reserved(db, event) == 10


@pytest.mark.parametrize("change", ["event", "user"])
def test_reusing_a_key_for_a_different_order_is_rejected(buy, db, new_event, change):
    event, other = new_event(capacity=5), new_event(capacity=5)
    buy(event, "k1", user="ana")

    response = buy(other, "k1") if change == "event" else buy(event, "k1", user="ben")

    assert response.status_code == 422
    assert order_count(db) == 1


def test_unknown_event_and_order_return_404(buy, client, db):
    assert buy(999, "k1").status_code == 404
    assert client.get("/events/999").status_code == 404
    assert client.get("/orders/00000000-0000-0000-0000-000000000000").status_code == 404


def test_missing_key_is_rejected(client, new_event):
    response = client.post("/orders", json={"event_id": new_event(1), "user_id": "ana"})
    assert response.status_code == 422
