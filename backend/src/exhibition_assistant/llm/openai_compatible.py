"""Adapter for providers with an OpenAI-compatible chat completions API (ADR-0016).

The default configuration calls Google's Gemini API, but any compatible endpoint works through
config: base URL, key and model IDs. The adapter sends only what the workflow hands it: masked
text, numbered sources and the definitions of the tools the user may use.

It retries rate limits, server errors and timeouts a bounded number of times, but never when the
provider asks for a longer wait than ``MAX_RETRY_AFTER_SECONDS``. It reads at most
``MAX_RESPONSE_BYTES`` and validates the response shape. A purpose may have a shorter timeout
per attempt than the default: tool choice is a short request, so one that hangs is cut off
and sent again rather than waited for. A purpose may have a fallback model:
when the main model fails, for any reason, the fallback gets the same request at once. A main
model that hit its rate limit rests for as long as the provider asks, so its quota is not spent
on requests that cannot succeed: the fallback answers meanwhile (ADR-0020). A reasoning block in
front of the answer is dropped unread. Logs name the purpose, model, outcome, attempts, duration
and token counts; never prompts, answers, arguments or the key. Every call is also noted for the
admin metrics, with the same fields.
"""

import asyncio
import json
import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import replace
from http import HTTPStatus
from typing import Any, Final, cast, get_args

import httpx2
import structlog
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from exhibition_assistant.http_client import bearer, read_limited
from exhibition_assistant.llm.calls import CallOutcome, ModelCall, note_model_call
from exhibition_assistant.llm.model import (
    PURPOSES,
    Completion,
    Message,
    ModelBusyError,
    ModelUnavailableError,
    Purpose,
    ToolCall,
    check_tools_allowed,
)
from exhibition_assistant.observability import telemetry

logger = structlog.get_logger(__name__)

PROVIDER: Final = "openai-compatible"
MAX_RESPONSE_BYTES: Final = 1024 * 1024
MAX_ERROR_BYTES: Final = 64 * 1024
MAX_RETRY_AFTER_SECONDS: Final = 10.0
# How long a main model rests after a rate limit that names no wait, and at most.
DEFAULT_REST_SECONDS: Final = 60.0
MAX_REST_SECONDS: Final = 24 * 60 * 60.0
_RETRY_DELAY: Final = re.compile(r"(\d{1,9}(?:\.\d{1,9})?)s")
_BACKOFF_SECONDS: Final = (1.0, 3.0, 5.0)
_RETRYABLE_STATUS: Final = frozenset({429, 500, 502, 503, 504})
_RETRYABLE_OUTCOMES: Final = frozenset({"rate_limited", "unavailable"})
_CALL_OUTCOMES: Final = frozenset(get_args(CallOutcome))
# Gemma 4 on the Gemini API writes its reasoning in front of the answer, as
# "<thought>...</thought>", and the API has no switch to turn it off (ADR-0016). The reasoning
# is not part of the answer: it is dropped unread, so it is never checked, shown, stored or
# logged. A block anywhere else stays in the text, where the output check blocks it as markup.
_REASONING: Final = re.compile(r"\s*<thought>.*?</thought>\s*", re.DOTALL)
_REASONING_OPEN: Final = re.compile(r"\s*<thought>")

Sleep = Callable[[float], Awaitable[None]]


class _Response(BaseModel):
    model_config = ConfigDict(extra="ignore")


class _Function(_Response):
    name: str = Field(min_length=1, max_length=200)
    arguments: str | dict[str, Any] = "{}"


class _ToolCall(_Response):
    id: str = Field(default="", max_length=200)
    function: _Function
    extra_content: dict[str, Any] | None = None


class _Part(_Response):
    type: str = "text"
    text: str = ""


class _Message(_Response):
    content: str | list[_Part] | None = None
    tool_calls: list[_ToolCall] | None = None


class _Choice(_Response):
    message: _Message
    finish_reason: str | None = None


class _Usage(_Response):
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)


class _Completion(_Response):
    choices: list[_Choice] = Field(min_length=1)
    usage: _Usage = _Usage()


class _CallFailedError(Exception):
    def __init__(
        self, outcome: str, status: int | None, *, retry_after: float | None = None
    ) -> None:
        super().__init__(outcome)
        self.outcome = outcome
        self.status = status
        self.retry_after = retry_after


