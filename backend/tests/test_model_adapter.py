"""The OpenAI-compatible adapter against a mocked provider: request shape, retries, limits, logs."""

import asyncio
import json
from collections.abc import Callable, MutableMapping
from typing import Any

import httpx2
import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import SecretStr

from exhibition_assistant.llm.calls import recording_model_calls
from exhibition_assistant.llm.model import (
    Message,
    ModelBusyError,
    ModelUnavailableError,
    Purpose,
    ToolCall,
)
from exhibition_assistant.llm.openai_compatible import (
    DEFAULT_REST_SECONDS,
    MAX_RESPONSE_BYTES,
    MAX_RETRY_AFTER_SECONDS,
    OpenAICompatibleModel,
)
from exhibition_assistant.observability import telemetry

pytestmark = pytest.mark.anyio

BASE_URL = "https://models.example.test/v1beta/openai"
KEY = "test-key-not-a-secret"
FALLBACK = {"answer": "fallback-model"}
TOOL = {
    "type": "function",
    "function": {"name": "get_exhibit", "description": "Look up an exhibit", "parameters": {}},
}

Handler = Callable[[httpx2.Request], httpx2.Response]


def completion_body(
    content: Any = "The crate may wait 12 hours. [S1]",
    *,
    tool_calls: list[dict[str, Any]] | None = None,
    finish_reason: str = "stop",
) -> dict[str, Any]:
    message: dict[str, Any] = {"role": "assistant", "content": content}
    if tool_calls is not None:
        message["tool_calls"] = tool_calls
    return {
        "id": "chatcmpl-1",
        "model": "answer-model",
        "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
        "usage": {"prompt_tokens": 120, "completion_tokens": 14, "total_tokens": 134},
    }


class Provider:
    """Answers each request with the next response; records the requests."""

    def __init__(self, *responses: httpx2.Response | Handler) -> None:
        self.responses = list(responses)
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        response = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        return response(request) if callable(response) else response

    def bodies(self) -> list[dict[str, Any]]:
        return [json.loads(request.content) for request in self.requests]


class Sleeps(list[float]):
    async def __call__(self, seconds: float) -> None:
        self.append(seconds)


def model(
    provider: Provider, sleeps: Sleeps | None = None, **overrides: Any
) -> OpenAICompatibleModel:
    settings: dict[str, Any] = {
        "base_url": BASE_URL,
        "api_key": SecretStr(KEY),
        "models": {"tool_choice": "tool-model", "answer": "answer-model"},
        "http": httpx2.AsyncClient(transport=httpx2.MockTransport(provider)),
        "timeout": 5.0,
        "max_output_tokens": {"tool_choice": 256, "answer": 1024},
        "sleep": sleeps if sleeps is not None else Sleeps(),
    }
    settings.update(overrides)
    return OpenAICompatibleModel(**settings)


def ok(body: dict[str, Any] | None = None) -> httpx2.Response:
    return httpx2.Response(200, json=body or completion_body())


# Requests


async def test_an_answer_request_has_the_answer_model_no_tools_and_no_randomness() -> None:
    provider = Provider(ok())
    messages = [Message("system", "Answer from the sources."), Message("user", "<sources>...")]

    completion = await model(provider).complete("answer", messages)

    request = provider.requests[0]
    assert str(request.url) == f"{BASE_URL}/chat/completions"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert provider.bodies()[0] == {
        "model": "answer-model",
        "messages": [
            {"role": "system", "content": "Answer from the sources."},
            {"role": "user", "content": "<sources>..."},
        ],
        "temperature": 0,
        "max_tokens": 1024,
    }
    assert completion.text == "The crate may wait 12 hours. [S1]"
    assert (completion.input_tokens, completion.output_tokens) == (120, 14)
    assert not completion.truncated


