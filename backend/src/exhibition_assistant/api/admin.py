"""The admin page's data: question metrics, for users with the admin role only (ADR-0020).

The report holds counts, durations and token totals, and per question its venues, outcome, step
times and model calls: never a question, an answer, a source text or a user. It also counts
how users rated the answers of its window (ADR-0024): counts only.
"""

import csv
import io
from datetime import UTC, datetime
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status

from exhibition_assistant.api.dependencies import NO_STORE, get_app_settings, no_store
from exhibition_assistant.auth.dependencies import require_session
from exhibition_assistant.auth.service import Session
from exhibition_assistant.config import Settings
from exhibition_assistant.workflow.metrics import (
    MAX_EXPORT_ROWS,
    MAX_PAGE_SIZE,
    MAX_REPORT_DAYS,
    STEPS,
    MetricsFilter,
    MetricsReport,
    QuestionOutcome,
    QuestionSort,
)
from exhibition_assistant.workflow.ratings import RatingCounts

VENUE_PATTERN: Final = r"^[A-Z0-9]{1,16}$"  # as the SSO groups name venues
CSV_COLUMNS: Final = (
    "created_at",
    "venues",
    "outcome",
    "reason",
    "passages",
    "tool",
    "prompt_version",
    "total_ms",
    *(f"{step}_ms" for step in STEPS),
    "input_tokens",
    "output_tokens",
    "support",
    "weak_support",
    "model_requests",
    "rate_limited",
    "skipped",
    "fallback_answer",
    "models",
)


def require_admin(session: Annotated[Session, Depends(require_session)]) -> Session:
    if not session.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "admin role required", headers=NO_STORE)
    return session


def get_metrics(request: Request) -> MetricsReport:
    metrics: MetricsReport = request.app.state.services.metrics
    return metrics


def get_ratings(request: Request) -> RatingCounts:
    ratings: RatingCounts = request.app.state.services.ratings
    return ratings


def metrics_filter(
    venue: Annotated[str | None, Query(pattern=VENUE_PATTERN)] = None,
    outcome: QuestionOutcome | None = None,
) -> MetricsFilter:
    return MetricsFilter(venue=venue, outcome=outcome)


Days = Annotated[int, Query(ge=1, le=MAX_REPORT_DAYS)]
Filter = Annotated[MetricsFilter, Depends(metrics_filter)]
Admin = Annotated[Session, Depends(require_admin)]
Metrics = Annotated[MetricsReport, Depends(get_metrics)]

router = APIRouter(prefix="/api/admin", tags=["admin"], dependencies=[Depends(no_store)])


@router.get("/metrics")
async def metrics_report(
    _: Admin,
    metrics: Metrics,
    ratings: Annotated[RatingCounts, Depends(get_ratings)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    filters: Filter,
    days: Days = 7,
) -> dict[str, Any]:
    """Totals of the last ``days`` days by time, step, venue and model; today's requests;
    and how the answers of those days were rated."""
    now = datetime.now(UTC)
    report = await metrics.report(days, now, settings.llm_daily_request_limits, filters=filters)
    return {**report, "ratings": await ratings.counts(days, now, filters=filters)}


@router.get("/questions")
async def question_page(  # noqa: PLR0913 - the page's query parameters
    _: Admin,
    metrics: Metrics,
    filters: Filter,
    *,
    days: Days = 7,
    sort: QuestionSort = "newest",
    page: Annotated[int, Query(ge=1, le=100_000)] = 1,
    page_size: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = 25,
) -> dict[str, Any]:
    """One page of the questions of the last ``days`` days, with their step times and calls."""
    return await metrics.questions(
        days, datetime.now(UTC), filters=filters, sort=sort, page=page, page_size=page_size
    )


@router.get("/questions.csv")
async def question_export(_: Admin, metrics: Metrics, filters: Filter, days: Days = 7) -> Response:
    """The questions of the last ``days`` days as CSV, oldest first: codes and numbers only."""
    found = await metrics.questions(
        days, datetime.now(UTC), filters=filters, sort="oldest", page_size=MAX_EXPORT_ROWS
    )
    text = io.StringIO()
    writer = csv.writer(text, lineterminator="\r\n")
    writer.writerow(CSV_COLUMNS)
    for question in found["items"]:
        writer.writerow([_cell(value) for value in _csv_row(question)])
    return Response(
        text.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            **NO_STORE,
            "Content-Disposition": f'attachment; filename="question-metrics-{days}d.csv"',
        },
    )


def _csv_row(question: dict[str, Any]) -> list[object]:
    calls: list[dict[str, Any]] = question["calls"]
    steps: dict[str, int] = question["steps_ms"]
    return [
        question["created_at"],
        " ".join(question["venues"]),
        question["outcome"],
        question["reason"],
        question["passages"],
        question["tool"],
        question["prompt_version"],
        question["total_ms"],
        *(steps.get(step) for step in STEPS),
        question["input_tokens"],
        question["output_tokens"],
        question["support"],
        question["weak_support"],
        sum(call["attempts"] for call in calls),
        sum(call["outcome"] == "rate_limited" for call in calls),
        sum(call["outcome"] == "skipped" for call in calls),
        any(call["fallback"] and call["outcome"] == "ok" for call in calls),
        " ".join(dict.fromkeys(call["model"] for call in calls)),
    ]


def _cell(value: object) -> str:
    """A CSV cell that a spreadsheet will not run as a formula."""
    text = "" if value is None else str(value)
    return f"'{text}" if text[:1] in {"=", "+", "-", "@", "\t", "\r"} else text
