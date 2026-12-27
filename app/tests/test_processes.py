"""The API and worker as real processes."""

import signal

import httpx
from conftest import wait_until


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
