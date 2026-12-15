"""Metrics of every question, for the admin page (ADR-0020).

One row per question: when, for which venues, its outcome, the time each workflow step took, its
token counts, and how well its answer's parts match the sentences they cite (ADR-0021); one row
per model call it made, failed and skipped calls included. No text is kept: no question, answer,
source or user. The rows are independent of the chats, so deleting a
chat keeps its metrics, and the report reads them without touching any chat.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Literal, Protocol
from uuid import UUID

from psycopg_pool import AsyncConnectionPool

from exhibition_assistant.llm.calls import ModelCall

Step = Literal["clean", "search", "tool_choice", "lookup", "answer", "check", "store"]
STEPS: Final[tuple[Step, ...]] = (
    "clean",
    "search",
    "tool_choice",
    "lookup",
    "answer",
    "check",
    "store",
)
QuestionOutcome = Literal["answered", "no_answer", "blocked", "failed"]
QuestionSort = Literal["newest", "oldest", "slowest", "fastest", "most_tokens"]
MAX_REPORT_DAYS: Final = 90
SLOWEST_QUESTIONS: Final = 10
MAX_PAGE_SIZE: Final = 100
MAX_EXPORT_ROWS: Final = 10_000
# The free tier of the Gemini API counts requests per day in Pacific time.
QUOTA_TIME_ZONE: Final = "America/Los_Angeles"


@dataclass(frozen=True, slots=True)
class QuestionMetrics:
    id: UUID
    created_at: datetime
    venues: tuple[str, ...]
    outcome: QuestionOutcome
    total_ms: int
    prompt_version: str
    steps_ms: Mapping[Step, int] = field(default_factory=dict)
    calls: tuple[ModelCall, ...] = ()
    reason: str | None = None  # why it was blocked or failed
    passages: int = 0
    tool: str | None = None
    # The lowest support score of the answer's parts, when any part cites a sentence (ADR-0021).
    support: float | None = None
    weak_support: bool = False

    @property
    def input_tokens(self) -> int:
        return sum(call.input_tokens for call in self.calls)

    @property
    def output_tokens(self) -> int:
        return sum(call.output_tokens for call in self.calls)


@dataclass(frozen=True, slots=True)
class MetricsFilter:
    """Narrows a report to the questions of one venue, or of one outcome."""

    venue: str | None = None
    outcome: QuestionOutcome | None = None


NO_FILTER: Final = MetricsFilter()


class MetricsStore(Protocol):
    async def save(self, metrics: QuestionMetrics) -> None: ...


class MetricsReport(Protocol):
    async def report(
        self,
        days: int,
        now: datetime,
        daily_limits: Mapping[str, int],
        *,
        filters: MetricsFilter = NO_FILTER,
    ) -> dict[str, Any]: ...

    async def questions(  # noqa: PLR0913 - a page of a filtered, sorted list
        self,
        days: int,
        now: datetime,
        *,
        filters: MetricsFilter = NO_FILTER,
        sort: QuestionSort = "newest",
        page: int = 1,
        page_size: int = 25,
    ) -> dict[str, Any]: ...


_COLUMNS: Final = (
    "id",
    "created_at",
    "venues",
    "outcome",
    "reason",
    "passages",
    "tool",
    "prompt_version",
    *(f"{step}_ms" for step in STEPS),
    "total_ms",
    "input_tokens",
    "output_tokens",
    "support",
    "weak_support",
)
_QUESTION_COLUMNS: Final = ", ".join(_COLUMNS)
_SELECT_QUESTION: Final = ", ".join(f"q.{column}" for column in _COLUMNS)
_CALL_FIELDS: Final = (
    "question_id",
    "ordinal",
    *("purpose", "model", "outcome", "status", "fallback", "attempts", "duration_ms"),
    *("input_tokens", "output_tokens", "created_at"),
)
_CALL_COLUMNS: Final = ", ".join(_CALL_FIELDS)
# The columns of the report's count queries, in order.
_COUNT_FIELDS: Final = (
    *("questions", "answered", "no_answer", "blocked", "failed"),
    *("input_tokens", "output_tokens", "weak_support"),
)
_COUNTS_END: Final = 1 + len(_COUNT_FIELDS)  # the counts follow the first column of a row
_CALL_COUNT_FIELDS: Final = (
    *("requests", "ok", "rate_limited", "skipped", "failed", "fallback_answers"),
    *("input_tokens", "output_tokens"),
)

# Every query on questions takes the window and the optional venue and outcome.
_FILTER: Final = (
    "q.created_at >= %(since)s AND q.created_at <= %(now)s"
    " AND (%(venue)s::text IS NULL OR %(venue)s::text = ANY(q.venues))"
    " AND (%(outcome)s::text IS NULL OR q.outcome = %(outcome)s::text)"
)
_OUTCOME_COUNTS: Final = """
           count(q.id),
           count(q.id) FILTER (WHERE q.outcome = 'answered'),
           count(q.id) FILTER (WHERE q.outcome = 'no_answer'),
           count(q.id) FILTER (WHERE q.outcome = 'blocked'),
           count(q.id) FILTER (WHERE q.outcome = 'failed'),
           coalesce(sum(q.input_tokens), 0),
           coalesce(sum(q.output_tokens), 0),
           count(q.id) FILTER (WHERE q.weak_support)"""
# One bucket per hour or per day, empty ones included, so charts keep their time axis.
_TIMELINE: Final = f"""
    WITH buckets AS (
        SELECT generate_series(
            date_trunc(%(bucket)s::text, %(since)s AT TIME ZONE 'UTC'),
            date_trunc(%(bucket)s::text, %(now)s AT TIME ZONE 'UTC'),
            make_interval(hours => CASE WHEN %(bucket)s::text = 'hour' THEN 1 ELSE 24 END)
        ) AS start
    )
    SELECT b.start,{_OUTCOME_COUNTS}
    FROM buckets b
    LEFT JOIN app.question_metrics q
      ON date_trunc(%(bucket)s::text, q.created_at AT TIME ZONE 'UTC') = b.start AND {_FILTER}
    GROUP BY b.start
    ORDER BY b.start
