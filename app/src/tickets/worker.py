import logging
import random
import signal
import threading
import time
from uuid import UUID

from psycopg import Connection
from psycopg_pool import ConnectionPool

from tickets import payments
from tickets.config import Settings
from tickets.orders import claim_next, finish

MAX_ATTEMPTS = 5
IDLE_SECONDS = 0.2
ERROR_SECONDS = 1

log = logging.getLogger("tickets.worker")


def process_one(conn: Connection, pay: payments.Pay, claim_seconds: float) -> bool:
    """Claim, pay and finish one order. Returns False when there is nothing to do."""
    order = claim_next(conn, claim_seconds)
    if order is None:
        return False
    if order.attempts > MAX_ATTEMPTS:
        result = payments.cancel(conn, order.id)
    else:
        result = payments.charge(conn, order.id, pay)
    finish(conn, order.id, "confirmed" if result == "paid" else "failed")
    return True


def run(settings: Settings) -> None:
    stop = threading.Event()
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda *_: stop.set())

    def pay(_order_id: UUID) -> payments.Result:
        time.sleep(settings.payment_seconds)
        return "declined" if random.random() < settings.payment_fail_rate else "paid"  # noqa: S311

    with ConnectionPool(
        settings.database_url,
        min_size=1,
        max_size=1,
        kwargs={"autocommit": True},
        check=ConnectionPool.check_connection,
    ) as pool:
        log.info("worker started")
        while not stop.is_set():
            try:
                with pool.connection() as conn:
                    worked = process_one(conn, pay, settings.claim_seconds)
            except Exception:
                log.exception("order not finished, its claim will expire and be retried")
                stop.wait(ERROR_SECONDS)
                continue
            if not worked:
                stop.wait(IDLE_SECONDS)
    log.info("worker stopped")
