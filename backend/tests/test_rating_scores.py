"""Answer ratings as scores on their traces in Langfuse (ADR-0032)."""

import json
from collections.abc import MutableMapping
from typing import Any
from uuid import uuid4

import httpx2
import pytest
from pydantic import ValidationError

from exhibition_assistant.observability import telemetry
from exhibition_assistant.observability.scores import LangfuseRatingScores, scores_url
from exhibition_assistant.services import create_rating_scores
from tests.conftest import Exported
from tests.fakes import (
    Clock,
    FakeSearch,
    MemoryChatStore,
    RecordingScores,
    make_assistant,
    make_settings,
    passage,
    user_session,
)
from tests.lookups import http_client

pytestmark = pytest.mark.anyio

ENDPOINT = "https://cloud.langfuse.com/api/public/otel"
SCORES = "https://cloud.langfuse.com/api/public/scores"
TRACE = "4bf92f3577b34da6a3ce929d0e0e4736"
QUESTION = "How long may a crate wait after delivery?"
ANNA = user_session("anna")


async def test_a_rating_becomes_a_score_on_the_trace_that_answered(
    clock: Clock, exported: Exported
) -> None:
    store, scores = MemoryChatStore(), RecordingScores()
    assistant = make_assistant(
        clock=clock, store=store, search=FakeSearch([passage()]), scores=scores
    )
    chat = await assistant.start_chat(ANNA)
    with telemetry.span("POST /api/chats/{chat_id}/messages"):
        message, _ = await assistant.ask(ANNA, chat.id, QUESTION)

    traces = {format(span.context.trace_id, "032x") for span in exported.spans.get_finished_spans()}
    assert message.trace_id is not None
    assert traces == {message.trace_id}
    await assistant.rate(ANNA, chat.id, message.id, "down")
    await assistant.rate(ANNA, chat.id, message.id, None)
    assert scores.sent == [
        (message.id, message.trace_id, "down"),
        (message.id, message.trace_id, None),
    ]


async def test_without_a_trace_a_rating_stays_in_the_chat_only(clock: Clock) -> None:
    store, scores = MemoryChatStore(), RecordingScores()
    assistant = make_assistant(
        clock=clock, store=store, search=FakeSearch([passage()]), scores=scores
    )
    chat = await assistant.start_chat(ANNA)
    message, _ = await assistant.ask(ANNA, chat.id, QUESTION)

    await assistant.rate(ANNA, chat.id, message.id, "up")
    assert message.trace_id is None
    assert [stored.rating for stored in store.stored] == ["up"]
    assert scores.sent == []


def langfuse(status: int = 200, seen: list[httpx2.Request] | None = None) -> LangfuseRatingScores:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if seen is not None:
            seen.append(request)
        return httpx2.Response(status, json={"id": "score"})

    return LangfuseRatingScores(
        http_client(httpx2.MockTransport(handler)),
        otel_endpoint=ENDPOINT,
        headers={"authorization": "Basic a2V5OnNlY3JldA=="},
        environment="development",
    )


async def test_a_rating_is_sent_as_a_boolean_score_with_an_id_of_its_message() -> None:
    seen: list[httpx2.Request] = []
    message_id = uuid4()

    await langfuse(seen=seen).rated(message_id, TRACE, "up")
    await langfuse(seen=seen).rated(message_id, TRACE, "down")

    assert [(request.method, str(request.url)) for request in seen] == [("POST", SCORES)] * 2
    assert seen[0].headers["authorization"] == "Basic a2V5OnNlY3JldA=="
    assert [json.loads(request.content) for request in seen] == [
        {
            "id": f"rating-{message_id}",
            "traceId": TRACE,
            "name": "user_rating",
            "value": value,
            "dataType": "BOOLEAN",
            "environment": "development",
        }
        for value in (1, 0)
    ]


async def test_taking_a_rating_back_deletes_its_score() -> None:
    seen: list[httpx2.Request] = []
    message_id = uuid4()

    await langfuse(seen=seen).rated(message_id, TRACE, None)
    await langfuse(status=404).rated(message_id, TRACE, None)

    assert [(request.method, str(request.url)) for request in seen] == [
        ("DELETE", f"{SCORES}/rating-{message_id}")
    ]


async def test_a_failed_score_is_logged_and_dropped(
    captured_logs: list[MutableMapping[str, Any]],
) -> None:
    def unreachable(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    down = LangfuseRatingScores(
        http_client(httpx2.MockTransport(unreachable)),
        otel_endpoint=ENDPOINT,
        headers={},
        environment="development",
    )
    await down.rated(uuid4(), TRACE, "up")
    await langfuse(status=500).rated(uuid4(), TRACE, "down")

    failures = [log for log in captured_logs if log["event"] == "rating_score_failed"]
    assert [(log.get("error_type"), log.get("status")) for log in failures] == [
        ("ConnectError", None),
        (None, 500),
    ]


@pytest.mark.parametrize("endpoint", [ENDPOINT, f"{ENDPOINT}/"])
def test_the_score_api_is_beside_langfuses_otel_endpoint(endpoint: str) -> None:
    assert scores_url(endpoint) == SCORES


def test_ratings_need_traces_that_go_to_langfuse() -> None:
    with pytest.raises(ValidationError, match="telemetry_ratings"):
        make_settings(telemetry_ratings=True)
    with pytest.raises(ValidationError, match="telemetry_ratings"):
        make_settings(telemetry_ratings=True, telemetry_endpoint="https://otlp.example")

    settings = make_settings(telemetry_ratings=True, telemetry_endpoint=ENDPOINT)
    assert isinstance(
        create_rating_scores(settings, http=httpx2.AsyncClient()), LangfuseRatingScores
    )
    assert (
        create_rating_scores(make_settings(telemetry_endpoint=ENDPOINT), http=httpx2.AsyncClient())
        is None
    )