"""  # noqa: S608 - constant fragments
_STEP_TIMES: Final = " UNION ALL ".join(
    f"SELECT '{step}', count(q.{step}_ms), avg(q.{step}_ms),"  # noqa: S608 - constant names
    f" percentile_cont(0.95) WITHIN GROUP (ORDER BY q.{step}_ms)"
    f" FROM app.question_metrics q WHERE {_FILTER}"
    for step in (*STEPS, "total")
)
# A question of a user with several venues counts for each of them.
_BY_VENUE: Final = f"""
    SELECT venue,{_OUTCOME_COUNTS},
           avg(q.total_ms),
           percentile_cont(0.95) WITHIN GROUP (ORDER BY q.total_ms)
    FROM app.question_metrics q CROSS JOIN LATERAL unnest(q.venues) AS venue
    WHERE {_FILTER} AND (%(venue)s::text IS NULL OR venue = %(venue)s::text)
    GROUP BY venue
    ORDER BY venue
"""  # noqa: S608 - constant fragments
_REASONS: Final = f"""
    SELECT q.outcome, q.reason, count(*)
    FROM app.question_metrics q
    WHERE {_FILTER} AND q.outcome IN ('blocked', 'failed')
    GROUP BY q.outcome, q.reason
    ORDER BY count(*) DESC, q.outcome, q.reason
