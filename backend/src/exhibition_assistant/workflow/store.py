"""Chats, their masked messages and sealed placeholders, kept in Postgres (migration 0003).

An answer also keeps its user's rating, thumbs up or down (migration 0007, ADR-0024), and each
turn the ID of the trace that answered it, when traces are exported (migration 0009, ADR-0032).
"""

from collections.abc import Mapping, Sequence
from dataclasses import field
from datetime import datetime
from typing import Any, Final, Literal, Protocol
from uuid import UUID

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool
from pydantic.dataclasses import dataclass

from exhibition_assistant.privacy.placeholders import SealedPlaceholder

Outcome = Literal["answered", "no_answer", "blocked"]
ReviewReason = Literal["rejected_tool_request", "blocked_answer"]
Rating = Literal["up", "down"]
# What rating a message came to: rated, no such message in the chat, or not an answer.
RateResult = Literal["rated", "not_found", "not_an_answer"]
MAX_CHATS_LISTED: Final = 50


@dataclass(frozen=True, slots=True)
class Chat:
    id: UUID
    subject: str = field(repr=False)
    venues: tuple[str, ...]
    created_at: datetime
    updated_at: datetime
    title: str | None = None  # the masked first question, when listed


@dataclass(frozen=True, slots=True)
class StoredMessage:
    id: UUID
    chat_id: UUID
    question: str  # masked
    answer: str | None  # masked; only when the outcome is "answered"
    outcome: Outcome
    blocked_reason: str | None
    sources: tuple[Mapping[str, Any], ...]  # the cited sources, without their text
    tool: str | None
    tool_outcome: str | None
    tool_requests: int
    tool_rejections: int
    provider: str
    models: Mapping[str, str]
    prompt_version: str
    input_tokens: int
    output_tokens: int
    duration_ms: int
    created_at: datetime
    rating: Rating | None = None  # the user's own; answers only
    trace_id: str | None = None  # of the request that answered it, when traces are exported


@dataclass(frozen=True, slots=True)
class ReviewFlag:
    document_id: str
    version: int
    reason: ReviewReason


class ChatStore(Protocol):
    async def create_chat(self, chat: Chat) -> None: ...

    async def get_chat(self, chat_id: UUID, subject: str) -> Chat | None: ...

    async def list_chats(self, subject: str, limit: int = MAX_CHATS_LISTED) -> list[Chat]: ...

    async def delete_chat(self, chat_id: UUID, subject: str) -> bool: ...

    async def claim(self, chat_id: UUID, now: datetime, until: datetime) -> bool:
        """Mark the chat busy unless another question is being answered in it."""
        ...

    async def release(self, chat_id: UUID) -> None: ...

    async def is_busy(self, chat_id: UUID, now: datetime) -> bool: ...

    async def placeholders(
        self, chat_ids: Sequence[UUID]
    ) -> dict[UUID, list[SealedPlaceholder]]: ...

    async def messages(self, chat_id: UUID, *, last: int | None = None) -> list[StoredMessage]:
        """Messages oldest first; with ``last``, only the newest ``last`` of them."""
        ...

    async def save_turn(
        self,
        message: StoredMessage,
        placeholders: Sequence[SealedPlaceholder],
        reviews: Sequence[ReviewFlag],
    ) -> None:
        """Store one answered question, its new placeholders and review flags together.

        Saving the same message again changes nothing.
        """
        ...

    async def rate(
        self, chat_id: UUID, message_id: UUID, rating: Rating | None
    ) -> tuple[RateResult, str | None]:
        """Set or take back the rating of an answer in this chat; once rated, also the trace ID
        of the answer, if it has one."""
        ...


_MESSAGE_COLUMNS: Final = (
    "id, chat_id, question, answer, outcome, blocked_reason, sources, tool, tool_outcome,"
    " tool_requests, tool_rejections, provider, models, prompt_version, input_tokens,"
    " output_tokens, duration_ms, created_at, trace_id"
)
_SELECT_MESSAGE: Final = f"{_MESSAGE_COLUMNS}, rating"
_RATING_VALUES: Final[dict[Rating, int]] = {"up": 1, "down": -1}
_RATINGS: Final[dict[int, Rating]] = {value: name for name, value in _RATING_VALUES.items()}


