"""A record of every model call a question makes, for the admin metrics (ADR-0020).

The workflow opens a recording for each question; whatever model adapter it uses notes each call
into it, including calls that failed or were skipped, so a question that ends in an error still
shows what it cost. A call is noted with counts and durations only, never with text; its span
may carry the masked request and reply when telemetry text is on (ADR-0026).
"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Literal

from pydantic.dataclasses import dataclass

from exhibition_assistant.llm.model import Purpose
from exhibition_assistant.observability import telemetry

# "skipped": not sent, because the model is resting after its quota ran out.
CallOutcome = Literal[
    "ok", "rate_limited", "unavailable", "refused", "invalid_response", "cancelled", "skipped"
]


@dataclass(frozen=True, slots=True)
class ModelCall:
    purpose: Purpose
    model: str
    outcome: CallOutcome
    attempts: int  # requests sent to the provider; 0 when skipped
    duration_ms: float
    status: int | None = None
    fallback: bool = False
    input_tokens: int = 0
    output_tokens: int = 0


_recording: ContextVar[list[ModelCall] | None] = ContextVar("model_calls", default=None)


@contextmanager
def recording_model_calls() -> Iterator[list[ModelCall]]:
    """Collect the model calls made inside the block, in order."""
    calls: list[ModelCall] = []
    token = _recording.set(calls)
    try:
        yield calls
    finally:
        _recording.reset(token)


def note_model_call(call: ModelCall, *, request: Any = None, reply: Any = None) -> None:
    """Add a call to the current recording, and a span for it when telemetry is exported.

    ``request`` and ``reply`` are what went to and came from the provider, masked; they reach
    the span only when telemetry text is on.
    """
    telemetry.finished_span(
        f"chat {call.model}",
        call.duration_ms,
        {
            "gen_ai.operation.name": "chat",
            "gen_ai.request.model": call.model,
            "gen_ai.usage.input_tokens": call.input_tokens,
            "gen_ai.usage.output_tokens": call.output_tokens,
            "purpose": call.purpose,
            "outcome": call.outcome,
            "attempts": call.attempts,
            "status": call.status,
            "fallback": call.fallback,
            **telemetry.text(given=request, returned=reply),
        },
    )
    calls = _recording.get()
    if calls is not None:
        calls.append(call)
