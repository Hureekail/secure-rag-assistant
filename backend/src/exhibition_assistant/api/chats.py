"""Chat routes: start, list, read and delete chats, ask a question (design section 3), continue
or discard an interrupted one (ADR-0030), and rate an answer (ADR-0024).

Every route needs a signed-in user, and every change also passes the CSRF checks. Responses
hold the user's own values restored from placeholders, so they are never cached. Answers are
plain text. The server's own texts, such as "I don't know", follow the language of the
question when it is clear, and ``Accept-Language`` otherwise (ADR-0022).

An answer comes in parts, each with the IDs it cites, and each cited document with the exact
sentences cited and their neighbours, in the document's language (ADR-0021).
"""

from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import datetime
from typing import Annotated, Any, Final, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from exhibition_assistant.api.admin import VENUE_PATTERN
from exhibition_assistant.api.dependencies import no_store
from exhibition_assistant.api.progress import Reply, answer_or_events
from exhibition_assistant.auth.dependencies import require_csrf, require_session
from exhibition_assistant.auth.service import Session
from exhibition_assistant.characters import is_control
from exhibition_assistant.language import guess_language
from exhibition_assistant.privacy.placeholders import Placeholder, restore
from exhibition_assistant.workflow.assistant import (
    Assistant,
    InputRequiredError,
    OnStep,
    OpenQuestion,
)
from exhibition_assistant.workflow.output_check import AnswerPart, answer_parts
from exhibition_assistant.workflow.store import Chat, Outcome, Rating, StoredMessage
from exhibition_assistant.workflow.texts import ASK_ID_TEXT, NO_ANSWER_TEXT, pick_language

QUESTION_MAX_CHARS: Final = 2000
TITLE_MAX_CHARS: Final = 80
RECORD_ID_MAX_CHARS: Final = 32
_ALLOWED_CONTROLS: Final = frozenset("\n\t")


def get_assistant(request: Request) -> Assistant:
    assistant: Assistant = request.app.state.services.assistant
    return assistant


SignedIn = Annotated[Session, Depends(require_session)]
AssistantService = Annotated[Assistant, Depends(get_assistant)]

router = APIRouter(prefix="/api/chats", tags=["chats"], dependencies=[Depends(no_store)])


VenueName = Annotated[str, Field(pattern=VENUE_PATTERN)]


class ChatIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    venues: list[VenueName] | None = Field(
        default=None,
        min_length=1,
        max_length=50,
        description="Venues the chat searches, all of them the user's; default: all the user's",
    )


class QuestionIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    question: str = Field(min_length=1, max_length=QUESTION_MAX_CHARS)

    @field_validator("question")
    @classmethod
    def _plain_text(cls, value: str) -> str:
        if any(is_control(c) and c not in _ALLOWED_CONTROLS for c in value):
            msg = "the question may not contain control characters"
            raise ValueError(msg)
        return value


class RatingIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rating: Rating | None = Field(
        description="Thumbs up or down on an answer; null takes the rating back"
    )


class RecordOut(BaseModel):
    system: str
    record_id: str


class SentenceOut(BaseModel):
    id: str = Field(description="As the answer cites it, such as S1.2")
    page: int
    text: str = Field(description="Exactly as indexed, in the document's language")


class SourceOut(BaseModel):
    id: str
    kind: Literal["document", "lookup"]
    document_id: str | None = None
    version: int | None = None
    title: str | None = None
    pages: list[int] | None = None
    language: str | None = None
    flagged: bool | None = Field(default=None, description="The document has text under review")
    sentences: list[SentenceOut] | None = Field(
        default=None, description="The cited sentences and their neighbours, in order"
    )
    link: str | None = Field(default=None, description="Opens the cited PDF; venue re-checked")
    tool: str | None = None
    outcome: str | None = None
    records: list[RecordOut] | None = None


class PartOut(BaseModel):
    text: str = Field(description="Part of the answer, without its citations")
    cites: list[str] = Field(description="Sentence (S1.2), passage (S1) or lookup (T1) IDs")


