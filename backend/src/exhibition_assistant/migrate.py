"""Apply database migrations: ``python -m exhibition_assistant.migrate``.

Compose runs this once, as its own short-lived service, before the API starts.
"""

from collections.abc import Callable
from functools import partial

import psycopg
import structlog
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from exhibition_assistant.config import Settings, get_settings
from exhibition_assistant.db import connection_string
from exhibition_assistant.observability.logging import configure_logging
from exhibition_assistant.workflow.graph.checkpoints import set_up_checkpoint_tables

logger = structlog.get_logger(__name__)

SCRIPT_LOCATION = "exhibition_assistant:migrations"
NEWEST = "head"


def _run(settings: Settings, apply: Callable[[Config, str], None], revision: str) -> None:
    # The app's own connection settings; SQLAlchemy only hands the connection to Alembic.
    connect = partial(psycopg.connect, connection_string(settings))
    engine = create_engine("postgresql+psycopg://", creator=connect, poolclass=NullPool)
    try:
        with engine.begin() as connection:
            config = Config()
            config.set_main_option("script_location", SCRIPT_LOCATION)
            config.attributes["connection"] = connection
            apply(config, revision)
    finally:
        engine.dispose()


def upgrade(settings: Settings, revision: str = NEWEST) -> None:
    _run(settings, command.upgrade, revision)
    if revision == NEWEST:
        set_up_checkpoint_tables(settings)


def downgrade(settings: Settings, revision: str) -> None:
    _run(settings, command.downgrade, revision)


def main() -> int:
    settings = get_settings()
    configure_logging(settings.log_level)
    upgrade(settings)
    logger.info("migrations_applied", revision=NEWEST)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
