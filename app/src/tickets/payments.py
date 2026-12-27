"""A fake payment provider. It stores one result per order, whoever asks and however often."""

from collections.abc import Callable
from typing import Literal
from uuid import UUID

from psycopg import Connection

Result = Literal["paid", "declined", "cancelled"]
Pay = Callable[[UUID], Result]


def record(conn: Connection, order_id: UUID, result: Result) -> Result:
    """Store the result unless the order already has one. Returns the stored result."""
    conn.execute(
        "INSERT INTO payments (order_id, result) VALUES (%s, %s) ON CONFLICT DO NOTHING",
        (order_id, result),
    )
    row = conn.execute("SELECT result FROM payments WHERE order_id = %s", (order_id,)).fetchone()
    return row[0]
