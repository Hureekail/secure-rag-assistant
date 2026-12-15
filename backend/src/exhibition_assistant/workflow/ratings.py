"""How users rated answers, counted for the admin page (ADR-0024).

A user rates an answer thumbs up or down, and the rating stays with that answer in the chat
(migration 0007). The metrics tables hold no user and refer to no chat (ADR-0020), so the counts
come from the chats instead: how many answers a time window holds, and how many of them were
rated helpful or not. Never who rated, and never a question or an answer.
"""

from datetime import datetime, timedelta
from typing import Final, Protocol

from psycopg_pool import AsyncConnectionPool

from exhibition_assistant.workflow.metrics import NO_FILTER, MetricsFilter, report_days


class RatingCounts(Protocol):
    async def counts(
        self, days: int, now: datetime, *, filters: MetricsFilter = NO_FILTER
    ) -> dict[str, int]: ...


# Only answers can be rated, so an outcome filter other than "answered" leaves none.
_COUNTS: Final = """
    SELECT count(*),
           count(*) FILTER (WHERE m.rating = 1),
           count(*) FILTER (WHERE m.rating = -1)
    FROM app.chat_messages m
    JOIN app.chats c ON c.id = m.chat_id
    WHERE m.outcome = 'answered'
      AND m.created_at >= %(since)s AND m.created_at <= %(now)s
      AND (%(venue)s::text IS NULL OR %(venue)s::text = ANY(c.venues))
      AND (%(outcome)s::text IS NULL OR %(outcome)s::text = 'answered')
"""


class PostgresRatingCounts:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def counts(
        self, days: int, now: datetime, *, filters: MetricsFilter = NO_FILTER
    ) -> dict[str, int]:
        """The answers of the last ``days`` days, as the metrics count them, and their ratings."""
        window = {
            "since": now - timedelta(days=report_days(days)),
            "now": now,
            "venue": filters.venue,
            "outcome": filters.outcome,
        }
        async with self._pool.connection() as connection:
            row = await (await connection.execute(_COUNTS, window)).fetchone()
        answers, helpful, not_helpful = row if row is not None else (0, 0, 0)
        return {"answers": answers, "helpful": helpful, "not_helpful": not_helpful}
