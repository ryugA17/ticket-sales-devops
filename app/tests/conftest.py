import os
import socket
import subprocess
import sys
import time
from collections.abc import Callable

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import conninfo, sql

from tickets.api import create_app
from tickets.config import Settings
from tickets.migrate import migrate
from tickets.orders import seat_mismatches

# The Compose container on this machine. Fixed, because the tests drop and create TEST_DB there.
SERVER_URL = "postgresql://tickets:local-only@127.0.0.1:15432/tickets"
TEST_DB = "tickets_test"


def wait_until(condition: Callable[[], object], seconds: float = 10) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "condition not met in time"
        time.sleep(0.02)


@pytest.fixture(scope="session")
def database_url():
    with psycopg.connect(SERVER_URL, autocommit=True) as conn:
        name = sql.Identifier(TEST_DB)
        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(name))
        conn.execute(sql.SQL("CREATE DATABASE {}").format(name))
    url = conninfo.make_conninfo(SERVER_URL, dbname=TEST_DB)
    migrate(url)
    return url


@pytest.fixture
def connect(database_url):
    opened = []

    def _connect():
        conn = psycopg.connect(database_url, autocommit=True)
        opened.append(conn)
        return conn

    yield _connect
    for conn in opened:
        conn.close()


@pytest.fixture
def db(connect):
    """A clean database. Every test that uses it ends with the seat check."""
    conn = connect()
    conn.execute("TRUNCATE events, orders, payments RESTART IDENTITY CASCADE")
    yield conn
    assert seat_mismatches(conn) == []


@pytest.fixture
def new_event(db):
    def _new_event(capacity: int) -> int:
        return db.execute(
            "INSERT INTO events (name, capacity) VALUES ('show', %s) RETURNING id", (capacity,)
        ).fetchone()[0]

    return _new_event


@pytest.fixture
def client(db, database_url):
    with TestClient(create_app(Settings(database_url=database_url))) as client:
        yield client


@pytest.fixture
def buy(client):
    def _buy(event_id: int, key: str, user: str = "ana"):
        return client.post(
            "/orders",
            json={"event_id": event_id, "user_id": user},
            headers={"Idempotency-Key": key},
        )

    return _buy


@pytest.fixture
def start(database_url, db):
    started = []

    def _start(command, **env):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        env = os.environ | {"DATABASE_URL": database_url, "PORT": str(port)} | env
        process = subprocess.Popen([sys.executable, "-m", "tickets.cli", command], env=env)
        started.append(process)
        url = f"http://127.0.0.1:{port}"
        wait_until(lambda: answers(f"{url}/healthz"))
        return process, url

    yield _start
    for process in started:
        process.kill()
        process.wait()


def answers(url):
    try:
        return httpx.get(url).status_code == 200
    except httpx.TransportError:
        return False
