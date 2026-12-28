import json
import logging
import socket
import sqlite3
import threading
import time
from datetime import UTC, datetime

import pytest
from conftest import wait_until
from fake_github import REPOSITORY, FakeGitHub

from tickets import incidents
from tickets.incidents import (
    GitHub,
    Store,
    catch_up,
    close_cleared,
    outside_check,
    pushing,
    receive,
)

NOW = 1_800_000_000


def iso(at: float) -> str:
    return datetime.fromtimestamp(at, UTC).strftime("%Y-%m-%dT%H:%M:%S.123456789Z")


def webhook(*started, name="OrderBacklog") -> bytes:
    """What Alertmanager sends about the alerts of one name that fire, with their start times."""
    alerts = [
        {
            "status": "firing",
            "labels": {"alertname": name, "severity": "sev2"},
            "annotations": {"summary": "Orders are waiting"},
            "startsAt": iso(at),
        }
        for at in started
    ]
    return json.dumps({"status": "firing", "alerts": alerts}).encode()


@pytest.fixture
def github():
    fake = FakeGitHub()
    yield fake
    fake.close()


@pytest.fixture
def token(tmp_path):
    file = tmp_path / "token"
    file.write_text("secret-token\n")
    return file


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "incidents.db")


@pytest.fixture
def bot(store, github, token, monkeypatch):
    monkeypatch.setattr(incidents, "RETRY_SECONDS", 0.05)
    with pushing(store, GitHub(github.url, REPOSITORY, token), threading.Event()):
        yield lambda *alerts, **kw: receive(store, webhook(*alerts, **kw))


def test_one_issue_for_one_incident(bot, store, github):
    bot(NOW)
    wait_until(lambda: github.issues)
    issue = github.issues[0]
    assert issue["title"] == "[SEV2] OrderBacklog"
    assert issue["labels"] == ["incident", "sev2"]
    assert "Orders are waiting" in issue["body"]
    assert "2027-01-15 08:00:00 UTC" in issue["body"]
    assert "docs/runbooks/OrderBacklog.md" in issue["body"]
    assert "http://127.0.0.1:3000/d/" in issue["body"]

    bot(NOW)
    wait_until(lambda: "| Notifications | 2 |" in issue["body"])
    assert issue["state"] == "open"

    store.resolved("OrderBacklog", NOW + 95)
    wait_until(lambda: issue["state"] == "closed")
    assert "2027-01-15 08:01:35 UTC" in issue["body"]
    assert "1 min 35 s" in issue["body"]

    store.resolved("OrderBacklog", NOW + 95)
    bot(NOW)  # an old message that arrives late
    wait_until(lambda: not store.unsent())
    assert len(github.issues) == 1
    assert issue["state"] == "closed"


def test_the_same_alert_later_is_a_new_incident(bot, store, github):
    bot(NOW)
    store.resolved("OrderBacklog", NOW + 60)
    bot(NOW + 600)
    wait_until(lambda: [i["state"] for i in github.issues] == ["closed", "open"])


def prometheus(firing=(), pending=(), beats=()):
    """The history of OrderBacklog and of the heartbeat, one sample every 15 seconds."""
    return lambda *_: [
        ({"alertname": "OrderBacklog", "alertstate": "firing", "severity": "sev2"}, [*firing]),
        ({"alertname": "OrderBacklog", "alertstate": "pending", "severity": "sev2"}, [*pending]),
        ({"alertname": "AlwaysFiring", "alertstate": "firing", "severity": "none"}, [*beats]),
    ]


def every_15(start, end):
    return range(NOW + start, NOW + end, 15)


