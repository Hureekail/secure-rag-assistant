"""What the nodes work with: the collaborators, the signed-in user and this run's clock.

LangGraph hands it to every node and never saves it, so it is the place for the access token,
the raw question and opened placeholder values.
"""

import asyncio
import time
from collections.abc import AsyncIterator, Collection, Iterator, Sequence
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID

import structlog
from langgraph.config import get_stream_writer

from exhibition_assistant.auth.crypto import SealError
from exhibition_assistant.auth.service import Session
from exhibition_assistant.clock import Clock
from exhibition_assistant.llm.calls import ModelCall, recording_model_calls
from exhibition_assistant.llm.model import ChatModel, ModelUnavailableError
from exhibition_assistant.llm.prompting import Prompts
from exhibition_assistant.observability import telemetry
from exhibition_assistant.privacy.placeholders import (
    DocumentValueVault,
    Placeholder,
    PlaceholderVault,
    SealedPlaceholder,
)
from exhibition_assistant.retrieval.search import Passage
from exhibition_assistant.tools.runner import ToolRunner
from exhibition_assistant.workflow.graph.state import Measured
from exhibition_assistant.workflow.grounding import SupportScorer
from exhibition_assistant.workflow.metrics import Step
from exhibition_assistant.workflow.sources import DocumentSource, read_documents
from exhibition_assistant.workflow.store import Chat, ChatStore

logger = structlog.get_logger(__name__)


class SpanFinder(Protocol):
    def find_in_question(self, text: str) -> list[tuple[int, int, str]]: ...


class PassageSearch(Protocol):
    async def search(
        self, question: str, venues: Collection[str], *, limit: int
    ) -> list[Passage]: ...

    async def still_current(
        self, passages: Collection[Passage], venues: Collection[str]
    ) -> bool: ...


@dataclass(frozen=True, slots=True)
class Limits:
    history_exchanges: int = 3
    passages: int = 5
    tool_retries: int = 2
    answer_seconds: float = 25.0  # tool choice, lookup and answer together
    database_seconds: float = 10.0  # the search and saving the answer, each
    busy_seconds: int = 180
    open_hours: int = 24  # how long an interrupted question can be continued
    lookup_minutes: int = 5  # an older lookup result is not used to continue


@dataclass(frozen=True, slots=True)
class Collaborators:
    """The services behind the nodes, the same for every question."""

    store: ChatStore
    masker: SpanFinder
    search: PassageSearch
    tools: ToolRunner
    model: ChatModel
    prompts: Prompts
    vault: PlaceholderVault
    documents: DocumentValueVault
    clock: Clock
    limits: Limits
    support: SupportScorer | None
    # The masking models are not meant for concurrent calls: one question at a time.
    masking: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def placeholders(self, chat_id: UUID) -> list[Placeholder]:
        """The chat's placeholders with their values."""
        sealed = await self.store.placeholders([chat_id])
        return self.open(chat_id, sealed[chat_id])

    def open(self, chat_id: UUID, sealed: Sequence[SealedPlaceholder]) -> list[Placeholder]:
        opened = []
        for item in sealed:
            try:
                opened.append(self.vault.open(chat_id, item))
            except SealError:
                # Sealed with an earlier session key: the user sees the tag, numbering goes on.
                logger.warning("placeholder_unreadable", tag=item.tag)
                opened.append(Placeholder(tag=item.tag, entity=item.entity, value=item.tag))
        return opened


@dataclass(slots=True)
class QuestionContext:
    """One question's runtime context."""

    parts: Collaborators
    session: Session  # its venues are the chat's
    chat: Chat
    question: str = field(repr=False)
    measured: list[Measured] = field(default_factory=list)  # its steps so far
    started: float = field(default_factory=time.perf_counter)
    earlier_ms: float = 0.0  # spent on it before it was interrupted
    _deadline: float | None = None
    _known: list[Placeholder] | None = field(default=None, repr=False)
    _documents: tuple[list[DocumentSource], list[Placeholder]] | None = field(
        default=None, repr=False
    )

    def elapsed_ms(self) -> float:
        return self.earlier_ms + (time.perf_counter() - self.started) * 1000

    @contextmanager
    def measure(self, step: Step) -> Iterator[list[Measured]]:
        """Announce a step, time it and collect its model calls; the list holds the record
        afterwards."""
        get_stream_writer()(step)
        record: list[Measured] = []
        started = time.perf_counter()
        with recording_model_calls() as calls:
            try:
                with telemetry.span(f"step {step}", {"step": step}):
                    yield record
            finally:
                spent = (time.perf_counter() - started) * 1000
                record.append(Measured(step, spent, self.elapsed_ms(), tuple(calls)))
                self.measured += record

    def steps_ms(self) -> dict[Step, int]:
        """Milliseconds spent in each step; a step may run more than once."""
        spent: dict[Step, float] = {}
        for item in self.measured:
            spent[item.step] = spent.get(item.step, 0.0) + item.ms
        return {step: round(ms) for step, ms in spent.items()}

    def calls(self) -> list[ModelCall]:
        return [call for item in self.measured for call in item.calls]

    async def known(self) -> list[Placeholder]:
        """The placeholders the chat had before this question."""
        if self._known is None:
            self._known = await self.parts.placeholders(self.chat.id)
        return self._known

    async def documents(
        self, passages: Sequence[Passage], new: Sequence[SealedPlaceholder]
    ) -> tuple[list[DocumentSource], list[Placeholder]]:
        """The passages as the model reads them, and the document values they hold."""
        if self._documents is None:
            placeholders = [*await self.known(), *self.parts.open(self.chat.id, new)]
            self._documents = read_documents(
                passages,
                placeholders,
                self.parts.documents,
                numbered=self.parts.prompts.sentence_citations,
            )
        return self._documents

    @asynccontextmanager
    async def within_budget(self) -> AsyncIterator[None]:
        """One time budget over every model step, from the first that asks for it."""
        seconds = self.parts.limits.answer_seconds
        if self._deadline is None:
            self._deadline = asyncio.get_running_loop().time() + seconds
        try:
            async with asyncio.timeout_at(self._deadline):
                yield
        except TimeoutError:
            # A slow provider: the user gets "unavailable" before the web server gives up.
            logger.warning("question_timed_out", seconds=seconds)
            raise ModelUnavailableError("timeout") from None