"""  # noqa: S608 - constant fragments
_CALL_COUNTS: Final = """
           coalesce(sum(c.attempts), 0),
           count(*) FILTER (WHERE c.outcome = 'ok'),
           count(*) FILTER (WHERE c.outcome = 'rate_limited'),
           count(*) FILTER (WHERE c.outcome = 'skipped'),
           count(*) FILTER (WHERE c.outcome NOT IN ('ok', 'rate_limited', 'skipped')),
           count(*) FILTER (WHERE c.fallback AND c.outcome = 'ok'),
           coalesce(sum(c.input_tokens), 0),
           coalesce(sum(c.output_tokens), 0)"""
_MODELS: Final = f"""
    SELECT (c.created_at AT TIME ZONE 'UTC')::date AS day, c.model, c.purpose,{_CALL_COUNTS}
    FROM app.model_calls c JOIN app.question_metrics q ON q.id = c.question_id
    WHERE {_FILTER}
    GROUP BY day, c.model, c.purpose
    ORDER BY day, c.model, c.purpose
"""  # noqa: S608 - constant fragments
_MODEL_TOTALS: Final = f"""
    SELECT c.model, c.purpose,{_CALL_COUNTS},
           avg(c.duration_ms) FILTER (WHERE c.outcome = 'ok'),
           percentile_cont(0.95) WITHIN GROUP (ORDER BY c.duration_ms)
             FILTER (WHERE c.outcome = 'ok')
    FROM app.model_calls c JOIN app.question_metrics q ON q.id = c.question_id
    WHERE {_FILTER}
    GROUP BY c.model, c.purpose
    ORDER BY c.purpose DESC, c.model
"""  # noqa: S608 - constant fragments
# The provider's quota is the whole deployment's: never filtered.
_QUOTA_DAY: Final = f"""
    SELECT model, coalesce(sum(attempts), 0)
    FROM app.model_calls
    WHERE created_at >= (date_trunc('day', %(now)s AT TIME ZONE '{QUOTA_TIME_ZONE}')
                         AT TIME ZONE '{QUOTA_TIME_ZONE}')
    GROUP BY model
    ORDER BY model
"""  # noqa: S608 - a constant time zone
_VENUES_SEEN: Final = """
    SELECT DISTINCT venue
    FROM app.question_metrics q CROSS JOIN LATERAL unnest(q.venues) AS venue
    WHERE q.created_at >= %(since)s AND q.created_at <= %(now)s
    ORDER BY venue
"""
_SLOWEST: Final = f"""
    SELECT {_SELECT_QUESTION} FROM app.question_metrics q
    WHERE {_FILTER}
    ORDER BY q.total_ms DESC, q.created_at DESC LIMIT {SLOWEST_QUESTIONS}
"""  # noqa: S608 - constant fragments
_ORDER: Final[Mapping[QuestionSort, str]] = {
    "newest": "q.created_at DESC, q.id",
    "oldest": "q.created_at ASC, q.id",
    "slowest": "q.total_ms DESC, q.created_at DESC, q.id",
    "fastest": "q.total_ms ASC, q.created_at DESC, q.id",
    "most_tokens": "q.input_tokens + q.output_tokens DESC, q.created_at DESC, q.id",
}
_PAGES: Final[Mapping[QuestionSort, str]] = {
    sort: f"SELECT {_SELECT_QUESTION} FROM app.question_metrics q WHERE {_FILTER}"  # noqa: S608
    f" ORDER BY {order} LIMIT %(limit)s OFFSET %(offset)s"
    for sort, order in _ORDER.items()
}
_COUNT: Final = f"SELECT count(*) FROM app.question_metrics q WHERE {_FILTER}"  # noqa: S608
_CALLS_OF: Final = f"""
    SELECT {_CALL_COLUMNS} FROM app.model_calls
    WHERE question_id = ANY(%(ids)s) ORDER BY question_id, ordinal
