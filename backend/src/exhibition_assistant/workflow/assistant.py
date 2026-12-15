"""One question, end to end (design section 3, ADR-0001: a fixed workflow, not an agent).

1. Clean the question: personal data becomes numbered placeholders, real values are sealed in
   the chat's placeholder store (checkpoint ②).
2. Search the documents of the user's venues with the cleaned question (ADR-0007). This is not a
   tool: code always does it. The numbered placeholders indexing left in a passage are swapped
   for the chat's, so the model sees one set of tags and no document value (ADR-0019).
3. Let the small model choose at most one lookup among the tools the user may use. The code check
   decides (checkpoint ③); a refused request goes back to the model as an error, at most
   ``tool_retries`` times, is counted, and flags the documents it may have come from.
4. Let the larger model, which has no tools, write the answer from the numbered sources, or say
   it does not know. From prompt v3 the passages are cut into numbered sentences, and the answer
   cites those (ADR-0021).
5. Run the output check: plain text citing only the sources given, every part citing its
   sentences, with no number, placeholder or quote its sentences lack; otherwise "I don't know".
   Score how well each part matches its sentences, across languages, for the metrics.
6. Store the masked turn, with the cited sentences and their neighbours as excerpts, and the
   sealed values of its new placeholders: the question's, and the document values the answer
   and its excerpts show. Placeholders are restored only when the same user reads the chat, so a
   document's values reach a user who may read that document, never the model.

Logs carry outcomes, counts and durations; never questions, answers or source text. Every
question, answered or not, also leaves metrics for the admin page: the time of each step and
every model call it made, with token counts (ADR-0020).
"""

import asyncio
import json
import re
import time
from collections.abc import Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import Any, Final, Literal, Protocol
from uuid import UUID, uuid4

import structlog

from exhibition_assistant.auth.crypto import SealError
from exhibition_assistant.auth.service import Session
from exhibition_assistant.clock import Clock
from exhibition_assistant.llm.calls import ModelCall, recording_model_calls
from exhibition_assistant.llm.model import (
    PURPOSES,
    ChatModel,
    Completion,
    Message,
    ModelBusyError,
    ModelUnavailableError,
    Purpose,
    ToolCall,
)
from exhibition_assistant.llm.prompting import NO_ANSWER, Prompts, PromptSource
from exhibition_assistant.llm.prompting import render_answer_request as render_request
from exhibition_assistant.observability import telemetry
from exhibition_assistant.privacy.placeholders import (
    DocumentValueVault,
    Placeholder,
    PlaceholderVault,
    SealedPlaceholder,
    TooManyPlaceholdersError,
    adopt,
    assign,
)
from exhibition_assistant.retrieval.search import IndexNotReadyError, Passage, PassageSentence
from exhibition_assistant.tools.check import ToolRequest, named_ids
from exhibition_assistant.tools.runner import Caller, RecordSource, ToolRunner
from exhibition_assistant.workflow.grounding import SupportScorer, check_grounding, support_pairs
from exhibition_assistant.workflow.metrics import MetricsStore, QuestionMetrics, Step
from exhibition_assistant.workflow.output_check import (
    SUSPICIOUS,
    AnswerPart,
    check_answer,
    strip_citations,
)
from exhibition_assistant.workflow.store import (
    Chat,
    ChatStore,
    Outcome,
    Rating,
    ReviewFlag,
    ReviewReason,
    StoredMessage,
)

logger = structlog.get_logger(__name__)

_NO_ANSWER: Final = re.compile(rf"\W*{NO_ANSWER}\W*")
# Ingestion flags worth a warning to the answer model; "hidden text removed" is not one.
_WARNING_FLAGS: Final = frozenset({"instruction_like_text", "external_link"})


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


class SpanFinder(Protocol):
    def find_in_question(self, text: str) -> list[tuple[int, int, str]]: ...


