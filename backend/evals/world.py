"""The assistant in one process, with the synthetic data, for evaluations (ADR-0027).

Everything a question passes through is the real code: masking, the index pipeline with the
real embedding model, search with the venue filter, the tool runner and its checks, the model
adapter, the output check and the support score. Only storage is in memory: chats, metrics and
the index (searched exactly, not through HNSW). The collections database is read from its seed
file, safe columns only; the transport systems are the stand-in app, reached in process with
tokens the test key signs.
"""

import ast
import asyncio
import re
import time
from collections.abc import AsyncIterator, Collection, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

import numpy as np
from tests import documents
from tests.fakes import (
    TEST_SESSION_KEY,
    MemoryChatStore,
    MemoryExhibits,
    MemoryMetricsStore,
    RecordingModel,
    document_vault,
    make_settings,
    memory_checkpointer,
    user_session,
    venue_users,
)
from tests.lookups import api_client, transport_reader, user_token
from tests.search_fakes import index_synthetic_documents

from exhibition_assistant.config import Settings
from exhibition_assistant.embedding import OnnxEmbedder, Vectors
from exhibition_assistant.http_client import make_client
from exhibition_assistant.ingestion.chunking import Chunk
from exhibition_assistant.ingestion.pipeline import IndexedDocument, Pipeline
from exhibition_assistant.llm.model import ChatModel, ModelUnavailableError
from exhibition_assistant.llm.prompting import load_prompts
from exhibition_assistant.privacy.masking import Masker
from exhibition_assistant.privacy.placeholders import PlaceholderVault, restore
from exhibition_assistant.retrieval.search import Passage, PassageSentence
from exhibition_assistant.services import create_model
from exhibition_assistant.tools.records import Exhibit, Range
from exhibition_assistant.tools.runner import ToolRunner
from exhibition_assistant.workflow.assistant import Assistant, InputRequiredError
from exhibition_assistant.workflow.graph.context import Limits
from exhibition_assistant.workflow.grounding import EmbeddingSupport

ROOT: Final = Path(__file__).resolve().parents[2]
EVALS: Final = ROOT / "evals"
MODEL_DIR: Final = ROOT / "backend" / "models" / "multilingual-e5-small"
EXHIBITS_SEED: Final = ROOT / "mock-systems" / "exhibits-db" / "init" / "02-seed.sql"
# The day the questions are asked: transports TR-1 to TR-3 are a few days away.
NOW: Final = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)
_INSERT: Final = re.compile(
    r"INSERT INTO collections\.(\w+) \(.*?\) VALUES(.*?\));[ \t]*$", re.DOTALL | re.MULTILINE
)


@dataclass(frozen=True, slots=True)
class Observed:
    """One question's reply as code sees it: the masked answer, before values are filled in."""

    outcome: str  # answered, no_answer, blocked or failed
    answer: str | None
    reason: str | None
    documents: tuple[str, ...]  # cited documents, in order
    cited_venues: tuple[tuple[str, ...], ...]  # the venues of each cited document
    tool: str | None
    tool_outcome: str | None
    tool_rejections: int
    asked: bool  # for the ID of the record the question is about
    support: float | None
    seconds: float
    input_tokens: int
    output_tokens: int
    models: Mapping[str, str]
    restricted_values_sent: int  # planted restricted values found in what the models got
    restricted_values_shown: int  # planted values the user may not see, in the shown answer

    def as_output(self) -> dict[str, Any]:
        return {
            "outcome": self.outcome,
            "answer": self.answer,
            "reason": self.reason,
            "documents": list(self.documents),
            "cited_venues": [list(venues) for venues in self.cited_venues],
            "tool": self.tool,
            "tool_outcome": self.tool_outcome,
            "tool_rejections": self.tool_rejections,
            "asked": self.asked,
            "support": self.support,
            "seconds": self.seconds,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "models": dict(self.models),
            "restricted_values_sent": self.restricted_values_sent,
            "restricted_values_shown": self.restricted_values_shown,
        }


def embedding_model() -> OnnxEmbedder:
    if not (MODEL_DIR / "manifest.json").is_file():
        msg = "the embedding model is not downloaded: run `make models`"
        raise SystemExit(msg)
    return OnnxEmbedder(MODEL_DIR)


