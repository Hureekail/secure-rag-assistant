"""Exhibits from the collections database: one fixed, parameterised query (design checkpoint ④).

The database role is read-only and may select the safe columns only, so even a faulty query
could not read insurance values or lender contacts. The connection also asks for read-only
transactions and a statement timeout itself, so it does not depend on the role's settings.
The query names its columns and filters by the venues of the login: an exhibit of another
venue is simply not found.
"""

from collections.abc import Collection
from typing import Any, Final

import psycopg
import structlog
from psycopg.conninfo import make_conninfo
from psycopg_pool import AsyncConnectionPool, PoolTimeout
from pydantic import ValidationError

from exhibition_assistant.config import Settings
from exhibition_assistant.tools.records import (
    Exhibit,
    InvalidRecordError,
    LookupUnavailableError,
    Range,
)

logger = structlog.get_logger(__name__)

SYSTEM: Final = "collections"
CONNECT_TIMEOUT_SECONDS: Final = 2
STATEMENT_TIMEOUT_MS: Final = 5000

_QUERY: Final = """
    SELECT e.id, e.venue_id, v.name, e.title, e.artist, e.object_type, e.materials,
           e.year_created, e.height_cm, e.width_cm, e.depth_cm, e.weight_kg,
           e.temp_min_c, e.temp_max_c, e.rh_min_pct, e.rh_max_pct, e.lux_max,
           e.handling_notes, e.updated_at
    FROM collections.exhibits AS e
    JOIN collections.venues AS v ON v.id = e.venue_id
    WHERE e.id = ANY(%(ids)s) AND e.venue_id = ANY(%(venues)s)
    ORDER BY e.id
"""


def collections_conninfo(settings: Settings) -> str:
    """Connection to the collections database as the assistant's read-only role."""
    return make_conninfo(
        host=settings.collections_db_host,
        port=settings.collections_db_port,
        dbname=settings.collections_db_name,
        user=settings.collections_db_user,
        password=settings.collections_db_password.get_secret_value(),
        connect_timeout=CONNECT_TIMEOUT_SECONDS,
        application_name="exhibition-assistant",
        options=(
            f"-c default_transaction_read_only=on -c statement_timeout={STATEMENT_TIMEOUT_MS}"
        ),
    )


def create_collections_pool(settings: Settings) -> AsyncConnectionPool:
    """A closed pool for the collections database; open it at startup."""
    return AsyncConnectionPool(
        collections_conninfo(settings),
        min_size=1,
        max_size=4,
        timeout=settings.lookup_timeout_seconds,
        open=False,
        name=SYSTEM,
    )


class ExhibitReader:
    def __init__(self, pool: AsyncConnectionPool, *, timeout: float = 5.0) -> None:
        self._pool = pool
        self._timeout = timeout

    async def get(
        self, exhibit_ids: Collection[str], venues: Collection[str]
    ) -> dict[str, Exhibit]:
        """The exhibits with these IDs that belong to one of ``venues``, by ID."""
        if not exhibit_ids or not venues:
            return {}
        try:
            async with self._pool.connection(timeout=self._timeout) as connection:
                cursor = await connection.execute(
                    _QUERY, {"ids": sorted(exhibit_ids), "venues": sorted(venues)}
                )
                rows = await cursor.fetchall()
        except (psycopg.Error, PoolTimeout) as error:
            logger.warning("lookup_failed", system=SYSTEM, error_type=type(error).__name__)
            raise LookupUnavailableError(SYSTEM) from error
        exhibits: dict[str, Exhibit] = {}
        for row in rows:
            exhibit = _exhibit(row)
            if exhibit.venue not in venues:
                logger.error("venue_filter_violation", system=SYSTEM, record_id=exhibit.id)
                continue
            exhibits[exhibit.id] = exhibit
        return exhibits


def _exhibit(row: tuple[Any, ...]) -> Exhibit:
    (
        exhibit_id, venue, venue_name, title, artist, object_type, materials, year_created,
        height, width, depth, weight, temp_min, temp_max, rh_min, rh_max, lux_max,
        handling_notes, updated_at,
    ) = row  # fmt: skip
    try:
        return Exhibit(
            id=exhibit_id,
            venue=venue,
            venue_name=venue_name,
            title=title,
            artist=artist,
            object_type=object_type,
            materials=materials,
            year_created=year_created,
            height_cm=height,
            width_cm=width,
            depth_cm=depth,
            weight_kg=weight,
            temperature_c=Range(minimum=temp_min, maximum=temp_max),
            humidity_pct=Range(minimum=rh_min, maximum=rh_max),
            max_lux=lux_max,
            handling_notes=handling_notes,
            updated_at=updated_at,
        )
    except ValidationError as error:
        logger.error("record_invalid", system=SYSTEM, errors=error.error_count())
        raise InvalidRecordError(SYSTEM) from error
