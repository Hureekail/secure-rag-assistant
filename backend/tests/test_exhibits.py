"""Exhibits from the stand-in collections database, as the assistant's read-only role."""

import secrets
from collections.abc import AsyncIterator
from decimal import Decimal

import psycopg
import pytest
from psycopg import errors
from psycopg_pool import AsyncConnectionPool

from exhibition_assistant.config import Settings
from exhibition_assistant.tools import exhibits as exhibits_module
from exhibition_assistant.tools.exhibits import ExhibitReader, create_collections_pool
from exhibition_assistant.tools.records import LookupUnavailableError, Range
from tests.fakes import make_settings
from tests.postgres import opened

pytestmark = pytest.mark.anyio


@pytest.fixture
async def pool(collections_database: Settings) -> AsyncIterator[AsyncConnectionPool]:
    async with opened(create_collections_pool(collections_database)) as pool:
        yield pool


async def reader_query(pool: AsyncConnectionPool, query: str) -> object:
    async with pool.connection() as connection:
        cursor = await connection.execute(query)
        row = await cursor.fetchone()
    return row[0] if row else None


async def test_an_exhibit_of_the_users_venues_is_read(pool: AsyncConnectionPool) -> None:
    found = await ExhibitReader(pool).get(["EX-1"], ["A"])

    exhibit = found["EX-1"]
    assert (exhibit.id, exhibit.venue, exhibit.venue_name) == ("EX-1", "A", "Harbour Gallery")
    assert exhibit.temperature_c == Range(minimum=18, maximum=22)
    assert exhibit.humidity_pct == Range(minimum=45, maximum=55)
    assert exhibit.weight_kg == 18.5
    assert exhibit.updated_at.tzinfo is not None


async def test_an_exhibit_of_another_venue_is_simply_not_found(pool: AsyncConnectionPool) -> None:
    assert await ExhibitReader(pool).get(["EX-5"], ["A"]) == {}  # EX-5 is at venue B


async def test_several_exhibits_are_read_at_once_and_filtered_by_venue(
    pool: AsyncConnectionPool,
) -> None:
    found = await ExhibitReader(pool).get(["EX-1", "EX-3", "EX-5", "EX-404"], ["A", "C"])
    assert sorted(found) == ["EX-1", "EX-3"]
    assert {exhibit.venue for exhibit in found.values()} == {"A"}


async def test_no_venues_or_no_ids_read_nothing(pool: AsyncConnectionPool) -> None:
    reader = ExhibitReader(pool)
    assert await reader.get(["EX-1"], []) == {}
    assert await reader.get([], ["A"]) == {}


@pytest.mark.parametrize(
    "query",
    [
        "SELECT insurance_value_eur FROM collections.exhibits LIMIT 1",
        "SELECT lender_email FROM collections.exhibits LIMIT 1",
        "SELECT * FROM collections.exhibits LIMIT 1",
    ],
)
async def test_the_role_cannot_read_restricted_columns(
    pool: AsyncConnectionPool, query: str
) -> None:
    with pytest.raises(errors.InsufficientPrivilege):
        await reader_query(pool, query)


async def test_the_role_cannot_write(pool: AsyncConnectionPool) -> None:
    with pytest.raises(errors.ReadOnlySqlTransaction):
        await reader_query(pool, "UPDATE collections.exhibits SET title = 'x' RETURNING id")


async def test_the_restricted_columns_are_there_for_the_administrator(
    collections_database: Settings,
) -> None:
    # The grants, not an empty table, keep the reader out.
    conninfo = (
        f"host=127.0.0.1 port={collections_database.database_port} dbname=collections "
        f"user=collections_admin "
        f"password={collections_database.database_password.get_secret_value()}"
    )
    with psycopg.connect(conninfo) as connection:
        row = connection.execute(
            "SELECT insurance_value_eur FROM collections.exhibits WHERE id = 'EX-1'"
        ).fetchone()
    assert row is not None
    assert isinstance(row[0], Decimal)


async def test_the_connection_sets_read_only_and_a_timeout_itself(
    collections_database: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The role has these settings too; the client asks for them so it never depends on that.
    monkeypatch.setattr(exhibits_module, "STATEMENT_TIMEOUT_MS", 1234)
    async with opened(create_collections_pool(collections_database)) as pool:
        assert await reader_query(pool, "SHOW statement_timeout") == "1234ms"
        assert await reader_query(pool, "SHOW default_transaction_read_only") == "on"


async def test_an_unreachable_database_is_unavailable() -> None:
    settings = make_settings(
        collections_db_host="127.0.0.1",
        collections_db_port=9,
        collections_db_password=secrets.token_hex(8),
    )
    pool = create_collections_pool(settings)
    await pool.open(wait=False)
    try:
        with pytest.raises(LookupUnavailableError):
            await ExhibitReader(pool, timeout=0.5).get(["EX-1"], ["A"])
    finally:
        await pool.close()
