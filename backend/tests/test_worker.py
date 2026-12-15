"""The ingestion worker loop, its heartbeat and its health check."""

import asyncio
import os
import secrets
import time
from collections.abc import MutableMapping
from pathlib import Path
from typing import Any

import anyio
import pytest

from exhibition_assistant.ingestion.healthcheck import MAX_AGE_SECONDS, heartbeat_is_fresh
from exhibition_assistant.ingestion.worker import idle, run_cycles, run_worker
from tests import documents
from tests.fakes import Clock, make_settings
from tests.search_fakes import FakeDocumentSource, FakeProcessor, MemoryIndexStore, make_syncer

pytestmark = pytest.mark.anyio


async def run_until(
    source: FakeDocumentSource, store: MemoryIndexStore, clock: Clock, heartbeat: Path, cycles: int
) -> None:
    """Run the loop until it has listed the store ``cycles`` times, then stop it."""
    stop = asyncio.Event()
    task = asyncio.create_task(
        run_cycles(
            make_syncer(source, store, FakeProcessor(), clock),
            interval=0.01,
            heartbeat=heartbeat,
            stop=stop,
        )
    )
    with anyio.fail_after(10):
        while source.listings < cycles:
            await asyncio.sleep(0.01)
        stop.set()
        await task


async def test_the_loop_syncs_until_stopped_and_keeps_the_heartbeat_fresh(
    tmp_path: Path, clock: Clock, captured_logs: list[MutableMapping[str, Any]]
) -> None:
    source = FakeDocumentSource(documents.listed_versions(), documents.files())
    store = MemoryIndexStore()
    heartbeat = tmp_path / "heartbeat"

    await run_until(source, store, clock, heartbeat, cycles=2)

    assert store.ready
    assert heartbeat_is_fresh(heartbeat)
    finished = [log for log in captured_logs if log["event"] == "sync_finished"]
    assert finished[0]["indexed"] == 10
    assert finished[1]["indexed"] == 0


async def test_an_unreachable_store_postpones_the_cycle_without_stopping_the_loop(
    tmp_path: Path, clock: Clock, captured_logs: list[MutableMapping[str, Any]]
) -> None:
    source = FakeDocumentSource(documents.listed_versions(), documents.files())
    source.available = False

    await run_until(source, MemoryIndexStore(), clock, tmp_path / "heartbeat", cycles=2)

    assert [log["event"] for log in captured_logs].count("sync_postponed") >= 2


async def test_waiting_touches_the_heartbeat_and_ends_when_stopped(tmp_path: Path) -> None:
    heartbeat = tmp_path / "heartbeat"
    stop = asyncio.Event()
    asyncio.get_running_loop().call_later(0.05, stop.set)

    started = time.monotonic()
    await idle(60, heartbeat=heartbeat, stop=stop)

    assert time.monotonic() - started < 5
    assert heartbeat.exists()


def test_the_health_check_reads_the_heartbeat_age(tmp_path: Path) -> None:
    heartbeat = tmp_path / "heartbeat"
    assert not heartbeat_is_fresh(heartbeat)

    heartbeat.touch()
    assert heartbeat_is_fresh(heartbeat)

    old = time.time() - MAX_AGE_SECONDS - 10
    os.utime(heartbeat, (old, old))
    assert not heartbeat_is_fresh(heartbeat)


async def test_the_worker_refuses_to_start_without_its_client_secret() -> None:
    with pytest.raises(RuntimeError, match="ingestion_client_secret"):
        await run_worker(make_settings())


async def test_the_worker_refuses_to_start_without_the_document_key() -> None:
    settings = make_settings(ingestion_client_secret=secrets.token_urlsafe(16), document_key="")

    with pytest.raises(ValueError, match="document_key"):
        await run_worker(settings)
