"""Question metrics in Postgres and the admin report built from them (ADR-0020)."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import psycopg
import pytest

from exhibition_assistant.config import Settings
from exhibition_assistant.db import connection_string, create_pool
from exhibition_assistant.llm.calls import ModelCall
from exhibition_assistant.workflow.metrics import (
    MetricsFilter,
    PostgresMetricsStore,
    QuestionMetrics,
)
from tests.postgres import opened

pytestmark = pytest.mark.anyio

# 18:00 UTC on 12 December is 10:00 in Pacific time: the quota day began at 08:00 UTC.
NOW = datetime(2026, 12, 12, 18, 0, tzinfo=UTC)
LIMITS = {"answer-model": 20}


@pytest.fixture
async def metrics(migrated_database: Settings) -> AsyncIterator[PostgresMetricsStore]:
    async with opened(create_pool(migrated_database)) as pool:
        async with pool.connection() as connection:
            await connection.execute("TRUNCATE app.question_metrics CASCADE")
        yield PostgresMetricsStore(pool)


def tool_choice(tokens: int = 100) -> ModelCall:
    return ModelCall(
        "tool_choice", "tool-model", "ok", 1, 400.0, input_tokens=tokens, output_tokens=2
    )


def answered_by_fallback() -> tuple[ModelCall, ...]:
    return (
        tool_choice(),
        ModelCall("answer", "answer-model", "rate_limited", 1, 100.0, status=429),
        ModelCall(
            "answer",
            "fallback-model",
            "ok",
            1,
            700.0,
            fallback=True,
            input_tokens=1400,
            output_tokens=40,
        ),
    )


def question(at: datetime, **changes: Any) -> QuestionMetrics:
    values: dict[str, Any] = {
        "id": uuid4(),
        "created_at": at,
        "venues": ("A",),
        "outcome": "answered",
        "total_ms": 1300,
        "prompt_version": "v2",
        "steps_ms": {"clean": 40, "search": 60, "tool_choice": 400, "answer": 800, "check": 1},
        "calls": answered_by_fallback(),
        "passages": 5,
    }
    values.update(changes)
    return QuestionMetrics(**values)


async def test_a_question_and_its_calls_are_stored_without_text(
    metrics: PostgresMetricsStore, migrated_database: Settings
) -> None:
    saved = question(NOW - timedelta(hours=1))

    await metrics.save(saved)

    with psycopg.connect(connection_string(migrated_database)) as connection:
        row = connection.execute(
            "SELECT outcome, clean_ms, lookup_ms, total_ms, input_tokens, output_tokens"
            " FROM app.question_metrics"
        ).fetchone()
        calls = connection.execute(
            "SELECT ordinal, model, outcome, status, fallback FROM app.model_calls ORDER BY ordinal"
        ).fetchall()
    assert row == ("answered", 40, None, 1300, 1500, 42)
    assert calls == [
        (1, "tool-model", "ok", None, False),
        (2, "answer-model", "rate_limited", 429, False),
        (3, "fallback-model", "ok", None, True),
    ]


async def save_week(metrics: PostgresMetricsStore) -> dict[str, QuestionMetrics]:
    """Questions of the week before ``NOW``, and one before it."""
    saved = {
        # 18:00 UTC yesterday: in the week, but before today's quota day.
        "yesterday": question(NOW - timedelta(days=1)),
        "answered": question(NOW - timedelta(hours=2)),
        "no_answer": question(
            NOW - timedelta(hours=1), outcome="no_answer", calls=(tool_choice(),)
        ),
        "blocked": question(NOW - timedelta(minutes=30), outcome="blocked", reason="no_citation"),
        "failed": question(
            NOW - timedelta(minutes=10),
            outcome="failed",
            reason="model_busy",
            total_ms=9000,
            steps_ms={"clean": 30, "search": 50},
            calls=(),
        ),
        "venue_b": question(
            NOW - timedelta(hours=6), venues=("B",), total_ms=2000, calls=(tool_choice(),)
        ),
        "two_venues": question(
            NOW - timedelta(days=2, hours=9),
            venues=("A", "C"),
            outcome="failed",
            reason="timeout",
            calls=(),
        ),
        "last_month": question(NOW - timedelta(days=10)),
    }
    for metrics_row in saved.values():
        await metrics.save(metrics_row)
    return saved


async def test_the_report_counts_outcomes_steps_tokens_and_the_days_requests(
    metrics: PostgresMetricsStore,
) -> None:
    await save_week(metrics)

    report = await metrics.report(7, NOW, LIMITS)

    assert (report["days"], report["bucket"], report["filters"]) == (
        7,
        "day",
        {"venue": None, "outcome": None},
    )
    assert report["summary"] == {
        "questions": 7,
        "answered": 3,
        "no_answer": 1,
        "blocked": 1,
        "failed": 2,
        "i_dont_know_rate": 0.4,  # "I don't know" shown for 2 of the 5 replies
        "input_tokens": 3 * 1500 + 2 * 100,
        "output_tokens": 3 * 42 + 2 * 2,
        "weak_support": 0,
    }
    # One bucket per day, empty days included.
    assert [(day["start"], day["questions"]) for day in report["timeline"]] == [
        ("2026-12-05T00:00:00+00:00", 0),
        ("2026-12-06T00:00:00+00:00", 0),
        ("2026-12-07T00:00:00+00:00", 0),
        ("2026-12-08T00:00:00+00:00", 0),
        ("2026-12-09T00:00:00+00:00", 0),
        ("2026-12-10T00:00:00+00:00", 1),
        ("2026-12-11T00:00:00+00:00", 1),
        ("2026-12-12T00:00:00+00:00", 5),
    ]
    steps = {step["step"]: step for step in report["steps"]}
    assert steps["clean"]["runs"] == 7
    assert steps["lookup"] == {"step": "lookup", "runs": 0, "average_ms": None, "p95_ms": None}
    assert steps["total"]["p95_ms"] > steps["total"]["average_ms"]
    # A question asked for venues A and C counts for both.
    assert [(v["venue"], v["questions"], v["failed"]) for v in report["venues"]] == [
        ("A", 6, 2),
        ("B", 1, 0),
        ("C", 1, 1),
    ]
    assert report["venues"][1]["average_ms"] == 2000
    assert report["reasons"] == [
        {"outcome": "blocked", "reason": "no_citation", "questions": 1},
        {"outcome": "failed", "reason": "model_busy", "questions": 1},
        {"outcome": "failed", "reason": "timeout", "questions": 1},
    ]
    assert report["venues_seen"] == ["A", "B", "C"]
    answer_today = [
        row
        for row in report["models"]
        if row["day"] == "2026-12-12" and row["model"] == "answer-model"
    ]
    assert answer_today == [
        {
            "day": "2026-12-12",
            "model": "answer-model",
            "purpose": "answer",
            "requests": 2,
            "ok": 0,
            "rate_limited": 2,
            "skipped": 0,
            "failed": 0,
            "fallback_answers": 0,
            "input_tokens": 0,
            "output_tokens": 0,
        }
    ]
    assert [
        (row["model"], row["requests"], row["ok"], row["fallback_answers"], row["average_ms"])
        for row in report["model_totals"]
    ] == [
        ("tool-model", 5, 5, 0, 400),
        ("answer-model", 3, 0, 0, None),  # only refused: no time of an answer
        ("fallback-model", 3, 3, 3, 700),
    ]
    # The quota day began at midnight Pacific time: yesterday's 18:00 UTC is not in it.
    assert report["quota_day"] == [
        {"model": "answer-model", "requests": 2, "limit": 20},
        {"model": "fallback-model", "requests": 2, "limit": None},
        {"model": "tool-model", "requests": 4, "limit": None},
    ]
    assert report["slowest"][0]["total_ms"] == 9000
    assert report["slowest"][0]["steps_ms"] == {"clean": 30, "search": 50}
    assert report["slowest"][1]["venues"] == ["B"]
    assert [call["model"] for call in report["slowest"][2]["calls"]] == [
        "tool-model",
        "answer-model",
        "fallback-model",
    ]


async def test_a_filter_narrows_everything_but_the_providers_quota(
    metrics: PostgresMetricsStore,
) -> None:
    await save_week(metrics)
    everything = await metrics.report(7, NOW, LIMITS)

    venue_b = await metrics.report(7, NOW, LIMITS, filters=MetricsFilter(venue="B"))
    failed = await metrics.report(7, NOW, LIMITS, filters=MetricsFilter(outcome="failed"))
    failed_in_a = await metrics.report(
        7, NOW, LIMITS, filters=MetricsFilter(venue="A", outcome="failed")
    )

    assert venue_b["filters"] == {"venue": "B", "outcome": None}
    assert (venue_b["summary"]["questions"], venue_b["summary"]["answered"]) == (1, 1)
    assert [row["venue"] for row in venue_b["venues"]] == ["B"]
    assert [row["model"] for row in venue_b["model_totals"]] == ["tool-model"]
    assert venue_b["quota_day"] == everything["quota_day"]
    assert venue_b["venues_seen"] == ["A", "B", "C"]  # to pick another venue

    assert (failed["summary"]["questions"], failed["summary"]["i_dont_know_rate"]) == (2, None)
    assert [row["reason"] for row in failed["reasons"]] == ["model_busy", "timeout"]
    assert [row["total_ms"] for row in failed["slowest"]] == [9000, 1300]
    assert failed["model_totals"] == []

    # Only venue A's share of a question asked for A and C.
    assert [(row["venue"], row["questions"]) for row in failed_in_a["venues"]] == [("A", 2)]


async def test_the_last_day_is_shown_by_hour(metrics: PostgresMetricsStore) -> None:
    await save_week(metrics)

    report = await metrics.report(1, NOW, LIMITS)

    assert report["bucket"] == "hour"
    timeline = report["timeline"]
    assert len(timeline) == 25  # from 18:00 yesterday to 18:00 today
    assert timeline[0] == {
        "start": "2026-12-11T18:00:00+00:00",
        "questions": 1,
        "answered": 1,
        "no_answer": 0,
        "blocked": 0,
        "failed": 0,
        "i_dont_know_rate": 0.0,
        "input_tokens": 1500,
        "output_tokens": 42,
        "weak_support": 0,
    }
    by_start = {hour["start"]: hour["questions"] for hour in timeline}
    assert by_start["2026-12-12T12:00:00+00:00"] == 1
    assert by_start["2026-12-12T17:00:00+00:00"] == 3
    assert sum(by_start.values()) == report["summary"]["questions"] == 6


async def test_questions_come_in_pages_sorted_and_filtered(
    metrics: PostgresMetricsStore,
) -> None:
    saved = await save_week(metrics)

    first = await metrics.questions(7, NOW, page_size=3)
    last = await metrics.questions(7, NOW, page=3, page_size=3)
    slowest = await metrics.questions(7, NOW, sort="slowest")
    oldest = await metrics.questions(7, NOW, sort="oldest")
    tokens = await metrics.questions(7, NOW, sort="most_tokens")
    failed = await metrics.questions(7, NOW, filters=MetricsFilter(outcome="failed"))
    venue_c = await metrics.questions(7, NOW, filters=MetricsFilter(venue="C"))

    assert (first["total"], first["page"], first["page_size"], first["sort"]) == (
        7,
        1,
        3,
        "newest",
    )
    assert [q["id"] for q in first["items"]] == [
        str(saved[name].id) for name in ("failed", "blocked", "no_answer")
    ]
    assert [q["id"] for q in last["items"]] == [str(saved["two_venues"].id)]
    assert [q["total_ms"] for q in slowest["items"][:2]] == [9000, 2000]
    assert oldest["items"][0]["id"] == str(saved["two_venues"].id)
    assert tokens["items"][0]["id"] == str(saved["blocked"].id)  # the newest of the largest
    assert len(tokens["items"][0]["calls"]) == 3
    assert (failed["total"], venue_c["total"]) == (2, 1)
    assert (await metrics.questions(7, NOW, page=9))["items"] == []


async def test_the_support_score_is_kept_and_weak_answers_are_counted(
    metrics: PostgresMetricsStore,
) -> None:
    # ADR-0021: the lowest score of an answer's parts; below the threshold it is weak.
    strong = question(NOW - timedelta(hours=2), support=0.912345)
    weak = question(NOW - timedelta(hours=1), support=0.71, weak_support=True)
    unscored = question(NOW - timedelta(minutes=30), outcome="no_answer")
    for saved in (strong, weak, unscored):
        await metrics.save(saved)

    report = await metrics.report(1, NOW, LIMITS)
    page = await metrics.questions(1, NOW, sort="oldest")

    assert report["summary"]["weak_support"] == 1
    assert [(q["support"], q["weak_support"]) for q in page["items"]] == [
        (0.912, False),
        (0.71, True),
        (None, False),
    ]


async def test_the_database_refuses_a_support_score_out_of_range(
    metrics: PostgresMetricsStore,
) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        await metrics.save(question(NOW, support=1.5))


async def test_an_empty_window_reports_zeros(metrics: PostgresMetricsStore) -> None:
    report = await metrics.report(1, NOW, LIMITS)

    assert report["summary"]["questions"] == 0
    assert report["summary"]["i_dont_know_rate"] is None
    assert len(report["timeline"]) == 25
    assert all(hour["questions"] == 0 for hour in report["timeline"])
    assert report["venues"] == report["reasons"] == report["models"] == []
    assert report["model_totals"] == report["quota_day"] == report["slowest"] == []
    assert (await metrics.questions(1, NOW))["total"] == 0


async def test_the_window_is_kept_within_its_limits(metrics: PostgresMetricsStore) -> None:
    assert (await metrics.report(0, NOW, LIMITS))["days"] == 1
    assert (await metrics.report(1000, NOW, LIMITS))["days"] == 90


async def test_the_database_refuses_metrics_rows_with_text_where_codes_belong(
    metrics: PostgresMetricsStore,
) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        await metrics.save(question(NOW, reason="The crate may wait 12 hours"))
