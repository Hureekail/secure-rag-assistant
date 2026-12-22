"""The chat store's contract, checked against Postgres and the in-memory fake alike."""

import secrets
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import psycopg
import pytest

from exhibition_assistant.config import Settings
from exhibition_assistant.db import create_pool
from exhibition_assistant.privacy.masking import PHONE
from exhibition_assistant.privacy.placeholders import SealedPlaceholder
from exhibition_assistant.workflow.store import (
    Chat,
    ChatStore,
    PostgresChatStore,
    ReviewFlag,
    StoredMessage,
)
from tests.fakes import MemoryChatStore
from tests.postgres import opened

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)


@pytest.fixture(params=["memory", "postgres"])
async def chat_store(request: pytest.FixtureRequest) -> AsyncIterator[ChatStore]:
    """The in-memory fake used by the workflow tests must behave like Postgres."""
    if request.param == "memory":
        yield MemoryChatStore()
        return
    settings: Settings = request.getfixturevalue("migrated_database")
    async with opened(create_pool(settings)) as pool:
        async with pool.connection() as connection:
            await connection.execute("TRUNCATE app.chats, app.document_reviews CASCADE")
        yield PostgresChatStore(pool)


def make_chat(
    subject: str = "anna", *, at: datetime = NOW, venues: tuple[str, ...] = ("A",)
) -> Chat:
    return Chat(id=uuid4(), subject=subject, venues=venues, created_at=at, updated_at=at)


def make_message(chat: Chat, number: int, **changes: Any) -> StoredMessage:
    message = StoredMessage(
        id=uuid4(),
        chat_id=chat.id,
        question=f"Question {number} from [PHONE_1]?",
        answer=f"Answer {number}. [S1]",
        outcome="answered",
        blocked_reason=None,
        sources=({"id": "S1", "kind": "document", "document_id": "DOC-A-HANDLING", "version": 2},),
        tool="get_exhibit",
        tool_outcome="found",
        tool_requests=1,
        tool_rejections=0,
        provider="simulated",
        models={"tool_choice": "small", "answer": "large"},
        prompt_version="v1",
        input_tokens=100 + number,
        output_tokens=10,
        duration_ms=42,
        created_at=chat.created_at + timedelta(minutes=number),
    )
    return replace(message, **changes)


def sealed(tag: str = "[PHONE_1]") -> SealedPlaceholder:
    return SealedPlaceholder(tag=tag, entity=PHONE, sealed_value=secrets.token_bytes(40))


async def test_a_chat_belongs_to_its_user(chat_store: ChatStore) -> None:
    chat = make_chat()
    await chat_store.create_chat(chat)

    assert await chat_store.get_chat(chat.id, "anna") == chat
    assert await chat_store.get_chat(chat.id, "bohdan") is None
    assert await chat_store.get_chat(uuid4(), "anna") is None
    assert not await chat_store.delete_chat(chat.id, "bohdan")
    assert await chat_store.delete_chat(chat.id, "anna")
    assert await chat_store.get_chat(chat.id, "anna") is None


async def test_chats_are_listed_newest_first_with_their_first_question(
    chat_store: ChatStore,
) -> None:
    older, newer, empty = make_chat(), make_chat(at=NOW + timedelta(hours=1)), make_chat()
    for chat in (older, newer, empty):
        await chat_store.create_chat(chat)
    await chat_store.create_chat(make_chat("bohdan", venues=("B",)))
    await chat_store.save_turn(make_message(older, 1), [], [])
    await chat_store.save_turn(make_message(older, 120), [], [])  # two hours later

    listed = await chat_store.list_chats("anna")

    assert [(c.id, c.title) for c in listed] == [
        (older.id, "Question 1 from [PHONE_1]?"),
        (newer.id, None),
        (empty.id, None),
    ]
    assert listed[0].updated_at == NOW + timedelta(minutes=120)
    assert len(await chat_store.list_chats("anna", limit=2)) == 2


async def test_one_question_at_a_time(chat_store: ChatStore) -> None:
    chat = make_chat()
    await chat_store.create_chat(chat)
    until = NOW + timedelta(minutes=3)

    assert await chat_store.claim(chat.id, NOW, until)
    assert not await chat_store.claim(chat.id, NOW + timedelta(minutes=1), until)
    assert await chat_store.claim(chat.id, until, until + timedelta(minutes=3))  # ran out
    await chat_store.release(chat.id)
    assert await chat_store.claim(chat.id, NOW, until)
    assert not await chat_store.claim(uuid4(), NOW, until)


async def test_a_turn_stores_its_message_placeholders_and_reviews(chat_store: ChatStore) -> None:
    chat = make_chat()
    await chat_store.create_chat(chat)
    messages = [make_message(chat, number) for number in range(1, 5)]
    blocked = make_message(
        chat, 5, answer=None, outcome="blocked", blocked_reason="link", sources=(), tool=None
    )

    await chat_store.save_turn(messages[0], [sealed("[PHONE_1]")], [])
    for message in messages[1:]:
        await chat_store.save_turn(message, [], [])
    await chat_store.save_turn(
        blocked, [sealed("[PHONE_2]")], [ReviewFlag("DOC-A-LOADING-DOCK", 1, "blocked_answer")]
    )

    assert await chat_store.messages(chat.id) == [*messages, blocked]
    assert await chat_store.messages(chat.id, last=3) == [messages[2], messages[3], blocked]
    assert await chat_store.messages(chat.id, last=0) == []
    placeholders = await chat_store.placeholders([chat.id, uuid4()])
    assert [p.tag for p in placeholders[chat.id]] == ["[PHONE_1]", "[PHONE_2]"]
    assert list(placeholders.values())[1] == []


