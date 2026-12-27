import logging
import random
import signal
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID

from psycopg_pool import ConnectionPool

from tickets import payments
from tickets.config import Settings
from tickets.db import create_pool
from tickets.orders import Order, claim_next, finish

MAX_ATTEMPTS = 5
IDLE_SECONDS = 0.2
ERROR_SECONDS = 1

log = logging.getLogger("tickets.worker")


class Worker:
    """Takes several payments at once. An order is claimed only when a payment slot is free.

    Leaving the `with` block waits for the payments that have started.
    """

    def __init__(
        self, pool: ConnectionPool, pay: payments.Pay, claim_seconds: float, concurrency: int
    ):
        self.stopping = threading.Event()
        self._pool = pool
        self._pay = pay
        self._claim_seconds = claim_seconds
        self._free_slots = threading.Semaphore(concurrency)
        self._threads = ThreadPoolExecutor(concurrency, thread_name_prefix="payment")

    def __enter__(self) -> Worker:
        return self

    def __exit__(self, *_: object) -> None:
        self._threads.shutdown(wait=True)

    def step(self) -> bool:
        """Start one payment. Returns False when there is nothing to claim."""
        self._free_slots.acquire()
        order = None
        try:
            if not self.stopping.is_set():
                with self._pool.connection() as conn:
                    order = claim_next(conn, self._claim_seconds)
        finally:
            if order is None:
                self._free_slots.release()
        if order is None:
            return False
        self._threads.submit(self._process, order)
        return True

    def _process(self, order: Order) -> None:
        try:
            # No connection is held during the payment.
            result = "cancelled" if order.attempts > MAX_ATTEMPTS else self._pay(order.id)
            with self._pool.connection() as conn:
                stored = payments.record(conn, order.id, result)
                finish(conn, order.id, "confirmed" if stored == "paid" else "failed")
        except Exception:
            log.exception("order %s not finished, its claim will expire", order.id)
        finally:
            self._free_slots.release()

    def run(self) -> None:
        while not self.stopping.is_set():
            try:
                pause = 0 if self.step() else IDLE_SECONDS
            except Exception:
                log.exception("could not claim an order")
                pause = ERROR_SECONDS
            if pause:
                self.stopping.wait(pause)


def run(settings: Settings) -> None:
    def pay(_order_id: UUID) -> payments.Result:
        time.sleep(settings.payment_seconds)
        return "declined" if random.random() < settings.payment_fail_rate else "paid"  # noqa: S311

    with (
        create_pool(settings) as pool,
        Worker(pool, pay, settings.claim_seconds, settings.worker_concurrency) as worker,
    ):
        for name in (signal.SIGTERM, signal.SIGINT):
            signal.signal(name, lambda *_: worker.stopping.set())
        log.info("worker started, %d payments at once", settings.worker_concurrency)
        worker.run()
        log.info("worker stopping, finishing current payments")
    log.info("worker stopped")
