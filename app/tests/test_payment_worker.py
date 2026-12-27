import os
import subprocess
import sys
import threading

import pytest
from conftest import wait_until

from tickets import payments
from tickets.orders import claim_next, finish, get_order
from tickets.worker import process_one

LONG_CLAIM = 60


def paid(_order_id):
    return "paid"


def declined(_order_id):
    return "declined"


def crash(_order_id):
    raise ConnectionError("provider went away")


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
    results = db.execute(
        "SELECT result FROM payments WHERE order_id = %s", (order_id,)
    ).fetchall()
    return status, attempts, reserved, [r[0] for r in results]


def expire_claim(db, order_id):
    db.execute(
        "UPDATE orders SET claimed_at = claimed_at - interval '1 hour' WHERE id = %s", (order_id,)
    )


def test_paid_order_is_confirmed_and_keeps_its_seat(db, order_id):
    assert process_one(db, paid, LONG_CLAIM)
    assert state(db, order_id) == ("confirmed", 1, 1, ["paid"])
    assert not process_one(db, paid, LONG_CLAIM)


def test_failed_payment_releases_the_seat_for_another_buyer(buy, db, order_id):
    event = get_order(db, order_id).event_id
    assert buy(event, "k2").status_code == 409

    process_one(db, declined, LONG_CLAIM)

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


def test_no_transaction_is_open_during_payment(connect, db, order_id):
    observer = connect()
    seen = []

    def look(_order_id):
        seen.append(
            observer.execute(
                "SELECT state FROM pg_stat_activity WHERE pid = %s", (db.info.backend_pid,)
            ).fetchone()[0]
        )
        return "paid"

    process_one(db, look, LONG_CLAIM)
    assert seen == ["idle"]


def test_worker_killed_during_payment_is_replaced_after_the_claim_expires(
    database_url, db, order_id
):
    env = os.environ | {"DATABASE_URL": database_url, "PAYMENT_SECONDS": "60"}
    worker = subprocess.Popen([sys.executable, "-m", "tickets.cli", "worker"], env=env)
    try:
        wait_until(lambda: state(db, order_id)[1] == 1)
    finally:
        worker.kill()
        worker.wait()

    assert state(db, order_id) == ("pending", 1, 1, [])
    assert not process_one(db, paid, LONG_CLAIM)

    expire_claim(db, order_id)
    assert process_one(db, paid, LONG_CLAIM)
    assert state(db, order_id) == ("confirmed", 2, 1, ["paid"])


def test_crash_after_payment_keeps_the_first_payment_result(db, order_id):
    claim_next(db, LONG_CLAIM)
    payments.charge(db, order_id, paid)
    expire_claim(db, order_id)

    process_one(db, declined, LONG_CLAIM)

    assert state(db, order_id) == ("confirmed", 2, 1, ["paid"])


def test_two_workers_cannot_claim_one_order(connect, db, order_id):
    second = connect()
    with db.transaction():
        assert claim_next(db, LONG_CLAIM).id == get_order(db, order_id).id
        assert claim_next(second, LONG_CLAIM) is None
    assert claim_next(second, LONG_CLAIM) is None


@pytest.mark.parametrize("slow_result", [paid, declined])
def test_slow_worker_and_its_replacement_agree(connect, db, order_id, slow_result):
    paying, resume = threading.Event(), threading.Event()

    def slow(order):
        paying.set()
        assert resume.wait(10)
        return slow_result(order)

    slow_worker = threading.Thread(target=process_one, args=(connect(), slow, LONG_CLAIM))
    slow_worker.start()
    try:
        assert paying.wait(10)
        expire_claim(db, order_id)
        process_one(db, declined, LONG_CLAIM)
    finally:
        resume.set()
        slow_worker.join(10)

    assert state(db, order_id) == ("failed", 2, 0, ["declined"])


def test_order_that_keeps_crashing_is_cancelled_and_releases_its_seat(db, order_id):
    for _ in range(5):
        with pytest.raises(ConnectionError):
            process_one(db, crash, LONG_CLAIM)
        expire_claim(db, order_id)
    assert state(db, order_id) == ("pending", 5, 1, [])

    process_one(db, crash, LONG_CLAIM)
    assert state(db, order_id) == ("failed", 6, 0, ["cancelled"])


def test_attempt_limit_never_fails_a_paid_order(db, order_id):
    payments.charge(db, order_id, paid)
    db.execute("UPDATE orders SET attempts = 5 WHERE id = %s", (order_id,))

    process_one(db, crash, LONG_CLAIM)

    assert state(db, order_id) == ("confirmed", 6, 1, ["paid"])
