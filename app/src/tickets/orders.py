"""The order rules. Every change to a seat count happens here."""

import hashlib
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from typing import Literal
from uuid import UUID

from psycopg import Connection
from psycopg.errors import CheckViolation, ForeignKeyViolation
from psycopg.pq import TransactionStatus
from psycopg.rows import class_row

Status = Literal["pending", "confirmed", "failed"]

# The event of the orders that a deploy places to test itself. Real events start at 1.
TEST_EVENT = 0


def test_order_key(database_url: str) -> str:
    """Only a deploy may order for the test event. Like the API, it knows the database password."""
    return hashlib.sha256(f"test order {database_url}".encode()).hexdigest()


class EventNotFound(Exception):
    pass


class SoldOut(Exception):
    pass


class KeyReused(Exception):
    pass


@dataclass(frozen=True)
class Order:
    id: UUID
    event_id: int
    user_id: str
    status: Status
    attempts: int


@dataclass(frozen=True)
class SeatMismatch:
    event_id: int
    capacity: int
    reserved: int
    active: int


@contextmanager
def _transaction(conn: Connection) -> Iterator[None]:
    """The block sends COMMIT itself. Without one, everything is undone."""
    conn.execute("BEGIN")
    try:
        yield
    finally:
        if conn.info.transaction_status != TransactionStatus.IDLE:
            conn.rollback()


def _change_reserved_and_commit(conn: Connection, event_id: int, change: int) -> None:
    """Every order of one event needs the row of that event, so it is locked only for this.

    Both statements go to Postgres in one message, so the row is not locked while the API reads
    an answer. If the first statement fails, Postgres skips the COMMIT. It fails with a division
    by zero if the UPDATE changes no row. One message with two statements cannot have parameters.
    The format :d accepts nothing but whole numbers.
    """
    conn.execute(
        f"WITH changed AS (UPDATE events SET reserved = reserved + {change:d}"  # noqa: S608
        f" WHERE id = {event_id:d} RETURNING id) SELECT 1 / count(*) FROM changed; COMMIT"
    )


def create_order(conn: Connection, event_id: int, user_id: str, key: str) -> tuple[Order, bool]:
    """Return the order for this key, and whether this call created it."""
    try:
        with _transaction(conn):
            # The key goes in first. A second request with the same key waits here
            # until this transaction ends.
            created = conn.execute(
                "INSERT INTO orders (event_id, user_id, idempotency_key) VALUES (%s, %s, %s)"
                " ON CONFLICT (idempotency_key) DO NOTHING"
                " RETURNING id, event_id, user_id, status, attempts,"
                "   (SELECT reserved < capacity FROM events WHERE id = event_id)",
                (event_id, user_id, key),
            ).fetchone()
            if created:
                *order, seat_free = created
                # Most sold out requests end here, without waiting for the row.
                if seat_free is False:
                    raise SoldOut
                # If the last seat has gone since, the constraint never_oversold fails.
                _change_reserved_and_commit(conn, event_id, 1)
                return Order(*order), True
            with conn.cursor(row_factory=class_row(Order)) as cur:
                existing = cur.execute(
                    "SELECT id, event_id, user_id, status, attempts FROM orders"
                    " WHERE idempotency_key = %s",
                    (key,),
                ).fetchone()
    except ForeignKeyViolation:
        raise EventNotFound from None
    except CheckViolation as error:
        if error.diag.constraint_name != "never_oversold":
            raise
        raise SoldOut from None
    if (existing.event_id, existing.user_id) != (event_id, user_id):
        raise KeyReused
    return existing, False


def get_order(conn: Connection, order_id: UUID) -> Order | None:
    with conn.cursor(row_factory=class_row(Order)) as cur:
        return cur.execute(
            "SELECT id, event_id, user_id, status, attempts FROM orders WHERE id = %s",
            (order_id,),
        ).fetchone()


def claim_next(conn: Connection, claim_seconds: float) -> Order | None:
    """Claim the oldest pending order that is unclaimed or whose claim has expired."""
    with conn.transaction(), conn.cursor(row_factory=class_row(Order)) as cur:
        return cur.execute(
            "UPDATE orders SET claimed_at = now(), attempts = attempts + 1"
            " WHERE id = (SELECT id FROM orders WHERE status = 'pending'"
            "   AND (claimed_at IS NULL OR claimed_at < now() - %s)"
            "   ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED)"
            " RETURNING id, event_id, user_id, status, attempts",
            (timedelta(seconds=claim_seconds),),
        ).fetchone()


def finish(conn: Connection, order_id: UUID, status: Literal["confirmed", "failed"]) -> bool:
    """Move a pending order to its final status. Only the first call changes anything."""
    with _transaction(conn):
        row = conn.execute(
            "UPDATE orders SET status = %s WHERE id = %s AND status = 'pending' RETURNING event_id",
            (status, order_id),
        ).fetchone()
        if row and status == "failed":
            _change_reserved_and_commit(conn, row[0], -1)
        else:
            conn.execute("COMMIT")
    return row is not None


def seat_mismatches(conn: Connection) -> list[SeatMismatch]:
    """Events where pending plus confirmed orders differ from reserved or exceed capacity."""
    with conn.cursor(row_factory=class_row(SeatMismatch)) as cur:
        return cur.execute(
            "SELECT e.id AS event_id, e.capacity, e.reserved, count(o.id) AS active"
            " FROM events e LEFT JOIN orders o"
            "   ON o.event_id = e.id AND o.status IN ('pending', 'confirmed')"
            " WHERE e.id <> %s"
            " GROUP BY e.id HAVING count(o.id) <> e.reserved OR count(o.id) > e.capacity"
            " ORDER BY e.id",
            (TEST_EVENT,),
        ).fetchall()
