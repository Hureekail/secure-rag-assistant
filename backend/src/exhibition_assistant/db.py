"""Database connectivity: one connection pool per process."""

import psycopg
import structlog
from psycopg.conninfo import make_conninfo
from psycopg_pool import AsyncConnectionPool, PoolTimeout

from exhibition_assistant.config import Settings

logger = structlog.get_logger(__name__)

CONNECT_TIMEOUT_SECONDS = 2
PROBE_TIMEOUT_SECONDS = 2.0


def connection_string(settings: Settings) -> str:
    return make_conninfo(
        host=settings.database_host,
        port=settings.database_port,
        dbname=settings.database_name,
        user=settings.database_user,
        password=settings.database_password.get_secret_value(),
        connect_timeout=CONNECT_TIMEOUT_SECONDS,
        application_name="exhibition-assistant",
    )


def create_pool(settings: Settings) -> AsyncConnectionPool:
    """A closed pool; open it in the app's lifespan."""
    return AsyncConnectionPool(
        connection_string(settings),
        min_size=1,
        max_size=10,
        timeout=5.0,
        open=False,
        name="app",
    )


async def database_is_reachable(pool: AsyncConnectionPool) -> bool:
    """Return True when the database answers ``SELECT 1`` within the probe timeout."""
    try:
        async with pool.connection(timeout=PROBE_TIMEOUT_SECONDS) as connection:
            await connection.execute("SELECT 1")
    except (psycopg.Error, PoolTimeout) as error:
        logger.warning("database_unreachable", error_type=type(error).__name__)
        return False
    return True
