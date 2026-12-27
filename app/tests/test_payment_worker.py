import os
import signal
import subprocess
import sys
import threading
import time

import pytest
from conftest import wait_until

from tickets import payments
from tickets.config import Settings
from tickets.db import create_pool
from tickets.orders import claim_next, finish, get_order
from tickets.worker import Worker

LONG_CLAIM = 60


def paid(_order_id):
    return "paid"


def declined(_order_id):
    return "declined"


def crash(_order_id):
    raise ConnectionError("provider went away")


@pytest.fixture(params=[1, 8], ids=["one-at-a-time", "eight-at-once"])
def concurrency(request):
    return request.param


@pytest.fixture
def work(database_url, concurrency):
    """Run a worker until it finds nothing to claim or reaches the limit. Returns its claims."""
    with create_pool(Settings(database_url=database_url, pool_size=4)) as pool:

        def _work(pay, concurrency=concurrency, limit=100):
            claimed = 0
            with Worker(pool, pay, LONG_CLAIM, concurrency) as worker:
                while claimed < limit and worker.step():
                    claimed += 1
            return claimed

        yield _work


@pytest.fixture
def start_worker(database_url):
    started = []

    def _start(**env):
        env = os.environ | {"DATABASE_URL": database_url, "PORT": "0"} | env
        process = subprocess.Popen([sys.executable, "-m", "tickets.cli", "worker"], env=env)
        started.append(process)
        return process

    yield _start
    for process in started:
        process.kill()
        process.wait()


@pytest.fixture
def order_id(buy, new_event):
    return buy(new_event(capacity=1), "k1").json()["id"]


def state(db, order_id):
    """Order status, attempts, seats reserved and payment results, as stored."""
    status, attempts, reserved = db.execute(
        "SELECT o.status, o.attempts, e.reserved FROM orders o"
        " JOIN events e ON e.id = o.event_id WHERE o.id = %s",
        (order_id,),
    ).fetchone()
    results = db.execute("SELECT result FROM payments WHERE order_id = %s", (order_id,)).fetchall()
    return status, attempts, reserved, [r[0] for r in results]


def expire_claim(db, order_id):
    db.execute(
        "UPDATE orders SET claimed_at = claimed_at - interval '1 hour' WHERE id = %s", (order_id,)
    )


def test_paid_order_is_confirmed_and_keeps_its_seat(db, order_id, work):
    assert work(paid) == 1
    assert state(db, order_id) == ("confirmed", 1, 1, ["paid"])
    assert work(paid) == 0


def test_failed_payment_releases_the_seat_for_another_buyer(buy, db, order_id, work):
    event = get_order(db, order_id).event_id
    assert buy(event, "k2").status_code == 409

    work(declined)

    assert state(db, order_id) == ("failed", 1, 0, ["declined"])
    assert buy(event, "k3").status_code == 201


def test_finishing_twice_releases_the_seat_once(buy, db, new_event):
    event = new_event(capacity=2)
    first = buy(event, "k1").json()["id"]
    buy(event, "k2")

    assert finish(db, first, "failed") is True
    assert finish(db, first, "failed") is False
    assert finish(db, first, "confirmed") is False

    assert state(db, first)[0::2] == ("failed", 1)


def test_no_transaction_is_open_during_payment(connect, order_id, work):
    observer = connect()
    seen = []

    def look(_order_id):
        time.sleep(0.1)
        seen.extend(
            observer.execute(
                "SELECT DISTINCT state FROM pg_stat_activity"
                " WHERE datname = current_database() AND pid <> pg_backend_pid()"
                " AND backend_type = 'client backend'"
            ).fetchall()
        )
        return "paid"

    work(look)
    assert seen == [("idle",)]


def test_worker_killed_during_payment_is_replaced_after_the_claim_expires(
    db, order_id, start_worker, concurrency, work
):
    worker = start_worker(PAYMENT_SECONDS="60", WORKER_CONCURRENCY=str(concurrency))
    wait_until(lambda: state(db, order_id)[1] == 1)
    worker.kill()
    worker.wait()

    assert state(db, order_id) == ("pending", 1, 1, [])
    assert work(paid) == 0

    expire_claim(db, order_id)
    assert work(paid) == 1
    assert state(db, order_id) == ("confirmed", 2, 1, ["paid"])


