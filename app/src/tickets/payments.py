"""A fake payment provider. It stores one result per order, whoever asks and however often."""

from collections.abc import Callable
from typing import Literal
from uuid import UUID

from psycopg import Connection

Result = Literal["paid", "declined", "cancelled"]
Pay = Callable[[UUID], Result]


def charge(conn: Connection, order_id: UUID, pay: Pay) -> Result:
    return _record_once(conn, order_id, pay(order_id))


def cancel(conn: Connection, order_id: UUID) -> Result:
    """Block any later payment. Returns the earlier result if there is one."""
    return _record_once(conn, order_id, "cancelled")


def _record_once(conn: Connection, order_id: UUID, result: Result) -> Result:
    conn.execute(
        "INSERT INTO payments (order_id, result) VALUES (%s, %s) ON CONFLICT DO NOTHING",
        (order_id, result),
    )
    row = conn.execute("SELECT result FROM payments WHERE order_id = %s", (order_id,)).fetchone()
    return row[0]