class PassageSearch(Protocol):
    async def search(
        self, question: str, venues: Collection[str], *, limit: int
    ) -> list[Passage]: ...


@dataclass(frozen=True, slots=True)
class Limits:
    history_exchanges: int = 3
    passages: int = 5
    tool_retries: int = 2
    answer_seconds: float = 25.0  # tool choice, lookup and answer together
    busy_seconds: int = 180


@dataclass(frozen=True, slots=True)
class DocumentSource:
    id: str
    passage: Passage
    numbered: bool = False  # sentences cited as S1.1, S1.2 (prompt v3, ADR-0021)

    def sentences(self) -> dict[str, PassageSentence]:
        """The passage's sentences by the IDs the answer cites."""
        if not self.numbered:
            return {}
        return {
            f"{self.id}.{number}": sentence
            for number, sentence in enumerate(self.passage.numbered(), start=1)
        }

    def evidence(self) -> dict[str, str]:
        """What each ID the answer may cite says: each sentence, or the whole passage."""
        if not self.numbered:
            return {self.id: self.passage.text}
        return {sentence_id: s.text for sentence_id, s in self.sentences().items()}

    def prompt(self) -> PromptSource:
        passage = self.passage
        pages = str(passage.page_start)
        if passage.page_end != passage.page_start:
            pages = f"{passage.page_start}-{passage.page_end}"
        attributes = {
            "title": passage.title,
            "type": passage.doc_type,
            "version": str(passage.version),
            "pages": pages,
        }
        warnings = sorted(passage.flags & _WARNING_FLAGS)
        if warnings:
            attributes["flags"] = " ".join(warnings)
        body = passage.text
        if self.numbered:
            body = "\n".join(
                f"[{sentence_id}] {' '.join(sentence.text.split())}"
                for sentence_id, sentence in self.sentences().items()
            )
        return PromptSource(id=self.id, kind="document", body=body, attributes=attributes)

    def view(self, cited: Collection[str] = ()) -> dict[str, Any]:
        """The source as the chat keeps it; with sentences, the cited ones and their neighbours."""
        passage = self.passage
        view: dict[str, Any] = {
            "id": self.id,
            "kind": "document",
            "document_id": passage.document_id,
            "version": passage.version,
            "title": passage.title,
            "pages": [passage.page_start, passage.page_end],
            "language": passage.language,
            "flagged": bool(passage.flags & _WARNING_FLAGS),
        }
        if self.numbered:
            view["sentences"] = [
                {"id": sentence_id, "page": sentence.page, "text": sentence.text}
                for sentence_id, sentence in self._excerpt(cited)
            ]
        return view

    def _excerpt(self, cited: Collection[str]) -> list[tuple[str, PassageSentence]]:
        """Each cited sentence with the sentence before and after it, in order."""
        numbered = list(self.sentences().items())
        kept: set[int] = set()
        for position, (sentence_id, _) in enumerate(numbered):
            if sentence_id in cited:
                kept.update(range(max(position - 1, 0), min(position + 2, len(numbered))))
        return [numbered[position] for position in sorted(kept)]


@dataclass(frozen=True, slots=True)
class LookupSource:
    id: str
    tool: str
    outcome: str
    content: Mapping[str, Any]
    records: tuple[RecordSource, ...]

    def prompt(self) -> PromptSource:
        return PromptSource(
            id=self.id,
            kind="lookup",
            body=json.dumps(self.content, ensure_ascii=False, default=str),
            attributes={"tool": self.tool, "outcome": self.outcome},
        )

    def evidence(self) -> dict[str, str]:
        return {self.id: self.prompt().body}

    def view(self, cited: Collection[str] = ()) -> dict[str, Any]:
        del cited  # a lookup is cited whole
        return {
            "id": self.id,
            "kind": "lookup",
            "tool": self.tool,
            "outcome": self.outcome,
            "records": [
                {"system": record.system, "record_id": record.record_id} for record in self.records
            ],
        }