def test_crash_after_payment_keeps_the_first_payment_result(db, order_id, work):
    claim_next(db, LONG_CLAIM)
    payments.record(db, order_id, "paid")
    expire_claim(db, order_id)

    work(declined)

    assert state(db, order_id) == ("confirmed", 2, 1, ["paid"])


def test_two_workers_cannot_claim_one_order(connect, db, order_id):
    second = connect()
    with db.transaction():
        assert claim_next(db, LONG_CLAIM).id == get_order(db, order_id).id
        assert claim_next(second, LONG_CLAIM) is None
    assert claim_next(second, LONG_CLAIM) is None


@pytest.mark.parametrize("slow_result", [paid, declined])
def test_slow_worker_and_its_replacement_agree(db, order_id, slow_result, work):
    paying, resume = threading.Event(), threading.Event()

    def slow(order):
        paying.set()
        assert resume.wait(10)
        return slow_result(order)

    slow_worker = threading.Thread(target=work, args=(slow,), kwargs={"limit": 1})
    slow_worker.start()
    try:
        assert paying.wait(10)
        expire_claim(db, order_id)
        assert work(declined) == 1
    finally:
        resume.set()
        slow_worker.join(10)

    assert state(db, order_id) == ("failed", 2, 0, ["declined"])


def test_order_that_keeps_crashing_is_cancelled_and_releases_its_seat(db, order_id, work):
    for _ in range(5):
        work(crash)
        expire_claim(db, order_id)
    assert state(db, order_id) == ("pending", 5, 1, [])

    work(crash)
    assert state(db, order_id) == ("failed", 6, 0, ["cancelled"])


def test_attempt_limit_never_fails_a_paid_order(db, order_id, work):
    payments.record(db, order_id, "paid")
    db.execute("UPDATE orders SET attempts = 5 WHERE id = %s", (order_id,))

    work(crash)

    assert state(db, order_id) == ("confirmed", 6, 1, ["paid"])


@pytest.fixture
def ten_orders(buy, new_event):
    event = new_event(capacity=10)
    return [buy(event, f"k{n}").json()["id"] for n in range(10)]


def order_counts(db):
    return dict(
        db.execute("SELECT status || ' ' || attempts, count(*) FROM orders GROUP BY 1").fetchall()
    )


def test_payments_overlap_up_to_the_limit(db, ten_orders, work):
    lock, together = threading.Lock(), threading.Barrier(4)
    active = most = 0

    def pay(_order_id):
        nonlocal active, most
        with lock:
            active += 1
            most = max(most, active)
        if ten_orders.index(str(_order_id)) < 4:
            together.wait(10)
        time.sleep(0.02)
        with lock:
            active -= 1
        return "paid"

    assert work(pay, concurrency=4) == 10
    assert most == 4
    assert order_counts(db) == {"confirmed 1": 10}


def test_one_crashing_payment_does_not_stop_the_others(db, ten_orders, work):
    work(lambda order: crash(order) if str(order) == ten_orders[0] else "paid")
    assert order_counts(db) == {"pending 1": 1, "confirmed 1": 9}


def test_shutdown_finishes_current_payments_and_claims_no_more(db, ten_orders, start_worker):
    worker = start_worker(PAYMENT_SECONDS="1", WORKER_CONCURRENCY="4")
    wait_until(lambda: order_counts(db) == {"pending 1": 4, "pending 0": 6})

    worker.send_signal(signal.SIGTERM)

    assert worker.wait(timeout=10) == 0
    assert order_counts(db) == {"confirmed 1": 4, "pending 0": 6}


def test_claimed_orders_never_need_a_new_thread(database_url, db, ten_orders):
    with (
        create_pool(Settings(database_url=database_url, pool_size=2)) as pool,
        Worker(pool, paid, LONG_CLAIM, 1) as worker,
        pytest.MonkeyPatch.context() as patch,
    ):
        patch.setattr(threading.Thread, "start", cannot_start_thread)
        assert [worker.step() for _ in range(3)] == [True] * 3
    assert order_counts(db) == {"confirmed 1": 3, "pending 0": 7}


def cannot_start_thread(_thread):
    raise RuntimeError("can't start new thread")