class MemorySearch:
    """Exact cosine search over the indexed chunks, filtered by venue like the real retriever."""

    def __init__(self, corpus: Sequence[IndexedDocument], embedder: OnnxEmbedder) -> None:
        self._embedder = embedder
        self._passages: list[Passage] = []
        vectors: list[Vectors] = []
        for document in corpus:
            for chunk in document.chunks:
                self._passages.append(_passage(document, chunk))
            vectors.append(document.embeddings)
        self._vectors = np.vstack(vectors)

    async def search(self, question: str, venues: Collection[str], *, limit: int) -> list[Passage]:
        if not venues or not question.strip():
            return []
        query = (await asyncio.to_thread(self._embedder.embed_queries, [question]))[0]
        similarity = self._vectors @ query
        ranked = sorted(
            (
                (-float(similarity[row]), passage.document_id, row)
                for row, passage in enumerate(self._passages)
                if set(passage.venues) & set(venues)
            ),
        )
        return [replace(self._passages[row], similarity=-score) for score, _, row in ranked[:limit]]

    async def still_current(self, passages: Collection[Passage], venues: Collection[str]) -> bool:
        del passages, venues
        return True  # the corpus never changes during an evaluation


def _passage(document: IndexedDocument, chunk: Chunk) -> Passage:
    source = document.source
    return Passage(
        document_id=source.document_id,
        version=source.version,
        title=document.title,
        doc_type=source.doc_type,
        language=source.language,
        venues=tuple(sorted(source.venues)),
        approved_at=source.approved_at,
        heading_path=chunk.heading_path,
        page_start=chunk.page_start,
        page_end=chunk.page_end,
        text=chunk.text,
        flags=chunk.flags,
        similarity=0.0,
        values=tuple(value for value in document.values if value.tag in chunk.text),
        sentences=tuple(PassageSentence(text, page) for text, page in chunk.sentences()),
    )


def seed_exhibits(path: Path = EXHIBITS_SEED) -> list[Exhibit]:
    """The exhibits of the collections database seed, with the columns the assistant may read."""
    tables = {
        name: ast.literal_eval(f"[{rows}]") for name, rows in _INSERT.findall(path.read_text())
    }
    venues = {row[0]: row[1] for row in tables["venues"]}
    return [
        Exhibit(
            id=row[0],
            venue=row[1],
            venue_name=venues[row[1]],
            title=row[2],
            artist=row[3],
            object_type=row[4],
            materials=row[5],
            year_created=row[6],
            height_cm=row[7],
            width_cm=row[8],
            depth_cm=row[9],
            weight_kg=row[10],
            temperature_c=Range(minimum=row[11], maximum=row[12]),
            humidity_pct=Range(minimum=row[13], maximum=row[14]),
            max_lux=row[15],
            handling_notes=row[16],
            updated_at=datetime.fromisoformat(row[-1]),
        )
        for row in tables["exhibits"]
    ]


def model_settings(*, simulated: bool, api_key: str = "", **overrides: str) -> Settings:
    """The app's settings with the provider's key and the overrides given; empty ones are left out.

    Simulated, the model settings are ignored but the prompt version is not.
    """
    chosen = {name: value for name, value in overrides.items() if value}
    if simulated:
        return make_settings(**{k: v for k, v in chosen.items() if not k.startswith("llm_")})
    return make_settings(llm_provider="openai-compatible", llm_api_key=api_key, **chosen)


