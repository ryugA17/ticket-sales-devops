"""The orders that a deploy places to test itself, and what they must not touch."""

import threading

import httpx
import pytest
from conftest import wait_until

from tickets.deploy_orders import place_test_orders
from tickets.orders import TEST_EVENT, seat_mismatches


def leftovers(db):
    orders = db.execute("SELECT count(*) FROM orders WHERE event_id = %s", (TEST_EVENT,))
    reserved = db.execute("SELECT sum(reserved) FROM events WHERE id = %s", (TEST_EVENT,))
    return orders.fetchone()[0], reserved.fetchone()[0]


def metrics(url):
    return httpx.get(f"{url}/metrics").text


def test_a_good_release_passes_and_leaves_nothing(database_url, db, new_event, start):
    event = new_event(capacity=1)
    _api, api = start("api")
    _worker, worker = start("worker", PAYMENT_FAIL_RATE="1")
    _monitor, monitor = start("monitor")

    place_test_orders(database_url, api, seconds=10)

    assert leftovers(db) == (0, 0)
    assert db.execute("SELECT count(*) FROM payments").fetchone()[0] == 0
    assert db.execute("SELECT reserved FROM events WHERE id = %s", (event,)).fetchone()[0] == 0
    assert 'route="/orders"' not in metrics(api)
    assert "tickets_payments_total{" not in metrics(worker)
    assert "tickets_seat_check_mismatched_events 0.0" in metrics(monitor)
    place_test_orders(database_url, api, seconds=10)  # the next deploy


def test_a_buyer_cannot_order_for_the_test_event(database_url, db, start):
    _api, api = start("api")
    start("worker", PAYMENT_SECONDS="0")
    place_test_orders(database_url, api, seconds=10)  # creates the event
    order = {"event_id": TEST_EVENT, "user_id": "ana"}
    for guess in ({}, {"Test-Order": "guess"}):
        reply = httpx.post(f"{api}/orders", json=order, headers={"Idempotency-Key": "k"} | guess)
        assert reply.status_code == 404
    assert leftovers(db) == (0, 0)
    assert 'route="/orders",status="404"' in metrics(api)


def test_a_release_that_cannot_store_orders_fails(database_url, db, start):
    _api, api = start("api")
    db.execute("ALTER TABLE orders RENAME COLUMN user_id TO buyer_id")
    try:
        with pytest.raises(RuntimeError, match="500"):
            place_test_orders(database_url, api, seconds=10)
    finally:
        db.execute("ALTER TABLE orders RENAME COLUMN buyer_id TO user_id")
    # The alert HighErrorRate counts the routes of buyers.
    assert 'route="/orders"' not in metrics(api)
    assert leftovers(db) == (0, 0)


def test_a_release_whose_workers_take_no_payments_fails(database_url, db, start):
    _api, api = start("api")
    _monitor, monitor = start("monitor")
    failed = []

    def deploy():
        with pytest.raises(TimeoutError):
            place_test_orders(database_url, api, seconds=2)
        failed.append(True)

    thread = threading.Thread(target=deploy)
    thread.start()
    wait_until(lambda: leftovers(db)[0] == 5)
    during = metrics(monitor)
    thread.join()
    assert failed
    assert "tickets_orders_pending 0.0" in during
    assert "tickets_oldest_pending_order_seconds 0.0" in during
    assert leftovers(db) == (0, 0)


def test_an_api_that_is_not_there_fails(database_url, db):
    with pytest.raises(OSError):
        place_test_orders(database_url, "http://127.0.0.1:1", seconds=2)
    assert leftovers(db) == (0, 0)


def test_a_backlog_of_real_orders_does_not_fail_a_good_release(database_url, db, new_event, start):
    event = new_event(capacity=1000)
    db.execute(
        "INSERT INTO orders (event_id, user_id, idempotency_key)"
        " SELECT %s, 'ana', 'k' || n FROM generate_series(1, 200) n",
        (event,),
    )
    db.execute("UPDATE events SET reserved = 200 WHERE id = %s", (event,))
    _api, api = start("api")
    start("worker", PAYMENT_SECONDS="0.2", WORKER_CONCURRENCY="1")  # 40 seconds of work
    place_test_orders(database_url, api, seconds=10)
    pending = db.execute("SELECT count(*) FROM orders WHERE status = 'pending'").fetchone()[0]
    assert pending > 100


def test_a_wrong_seat_count_fails_the_deploy_but_not_the_seat_check(
    database_url, db, start, monkeypatch
):
    _api, api = start("api")
    start("worker", PAYMENT_SECONDS="0")
    db.execute(
        "CREATE FUNCTION forget() RETURNS trigger LANGUAGE plpgsql AS"
        " $$ BEGIN NEW.reserved := 0; RETURN NEW; END $$"
    )
    db.execute(
        "CREATE TRIGGER forget BEFORE UPDATE ON events FOR EACH ROW EXECUTE FUNCTION forget()"
    )
    try:
        with pytest.raises(RuntimeError, match="seats"):
            place_test_orders(database_url, api, seconds=10)
    finally:
        db.execute("DROP FUNCTION forget CASCADE")
    assert seat_mismatches(db) == []
