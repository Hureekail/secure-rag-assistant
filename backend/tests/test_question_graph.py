"""The graph behind a question: what runs side by side, and what its state may hold (ADR-0030)."""

import asyncio
import json
from collections.abc import Collection, Mapping, Sequence
from dataclasses import is_dataclass
from typing import Annotated, Any, get_args, get_origin, get_type_hints
from uuid import uuid4

import pytest
from langchain_core.tracers.langchain import LangChainTracer
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.errors import NodeTimeoutError
from psycopg import OperationalError

from exhibition_assistant.auth.service import Session
from exhibition_assistant.llm.model import Completion, Message, Purpose, ToolCall
from exhibition_assistant.llm.prompting import load_prompts
from exhibition_assistant.llm.simulated import SimulatedModel
from exhibition_assistant.privacy.placeholders import PlaceholderVault
from exhibition_assistant.retrieval.search import Passage
from exhibition_assistant.tools.runner import ToolRunner
from exhibition_assistant.workflow.graph.build import build_question_graph
from exhibition_assistant.workflow.graph.context import Collaborators, Limits, QuestionContext
from exhibition_assistant.workflow.graph.state import LookupState, QuestionState, Run
from exhibition_assistant.workflow.store import Chat
from tests.diagrams import ARCHITECTURE, documented
from tests.fakes import (
    TEST_SESSION_KEY,
    Clock,
    FakeSearch,
    MemoryChatStore,
    MemoryExhibits,
    MemoryMetricsStore,
    MemoryTransports,
    PatternFinder,
    document_vault,
    make_assistant,
    passage,
    user_session,
)
from tests.lookups import exhibit

pytestmark = pytest.mark.anyio

PHONE_NUMBER = "+44 20 7946 0958"
QUESTION = f"My phone is {PHONE_NUMBER}. What climate does EX-1 need after delivery?"
HANDLING = passage()


async def question_context(clock: Clock, session: Session) -> QuestionContext:
    parts = Collaborators(
        store=MemoryChatStore(),
        masker=PatternFinder(),
        search=FakeSearch([HANDLING]),
        tools=ToolRunner(
            exhibits=MemoryExhibits([exhibit("EX-1", title="Harbour at dawn")]),
            transports=MemoryTransports(),
            clock=clock,
        ),
        model=SimulatedModel(),
        prompts=load_prompts("v5"),
        vault=PlaceholderVault(bytes.fromhex(TEST_SESSION_KEY)),
        documents=document_vault(),
        clock=clock,
        limits=Limits(),
        support=None,
    )
    now = clock()
    chat = Chat(uuid4(), session.subject, session.venues, now, now)
    await parts.store.create_chat(chat)
    return QuestionContext(parts, session, chat, QUESTION)


async def test_the_search_and_the_lookup_branch_run_side_by_side(clock: Clock) -> None:
    searching, choosing = asyncio.Event(), asyncio.Event()

    class MeetingSearch(FakeSearch):
        async def search(
            self, question: str, venues: Collection[str], *, limit: int
        ) -> list[Passage]:
            searching.set()
            await asyncio.wait_for(choosing.wait(), timeout=2)
            return await super().search(question, venues, limit=limit)

    class MeetingModel(SimulatedModel):
        async def complete(
            self,
            purpose: Purpose,
            messages: Sequence[Message],
            *,
            tools: Sequence[Mapping[str, Any]] = (),
        ) -> Completion:
            if purpose == "tool_choice":
                choosing.set()
                await asyncio.wait_for(searching.wait(), timeout=2)
            return await super().complete(purpose, messages, tools=tools)

    assistant = make_assistant(clock=clock, search=MeetingSearch([HANDLING]), model=MeetingModel())
    anna = user_session("anna")
    chat = await assistant.start_chat(anna)

    message, _ = await assistant.ask(anna, chat.id, "How long may a crate wait after delivery?")

    assert message.outcome == "answered"


async def test_a_failed_search_stops_the_lookup_branch(clock: Clock) -> None:
    cancelled = asyncio.Event()

    class Endless(SimulatedModel):
        async def complete(
            self,
            purpose: Purpose,
            messages: Sequence[Message],
            *,
            tools: Sequence[Mapping[str, Any]] = (),
        ) -> Completion:
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                cancelled.set()
                raise
            return await super().complete(purpose, messages, tools=tools)

    class Broken(FakeSearch):
        async def search(
            self, question: str, venues: Collection[str], *, limit: int
        ) -> list[Passage]:
            await asyncio.sleep(0.01)
            raise ValueError(question)

    assistant = make_assistant(clock=clock, search=Broken(), model=Endless())
    anna = user_session("anna")
    chat = await assistant.start_chat(anna)

    with pytest.raises(ValueError, match="crate"):
        await assistant.ask(anna, chat.id, "Where is the crate?")

    assert cancelled.is_set()


