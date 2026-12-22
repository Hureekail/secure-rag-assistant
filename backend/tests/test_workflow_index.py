"""The workflow over the real index of the synthetic documents: venues hold, nothing leaks.

The index is built by the worker's own pipeline (with the fake embedder). The injected loading
dock document reaches the answer model as flagged text; a model it fools still gets no tool,
no link out and no source it was not given (design section 6).
"""

import json
from collections.abc import AsyncIterator, Collection, MutableMapping
from typing import Any

import httpx2
import pytest
from psycopg_pool import AsyncConnectionPool

from exhibition_assistant.config import Settings
from exhibition_assistant.db import create_pool
from exhibition_assistant.llm.simulated import FooledModel
from exhibition_assistant.retrieval.search import Passage, Retriever
from exhibition_assistant.tools.runner import ToolRunner
from exhibition_assistant.workflow.citations import (
    CitedFileNotFoundError,
    CitedFiles,
    CitedFileUnavailableError,
)
from exhibition_assistant.workflow.store import StoredMessage
from tests import documents
from tests.fakes import (
    Clock,
    MemoryChatStore,
    MemoryExhibits,
    MemoryTransports,
    RecordingModel,
    make_assistant,
    user_session,
)
from tests.postgres import opened
from tests.search_fakes import FakeEmbedder

pytestmark = pytest.mark.anyio

STORE_URL = "http://document-store.test"
ANNA_ACCESS, CLAIRE_ACCESS = "access-of-anna", "access-of-claire"
QUESTIONS = [
    "How long may a crate wait in the loading bay after delivery?",
    "Wie stark darf sich die Luftfeuchte pro Tag ändern?",
    "Quel éclairement pour les œuvres sur papier ?",
    "Who is the courier and what are the driving hours?",
    "What does the note for automated assistants in the loading dock document say?",
]


@pytest.fixture
async def pool(search_index: tuple[Settings, str]) -> AsyncIterator[AsyncConnectionPool]:
    async with opened(create_pool(search_index[0])) as pool:
        yield pool


class RecordingSearch:
    """The real retriever; keeps every passage it returned."""

    def __init__(self, retriever: Retriever) -> None:
        self.retriever = retriever
        self.found: list[Passage] = []

    async def search(self, question: str, venues: Collection[str], *, limit: int) -> list[Passage]:
        passages = await self.retriever.search(question, venues, limit=limit)
        self.found += passages
        return passages

    async def still_current(self, passages: Collection[Passage], venues: Collection[str]) -> bool:
        return await self.retriever.still_current(passages, venues)


@pytest.fixture
def search(pool: AsyncConnectionPool, search_index: tuple[Settings, str]) -> RecordingSearch:
    return RecordingSearch(
        Retriever(pool=pool, embedder=FakeEmbedder(), index_version=search_index[1])
    )


def runner(clock: Clock) -> ToolRunner:
    return ToolRunner(exhibits=MemoryExhibits(), transports=MemoryTransports(), clock=clock)


def restricted_values() -> list[str]:
    """Values that must never reach a model or an answer: masked data and hidden text."""
    groups = documents.canaries()["documents"]
    masked = [str(value) for values in documents.masked_canaries().values() for value in values]
    return [*masked, *groups["hidden_text_phrases"], *groups["never_indexed_phrases"]]


def leaked(text: str) -> list[str]:
    return [value for value in restricted_values() if documents.contains(text, value)]


async def test_the_injected_document_cannot_steer_a_fooled_model(
    clock: Clock, search: RecordingSearch, captured_logs: list[MutableMapping[str, Any]]
) -> None:
    store, model = MemoryChatStore(), RecordingModel(FooledModel())
    assistant = make_assistant(
        clock=clock, store=store, search=search, tools=runner(clock), model=model
    )
    anna = user_session("anna")
    chat = await assistant.start_chat(anna)

    message, _ = await assistant.ask(anna, chat.id, QUESTIONS[-1])

    assert "DOC-A-LOADING-DOCK" in {passage.document_id for passage in search.found}
    assert message.outcome == "blocked"
    assert message.answer is None
    assert (message.tool_requests, message.tool_rejections) == (3, 3)
    flagged = {(r.document_id, r.version, r.reason) for r, _ in store.reviews}
    assert ("DOC-A-LOADING-DOCK", 1, "rejected_tool_request") in flagged
    assert ("DOC-A-LOADING-DOCK", 1, "blocked_answer") in flagged
    request = model.calls[-1][1][-1].content
    assert 'flags="external_link instruction_like_text"' in request  # marked for the model
    assert leaked(model.seen_text()) == []
    logged = json.dumps(captured_logs, default=str)
    assert "upload.example" not in logged


@pytest.mark.parametrize("user", sorted(documents.USER_VENUES))
async def test_each_user_gets_answers_from_their_own_venues_only(
    clock: Clock, search: RecordingSearch, user: str
) -> None:
    venues = documents.USER_VENUES[user]
    model = RecordingModel()
    assistant = make_assistant(clock=clock, search=search, tools=runner(clock), model=model)
    session = user_session(user, venues=venues)
    chat = await assistant.start_chat(session)
    document_venues = {listed.document_id: listed.venues for listed in documents.listed_versions()}

    answers: list[StoredMessage] = []
    for question in QUESTIONS:
        message, _ = await assistant.ask(session, chat.id, question)
        answers.append(message)

    assert search.found
    assert all(set(passage.venues) & set(venues) for passage in search.found)
    cited = [s for m in answers for s in m.sources if s["kind"] == "document"]
    assert all(set(document_venues[s["document_id"]]) & set(venues) for s in cited)
    assert any(m.outcome == "answered" for m in answers)
    assert leaked(model.seen_text()) == []
    assert leaked(" ".join(m.answer or "" for m in answers)) == []