class MessageOut(BaseModel):
    id: UUID
    question: str
    answer: str
    outcome: Outcome
    parts: list[PartOut]
    sources: list[SourceOut]
    rating: Rating | None = Field(description="The user's own rating; answers only")
    created_at: datetime


class ChatOut(BaseModel):
    id: UUID
    title: str | None
    venues: list[str] = Field(description="The venues this chat searches")
    created_at: datetime
    updated_at: datetime


class ChatList(BaseModel):
    items: list[ChatOut]


class OpenQuestionOut(BaseModel):
    id: UUID
    question: str
    asks: str | None = Field(
        description="What to ask the user: the question waits for a record's ID. Null if it was"
        " interrupted"
    )


class IdReplyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    record_id: str | None = Field(max_length=RECORD_ID_MAX_CHARS)


class ChatDetail(BaseModel):
    chat: ChatOut
    messages: list[MessageOut]
    open_question: OpenQuestionOut | None = Field(
        description="A question that waits for its user, or was cut off by a restart"
    )


WAITING: Final[dict[int | str, dict[str, Any]]] = {
    status.HTTP_202_ACCEPTED: {"model": OpenQuestionOut, "description": "Waits for its user"}
}


@router.post("", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_csrf)])
async def start_chat(
    session: SignedIn, assistant: AssistantService, body: ChatIn | None = None
) -> ChatOut:
    venues = body.venues if body is not None else None
    return _chat_view(await assistant.start_chat(session, venues), [])


@router.get("")
async def list_chats(session: SignedIn, assistant: AssistantService) -> ChatList:
    listed = await assistant.chats(session)
    return ChatList(items=[_chat_view(chat, placeholders) for chat, placeholders in listed])


@router.get("/{chat_id}")
async def read_chat(
    chat_id: UUID, request: Request, session: SignedIn, assistant: AssistantService
) -> ChatDetail:
    chat, messages, placeholders = await assistant.chat(session, chat_id)
    language = pick_language(request.headers.get("accept-language"))
    title = messages[0].question if messages else None
    waiting = await assistant.open_question(session, chat_id)
    return ChatDetail(
        chat=_chat_view(chat, placeholders, title=title),
        messages=[_message_view(message, placeholders, language) for message in messages],
        open_question=_open_view(waiting, language) if waiting is not None else None,
    )


@router.delete(
    "/{chat_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(require_csrf)]
)
async def delete_chat(chat_id: UUID, session: SignedIn, assistant: AssistantService) -> None:
    await assistant.delete_chat(session, chat_id)


@router.post(
    "/{chat_id}/messages",
    status_code=status.HTTP_201_CREATED,
    response_model=MessageOut,
    responses=WAITING,
    dependencies=[Depends(require_csrf)],
)
async def ask(
    chat_id: UUID,
    body: QuestionIn,
    request: Request,
    session: SignedIn,
    assistant: AssistantService,
) -> Any:
    """The answer, or 202 and what to ask the user. With ``Accept: text/event-stream``, the steps
    as they start, then the same."""
    return await _answer(
        request, lambda on_step: assistant.ask(session, chat_id, body.question, on_step)
    )


@router.post(
    "/{chat_id}/runs/{run_id}/resume",
    status_code=status.HTTP_201_CREATED,
    response_model=MessageOut,
    responses=WAITING,
    dependencies=[Depends(require_csrf)],
)
async def resume_question(  # noqa: PLR0913 - the path, the body and the services
    *,
    chat_id: UUID,
    run_id: UUID,
    request: Request,
    session: SignedIn,
    assistant: AssistantService,
    body: IdReplyIn | None = None,
) -> Any:
    """Continue an open question after its last finished step (ADR-0030), answered like a new
    one. A question that waits for an ID goes on with the one in the body, or without one."""
    record_id = body.record_id if body is not None else None
    return await _answer(
        request,
        lambda on_step: assistant.resume(session, chat_id, run_id, on_step, record_id=record_id),
    )


