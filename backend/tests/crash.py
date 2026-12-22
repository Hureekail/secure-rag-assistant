"""One question in a process of its own that dies like a killed container.

``python -m tests.crash`` reads the database settings, the chat and a node's name from standard
input, asks the question, and ends the process the moment that node has done its work: before
LangGraph saves it, and without any clean-up.
"""

import asyncio
import functools
import json
import os
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

from exhibition_assistant.config import Settings
from exhibition_assistant.db import create_pool
from exhibition_assistant.tools.runner import ToolRunner
from exhibition_assistant.workflow.assistant import Assistant
from exhibition_assistant.workflow.graph import lookup, nodes
from exhibition_assistant.workflow.graph.checkpoints import (
    create_checkpoint_pool,
    create_checkpointer,
)
from exhibition_assistant.workflow.store import PostgresChatStore
from tests.fakes import (
    TEST_SESSION_KEY,
    FakeSearch,
    MemoryExhibits,
    MemoryTransports,
    make_assistant,
    passage,
    user_session,
)
from tests.lookups import exhibit
from tests.postgres import opened

EXIT_CODE: Final = 9
ASKED_AT: Final = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)
PHONE_NUMBER: Final = "+44 20 7946 0958"
TITLE: Final = "Harbour at dawn"
QUESTION: Final = f"My phone is {PHONE_NUMBER}. EX-1: how long may a crate wait in the loading bay?"


@asynccontextmanager
async def durable_assistant(
    settings: Settings, clock: Callable[[], datetime], **collaborators: Any
) -> AsyncIterator[Assistant]:
    """An assistant whose chats and checkpoints are in Postgres, as in production."""
    async with (
        opened(create_pool(settings)) as pool,
        create_checkpoint_pool(settings) as checkpoints,
    ):
        yield make_assistant(
            clock=clock,
            store=PostgresChatStore(pool),
            checkpointer=create_checkpointer(checkpoints, bytes.fromhex(TEST_SESSION_KEY)),
            tools=ToolRunner(
                exhibits=MemoryExhibits([exhibit("EX-1", title=TITLE)]),
                transports=MemoryTransports(),
                clock=clock,
            ),
            **{"search": FakeSearch([passage()]), **collaborators},
        )


def _die_after(node: str) -> None:
    module = lookup if hasattr(lookup, node) else nodes
    original: Callable[..., Awaitable[Any]] = getattr(module, node)

    @functools.wraps(original)
    async def last(*arguments: Any, **options: Any) -> Any:
        await original(*arguments, **options)
        os._exit(EXIT_CODE)

    setattr(module, node, last)


async def _main() -> None:
    request = json.load(sys.stdin)
    _die_after(request["node"])
    async with durable_assistant(
        Settings.model_validate(request["settings"]), lambda: ASKED_AT
    ) as assistant:
        await assistant.ask(user_session("anna"), UUID(request["chat_id"]), QUESTION)


if __name__ == "__main__":
    asyncio.run(_main())
