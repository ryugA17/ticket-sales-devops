import logging
import time
from importlib import resources

import psycopg

LOCK_ID = 727_001

log = logging.getLogger("tickets.migrate")


def _migrations() -> dict[int, str]:
    files = (resources.files("tickets") / "migrations").iterdir()
    return {int(f.name[:4]): f.read_text() for f in files if f.name.endswith(".sql")}


REQUIRED_VERSION = max(_migrations())


def migrate(database_url: str) -> list[int]:
    """Apply missing migrations. A database newer than this code is left alone."""
    with psycopg.connect(database_url) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_ID,))
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations"
            " (version integer PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        done = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
        missing = sorted(_migrations().keys() - done)
        for version in missing:
            conn.execute(_migrations()[version])
            conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (version,))
    return missing


def schema_is_ready(conn: psycopg.Connection) -> bool:
    row = conn.execute(
        "SELECT EXISTS (SELECT 1 FROM schema_migrations WHERE version >= %s)", (REQUIRED_VERSION,)
    ).fetchone()
    return row[0]


def wait_for_database(database_url: str, seconds: float, *, schema: bool = False) -> None:
    """Wait until Postgres answers and, if asked, has the schema this code needs."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            with psycopg.connect(database_url, connect_timeout=3) as conn:
                if not schema or schema_is_ready(conn):
                    return
                problem = f"schema version {REQUIRED_VERSION} is not applied yet"
        except (psycopg.OperationalError, psycopg.errors.UndefinedTable) as error:
            problem = str(error)
        if time.monotonic() > deadline:
            raise TimeoutError(problem)
        log.info("waiting for the database: %s", problem)
        time.sleep(1)