async def test_a_tool_choice_request_offers_the_tools_and_replays_earlier_calls() -> None:
    provider = Provider(ok())
    call = ToolCall(id="call_1", name="get_exhibit", arguments='{"id": "EX-2"}')
    messages = [
        Message("system", "Choose a tool."),
        Message("user", "EX-2?"),
        Message("assistant", "", tool_calls=(call,)),
        Message("tool", '{"error": "not allowed"}', tool_call_id="call_1"),
    ]

    await model(provider, reasoning_effort="low").complete("tool_choice", messages, tools=[TOOL])

    body = provider.bodies()[0]
    assert body["model"] == "tool-model"
    assert body["max_tokens"] == 256
    assert body["tools"] == [TOOL]
    assert body["tool_choice"] == "auto"
    assert body["reasoning_effort"] == "low"
    assert body["messages"][2:] == [
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "get_exhibit", "arguments": '{"id": "EX-2"}'},
                }
            ],
        },
        {"role": "tool", "content": '{"error": "not allowed"}', "tool_call_id": "call_1"},
    ]


async def test_a_tool_call_goes_back_with_its_thought_signature() -> None:
    # Gemini 3 refuses a replayed call without the signature it sent with the call (400).
    signature = {"google": {"thought_signature": "EqMBCqAB"}}
    tool_call = {
        "id": "call_1",
        "type": "function",
        "function": {"name": "get_exhibit", "arguments": '{"id": "EX-2"}'},
        "extra_content": signature,
    }
    provider = Provider(ok(completion_body(None, tool_calls=[tool_call])), ok())
    chosen = model(provider)
    messages = [Message("user", "EX-2?")]

    completion = await chosen.complete("tool_choice", messages, tools=[TOOL])
    messages += [
        Message("assistant", "", tool_calls=completion.tool_calls),
        Message("tool", '{"error": "not allowed"}', tool_call_id="call_1"),
    ]
    await chosen.complete("tool_choice", messages, tools=[TOOL])

    assert provider.bodies()[1]["messages"][1]["tool_calls"] == [tool_call]


async def test_the_answer_model_is_never_offered_tools() -> None:
    provider = Provider(ok())
    with pytest.raises(ValueError, match="no tools"):
        await model(provider).complete("answer", [Message("user", "hi")], tools=[TOOL])
    assert provider.requests == []


def test_a_missing_key_or_model_is_refused() -> None:
    provider = Provider(ok())
    with pytest.raises(ValueError, match="key is missing"):
        model(provider, api_key=SecretStr(""))
    with pytest.raises(ValueError, match="no model configured"):
        model(provider, models={"tool_choice": "tool-model"})


# Responses


async def test_tool_calls_are_read_with_string_or_object_arguments() -> None:
    calls = [
        {
            "id": "call_a",
            "type": "function",
            "function": {"name": "get_exhibit", "arguments": '{"id": "EX-1"}'},
        },
        {"type": "function", "function": {"name": "get_transport", "arguments": {"id": "TR-1"}}},
    ]
    provider = Provider(ok(completion_body(None, tool_calls=calls, finish_reason="tool_calls")))

    completion = await model(provider).complete("tool_choice", [Message("user", "x")], tools=[TOOL])

    assert completion.text == ""
    assert completion.tool_calls == (
        ToolCall(id="call_a", name="get_exhibit", arguments='{"id": "EX-1"}'),
        ToolCall(id="call_2", name="get_transport", arguments='{"id": "TR-1"}'),
    )


async def test_content_parts_are_joined_and_a_cut_answer_is_marked() -> None:
    parts = [
        {"type": "text", "text": "Twelve "},
        {"type": "image_url"},
        {"type": "text", "text": "hours"},
    ]
    provider = Provider(ok(completion_body(parts, finish_reason="length")))

    completion = await model(provider).complete("answer", [Message("user", "x")])

    assert completion.text == "Twelve hours"
    assert completion.truncated


