import httpx
import psycopg
import pytest
from conftest import wait_until


def value(text, name):
    lines = [line for line in text.splitlines() if line.startswith(name + " ")]
    return float(lines[0].split()[1]) if lines else None


@pytest.fixture
def scrape(start):
    _process, url = start("monitor")
    return lambda: httpx.get(f"{url}/metrics")


def test_seat_check_reports_mismatches_and_overselling(db, new_event, scrape):
    event = new_event(capacity=1)
    text = scrape().text
    assert value(text, "tickets_seat_check_mismatched_events") == 0
    assert value(text, "tickets_seat_check_oversold_events") == 0

    db.execute("UPDATE events SET reserved = 1 WHERE id = %s", (event,))
    text = scrape().text
    assert value(text, "tickets_seat_check_mismatched_events") == 1
    assert value(text, "tickets_seat_check_oversold_events") == 0

    for key in ("a", "b"):
        db.execute(
            "INSERT INTO orders (event_id, user_id, idempotency_key) VALUES (%s, 'ana', %s)",
            (event, key),
        )
    text = scrape().text
    assert value(text, "tickets_seat_check_mismatched_events") == 1
    assert value(text, "tickets_seat_check_oversold_events") == 1
    db.execute("DELETE FROM orders WHERE idempotency_key = 'b'")


def test_broken_seat_check_gives_no_number(db, new_event, scrape):
    new_event(capacity=1)
    db.execute("ALTER TABLE events RENAME TO events_gone")
    try:
        response = scrape()
        assert response.status_code == 500
        assert "tickets_seat_check" not in response.text
    finally:
        db.execute("ALTER TABLE events_gone RENAME TO events")
    assert value(scrape().text, "tickets_seat_check_mismatched_events") == 0


def test_backlog_and_connections(buy, db, new_event, scrape):
    buy(new_event(capacity=5), "k1")
    db.execute("UPDATE orders SET created_at = now() - interval '40 seconds'")
    text = scrape().text
    assert value(text, "tickets_orders_pending") == 1
    assert 40 <= value(text, "tickets_oldest_pending_order_seconds") < 50
    assert value(text, "tickets_database_connections") >= 1
    assert value(text, "tickets_database_max_connections") == 100


def test_still_reports_when_every_connection_is_taken(db, scrape):
    assert scrape().status_code == 200
    taken = []
    try:
        with pytest.raises(psycopg.OperationalError, match="too many clients"):
            while True:
                taken.append(psycopg.connect(db.info.dsn, password=db.info.password))
        response = scrape()
        assert response.status_code == 200
        assert value(response.text, "tickets_database_connections") >= 95
    finally:
        for conn in taken:
            conn.close()


def test_ready_only_with_a_database_connection(db, start):
    _process, url = start("monitor")
    taken = []
    try:
        with pytest.raises(psycopg.OperationalError, match="too many clients"):
            while True:
                taken.append(psycopg.connect(db.info.dsn, password=db.info.password))
        assert httpx.get(f"{url}/readyz").status_code == 500
    finally:
        for conn in taken:
            conn.close()
    wait_until(lambda: httpx.get(f"{url}/readyz").status_code == 200)
    assert httpx.get(f"{url}/metrics").status_code == 200


def test_connects_again_after_it_lost_the_database(db, scrape):
    assert scrape().status_code == 200
    db.execute(
        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
        " WHERE backend_type = 'client backend' AND pid <> pg_backend_pid()"
    )
    assert scrape().status_code == 200


def test_worker_counts_finished_payments(buy, db, new_event, start):
    _process, url = start("worker", PAYMENT_SECONDS="0")
    buy(new_event(capacity=5), "k1")

    def paid():
        return value(httpx.get(f"{url}/metrics").text, 'tickets_payments_total{result="paid"}')

    wait_until(lambda: paid() == 1)
