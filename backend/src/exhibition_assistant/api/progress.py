"""A question's progress as server-sent events (ADR-0030).

The events carry step names, then the answer, a question back to the user, or an error; never
what a step found. The question runs in a task of its own: it goes on, and its answer is stored,
when the browser goes away.
"""

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Final

import structlog
from fastapi import Request
from fastapi.sse import EventSourceResponse, format_sse_event
from pydantic import BaseModel

from exhibition_assistant.api.dependencies import NO_STORE
from exhibition_assistant.api.errors import described
from exhibition_assistant.workflow.assistant import OnStep
from exhibition_assistant.workflow.metrics import Step

logger = structlog.get_logger(__name__)

# nginx passes each event on at once instead of collecting them.
_HEADERS: Final = {**NO_STORE, "X-Accel-Buffering": "no"}


@dataclass(frozen=True, slots=True)
class Reply:
    """How a question ends: the name of its last event, and the body of that event or answer."""

    event: str
    body: BaseModel


_Event = Step | Reply | Exception


async def answer_or_events(
    request: Request, answering: Callable[[OnStep], Awaitable[Reply]]
) -> Reply | EventSourceResponse:
    """The reply, or its events when the client accepts a stream of them."""
    if "text/event-stream" not in request.headers.get("accept", ""):
        return await answering(lambda _step: None)
    events: asyncio.Queue[_Event] = asyncio.Queue()

    async def run() -> None:
        try:
            events.put_nowait(await answering(events.put_nowait))
        except Exception as error:
            if described(error) is None:
                logger.exception("question_failed")
            events.put_nowait(error)

    questions: asyncio.TaskGroup = request.app.state.questions
    questions.create_task(run())
    first = await events.get()
    if isinstance(first, Exception):
        raise first  # refused before its first step: an ordinary error answer
    return EventSourceResponse(_stream(first, events), headers=_HEADERS)


async def _stream(event: _Event, events: asyncio.Queue[_Event]) -> AsyncIterator[bytes]:
    while isinstance(event, str):
        yield format_sse_event(event="step", data_str=json.dumps(event))
        event = await events.get()
    if isinstance(event, Reply):
        yield format_sse_event(event=event.event, data_str=event.body.model_dump_json())
        return
    status, detail, retry_after = described(event) or (500, "internal error", None)
    yield format_sse_event(
        event="error",
        data_str=json.dumps({"status": status, "detail": detail, "retry_after": retry_after}),
    )