@router.delete(
    "/{chat_id}/runs/{run_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf)],
)
async def discard_question(
    chat_id: UUID, run_id: UUID, session: SignedIn, assistant: AssistantService
) -> None:
    await assistant.discard(session, chat_id, run_id)


@router.put(
    "/{chat_id}/messages/{message_id}/rating",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf)],
)
async def rate_answer(
    chat_id: UUID,
    message_id: UUID,
    body: RatingIn,
    session: SignedIn,
    assistant: AssistantService,
) -> None:
    """Thumbs up or down on an answer of the user's chat, or take it back (ADR-0024)."""
    await assistant.rate(session, chat_id, message_id, body.rating)


async def _answer(
    request: Request,
    answering: Callable[[OnStep], Awaitable[tuple[StoredMessage, list[Placeholder]]]],
) -> BaseModel | Response:
    language = pick_language(request.headers.get("accept-language"))

    async def reply(on_step: OnStep) -> Reply:
        try:
            message, placeholders = await answering(on_step)
        except InputRequiredError as waiting:
            return Reply("input_required", _open_view(waiting.question, language))
        return Reply("message", _message_view(message, placeholders, language))

    answer = await answer_or_events(request, reply)
    if isinstance(answer, Response):
        return answer
    if answer.event == "input_required":
        return JSONResponse(answer.body.model_dump(mode="json"), status.HTTP_202_ACCEPTED)
    return answer.body


def _open_view(waiting: OpenQuestion, browser_language: str) -> OpenQuestionOut:
    language = guess_language(waiting.question) or browser_language
    return OpenQuestionOut(
        id=waiting.id,
        question=restore(waiting.question, waiting.placeholders),
        asks=ASK_ID_TEXT[waiting.missing][language] if waiting.missing is not None else None,
    )


def _chat_view(
    chat: Chat, placeholders: Sequence[Placeholder], *, title: str | None = None
) -> ChatOut:
    masked_title = title if title is not None else chat.title
    shown = None
    if masked_title is not None:
        shown = restore(masked_title, placeholders)
        if len(shown) > TITLE_MAX_CHARS:
            shown = shown[: TITLE_MAX_CHARS - 1].rstrip() + "…"
    return ChatOut(
        id=chat.id,
        title=shown,
        venues=list(chat.venues),
        created_at=chat.created_at,
        updated_at=chat.updated_at,
    )


def _message_view(
    message: StoredMessage, placeholders: Sequence[Placeholder], browser_language: str
) -> MessageOut:
    # The stored question is masked: its placeholders are no words, so they do not sway the guess.
    language = guess_language(message.question) or browser_language
    answer = (
        restore(message.answer, placeholders)
        if message.answer is not None
        else NO_ANSWER_TEXT[language]
    )
    parts = _parts(message.answer) if message.outcome == "answered" and message.answer else []
    return MessageOut(
        id=message.id,
        question=restore(message.question, placeholders),
        answer=answer,
        outcome=message.outcome,
        parts=[
            PartOut(text=restore(part.text, placeholders), cites=list(part.cited)) for part in parts
        ],
        sources=[
            SourceOut.model_validate(_shown(source, placeholders)) for source in message.sources
        ],
        rating=message.rating,
        created_at=message.created_at,
    )


def _parts(answer: str) -> list[AnswerPart]:
    """The answer's parts; text after the last citation, in older answers, as a part of its own."""
    parts, rest = answer_parts(answer)
    if rest.strip():
        return [*parts, AnswerPart(rest.strip(), ())]
    return list(parts)


def _shown(source: Mapping[str, Any], placeholders: Sequence[Placeholder]) -> dict[str, Any]:
    """A stored source with its link, and its sentences with the user's values restored."""
    shown = dict(source)
    if shown.get("kind") == "document":
        shown["link"] = f"/api/documents/{shown['document_id']}/versions/{shown['version']}/file"
    if "sentences" in shown:
        shown["sentences"] = [
            {**sentence, "text": restore(sentence["text"], placeholders)}
            for sentence in shown["sentences"]
        ]
    return shown
