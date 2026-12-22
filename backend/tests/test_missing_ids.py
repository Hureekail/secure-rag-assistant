"""A question about one record without its ID: it waits for its user (ADR-0030)."""

from collections.abc import Mapping, Sequence
from typing import Any

import pytest

from exhibition_assistant.config import Settings
from exhibition_assistant.llm.model import Completion, Message, Purpose, ToolCall
from exhibition_assistant.llm.simulated import SimulatedModel
from exhibition_assistant.tools.runner import ToolRunner
from exhibition_assistant.workflow.assistant import (
    Assistant,
    AssistantStoppingError,
    ChatNotFoundError,
    InputRequiredError,
    OpenQuestion,
    WrongRecordIdError,
)
from exhibition_assistant.workflow.store import Chat
from tests.crash import durable_assistant
from tests.fakes import (
    Clock,
    FakeSearch,
    MemoryChatStore,
    MemoryExhibits,
    MemoryMetricsStore,
    MemoryTransports,
    RecordingModel,
    make_assistant,
    memory_checkpointer,
    passage,
    user_session,
)
from tests.lookups import exhibit
from tests.test_open_questions import Interrupting, saved_rows

pytestmark = pytest.mark.anyio

ANNA = user_session("anna")
QUESTION = "How long may the bronze horse exhibit wait in the loading bay?"


class Requesting(SimulatedModel):
    """Requests ``call`` whenever it may choose a tool."""

    def __init__(self, name: str, arguments: str) -> None:
        super().__init__()
        self._call = ToolCall("call", name, arguments)

    async def complete(
        self,
        purpose: Purpose,
        messages: Sequence[Message],
        *,
        tools: Sequence[Mapping[str, Any]] = (),
    ) -> Completion:
        if purpose == "tool_choice":
            return Completion("", (self._call,), "requesting", 1, 1)
        return await super().complete(purpose, messages, tools=tools)


def assistant(clock: Clock, **collaborators: Any) -> Assistant:
    tools = ToolRunner(
        exhibits=MemoryExhibits([exhibit("EX-1"), exhibit("EX-6", venue="B")]),
        transports=MemoryTransports(),
        clock=clock,
    )
    return make_assistant(
        clock=clock, **{"search": FakeSearch([passage()]), "tools": tools, **collaborators}
    )


async def waiting(api: Assistant, question: str = QUESTION) -> tuple[Chat, OpenQuestion]:
    chat = await api.start_chat(ANNA)
    with pytest.raises(InputRequiredError) as stopped:
        await api.ask(ANNA, chat.id, question)
    return chat, stopped.value.question


async def test_a_waiting_question_survives_a_restart(
    migrated_database: Settings, clock: Clock
) -> None:
    model, metrics = RecordingModel(), MemoryMetricsStore()
    async with durable_assistant(migrated_database, clock, model=model) as before:
        chat, asked = await waiting(before)
    clock.advance(seconds=3600)

    async with durable_assistant(migrated_database, clock, model=model, metrics=metrics) as after:
        assert await after.open_question(ANNA, chat.id) == asked
        assert (asked.question, asked.missing) == (QUESTION, "exhibit")
        message, _ = await after.resume(ANNA, chat.id, asked.id, record_id=" ex-1 ")

        assert (message.id, message.question) == (asked.id, f"{QUESTION} (EX-1)")
        assert (message.outcome, message.tool, message.tool_outcome) == (
            "answered", "get_exhibit", "found",
        )  # fmt: skip
        assert await after.open_question(ANNA, chat.id) is None
    assert model.purposes() == ["tool_choice", "answer"]
    (saved,) = metrics.saved
    assert saved.total_ms < 60_000  # waiting is not the assistant's time


async def test_the_user_may_go_on_without_an_id(clock: Clock) -> None:
    api = assistant(clock)
    chat, asked = await waiting(api)

    message, _ = await api.resume(ANNA, chat.id, asked.id)

    assert (message.question, message.outcome, message.tool) == (QUESTION, "answered", None)


