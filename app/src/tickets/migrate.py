from importlib import resources

import psycopg

LOCK_ID = 727_001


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
