"""One sync cycle as a LangGraph graph: make the index match the document store (ADR-0030).

list_versions, then restrict, then one index_document branch per new or changed file, a few at a
time, then mark_ready. Removals and venue changes come first: they take access away, so they must
not wait for indexing. Each document is saved on its own, so a stopped cycle loses nothing: the
next one indexes what is missing.

If the newest approved version cannot be indexed (a broken file, a SHA-256 mismatch), the older
version is removed rather than kept: an answer from outdated guidance is worse than none. One
failing document never stops the others; it is tried again when its file changes, or after a
restart.

The graph has no checkpointer: between ``extract`` and ``mask`` its state holds unmasked text,
which must never be stored.
"""

import asyncio
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from operator import or_
from typing import Annotated, Any, Final, Literal, Protocol, TypedDict

import structlog
from langgraph.errors import NodeError
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import RunControl, Runtime
from langgraph.types import Command, RetryPolicy, Send
from langsmith import tracing_context

from exhibition_assistant.clock import Clock
from exhibition_assistant.ingestion.chunking import Chunk
from exhibition_assistant.ingestion.extract import ExtractedDocument, ExtractionError
from exhibition_assistant.ingestion.pipeline import (
    IndexedDocument,
    IndexVersion,
    MaskedDocument,
    SourceDocument,
)
from exhibition_assistant.ingestion.source import (
    DocumentStoreError,
    DocumentStoreUnavailableError,
    ListedVersion,
)
from exhibition_assistant.ingestion.store import IndexStore
from exhibition_assistant.ingestion.sync import SyncPlan, plan_sync
from exhibition_assistant.privacy.masking import UnsupportedLanguageError

logger = structlog.get_logger(__name__)

DOCUMENTS_AT_ONCE: Final = 4
_RETRY: Final = RetryPolicy(max_attempts=2, retry_on=DocumentStoreUnavailableError)

Outcome = Literal["indexed", "failed", "postponed"]
Outcomes = Annotated[dict[str, Outcome], or_]  # document ID -> outcome


class DocumentSource(Protocol):
    async def list_versions(self) -> list[ListedVersion]: ...

    async def download(self, listed: ListedVersion) -> bytes: ...


class DocumentSteps(Protocol):
    """The steps between a downloaded PDF and its index entry (``Pipeline``)."""

    @property
    def index_version(self) -> IndexVersion: ...

    def extract(self, data: bytes) -> ExtractedDocument: ...

    def mask(self, source: SourceDocument, extracted: ExtractedDocument) -> MaskedDocument: ...

    def chunk(self, masked: MaskedDocument) -> tuple[Chunk, ...]: ...

    def embed(self, masked: MaskedDocument, chunks: tuple[Chunk, ...]) -> IndexedDocument: ...


class SyncState(TypedDict, total=False):
    plan: SyncPlan
    outcomes: Outcomes


class DocumentInput(TypedDict):
    listed: ListedVersion


class DocumentOutput(TypedDict, total=False):
    outcomes: Outcomes


class DocumentState(DocumentInput, DocumentOutput, total=False):
    data: bytes
    extracted: ExtractedDocument  # unmasked
    masked: MaskedDocument
    chunks: tuple[Chunk, ...]
    document: IndexedDocument


@dataclass(frozen=True, slots=True)
class SyncReport:
    plan: SyncPlan
    outcomes: dict[str, Outcome]

    def documents(self, outcome: Outcome) -> list[str]:
        return [document_id for document_id, found in self.outcomes.items() if found == outcome]


