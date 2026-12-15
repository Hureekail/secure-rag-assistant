"""Server-side session records and their store.

The store sees only the SHA-256 hash of a session ID and sealed tokens; see migration 0001.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from psycopg_pool import AsyncConnectionPool


@dataclass(frozen=True, slots=True)
class SessionRecord:
    id_hash: bytes
    subject: str
    username: str
    venues: tuple[str, ...]
    tools: tuple[str, ...]
    csrf_token: str
    sealed_tokens: bytes
    tokens_expire_at: datetime
    created_at: datetime
    last_seen_at: datetime
    expires_at: datetime
    roles: tuple[str, ...] = ()


class SessionStore(Protocol):
    async def insert(self, record: SessionRecord) -> None: ...

    async def get(self, id_hash: bytes) -> SessionRecord | None: ...

    async def update_tokens(self, record: SessionRecord) -> None:
        """Store the record's venues, tools, roles and tokens; nothing else of it changes."""

    async def touch(self, id_hash: bytes, seen_at: datetime) -> None: ...

    async def delete(self, id_hash: bytes) -> None: ...

    async def delete_expired(self, now: datetime, idle: timedelta) -> int: ...


_INSERT = """
    INSERT INTO app.sessions (
        id_hash, subject, username, venues, tools, csrf_token, sealed_tokens,
        tokens_expire_at, created_at, last_seen_at, expires_at, roles
    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
"""
_SELECT = """
    SELECT id_hash, subject, username, venues, tools, csrf_token, sealed_tokens,
           tokens_expire_at, created_at, last_seen_at, expires_at, roles
    FROM app.sessions
    WHERE id_hash = %s
"""
_UPDATE_TOKENS = """
    UPDATE app.sessions
    SET venues = %s, tools = %s, roles = %s, sealed_tokens = %s, tokens_expire_at = %s
    WHERE id_hash = %s
"""
_TOUCH = """
    UPDATE app.sessions SET last_seen_at = %s WHERE id_hash = %s AND last_seen_at < %s
"""
_DELETE = "DELETE FROM app.sessions WHERE id_hash = %s"
_DELETE_EXPIRED = "DELETE FROM app.sessions WHERE expires_at <= %s OR last_seen_at <= %s"


class PostgresSessionStore:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def insert(self, record: SessionRecord) -> None:
        async with self._pool.connection() as connection:
            await connection.execute(
                _INSERT,
                (
                    record.id_hash,
                    record.subject,
                    record.username,
                    list(record.venues),
                    list(record.tools),
                    record.csrf_token,
                    record.sealed_tokens,
                    record.tokens_expire_at,
                    record.created_at,
                    record.last_seen_at,
                    record.expires_at,
                    list(record.roles),
                ),
            )

    async def get(self, id_hash: bytes) -> SessionRecord | None:
        async with self._pool.connection() as connection:
            cursor = await connection.execute(_SELECT, (id_hash,))
            row = await cursor.fetchone()
        if row is None:
            return None
        return SessionRecord(
            id_hash=bytes(row[0]),
            subject=row[1],
            username=row[2],
            venues=tuple(row[3]),
            tools=tuple(row[4]),
            csrf_token=row[5],
            sealed_tokens=bytes(row[6]),
            tokens_expire_at=row[7],
            created_at=row[8],
            last_seen_at=row[9],
            expires_at=row[10],
            roles=tuple(row[11]),
        )

    async def update_tokens(self, record: SessionRecord) -> None:
        access = (list(record.venues), list(record.tools), list(record.roles))
        tokens = (record.sealed_tokens, record.tokens_expire_at)
        async with self._pool.connection() as connection:
            await connection.execute(_UPDATE_TOKENS, (*access, *tokens, record.id_hash))

    async def touch(self, id_hash: bytes, seen_at: datetime) -> None:
        async with self._pool.connection() as connection:
            await connection.execute(_TOUCH, (seen_at, id_hash, seen_at))

    async def delete(self, id_hash: bytes) -> None:
        async with self._pool.connection() as connection:
            await connection.execute(_DELETE, (id_hash,))

    async def delete_expired(self, now: datetime, idle: timedelta) -> int:
        async with self._pool.connection() as connection:
            cursor = await connection.execute(_DELETE_EXPIRED, (now, now - idle))
            return cursor.rowcount
