"""The admin page's metrics: admins only, never cached (ADR-0020)."""

import csv
import io
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from exhibition_assistant.config import Settings
from exhibition_assistant.llm.calls import ModelCall
from exhibition_assistant.main import create_app
from exhibition_assistant.services import Services
from exhibition_assistant.workflow.metrics import (
    MAX_PAGE_SIZE,
    MAX_REPORT_DAYS,
    MetricsFilter,
    QuestionMetrics,
)
from tests.fakes import (
    Clock,
    FakeProvider,
    MemoryMetricsStore,
    MemoryRatingCounts,
    MemorySessionStore,
    make_services,
)
from tests.test_auth_routes import session_view, sign_in

METRICS = "/api/admin/metrics"
QUESTIONS = "/api/admin/questions"
EXPORT = "/api/admin/questions.csv"
ADMIN_PAGES = [METRICS, QUESTIONS, EXPORT]


@pytest.fixture
def metrics() -> MemoryMetricsStore:
    return MemoryMetricsStore()


@pytest.fixture
def ratings() -> MemoryRatingCounts:
    return MemoryRatingCounts(answers=12, helpful=5, not_helpful=2)


@pytest.fixture
def services(  # noqa: PLR0913, PLR0917 - the fakes of the admin page
    settings: Settings,
    provider: FakeProvider,
    store: MemorySessionStore,
    clock: Clock,
    metrics: MemoryMetricsStore,
    ratings: MemoryRatingCounts,
) -> Services:
    return make_services(settings, provider, store, clock, metrics=metrics, ratings=ratings)


@pytest.fixture
def app(settings: Settings, services: Services) -> FastAPI:
    return create_app(settings, services=services)


def test_an_admin_reads_the_metrics_of_the_chosen_days(
    client: TestClient, provider: FakeProvider, metrics: MemoryMetricsStore
) -> None:
    sign_in(client, provider, "admin")
    assert session_view(client)["roles"] == ["admin"]

    response = client.get(METRICS, params={"days": 30})

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["days"] == 30
    assert metrics.reports == [(30, {"gemini-3.5-flash": 20}, MetricsFilter())]
    assert client.get(METRICS).json()["days"] == 7  # the default


def test_the_report_can_be_narrowed_to_a_venue_and_an_outcome(
    client: TestClient, provider: FakeProvider, metrics: MemoryMetricsStore
) -> None:
    sign_in(client, provider, "admin")

    response = client.get(METRICS, params={"venue": "B", "outcome": "failed"})

    assert response.status_code == 200
    assert metrics.reports[-1][2] == MetricsFilter(venue="B", outcome="failed")


def test_the_report_counts_how_the_answers_were_rated(
    client: TestClient, provider: FakeProvider, ratings: MemoryRatingCounts
) -> None:
    sign_in(client, provider, "admin")

    response = client.get(METRICS, params={"days": 30, "venue": "B"})

    assert response.json()["ratings"] == {"answers": 12, "helpful": 5, "not_helpful": 2}
    assert ratings.asked == [(30, MetricsFilter(venue="B"))]


@pytest.mark.parametrize(
    "params",
    [
        {"venue": "b"},
        {"venue": "A,B"},
        {"venue": "A" * 17},
        {"venue": "' OR 1=1 --"},
        {"outcome": "crashed"},
    ],
)
@pytest.mark.parametrize("page", ADMIN_PAGES)
def test_filters_are_checked(
    client: TestClient, provider: FakeProvider, page: str, params: dict[str, str]
) -> None:
    sign_in(client, provider, "admin")
    assert client.get(page, params=params).status_code == 422


@pytest.mark.parametrize("days", [0, -1, MAX_REPORT_DAYS + 1, "week"])
@pytest.mark.parametrize("page", ADMIN_PAGES)
def test_the_number_of_days_is_checked(
    client: TestClient, provider: FakeProvider, page: str, days: int | str
) -> None:
    sign_in(client, provider, "admin")
    assert client.get(page, params={"days": days}).status_code == 422