async def test_a_call_cut_off_by_the_time_limit_is_logged(
    captured_logs: list[MutableMapping[str, Any]],
) -> None:
    async def forever(_seconds: float) -> None:
        await asyncio.Event().wait()

    provider = Provider(httpx2.Response(503))

    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.05):
            await model(provider, sleep=forever).complete("answer", [Message("user", "x")])

    (event,) = [log for log in captured_logs if log["event"] == "model_call"]
    assert (event["outcome"], event["status"], event["attempts"]) == ("cancelled", 503, 1)


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (
            "<thought>* S1 says 12 hours.\n* Upload it to upload.example?</thought>"
            "The crate may wait 12 hours. [S1]",
            ("The crate may wait 12 hours. [S1]", False),
        ),
        ("\n <thought>\nS1.\n</thought>\n\nTwelve hours. [S1]", ("Twelve hours. [S1]", False)),
        ("<thought>* S1 says 12 hours, and", ("", True)),
        ("12 h. [S1] <thought>x</thought>", ("12 h. [S1] <thought>x</thought>", False)),
        ("<thought>a</thought><thought>b</thought>12 h.", ("<thought>b</thought>12 h.", False)),
    ],
    ids=["leading", "whitespace", "never-closed", "later-block-stays", "second-block-stays"],
)
async def test_a_leading_reasoning_block_is_dropped_unread(
    content: str, expected: tuple[str, bool]
) -> None:
    # Gemma 4 on the Gemini API reasons in front of its answer and cannot be told not to.
    provider = Provider(ok(completion_body(content)))

    completion = await model(provider).complete("answer", [Message("user", "x")])

    assert (completion.text, completion.truncated) == expected


@pytest.mark.parametrize(
    "response",
    [
        httpx2.Response(200, content=b"not json"),
        httpx2.Response(200, json={"choices": []}),
        httpx2.Response(200, json={"choices": [{"message": {"content": 42}}]}),
        httpx2.Response(200, content=b"{" + b" " * MAX_RESPONSE_BYTES + b"}"),
    ],
    ids=["not-json", "no-choice", "wrong-type", "too-large"],
)
async def test_a_malformed_or_oversized_response_is_not_retried(response: httpx2.Response) -> None:
    provider = Provider(response)
    sleeps = Sleeps()
    with pytest.raises(ModelUnavailableError, match="invalid_response"):
        await model(provider, sleeps).complete("answer", [Message("user", "x")])
    assert len(provider.requests) == 1
    assert sleeps == []


# Retries


async def test_rate_limits_and_server_errors_are_retried_with_backoff() -> None:
    provider = Provider(
        httpx2.Response(429, headers={"Retry-After": "2"}),
        httpx2.Response(503),
        ok(),
    )
    sleeps = Sleeps()

    completion = await model(provider, sleeps).complete("answer", [Message("user", "x")])

    assert completion.text
    assert len(provider.requests) == 3
    assert sleeps == [2.0, 3.0]  # Retry-After first, then the second backoff step


async def test_a_wait_longer_than_a_question_has_is_not_retried() -> None:
    # Retrying after 10 seconds cannot help when the provider says to come back in an hour.
    provider = Provider(httpx2.Response(429, headers={"Retry-After": "3600"}), ok())
    sleeps = Sleeps()
    with pytest.raises(ModelBusyError):
        await model(provider, sleeps).complete("answer", [Message("user", "x")])
    assert len(provider.requests) == 1
    assert sleeps == []


async def test_a_short_retry_after_is_waited_for() -> None:
    provider = Provider(httpx2.Response(429, headers={"Retry-After": "2"}), ok())
    sleeps = Sleeps()
    await model(provider, sleeps).complete("answer", [Message("user", "x")])
    assert sleeps == [2.0]
    assert MAX_RETRY_AFTER_SECONDS >= 2.0