class OpenAICompatibleModel:
    def __init__(  # noqa: PLR0913 - every argument is a distinct setting
        self,
        *,
        base_url: str,
        api_key: SecretStr,
        models: Mapping[Purpose, str],
        http: httpx2.AsyncClient,
        timeout: float,
        max_output_tokens: Mapping[Purpose, int],
        attempt_timeouts: Mapping[Purpose, float] | None = None,
        fallback_models: Mapping[Purpose, str] | None = None,
        reasoning_effort: str | None = None,
        max_retries: int = 2,
        sleep: Sleep = asyncio.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if not api_key.get_secret_value():
            msg = "the model provider key is missing"
            raise ValueError(msg)
        missing = [purpose for purpose in PURPOSES if not models.get(purpose)]
        if missing:
            msg = f"no model configured for {missing}"
            raise ValueError(msg)
        self._url = f"{base_url}/chat/completions"
        self._key = api_key
        self._models = dict(models)
        self._fallback_models = {
            purpose: model for purpose, model in (fallback_models or {}).items() if model
        }
        self._http = http
        self._timeout = timeout
        self._attempt_timeouts = dict(attempt_timeouts or {})
        self._max_output_tokens = dict(max_output_tokens)
        self._reasoning_effort = reasoning_effort
        self._max_retries = max_retries
        self._sleep = sleep
        self._monotonic = monotonic
        self._resting_until: dict[str, float] = {}  # model ID -> monotonic time

    @property
    def provider(self) -> str:
        return PROVIDER

    def model_id(self, purpose: Purpose) -> str:
        return self._models[purpose]

    async def complete(
        self,
        purpose: Purpose,
        messages: Sequence[Message],
        *,
        tools: Sequence[Mapping[str, Any]] = (),
    ) -> Completion:
        check_tools_allowed(purpose, tools)
        main = self._models[purpose]
        fallback = self._fallback_models.get(purpose)
        try:
            if fallback is None:
                return await self._call(purpose, main, messages, tools, retries=self._max_retries)
            if self._resting(main):
                _note(purpose, main, "skipped", 0, time.perf_counter())
            else:
                try:
                    # The main model gets one attempt: its retries could wait longer than the
                    # question may take, while the fallback answers at once (ADR-0016).
                    return await self._call(purpose, main, messages, tools, retries=0)
                except _CallFailedError as failure:
                    if failure.outcome == "rate_limited":
                        self._rest(main, failure.retry_after)
            return await self._call(
                purpose, fallback, messages, tools, retries=self._max_retries, fallback=True
            )
        except _CallFailedError as failure:
            if failure.outcome == "rate_limited":
                raise ModelBusyError(failure.outcome) from None
            raise ModelUnavailableError(failure.outcome) from None

    def _resting(self, model: str) -> bool:
        until = self._resting_until.get(model)
        if until is None:
            return False
        if self._monotonic() < until:
            return True
        del self._resting_until[model]
        return False

    def _rest(self, model: str, retry_after: float | None) -> None:
        """Send nothing to ``model`` until the provider's wait is over (ADR-0020)."""
        seconds = DEFAULT_REST_SECONDS if retry_after is None else retry_after
        seconds = min(max(seconds, 0.0), MAX_REST_SECONDS)
        self._resting_until[model] = self._monotonic() + seconds
        logger.warning("model_resting", provider=self.provider, model=model, seconds=round(seconds))

    async def _call(  # noqa: PLR0913 - one call's settings
        self,
        purpose: Purpose,
        model: str,
        messages: Sequence[Message],
        tools: Sequence[Mapping[str, Any]],
        *,
        retries: int,
        fallback: bool = False,
    ) -> Completion:
        """The attempts with one model; raises the last failure when none succeeds."""
        body = self._body(purpose, model, messages, tools)
        timeout = self._attempt_timeouts.get(purpose, self._timeout)
        started = time.perf_counter()
        attempt = 0
        last_status: int | None = None
        try:
            while True:
                attempt += 1
                try:
                    completion = _parse(await self._post(body, timeout), model)
                except _CallFailedError as failure:
                    last_status = failure.status
                    if _worth_retrying(failure) and attempt <= retries:
                        await self._sleep(_delay(attempt, failure.retry_after))
                        continue
                    _note(purpose, model, failure, attempt, started, fallback=fallback, body=body)
                    raise
                _note(purpose, model, completion, attempt, started, fallback=fallback, body=body)
                return completion
        except asyncio.CancelledError:
            # The question ran out of time: log how far the call got, then let it end.
            cancelled = _CallFailedError("cancelled", last_status)
            _note(purpose, model, cancelled, attempt, started, fallback=fallback, body=body)
            raise

    def _body(
        self,
        purpose: Purpose,
        model: str,
        messages: Sequence[Message],
        tools: Sequence[Mapping[str, Any]],
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": model,
            "messages": [_message(message) for message in messages],
            "temperature": 0,
            "max_tokens": self._max_output_tokens[purpose],
        }
        if tools:
            body["tools"] = list(tools)
            body["tool_choice"] = "auto"
        if self._reasoning_effort:
            body["reasoning_effort"] = self._reasoning_effort
        return body

    async def _post(self, body: Mapping[str, Any], timeout: float) -> bytes:
        headers = bearer(self._key.get_secret_value())
        try:
            async with self._http.stream(
                "POST", self._url, json=body, headers=headers, timeout=timeout
            ) as response:
                if response.status_code != HTTPStatus.OK:
                    error, _ = await read_limited(response, MAX_ERROR_BYTES)
                    raise _status_failure(response.status_code, response.headers, error)
                data, complete = await read_limited(response, MAX_RESPONSE_BYTES)
                if not complete:
                    raise _CallFailedError("invalid_response", HTTPStatus.OK)
                return data
        except httpx2.HTTPError as error:
            raise _CallFailedError("unavailable", None) from error


def _note(  # noqa: PLR0913 - one call's result and where it came from
    purpose: Purpose,
    model: str,
    result: Completion | _CallFailedError | CallOutcome,
    attempts: int,
    started: float,
    *,
    fallback: bool = False,
    body: Mapping[str, Any] | None = None,
) -> None:
    """Log one call and note it for the admin metrics; ``body`` is the request that was sent."""
    duration_ms = 0.0 if result == "skipped" else round((time.perf_counter() - started) * 1000, 1)
    fields: dict[str, Any] = {
        "provider": PROVIDER,
        "purpose": purpose,
        "model": model,
        "attempts": attempts,
        "duration_ms": duration_ms,
    }
    if fallback:
        fields["fallback"] = True
    call = ModelCall(purpose, model, "ok", attempts, duration_ms, fallback=fallback)
    if isinstance(result, Completion):
        logger.info(
            "model_call",
            outcome="ok",
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            tool_calls=len(result.tool_calls),
            truncated=result.truncated,
            **fields,
        )
        call = replace(call, input_tokens=result.input_tokens, output_tokens=result.output_tokens)
    elif isinstance(result, _CallFailedError):
        logger.warning("model_call", outcome=result.outcome, status=result.status, **fields)
        call = replace(call, outcome=_outcome(result.outcome), status=result.status)
    else:
        logger.info("model_call", outcome=result, **fields)
        call = replace(call, outcome=result)
    if not telemetry.text_enabled():
        note_model_call(call)
        return
    note_model_call(
        call,
        request=_request_text(body) if body is not None else None,
        reply=_reply_text(result) if isinstance(result, Completion) else None,
    )


def _request_text(body: Mapping[str, Any]) -> dict[str, Any]:
    """The messages sent and the names of the tools offered, for a span (ADR-0026)."""
    tools = [tool["function"]["name"] for tool in body.get("tools", ())]
    return {"messages": body["messages"], **({"tools": tools} if tools else {})}


def _reply_text(completion: Completion) -> dict[str, Any]:
    """The reply as the workflow got it: no reasoning block, placeholders not filled in."""
    reply: dict[str, Any] = {"text": completion.text}
    if completion.tool_calls:
        reply["tool_calls"] = [
            {"name": call.name, "arguments": call.arguments} for call in completion.tool_calls
        ]
    return reply


def _outcome(value: str) -> CallOutcome:
    return cast("CallOutcome", value) if value in _CALL_OUTCOMES else "invalid_response"


def _worth_retrying(failure: _CallFailedError) -> bool:
    """A retryable failure, unless the provider asks for a longer wait than a question has."""
    if failure.outcome not in _RETRYABLE_OUTCOMES:
        return False
    return failure.retry_after is None or failure.retry_after <= MAX_RETRY_AFTER_SECONDS


def _message(message: Message) -> dict[str, Any]:
    serialised: dict[str, Any] = {"role": message.role, "content": message.content}
    if message.tool_calls:
        serialised["content"] = message.content or None
        serialised["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.name, "arguments": call.arguments},
                **({"extra_content": dict(call.replay)} if call.replay else {}),
            }
            for call in message.tool_calls
        ]
    if message.tool_call_id is not None:
        serialised["tool_call_id"] = message.tool_call_id
    return serialised


