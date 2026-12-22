"""The nodes of the question's graph, in the order they run.

Each reads the state, does one step with the collaborators of the runtime context, and returns
what it adds to the state. Every check is code here or in the modules it calls; a model only
picks a lookup and writes text.
"""

import asyncio
import re
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Final, Literal

import structlog
from langgraph.runtime import Runtime
from langgraph.types import Command

from exhibition_assistant.llm.model import PURPOSES, Completion, Message
from exhibition_assistant.llm.prompting import NO_ANSWER, render_answer_request
from exhibition_assistant.observability import telemetry
from exhibition_assistant.privacy.placeholders import assign
from exhibition_assistant.workflow.graph.context import QuestionContext
from exhibition_assistant.workflow.graph.messages import history_messages
from exhibition_assistant.workflow.graph.state import (
    CleanQuestion,
    Exchange,
    LookupResult,
    QuestionState,
    Verdict,
)
from exhibition_assistant.workflow.grounding import check_grounding, support_pairs
from exhibition_assistant.workflow.output_check import SUSPICIOUS, check_answer
from exhibition_assistant.workflow.sources import DocumentSource, LookupSource, Source
from exhibition_assistant.workflow.store import ReviewFlag, ReviewReason, StoredMessage

logger = structlog.get_logger(__name__)

_NO_ANSWER: Final = re.compile(rf"\W*{NO_ANSWER}\W*")


async def clean(state: QuestionState, runtime: Runtime[QuestionContext]) -> QuestionState:
    """Replace personal data with the chat's numbered placeholders (checkpoint ②)."""
    del state
    context = runtime.context
    parts = context.parts
    with context.measure("clean") as measured:
        known = await context.known()
        async with parts.masking:
            spans = await asyncio.to_thread(parts.masker.find_in_question, context.question)
        masked, new = assign(context.question, spans, known)
        sealed = tuple(parts.vault.seal(context.chat.id, placeholder) for placeholder in new)
        earlier = await parts.store.messages(context.chat.id, last=parts.limits.history_exchanges)
    telemetry.annotate(telemetry.text(given=masked))
    return {
        "question": CleanQuestion(masked, sealed),
        "history": [Exchange(message.question, message.answer) for message in earlier],
        "measured": measured,
    }


async def search(state: QuestionState, runtime: Runtime[QuestionContext]) -> QuestionState:
    """Search the documents of the chat's venues; code always does it (ADR-0007)."""
    context = runtime.context
    with context.measure("search") as measured:
        passages = await context.parts.search.search(
            state["question"].masked, context.session.venues, limit=context.parts.limits.passages
        )
    return {"passages": passages, "measured": measured}


async def gather(state: QuestionState) -> Command[Literal["answer", "store"]]:
    """Wait for both branches; with no source at all, "I don't know" without asking a model."""
    if state["passages"] or state["lookup"].source is not None:
        return Command(goto="answer")
    return Command(goto="store", update={"verdict": Verdict("no_answer")})


async def answer(state: QuestionState, runtime: Runtime[QuestionContext]) -> QuestionState:
    """Let the larger model, which has no tools, write the answer from the numbered sources."""
    context = runtime.context
    prompts = context.parts.prompts
    async with context.within_budget():
        with context.measure("answer") as measured:
            sources = await _sources(state, context)
            request = render_answer_request(
                [source.prompt() for source in sources],
                state["question"].masked,
                prompts.answer_reminder,
            )
            messages = [
                Message("system", prompts.answer),
                *history_messages(state["history"]),
                Message("user", request),
            ]
            reply = await context.parts.model.complete("answer", messages)
    return {"reply": reply, "measured": measured}


async def check(state: QuestionState, runtime: Runtime[QuestionContext]) -> QuestionState:
    """The output check, the grounding check and the support score of the answer."""
    context = runtime.context
    async with context.within_budget():
        with context.measure("check") as measured:
            sources = await _sources(state, context)
            verdict = _judge(
                state["reply"],
                {key: text for source in sources for key, text in source.evidence().items()},
                question=state["question"].masked,
                sentence_citations=context.parts.prompts.sentence_citations,
            )
            if verdict.outcome == "answered":
                verdict = await _scored(verdict, sources, context)
    if _rests_on_missing_record(verdict, state["lookup"].source):
        verdict = Verdict("no_answer")
    return {"verdict": verdict, "measured": measured}