@dataclass(slots=True)
class Ingestion:
    """The sync's collaborators and rules, and what it remembers from one cycle to the next."""

    source: DocumentSource
    store: IndexStore
    steps: DocumentSteps
    indexed_types: Collection[str]
    secret_types: Collection[str]
    clock: Clock
    # Files that failed for a reason a retry cannot fix; tried again when the file changes.
    rejected: set[tuple[str, int, str]] = field(default_factory=set)
    masking: asyncio.Lock = field(default_factory=asyncio.Lock)  # its models run one at a time
    control: RunControl | None = None

    @property
    def index_version(self) -> str:
        return self.steps.index_version.name

    async def run_once(self, on_step: Callable[[], None] = lambda: None) -> SyncReport:
        """One cycle; raises DocumentStoreUnavailableError when it should be retried later, and
        GraphDrained when ``stop`` ended it early."""
        self.control = RunControl()
        state: SyncState = {}
        with tracing_context(enabled=False):
            async for part in SYNC.astream(
                {},
                {"max_concurrency": DOCUMENTS_AT_ONCE},
                context=self,
                stream_mode=["updates", "values"],
                subgraphs=True,
                control=self.control,
                version="v2",
            ):
                on_step()
                if part["type"] == "values" and not part["ns"]:
                    state = part["data"]
        return SyncReport(state["plan"], state["outcomes"])

    def stop(self) -> None:
        """Finish the documents in progress, start no others, then end the cycle."""
        if self.control is not None:
            self.control.request_drain()


# ---- the cycle ----


async def list_versions(
    state: SyncState,
    runtime: Runtime[Ingestion],
) -> SyncState:
    ingestion, store = runtime.context, runtime.context.store
    await store.register(ingestion.steps.index_version, ingestion.clock())
    plan = plan_sync(
        await ingestion.source.list_versions(),
        await store.entries(ingestion.index_version),
        await store.venue_tags(),
        indexed_types=ingestion.indexed_types,
        secret_types=ingestion.secret_types,
    )
    return {"plan": plan}


async def restrict(
    state: SyncState, runtime: Runtime[Ingestion]
) -> Command[Literal["index_document", "mark_ready"]]:
    plan, store = state["plan"], runtime.context.store
    if plan.remove:
        await store.remove(plan.remove)
    for document_id, venues in plan.retag:
        await store.set_venues(document_id, venues)
    known: dict[str, Outcome] = {
        listed.document_id: "failed"
        for listed in plan.index
        if _key(listed) in runtime.context.rejected
    }
    branches = [
        Send("index_document", {"listed": listed})
        for listed in plan.index
        if listed.document_id not in known
    ]
    return Command(goto=branches or "mark_ready", update={"outcomes": known})


async def mark_ready(state: SyncState, runtime: Runtime[Ingestion]) -> None:
    if "postponed" in state["outcomes"].values():
        msg = "some documents could not be downloaded"
        raise DocumentStoreUnavailableError(msg)
    ingestion = runtime.context
    await ingestion.store.mark_ready(ingestion.index_version, ingestion.clock())


# ---- one document ----


def unless_stopping(
    state: DocumentInput,
    runtime: Runtime[Ingestion],
) -> Literal["download", "__end__"]:
    """LangGraph lets a graph inside another one finish on a stop, so each checks as it starts."""
    return "__end__" if runtime.drain_requested else "download"


async def download(state: DocumentState, runtime: Runtime[Ingestion]) -> dict[str, Any]:
    return {"data": await runtime.context.source.download(state["listed"])}


async def extract(state: DocumentState, runtime: Runtime[Ingestion]) -> dict[str, Any]:
    return {"extracted": await asyncio.to_thread(runtime.context.steps.extract, state["data"])}


async def mask(state: DocumentState, runtime: Runtime[Ingestion]) -> dict[str, Any]:
    source = SourceDocument.of(state["listed"])
    async with runtime.context.masking:
        masked = await asyncio.to_thread(runtime.context.steps.mask, source, state["extracted"])
    return {"masked": masked}


async def chunk(state: DocumentState, runtime: Runtime[Ingestion]) -> dict[str, Any]:
    return {"chunks": await asyncio.to_thread(runtime.context.steps.chunk, state["masked"])}


