from psycopg_pool import ConnectionPool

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


def create_pool(settings: Settings, size: int) -> ConnectionPool:
    return ConnectionPool(
        settings.database_url,
        min_size=min(2, size),
        max_size=size,
        timeout=5,
        kwargs=_CONNECTION,
        check=ConnectionPool.check_connection,
        open=False,
    )
