"""Business metrics read from the database each time Prometheus asks for them.

If a query fails, the whole reply fails. The metrics then disappear, and an alert reports
missing data. An old or default value would look like a healthy one.
"""

import threading
import time
from collections.abc import Iterator

import psycopg
from prometheus_client import CollectorRegistry, generate_latest
from prometheus_client.core import GaugeMetricFamily
from prometheus_client.registry import Collector

from tickets.config import Settings
from tickets.http import serving
from tickets.orders import seat_mismatches


class DatabaseMetrics(Collector):
    def __init__(self, database_url: str):
        self._database_url = database_url

    def describe(self) -> list[GaugeMetricFamily]:
        return []

    def collect(self) -> Iterator[GaugeMetricFamily]:
        with psycopg.connect(
            self._database_url,
            autocommit=True,
            connect_timeout=3,
            options="-c statement_timeout=5000",
        ) as conn:
            started = time.perf_counter()
            mismatches = seat_mismatches(conn)
            seconds = time.perf_counter() - started
            pending, oldest, connections, limit = conn.execute(
                "SELECT count(*), coalesce(extract(epoch FROM now() - min(created_at)), 0),"
                " (SELECT count(*) FROM pg_stat_activity WHERE backend_type = 'client backend'),"
                " current_setting('max_connections')::int"
                " FROM orders WHERE status = 'pending'"
            ).fetchone()
        for name, text, value in (
            (
                "seat_check_mismatched_events",
                "Events whose seat count is wrong or above capacity",
                len(mismatches),
            ),
            (
                "seat_check_oversold_events",
                "Events with more orders than seats",
                sum(m.active > m.capacity for m in mismatches),
            ),
            ("seat_check_duration_seconds", "Time the seat check query took", seconds),
            ("orders_pending", "Orders waiting for payment", pending),
            ("oldest_pending_order_seconds", "Age of the oldest pending order", oldest),
            ("database_connections", "Open client connections", connections),
            ("database_max_connections", "Connection limit of the database", limit),
        ):
            yield GaugeMetricFamily(f"tickets_{name}", text, value=float(value))


def run(settings: Settings, stopping: threading.Event) -> None:
    registry = CollectorRegistry()
    registry.register(DatabaseMetrics(settings.database_url))
    routes = {"/healthz": lambda: b"ok", "/metrics": lambda: generate_latest(registry)}
    with serving(settings.port, routes):
        stopping.wait()
