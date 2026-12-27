import psycopg
import pytest
from fastapi.testclient import TestClient

from tickets.api import create_app
from tickets.config import Settings
from tickets.migrate import migrate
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
