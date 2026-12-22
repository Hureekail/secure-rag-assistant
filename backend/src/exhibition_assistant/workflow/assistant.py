"""Chats and the questions asked in them (design section 3, ADR-0001, ADR-0030).

A question runs through the graph in ``graph``: a fixed workflow, not an agent. This module
decides who may ask, lets one question at a time run per chat, starts the graph and records what
each question cost, answered or not (ADR-0020). Logs and metrics carry outcomes, counts and
durations; never questions, answers or source text.

The graph saves its state after every step. A question cut off by a crash or a restart stays open
and continues from its last step (``resume``), after the same checks as a new one and a few more.

Answers are stored masked. Placeholders are restored only when the same user reads the chat, so
a document's values reach a user who may read that document, never the model.
"""

from collections.abc import AsyncIterator, Callable, Collection
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, Literal
from uuid import UUID, uuid4

import structlog
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.errors import GraphDrained, NodeTimeoutError
from langgraph.runtime import RunControl
from langgraph.types import Command, StateSnapshot
from langsmith.run_helpers import tracing_context

from exhibition_assistant.auth.crypto import SealError
from exhibition_assistant.auth.service import Session
from exhibition_assistant.clock import Clock
from exhibition_assistant.llm.model import ChatModel, ModelBusyError, ModelUnavailableError
from exhibition_assistant.llm.prompting import Prompts
from exhibition_assistant.observability import telemetry
from exhibition_assistant.observability.scores import RatingScores
from exhibition_assistant.privacy.placeholders import (
    DocumentValueVault,
    Placeholder,
    PlaceholderVault,
    TooManyPlaceholdersError,
)
from exhibition_assistant.retrieval.search import IndexNotReadyError
from exhibition_assistant.tools.check import typed_id
from exhibition_assistant.tools.registry import RecordKind
from exhibition_assistant.tools.runner import ToolRunner
from exhibition_assistant.workflow.graph.build import (
    build_question_graph,
    graph_version,
    recursion_limit,
)
from exhibition_assistant.workflow.graph.context import (
    Collaborators,
    Limits,
    PassageSearch,
    QuestionContext,
    SpanFinder,
)
from exhibition_assistant.workflow.graph.state import (
    CleanQuestion,
    LookupResult,
    Measured,
    QuestionState,
    Run,
)
from exhibition_assistant.workflow.grounding import SupportScorer
from exhibition_assistant.workflow.metrics import MetricsStore, QuestionMetrics, Step
from exhibition_assistant.workflow.store import (
    Chat,
    ChatStore,
    Outcome,
    Rating,
    StoredMessage,
)

logger = structlog.get_logger(__name__)

OnStep = Callable[[Step], None]  # hears the name of each step as it starts


class ChatNotFoundError(LookupError):
    """No chat with this ID belongs to the signed-in user."""


class ChatVenuesChangedError(PermissionError):
    """The chat started with a venue the user no longer has; its history stays closed."""


class VenuesNotAllowedError(PermissionError):
    """A chat may search only venues the user has, and at least one of them."""


class ChatBusyError(RuntimeError):
    """Another question in this chat is still being answered."""


class MessageNotFoundError(LookupError):
    """No message with this ID in the user's chat."""


class NotAnAnswerError(ValueError):
    """Only answers can be rated, not "I don't know" or a blocked reply (ADR-0024)."""


class RunNotFoundError(LookupError):
    """The chat has no open question with this ID."""


class RunOutdatedError(RuntimeError):
    """What the open question has found so far may no longer hold: it must be asked again."""


class WrongRecordIdError(ValueError):
    """The reply is not an ID of the kind the user was asked for."""


class AssistantStoppingError(RuntimeError):
    """The API is shutting down; an open question can be continued after the restart."""


@dataclass(frozen=True, slots=True)
class OpenQuestion:
    """A question its user can continue: it was interrupted, or it waits for a record's ID."""

    id: UUID
    question: str  # masked
    placeholders: list[Placeholder]
    missing: RecordKind | None = None  # the user is asked for the ID of this kind of record


class InputRequiredError(Exception):
    """The question waits for its user; it keeps its saved steps."""

    def __init__(self, question: OpenQuestion) -> None:
        super().__init__(question.missing)
        self.question = question