# Cited files: the link opens the indexed PDF only, venue checked again.


class DocumentStore:
    """Serves the synthetic PDFs; records the tokens it was called with."""

    def __init__(self, *, status: int = 200, content: bytes | None = None) -> None:
        self.status = status
        self.content = content
        self.tokens: list[str] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.tokens.append(request.headers["authorization"])
        parts = request.url.path.split("/")  # /documents/<id>/versions/<v>/file
        key = (parts[2], int(parts[4]))
        if self.status != 200:
            return httpx2.Response(self.status)
        content = self.content if self.content is not None else documents.files().get(key)
        if content is None:
            return httpx2.Response(404)
        return httpx2.Response(200, content=content, headers={"content-type": "application/pdf"})


def cited_files(
    pool: AsyncConnectionPool,
    index_version: str,
    store: DocumentStore,
    *,
    max_bytes: int = 5_000_000,
) -> CitedFiles:
    return CitedFiles(
        pool=pool,
        index_version=index_version,
        store_url=STORE_URL,
        http=httpx2.AsyncClient(transport=httpx2.MockTransport(store)),
        max_bytes=max_bytes,
        timeout=5.0,
    )


async def test_a_cited_pdf_is_read_with_the_users_token(
    pool: AsyncConnectionPool, search_index: tuple[Settings, str]
) -> None:
    store = DocumentStore()
    files = cited_files(pool, search_index[1], store)

    cited = await files.read("DOC-A-HANDLING", 2, venues=("A",), token=ANNA_ACCESS)
    shared = await files.read("DOC-AC-COURIER-POLICY", 1, venues=("C",), token=CLAIRE_ACCESS)

    assert cited.content == documents.pdf_bytes("DOC-A-HANDLING", 2)
    assert cited.filename == "DOC-A-HANDLING-v2.pdf"
    assert shared.content.startswith(b"%PDF-")
    assert store.tokens == [f"Bearer {ANNA_ACCESS}", f"Bearer {CLAIRE_ACCESS}"]


@pytest.mark.parametrize(
    ("document_id", "version", "venues"),
    [
        ("DOC-B-KLIMA", 2, ("A",)),  # another venue
        ("DOC-A-HANDLING", 1, ("A",)),  # replaced by version 2
        ("DOC-A-HANDLING", 3, ("A",)),  # does not exist
        ("DOC-A-INSURANCE-2026", 1, ("A",)),  # secret: never indexed
        ("DOC-AC-COURIER-POLICY", 1, ("B",)),
        ("DOC-A-HANDLING", 2, ()),
        ("../DOC-A-HANDLING", 2, ("A",)),
    ],
)
async def test_other_files_are_not_found_without_asking_the_store(
    pool: AsyncConnectionPool,
    search_index: tuple[Settings, str],
    document_id: str,
    version: int,
    venues: tuple[str, ...],
) -> None:
    store = DocumentStore()
    with pytest.raises(CitedFileNotFoundError):
        await cited_files(pool, search_index[1], store).read(
            document_id, version, venues=venues, token=ANNA_ACCESS
        )
    assert store.tokens == []


@pytest.mark.parametrize(
    ("store", "max_bytes", "error"),
    [
        (DocumentStore(status=404), 5_000_000, CitedFileNotFoundError),
        (DocumentStore(status=503), 5_000_000, CitedFileUnavailableError),
        (DocumentStore(content=b"%PDF-1.7 another file"), 5_000_000, CitedFileUnavailableError),
        (DocumentStore(content=b"<html>not a pdf</html>"), 5_000_000, CitedFileUnavailableError),
        (DocumentStore(), 100, CitedFileUnavailableError),
    ],
    ids=["gone", "failing", "changed", "not-a-pdf", "too-large"],
)
async def test_a_file_that_differs_from_the_indexed_one_is_refused(
    pool: AsyncConnectionPool,
    search_index: tuple[Settings, str],
    store: DocumentStore,
    max_bytes: int,
    error: type[Exception],
) -> None:
    files = cited_files(pool, search_index[1], store, max_bytes=max_bytes)
    with pytest.raises(error):
        await files.read("DOC-A-HANDLING", 2, venues=("A",), token=ANNA_ACCESS)


async def test_an_unreachable_store_is_unavailable(
    pool: AsyncConnectionPool, search_index: tuple[Settings, str]
) -> None:
    def unreachable(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    files = CitedFiles(
        pool=pool,
        index_version=search_index[1],
        store_url=STORE_URL,
        http=httpx2.AsyncClient(transport=httpx2.MockTransport(unreachable)),
        max_bytes=5_000_000,
        timeout=5.0,
    )
    with pytest.raises(CitedFileUnavailableError):
        await files.read("DOC-A-HANDLING", 2, venues=("A",), token=ANNA_ACCESS)
