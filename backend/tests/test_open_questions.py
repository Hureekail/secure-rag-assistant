"""Interrupted questions (ADR-0030): what survives a crash or a restart, who may continue it, and
what is checked again first."""

import asyncio
import json
import os
import re
import subprocess
import sys
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from langgraph.checkpoint.memory import InMemorySaver
from psycopg import OperationalError, sql

from exhibition_assistant.auth.service import Session
from exhibition_assistant.config import Settings
from exhibition_assistant.db import connection_string
from exhibition_assistant.llm.model import Completion, Message, ModelUnavailableError, Purpose
from exhibition_assistant.llm.simulated import SimulatedModel
from exhibition_assistant.privacy.placeholders import SealedPlaceholder, restore
from exhibition_assistant.tools.runner import ToolRunner
from exhibition_assistant.workflow.assistant import (
    Assistant,
    AssistantStoppingError,
    ChatBusyError,
    ChatNotFoundError,
    ChatVenuesChangedError,
    RunNotFoundError,
    RunOutdatedError,
)
from exhibition_assistant.workflow.graph.checkpoints import state_serializer
from exhibition_assistant.workflow.store import ReviewFlag, StoredMessage
from tests.crash import ASKED_AT, EXIT_CODE, PHONE_NUMBER, QUESTION, TITLE, durable_assistant
from tests.fakes import (
    TEST_SESSION_KEY,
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

pytestmark = pytest.mark.anyio

ANNA = user_session("anna")
CHECKPOINT_TABLES = ("checkpoints", "checkpoint_blobs", "checkpoint_writes")


class Interrupting(SimulatedModel):
    """Stops the assistant, as a shutdown would, while the model works on ``purpose``."""

    def __init__(self, purpose: Purpose) -> None:
        super().__init__()
        self._purpose = purpose
        self.assistant: Assistant | None = None

    async def complete(
        self,
        purpose: Purpose,
        messages: Sequence[Message],
        *,
        tools: Sequence[Mapping[str, Any]] = (),
    ) -> Completion:
        if purpose == self._purpose and self.assistant is not None:
            self.assistant.stop()
        return await super().complete(purpose, messages, tools=tools)


class World:
    """What outlives one API process: the chats, the checkpoints, the index and the metrics."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.store = MemoryChatStore()
        self.checkpoints = memory_checkpointer()
        self.search = FakeSearch([passage()])
        self.metrics = MemoryMetricsStore()
        self.model = RecordingModel()

    def api(self, **collaborators: Any) -> Assistant:
        """An API process started now."""
        return make_assistant(
            clock=self.clock,
            **{
                "store": self.store,
                "checkpointer": self.checkpoints,
                "search": self.search,
                "metrics": self.metrics,
                "model": self.model,
                "tools": ToolRunner(
                    exhibits=MemoryExhibits([exhibit("EX-1", title=TITLE)]),
                    transports=MemoryTransports(),
                    clock=self.clock,
                ),
                **collaborators,
            },
        )

    async def interrupted(
        self, purpose: Purpose = "answer", question: str = QUESTION
    ) -> tuple[UUID, UUID]:
        """A chat and its question, cut off by a shutdown during ``purpose``."""
        model = Interrupting(purpose)
        api = self.api(model=model)
        model.assistant = api
        chat = await api.start_chat(ANNA)
        with pytest.raises(AssistantStoppingError):
            await api.ask(ANNA, chat.id, question)
        interrupted = await self.api().open_question(ANNA, chat.id)
        assert interrupted is not None
        return chat.id, interrupted.id

    async def saved_steps(self) -> int:
        return len([step async for step in self.checkpoints.alist(None)])


@pytest.fixture
def world(clock: Clock) -> World:
    return World(clock)


# A process that dies, on real Postgres


@pytest.fixture
def database(migrated_database: Settings) -> Settings:
    with psycopg.connect(connection_string(migrated_database)) as connection:
        connection.execute("DELETE FROM app.chats")
    return migrated_database


def saved_rows(settings: Settings) -> list[tuple[Any, ...]]:
    with psycopg.connect(connection_string(settings)) as connection:
        return [
            row
            for table in CHECKPOINT_TABLES
            for row in connection.execute(
                sql.SQL("SELECT * FROM {}").format(sql.Identifier("graph", table))
            ).fetchall()
        ]


async def _crash(settings: Settings, chat_id: UUID, node: str) -> None:
    values = {
        "environment": "test",
        "database_host": settings.database_host,
        "database_port": settings.database_port,
        "database_name": settings.database_name,
        "database_user": settings.database_user,
        "database_password": settings.database_password.get_secret_value(),
    }
    request = json.dumps({"settings": values, "chat_id": str(chat_id), "node": node})
    process = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-m", "tests.crash"],
        cwd=Path(__file__).resolve().parents[1],
        input=request,
        env={**os.environ, "TEST_SESSION_KEY": TEST_SESSION_KEY},
        text=True,
        capture_output=True,
        check=False,
        timeout=60,
    )
    assert process.returncode == EXIT_CODE, process.stderr


def _later(clock: Clock) -> Clock:
    """The dead process still holds the chat; its claim runs out after three minutes."""
    clock.now = ASKED_AT
    clock.advance(seconds=181)
    return clock


@asynccontextmanager
async def _crashed(
    database: Settings, clock: Clock, node: str, **collaborators: Any
) -> AsyncIterator[tuple[Assistant, UUID]]:
    async with durable_assistant(database, lambda: ASKED_AT) as before:
        chat = await before.start_chat(ANNA)
    await _crash(database, chat.id, node)
    async with durable_assistant(database, _later(clock), **collaborators) as after:
        yield after, chat.id


@pytest.mark.parametrize(
    ("node", "asked_again"),
    [
        ("search", {"tool_choice", "answer"}),  # tool choice ran beside it: saved or not
        ("tool_choice", {"tool_choice", "answer"}),
        ("lookup", {"answer"}),
        ("gather", {"answer"}),
        ("answer", {"answer"}),
        ("check", set()),
    ],
)
async def test_a_killed_question_continues_without_repeating_finished_steps(
    database: Settings, clock: Clock, node: str, asked_again: set[str]
) -> None:
    model, metrics = RecordingModel(), MemoryMetricsStore()
    async with _crashed(database, clock, node, model=model, metrics=metrics) as (api, chat_id):
        interrupted = await api.open_question(ANNA, chat_id)
        assert interrupted is not None
        assert restore(interrupted.question, interrupted.placeholders) == QUESTION

        message, placeholders = await api.resume(ANNA, chat_id, interrupted.id)

        assert message.id == interrupted.id
        assert message.outcome == "answered"
        assert (message.tool, message.tool_outcome) == ("get_exhibit", "found")
        assert restore(message.question, placeholders) == QUESTION
        _, stored, _ = await api.chat(ANNA, chat_id)
        assert [item.id for item in stored] == [message.id]
        assert await api.open_question(ANNA, chat_id) is None
    if node == "search":
        assert set(model.purposes()) <= asked_again
    else:
        assert set(model.purposes()) == asked_again
    assert len(model.purposes()) == len(set(model.purposes()))
    (saved,) = metrics.saved
    assert {"clean", "tool_choice", "lookup", "answer", "check", "store"} <= set(saved.steps_ms)
    assert [call.purpose for call in saved.calls] == ["tool_choice", "answer"]
    assert saved_rows(database) == []


async def test_a_question_killed_before_it_was_cleaned_must_be_asked_again(
    database: Settings, clock: Clock
) -> None:
    async with _crashed(database, clock, "clean") as (api, chat_id):
        assert await api.open_question(ANNA, chat_id) is None

        message, _ = await api.ask(ANNA, chat_id, QUESTION)
        assert message.outcome == "answered"
    assert saved_rows(database) == []


async def test_an_answer_saved_just_before_the_crash_is_there_once(
    database: Settings, clock: Clock
) -> None:
    async with _crashed(database, clock, "store") as (api, chat_id):
        _, stored, _ = await api.chat(ANNA, chat_id)

        assert [message.outcome for message in stored] == ["answered"]
        assert await api.open_question(ANNA, chat_id) is None
        with pytest.raises(RunNotFoundError):
            await api.resume(ANNA, chat_id, stored[0].id)


async def test_saved_steps_show_no_text_and_go_with_their_chat(
    database: Settings, clock: Clock
) -> None:
    async with _crashed(database, clock, "check") as (api, chat_id):
        rows = saved_rows(database)
        raw = b"\n".join(
            value if isinstance(value, bytes) else str(value).encode()
            for row in rows
            for value in row
        )
        assert rows
        for text in (
            PHONE_NUMBER, re.sub(r"\D", "", PHONE_NUMBER), "[PHONE_1]", "crate", "loading bay",
            TITLE, "Harbour", "DOC-A-HANDLING", "EX-1", "simulated", ANNA.subject,
            ANNA.access_token,
        ):  # fmt: skip
            assert text.encode() not in raw, text

        await api.delete_chat(ANNA, chat_id)

    assert saved_rows(database) == []


# A shutdown


@pytest.mark.parametrize("purpose", ["tool_choice", "answer"])
async def test_a_shutdown_lets_the_step_finish_and_the_next_process_continues(
    world: World, purpose: Purpose
) -> None:
    chat_id, run_id = await world.interrupted(purpose)
    assert world.store.busy == {}  # it can continue at once
    assert world.metrics.saved == []  # counted once, when it ends

    message, _ = await world.api().resume(ANNA, chat_id, run_id)

    assert message.outcome == "answered"
    assert world.model.purposes() == (["answer"] if purpose == "tool_choice" else [])
    (saved,) = world.metrics.saved
    assert [call.purpose for call in saved.calls] == ["tool_choice", "answer"]
    assert saved.total_ms >= max(saved.steps_ms.values())
    assert await world.saved_steps() == 0


async def test_a_stopping_assistant_takes_no_new_question(world: World) -> None:
    api = world.api()
    chat = await api.start_chat(ANNA)
    api.stop()

    with pytest.raises(AssistantStoppingError):
        await api.ask(ANNA, chat.id, QUESTION)

    assert await world.saved_steps() == 0


# Who may continue, and what must still hold


async def test_only_its_user_with_its_venues_may_continue_a_question(world: World) -> None:
    chat_id, run_id = await world.interrupted()
    api = world.api()

    for other, refused in (
        (user_session("bohdan", venues=("A", "B")), ChatNotFoundError),
        (replace(ANNA, venues=("B",)), ChatVenuesChangedError),
    ):
        with pytest.raises(refused):
            await api.resume(other, chat_id, run_id)
        with pytest.raises(refused):
            await api.open_question(other, chat_id)
        with pytest.raises(refused):
            await api.discard(other, chat_id, run_id)

    assert (await api.resume(ANNA, chat_id, run_id))[0].outcome == "answered"


async def test_a_question_continues_only_under_its_own_id_and_chat(world: World) -> None:
    chat_id, run_id = await world.interrupted()
    api = world.api()
    other = await api.start_chat(ANNA)

    for wrong_chat, wrong_run in ((chat_id, uuid4()), (other.id, run_id)):
        with pytest.raises(RunNotFoundError):
            await api.resume(ANNA, wrong_chat, wrong_run)
        with pytest.raises(RunNotFoundError):
            await api.discard(ANNA, wrong_chat, wrong_run)

    assert (await api.resume(ANNA, chat_id, run_id))[0].id == run_id


async def test_a_question_continues_once_at_a_time(world: World, clock: Clock) -> None:
    chat_id, run_id = await world.interrupted()
    api = world.api()
    await world.store.claim(chat_id, clock(), clock().replace(year=clock().year + 1))

    with pytest.raises(ChatBusyError):
        await api.resume(ANNA, chat_id, run_id)
    with pytest.raises(ChatBusyError):
        await api.discard(ANNA, chat_id, run_id)
    assert await api.open_question(ANNA, chat_id) is None


async def test_an_open_question_expires_after_a_day(world: World, clock: Clock) -> None:
    chat_id, run_id = await world.interrupted()
    clock.advance(hours=24)
    api = world.api()

    assert await api.open_question(ANNA, chat_id) is None
    await _refused_as_outdated(world, api, chat_id, run_id)


async def _refused_as_outdated(
    world: World, api: Assistant, chat_id: UUID, run_id: UUID, session: Session = ANNA
) -> None:
    with pytest.raises(RunOutdatedError):
        await api.resume(session, chat_id, run_id)
    assert await world.saved_steps() == 0
    assert world.store.stored == []
    assert world.store.busy == {}
    assert world.model.calls == []


@pytest.mark.parametrize("purpose", ["tool_choice", "answer"])
@pytest.mark.parametrize(
    "served",
    [[], [passage(version=3)], [passage(venues=("B",))]],
    ids=["withdrawn", "replaced", "moved to another venue"],
)
async def test_a_question_does_not_continue_on_a_document_no_longer_served(
    world: World, purpose: Purpose, served: list[Any]
) -> None:
    chat_id, run_id = await world.interrupted(purpose)
    world.search.passages = served

    await _refused_as_outdated(world, world.api(), chat_id, run_id)


async def test_a_question_does_not_continue_on_an_old_lookup(world: World, clock: Clock) -> None:
    chat_id, run_id = await world.interrupted()
    clock.advance(minutes=5, seconds=1)

    await _refused_as_outdated(world, world.api(), chat_id, run_id)


async def test_without_a_lookup_a_question_may_wait_longer(world: World, clock: Clock) -> None:
    chat_id, run_id = await world.interrupted(question="How long may a crate wait after delivery?")
    clock.advance(hours=23)

    message, _ = await world.api().resume(ANNA, chat_id, run_id)

    assert message.outcome == "answered"


async def test_a_question_does_not_continue_on_a_lookup_its_user_lost(world: World) -> None:
    chat_id, run_id = await world.interrupted()

    without_tools = replace(ANNA, tools=())
    await _refused_as_outdated(world, world.api(), chat_id, run_id, without_tools)


async def test_a_question_does_not_continue_on_another_version_of_the_graph(
    world: World,
) -> None:
    chat_id, run_id = await world.interrupted()
    changed = world.api(prompt_version="v3")

    assert await changed.open_question(ANNA, chat_id) is None
    await _refused_as_outdated(world, changed, chat_id, run_id)


async def test_a_question_does_not_continue_under_another_session_key(world: World) -> None:
    chat_id, run_id = await world.interrupted()
    rekeyed = InMemorySaver(serde=state_serializer(bytes.fromhex(TEST_SESSION_KEY[::-1])))
    rekeyed.storage, rekeyed.writes, rekeyed.blobs = (
        world.checkpoints.storage,
        world.checkpoints.writes,
        world.checkpoints.blobs,
    )
    api = world.api(checkpointer=rekeyed)

    assert await api.open_question(ANNA, chat_id) is None
    with pytest.raises(RunNotFoundError):
        await api.resume(ANNA, chat_id, run_id)
    assert (await api.ask(ANNA, chat_id, QUESTION))[0].outcome == "answered"


# How an open question ends


async def test_a_new_question_replaces_an_interrupted_one(world: World) -> None:
    chat_id, run_id = await world.interrupted()
    api = world.api()

    message, _ = await api.ask(ANNA, chat_id, "How long may a crate wait after delivery?")

    assert message.id != run_id
    assert [stored.id for stored in world.store.stored] == [message.id]
    with pytest.raises(RunNotFoundError):
        await api.resume(ANNA, chat_id, run_id)


async def test_nothing_of_a_replaced_question_reaches_the_next_one(world: World) -> None:
    """A chat's questions share one LangGraph thread, one after the other."""
    chat_id, _ = await world.interrupted()
    model = Interrupting("answer")
    api = world.api(model=model)
    model.assistant = api
    with pytest.raises(AssistantStoppingError):
        await api.ask(ANNA, chat_id, "How long may a crate wait after delivery?")
    second = await world.api().open_question(ANNA, chat_id)
    assert second is not None

    message, _ = await world.api().resume(ANNA, chat_id, second.id)

    assert message.question == "How long may a crate wait after delivery?"
    assert message.tool is None
    (saved,) = world.metrics.saved
    assert [call.purpose for call in saved.calls] == ["tool_choice", "answer"]


async def test_steps_left_behind_by_an_answered_question_do_no_harm(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = world.api()
    chat = await api.start_chat(ANNA)

    delete = world.checkpoints.adelete_thread
    calls = 0

    async def lost_at_the_end(thread_id: str) -> None:
        nonlocal calls
        calls += 1
        if calls > 1:
            raise OperationalError("connection lost")
        await delete(thread_id)

    with monkeypatch.context() as patch:
        patch.setattr(world.checkpoints, "adelete_thread", lost_at_the_end)
        first, _ = await api.ask(ANNA, chat.id, QUESTION)
    assert first.outcome == "answered"
    assert await world.saved_steps() > 0
    assert await api.open_question(ANNA, chat.id) is None

    second, _ = await api.ask(ANNA, chat.id, "How long may a crate wait after delivery?")

    assert second.tool is None
    assert await world.saved_steps() == 0


async def test_a_question_does_not_start_on_steps_it_could_not_clear(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat_id, _ = await world.interrupted()

    async def lost(_thread_id: str) -> None:
        raise OperationalError("connection lost")

    monkeypatch.setattr(world.checkpoints, "adelete_thread", lost)

    with pytest.raises(OperationalError):
        await world.api().ask(ANNA, chat_id, "How long may a crate wait after delivery?")

    assert world.store.stored == []
    assert world.store.busy == {}


async def test_a_discarded_question_is_gone(world: World) -> None:
    chat_id, run_id = await world.interrupted()
    api = world.api()

    await api.discard(ANNA, chat_id, run_id)

    assert await api.open_question(ANNA, chat_id) is None
    assert await world.saved_steps() == 0


async def test_a_failed_question_leaves_nothing_to_continue(world: World) -> None:
    class Broken(SimulatedModel):
        async def complete(
            self,
            purpose: Purpose,
            messages: Sequence[Message],
            *,
            tools: Sequence[Mapping[str, Any]] = (),
        ) -> Completion:
            if purpose == "answer":
                raise ModelUnavailableError("unavailable")
            return await super().complete(purpose, messages, tools=tools)

    api = world.api(model=Broken())
    chat = await api.start_chat(ANNA)

    with pytest.raises(ModelUnavailableError):
        await api.ask(ANNA, chat.id, QUESTION)

    assert await world.saved_steps() == 0


async def test_a_connection_lost_while_saving_stores_the_answer_once(world: World) -> None:
    class LosesTheReply(MemoryChatStore):
        tries = 0

        async def save_turn(
            self,
            message: StoredMessage,
            placeholders: Sequence[SealedPlaceholder],
            reviews: Sequence[ReviewFlag],
        ) -> None:
            await super().save_turn(message, placeholders, reviews)
            self.tries += 1
            if self.tries == 1:
                raise OperationalError("connection lost after the commit")

    store = LosesTheReply()
    api = world.api(store=store)
    chat = await api.start_chat(ANNA)

    message, _ = await api.ask(ANNA, chat.id, QUESTION)

    assert store.tries == 2
    assert [stored.id for stored in store.stored] == [message.id]
    assert len(store.sealed[chat.id]) == 1
