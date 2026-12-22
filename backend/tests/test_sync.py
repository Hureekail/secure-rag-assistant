"""What the ingestion worker indexes, retags and removes, and how it handles failures."""

import threading
import time
from collections.abc import Callable, MutableMapping, Sequence
from datetime import UTC, datetime
from typing import Any

import pytest
from langgraph.errors import GraphDrained

from exhibition_assistant.config import Settings
from exhibition_assistant.ingestion.extract import ExtractedDocument, ExtractionError
from exhibition_assistant.ingestion.graph import (
    DOCUMENTS_AT_ONCE,
    Ingestion,
    build_sync_graph,
)
from exhibition_assistant.ingestion.pipeline import IndexVersion
from exhibition_assistant.ingestion.source import (
    DocumentStoreUnavailableError,
    FileRejectedError,
    ListedFile,
    ListedVersion,
)
from exhibition_assistant.ingestion.store import IndexedEntry, IndexVersionConflictError
from exhibition_assistant.ingestion.sync import SyncPlan, plan_sync
from tests import documents
from tests.diagrams import ARCHITECTURE, documented
from tests.fakes import Clock, make_settings
from tests.search_fakes import FakeDocumentSource, FakeSteps, MemoryIndexStore, make_ingestion

pytestmark = pytest.mark.anyio

SETTINGS: Settings = make_settings()
NEWEST_APPROVED = {
    "DOC-A-COURIER-MEMO": 1,
    "DOC-A-HANDLING": 2,  # version 3 is a draft
    "DOC-A-LOADING-DOCK": 1,
    "DOC-A-TEXTILE-UK": 1,
    "DOC-AC-COURIER-POLICY": 1,
    "DOC-B-HANDHABUNG": 1,
    "DOC-B-KLIMA": 2,
    "DOC-C-ECLAIRAGE": 1,
    "DOC-C-MANIPULATION": 1,
    "DOC-C-PAPIER-PRET": 1,
}


def plan(
    listed: Sequence[ListedVersion],
    indexed: dict[str, IndexedEntry] | None = None,
    venue_tags: dict[str, set[tuple[str, ...]]] | None = None,
) -> SyncPlan:
    return plan_sync(
        listed,
        indexed or {},
        venue_tags or {},
        indexed_types=SETTINGS.indexed_document_types,
        secret_types=SETTINGS.secret_document_types,
    )


def changed(item: ListedVersion, **changes: object) -> ListedVersion:
    return item.model_copy(update=changes)


def entry(item: ListedVersion) -> IndexedEntry:
    return IndexedEntry(item.version, item.file.sha256)


# ---- the plan ----


def test_only_the_newest_approved_version_of_each_document_is_indexed() -> None:
    result = plan(documents.listed_versions())

    assert {item.document_id: item.version for item in result.index} == NEWEST_APPROVED
    assert result.skipped == {"DOC-A-INSURANCE-2026": "secret_document_type"}
    assert result.retag == ()
    assert result.remove == ()


def test_a_document_with_drafts_only_is_not_indexed() -> None:
    draft = changed(documents.listed("DOC-A-HANDLING", 3), document_id="DOC-A-NEW", version=1)

    result = plan([draft])

    assert result.index == ()
    assert result.skipped == {"DOC-A-NEW": "no_approved_version"}


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"doc_type": "insurance_schedule"}, "secret_document_type"),
        ({"doc_type": "staff_rota"}, "document_type_not_indexed"),
        ({"language": "es"}, "unsupported_language"),
    ],
)
def test_documents_outside_the_rules_are_never_indexed(
    changes: dict[str, str], reason: str
) -> None:
    item = changed(documents.listed("DOC-A-HANDLING", 2), **changes)

    result = plan([item])

    assert result.index == ()
    assert result.skipped == {"DOC-A-HANDLING": reason}


def test_a_secret_type_wins_even_when_it_is_also_listed_as_indexed() -> None:
    item = documents.listed("DOC-A-INSURANCE-2026", 1)

    result = plan_sync(
        [item],
        {},
        {},
        indexed_types=[*SETTINGS.indexed_document_types, "insurance_schedule"],
        secret_types=SETTINGS.secret_document_types,
    )

    assert result.index == ()
    assert result.skipped == {"DOC-A-INSURANCE-2026": "secret_document_type"}


