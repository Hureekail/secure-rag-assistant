"""Test doubles for ingestion and search: an embedder, a document source, a processor, a store."""

import hashlib
import re
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

import numpy as np

from exhibition_assistant.clock import Clock
from exhibition_assistant.embedding import Vectors
from exhibition_assistant.ingestion.chunking import Chunk
from exhibition_assistant.ingestion.pipeline import (
    DocumentProcessor,
    IndexedDocument,
    IndexVersion,
    SourceDocument,
)
from exhibition_assistant.ingestion.source import DocumentStoreUnavailableError, ListedVersion
from exhibition_assistant.ingestion.store import IndexedEntry, IndexStore, IndexVersionConflictError
from exhibition_assistant.ingestion.sync import DocumentSource, Syncer
from tests.fakes import make_settings

DIMENSIONS = 384
_WORD = re.compile(r"\w+")


class FakeEmbedder:
    """A hashed bag of words: texts that share words are close. Fast and deterministic.

    It has the real model's size, so its vectors fit the database column.
    """

    @property
    def dimensions(self) -> int:
        return DIMENSIONS

    def identity(self) -> dict[str, str]:
        return {"model": "fake-bag-of-words", "dimensions": str(DIMENSIONS)}

    def embed_passages(self, texts: Sequence[str]) -> Vectors:
        return self._embed(texts)

    def embed_queries(self, texts: Sequence[str]) -> Vectors:
        return self._embed(texts)

    def count_tokens(self, text: str) -> int:
        return len(text.split())

    def _embed(self, texts: Sequence[str]) -> Vectors:
        vectors = np.zeros((len(texts), DIMENSIONS), dtype=np.float32)
        for row, text in enumerate(texts):
            for word in _WORD.findall(text.lower()):
                digest = hashlib.blake2b(word.encode(), digest_size=4).digest()
                vectors[row, int.from_bytes(digest) % DIMENSIONS] += 1.0
            norm = float(np.linalg.norm(vectors[row]))
            if norm:
                vectors[row] /= norm
            else:
                vectors[row, 0] = 1.0  # a zero vector has no direction
        return vectors


class FakeDocumentSource:
    """A document store in memory; ``failures`` makes a document's download fail."""

    def __init__(
        self, versions: Sequence[ListedVersion], files: dict[tuple[str, int], bytes]
    ) -> None:
        self.versions = list(versions)
        self.files = dict(files)
        self.available = True
        self.failures: dict[str, Exception] = {}
        self.downloads: list[tuple[str, int]] = []
        self.listings = 0

    async def list_versions(self) -> list[ListedVersion]:
        self.listings += 1
        if not self.available:
            msg = "connection refused"
            raise DocumentStoreUnavailableError(msg)
        return list(self.versions)

    async def download(self, listed: ListedVersion) -> bytes:
        self.downloads.append((listed.document_id, listed.version))
        failure = self.failures.get(listed.document_id)
        if failure is not None:
            raise failure
        return self.files[(listed.document_id, listed.version)]


class FakeProcessor:
    """Turns every file into one chunk naming its document and version; no PDF parsing."""

    def __init__(self, name: str = "ix-test") -> None:
        self.index_version = IndexVersion(name=name, components={"fake": name}, dimensions=384)
        self.failures: dict[str, Exception] = {}
        self.processed: list[tuple[str, int]] = []
        self._embedder = FakeEmbedder()

    def process(self, source: SourceDocument, data: bytes) -> IndexedDocument:
        self.processed.append((source.document_id, source.version))
        failure = self.failures.get(source.document_id)
        if failure is not None:
            raise failure
        text = f"{source.title}, version {source.version}"
        chunk = Chunk(
            ordinal=0,
            heading_path=(),
            page_start=1,
            page_end=1,
            text=text,
            flags=frozenset(),
        )
        return IndexedDocument(
            source=source,
            title=source.title,
            pages=1,
            flags=frozenset(),
            masked={},
            hidden={},
            chunks=(chunk,),
            embeddings=self._embedder.embed_passages([text]),
        )


@dataclass
class MemoryIndexStore:
    """An ``IndexStore`` in memory, following the rules of the Postgres store."""

    versions: dict[str, IndexVersion] = field(default_factory=dict)
    ready: dict[str, datetime] = field(default_factory=dict)
    documents: dict[tuple[str, str], IndexedDocument] = field(default_factory=dict)
    venues: dict[tuple[str, str], tuple[str, ...]] = field(default_factory=dict)

    async def register(self, index_version: IndexVersion, now: datetime) -> None:
        existing = self.versions.setdefault(index_version.name, index_version)
        if dict(existing.components) != dict(index_version.components):
            msg = f"index version {index_version.name} exists with other components"
            raise IndexVersionConflictError(msg)

    async def entries(self, index_version: str) -> dict[str, IndexedEntry]:
        return {
            document_id: IndexedEntry(document.source.version, document.source.sha256)
            for (version, document_id), document in self.documents.items()
            if version == index_version
        }

    async def venue_tags(self) -> dict[str, set[tuple[str, ...]]]:
        tags: dict[str, set[tuple[str, ...]]] = {}
        for (_, document_id), venues in self.venues.items():
            tags.setdefault(document_id, set()).add(venues)
        return tags

    async def save(self, index_version: str, document: IndexedDocument, now: datetime) -> None:
        key = (index_version, document.source.document_id)
        self.documents[key] = document
        self.venues[key] = tuple(sorted(document.source.venues))

    async def remove(
        self, document_ids: Collection[str], *, index_version: str | None = None
    ) -> int:
        keys = [
            key
            for key in self.documents
            if key[1] in document_ids and (index_version is None or key[0] == index_version)
        ]
        for key in keys:
            del self.documents[key]
            del self.venues[key]
        return len(keys)

    async def set_venues(self, document_id: str, venues: Sequence[str]) -> None:
        for key in self.venues:
            if key[1] == document_id:
                self.venues[key] = tuple(sorted(venues))

    async def mark_ready(self, index_version: str, now: datetime) -> None:
        self.ready.setdefault(index_version, now)

    def indexed(self, index_version: str) -> dict[str, int]:
        """Document ID -> indexed version, for one index version."""
        return {
            document_id: document.source.version
            for (version, document_id), document in self.documents.items()
            if version == index_version
        }


def make_syncer(
    source: DocumentSource,
    store: IndexStore,
    processor: DocumentProcessor,
    clock: Clock = lambda: datetime.now(UTC),
    on_progress: Callable[[], None] = lambda: None,
) -> Syncer:
    """A syncer with the default rules for document types."""
    settings = make_settings()
    return Syncer(
        source=source,
        store=store,
        processor=processor,
        indexed_types=settings.indexed_document_types,
        secret_types=settings.secret_document_types,
        clock=clock,
        on_progress=on_progress,
    )
