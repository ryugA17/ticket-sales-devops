"""The order rules. Every change to a seat count happens here."""

from dataclasses import dataclass
from datetime import timedelta
from typing import Literal
from uuid import UUID

from psycopg import Connection
from psycopg.errors import ForeignKeyViolation
from psycopg.rows import class_row

Status = Literal["pending", "confirmed", "failed"]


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


def create_order(conn: Connection, event_id: int, user_id: str, key: str) -> tuple[Order, bool]:
    """Return the order for this key, and whether this call created it."""
    try:
        with conn.transaction(), conn.cursor(row_factory=class_row(Order)) as cur:
            # The key goes in first. A second request with the same key waits here
            # until this transaction ends.
            order = cur.execute(
                "INSERT INTO orders (event_id, user_id, idempotency_key) VALUES (%s, %s, %s)"
                " ON CONFLICT (idempotency_key) DO NOTHING"
                " RETURNING id, event_id, user_id, status, attempts",
                (event_id, user_id, key),
            ).fetchone()
            if order:
                _reserve_seat(conn, event_id)
                return order, True
            existing = cur.execute(
                "SELECT id, event_id, user_id, status, attempts FROM orders"
                " WHERE idempotency_key = %s",
                (key,),
            ).fetchone()
    except ForeignKeyViolation:
        raise EventNotFound from None
    if (existing.event_id, existing.user_id) != (event_id, user_id):
        raise KeyReused
    return existing, False


def _reserve_seat(conn: Connection, event_id: int) -> None:
    updated = conn.execute(
        "UPDATE events SET reserved = reserved + 1 WHERE id = %s AND reserved < capacity",
        (event_id,),
    )
    if updated.rowcount == 0:
        raise SoldOut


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
    with conn.transaction():
        row = conn.execute(
            "UPDATE orders SET status = %s WHERE id = %s AND status = 'pending' RETURNING event_id",
            (status, order_id),
        ).fetchone()
        if row and status == "failed":
            conn.execute("UPDATE events SET reserved = reserved - 1 WHERE id = %s", row)
    return row is not None


def seat_mismatches(conn: Connection) -> list[SeatMismatch]:
    """Events where pending plus confirmed orders differ from reserved or exceed capacity."""
    with conn.cursor(row_factory=class_row(SeatMismatch)) as cur:
        return cur.execute(
            "SELECT e.id AS event_id, e.capacity, e.reserved, count(o.id) AS active"
            " FROM events e LEFT JOIN orders o"
            "   ON o.event_id = e.id AND o.status IN ('pending', 'confirmed')"
            " GROUP BY e.id HAVING count(o.id) <> e.reserved OR count(o.id) > e.capacity"
            " ORDER BY e.id"
        ).fetchall()
