import logging
import queue
import random
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import UUID

from psycopg_pool import ConnectionPool

from tickets import payments
from tickets.config import Settings
from tickets.db import create_pool
from tickets.orders import Order, claim_next, finish

MAX_ATTEMPTS = 5
IDLE_SECONDS = 0.2
ERROR_SECONDS = 1
STALLED_SECONDS = 60

log = logging.getLogger("tickets.worker")


class Worker:
    """Takes several payments at once. An order is claimed only when a payment slot is free.

    Leaving the `with` block waits for the payments that have started.
    """

    def __init__(
        self,
        pool: ConnectionPool,
        pay: payments.Pay,
        claim_seconds: float,
        concurrency: int,
        stopping: threading.Event | None = None,
    ):
        self._stopping = stopping or threading.Event()
        self._pool = pool
        self._pay = pay
        self._claim_seconds = claim_seconds
        self._free_slots = threading.Semaphore(concurrency)
        self._claimed: queue.SimpleQueue[Order | None] = queue.SimpleQueue()
        self._threads = [
            threading.Thread(target=self._take_payments, name=f"payment-{n}", daemon=True)
            for n in range(concurrency)
        ]
        self._last_step = time.monotonic()

    def __enter__(self) -> Worker:
        # All threads start before the first claim, so a claimed order always has one.
        for thread in self._threads:
            thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        for _thread in self._threads:
            self._claimed.put(None)
        for thread in self._threads:
            thread.join()

    def is_alive(self) -> bool:
        return time.monotonic() - self._last_step < STALLED_SECONDS

    def step(self) -> bool:
        """Start one payment. Returns False when there is nothing to claim."""
        self._last_step = time.monotonic()
        self._free_slots.acquire()
        handed_over = False
        try:
            if not self._stopping.is_set():
                with self._pool.connection() as conn:
                    order = claim_next(conn, self._claim_seconds)
                if order:
                    self._claimed.put(order)
                    handed_over = True
        finally:
            if not handed_over:
                self._free_slots.release()
        return handed_over

    def _take_payments(self) -> None:
        while order := self._claimed.get():
            try:
                self._process(order)
            except Exception:
                log.exception("order %s not finished, its claim will expire", order.id)
            finally:
                self._free_slots.release()

    def _process(self, order: Order) -> None:
        # No connection is held during the payment.
        result = "cancelled" if order.attempts > MAX_ATTEMPTS else self._pay(order.id)
        with self._pool.connection() as conn:
            stored = payments.record(conn, order.id, result)
            finish(conn, order.id, "confirmed" if stored == "paid" else "failed")

    def run(self) -> None:
        while not self._stopping.is_set():
            try:
                pause = 0 if self.step() else IDLE_SECONDS
            except Exception:
                log.exception("could not claim an order")
                pause = ERROR_SECONDS
            if pause:
                self._stopping.wait(pause)


@contextmanager
def _serve_health(worker: Worker, port: int) -> Iterator[None]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            known = self.path == "/healthz"
            self.send_response(404 if not known else 200 if worker.is_alive() else 503)
            self.end_headers()

        def log_message(self, *_: object) -> None:
            pass

    server = ThreadingHTTPServer(("", port), Handler)
    threading.Thread(target=server.serve_forever, name="health", daemon=True).start()
    yield
    server.shutdown()
    server.server_close()


def run(settings: Settings, stopping: threading.Event) -> None:
    def pay(_order_id: UUID) -> payments.Result:
        time.sleep(settings.payment_seconds)
        return "declined" if random.random() < settings.payment_fail_rate else "paid"  # noqa: S311

    with (
        create_pool(settings) as pool,
        Worker(pool, pay, settings.claim_seconds, settings.worker_concurrency, stopping) as worker,
        _serve_health(worker, settings.port),
    ):
        log.info("worker started, %d payments at once", settings.worker_concurrency)
        worker.run()
        log.info("worker stopping, finishing current payments")
    log.info("worker stopped")