def test_a_newer_draft_does_not_replace_the_approved_version() -> None:
    v2, v3 = documents.listed("DOC-A-HANDLING", 2), documents.listed("DOC-A-HANDLING", 3)

    result = plan([v3, v2], indexed={"DOC-A-HANDLING": entry(v2)})

    assert result.index == ()


def test_a_new_approved_version_or_a_changed_file_is_indexed_again() -> None:
    v1, v2 = documents.listed("DOC-B-KLIMA", 1), documents.listed("DOC-B-KLIMA", 2)
    replaced_file = ListedFile(
        media_type="application/pdf", size_bytes=10, sha256="0" * 64, url=v2.file.url
    )

    assert plan([v1, v2], indexed={"DOC-B-KLIMA": entry(v1)}).index == (v2,)
    assert plan([v2], indexed={"DOC-B-KLIMA": entry(v2)}).index == ()
    assert plan([changed(v2, file=replaced_file)], indexed={"DOC-B-KLIMA": entry(v2)}).index


def test_changed_venues_are_retagged_in_every_index_version() -> None:
    item = changed(documents.listed("DOC-AC-COURIER-POLICY", 1), venues=("C", "A", "B"))

    result = plan(
        [item],
        indexed={item.document_id: entry(item)},
        venue_tags={item.document_id: {("A", "C"), ("A", "B", "C")}},
    )

    assert result.index == ()
    assert result.retag == (("DOC-AC-COURIER-POLICY", ("A", "B", "C")),)


def test_documents_that_are_no_longer_allowed_are_removed() -> None:
    gone = documents.listed("DOC-A-LOADING-DOCK", 1)
    now_secret = changed(documents.listed("DOC-A-HANDLING", 2), doc_type="insurance_schedule")

    result = plan(
        [now_secret],
        indexed={"DOC-A-HANDLING": entry(now_secret)},
        venue_tags={"DOC-A-HANDLING": {("A",)}, gone.document_id: {("A",)}},
    )

    assert result.remove == ("DOC-A-HANDLING", "DOC-A-LOADING-DOCK")


# ---- the sync cycle ----


@pytest.fixture
def source() -> FakeDocumentSource:
    return FakeDocumentSource(documents.listed_versions(), documents.files())


@pytest.fixture
def store() -> MemoryIndexStore:
    return MemoryIndexStore()


@pytest.fixture
def steps() -> FakeSteps:
    return FakeSteps()


@pytest.fixture
def ingestion(
    source: FakeDocumentSource,
    store: MemoryIndexStore,
    steps: FakeSteps,
    clock: Clock,
) -> Ingestion:
    return make_ingestion(source, store, steps, clock)


async def test_the_first_cycle_indexes_every_allowed_document_and_marks_the_index_ready(
    ingestion: Ingestion,
    source: FakeDocumentSource,
    store: MemoryIndexStore,
    clock: Clock,
) -> None:
    progress: list[int] = []

    report = await ingestion.run_once(lambda: progress.append(1))

    assert sorted(report.documents("indexed")) == sorted(NEWEST_APPROVED)
    assert report.documents("failed") == []
    assert (report.plan.remove, report.plan.retag) == ((), ())
    assert store.indexed("ix-test") == NEWEST_APPROVED
    assert store.ready == {"ix-test": clock.now}
    assert len(progress) >= len(NEWEST_APPROVED)  # the heartbeat moves with every step
    # Drafts and secret documents are not even downloaded.
    assert ("DOC-A-HANDLING", 3) not in source.downloads
    assert ("DOC-A-INSURANCE-2026", 1) not in source.downloads


async def test_a_second_cycle_with_no_changes_does_nothing(
    ingestion: Ingestion, source: FakeDocumentSource, steps: FakeSteps
) -> None:
    await ingestion.run_once()
    source.downloads.clear()
    steps.processed.clear()

    report = await ingestion.run_once()

    assert report.outcomes == {}
    assert (report.plan.remove, report.plan.retag) == ((), ())
    assert source.downloads == steps.processed == []


