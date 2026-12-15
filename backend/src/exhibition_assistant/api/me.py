"""The signed-in user's own numbers: their questions, answer times and tokens (ADR-0023).

Any signed-in user may read these, and only their own: the subject comes from the session,
never from the request. Counted from the user's chats; the anonymous metrics stay admin-only.
"""

from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request

from exhibition_assistant.api.dependencies import no_store
from exhibition_assistant.auth.dependencies import require_session
from exhibition_assistant.auth.service import Session
from exhibition_assistant.workflow.metrics import MAX_REPORT_DAYS
from exhibition_assistant.workflow.user_stats import UserStats


def get_user_stats(request: Request) -> UserStats:
    stats: UserStats = request.app.state.services.user_stats
    return stats


router = APIRouter(prefix="/api/me", tags=["me"], dependencies=[Depends(no_store)])


@router.get("/stats")
async def my_stats(
    session: Annotated[Session, Depends(require_session)],
    stats: Annotated[UserStats, Depends(get_user_stats)],
    days: Annotated[int, Query(ge=1, le=MAX_REPORT_DAYS)] = 7,
) -> dict[str, Any]:
    """The user's questions per hour or day, "I don't know" rate, answer times and tokens."""
    return await stats.report(session.subject, days, datetime.now(UTC))