Source = DocumentSource | LookupSource


@dataclass(slots=True)
class _Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    # The model that wrote each purpose's last completion: a fallback model when one stepped in.
    models: dict[Purpose, str] = field(default_factory=dict)

    def add(self, purpose: Purpose, completion: Completion) -> None:
        self.input_tokens += completion.input_tokens
        self.output_tokens += completion.output_tokens
        self.models[purpose] = completion.model


@dataclass(slots=True)
class _Steps:
    """Milliseconds spent in each step of one question; a step may run more than once."""

    ms: dict[Step, float] = field(default_factory=dict)

    @contextmanager
    def measure(self, step: Step) -> Iterator[None]:
        started = time.perf_counter()
        try:
            with telemetry.span(f"step {step}", {"step": step}):
                yield
        finally:
            elapsed = (time.perf_counter() - started) * 1000
            self.ms[step] = self.ms.get(step, 0.0) + elapsed

    def rounded(self) -> dict[Step, int]:
        return {step: round(ms) for step, ms in self.ms.items()}


@dataclass(slots=True)
class _ToolChoice:
    lookup: LookupSource | None = None
    requests: int = 0
    rejections: int = 0
    last_tool: str | None = None
    last_outcome: str | None = None


@dataclass(frozen=True, slots=True)
class _Verdict:
    outcome: Outcome
    answer: str | None = None
    reason: str | None = None
    cited: tuple[str, ...] = field(default=())
    parts: tuple[AnswerPart, ...] = field(default=())
    support: float | None = None  # the lowest support score of the parts, if scored
    weak_support: bool = False

    def sources(self) -> tuple[str, ...]:
        """The cited sources, S1 for S1.2, in order of first citation."""
        return tuple(dict.fromkeys(cited.split(".", 1)[0] for cited in self.cited))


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
        clock: Clock,
        limits: Limits | None = None,
        support: SupportScorer | None = None,
    ) -> None:
        self._store = store
        self._masker = masker
        self._search = search
        self._tools = tools
        self._model = model
        self._prompts = prompts
        self._vault = vault
        self._documents = documents
        self._metrics = metrics
        self._clock = clock
        self._limits = limits or Limits()
        self._support = support
        # The masking models are not meant for concurrent calls: one question at a time.
        self._masking = asyncio.Lock()

    # ---- chats ----

    async def start_chat(self, session: Session, venues: Collection[str] | None = None) -> Chat:
        """A new chat over all the user's venues, or over the ones chosen (ADR-0023).

        Choosing can only narrow access: every chosen venue must be one of the user's.
        """
        chosen = set(session.venues if venues is None else venues)
        if not chosen or not chosen <= set(session.venues):
            raise VenuesNotAllowedError
        now = self._clock()
        chat = Chat(
            id=uuid4(),
            subject=session.subject,
            venues=tuple(sorted(chosen)),
            created_at=now,
            updated_at=now,
        )
        await self._store.create_chat(chat)
        return chat

    async def chats(self, session: Session) -> list[tuple[Chat, list[Placeholder]]]:
        """The user's chats whose venues the user still has, newest first."""
        listed = [
            chat
            for chat in await self._store.list_chats(session.subject)
            if set(chat.venues) <= set(session.venues)
        ]
        sealed = await self._store.placeholders([chat.id for chat in listed])
        return [(chat, self._open(chat.id, sealed[chat.id])) for chat in listed]

    async def chat(
        self, session: Session, chat_id: UUID
    ) -> tuple[Chat, list[StoredMessage], list[Placeholder]]:
        chat = await self._own_chat(session, chat_id)
        messages = await self._store.messages(chat.id)
        return chat, messages, await self._placeholders(chat.id)

    async def delete_chat(self, session: Session, chat_id: UUID) -> None:
        if not await self._store.delete_chat(chat_id, session.subject):
            raise ChatNotFoundError

    async def rate(
        self, session: Session, chat_id: UUID, message_id: UUID, rating: Rating | None
    ) -> None:
        """Set or take back the user's thumbs up or down on an answer (ADR-0024)."""
        chat = await self._own_chat(session, chat_id)
        result = await self._store.rate(chat.id, message_id, rating)
        if result == "not_found":
            raise MessageNotFoundError
        if result == "not_an_answer":
            raise NotAnAnswerError

    # ---- one question ----

    async def ask(
        self, session: Session, chat_id: UUID, question: str
    ) -> tuple[StoredMessage, list[Placeholder]]:
        chat = await self._own_chat(session, chat_id)
        # The chat's venues, a subset of the user's, bound search, lookups and metrics.
        session = replace(session, venues=chat.venues)
        now = self._clock()
        until = now + timedelta(seconds=self._limits.busy_seconds)
        if not await self._store.claim(chat.id, now, until):
            raise ChatBusyError
        try:
            return await self._measured_turn(session, chat, question)
        finally:
            await self._store.release(chat.id)

    async def _measured_turn(
        self, session: Session, chat: Chat, question: str
    ) -> tuple[StoredMessage, list[Placeholder]]:
        """One turn, and its metrics, whether it ends with a reply or an error (ADR-0020)."""
        started = time.perf_counter()
        steps = _Steps()
        with (
            telemetry.span("question", {"chat_id": str(chat.id), "session.id": str(chat.id)}),
            recording_model_calls() as calls,
        ):
            try:
                message, placeholders, passages, support = await self._turn(
                    session, chat, question, steps
                )
            except Exception as error:
                await self._save_metrics(
                    session, started, steps, calls, outcome="failed", reason=_failure(error)
                )
                raise
            await self._save_metrics(
                session,
                started,
                steps,
                calls,
                outcome=message.outcome,
                reason=message.blocked_reason,
                passages=passages,
                tool=message.tool,
                support=support,
            )
        return message, placeholders

    async def _save_metrics(  # noqa: PLR0913 - one question's measurements
        self,
        session: Session,
        started: float,
        steps: _Steps,
        calls: Sequence[ModelCall],
        *,
        outcome: Outcome | Literal["failed"],
        reason: str | None,
        passages: int = 0,
        tool: str | None = None,
        support: tuple[float | None, bool] = (None, False),
    ) -> None:
        metrics = QuestionMetrics(
            id=uuid4(),
            created_at=self._clock(),
            venues=tuple(sorted(session.venues)),
            outcome=outcome,
            total_ms=round((time.perf_counter() - started) * 1000),
            prompt_version=self._prompts.version,
            steps_ms=steps.rounded(),
            calls=tuple(calls),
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

    async def _turn(
        self, session: Session, chat: Chat, question: str, steps: _Steps
    ) -> tuple[StoredMessage, list[Placeholder], int, tuple[float | None, bool]]:
        started = time.perf_counter()
        with steps.measure("clean"):
            known = await self._placeholders(chat.id)
            async with self._masking:
                spans = await asyncio.to_thread(self._masker.find_in_question, question)
            masked, new = assign(question, spans, known)
            history = await self._store.messages(chat.id, last=self._limits.history_exchanges)
        telemetry.annotate(telemetry.text(given=masked))
        with steps.measure("search"):
            passages = await self._search.search(
                masked, session.venues, limit=self._limits.passages
            )
            passages, found = self._adopt(passages, [*known, *new])
        numbered = self._prompts.sentence_citations
        documents = [DocumentSource(f"S{n}", p, numbered) for n, p in enumerate(passages, start=1)]
        usage = _Usage()
        try:
            async with asyncio.timeout(self._limits.answer_seconds):
                choice = await self._choose_lookup(session, history, masked, usage, steps)
                sources: list[Source] = [*documents, *([choice.lookup] if choice.lookup else [])]
                if sources:
                    with steps.measure("answer"):
                        completion = await self._model.complete(
                            "answer", self._answer_messages(history, sources, masked)
                        )
                    usage.add("answer", completion)
                    with steps.measure("check"):
                        verdict = await self._check(completion, sources, masked)
                    if _rests_on_missing_record(verdict, choice.lookup):
                        verdict = _Verdict("no_answer")
                else:
                    verdict = _Verdict("no_answer")
        except TimeoutError:
            # A slow provider: the user gets "unavailable" before the web server gives up.
            logger.warning("question_timed_out", seconds=self._limits.answer_seconds)
            raise ModelUnavailableError("timeout") from None
        telemetry.annotate(
            telemetry.text(
                returned={"outcome": verdict.outcome, "answer": verdict.answer}
                if verdict.answer
                else {"outcome": verdict.outcome, "reason": verdict.reason}
            )
        )
        by_id = {source.id: source for source in sources}
        views = tuple(by_id[source_id].view(verdict.cited) for source_id in verdict.sources())
        message = StoredMessage(
            id=uuid4(),
            chat_id=chat.id,
            question=masked,
            answer=verdict.answer,
            outcome=verdict.outcome,
            blocked_reason=verdict.reason,
            sources=views,
            tool=choice.last_tool,
            tool_outcome=choice.last_outcome,
            tool_requests=choice.requests,
            tool_rejections=choice.rejections,
            provider=self._model.provider,
            models={
                purpose: usage.models.get(purpose, self._model.model_id(purpose))
                for purpose in PURPOSES
            },
            prompt_version=self._prompts.version,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            duration_ms=round((time.perf_counter() - started) * 1000),
            created_at=self._clock(),
        )
        reviews = _reviews(documents, choice, verdict)
        # Of the document values, the chat keeps only those its answer and excerpts show
        # (ADR-0019, ADR-0021).
        shown_text = ""
        if message.outcome == "answered" and message.answer:
            excerpts = [s["text"] for view in views for s in view.get("sentences", ())]
            shown_text = "\n".join([message.answer, *excerpts])
        shown = [placeholder for placeholder in found if placeholder.tag in shown_text]
        with steps.measure("store"):
            sealed = [self._vault.seal(chat.id, placeholder) for placeholder in [*new, *shown]]
            await self._store.save_turn(message, sealed, reviews)
        logger.info(
            "question_answered",
            outcome=message.outcome,
            blocked_reason=message.blocked_reason,
            passages=len(documents),
            cited=len(message.sources),
            tool=message.tool,
            tool_outcome=message.tool_outcome,
            tool_requests=message.tool_requests,
            tool_rejections=message.tool_rejections,
            placeholders_added=len(new),
            document_values_shown=len(shown),
            documents_flagged=len(reviews),
            support=verdict.support,
            weak_support=verdict.weak_support,
            input_tokens=message.input_tokens,
            output_tokens=message.output_tokens,
            duration_ms=message.duration_ms,
        )
        return (
            message,
            [*known, *new, *shown],
            len(documents),
            (verdict.support, verdict.weak_support),
        )

    async def _check(
        self, completion: Completion, sources: Sequence[Source], question: str
    ) -> _Verdict:
        """The output check, the grounding check, and the support score of an answer."""
        evidence = {key: text for source in sources for key, text in source.evidence().items()}
        verdict = _judge(
            completion,
            evidence,
            question=question,
            sentence_citations=self._prompts.sentence_citations,
        )
        if verdict.outcome != "answered" or self._support is None:
            return verdict
        sentences = {
            sentence_id: sentence.text
            for source in sources
            if isinstance(source, DocumentSource)
            for sentence_id, sentence in source.sentences().items()
        }
        pairs = support_pairs(verdict.parts, sentences)
        if not pairs:
            return verdict
        scores = await asyncio.to_thread(self._support.scores, pairs)
        support = min(scores)
        return replace(verdict, support=support, weak_support=support < self._support.threshold)

    async def _choose_lookup(
        self,
        session: Session,
        history: Sequence[StoredMessage],
        question: str,
        usage: _Usage,
        steps: _Steps,
    ) -> _ToolChoice:
        conversation = [
            question,
            *(m.question for m in history),
            *(m.answer or "" for m in history),
        ]
        caller = Caller(
            venues=session.venues,
            tools=session.tools,
            access_token=session.access_token,
            named_ids=named_ids(conversation),
        )
        definitions = self._tools.definitions(caller)
        choice = _ToolChoice()
        if not definitions:
            return choice  # the user may use no tool: the small model is not asked
        messages = [
            Message("system", self._prompts.tool_choice),
            *_history_messages(history),
            Message("user", question),
        ]
        for _ in range(1 + self._limits.tool_retries):
            with steps.measure("tool_choice"):
                completion = await self._model.complete("tool_choice", messages, tools=definitions)
            usage.add("tool_choice", completion)
            if not completion.tool_calls:
                return choice
            choice.requests += 1
            with steps.measure("lookup"):
                replies = await self._run(completion.tool_calls, caller, choice)
            if choice.lookup is not None:
                return choice
            messages += [
                Message("assistant", completion.text, tool_calls=completion.tool_calls),
                *replies,
            ]
        logger.warning("tool_choice_gave_up", rejections=choice.rejections)
        return choice

    async def _run(
        self, calls: Sequence[ToolCall], caller: Caller, choice: _ToolChoice
    ) -> list[Message]:
        """Run one requested call; several at once are refused. Returns replies for the model."""
        if len(calls) > 1:
            choice.rejections += 1
            choice.last_tool, choice.last_outcome = None, "rejected"
            logger.warning("tool_rejected", tool=None, reason="several_tools", calls=len(calls))
            error = json.dumps({"error": "request at most one tool"})
            return [Message("tool", error, tool_call_id=call.id) for call in calls]
        call = calls[0]
        result = await self._tools.handle(ToolRequest(call.name, call.arguments), caller)
        choice.last_tool, choice.last_outcome = result.tool, result.outcome
        if result.outcome == "rejected" or result.tool is None:
            choice.rejections += 1
            return [Message("tool", json.dumps(result.content), tool_call_id=call.id)]
        choice.lookup = LookupSource(
            id="T1",
            tool=result.tool,
            outcome=result.outcome,
            content=result.content,
            records=result.sources,
        )
        return []

    def _answer_messages(
        self, history: Sequence[StoredMessage], sources: Sequence[Source], question: str
    ) -> list[Message]:
        request = render_request(
            [source.prompt() for source in sources], question, self._prompts.answer_reminder
        )
        return [
            Message("system", self._prompts.answer),
            *_history_messages(history),
            Message("user", request),
        ]

    # ---- helpers ----

    async def _own_chat(self, session: Session, chat_id: UUID) -> Chat:
        chat = await self._store.get_chat(chat_id, session.subject)
        if chat is None:
            raise ChatNotFoundError
        if not set(chat.venues) <= set(session.venues):
            raise ChatVenuesChangedError
        return chat

    def _adopt(
        self, passages: Sequence[Passage], known: Sequence[Placeholder]
    ) -> tuple[list[Passage], list[Placeholder]]:
        """The passages with their documents' placeholders swapped for the chat's (ADR-0019).

        A passage's text and its sentences go through one numbering, so a value gets the same
        tag in both.
        """
        texts = []
        for passage in passages:
            values = self._document_values(passage)
            texts.append((passage.text, values))
            texts.extend((sentence.text, values) for sentence in passage.sentences)
        swapped, found = adopt(texts, known)
        adopted = []
        position = 0
        for passage in passages:
            text = swapped[position]
            count = len(passage.sentences)
            sentences = tuple(
                replace(sentence, text=new)
                for sentence, new in zip(
                    passage.sentences, swapped[position + 1 : position + 1 + count], strict=True
                )
            )
            position += 1 + count
            adopted.append(replace(passage, text=text, values=(), sentences=sentences))
        return adopted, found

    def _document_values(self, passage: Passage) -> dict[str, Placeholder]:
        values = {}
        for sealed in passage.values:
            try:
                values[sealed.tag] = self._documents.open(
                    passage.document_id, passage.version, sealed
                )
            except SealError:
                # Sealed with an earlier document key: the tag goes out unnumbered, unfilled.
                logger.warning(
                    "document_value_unreadable", document_id=passage.document_id, tag=sealed.tag
                )
        return values

    async def _placeholders(self, chat_id: UUID) -> list[Placeholder]:
        sealed = await self._store.placeholders([chat_id])
        return self._open(chat_id, sealed[chat_id])

    def _open(self, chat_id: UUID, sealed: Sequence[SealedPlaceholder]) -> list[Placeholder]:
        opened = []
        for item in sealed:
            try:
                opened.append(self._vault.open(chat_id, item))
            except SealError:
                # Sealed with an earlier session key: the user sees the tag, numbering goes on.
                logger.warning("placeholder_unreadable", tag=item.tag)
                opened.append(Placeholder(tag=item.tag, entity=item.entity, value=item.tag))
        return opened


def _history_messages(history: Sequence[StoredMessage]) -> list[Message]:
    """Earlier exchanges, masked; a refused or blocked answer is never shown to a model again."""
    messages = []
    for message in history:
        answer = strip_citations(message.answer) if message.answer else NO_ANSWER
        messages += [Message("user", message.question), Message("assistant", answer)]
    return messages


def _judge(
    completion: Completion,
    evidence: Mapping[str, str],
    *,
    question: str,
    sentence_citations: bool,
) -> _Verdict:
    """The verdict on an answer; ``evidence`` holds what each ID the model was given says."""
    text = completion.text.strip()
    if completion.truncated:
        return _Verdict("blocked", reason="truncated")
    if _NO_ANSWER.fullmatch(text):
        return _Verdict("no_answer")
    check = check_answer(text, evidence.keys(), sentence_citations=sentence_citations)
    reason = check.reason or check_grounding(check.parts, evidence, question)
    if reason is not None:
        logger.warning("answer_blocked", reason=reason)
        return _Verdict("blocked", reason=reason)
    return _Verdict("answered", answer=text, cited=check.cited, parts=check.parts)


def _rests_on_missing_record(verdict: _Verdict, lookup: LookupSource | None) -> bool:
    """An answer that cites only a lookup that found nothing: it says "I don't know" in words."""
    return (
        verdict.outcome == "answered"
        and lookup is not None
        and lookup.outcome != "found"
        and set(verdict.sources()) <= {lookup.id}
    )


def _reviews(
    documents: Sequence[DocumentSource], choice: _ToolChoice, verdict: _Verdict
) -> list[ReviewFlag]:
    reasons: list[ReviewReason] = []
    if choice.rejections:
        reasons.append("rejected_tool_request")
    if verdict.outcome == "blocked" and verdict.reason in SUSPICIOUS:
        reasons.append("blocked_answer")
    versions = sorted({(d.passage.document_id, d.passage.version) for d in documents})
    return [
        ReviewFlag(document_id=document_id, version=version, reason=reason)
        for reason in reasons
        for document_id, version in versions
    ]


def _failure(error: Exception) -> str:
    """Why a question got no reply, for the metrics."""
    if isinstance(error, IndexNotReadyError):
        return "index_not_ready"
    if isinstance(error, TooManyPlaceholdersError):
        return "too_many_placeholders"
    if isinstance(error, ModelBusyError):
        return "model_busy"
    if isinstance(error, ModelUnavailableError):
        return "timeout" if str(error) == "timeout" else "model_unavailable"
    return "error"