@pytest.mark.parametrize(
    ("history", "ended"),
    [
        # Alertmanager reported the end, or not. Only the history of Prometheus counts.
        ({"firing": every_15(0, 90), "beats": every_15(0, 300)}, 75),
        ({"firing": every_15(0, 300), "beats": every_15(0, 300)}, None),
        # Away for a moment only.
        ({"firing": [*every_15(0, 90), *every_15(120, 300)], "beats": every_15(0, 300)}, None),
        ({"firing": every_15(0, 270), "beats": every_15(0, 300)}, None),
        # Prometheus stops while the alert fires, and is back with the alert, or without it.
        ({"firing": every_15(0, 90), "beats": every_15(0, 90)}, None),
        ({"firing": every_15(0, 90), "beats": [*every_15(0, 90), *every_15(900, 930)]}, None),
        (
            {
                "firing": every_15(0, 90),
                "pending": every_15(900, 1200),
                "beats": [*every_15(0, 90), *every_15(900, 1200)],
            },
            None,
        ),
        ({"firing": every_15(0, 90), "beats": [*every_15(0, 90), *every_15(900, 1200)]}, 75),
        # Gone before Prometheus showed a sample.
        ({"beats": every_15(0, 300)}, 0),
        ({}, None),
    ],
)
def test_only_prometheus_ends_an_incident(store, history, ended):
    receive(store, webhook(NOW))
    close_cleared(store, prometheus(**history), now=NOW + 300)
    [incident] = store.unsent()
    assert incident.ended == (None if ended is None else pytest.approx(NOW + ended, abs=1))
    receive(store, webhook(NOW))  # the same message again, late
    assert len(store.unsent()) == 1


def test_an_alert_that_fires_again_with_its_old_start_time_gets_an_issue(store):
    """Alertmanager can merge a new alert with an old one, and then sends the old start."""
    receive(store, webhook(NOW))
    store.resolved("OrderBacklog", NOW + 60)
    receive(store, webhook(NOW))
    assert len(store.unsent()) == 1
    store.checked_until(NOW + 30)
    labels = {"alertname": "OrderBacklog", "severity": "sev2"}
    for now in (300, 315):
        catch_up(store, lambda *_, n=now: [(labels, every_15(150, n))], now=NOW + now)
    _first, second = store.unsent()
    assert (second.started, second.ended, second.notifications) == (NOW + 150, None, 1)


def test_a_short_gap_does_not_split_a_long_incident(store):
    receive(store, webhook(NOW))
    now = NOW + 4 * 86_400

    def history(_query, start, end, step):
        times = [end - n * step for n in range(int((end - start) / step) + 1)]
        name = {"alertstate": "firing", "severity": "sev2"}
        gap = end - 100 * step  # one sample
        return [
            (name | {"alertname": "OrderBacklog"}, [at for at in times if at != gap]),
            (name | {"alertname": "AlwaysFiring"}, times),
        ]

    close_cleared(store, history, now)
    [incident] = store.unsent()
    assert incident.ended is None


def test_an_end_from_another_pod_does_not_close_the_next_incident(store):
    receive(store, webhook(NOW))
    store.resolved("OrderBacklog", NOW + 60)
    receive(store, webhook(NOW + 600))
    store.resolved("OrderBacklog", NOW + 60)  # the other pod saw the first incident
    assert [i.ended for i in store.unsent()] == [NOW + 60, None]


def test_an_alert_that_came_back_while_the_bot_was_down_is_a_second_incident(store):
    receive(store, webhook(NOW))
    firing = [*every_15(0, 90), *every_15(600, 900)]
    close_cleared(store, prometheus(firing, beats=every_15(0, 900)), now=NOW + 900)
    first, second = store.unsent()
    assert (first.ended, second.started, second.ended) == (NOW + 75, NOW + 600, None)


@pytest.mark.parametrize("status", [401, 403, 429, 500, 503])
def test_github_down_for_the_whole_incident_loses_nothing(bot, store, github, status):
    github.fail_with = status
    bot(NOW)
    store.resolved("OrderBacklog", NOW + 60)
    bot(NOW, name="ApiDown")
    wait_until(lambda: len(github.requests) >= 4)
    assert not github.issues
    github.fail_with = None
    wait_until(lambda: len(github.issues) == 2 and not store.unsent())
    assert {i["title"]: i["state"] for i in github.issues} == {
        "[SEV2] OrderBacklog": "closed",
        "[SEV2] ApiDown": "open",
    }


def test_a_lost_reply_does_not_open_a_second_issue(bot, store, github):
    github.lose_next_reply = True
    bot(NOW)
    wait_until(lambda: github.issues and not store.unsent())
    assert len(github.issues) == 1


def test_an_issue_that_someone_deleted_does_not_hold_up_others(bot, store, github):
    bot(NOW)
    wait_until(lambda: github.issues and not store.unsent())
    github.deleted.add(1)
    bot(NOW)
    wait_until(lambda: not store.unsent())
    bot(NOW, name="ApiDown")
    wait_until(lambda: len(github.issues) == 2 and not store.unsent())