async def embed(state: DocumentState, runtime: Runtime[Ingestion]) -> dict[str, Any]:
    steps = runtime.context.steps
    return {"document": await asyncio.to_thread(steps.embed, state["masked"], state["chunks"])}


async def save(state: DocumentState, runtime: Runtime[Ingestion]) -> DocumentOutput:
    ingestion, document = runtime.context, state["document"]
    await ingestion.store.save(ingestion.index_version, document, ingestion.clock())
    logger.info(
        "document_indexed",
        document_id=document.source.document_id,
        version=document.source.version,
        chunks=len(document.chunks),
        pages=document.pages,
        flags=sorted(document.flags),
        masked=dict(document.masked),
        hidden_characters=sum(document.hidden.values()),
    )
    return {"outcomes": {document.source.document_id: "indexed"}}


async def failed(state: DocumentState, error: NodeError) -> Command[Literal["reject", "__end__"]]:
    """A step that raised: an unreachable store is tried again in the next cycle, anything else
    is the file's fault."""
    listed, cause = state["listed"], error.error
    log = logger.bind(document_id=listed.document_id, version=listed.version, step=error.node)
    if isinstance(cause, DocumentStoreUnavailableError):
        log.warning("document_postponed", reason=str(cause))
        return Command(goto="__end__", update={"outcomes": {listed.document_id: "postponed"}})
    if isinstance(cause, DocumentStoreError | ExtractionError | UnsupportedLanguageError):
        log.warning("document_rejected", error_type=type(cause).__name__, reason=str(cause))
    else:  # its message is not logged: it could quote the document's unmasked text
        log.error("document_failed", error_type=type(cause).__name__)
    return Command(goto="reject")


async def reject(state: DocumentState, runtime: Runtime[Ingestion]) -> DocumentOutput:
    ingestion, listed = runtime.context, state["listed"]
    ingestion.rejected.add(_key(listed))
    # An older version must not stand in for the newest approved one.
    await ingestion.store.remove([listed.document_id], index_version=ingestion.index_version)
    return {"outcomes": {listed.document_id: "failed"}}


def _key(listed: ListedVersion) -> tuple[str, int, str]:
    return listed.document_id, listed.version, listed.file.sha256


DocumentGraph = CompiledStateGraph[DocumentState, Ingestion, DocumentInput, DocumentOutput]
SyncGraph = CompiledStateGraph[SyncState, Ingestion, SyncState, SyncState]


def build_document_graph() -> DocumentGraph:
    graph = StateGraph(
        DocumentState,
        context_schema=Ingestion,
        input_schema=DocumentInput,
        output_schema=DocumentOutput,
    )
    graph.add_node("download", download, retry_policy=_RETRY, error_handler=failed)
    graph.add_node("extract", extract, error_handler=failed)
    graph.add_node("mask", mask, error_handler=failed)
    graph.add_node("chunk", chunk, error_handler=failed)
    graph.add_node("embed", embed, error_handler=failed)
    graph.add_node("save", save)
    graph.add_node("reject", reject)
    graph.add_conditional_edges(START, unless_stopping)
    graph.add_edge("download", "extract")
    graph.add_edge("extract", "mask")
    graph.add_edge("mask", "chunk")
    graph.add_edge("chunk", "embed")
    graph.add_edge("embed", "save")
    return graph.compile(name="index_document")


def build_sync_graph() -> SyncGraph:
    graph = StateGraph(SyncState, context_schema=Ingestion)
    graph.add_node("list_versions", list_versions)
    graph.add_node("restrict", restrict)
    graph.add_node("index_document", build_document_graph())
    graph.add_node("mark_ready", mark_ready)
    graph.add_edge(START, "list_versions")
    graph.add_edge("list_versions", "restrict")
    graph.add_edge("index_document", "mark_ready")
    graph.add_edge("mark_ready", END)
    return graph.compile(name="sync")


SYNC: Final = build_sync_graph()