async def test_a_newly_approved_version_replaces_the_old_one(
    ingestion: Ingestion, source: FakeDocumentSource, store: MemoryIndexStore
) -> None:
    v1 = documents.listed("DOC-B-KLIMA", 1)
    source.versions = [item for item in source.versions if item.document_id != "DOC-B-KLIMA"]
    source.versions.append(v1)
    await ingestion.run_once()
    assert store.indexed("ix-test")["DOC-B-KLIMA"] == 1

    source.versions.append(documents.listed("DOC-B-KLIMA", 2))
    report = await ingestion.run_once()

    assert report.documents("indexed") == ["DOC-B-KLIMA"]
    assert store.indexed("ix-test")["DOC-B-KLIMA"] == 2


async def test_removals_and_venue_changes_reach_older_index_versions_too(
    ingestion: Ingestion, source: FakeDocumentSource, store: MemoryIndexStore, clock: Clock
) -> None:
    # An older index version, kept for a rollback, holds the same documents.
    older = make_ingestion(source, store, FakeSteps("ix-older"), clock)
    await older.run_once()
    await ingestion.run_once()
    policy = documents.listed("DOC-AC-COURIER-POLICY", 1)
    source.versions = [
        changed(item, venues=("C",)) if item.document_id == policy.document_id else item
        for item in source.versions
        if item.document_id != "DOC-A-LOADING-DOCK"
    ]

    report = await ingestion.run_once()

    assert report.plan.remove == ("DOC-A-LOADING-DOCK",)
    assert report.plan.retag == (("DOC-AC-COURIER-POLICY", ("C",)),)
    for index_version in ("ix-test", "ix-older"):
        assert "DOC-A-LOADING-DOCK" not in store.indexed(index_version)
        assert store.venues[(index_version, "DOC-AC-COURIER-POLICY")] == ("C",)


@pytest.mark.parametrize(
    "failure",
    [FileRejectedError("file SHA-256 differs from the listing"), ExtractionError("broken")],
)
async def test_a_rejected_newest_version_removes_the_older_one_and_is_not_retried(
    ingestion: Ingestion,
    source: FakeDocumentSource,
    store: MemoryIndexStore,
    steps: FakeSteps,
    failure: Exception,
) -> None:
    source.versions = [item for item in source.versions if item.document_id == "DOC-B-KLIMA"]
    source.versions.remove(documents.listed("DOC-B-KLIMA", 2))
    await ingestion.run_once()
    source.versions.append(documents.listed("DOC-B-KLIMA", 2))
    if isinstance(failure, FileRejectedError):
        source.failures["DOC-B-KLIMA"] = failure
    else:
        steps.failures["DOC-B-KLIMA"] = failure

    report = await ingestion.run_once()
    downloads = len(source.downloads)
    again = await ingestion.run_once()

    assert report.documents("failed") == again.documents("failed") == ["DOC-B-KLIMA"]
    assert "DOC-B-KLIMA" not in store.indexed("ix-test")  # no outdated version 1 either
    assert len(source.downloads) == downloads  # not downloaded again until the file changes


async def test_an_unexpected_processing_error_fails_one_document_only(
    ingestion: Ingestion, store: MemoryIndexStore, steps: FakeSteps
) -> None:
    steps.failures["DOC-A-TEXTILE-UK"] = RuntimeError("bug")

    report = await ingestion.run_once()

    assert report.documents("failed") == ["DOC-A-TEXTILE-UK"]
    assert len(report.documents("indexed")) == len(NEWEST_APPROVED) - 1
    assert "DOC-A-TEXTILE-UK" not in store.indexed("ix-test")


async def test_an_unreachable_store_postpones_the_cycle_without_marking_the_index_ready(
    ingestion: Ingestion, source: FakeDocumentSource, store: MemoryIndexStore
) -> None:
    source.failures["DOC-A-HANDLING"] = DocumentStoreUnavailableError("timeout")

    with pytest.raises(DocumentStoreUnavailableError):
        await ingestion.run_once()

    assert store.ready == {}