@pytest.mark.parametrize("reply", ["", "TR-1", "EX-1234567", "EX-1 EX-2", "the bronze horse"])
async def test_a_reply_that_is_no_such_id_leaves_the_question_waiting(
    clock: Clock, reply: str
) -> None:
    api = assistant(clock)
    chat, asked = await waiting(api)

    with pytest.raises(WrongRecordIdError):
        await api.resume(ANNA, chat.id, asked.id, record_id=reply)

    assert await api.open_question(ANNA, chat.id) == asked


async def test_another_user_cannot_answer_for_the_one_who_was_asked(clock: Clock) -> None:
    api = assistant(clock)
    chat, asked = await waiting(api)

    with pytest.raises(ChatNotFoundError):
        await api.resume(user_session("claire"), chat.id, asked.id, record_id="EX-1")

    assert await api.open_question(ANNA, chat.id) == asked


async def test_an_id_of_another_venue_finds_as_little_as_one_that_does_not_exist(
    clock: Clock,
) -> None:
    for record_id in ("EX-6", "EX-999"):
        api = assistant(clock)
        chat, asked = await waiting(api)

        message, _ = await api.resume(ANNA, chat.id, asked.id, record_id=record_id)

        assert (message.tool, message.tool_outcome) == ("get_exhibit", "not_found")


async def test_an_id_the_model_made_up_is_asked_for_and_not_shown(clock: Clock) -> None:
    api = assistant(clock, model=Requesting("get_exhibit", '{"id": "EX-77"}'))

    chat, asked = await waiting(api, "How long may a crate wait?")
    assert asked.missing == "exhibit"
    assert "EX-77" not in repr(asked)

    message, _ = await api.resume(ANNA, chat.id, asked.id, record_id="EX-1")
    assert (message.tool_outcome, message.tool_rejections) == ("found", 1)


async def test_a_question_that_names_a_record_is_never_held_up(clock: Clock) -> None:
    model = RecordingModel(Requesting("ask_for_id", '{"kind": "exhibit"}'))
    api = assistant(clock, model=model)
    chat = await api.start_chat(ANNA)

    message, _ = await api.ask(ANNA, chat.id, "EX-1: how long may a crate wait?")

    assert message.outcome == "answered"
    offered = {tool["function"]["name"] for _, _, tools in model.calls for tool in tools}
    assert offered == {"get_exhibit", "get_transport"}


async def test_nobody_is_asked_for_a_record_they_may_not_look_up(clock: Clock) -> None:
    api = assistant(clock, model=Requesting("ask_for_id", '{"kind": "transport"}'))
    bohdan = user_session("bohdan", tools=("get_exhibit",))
    chat = await api.start_chat(bohdan)

    message, _ = await api.ask(bohdan, chat.id, "How long may a crate wait?")

    assert (message.outcome, message.tool) == ("answered", None)


async def test_a_question_stopped_just_before_it_asks_takes_the_id(clock: Clock) -> None:
    model, kept = Interrupting("tool_choice"), {"store": MemoryChatStore()}
    checkpoints = memory_checkpointer()
    before = model.assistant = assistant(clock, model=model, checkpointer=checkpoints, **kept)
    chat = await before.start_chat(ANNA)
    with pytest.raises(AssistantStoppingError):
        await before.ask(ANNA, chat.id, QUESTION)
    after = assistant(clock, checkpointer=checkpoints, **kept)

    asked = await after.open_question(ANNA, chat.id)
    assert asked is not None
    assert asked.missing == "exhibit"
    message, _ = await after.resume(ANNA, chat.id, asked.id, record_id="EX-1")

    assert message.tool_outcome == "found"


async def test_the_typed_id_is_saved_only_sealed(migrated_database: Settings, clock: Clock) -> None:
    model = Interrupting("answer")
    async with durable_assistant(migrated_database, clock, model=model) as api:
        model.assistant = api
        chat, asked = await waiting(api)

        with pytest.raises(AssistantStoppingError):
            await api.resume(ANNA, chat.id, asked.id, record_id="EX-1")

    rows = repr(saved_rows(migrated_database))
    assert "ask_id" in rows
    for text in ("EX-1", "bronze horse"):
        assert text not in rows