def _status_failure(status: int, headers: Mapping[str, str], body: bytes) -> _CallFailedError:
    if status == HTTPStatus.TOO_MANY_REQUESTS:
        return _CallFailedError("rate_limited", status, retry_after=_retry_after(headers, body))
    if status in _RETRYABLE_STATUS:
        return _CallFailedError("unavailable", status, retry_after=_retry_after(headers, body))
    # 400, 401, 403, 404: a wrong key, model ID or request; retrying cannot help.
    return _CallFailedError("refused", status)


def _retry_after(headers: Mapping[str, str], body: bytes = b"") -> float | None:
    """The wait the provider asks for: a Retry-After header, or Google's RetryInfo detail."""
    value = headers.get("retry-after", "")
    try:
        seconds = float(value)
    except ValueError:
        return _retry_delay(body)
    return seconds if seconds >= 0 else None


def _retry_delay(body: bytes) -> float | None:
    """``retryDelay`` of a ``google.rpc.RetryInfo`` error detail, such as ``"46774s"``."""
    try:
        parsed = json.loads(body)
    except ValueError:
        return None
    errors = parsed if isinstance(parsed, list) else [parsed]
    for item in errors:
        error = item.get("error") if isinstance(item, dict) else None
        details = error.get("details") if isinstance(error, dict) else None
        for detail in details if isinstance(details, list) else ():
            if not isinstance(detail, dict):
                continue
            kind, delay = detail.get("@type"), detail.get("retryDelay")
            if isinstance(kind, str) and kind.endswith("google.rpc.RetryInfo"):
                match = _RETRY_DELAY.fullmatch(delay) if isinstance(delay, str) else None
                if match:
                    return float(match.group(1))
    return None