async def test_an_index_version_cannot_change_its_components(
    store: MemoryIndexStore, source: FakeDocumentSource, clock: Clock
) -> None:
    await store.register(
        IndexVersion(name="ix-test", components={"other": "1"}, dimensions=384),
        datetime(2026, 1, 1, tzinfo=UTC),
    )
    ingestion = make_ingestion(source, store, FakeSteps("ix-test"), clock)

    with pytest.raises(IndexVersionConflictError):
        await ingestion.run_once()


async def test_a_lost_connection_is_tried_again_in_the_same_cycle(
    ingestion: Ingestion, source: FakeDocumentSource, monkeypatch: pytest.MonkeyPatch
) -> None:
    source.failures["DOC-A-HANDLING"] = DocumentStoreUnavailableError("timeout")
    download = source.download

    async def recovering(listed: ListedVersion) -> bytes:
        try:
            return await download(listed)
        finally:
            source.failures.clear()

    monkeypatch.setattr(source, "download", recovering)

    report = await ingestion.run_once()

    assert sorted(report.documents("indexed")) == sorted(NEWEST_APPROVED)


async def test_an_unreachable_file_does_not_hold_up_the_others(
    ingestion: Ingestion, source: FakeDocumentSource, store: MemoryIndexStore
) -> None:
    source.failures["DOC-A-HANDLING"] = DocumentStoreUnavailableError("timeout")
    with pytest.raises(DocumentStoreUnavailableError):
        await ingestion.run_once()
    assert len(store.indexed("ix-test")) == len(NEWEST_APPROVED) - 1
    source.failures.clear()

    report = await ingestion.run_once()

    assert report.outcomes == {"DOC-A-HANDLING": "indexed"}
    assert "ix-test" in store.ready


async def test_a_few_documents_are_indexed_at_once_but_masked_one_by_one(
    ingestion: Ingestion, steps: FakeSteps, monkeypatch: pytest.MonkeyPatch
) -> None:
    running = {"extract": 0, "mask": 0}
    most = dict(running)
    lock = threading.Lock()

    def counted(name: str) -> Callable[..., Any]:
        step = getattr(steps, name)

        def run(*arguments: Any) -> Any:
            with lock:
                running[name] += 1
                most[name] = max(most[name], running[name])
            time.sleep(0.02)
            result = step(*arguments)
            with lock:
                running[name] -= 1
            return result

        return run

    for name in running:
        monkeypatch.setattr(steps, name, counted(name))

    await ingestion.run_once()

    assert 1 < most["extract"] <= DOCUMENTS_AT_ONCE
    assert most["mask"] == 1


async def test_a_stopped_cycle_is_finished_by_the_next_one(
    ingestion: Ingestion, steps: FakeSteps, store: MemoryIndexStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    extract = steps.extract

    def stopping(data: bytes) -> ExtractedDocument:
        ingestion.stop()
        return extract(data)

    monkeypatch.setattr(steps, "extract", stopping)
    with pytest.raises(GraphDrained):
        await ingestion.run_once()
    finished = set(store.indexed("ix-test"))
    assert 1 <= len(finished) <= DOCUMENTS_AT_ONCE
    assert store.ready == {}
    monkeypatch.undo()

    report = await ingestion.run_once()

    assert set(report.documents("indexed")) == set(NEWEST_APPROVED) - finished


async def test_a_failure_never_logs_what_the_file_says(
    ingestion: Ingestion,
    steps: FakeSteps,
    captured_logs: list[MutableMapping[str, Any]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    steps.failures["DOC-A-HANDLING"] = RuntimeError("Call Olena Hrytsenko")

    await ingestion.run_once()

    (failed,) = [log for log in captured_logs if log["event"] == "document_failed"]
    assert (failed["step"], failed["error_type"]) == ("mask", "RuntimeError")
    assert "Olena" not in repr(captured_logs) + caplog.text


def test_the_documented_diagram_is_the_graph_that_runs() -> None:
    assert documented(build_sync_graph()) in ARCHITECTURE.read_text("utf-8")
