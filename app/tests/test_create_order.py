import select
import socket
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest
from conftest import SERVER_URL, wait_until
from fastapi.testclient import TestClient
from psycopg import conninfo

from tickets import orders
from tickets.api import create_app
from tickets.config import Settings


@contextmanager
def drop_first_commit(arrives: bool):
    """A proxy in front of Postgres that cuts the first connection that sends a COMMIT.

    The COMMIT is either delivered first, so that only its reply is lost, or never delivered.
    """
    target = conninfo.conninfo_to_dict(SERVER_URL)
    server = socket.create_server(("127.0.0.1", 0))
    dropped = threading.Event()

    def serve(client):
        with client, socket.create_connection((target["host"], int(target["port"]))) as database:
            while True:
                for ready in select.select([client, database], [], [])[0]:
                    try:
                        data = ready.recv(65536)
                    except ConnectionResetError:
                        return
                    if not data:
                        return
                    if ready is client and b"COMMIT" in data and not dropped.is_set():
                        dropped.set()
                        if arrives:
                            database.sendall(data)
                            database.recv(65536)  # Postgres has committed when it replies
                        return
                    (database if ready is client else client).sendall(data)

    def accept():
        while True:
            try:
                client, _ = server.accept()
            except OSError:
                return
            threading.Thread(target=serve, args=(client,), daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()
    yield server.getsockname()[1]
    assert dropped.is_set()
    server.close()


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
    ("capacity", "statuses", "stored"), [(5, [200, 201], 1), (0, [409, 409], 0)]
)
def test_two_simultaneous_requests_with_one_key(
    buy, connect, db, new_event, capacity, statuses, stored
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
    assert order_count(db) == reserved(db, event) == stored
    if orders:
        assert responses[0].json() == responses[1].json()


def test_last_seat_taken_while_waiting_for_the_row(connect, db, new_event):
    """The seat was free when the order went in, and gone when the row became free."""
    event = new_event(capacity=1)
    first, second = connect(), connect()
    with ThreadPoolExecutor(1) as pool:
        with first.transaction():
            first.execute("UPDATE events SET reserved = reserved + 1 WHERE id = %s", (event,))
            first.execute(
                "INSERT INTO orders (event_id, user_id, idempotency_key) VALUES (%s, 'ana', 'k1')",
                (event,),
            )
            late = pool.submit(orders.create_order, second, event, "bob", "k2")
            wait_until(lambda: requests_waiting_on_locks(db) == 1)
        with pytest.raises(orders.SoldOut):
            late.result(timeout=10)

    assert order_count(db) == reserved(db, event) == 1
    # The same connection goes back to the pool, so the next buyer must be able to use it.
    other = new_event(capacity=1)
    assert orders.create_order(second, other, "bob", "k3")[1]
    assert reserved(db, other) == 1


def test_commit_does_not_wait_for_the_api_while_the_row_is_locked(connect, new_event, tmp_path):
    """Between the seat UPDATE and COMMIT, the API must not wait for an answer."""
    event, conn = new_event(capacity=5), connect()
    with (tmp_path / "trace").open("w") as trace:
        conn.pgconn.trace(trace.fileno())
        orders.create_order(conn, event, "ana", "k1")
        conn.pgconn.untrace()

    messages = (tmp_path / "trace").read_text().splitlines()
    update = next(n for n, line in enumerate(messages) if "UPDATE events" in line)
    commit = next(n for n, line in enumerate(messages) if "COMMIT" in line)
    # Each line has a time, then F for a message to Postgres or B for one from it.
    assert update <= commit
    assert not [line for line in messages[update:commit] if line.split("\t")[1] == "B"]


@pytest.fixture
def broken_seat_update(db):
    """Make every UPDATE of an event run one PL/pgSQL statement instead."""

    def _break(statement):
        db.execute(
            "CREATE FUNCTION broken() RETURNS trigger LANGUAGE plpgsql"
            f" AS $$ BEGIN {statement}; END $$"
        )
        db.execute(
            "CREATE TRIGGER broken BEFORE UPDATE ON events FOR EACH ROW EXECUTE FUNCTION broken()"
        )

    yield _break
    db.execute("DROP FUNCTION IF EXISTS broken CASCADE")


@pytest.mark.parametrize(
    ("statement", "status"),
    [
        pytest.param("RETURN NULL", 500, id="no row changes"),
        pytest.param(
            "RAISE check_violation USING CONSTRAINT = 'another_rule'", 500, id="another constraint"
        ),
        pytest.param("RAISE unique_violation", 500, id="another error"),
        pytest.param("RAISE lock_not_available", 503, id="database unavailable"),
        pytest.param(
            "RAISE check_violation USING CONSTRAINT = 'never_oversold'", 409, id="sold out"
        ),
    ],
)
def test_failed_seat_update_undoes_the_order_and_leaves_a_clean_connection(
    db, database_url, new_event, broken_seat_update, statement, status
):
    event = new_event(capacity=5)
    app = create_app(Settings(database_url=database_url, pool_size=1))
    body, key = {"event_id": event, "user_id": "ana"}, {"Idempotency-Key": "k1"}
    sessions = (
        "SELECT pid, state FROM pg_stat_activity"
        " WHERE datname = current_database() AND pid <> pg_backend_pid() ORDER BY pid"
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        wait_until(lambda: len(db.execute(sessions).fetchall()) == 2)  # orders and readiness
        before = db.execute(sessions).fetchall()
        broken_seat_update(statement)
        assert client.post("/orders", json=body, headers=key).status_code == status
        assert order_count(db) == reserved(db, event) == 0

        # The same connection is back in the pool, with no transaction left open.
        assert db.execute(sessions).fetchall() == before
        assert {state for _, state in before} == {"idle"}
        db.execute("DROP FUNCTION broken CASCADE")
        assert client.post("/orders", json=body, headers=key).status_code == 201
        assert db.execute(sessions).fetchall() == before
    assert order_count(db) == reserved(db, event) == 1


@pytest.mark.parametrize(
    ("commit_arrives", "stored", "retry_status"),
    [
        pytest.param(True, 1, 200, id="only the reply is lost"),
        pytest.param(False, 0, 201, id="COMMIT never arrives"),
    ],
)
def test_retry_after_the_connection_drops_during_commit(
    db, database_url, new_event, commit_arrives, stored, retry_status
):
    event = new_event(capacity=5)
    body, key = {"event_id": event, "user_id": "ana"}, {"Idempotency-Key": "k1"}
    with drop_first_commit(commit_arrives) as port:
        url = conninfo.make_conninfo(database_url, port=port, sslmode="disable")
        with TestClient(create_app(Settings(database_url=url))) as client:
            assert client.post("/orders", json=body, headers=key).status_code == 503
            wait_until(lambda: order_count(db) == stored)
            original = db.execute("SELECT id::text FROM orders").fetchall()

            retry = client.post("/orders", json=body, headers=key)

            assert retry.status_code == retry_status
            again = client.post("/orders", json=body, headers=key)
            assert (again.status_code, again.json()) == (200, retry.json())
    assert original in ([], [(retry.json()["id"],)])
    assert order_count(db) == reserved(db, event) == 1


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
