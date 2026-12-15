"""The session store's contract, checked against Postgres and the in-memory fake alike."""

import hashlib
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import psycopg
import pytest

from exhibition_assistant.auth.sessions import PostgresSessionStore, SessionRecord, SessionStore
from exhibition_assistant.config import Settings
from exhibition_assistant.db import create_pool
from tests.fakes import MemorySessionStore
from tests.postgres import opened

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)
IDLE = timedelta(minutes=30)


def make_record(**changes: object) -> SessionRecord:
    record = SessionRecord(
        id_hash=hashlib.sha256(secrets.token_bytes(16)).digest(),
        subject="0b5e1d0c-anna",
        username="anna",
        venues=("A",),
        tools=("get_exhibit", "get_transport"),
        csrf_token=secrets.token_urlsafe(32),
        sealed_tokens=secrets.token_bytes(120),
        tokens_expire_at=NOW + timedelta(minutes=5),
        created_at=NOW,
        last_seen_at=NOW,
        expires_at=NOW + timedelta(hours=8),
    )
    return replace(record, **changes)  # type: ignore[arg-type]


@asynccontextmanager
async def _postgres_store(settings: Settings) -> AsyncIterator[PostgresSessionStore]:
    async with opened(create_pool(settings)) as pool:
        async with pool.connection() as connection:
            await connection.execute("TRUNCATE app.sessions")
        yield PostgresSessionStore(pool)


@pytest.fixture
async def postgres_store(migrated_database: Settings) -> AsyncIterator[PostgresSessionStore]:
    async with _postgres_store(migrated_database) as store:
        yield store


@pytest.fixture(params=["memory", "postgres"])
async def session_store(request: pytest.FixtureRequest) -> AsyncIterator[SessionStore]:
    """The in-memory fake used by the route tests must behave like Postgres."""
    if request.param == "memory":
        yield MemorySessionStore()
        return
    settings: Settings = request.getfixturevalue("migrated_database")
    async with _postgres_store(settings) as store:
        yield store


async def test_a_record_round_trips(session_store: SessionStore) -> None:
    record = make_record()

    await session_store.insert(record)

    assert await session_store.get(record.id_hash) == record


async def test_an_unknown_session_is_none(session_store: SessionStore) -> None:
    assert await session_store.get(bytes(32)) is None


async def test_refreshed_tokens_replace_access_and_nothing_else(
    session_store: SessionStore,
) -> None:
    record = make_record()
    await session_store.insert(record)

    refreshed = replace(
        record,
        venues=(),
        tools=("get_exhibit",),
        roles=("admin",),
        sealed_tokens=b"new sealed tokens",
        tokens_expire_at=NOW + timedelta(minutes=10),
    )

    # Other fields of the record passed in are not stored.
    await session_store.update_tokens(replace(refreshed, username="someone else", subject="other"))

    assert await session_store.get(record.id_hash) == refreshed


async def test_touch_only_moves_last_seen_forward(session_store: SessionStore) -> None:
    record = make_record(last_seen_at=NOW + timedelta(minutes=10))
    await session_store.insert(record)

    await session_store.touch(record.id_hash, NOW + timedelta(minutes=5))
    unchanged = await session_store.get(record.id_hash)
    await session_store.touch(record.id_hash, NOW + timedelta(minutes=20))
    moved = await session_store.get(record.id_hash)

    assert unchanged is not None
    assert unchanged.last_seen_at == NOW + timedelta(minutes=10)
    assert moved is not None
    assert moved.last_seen_at == NOW + timedelta(minutes=20)


async def test_delete_removes_one_session(session_store: SessionStore) -> None:
    kept, deleted = make_record(), make_record()
    await session_store.insert(kept)
    await session_store.insert(deleted)

    await session_store.delete(deleted.id_hash)
    await session_store.delete(bytes(32))

    assert await session_store.get(deleted.id_hash) is None
    assert await session_store.get(kept.id_hash) == kept


async def test_expired_and_idle_sessions_are_swept(session_store: SessionStore) -> None:
    now = NOW + timedelta(hours=2)
    active = make_record(last_seen_at=now - timedelta(minutes=29))
    idle = make_record(last_seen_at=now - IDLE)
    over = make_record(
        created_at=now - timedelta(hours=8),
        last_seen_at=now - timedelta(minutes=1),
        expires_at=now,
    )
    for record in (active, idle, over):
        await session_store.insert(record)

    swept = await session_store.delete_expired(now, IDLE)

    assert swept == 2
    assert await session_store.get(active.id_hash) == active
    assert await session_store.get(idle.id_hash) is None
    assert await session_store.get(over.id_hash) is None


@pytest.mark.parametrize(
    "record",
    [
        make_record(id_hash=b"too short"),
        make_record(last_seen_at=NOW - timedelta(seconds=1)),
        make_record(last_seen_at=NOW + timedelta(hours=9)),
    ],
    ids=["short id hash", "seen before created", "seen after expiry"],
)
async def test_the_database_refuses_inconsistent_records(
    postgres_store: PostgresSessionStore, record: SessionRecord
) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        await postgres_store.insert(record)


async def test_a_session_id_hash_is_unique(postgres_store: PostgresSessionStore) -> None:
    record = make_record()
    await postgres_store.insert(record)

    with pytest.raises(psycopg.errors.UniqueViolation):
        await postgres_store.insert(replace(record, subject="someone-else"))


async def test_times_come_back_timezone_aware(postgres_store: PostgresSessionStore) -> None:
    record = make_record()
    await postgres_store.insert(record)

    stored = await postgres_store.get(record.id_hash)

    assert stored is not None
    assert stored.expires_at.utcoffset() is not None
    assert stored.expires_at == record.expires_at