class Assistant:
    def __init__(  # noqa: PLR0913 - the workflow's collaborators, each injected for tests
        self,
        *,
        store: ChatStore,
        masker: SpanFinder,
        search: PassageSearch,
        tools: ToolRunner,
        model: ChatModel,
        prompts: Prompts,
        vault: PlaceholderVault,
        documents: DocumentValueVault,
        metrics: MetricsStore,
        checkpointer: BaseCheckpointSaver[Any],
        clock: Clock,
        limits: Limits | None = None,
        support: SupportScorer | None = None,
        scores: RatingScores | None = None,
    ) -> None:
        self._parts = Collaborators(
            store=store,
            masker=masker,
            search=search,
            tools=tools,
            model=model,
            prompts=prompts,
            vault=vault,
            documents=documents,
            clock=clock,
            limits=limits or Limits(),
            support=support,
        )
        self._metrics = metrics
        self._scores = scores
        self._checkpointer = checkpointer
        self._graph = build_question_graph(self._parts.limits, checkpointer)
        self._graph_version = graph_version(self._graph, prompts.version)
        self._running: set[RunControl] = set()
        self._stopping = False

    # ---- chats ----

    async def start_chat(self, session: Session, venues: Collection[str] | None = None) -> Chat:
        """A new chat over all the user's venues, or over the ones chosen (ADR-0023).

        Choosing can only narrow access: every chosen venue must be one of the user's.
        """
        chosen = set(session.venues if venues is None else venues)
        if not chosen or not chosen <= set(session.venues):
            raise VenuesNotAllowedError
        now = self._parts.clock()
        chat = Chat(
            id=uuid4(),
            subject=session.subject,
            venues=tuple(sorted(chosen)),
            created_at=now,
            updated_at=now,
        )
        await self._parts.store.create_chat(chat)
        return chat

    async def chats(self, session: Session) -> list[tuple[Chat, list[Placeholder]]]:
        """The user's chats whose venues the user still has, newest first."""
        listed = [
            chat
            for chat in await self._parts.store.list_chats(session.subject)
            if set(chat.venues) <= set(session.venues)
        ]
        sealed = await self._parts.store.placeholders([chat.id for chat in listed])
        return [(chat, self._parts.open(chat.id, sealed[chat.id])) for chat in listed]

    async def chat(
        self, session: Session, chat_id: UUID
    ) -> tuple[Chat, list[StoredMessage], list[Placeholder]]:
        chat = await self._own_chat(session, chat_id)
        messages = await self._parts.store.messages(chat.id)
        return chat, messages, await self._parts.placeholders(chat.id)

    async def delete_chat(self, session: Session, chat_id: UUID) -> None:
        if not await self._parts.store.delete_chat(chat_id, session.subject):
            raise ChatNotFoundError

    async def rate(
        self, session: Session, chat_id: UUID, message_id: UUID, rating: Rating | None
    ) -> None:
        """Set or take back the user's thumbs up or down on an answer (ADR-0024), and mirror it
        on the answer's trace in Langfuse when that is on (ADR-0032)."""
        chat = await self._own_chat(session, chat_id)
        result, trace_id = await self._parts.store.rate(chat.id, message_id, rating)
        if result == "not_found":
            raise MessageNotFoundError
        if result == "not_an_answer":
            raise NotAnAnswerError
        if self._scores is not None and trace_id is not None:
            await self._scores.rated(message_id, trace_id, rating)

    # ---- one question ----

    async def ask(
        self,
        session: Session,
        chat_id: UUID,
        question: str,
        on_step: OnStep = lambda _step: None,
    ) -> tuple[StoredMessage, list[Placeholder]]:
        chat = await self._own_chat(session, chat_id)
        async with self._claimed(chat) as now:
            await self._checkpointer.adelete_thread(str(chat.id))  # an earlier open question
            run = Run(uuid4(), chat.id, self._graph_version, now)
            context = QuestionContext(self._parts, _within(session, chat), chat, question)
            message = await self._run({"run": run}, context, on_step)
            return message, await self._parts.placeholders(chat.id)

    async def resume(
        self,
        session: Session,
        chat_id: UUID,
        run_id: UUID,
        on_step: OnStep = lambda _step: None,
        *,
        record_id: str | None = None,
    ) -> tuple[StoredMessage, list[Placeholder]]:
        """Continue an open question after its last finished step. One that waits for a record's
        ID goes on with ``record_id``, or without one.

        The user's current venues, tools and token count, with a fresh time budget.
        """
        chat = await self._own_chat(session, chat_id)
        async with self._claimed(chat):
            saved = await self._interrupted(chat, run_id)
            session = _within(session, chat)
            if not await self._still_holds(saved, session):
                await self._checkpointer.adelete_thread(str(chat.id))
                raise RunOutdatedError
            start = _reply(record_id, _missing(saved))
            measured = _measured(saved)
            context = QuestionContext(
                self._parts,
                session,
                chat,
                question="",  # cleaned before the interruption; the raw text is never saved
                measured=measured,
                earlier_ms=max((item.ended_ms for item in measured), default=0.0),
            )
            message = await self._run(start, context, on_step)
            return message, await self._parts.placeholders(chat.id)

    async def open_question(self, session: Session, chat_id: UUID) -> OpenQuestion | None:
        """The chat's interrupted question, if there is one to continue."""
        chat = await self._own_chat(session, chat_id)
        if await self._parts.store.is_busy(chat.id, self._parts.clock()):
            return None
        saved = await self._saved(chat)
        if saved is None or not await self._still_holds(saved, _within(session, chat)):
            return None
        return await self._opened(chat, saved)

    async def discard(self, session: Session, chat_id: UUID, run_id: UUID) -> None:
        """Give up an interrupted question."""
        chat = await self._own_chat(session, chat_id)
        async with self._claimed(chat):
            await self._interrupted(chat, run_id)
            await self._checkpointer.adelete_thread(str(chat.id))

    def stop(self) -> None:
        """Let every open question finish its current step and stay open; take no new ones."""
        self._stopping = True
        for control in self._running:
            control.request_drain()

    @asynccontextmanager
    async def _claimed(self, chat: Chat) -> AsyncIterator[datetime]:
        """The chat to ourselves: one question at a time. Yields the time of the claim."""
        if self._stopping:
            raise AssistantStoppingError
        now = self._parts.clock()
        until = now + timedelta(seconds=self._parts.limits.busy_seconds)
        if not await self._parts.store.claim(chat.id, now, until):
            raise ChatBusyError
        try:
            yield now
        finally:
            await self._parts.store.release(chat.id)

    async def _run(
        self,
        start: QuestionState | Command[Any] | None,
        context: QuestionContext,
        on_step: OnStep,
    ) -> StoredMessage:
        """One question through the graph, and its metrics, whether it ends with a reply or an
        error (ADR-0020). LangSmith stays off whatever the environment says (ADR-0030)."""
        chat_id = str(context.chat.id)
        state: QuestionState = {}
        control = RunControl()
        self._running.add(control)
        if self._stopping:
            control.request_drain()
        try:
            with (
                telemetry.span("question", {"chat_id": chat_id, "session.id": chat_id}),
                tracing_context(enabled=False),
            ):
                try:
                    async for part in self._graph.astream(
                        start,
                        self._config(context.chat),
                        context=context,
                        stream_mode=["custom", "values"],
                        subgraphs=True,
                        durability="sync",
                        control=control,
                        version="v2",
                    ):
                        if part["type"] == "custom":
                            on_step(part["data"])
                        elif part["type"] == "values" and not part["ns"]:
                            state = part["data"]
                except GraphDrained:
                    logger.info("question_interrupted", steps=len(context.measured))
                    raise AssistantStoppingError from None
                except Exception as error:
                    await self._save_metrics(context, outcome="failed", reason=_failure(error))
                    await self._forget_steps(context.chat)
                    raise
                message = state.get("message")
                if message is not None:
                    verdict = state["verdict"]
                    await self._save_metrics(
                        context,
                        outcome=message.outcome,
                        reason=message.blocked_reason,
                        passages=len(state["passages"]),
                        tool=message.tool,
                        support=(verdict.support, verdict.weak_support),
                    )
        finally:
            self._running.discard(control)
        if message is None:
            saved = await self._interrupted(context.chat, state["run"].id)
            logger.info("question_waiting", missing=_missing(saved))
            raise InputRequiredError(await self._opened(context.chat, saved))
        await self._forget_steps(context.chat)
        return message

    def _config(self, chat: Chat) -> RunnableConfig:
        """One LangGraph thread per chat: it holds the question being answered, if any."""
        return {
            "configurable": {"thread_id": str(chat.id)},
            "recursion_limit": recursion_limit(self._parts.limits),
        }

    async def _saved(self, chat: Chat) -> StateSnapshot | None:
        """The chat's interrupted question after its last finished step, if there is one."""
        try:
            saved = await self._graph.aget_state(self._config(chat), subgraphs=True)
        except SealError:  # sealed with an earlier session key
            return None
        if not saved.next or not isinstance(saved.values.get("run"), Run):
            return None
        latest = await self._parts.store.messages(chat.id, last=1)
        if any(message.id == saved.values["run"].id for message in latest):
            return None  # answered just before the crash
        return saved

    async def _interrupted(self, chat: Chat, run_id: UUID) -> StateSnapshot:
        saved = await self._saved(chat)
        if saved is None or saved.values["run"].id != run_id:
            raise RunNotFoundError
        return saved

    async def _opened(self, chat: Chat, saved: StateSnapshot) -> OpenQuestion:
        question: CleanQuestion = saved.values["question"]
        known = await self._parts.placeholders(chat.id)
        placeholders = [*known, *self._parts.open(chat.id, question.new)]
        return OpenQuestion(saved.values["run"].id, question.masked, placeholders, _missing(saved))

    async def _still_holds(self, saved: StateSnapshot, session: Session) -> bool:
        """Whether the user may still see what was found, and it is not out of date."""
        limits = self._parts.limits
        run: Run = saved.values["run"]
        age = self._parts.clock() - run.asked_at
        if (
            run.graph_version != self._graph_version
            or "question" not in saved.values
            or age >= timedelta(hours=limits.open_hours)
        ):
            return False
        source = _looked_up(saved).source
        if source is not None and (
            source.tool not in session.tools or age > timedelta(minutes=limits.lookup_minutes)
        ):
            return False
        passages = saved.values.get("passages", [])
        return await self._parts.search.still_current(passages, session.venues)

    async def _forget_steps(self, chat: Chat) -> None:
        """Best effort: the question has ended either way, and the next one clears up too."""
        try:
            await self._checkpointer.adelete_thread(str(chat.id))
        except Exception as error:
            logger.warning("steps_not_deleted", error=type(error).__name__)

    async def _save_metrics(  # noqa: PLR0913 - one question's measurements
        self,
        context: QuestionContext,
        *,
        outcome: Outcome | Literal["failed"],
        reason: str | None,
        passages: int = 0,
        tool: str | None = None,
        support: tuple[float | None, bool] = (None, False),
    ) -> None:
        metrics = QuestionMetrics(
            id=uuid4(),
            created_at=self._parts.clock(),
            venues=tuple(sorted(context.session.venues)),
            outcome=outcome,
            total_ms=round(context.elapsed_ms()),
            prompt_version=self._parts.prompts.version,
            steps_ms=context.steps_ms(),
            calls=tuple(context.calls()),
            reason=reason,
            passages=passages,
            tool=tool,
            support=support[0],
            weak_support=support[1],
        )
        # The same measurements, on the question's span when telemetry is exported (ADR-0025).
        telemetry.annotate(
            {
                "outcome": metrics.outcome,
                "reason": metrics.reason,
                "venues": list(metrics.venues),
                "total_ms": metrics.total_ms,
                "prompt_version": metrics.prompt_version,
                "passages": metrics.passages,
                "tool": metrics.tool,
                "support": metrics.support,
                "weak_support": metrics.weak_support,
                "gen_ai.usage.input_tokens": metrics.input_tokens,
                "gen_ai.usage.output_tokens": metrics.output_tokens,
            }
        )
        try:
            await self._metrics.save(metrics)
        except Exception as error:
            logger.warning("metrics_not_saved", error=type(error).__name__)

    # ---- helpers ----

    async def _own_chat(self, session: Session, chat_id: UUID) -> Chat:
        chat = await self._parts.store.get_chat(chat_id, session.subject)
        if chat is None:
            raise ChatNotFoundError
        if not set(chat.venues) <= set(session.venues):
            raise ChatVenuesChangedError
        return chat


