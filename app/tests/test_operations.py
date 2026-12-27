import time
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from fastapi.testclient import TestClient

from tickets.api import create_app
from tickets.config import Settings
from tickets.migrate import migrate, wait_for_database
from tickets.orders import seat_mismatches


def test_seat_check_reports_a_wrong_count(db, new_event):
    good, bad = new_event(capacity=5), new_event(capacity=5)
    db.execute("UPDATE events SET reserved = 2 WHERE id = %s", (bad,))

    assert [(m.event_id, m.reserved, m.active) for m in seat_mismatches(db)] == [(bad, 2, 0)]

    db.execute("UPDATE events SET reserved = 0 WHERE id = %s", (bad,))
    assert good != bad


@pytest.mark.parametrize("reserved", [-1, 6])
def test_database_refuses_an_impossible_seat_count(db, new_event, reserved):
    event = new_event(capacity=5)
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute("UPDATE events SET reserved = %s WHERE id = %s", (reserved, event))


def test_migrating_again_changes_nothing(database_url, db):
    before = db.execute("SELECT * FROM schema_migrations").fetchall()
    migrate(database_url)
    assert db.execute("SELECT * FROM schema_migrations").fetchall() == before


def test_older_app_accepts_a_newer_schema(client, database_url, db):
    db.execute("INSERT INTO schema_migrations (version) VALUES (9999)")
    try:
        migrate(database_url)
        assert client.get("/readyz").status_code == 200
    finally:
        db.execute("DELETE FROM schema_migrations WHERE version = 9999")


def test_not_ready_without_a_database():
    settings = Settings(database_url="postgresql://nobody@127.0.0.1:1/none")
    with TestClient(create_app(settings)) as client:
        assert client.get("/healthz").status_code == 200
        assert client.get("/readyz").status_code == 503


def test_metrics_count_orders_by_result(buy, client, new_event):
    event = new_event(capacity=1)
    buy(event, "k1")
    buy(event, "k2")

    text = client.get("/metrics").text

    assert 'http_requests_total{method="POST",route="/orders",status="201"}' in text
    assert 'http_requests_total{method="POST",route="/orders",status="409"}' in text


def test_health_check_answers_while_the_database_is_down():
    settings = Settings(database_url="postgresql://nobody@127.0.0.1:1/none")
    path = "/orders/00000000-0000-0000-0000-000000000000"
    with TestClient(create_app(settings)) as client, ThreadPoolExecutor(60) as pool:
        blocked = [pool.submit(client.get, path) for _ in range(60)]
        time.sleep(0.5)
        started = time.monotonic()
        assert client.get("/healthz").status_code == 200
        assert time.monotonic() - started < 1
        assert {call.result().status_code for call in blocked} == {503}


def test_orders_work_right_after_the_database_drops_connections(buy, db, new_event):
    event = new_event(capacity=5)
    assert buy(event, "k1").status_code == 201
    db.execute(
        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
        " WHERE datname = current_database() AND pid <> pg_backend_pid()"
    )
    assert [buy(event, f"after-{n}").status_code for n in range(3)] == [201, 201, 201]


def test_unknown_http_methods_share_one_metric(client):
    for method in ("AAAA", "AAAB"):
        assert client.request(method, "/orders").status_code == 405
    text = client.get("/metrics").text
    assert "AAA" not in text
    assert 'method="other"' in text


def test_unencodable_user_id_is_rejected(client):
    response = client.post(
        "/orders",
        content=b'{"event_id": 1, "user_id": "\\ud800"}',
        headers={"Idempotency-Key": "k1", "Content-Type": "application/json"},
    )
    assert response.status_code == 422


def test_waiting_for_the_schema(database_url, db):
    wait_for_database(database_url, 0, schema=True)
    versions = db.execute("DELETE FROM schema_migrations RETURNING version").fetchall()
    try:
        wait_for_database(database_url, 0)
        with pytest.raises(TimeoutError):
            wait_for_database(database_url, 0, schema=True)
    finally:
        for version in versions:
            db.execute("INSERT INTO schema_migrations (version) VALUES (%s)", version)


def test_ready_while_every_order_connection_is_busy(connect, database_url, new_event):
    event = new_event(capacity=5)
    blocker = connect()
    settings = Settings(database_url=database_url, pool_size=1)
    with TestClient(create_app(settings)) as client, ThreadPoolExecutor(1) as pool:
        with blocker.transaction():
            blocker.execute("SELECT 1 FROM events WHERE id = %s FOR UPDATE", (event,))
            order = pool.submit(
                client.post,
                "/orders",
                json={"event_id": event, "user_id": "ana"},
                headers={"Idempotency-Key": "k1"},
            )
            time.sleep(0.3)
            assert client.get("/readyz").status_code == 200
        assert order.result().status_code == 201


def test_a_newer_schema_does_not_hide_a_missing_migration(database_url, db):
    versions = db.execute("DELETE FROM schema_migrations RETURNING version").fetchall()
    db.execute("INSERT INTO schema_migrations (version) VALUES (9999)")
    try:
        with pytest.raises(TimeoutError):
            wait_for_database(database_url, 0, schema=True)
    finally:
        db.execute("DELETE FROM schema_migrations")
        for version in versions:
            db.execute("INSERT INTO schema_migrations (version) VALUES (%s)", version)
