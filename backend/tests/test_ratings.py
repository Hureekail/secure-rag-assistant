"""Answer ratings counted for the admin page (ADR-0024): answers of a window and their thumbs."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest

from exhibition_assistant.config import Settings
from exhibition_assistant.db import create_pool
from exhibition_assistant.workflow.metrics import MetricsFilter, QuestionOutcome
from exhibition_assistant.workflow.ratings import PostgresRatingCounts
from exhibition_assistant.workflow.store import PostgresChatStore
from tests.postgres import opened
from tests.test_chat_store import make_chat, make_message

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


@pytest.fixture
async def stores(
    migrated_database: Settings,
) -> AsyncIterator[tuple[PostgresChatStore, PostgresRatingCounts]]:
    async with opened(create_pool(migrated_database)) as pool:
        async with pool.connection() as connection:
            await connection.execute("TRUNCATE app.chats, app.document_reviews CASCADE")
        yield PostgresChatStore(pool), PostgresRatingCounts(pool)


async def test_answers_and_their_ratings_are_counted_by_window_venue_and_outcome(
    stores: tuple[PostgresChatStore, PostgresRatingCounts],
) -> None:
    chats, ratings = stores
    yesterday = NOW - timedelta(days=1)
    anna = make_chat("anna", at=yesterday, venues=("A",))
    claire = make_chat("claire", at=yesterday, venues=("A", "C"))
    bohdan = make_chat("bohdan", at=yesterday, venues=("B",))
    earlier = make_chat("anna", at=NOW - timedelta(days=10), venues=("A",))
    for chat in (anna, claire, bohdan, earlier):
        await chats.create_chat(chat)
    helpful = make_message(anna, 1)
    unknown = make_message(anna, 2, answer=None, outcome="no_answer")
    not_helpful = make_message(claire, 1)
    unrated = make_message(bohdan, 1)
    old = make_message(earlier, 1)
    for message in (helpful, unknown, not_helpful, unrated, old):
        await chats.save_turn(message, [], [])
    await chats.rate(anna.id, helpful.id, "up")
    await chats.rate(claire.id, not_helpful.id, "down")
    await chats.rate(earlier.id, old.id, "up")

    assert await ratings.counts(7, NOW) == {"answers": 3, "helpful": 1, "not_helpful": 1}
    assert await ratings.counts(30, NOW) == {"answers": 4, "helpful": 2, "not_helpful": 1}
    # A chat over several venues counts for each of them, as the metrics do.
    assert await ratings.counts(7, NOW, filters=MetricsFilter(venue="A")) == {
        "answers": 2,
        "helpful": 1,
        "not_helpful": 1,
    }
    assert await ratings.counts(7, NOW, filters=MetricsFilter(venue="C")) == {
        "answers": 1,
        "helpful": 0,
        "not_helpful": 1,
    }
    answered = MetricsFilter(outcome="answered")
    assert await ratings.counts(7, NOW, filters=answered) == await ratings.counts(7, NOW)
    # Only answers can be rated.
    others: tuple[QuestionOutcome, ...] = ("no_answer", "blocked", "failed")
    for outcome in others:
        assert await ratings.counts(7, NOW, filters=MetricsFilter(outcome=outcome)) == {
            "answers": 0,
            "helpful": 0,
            "not_helpful": 0,
        }


async def test_an_empty_window_counts_nothing(
    stores: tuple[PostgresChatStore, PostgresRatingCounts],
) -> None:
    _, ratings = stores

    assert await ratings.counts(1, NOW) == {"answers": 0, "helpful": 0, "not_helpful": 0}
