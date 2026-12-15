"""A user's own numbers, counted from their chats (ADR-0023): the store and the route."""

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from exhibition_assistant.config import Settings
from exhibition_assistant.db import create_pool
from exhibition_assistant.services import Services
from exhibition_assistant.workflow.store import Outcome, PostgresChatStore
from exhibition_assistant.workflow.user_stats import PostgresUserStats
from tests.fakes import (
    Clock,
    FakeProvider,
    MemorySessionStore,
    MemoryUserStats,
    make_services,
)
from tests.postgres import opened
from tests.test_auth_routes import sign_in
from tests.test_chat_store import make_chat, make_message

NOW = datetime(2026, 12, 12, 9, 30, tzinfo=UTC)


@pytest.fixture
async def stored(migrated_database: Settings) -> AsyncIterator[PostgresChatStore]:
    async with opened(create_pool(migrated_database)) as pool:
        async with pool.connection() as connection:
            await connection.execute("TRUNCATE app.chats, app.document_reviews CASCADE")
        yield PostgresChatStore(pool)


@pytest.fixture
async def stats(migrated_database: Settings) -> AsyncIterator[PostgresUserStats]:
    async with opened(create_pool(migrated_database)) as pool:
        yield PostgresUserStats(pool)


async def ask_at(  # noqa: PLR0913, PLR0917 - one stored question with what the stats count
    store: PostgresChatStore,
    subject: str,
    at: datetime,
    outcome: Outcome = "answered",
    duration_ms: int = 1000,
    tokens: tuple[int, int] = (100, 10),
) -> None:
    chat = make_chat(subject, at=at)
    await store.create_chat(chat)
    message = make_message(chat, 0)
    answered = outcome == "answered"
    message = replace(
        message,
        outcome=outcome,
        answer=message.answer if answered else None,
        sources=message.sources if answered else (),
        blocked_reason="misquoted" if outcome == "blocked" else None,
        duration_ms=duration_ms,
        input_tokens=tokens[0],
        output_tokens=tokens[1],
        created_at=at,
    )
    await store.save_turn(message, [], [])


@pytest.mark.anyio
async def test_a_user_sees_only_their_own_questions_of_the_period(
    stored: PostgresChatStore, stats: PostgresUserStats
) -> None:
    await ask_at(stored, "anna", NOW - timedelta(days=1), duration_ms=1000, tokens=(100, 10))
    await ask_at(stored, "anna", NOW - timedelta(days=1), "no_answer", 3000, (50, 2))
    await ask_at(stored, "anna", NOW - timedelta(hours=2), "blocked", 2000, (80, 20))
    await ask_at(stored, "anna", NOW - timedelta(days=9))  # before the period
    await ask_at(stored, "bohdan", NOW - timedelta(hours=1))  # another user

    report = await stats.report("anna", 7, NOW)

    assert report["days"] == 7
    assert report["bucket"] == "day"
    assert report["summary"] == {
        "questions": 3,
        "answered": 1,
        "no_answer": 1,
        "blocked": 1,
        "i_dont_know_rate": 0.6667,
        "average_ms": 2000,
        "p95_ms": 2900,
        "input_tokens": 230,
        "output_tokens": 32,
    }
    timeline = report["timeline"]
    assert len(timeline) == 8  # the start day, six days between, today
    assert all(bucket["start"].endswith("T00:00:00+00:00") for bucket in timeline)
    assert [bucket["questions"] for bucket in timeline] == [0, 0, 0, 0, 0, 0, 2, 1]
    assert timeline[0]["average_ms"] is None
    assert timeline[0]["i_dont_know_rate"] is None


@pytest.mark.anyio
async def test_the_last_day_comes_by_the_hour(
    stored: PostgresChatStore, stats: PostgresUserStats
) -> None:
    await ask_at(stored, "anna", NOW - timedelta(minutes=10))

    report = await stats.report("anna", 1, NOW)

    assert report["bucket"] == "hour"
    assert len(report["timeline"]) == 25
    assert report["timeline"][-1]["questions"] == 1


@pytest.mark.anyio
async def test_a_user_without_questions_gets_zeros(stats: PostgresUserStats) -> None:
    summary = (await stats.report("nobody", 90, NOW))["summary"]

    assert summary["questions"] == 0
    assert summary["i_dont_know_rate"] is None
    assert summary["average_ms"] is None


# The route


@pytest.fixture
def user_stats() -> MemoryUserStats:
    return MemoryUserStats()


@pytest.fixture
def services(
    settings: Settings,
    provider: FakeProvider,
    store: MemorySessionStore,
    clock: Clock,
    user_stats: MemoryUserStats,
) -> Services:
    return make_services(settings, provider, store, clock, user_stats=user_stats)


def test_a_signed_in_user_reads_their_own_numbers_only(
    client: TestClient, provider: FakeProvider, user_stats: MemoryUserStats
) -> None:
    sign_in(client, provider, "bohdan")

    response = client.get("/api/me/stats", params={"days": 30})

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    [(subject, days)] = user_stats.asked
    assert days == 30
    assert subject == provider.users["bohdan"].subject


def test_the_numbers_need_a_session_and_a_sensible_period(
    client: TestClient, provider: FakeProvider
) -> None:
    assert client.get("/api/me/stats").status_code == 401
    sign_in(client, provider)
    assert client.get("/api/me/stats", params={"days": 0}).status_code == 422
    assert client.get("/api/me/stats", params={"days": 91}).status_code == 422
    assert client.get("/api/me/stats", params={"subject": "someone-else"}).status_code == 200