async def test_a_placeholder_tag_is_stored_once_per_chat(chat_store: ChatStore) -> None:
    chat, other = make_chat(), make_chat()
    await chat_store.create_chat(chat)
    await chat_store.create_chat(other)
    await chat_store.save_turn(make_message(chat, 1), [sealed()], [])
    await chat_store.save_turn(make_message(other, 1), [sealed()], [])  # another chat: fine

    with pytest.raises((psycopg.errors.UniqueViolation, AssertionError)):
        await chat_store.save_turn(make_message(chat, 2), [sealed()], [])

    assert len(await chat_store.messages(chat.id)) == 1  # the turn was not half stored


async def test_review_flags_outlive_their_chat(migrated_database: Settings) -> None:
    async with opened(create_pool(migrated_database)) as pool:
        store = PostgresChatStore(pool)
        chat = make_chat()
        await store.create_chat(chat)
        message = make_message(chat, 1, answer=None, outcome="blocked", blocked_reason="markup")
        flags = [
            ReviewFlag("DOC-A-LOADING-DOCK", 1, "blocked_answer"),
            ReviewFlag("DOC-A-LOADING-DOCK", 1, "rejected_tool_request"),
        ]
        await store.save_turn(message, [sealed()], flags)

        await store.delete_chat(chat.id, "anna")

        async with pool.connection() as connection:
            cursor = await connection.execute(
                "SELECT document_id, version, reason, message_id, reviewed_at"
                " FROM app.document_reviews WHERE document_id = 'DOC-A-LOADING-DOCK'"
                " AND created_at = %s ORDER BY reason",
                (message.created_at,),
            )
            rows = await cursor.fetchall()
            left = await connection.execute(
                "SELECT count(*) FROM app.chat_placeholders WHERE chat_id = %s", (chat.id,)
            )
            assert await left.fetchone() == (0,)
    assert rows == [
        ("DOC-A-LOADING-DOCK", 1, "blocked_answer", None, None),
        ("DOC-A-LOADING-DOCK", 1, "rejected_tool_request", None, None),
    ]


async def test_an_answer_keeps_its_users_rating_until_taken_back(chat_store: ChatStore) -> None:
    chat = make_chat()
    await chat_store.create_chat(chat)
    answer = make_message(chat, 1)
    await chat_store.save_turn(answer, [], [])
    assert [message.rating for message in await chat_store.messages(chat.id)] == [None]

    for rating in ("up", "down", None):
        assert await chat_store.rate(chat.id, answer.id, rating) == ("rated", None)
        assert [message.rating for message in await chat_store.messages(chat.id)] == [rating]


async def test_a_turn_keeps_its_trace_and_a_rating_returns_it(chat_store: ChatStore) -> None:
    chat = make_chat()
    await chat_store.create_chat(chat)
    trace_id = "4bf92f3577b34da6a3ce929d0e0e4736"
    answer = replace(make_message(chat, 1), trace_id=trace_id)
    await chat_store.save_turn(answer, [], [])

    assert [message.trace_id for message in await chat_store.messages(chat.id)] == [trace_id]
    assert await chat_store.rate(chat.id, answer.id, "down") == ("rated", trace_id)


async def test_only_an_answer_of_the_chat_can_be_rated(chat_store: ChatStore) -> None:
    chat, other = make_chat(), make_chat()
    await chat_store.create_chat(chat)
    await chat_store.create_chat(other)
    unknown = make_message(chat, 1, answer=None, outcome="no_answer", sources=())
    blocked = make_message(chat, 2, answer=None, outcome="blocked", blocked_reason="link")
    elsewhere = make_message(other, 1)
    for message in (unknown, blocked, elsewhere):
        await chat_store.save_turn(message, [], [])

    assert await chat_store.rate(chat.id, unknown.id, "down") == ("not_an_answer", None)
    assert await chat_store.rate(chat.id, blocked.id, "down") == ("not_an_answer", None)
    assert await chat_store.rate(chat.id, elsewhere.id, "up") == ("not_found", None)
    assert await chat_store.rate(chat.id, uuid4(), "up") == ("not_found", None)
    stored = [*await chat_store.messages(chat.id), *await chat_store.messages(other.id)]
    assert [message.rating for message in stored] == [None, None, None]


async def test_a_chat_is_busy_until_its_claim_ends(chat_store: ChatStore) -> None:
    chat = make_chat()
    await chat_store.create_chat(chat)
    until = NOW + timedelta(minutes=3)
    assert not await chat_store.is_busy(chat.id, NOW)

    await chat_store.claim(chat.id, NOW, until)
    assert await chat_store.is_busy(chat.id, NOW)
    assert not await chat_store.is_busy(chat.id, until)

    await chat_store.release(chat.id)
    assert not await chat_store.is_busy(chat.id, NOW)


async def test_saving_the_same_answer_again_changes_nothing(chat_store: ChatStore) -> None:
    chat = make_chat()
    await chat_store.create_chat(chat)
    message = make_message(chat, 1)
    review = ReviewFlag("DOC-A-HANDLING", 2, "blocked_answer")

    for answer in (message, replace(message, answer="Another answer. [S1]")):
        await chat_store.save_turn(answer, [sealed("[PHONE_1]")], [review])

    assert await chat_store.messages(chat.id) == [message]
    assert len((await chat_store.placeholders([chat.id]))[chat.id]) == 1