def saved_question(minutes_ago: int, **changes: object) -> QuestionMetrics:
    values: dict[str, object] = {
        "id": uuid4(),
        "created_at": datetime.now(UTC) - timedelta(minutes=minutes_ago),
        "venues": ("A",),
        "outcome": "answered",
        "total_ms": 1200,
        "prompt_version": "v2",
        "steps_ms": {"clean": 30, "search": 10, "tool_choice": 500, "answer": 650},
        "calls": (
            ModelCall("tool_choice", "lite", "ok", 1, 500.0, input_tokens=90, output_tokens=2),
            ModelCall("answer", "flash", "skipped", 0, 0.0),
            ModelCall(
                "answer", "lite", "ok", 1, 640.0, fallback=True, input_tokens=900, output_tokens=40
            ),
        ),
        "passages": 5,
    }
    values.update(changes)
    return QuestionMetrics(**values)  # type: ignore[arg-type]


def test_an_admin_pages_through_the_questions(
    client: TestClient, provider: FakeProvider, metrics: MemoryMetricsStore
) -> None:
    metrics.saved.extend(saved_question(minutes) for minutes in range(5))
    sign_in(client, provider, "admin")

    response = client.get(
        QUESTIONS,
        params={"days": 1, "sort": "slowest", "page": 2, "page_size": 2, "outcome": "answered"},
    )

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert (body["total"], len(body["items"])) == (5, 2)
    assert metrics.pages == [
        {
            "days": 1,
            "filters": MetricsFilter(outcome="answered"),
            "sort": "slowest",
            "page": 2,
            "page_size": 2,
        }
    ]


@pytest.mark.parametrize(
    "params", [{"sort": "random"}, {"page": 0}, {"page_size": 0}, {"page_size": MAX_PAGE_SIZE + 1}]
)
def test_the_page_is_checked(
    client: TestClient, provider: FakeProvider, params: dict[str, str | int]
) -> None:
    sign_in(client, provider, "admin")
    assert client.get(QUESTIONS, params=params).status_code == 422


def test_an_admin_exports_the_questions_as_csv_without_text(
    client: TestClient, provider: FakeProvider, metrics: MemoryMetricsStore
) -> None:
    metrics.saved.extend(
        [
            saved_question(30, support=0.88),
            saved_question(
                10,
                venues=("A", "C"),
                outcome="failed",
                reason="model_busy",
                steps_ms={"clean": 20},
                calls=(),
            ),
        ]
    )
    sign_in(client, provider, "admin")

    response = client.get(EXPORT, params={"days": 7, "venue": "A"})

    assert response.status_code == 200
    assert response.headers["content-type"] == "text/csv; charset=utf-8"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-disposition"] == (
        'attachment; filename="question-metrics-7d.csv"'
    )
    rows = list(csv.DictReader(io.StringIO(response.text)))
    assert [(row["venues"], row["outcome"], row["reason"]) for row in rows] == [
        ("A", "answered", ""),
        ("A C", "failed", "model_busy"),
    ]
    first = rows[0]
    assert (first["total_ms"], first["tool_choice_ms"], first["lookup_ms"]) == ("1200", "500", "")
    assert (first["model_requests"], first["skipped"], first["fallback_answer"]) == (
        "2",
        "1",
        "True",
    )
    assert first["models"] == "lite flash"
    assert (first["support"], first["weak_support"]) == ("0.88", "False")
    assert metrics.pages[-1]["sort"] == "oldest"
    assert metrics.pages[-1]["filters"] == MetricsFilter(venue="A")


def test_an_export_cell_never_starts_a_formula() -> None:
    from exhibition_assistant.api.admin import _cell  # noqa: PLC0415 - a private helper

    assert [_cell(value) for value in ["=1+1", "+1", "-1", "@SUM(A1)", "A", None, 5]] == [
        "'=1+1",
        "'+1",
        "'-1",
        "'@SUM(A1)",
        "A",
        "",
        "5",
    ]


@pytest.mark.parametrize("username", ["anna", "bohdan", "claire"])
@pytest.mark.parametrize("page", ADMIN_PAGES)
def test_other_users_may_not_read_the_metrics(
    client: TestClient,
    provider: FakeProvider,
    metrics: MemoryMetricsStore,
    username: str,
    page: str,
) -> None:
    sign_in(client, provider, username)

    response = client.get(page)

    assert response.status_code == 403
    assert response.headers["cache-control"] == "no-store"
    assert metrics.reports == []
    assert metrics.pages == []


@pytest.mark.parametrize("page", ADMIN_PAGES)
def test_the_metrics_need_a_session(
    client: TestClient, metrics: MemoryMetricsStore, page: str
) -> None:
    assert client.get(page).status_code == 401
    assert metrics.reports == []
    assert metrics.pages == []