"""  # noqa: S608 - constant columns


def report_days(days: int) -> int:
    return min(max(days, 1), MAX_REPORT_DAYS)


def _window(days: int, now: datetime, filters: MetricsFilter) -> dict[str, Any]:
    return {
        "since": now - timedelta(days=report_days(days)),
        "now": now,
        "venue": filters.venue,
        "outcome": filters.outcome,
        # Hours for the last day, days beyond it.
        "bucket": "hour" if report_days(days) == 1 else "day",
    }


class PostgresMetricsStore:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def save(self, metrics: QuestionMetrics) -> None:
        steps = [metrics.steps_ms.get(step) for step in STEPS]
        async with self._pool.connection() as connection, connection.transaction():
            await connection.execute(
                f"INSERT INTO app.question_metrics ({_QUESTION_COLUMNS})"  # noqa: S608 - constants
                f" VALUES ({_placeholders(_COLUMNS)})",
                (
                    metrics.id,
                    metrics.created_at,
                    list(metrics.venues),
                    metrics.outcome,
                    metrics.reason,
                    metrics.passages,
                    metrics.tool,
                    metrics.prompt_version,
                    *steps,
                    metrics.total_ms,
                    metrics.input_tokens,
                    metrics.output_tokens,
                    metrics.support,
                    metrics.weak_support,
                ),
            )
            if metrics.calls:
                await connection.cursor().executemany(
                    f"INSERT INTO app.model_calls ({_CALL_COLUMNS})"  # noqa: S608 - constants
                    f" VALUES ({_placeholders(_CALL_FIELDS)})",
                    [
                        (
                            metrics.id,
                            ordinal,
                            call.purpose,
                            call.model,
                            call.outcome,
                            call.status,
                            call.fallback,
                            call.attempts,
                            round(call.duration_ms),
                            call.input_tokens,
                            call.output_tokens,
                            metrics.created_at,
                        )
                        for ordinal, call in enumerate(metrics.calls, start=1)
                    ],
                )

    async def report(
        self,
        days: int,
        now: datetime,
        daily_limits: Mapping[str, int],
        *,
        filters: MetricsFilter = NO_FILTER,
    ) -> dict[str, Any]:
        """Totals of the last ``days`` days by time, step, venue and model; slowest questions."""
        window = _window(days, now, filters)
        async with self._pool.connection() as connection:

            async def rows(query: str) -> list[tuple[Any, ...]]:
                return await (await connection.execute(query, window)).fetchall()

            timeline = await rows(_TIMELINE)
            steps = await rows(_STEP_TIMES)
            venues = await rows(_BY_VENUE)
            reasons = await rows(_REASONS)
            models = await rows(_MODELS)
            model_totals = await rows(_MODEL_TOTALS)
            quota = await rows(_QUOTA_DAY)
            venues_seen = await rows(_VENUES_SEEN)
            slowest = await rows(_SLOWEST)
            calls_of = await _calls_of(connection, slowest)
        return {
            "days": report_days(days),
            "generated_at": now.isoformat(),
            "filters": {"venue": filters.venue, "outcome": filters.outcome},
            "bucket": window["bucket"],
            "venues_seen": [row[0] for row in venues_seen],
            "summary": _counts(
                [sum(int(row[index]) for row in timeline) for index in range(1, _COUNTS_END)]
            ),
            "timeline": [
                {"start": _utc(row[0]), **_counts(row[1:_COUNTS_END])} for row in timeline
            ],
            "steps": [
                {
                    "step": row[0],
                    "runs": row[1],
                    "average_ms": _round(row[2]),
                    "p95_ms": _round(row[3]),
                }
                for row in steps
            ],
            "venues": [
                {
                    "venue": row[0],
                    **_counts(row[1:_COUNTS_END]),
                    "average_ms": _round(row[_COUNTS_END]),
                    "p95_ms": _round(row[_COUNTS_END + 1]),
                }
                for row in venues
            ],
            "reasons": [
                {"outcome": row[0], "reason": row[1], "questions": row[2]} for row in reasons
            ],
            "models": [
                {"day": row[0].isoformat(), "model": row[1], "purpose": row[2], **_calls(row[3:])}
                for row in models
            ],
            "model_totals": [
                {
                    "model": row[0],
                    "purpose": row[1],
                    **_calls(row[2:10]),
                    "average_ms": _round(row[10]),
                    "p95_ms": _round(row[11]),
                }
                for row in model_totals
            ],
            "quota_day": [
                {"model": model, "requests": int(requests), "limit": daily_limits.get(model)}
                for model, requests in quota
            ],
            "slowest": [_question_view(row, calls_of) for row in slowest],
        }

    async def questions(  # noqa: PLR0913 - a page of a filtered, sorted list
        self,
        days: int,
        now: datetime,
        *,
        filters: MetricsFilter = NO_FILTER,
        sort: QuestionSort = "newest",
        page: int = 1,
        page_size: int = 25,
    ) -> dict[str, Any]:
        """One page of the questions of the last ``days`` days, with their model calls."""
        page = max(page, 1)
        page_size = min(max(page_size, 1), MAX_EXPORT_ROWS)
        window = _window(days, now, filters) | {
            "limit": page_size,
            "offset": (page - 1) * page_size,
        }
        async with self._pool.connection() as connection:
            total = await (await connection.execute(_COUNT, window)).fetchone()
            found = await (await connection.execute(_PAGES[sort], window)).fetchall()
            calls_of = await _calls_of(connection, found)
        return {
            "days": report_days(days),
            "total": int(total[0]) if total else 0,
            "page": page,
            "page_size": page_size,
            "sort": sort,
            "items": [_question_view(row, calls_of) for row in found],
        }


async def _calls_of(
    connection: Any, questions: Sequence[Sequence[Any]]
) -> dict[UUID, list[dict[str, Any]]]:
    calls_of: dict[UUID, list[dict[str, Any]]] = {}
    if questions:
        ids = [row[0] for row in questions]
        calls = await (await connection.execute(_CALLS_OF, {"ids": ids})).fetchall()
        for row in calls:
            calls_of.setdefault(row[0], []).append(_call_view(row))
    return calls_of


def _round(value: Any) -> int | None:
    return None if value is None else round(float(value))


def _rate(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def _utc(value: datetime) -> str:
    """A bucket start, a UTC time without its zone, as an ISO time in UTC."""
    return value.replace(tzinfo=UTC).isoformat()


def _placeholders(columns: Sequence[str]) -> str:
    return ", ".join(["%s"] * len(columns))


def _counts(row: Sequence[Any]) -> dict[str, Any]:
    counts: dict[str, Any] = dict(zip(_COUNT_FIELDS, (int(value) for value in row), strict=True))
    # Users see "I don't know" when the model says so and when the output check blocks.
    unknown = counts["no_answer"] + counts["blocked"]
    counts["i_dont_know_rate"] = _rate(unknown, counts["answered"] + unknown)
    return counts


def _calls(row: Sequence[Any]) -> dict[str, Any]:
    values = (int(value) for value in row[: len(_CALL_COUNT_FIELDS)])
    return dict(zip(_CALL_COUNT_FIELDS, values, strict=True))


def _call_view(row: Sequence[Any]) -> dict[str, Any]:
    """A call without its question, ordinal and time."""
    return dict(zip(_CALL_FIELDS[2:-1], row[2:-1], strict=True))


def _question_view(
    row: Sequence[Any], calls_of: Mapping[UUID, list[dict[str, Any]]]
) -> dict[str, Any]:
    view = dict(zip(_COLUMNS, row, strict=True))
    steps_ms = {step: view.pop(f"{step}_ms") for step in STEPS}
    return {
        **view,
        "id": str(view["id"]),
        "created_at": view["created_at"].isoformat(),
        "venues": list(view["venues"]),
        "support": None if view["support"] is None else round(float(view["support"]), 3),
        "steps_ms": {step: ms for step, ms in steps_ms.items() if ms is not None},
        "calls": calls_of.get(view["id"], []),
    }