def test_an_issue_that_github_never_accepts_does_not_hold_up_others(
    bot, store, github, monkeypatch
):
    bot(NOW)
    wait_until(lambda: github.issues and not store.unsent())
    monkeypatch.setattr(incidents, "RETRY_SECONDS", 30)
    github.moved.add(1)
    bot(NOW)
    wait_until(lambda: ("PATCH", f"/repos/{REPOSITORY}/issues/1") in github.requests)
    time.sleep(0.7)
    bot(NOW, name="ApiDown")
    wait_until(lambda: len(github.issues) == 2, seconds=3)


def test_a_full_disk_does_not_stop_the_bot_for_good(bot, store, github, monkeypatch):
    def full(*_):
        raise sqlite3.OperationalError("database or disk is full")

    with monkeypatch.context() as broken:
        broken.setattr(store, "sent", full)
        bot(NOW)
        wait_until(lambda: github.issues)
        time.sleep(0.3)
    wait_until(lambda: not store.unsent())
    assert len(github.issues) == 1


def test_a_restart_keeps_what_was_not_sent(tmp_path, github, token, monkeypatch):
    monkeypatch.setattr(incidents, "RETRY_SECONDS", 0.05)
    file = tmp_path / "incidents.db"
    client = GitHub(github.url, REPOSITORY, token)
    github.fail_with = 503
    with pushing(Store(file), client, threading.Event()):
        receive(Store(file), webhook(NOW))
        wait_until(lambda: github.requests)
    github.fail_with = None
    with pushing(Store(file), client, threading.Event()):
        wait_until(lambda: github.issues)
    with pushing(Store(file), client, threading.Event()):
        Store(file).resolved("OrderBacklog", NOW + 60)
        wait_until(lambda: github.issues[0]["state"] == "closed")
    assert len(github.issues) == 1


def test_two_bots_during_a_rollout_open_one_issue(tmp_path, github, token, monkeypatch):
    monkeypatch.setattr(incidents, "RETRY_SECONDS", 0.05)
    file = tmp_path / "incidents.db"
    client = GitHub(github.url, REPOSITORY, token)
    old, new = Store(file), Store(file)
    github.delay = 0.02  # long enough for two bots to look for an issue before either opens it
    with pushing(new, client, threading.Event()), pushing(old, client, threading.Event()):
        for n in range(20):
            receive(old if n % 2 else new, webhook(NOW, name=f"Alert{n}"))
        wait_until(lambda: not old.unsent())
    assert len(github.issues) == 20


@pytest.mark.parametrize("content", ["secret-token-wrong", "secret-token\nwith-a-second-line"])
def test_the_token_is_never_logged(store, github, token, caplog, monkeypatch, content):
    monkeypatch.setattr(incidents, "RETRY_SECONDS", 0.05)
    caplog.set_level(logging.DEBUG)
    token.write_text(content)
    with pushing(store, GitHub(github.url, REPOSITORY, token), threading.Event()):
        receive(store, webhook(NOW))
        wait_until(lambda: caplog.records)
    assert "secret-token" not in caplog.text
    assert store.unsent()


def test_a_rejected_token_is_noticed_without_an_incident(store, github, token, monkeypatch):
    monkeypatch.setattr(incidents, "RETRY_SECONDS", 0.05)
    monkeypatch.setattr(incidents, "TOKEN_CHECK_SECONDS", 0.1)
    told = []
    client = GitHub(github.url, REPOSITORY, token, on_rejected=lambda: told.append(1) or True)
    with pushing(store, client, threading.Event()):
        wait_until(lambda: github.requests)
        github.fail_with = 503  # GitHub is down, which says nothing about the token
        time.sleep(0.5)
        assert not client.rejected
        github.fail_with = 401
        wait_until(lambda: client.rejected)
        time.sleep(0.5)
        github.fail_with = 503
        time.sleep(0.5)
        assert client.rejected
        github.fail_with = None
        wait_until(lambda: not client.rejected)
    assert told


def test_a_token_that_can_only_read_is_rejected_until_a_write_works(
    store, github, token, monkeypatch
):
    monkeypatch.setattr(incidents, "RETRY_SECONDS", 0.05)
    monkeypatch.setattr(incidents, "TOKEN_CHECK_SECONDS", 0.05)
    github.read_only = True
    client = GitHub(github.url, REPOSITORY, token)
    with pushing(store, client, threading.Event()):
        receive(store, webhook(NOW))
        wait_until(lambda: client.rejected)
        for _ in range(20):
            assert client.rejected
            time.sleep(0.02)
        github.read_only = False
        wait_until(lambda: not client.rejected and github.issues)


