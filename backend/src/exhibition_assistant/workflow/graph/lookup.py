"""The lookup branch, a graph of its own: the small model asks, code decides, at most one runs.

``tool_choice`` offers the small model the tools the user may use. ``lookup`` runs the code check
(checkpoint ③) on its request: an accepted one runs and ends the branch, a refused one goes back
to the model as an error, at most ``tool_retries`` times. When the record's ID is missing,
``ask_id`` pauses until the user types it; it passes the same check. The exchange stays inside
this graph; the question's graph sees only the result.
"""

import json
from collections.abc import Sequence
from dataclasses import replace
from typing import Literal

import structlog
from langgraph.graph import START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command, interrupt

from exhibition_assistant.llm.model import Message, ToolCall
from exhibition_assistant.tools.check import (
    RejectionReason,
    ToolRequest,
    missing_id,
    named_ids,
)
from exhibition_assistant.tools.registry import KINDS, LOOKUPS, RecordKind, ask_for_id
from exhibition_assistant.tools.runner import Caller
from exhibition_assistant.workflow.graph.context import QuestionContext
from exhibition_assistant.workflow.graph.messages import history_messages
from exhibition_assistant.workflow.graph.state import (
    LookupInput,
    LookupOutput,
    LookupResult,
    LookupState,
)
from exhibition_assistant.workflow.sources import LookupSource

logger = structlog.get_logger(__name__)

LookupGraph = CompiledStateGraph[LookupState, QuestionContext, LookupInput, LookupOutput]


def build_lookup_graph() -> LookupGraph:
    graph = StateGraph(
        LookupState,
        context_schema=QuestionContext,
        input_schema=LookupInput,
        output_schema=LookupOutput,
    )
    graph.add_node("tool_choice", tool_choice)
    graph.add_node("lookup", lookup)
    graph.add_node("ask_id", ask_id)
    graph.add_edge(START, "tool_choice")
    return graph.compile(name="choose_lookup")


async def tool_choice(
    state: LookupState, runtime: Runtime[QuestionContext]
) -> Command[Literal["lookup", "ask_id", "__end__"]]:
    context = runtime.context
    parts = context.parts
    result = state.get("lookup", LookupResult())
    definitions = parts.tools.definitions(_caller(state, context))
    if not definitions:  # the user may use no tool: the small model is not asked
        return Command(goto="__end__", update={"lookup": result})
    if _may_ask(state, context):
        definitions.append(ask_for_id(context.session.tools))
    messages = [
        Message("system", parts.prompts.tool_choice),
        *history_messages(state["history"]),
        Message("user", state["question"].masked),
        *state.get("refused", []),
    ]
    async with context.within_budget():
        with context.measure("tool_choice") as measured:
            completion = await parts.model.complete("tool_choice", messages, tools=definitions)
    result = replace(result, measured=(*result.measured, *measured))
    if not completion.tool_calls:
        return Command(goto="__end__", update={"lookup": result})
    result = replace(result, requests=result.requests + 1)
    if _may_ask(state, context) and len(completion.tool_calls) == 1:
        call = completion.tool_calls[0]
        missing = missing_id(ToolRequest(call.name, call.arguments), context.session.tools)
        if missing is not None:
            return Command(goto="ask_id", update={"lookup": replace(result, missing=missing)})
    requested = Message("assistant", completion.text, tool_calls=completion.tool_calls)
    return Command(goto="lookup", update={"requested": requested, "lookup": result})


async def lookup(
    state: LookupState, runtime: Runtime[QuestionContext]
) -> Command[Literal["tool_choice", "ask_id", "__end__"]]:
    context = runtime.context
    requested = state["requested"]
    async with context.within_budget():
        with context.measure("lookup") as measured:
            result, replies, missing = await _run(
                requested.tool_calls, _caller(state, context), context, state["lookup"]
            )
    result = replace(result, measured=(*result.measured, *measured))
    if result.source is not None:
        return Command(goto="__end__", update={"lookup": result})
    if missing is not None and _may_ask(state, context):
        return Command(goto="ask_id", update={"lookup": replace(result, missing=missing)})
    if result.requests > context.parts.limits.tool_retries:
        logger.warning("tool_choice_gave_up", rejections=result.rejections)
        return Command(goto="__end__", update={"lookup": result})
    refused = [requested, *replies]
    return Command(goto="tool_choice", update={"lookup": result, "refused": refused})


async def ask_id(state: LookupState) -> Command[Literal["lookup", "__end__"]]:
    """Wait for the user to type the ID, or to go on without one. LangGraph runs a paused node
    again from its start, so nothing may come before ``interrupt``."""
    record_id: str | None = interrupt({"waiting_for": "id"})["id"]
    kind = state["lookup"].missing
    if record_id is None or kind is None:
        return Command(goto="__end__")
    question = state["question"]
    arguments = json.dumps({"id": record_id})
    call = ToolCall(id="call_typed_id", name=LOOKUPS[kind].name, arguments=arguments)
    return Command(
        goto="lookup",
        update={
            "question": replace(question, masked=f"{question.masked} ({record_id})"),
            "requested": Message("assistant", "", tool_calls=(call,)),
        },
    )


def _may_ask(state: LookupState, context: QuestionContext) -> bool:
    """Only for a question that names no record yet. A typed ID joins the question, so it is
    asked for at most once."""
    return context.parts.prompts.id_requests and not named_ids([state["question"].masked])


async def _run(
    calls: Sequence[ToolCall], caller: Caller, context: QuestionContext, result: LookupResult
) -> tuple[LookupResult, list[Message], RecordKind | None]:
    """Run one requested call; several at once are refused. Returns replies for the model, and the
    kind of record it made up an ID for, if it did."""
    if len(calls) > 1:
        logger.warning("tool_rejected", tool=None, reason="several_tools", calls=len(calls))
        error = json.dumps({"error": "request at most one tool"})
        refused = replace(
            result, rejections=result.rejections + 1, last_tool=None, last_outcome="rejected"
        )
        return refused, [Message("tool", error, tool_call_id=call.id) for call in calls], None
    call = calls[0]
    ran = await context.parts.tools.handle(ToolRequest(call.name, call.arguments), caller)
    result = replace(result, last_tool=ran.tool, last_outcome=ran.outcome)
    if ran.outcome == "rejected" or ran.tool is None:
        reply = Message("tool", json.dumps(ran.content), tool_call_id=call.id)
        made_up = ran.tool if ran.rejection == RejectionReason.UNNAMED_ID else None
        missing = KINDS[made_up] if made_up is not None else None
        return replace(result, rejections=result.rejections + 1), [reply], missing
    source = LookupSource(
        id="T1", tool=ran.tool, outcome=ran.outcome, content=ran.content, records=ran.sources
    )
    return replace(result, source=source), [], None


def _caller(state: LookupState, context: QuestionContext) -> Caller:
    """The user as the tools see them, with the record IDs the conversation names."""
    history = state["history"]
    conversation = [
        state["question"].masked,
        *(exchange.question for exchange in history),
        *(exchange.answer or "" for exchange in history),
    ]
    return Caller(
        venues=context.session.venues,
        tools=context.session.tools,
        access_token=context.session.access_token,
        named_ids=named_ids(conversation),
    )