def _within(session: Session, chat: Chat) -> Session:
    """The session with the chat's venues, a subset of the user's: they bound search, lookups
    and metrics."""
    return replace(session, venues=chat.venues)


def _looked_up(saved: StateSnapshot) -> LookupResult:
    """The lookup branch so far, also when the question stopped inside it."""
    states = [saved, *(task.state for task in saved.tasks)]
    for state in states:
        if isinstance(state, StateSnapshot) and "lookup" in state.values:
            found: LookupResult = state.values["lookup"]
            return found
    return LookupResult()


def _missing(saved: StateSnapshot) -> RecordKind | None:
    """The kind of record whose ID the question waits for."""
    for task in saved.tasks:
        if isinstance(task.state, StateSnapshot) and task.state.next == ("ask_id",):
            asked: LookupResult = task.state.values["lookup"]
            return asked.missing
    return None


def _reply(record_id: str | None, missing: RecordKind | None) -> Command[Any] | None:
    """The graph's input to go on with: the user's reply, if the question waits for one."""
    if missing is None:
        return None
    if record_id is not None:
        record_id = typed_id(missing, record_id)
        if record_id is None:
            raise WrongRecordIdError
    return Command(resume={"id": record_id})


def _measured(saved: StateSnapshot) -> list[Measured]:
    """What the finished steps cost, in the order they ended."""
    steps = [*saved.values.get("measured", []), *_looked_up(saved).measured]
    return sorted(steps, key=lambda step: step.ended_ms)


def _failure(error: Exception) -> str:
    """Why a question got no reply, for the metrics."""
    if isinstance(error, IndexNotReadyError):
        return "index_not_ready"
    if isinstance(error, TooManyPlaceholdersError):
        return "too_many_placeholders"
    if isinstance(error, ModelBusyError):
        return "model_busy"
    if isinstance(error, NodeTimeoutError):
        return "timeout"
    if isinstance(error, ModelUnavailableError):
        return "timeout" if str(error) == "timeout" else "model_unavailable"
    return "error"