@pytest.mark.parametrize("header", [{"Retry-After": "60"}, {"X-RateLimit-Remaining": "0"}])
def test_a_rate_limit_is_not_a_rejected_token(github, token, header):
    github.fail_with, github.headers = 403, header
    client = GitHub(github.url, REPOSITORY, token)
    client.check_token()
    assert not client.rejected


def test_a_rate_limit_without_a_header_is_not_a_rejected_token(github, token):
    github.fail_with, github.message = 403, "You have exceeded a secondary rate limit"
    client = GitHub(github.url, REPOSITORY, token)
    client.check_token()
    assert not client.rejected


def test_the_notification_is_repeated_until_it_worked(github, token):
    github.fail_with = 401
    answers = [False, False, True]
    client = GitHub(github.url, REPOSITORY, token, on_rejected=lambda: answers.pop(0))
    for _ in range(5):
        client.check_token()
    assert answers == []


def test_an_alert_name_cannot_change_the_query(store):
    with pytest.raises(ValueError):
        receive(store, webhook(NOW, name='x"'))
    assert store.unsent() == []


def test_an_incident_longer_than_a_day_keeps_its_real_end(store):
    asked = []

    def history(_query, start, end, step):
        asked.append((end - start) / step)
        times = [end - n * step for n in range(int((end - start) / step) + 1)]
        name = {"alertstate": "firing", "severity": "sev2"}
        fired = [at for at in times if at <= NOW + 18_000]
        return [
            (name | {"alertname": "OrderBacklog"}, fired),
            (name | {"alertname": "AlwaysFiring"}, times),
        ]

    receive(store, webhook(NOW))
    close_cleared(store, history, now=NOW + 126_000)  # it lasted 5 hours, 30 hours ago
    [incident] = store.unsent()
    assert incident.ended == pytest.approx(NOW + 18_000, abs=60)
    assert max(asked) < 11_000  # more points than Prometheus returns


def test_a_missing_token_is_not_a_rejected_one(store, github, tmp_path, monkeypatch):
    monkeypatch.setattr(incidents, "TOKEN_CHECK_SECONDS", 0.1)
    client = GitHub(github.url, REPOSITORY, tmp_path / "none")
    with pushing(store, client, threading.Event()):
        time.sleep(0.5)
    assert not client.rejected


def test_an_alert_missed_while_the_bot_was_down_is_found_in_prometheus(store):
    def history(*_):
        """Every 15 seconds: one alert that came and went, and two that the bot knows."""
        return [
            ({"alertname": "ApiDown", "severity": "sev1"}, range(NOW + 100, NOW + 161, 15)),
            ({"alertname": "OrderBacklog", "severity": "sev2"}, range(NOW, NOW + 61, 15)),
            ({"alertname": "HighLatency", "severity": "sev2"}, range(NOW + 900, NOW + 1000, 15)),
        ]

    store.checked_until(NOW - 10)
    receive(store, webhook(NOW))
    store.resolved("OrderBacklog", NOW + 60)
    for _ in range(2):
        catch_up(store, history, now=NOW + 1000)
    found = {(i.alert, i.severity, i.started, i.ended) for i in store.unsent()}
    assert ("ApiDown", "sev1", NOW + 100, NOW + 160) in found
    # HighLatency only just began, so Alertmanager may still report it.
    assert {i[0] for i in found} == {"ApiDown", "OrderBacklog"}
    assert len(found) == len(store.unsent()) == 2

    receive(store, webhook(NOW + 100, name="ApiDown"))  # a late retry
    assert len(store.unsent()) == 2


def test_a_missed_alert_soon_after_a_known_one_is_its_own_incident(store):
    receive(store, webhook(NOW, name="ApiDown"))
    store.resolved("ApiDown", NOW + 60)
    labels = {"alertname": "ApiDown", "severity": "sev1"}
    # This part of the history begins with one sample just after the end of the first alert.
    store.checked_until(NOW + 65)
    catch_up(store, lambda *_: [(labels, [NOW + 70, NOW + 130])], now=NOW + 1000)
    assert [(int(i.started), int(i.ended)) for i in store.unsent()] == [
        (NOW, NOW + 60),
        (NOW + 130, NOW + 130),
    ]