def _delay(attempt: int, retry_after: float | None) -> float:
    if retry_after is not None:
        return min(retry_after, MAX_RETRY_AFTER_SECONDS)
    return _BACKOFF_SECONDS[min(attempt, len(_BACKOFF_SECONDS)) - 1]


def _parse(body: bytes, model: str) -> Completion:
    """The completion, under the model ID that was asked for, not the one the reply names."""
    try:
        parsed = _Completion.model_validate_json(body)
    except ValidationError:
        raise _CallFailedError("invalid_response", HTTPStatus.OK) from None
    choice = parsed.choices[0]
    content = choice.message.content
    if isinstance(content, list):
        text = "".join(part.text for part in content if part.type == "text")
    else:
        text = content or ""
    text, unfinished = _without_reasoning(text)
    calls = tuple(
        ToolCall(
            id=call.id or f"call_{index}",
            name=call.function.name,
            arguments=(
                call.function.arguments
                if isinstance(call.function.arguments, str)
                else json.dumps(call.function.arguments)
            ),
            replay=call.extra_content,
        )
        for index, call in enumerate(choice.message.tool_calls or (), start=1)
    )
    return Completion(
        text=text,
        tool_calls=calls,
        model=model,
        input_tokens=parsed.usage.prompt_tokens,
        output_tokens=parsed.usage.completion_tokens,
        truncated=choice.finish_reason == "length" or unfinished,
    )


def _without_reasoning(text: str) -> tuple[str, bool]:
    """The text without a leading reasoning block, and whether that block never closed."""
    if block := _REASONING.match(text):
        return text[block.end() :], False
    if _REASONING_OPEN.match(text):  # the model stopped while still reasoning
        return "", True
    return text, False