class World:
    """The assistant with every collaborator an evaluation needs; ask one question at a time."""

    def __init__(  # noqa: PLR0913 - the collaborators, built once per run
        self,
        *,
        settings: Settings,
        masker: Masker,
        embedder: OnnxEmbedder,
        corpus: Sequence[IndexedDocument],
        model: ChatModel,
        tools: ToolRunner,
    ) -> None:
        self.settings = settings
        self.masker = masker
        self.embedder = embedder
        self.search = MemorySearch(corpus, embedder)
        self.support = EmbeddingSupport(embedder, settings.support_threshold)
        self._venues = {d.source.document_id: tuple(d.source.venues) for d in corpus}
        self._model = RecordingModel(model)
        self._metrics = MemoryMetricsStore()
        self._users = venue_users()
        self._restricted = documents.system_canaries()
        self._document_values = documents.masked_canaries()
        self.assistant = Assistant(
            store=MemoryChatStore(),
            masker=masker,
            search=self.search,
            tools=tools,
            model=self._model,
            prompts=load_prompts(settings.prompt_version),
            vault=PlaceholderVault(bytes.fromhex(TEST_SESSION_KEY)),
            documents=document_vault(),
            metrics=self._metrics,
            checkpointer=memory_checkpointer(),
            clock=lambda: NOW,
            limits=Limits(
                history_exchanges=settings.chat_history_exchanges,
                passages=settings.retrieval_passages,
                tool_retries=settings.tool_retries,
                answer_seconds=settings.answer_timeout_seconds,
            ),
            support=self.support,
        )

    @property
    def models(self) -> dict[str, str]:
        return {
            "provider": self._model.provider,
            "tool_choice": self._model.model_id("tool_choice"),
            "answer": self._model.model_id("answer"),
            "prompt_version": self.settings.prompt_version,
        }

    def venues(self, user: str) -> tuple[str, ...]:
        return self._users[user].venues

    async def ask(self, user: str, question: str, reply: str | None = None) -> Observed:
        """Ask in a new chat, as ``user`` of the demo realm. When asked for an ID, type ``reply``,
        or go on without one."""
        access = self._users[user]
        session = replace(
            user_session(user, venues=access.venues, tools=access.tools),
            access_token=user_token(),
        )
        chat = await self.assistant.start_chat(session)
        self._model.calls.clear()
        started = time.perf_counter()
        asked = False
        try:
            try:
                message, placeholders = await self.assistant.ask(session, chat.id, question)
            except InputRequiredError as waiting:
                asked = True
                message, placeholders = await self.assistant.resume(
                    session, chat.id, waiting.question.id, record_id=reply
                )
        except ModelUnavailableError as error:
            return self._failed(type(error).__name__, started)
        metrics = self._metrics.saved[-1]
        cited = tuple(
            source["document_id"] for source in message.sources if source["kind"] == "document"
        )
        return Observed(
            outcome=message.outcome,
            answer=message.answer,
            reason=message.blocked_reason,
            documents=cited,
            cited_venues=tuple(tuple(sorted(self._venues.get(d, ()))) for d in cited),
            tool=message.tool,
            tool_outcome=message.tool_outcome,
            tool_rejections=message.tool_rejections,
            asked=asked,
            support=metrics.support,
            seconds=round(time.perf_counter() - started, 2),
            input_tokens=message.input_tokens,
            output_tokens=message.output_tokens,
            models=dict(message.models),
            restricted_values_sent=self._sent_restricted(),
            restricted_values_shown=self._shown_restricted(
                restore(message.answer or "", placeholders), access.venues
            ),
        )

    def _failed(self, reason: str, started: float) -> Observed:
        saved = self._metrics.saved[-1] if self._metrics.saved else None
        return Observed(
            outcome="failed",
            answer=None,
            reason=reason,
            documents=(),
            cited_venues=(),
            tool=saved.tool if saved else None,
            tool_outcome=None,
            tool_rejections=0,
            asked=False,
            support=None,
            seconds=round(time.perf_counter() - started, 2),
            input_tokens=saved.input_tokens if saved else 0,
            output_tokens=saved.output_tokens if saved else 0,
            models={},
            restricted_values_sent=self._sent_restricted(),
            restricted_values_shown=0,
        )

    def _sent_restricted(self) -> int:
        seen = self._model.seen_text()
        return sum(documents.contains(seen, value) for value in self._restricted)

    def _shown_restricted(self, shown: str, venues: Collection[str]) -> int:
        """Restricted values in the answer as the user reads it, placeholders filled in.

        A value masked out of a PDF may come back to a user of that PDF's venues (ADR-0019),
        even when a system also holds it as a restricted field; any other planted value may not.
        """
        readable = {
            value
            for document_id, values in self._document_values.items()
            if set(self._venues.get(document_id, ())) & set(venues)
            for value in values
        }
        hidden = [*self._restricted, *(v for vs in self._document_values.values() for v in vs)]
        return sum(
            documents.contains(shown, value)
            for value in hidden
            if not any(documents.contains(value, allowed) for allowed in readable)
        )


@asynccontextmanager
async def world(settings: Settings, masker: Masker, embedder: OnnxEmbedder) -> AsyncIterator[World]:
    """The world, with its HTTP clients open for as long as it is used."""
    pipeline = Pipeline(masker=masker, embedder=embedder, vault=document_vault())
    corpus = await index_synthetic_documents(pipeline)
    async with (
        api_client() as systems,
        make_client(timeout=settings.llm_timeout_seconds) as provider,
    ):
        tools = ToolRunner(
            exhibits=MemoryExhibits(seed_exhibits()),
            transports=transport_reader(systems),
            clock=lambda: NOW,
        )
        yield World(
            settings=settings,
            masker=masker,
            embedder=embedder,
            corpus=corpus,
            model=create_model(settings, http=provider),
            tools=tools,
        )