def test_outside_check_opens_one_issue_and_closes_it(store, github, token, monkeypatch):
    monkeypatch.setattr(incidents, "RETRY_SECONDS", 0.05)
    beating, stopping = threading.Event(), threading.Event()
    beating.set()

    def heartbeat() -> float:
        if not beating.is_set():
            raise OSError("no answer")
        return time.time()

    client = GitHub(github.url, REPOSITORY, token)
    with pushing(store, client, stopping):
        check = threading.Thread(
            target=outside_check,
            args=(store, heartbeat, stopping),
            kwargs={"limit": 1, "every": 0.1},
        )
        check.start()
        time.sleep(1.5)
        assert not github.issues
        beating.clear()
        wait_until(lambda: github.issues)
        time.sleep(0.5)
        assert [i["state"] for i in github.issues] == ["open"]
        assert "MonitoringDown" in github.issues[0]["title"]
        beating.set()
        wait_until(lambda: github.issues[0]["state"] == "closed")
        stopping.set()
        check.join()
    assert len(github.issues) == 1


def poll(store, polls):
    """Run the outside check on pairs of the time and the newest heartbeat."""
    times, beats = iter([0, *(at for at, _ in polls)]), iter(beat for _, beat in polls)
    left = iter(polls[1:])

    class Stopping:
        def wait(self, _seconds):
            return next(left, None) is None

    outside_check(store, lambda: NOW + next(beats), Stopping(), clock=lambda: NOW + next(times))


def test_outside_check_waits_after_the_laptop_wakes_up(store):
    """The heartbeat looks old right after sleep, although nothing is wrong."""
    poll(store, [(0, 0), (15, 0), (8015, 0), (8030, 0), (8045, 8040)])  # 8,000 seconds of sleep
    assert store.unsent() == []


def test_monitoring_that_stops_again_at_once_is_a_second_incident(store):
    beats = {0: 0, 300: 280, 600: 590}  # each heartbeat is the last one for a while
    newest = lambda at: max(beat for since, beat in beats.items() if since <= at)  # noqa: E731
    poll(store, [(at, newest(at)) for at in range(0, 616, 15)])
    assert [(i.started - NOW, i.ended - NOW) for i in store.unsent()] == [(0, 280), (280, 590)]


def test_a_second_outage_soon_after_the_check_started_is_reported(store):
    # No answer (None) when the check starts. One heartbeat comes through, then it stops again.
    beat = lambda at: None if at < 210 else 170  # noqa: E731
    poll(store, [(at, beat(at)) for at in range(0, 406, 15)])
    assert [i.ended is None for i in store.unsent()] == [False, True]


def test_alertmanager_gets_an_error_when_an_alert_is_not_saved(tmp_path, start):
    import httpx

    folder = tmp_path / "data"
    folder.mkdir()
    _process, url = start("incident-bot", DATA_DIR=str(folder), GITHUB_REPOSITORY=REPOSITORY)
    assert httpx.post(f"{url}/alerts", content=webhook(NOW)).status_code == 200
    assert httpx.post(f"{url}/alerts", content=b"broken").status_code == 500
    with socket.create_connection(("127.0.0.1", int(url.rpartition(":")[2])), timeout=5) as raw:
        raw.sendall(b"POST /alerts HTTP/1.1\r\nContent-Length: -1\r\n\r\n")
        assert b" 413 " in raw.recv(100)
    assert httpx.get(f"{url}/metrics").text.endswith("incident_bot_github_rejected 0\n")
    assert httpx.get(f"{url}/heartbeat").status_code == 500  # none yet
    beat = json.dumps({"alerts": [{"labels": {"alertname": "AlwaysFiring"},
                                   "annotations": {"at": str(NOW)}}]})  # fmt: skip
    assert httpx.post(f"{url}/alerts", content=beat).status_code == 200
    evil = beat.replace(str(NOW), "x[$(id)]")
    assert httpx.post(f"{url}/alerts", content=evil).status_code == 500
    assert httpx.get(f"{url}/heartbeat").text == str(NOW)
    (folder / "me_shop.db").unlink()
    folder.chmod(0o500)
    # The heartbeat must stop as well, or nobody would notice.
    assert httpx.post(f"{url}/alerts", content=beat).status_code == 500
    assert httpx.get(f"{url}/heartbeat").status_code == 500
    late = webhook(NOW, name="ApiDown")
    assert httpx.post(f"{url}/alerts", content=late).status_code == 500
    folder.chmod(0o700)
