"""The API and worker as real processes."""

import os
import signal
import socket
import subprocess
import sys

import httpx
import pytest
from conftest import wait_until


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


def test_stopping_api_moves_clients_away_before_it_closes(start):
    process, url = start("api", DRAIN_SECONDS="2")
    with httpx.Client(base_url=url) as kept:
        assert "connection" not in kept.get("/healthz").headers
        process.send_signal(signal.SIGTERM)
        wait_until(lambda: kept.get("/healthz").headers.get("connection") == "close")
        assert httpx.get(f"{url}/healthz").status_code == 200, "new connections still work"
    process.wait(timeout=10)


def test_worker_reports_that_it_is_running_and_stops_when_asked(start):
    process, _url = start("worker")
    process.send_signal(signal.SIGTERM)
    assert process.wait(timeout=10) == 0