async def test_a_search_is_tried_again_after_a_lost_connection(clock: Clock) -> None:
    class Flaky(FakeSearch):
        failures = 1

        async def search(
            self, question: str, venues: Collection[str], *, limit: int
        ) -> list[Passage]:
            if self.failures:
                self.failures -= 1
                raise OperationalError("connection lost")
            return await super().search(question, venues, limit=limit)

    assistant = make_assistant(clock=clock, search=Flaky([HANDLING]))
    anna = user_session("anna")
    chat = await assistant.start_chat(anna)

    message, _ = await assistant.ask(anna, chat.id, "How long may a crate wait after delivery?")

    assert message.outcome == "answered"


async def test_a_search_past_its_time_fails_and_frees_the_chat(clock: Clock) -> None:
    class Stuck(FakeSearch):
        async def search(
            self, question: str, venues: Collection[str], *, limit: int
        ) -> list[Passage]:
            await asyncio.sleep(30)
            return await super().search(question, venues, limit=limit)

    store, metrics = MemoryChatStore(), MemoryMetricsStore()
    assistant = make_assistant(
        clock=clock,
        store=store,
        search=Stuck(),
        metrics=metrics,
        limits=Limits(database_seconds=0.05),
    )
    anna = user_session("anna")
    chat = await assistant.start_chat(anna)

    with pytest.raises(NodeTimeoutError):
        await assistant.ask(anna, chat.id, "How long may a crate wait?")

    assert store.busy == {}
    (saved,) = metrics.saved
    assert (saved.outcome, saved.reason) == ("failed", "timeout")


async def test_a_lookup_refused_every_time_stays_within_the_recursion_limit(clock: Clock) -> None:
    class Stubborn(SimulatedModel):
        async def complete(
            self,
            purpose: Purpose,
            messages: Sequence[Message],
            *,
            tools: Sequence[Mapping[str, Any]] = (),
        ) -> Completion:
            if purpose == "tool_choice":
                call = ToolCall("call", "export_everything", "{}")
                return Completion("", (call,), "stubborn", 1, 1)
            return await super().complete(purpose, messages, tools=tools)

    assistant = make_assistant(
        clock=clock,
        search=FakeSearch([HANDLING]),
        model=Stubborn(),
        limits=Limits(tool_retries=5),
    )
    anna = user_session("anna")
    chat = await assistant.start_chat(anna)

    message, _ = await assistant.ask(anna, chat.id, "How long may a crate wait after delivery?")

    assert message.outcome == "answered"
    assert (message.tool_requests, message.tool_rejections) == (6, 6)


async def test_the_state_survives_a_checkpoint_and_holds_no_open_value(clock: Clock) -> None:
    anna = user_session("anna")
    context = await question_context(clock, anna)
    graph = build_question_graph(Limits())

    state = await graph.ainvoke(
        {"run": Run(uuid4(), context.chat.id, "version", clock())}, context=context
    )

    assert set(state) == set(get_type_hints(QuestionState))
    assert state["message"].outcome == "answered"
    assert state["lookup"].source is not None
    serializer = JsonPlusSerializer(allowed_msgpack_modules=True)
    for channel, value in state.items():
        assert serializer.loads_typed(serializer.dumps_typed(value)) == value, channel
    held = repr(state) + json.dumps(state, default=str)
    for secret in (PHONE_NUMBER, "7946", anna.access_token, anna.csrf_token):
        assert secret not in held


@pytest.mark.parametrize("schema", [QuestionState, LookupState])
def test_every_channel_holds_records_so_no_text_is_saved_in_the_open(schema: type) -> None:
    for channel, hint in get_type_hints(schema).items():
        kept = get_args(hint)[0] if get_origin(hint) is list else hint
        assert is_dataclass(kept), channel
    annotated = get_type_hints(schema, include_extras=True).values()
    reducers = [hint for hint in annotated if get_origin(hint) is Annotated]
    assert len(reducers) == 1


async def test_langsmith_stays_off_whatever_the_environment_says(
    clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[str] = []
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "true")
    monkeypatch.setattr(
        LangChainTracer, "__init__", lambda *_args, **_options: started.append("tracer")
    )
    assistant = make_assistant(clock=clock, search=FakeSearch([HANDLING]))
    anna = user_session("anna")
    chat = await assistant.start_chat(anna)

    message, _ = await assistant.ask(anna, chat.id, "How long may a crate wait after delivery?")

    assert message.outcome == "answered"
    assert started == []


def test_the_documented_diagram_is_the_graph_that_runs() -> None:
    assert documented(build_question_graph(Limits())) in ARCHITECTURE.read_text("utf-8")