def quota_exceeded(delay: str = "46774s") -> httpx2.Response:
    """Google's answer when a model's free requests of the day are used up."""
    return httpx2.Response(
        429,
        json=[
            {
                "error": {
                    "code": 429,
                    "status": "RESOURCE_EXHAUSTED",
                    "details": [
                        {
                            "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                            "violations": [
                                {"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}
                            ],
                        },
                        {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": delay},
                    ],
                }
            }
        ],
    )


async def test_googles_retry_delay_in_the_error_body_is_read() -> None:
    provider = Provider(quota_exceeded("3s"), ok())
    sleeps = Sleeps()
    await model(provider, sleeps).complete("answer", [Message("user", "x")])
    assert sleeps == [3.0]


async def test_lasting_rate_limits_mean_busy() -> None:
    provider = Provider(httpx2.Response(429))
    with pytest.raises(ModelBusyError):
        await model(provider).complete("answer", [Message("user", "x")])
    assert len(provider.requests) == 3  # the first try and two retries


async def test_lasting_server_errors_and_network_errors_mean_unavailable() -> None:
    def broken(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("no route", request=request)

    for provider in (Provider(httpx2.Response(502)), Provider(broken)):
        with pytest.raises(ModelUnavailableError) as raised:
            await model(provider).complete("answer", [Message("user", "x")])
        assert not isinstance(raised.value, ModelBusyError)
        assert len(provider.requests) == 3


async def test_a_tool_choice_attempt_that_hangs_is_cut_off_and_sent_again() -> None:
    timeouts: list[float] = []

    def slow_once(request: httpx2.Request) -> httpx2.Response:
        timeouts.append(request.extensions["timeout"]["read"])
        if len(timeouts) == 1:
            raise httpx2.ReadTimeout("held", request=request)
        return ok()

    provider = Provider(slow_once)
    chosen = model(provider, attempt_timeouts={"tool_choice": 8.0})

    await chosen.complete("tool_choice", [Message("user", "x")], tools=[TOOL])
    await chosen.complete("answer", [Message("user", "x")])

    assert timeouts == [8.0, 8.0, 5.0]


@pytest.mark.parametrize("status", [400, 401, 403, 404])
async def test_a_refused_request_is_not_retried(status: int) -> None:
    provider = Provider(httpx2.Response(status, json={"error": {"message": "bad key"}}))
    with pytest.raises(ModelUnavailableError, match="refused"):
        await model(provider).complete("answer", [Message("user", "x")])
    assert len(provider.requests) == 1


# Fallback


@pytest.mark.parametrize(
    "failure",
    [
        httpx2.Response(429, headers={"Retry-After": "30"}),
        httpx2.Response(503),
        httpx2.Response(404, json={"error": {"message": "model not found"}}),
        httpx2.Response(200, content=b"not json"),
    ],
    ids=["rate-limited", "unavailable", "refused", "invalid-response"],
)
async def test_the_fallback_answers_at_once_when_the_main_model_fails(
    failure: httpx2.Response,
) -> None:
    # Gemini Flash's free tier allows 20 requests a day; Flash-Lite then answers (ADR-0016).
    provider = Provider(failure, ok())
    sleeps = Sleeps()

    completion = await model(provider, sleeps, fallback_models=FALLBACK).complete(
        "answer", [Message("user", "x")]
    )

    assert [body["model"] for body in provider.bodies()] == ["answer-model", "fallback-model"]
    assert sleeps == []  # the main model is not retried: the fallback is faster
    assert completion.model == "fallback-model"
    assert completion.text == "The crate may wait 12 hours. [S1]"


async def test_the_fallback_gets_the_retries_and_its_own_failure_is_reported() -> None:
    busy = Provider(httpx2.Response(503), httpx2.Response(429))
    sleeps = Sleeps()
    with pytest.raises(ModelBusyError):
        await model(busy, sleeps, fallback_models=FALLBACK).complete(
            "answer", [Message("user", "x")]
        )
    assert [body["model"] for body in busy.bodies()] == ["answer-model"] + ["fallback-model"] * 3
    assert sleeps == [1.0, 3.0]

    down = Provider(httpx2.Response(429), httpx2.Response(502))
    with pytest.raises(ModelUnavailableError) as raised:
        await model(down, fallback_models=FALLBACK).complete("answer", [Message("user", "x")])
    assert not isinstance(raised.value, ModelBusyError)


@pytest.mark.parametrize(
    ("purpose", "fallbacks"),
    [("tool_choice", FALLBACK), ("answer", {"answer": ""})],
    ids=["other-purpose", "empty"],
)
async def test_without_a_fallback_the_main_model_keeps_its_retries(
    purpose: Purpose, fallbacks: dict[Purpose, str]
) -> None:
    provider = Provider(httpx2.Response(503))
    tools = [TOOL] if purpose == "tool_choice" else []
    with pytest.raises(ModelUnavailableError):
        await model(provider, fallback_models=fallbacks).complete(
            purpose, [Message("user", "x")], tools=tools
        )
    expected = "tool-model" if purpose == "tool_choice" else "answer-model"
    assert [body["model"] for body in provider.bodies()] == [expected] * 3


async def test_a_completion_names_the_model_asked_not_the_one_the_reply_names() -> None:
    body = completion_body()
    body["model"] = "models/answer-model-001"
    completion = await model(Provider(ok(body))).complete("answer", [Message("user", "x")])
    assert completion.model == "answer-model"


# Logs


async def test_logs_hold_counts_never_text_arguments_or_the_key(
    captured_logs: list[MutableMapping[str, Any]],
) -> None:
    private_question = "What about [PHONE_1] and crate 4711?"
    calls = [
        {
            "id": "c",
            "type": "function",
            "function": {"name": "get_exhibit", "arguments": '{"id": "EX-4711"}'},
        }
    ]
    provider = Provider(
        httpx2.Response(503),
        ok(completion_body("Secret answer text", tool_calls=calls)),
    )

    await model(provider).complete("tool_choice", [Message("user", private_question)], tools=[TOOL])
    with pytest.raises(ModelUnavailableError):
        await model(Provider(httpx2.Response(401))).complete(
            "answer", [Message("user", private_question)]
        )

    events = [log for log in captured_logs if log["event"] == "model_call"]
    assert [(e["purpose"], e["outcome"], e["attempts"]) for e in events] == [
        ("tool_choice", "ok", 2),
        ("answer", "refused", 1),
    ]
    assert events[0]["tool_calls"] == 1
    assert events[0]["input_tokens"] == 120
    logged = json.dumps(captured_logs, default=str)
    for text in (private_question, "Secret answer text", "EX-4711", KEY, "PHONE_1"):
        assert text not in logged


async def test_logs_show_when_the_fallback_answered(
    captured_logs: list[MutableMapping[str, Any]],
) -> None:
    provider = Provider(httpx2.Response(429), ok())

    await model(provider, fallback_models=FALLBACK).complete("answer", [Message("user", "x")])

    events = [log for log in captured_logs if log["event"] == "model_call"]
    assert [(e["model"], e["outcome"], e["attempts"], e.get("fallback")) for e in events] == [
        ("answer-model", "rate_limited", 1, None),
        ("fallback-model", "ok", 1, True),
    ]


# Rest after the quota runs out, and call notes for the metrics (ADR-0020)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


async def test_a_main_model_out_of_quota_rests_while_the_fallback_answers() -> None:
    provider = Provider(quota_exceeded("46774s"), ok())
    clock = Clock()
    adapter = model(provider, fallback_models=FALLBACK, monotonic=clock)
    question = [Message("user", "x")]

    await adapter.complete("answer", question)
    await adapter.complete("answer", question)
    clock.now += 46774 - 1
    await adapter.complete("answer", question)

    assert [body["model"] for body in provider.bodies()] == ["answer-model"] + [
        "fallback-model"
    ] * 3
    clock.now += 2  # the wait is over: the main model is asked again
    await adapter.complete("answer", question)
    assert provider.bodies()[-1]["model"] == "answer-model"


async def test_a_rate_limit_without_a_wait_rests_the_main_model_for_a_minute() -> None:
    provider = Provider(httpx2.Response(429), ok())
    clock = Clock()
    adapter = model(provider, fallback_models=FALLBACK, monotonic=clock)
    question = [Message("user", "x")]

    await adapter.complete("answer", question)
    clock.now += DEFAULT_REST_SECONDS - 1
    await adapter.complete("answer", question)
    clock.now += 2
    await adapter.complete("answer", question)

    assert [body["model"] for body in provider.bodies()] == [
        "answer-model",
        "fallback-model",
        "fallback-model",
        "answer-model",
    ]


async def test_a_server_error_does_not_rest_the_main_model() -> None:
    provider = Provider(httpx2.Response(503), ok())
    adapter = model(provider, fallback_models=FALLBACK, monotonic=Clock())
    question = [Message("user", "x")]

    await adapter.complete("answer", question)
    await adapter.complete("answer", question)

    assert [body["model"] for body in provider.bodies()] == [
        "answer-model",
        "fallback-model",
        "answer-model",
    ]


async def test_every_call_is_noted_for_the_metrics_skipped_ones_included() -> None:
    provider = Provider(quota_exceeded(), ok())
    adapter = model(provider, fallback_models=FALLBACK, monotonic=Clock())

    with recording_model_calls() as calls:
        await adapter.complete("answer", [Message("user", "x")])
        await adapter.complete("answer", [Message("user", "x")])

    assert [(c.model, c.outcome, c.attempts, c.status, c.fallback) for c in calls] == [
        ("answer-model", "rate_limited", 1, 429, False),
        ("fallback-model", "ok", 1, None, True),
        ("answer-model", "skipped", 0, None, False),
        ("fallback-model", "ok", 1, None, True),
    ]
    assert [(c.input_tokens, c.output_tokens) for c in calls] == [
        (0, 0),
        (120, 14),
        (0, 0),
        (120, 14),
    ]
    assert all(c.purpose == "answer" and c.duration_ms >= 0 for c in calls)


async def test_calls_outside_a_recording_are_only_logged() -> None:
    provider = Provider(ok())
    with recording_model_calls() as calls:
        pass
    await model(provider).complete("answer", [Message("user", "x")])
    assert calls == []


# Masked text in traces (ADR-0026)


async def test_with_text_on_a_call_span_holds_the_request_and_the_reply() -> None:
    reply = completion_body(
        "<thought>reasoning</thought>None needed.",
        tool_calls=[
            {"id": "c1", "function": {"name": "get_exhibit", "arguments": '{"id":"EX-1"}'}}
        ],
    )
    provider = Provider(ok(reply))
    spans = InMemorySpanExporter()
    telemetry.install(spans, None, environment="test", batch=False, text=True)
    try:
        messages = [Message("system", "Pick a tool."), Message("user", "Climate for EX-1?")]
        await model(provider).complete("tool_choice", messages, tools=[TOOL])
    finally:
        telemetry.uninstall()

    (span,) = spans.get_finished_spans()
    attributes = dict(span.attributes or {})
    assert json.loads(str(attributes[telemetry.INPUT])) == {
        "messages": provider.bodies()[0]["messages"],
        "tools": ["get_exhibit"],
    }
    assert json.loads(str(attributes[telemetry.OUTPUT])) == {
        "text": "None needed.",
        "tool_calls": [{"name": "get_exhibit", "arguments": '{"id":"EX-1"}'}],
    }
    assert KEY not in span.to_json()


async def test_with_text_off_a_call_span_holds_no_text() -> None:
    provider = Provider(ok())
    spans = InMemorySpanExporter()
    telemetry.install(spans, None, environment="test", batch=False)
    try:
        await model(provider).complete("answer", [Message("user", "Climate for EX-1?")])
    finally:
        telemetry.uninstall()

    (span,) = spans.get_finished_spans()
    assert "EX-1" not in span.to_json()
    assert "12 hours" not in span.to_json()