async def store(state: QuestionState, runtime: Runtime[QuestionContext]) -> QuestionState:
    """Keep the masked turn, its cited sentences and the sealed values it shows."""
    context = runtime.context
    parts = context.parts
    question, lookup, verdict = state["question"], state["lookup"], state["verdict"]
    telemetry.annotate(
        telemetry.text(
            returned={"outcome": verdict.outcome, "answer": verdict.answer}
            if verdict.answer
            else {"outcome": verdict.outcome, "reason": verdict.reason}
        )
    )
    documents, found = await context.documents(state["passages"], question.new)
    by_id = {source.id: source for source in await _sources(state, context)}
    views = tuple(by_id[source_id].view(verdict.cited) for source_id in verdict.sources())
    calls = [call for call in context.calls() if call.outcome == "ok"]
    models = {call.purpose: call.model for call in calls}  # a fallback model if one stepped in
    message = StoredMessage(
        id=state["run"].id,
        chat_id=state["run"].chat_id,
        question=question.masked,
        answer=verdict.answer,
        outcome=verdict.outcome,
        blocked_reason=verdict.reason,
        sources=views,
        tool=lookup.last_tool,
        tool_outcome=lookup.last_outcome,
        tool_requests=lookup.requests,
        tool_rejections=lookup.rejections,
        provider=parts.model.provider,
        models={
            purpose: models.get(purpose, parts.model.model_id(purpose)) for purpose in PURPOSES
        },
        prompt_version=parts.prompts.version,
        input_tokens=sum(call.input_tokens for call in calls),
        output_tokens=sum(call.output_tokens for call in calls),
        duration_ms=round(context.elapsed_ms()),
        created_at=parts.clock(),
        trace_id=telemetry.trace_id(),
    )
    reviews = _reviews(documents, lookup, verdict)
    # Of the document values, the chat keeps only those its answer and excerpts show
    # (ADR-0019, ADR-0021).
    shown_text = ""
    if message.outcome == "answered" and message.answer:
        excerpts = [s["text"] for view in views for s in view.get("sentences", ())]
        shown_text = "\n".join([message.answer, *excerpts])
    shown = [placeholder for placeholder in found if placeholder.tag in shown_text]
    with context.measure("store"):
        sealed = [parts.vault.seal(message.chat_id, placeholder) for placeholder in shown]
        await parts.store.save_turn(message, [*question.new, *sealed], reviews)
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
        placeholders_added=len(question.new),
        document_values_shown=len(shown),
        documents_flagged=len(reviews),
        support=verdict.support,
        weak_support=verdict.weak_support,
        input_tokens=message.input_tokens,
        output_tokens=message.output_tokens,
        duration_ms=message.duration_ms,
    )
    return {"message": message}


async def _sources(state: QuestionState, context: QuestionContext) -> list[Source]:
    documents, _ = await context.documents(state["passages"], state["question"].new)
    found = state["lookup"].source
    return [*documents, *([found] if found is not None else [])]


def _judge(
    completion: Completion,
    evidence: Mapping[str, str],
    *,
    question: str,
    sentence_citations: bool,
) -> Verdict:
    """The verdict on an answer; ``evidence`` holds what each ID the model was given says."""
    text = completion.text.strip()
    if completion.truncated:
        return Verdict("blocked", reason="truncated")
    if _NO_ANSWER.fullmatch(text):
        return Verdict("no_answer")
    checked = check_answer(text, evidence.keys(), sentence_citations=sentence_citations)
    reason = checked.reason or check_grounding(checked.parts, evidence, question)
    if reason is not None:
        logger.warning("answer_blocked", reason=reason)
        return Verdict("blocked", reason=reason)
    return Verdict("answered", answer=text, cited=checked.cited, parts=checked.parts)


async def _scored(verdict: Verdict, sources: Sequence[Source], context: QuestionContext) -> Verdict:
    """The verdict with its support score, when a scorer is set and sentences are cited."""
    scorer = context.parts.support
    if scorer is None:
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
    support = min(await asyncio.to_thread(scorer.scores, pairs))
    return replace(verdict, support=support, weak_support=support < scorer.threshold)


def _rests_on_missing_record(verdict: Verdict, lookup: LookupSource | None) -> bool:
    """An answer that cites only a lookup that found nothing: it says "I don't know" in words."""
    return (
        verdict.outcome == "answered"
        and lookup is not None
        and lookup.outcome != "found"
        and set(verdict.sources()) <= {lookup.id}
    )


def _reviews(
    documents: Sequence[DocumentSource], lookup: LookupResult, verdict: Verdict
) -> list[ReviewFlag]:
    reasons: list[ReviewReason] = []
    if lookup.rejections:
        reasons.append("rejected_tool_request")
    if verdict.outcome == "blocked" and verdict.reason in SUSPICIOUS:
        reasons.append("blocked_answer")
    versions = sorted({(d.passage.document_id, d.passage.version) for d in documents})
    return [
        ReviewFlag(document_id=document_id, version=version, reason=reason)
        for reason in reasons
        for document_id, version in versions
    ]
