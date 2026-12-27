from psycopg_pool import AsyncConnectionPool, ConnectionPool

from tickets.config import Settings

# A lost database host is noticed in about 10 seconds. The kernel default is many minutes.
_CONNECTION = {
    "autocommit": True,
    "connect_timeout": 3,
    "tcp_user_timeout": 10_000,
    "keepalives_idle": 5,
    "keepalives_interval": 2,
    "keepalives_count": 3,
}


def create_pool(settings: Settings) -> ConnectionPool:
    return ConnectionPool(
        settings.database_url,
        min_size=min(2, settings.pool_size),
        max_size=settings.pool_size,
        timeout=5,
        kwargs=_CONNECTION,
        check=ConnectionPool.check_connection,
        open=False,
    )


def create_readiness_pool(settings: Settings) -> AsyncConnectionPool:
    """One connection kept apart, so a busy order pool does not look like a lost database."""
    return AsyncConnectionPool(
        settings.database_url,
        min_size=1,
        max_size=1,
        timeout=1,
        kwargs=_CONNECTION,
        check=AsyncConnectionPool.check_connection,
        open=False,
    )