class PostgresChatStore:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def create_chat(self, chat: Chat) -> None:
        async with self._pool.connection() as connection:
            await connection.execute(
                "INSERT INTO app.chats (id, subject, venues, created_at, updated_at)"
                " VALUES (%s, %s, %s, %s, %s)",
                (chat.id, chat.subject, list(chat.venues), chat.created_at, chat.updated_at),
            )

    async def get_chat(self, chat_id: UUID, subject: str) -> Chat | None:
        async with self._pool.connection() as connection:
            cursor = await connection.execute(
                "SELECT id, subject, venues, created_at, updated_at FROM app.chats"
                " WHERE id = %s AND subject = %s",
                (chat_id, subject),
            )
            row = await cursor.fetchone()
        return None if row is None else _chat(row)

    async def list_chats(self, subject: str, limit: int = MAX_CHATS_LISTED) -> list[Chat]:
        async with self._pool.connection() as connection:
            cursor = await connection.execute(
                """
                SELECT c.id, c.subject, c.venues, c.created_at, c.updated_at,
                       (SELECT m.question FROM app.chat_messages m WHERE m.chat_id = c.id
                        ORDER BY m.created_at, m.id LIMIT 1)
                FROM app.chats c
                WHERE c.subject = %s
                ORDER BY c.updated_at DESC, c.id
                LIMIT %s
                """,
                (subject, limit),
            )
            rows = await cursor.fetchall()
        return [_chat(row) for row in rows]

    async def delete_chat(self, chat_id: UUID, subject: str) -> bool:
        async with self._pool.connection() as connection:
            cursor = await connection.execute(
                "DELETE FROM app.chats WHERE id = %s AND subject = %s", (chat_id, subject)
            )
            return cursor.rowcount == 1

    async def claim(self, chat_id: UUID, now: datetime, until: datetime) -> bool:
        async with self._pool.connection() as connection:
            cursor = await connection.execute(
                "UPDATE app.chats SET busy_until = %s"
                " WHERE id = %s AND (busy_until IS NULL OR busy_until <= %s)",
                (until, chat_id, now),
            )
            return cursor.rowcount == 1

    async def release(self, chat_id: UUID) -> None:
        async with self._pool.connection() as connection:
            await connection.execute(
                "UPDATE app.chats SET busy_until = NULL WHERE id = %s", (chat_id,)
            )

    async def is_busy(self, chat_id: UUID, now: datetime) -> bool:
        async with self._pool.connection() as connection:
            cursor = await connection.execute(
                "SELECT 1 FROM app.chats WHERE id = %s AND busy_until > %s", (chat_id, now)
            )
            return await cursor.fetchone() is not None

    async def placeholders(self, chat_ids: Sequence[UUID]) -> dict[UUID, list[SealedPlaceholder]]:
        found: dict[UUID, list[SealedPlaceholder]] = {chat_id: [] for chat_id in chat_ids}
        if not chat_ids:
            return found
        async with self._pool.connection() as connection:
            cursor = await connection.execute(
                "SELECT chat_id, tag, entity, sealed_value FROM app.chat_placeholders"
                " WHERE chat_id = ANY(%s) ORDER BY chat_id, created_at, tag",
                (list(chat_ids),),
            )
            for chat_id, tag, entity, sealed in await cursor.fetchall():
                found[chat_id].append(
                    SealedPlaceholder(tag=tag, entity=entity, sealed_value=bytes(sealed))
                )
        return found

    async def messages(self, chat_id: UUID, *, last: int | None = None) -> list[StoredMessage]:
        query = (
            f"SELECT {_SELECT_MESSAGE} FROM app.chat_messages WHERE chat_id = %s"  # noqa: S608
            " ORDER BY created_at DESC, id DESC"
        )
        parameters: tuple[Any, ...] = (chat_id,)
        if last is not None:
            query += " LIMIT %s"
            parameters = (chat_id, last)
        async with self._pool.connection() as connection:
            cursor = connection.cursor(row_factory=dict_row)
            await cursor.execute(query, parameters)
            rows = await cursor.fetchall()
        return [_message(row) for row in reversed(rows)]

    async def save_turn(
        self,
        message: StoredMessage,
        placeholders: Sequence[SealedPlaceholder],
        reviews: Sequence[ReviewFlag],
    ) -> None:
        async with self._pool.connection() as connection, connection.transaction():
            cursor = connection.cursor()
            await cursor.execute(
                f"INSERT INTO app.chat_messages ({_MESSAGE_COLUMNS})"  # noqa: S608
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
                " %s)"
                " ON CONFLICT (id) DO NOTHING",
                (
                    message.id, message.chat_id, message.question, message.answer,
                    message.outcome, message.blocked_reason, Jsonb(list(message.sources)),
                    message.tool, message.tool_outcome, message.tool_requests,
                    message.tool_rejections, message.provider, Jsonb(dict(message.models)),
                    message.prompt_version, message.input_tokens, message.output_tokens,
                    message.duration_ms, message.created_at, message.trace_id,
                ),
            )  # fmt: skip
            if cursor.rowcount == 0:
                return
            if placeholders:
                await cursor.executemany(
                    "INSERT INTO app.chat_placeholders"
                    " (chat_id, tag, entity, sealed_value, created_at)"
                    " VALUES (%s, %s, %s, %s, %s)",
                    [
                        (message.chat_id, p.tag, p.entity, p.sealed_value, message.created_at)
                        for p in placeholders
                    ],
                )
            if reviews:
                await cursor.executemany(
                    "INSERT INTO app.document_reviews"
                    " (document_id, version, reason, message_id, created_at)"
                    " VALUES (%s, %s, %s, %s, %s)",
                    [
                        (r.document_id, r.version, r.reason, message.id, message.created_at)
                        for r in reviews
                    ],
                )
            await cursor.execute(
                "UPDATE app.chats SET updated_at = GREATEST(updated_at, %s) WHERE id = %s",
                (message.created_at, message.chat_id),
            )

    async def rate(
        self, chat_id: UUID, message_id: UUID, rating: Rating | None
    ) -> tuple[RateResult, str | None]:
        value = None if rating is None else _RATING_VALUES[rating]
        async with self._pool.connection() as connection:
            cursor = await connection.execute(
                "UPDATE app.chat_messages SET rating = %s"
                " WHERE id = %s AND chat_id = %s AND outcome = 'answered' RETURNING trace_id",
                (value, message_id, chat_id),
            )
            row = await cursor.fetchone()
            if row is not None:
                return "rated", row[0]
            cursor = await connection.execute(
                "SELECT 1 FROM app.chat_messages WHERE id = %s AND chat_id = %s",
                (message_id, chat_id),
            )
            found = await cursor.fetchone() is not None
            return ("not_an_answer" if found else "not_found"), None


def _chat(row: Sequence[Any]) -> Chat:
    """A chat from its columns in field order; the title only when listed."""
    chat_id, subject, venues, *times_and_title = row
    return Chat(chat_id, subject, tuple(venues), *times_and_title)


def _message(row: Mapping[str, Any]) -> StoredMessage:
    return StoredMessage(
        id=row["id"],
        chat_id=row["chat_id"],
        question=row["question"],
        answer=row["answer"],
        outcome=row["outcome"],
        blocked_reason=row["blocked_reason"],
        sources=tuple(row["sources"]),
        tool=row["tool"],
        tool_outcome=row["tool_outcome"],
        tool_requests=row["tool_requests"],
        tool_rejections=row["tool_rejections"],
        provider=row["provider"],
        models=dict(row["models"]),
        prompt_version=row["prompt_version"],
        input_tokens=row["input_tokens"],
        output_tokens=row["output_tokens"],
        duration_ms=row["duration_ms"],
        created_at=row["created_at"],
        rating=None if row["rating"] is None else _RATINGS[row["rating"]],
        trace_id=row["trace_id"],
    )
