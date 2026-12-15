"""A user's own numbers, counted from the user's own chats (ADR-0023).

The metrics tables hold no user (ADR-0020), and stay that way. What a user may see about their
own questions comes from their stored chat messages instead: outcome, answer time and tokens.
So a deleted chat takes its questions out of these numbers, and a question that failed (no
reply was stored) is not counted. Nothing here reads question or answer text.
"""

from datetime import UTC, datetime, timedelta
from typing import Any, Final, Protocol

from psycopg_pool import AsyncConnectionPool

from exhibition_assistant.workflow.metrics import MAX_REPORT_DAYS


class UserStats(Protocol):
    async def report(self, subject: str, days: int, now: datetime) -> dict[str, Any]: ...


_MINE: Final = """
    SELECT m.created_at, m.outcome, m.duration_ms, m.input_tokens, m.output_tokens
    FROM app.chat_messages m
    JOIN app.chats c ON c.id = m.chat_id
    WHERE c.subject = %(subject)s AND m.created_at > %(since)s AND m.created_at <= %(now)s
"""

_COUNTS: Final = """
    count(q.created_at),
    count(q.created_at) FILTER (WHERE q.outcome = 'answered'),
    count(q.created_at) FILTER (WHERE q.outcome = 'no_answer'),
    count(q.created_at) FILTER (WHERE q.outcome = 'blocked'),
    avg(q.duration_ms),
    percentile_cont(0.95) WITHIN GROUP (ORDER BY q.duration_ms),
    coalesce(sum(q.input_tokens), 0),
    coalesce(sum(q.output_tokens), 0)
"""

_SUMMARY: Final = f"WITH q AS ({_MINE}) SELECT {_COUNTS} FROM q"  # noqa: S608 - constant parts

# One bucket per hour or per day, empty ones included, so the chart keeps its time axis.
_TIMELINE: Final = f"""
    WITH q AS ({_MINE}),
    buckets AS (
        SELECT generate_series(
            date_trunc(%(bucket)s::text, %(since)s AT TIME ZONE 'UTC'),
            date_trunc(%(bucket)s::text, %(now)s AT TIME ZONE 'UTC'),
            make_interval(hours => CASE WHEN %(bucket)s::text = 'hour' THEN 1 ELSE 24 END)
        ) AS start
    )
    SELECT b.start, {_COUNTS}
    FROM buckets b
    LEFT JOIN q ON date_trunc(%(bucket)s::text, q.created_at AT TIME ZONE 'UTC') = b.start
    GROUP BY b.start
    ORDER BY b.start
"""  # noqa: S608 - constant parts


class PostgresUserStats:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def report(self, subject: str, days: int, now: datetime) -> dict[str, Any]:
        """The user's questions, "I don't know" rate, answer times and tokens, over ``days``."""
        days = min(max(days, 1), MAX_REPORT_DAYS)
        window = {
            "subject": subject,
            "since": now - timedelta(days=days),
            "now": now,
            # Hours for the last day, days beyond it, as on the admin page.
            "bucket": "hour" if days == 1 else "day",
        }
        async with self._pool.connection() as connection:
            summary = await (await connection.execute(_SUMMARY, window)).fetchone()
            timeline = await (await connection.execute(_TIMELINE, window)).fetchall()
        return {
            "days": days,
            "generated_at": now.isoformat(),
            "bucket": window["bucket"],
            "summary": _counts(summary or (0, 0, 0, 0, None, None, 0, 0)),
            "timeline": [
                # A bucket start is a UTC time without its zone, as on the admin page.
                {"start": row[0].replace(tzinfo=UTC).isoformat(), **_counts(row[1:])}
                for row in timeline
            ],
        }


def _counts(row: tuple[Any, ...] | Any) -> dict[str, Any]:
    questions, answered, no_answer, blocked, average, p95, tokens_in, tokens_out = row
    replies = int(answered) + int(no_answer) + int(blocked)
    return {
        "questions": int(questions),
        "answered": int(answered),
        "no_answer": int(no_answer),
        "blocked": int(blocked),
        "i_dont_know_rate": (
            round((int(no_answer) + int(blocked)) / replies, 4) if replies else None
        ),
        "average_ms": None if average is None else round(float(average)),
        "p95_ms": None if p95 is None else round(float(p95)),
        "input_tokens": int(tokens_in),
        "output_tokens": int(tokens_out),
    }
