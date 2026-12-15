"""One PDF version through the ingestion steps of ADR-0010, in order.

extract (with layout), strip hidden text, flag instruction-like text, mask restricted data,
chunk by topic, embed. Masking numbers the values of each document (``[PERSON_1]``) and keeps
them sealed, so they can be shown to a reader of the document later, never to the model
(ADR-0019). Nothing unmasked leaves this module: the result holds masked text, sealed values,
vectors and counts only.

The index version names everything the stored chunks depend on (extractor, masking rules and
models, chunker settings, embedding model). Changing any of them gives a new name, so the worker
builds a new index next to the old one instead of mixing the two (ADR-0013).
"""

import hashlib
import json
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, Protocol

import numpy as np

from exhibition_assistant.embedding import Embedder, Vectors
from exhibition_assistant.ingestion.chunking import Chunk, TopicChunker, Unit
from exhibition_assistant.ingestion.extract import extract_pdf
from exhibition_assistant.ingestion.flags import HIDDEN_TEXT_REMOVED, text_flags
from exhibition_assistant.privacy.masking import Masker
from exhibition_assistant.privacy.placeholders import (
    DocumentValueVault,
    Placeholder,
    SealedPlaceholder,
    assign,
)

# Bump when extraction, hidden-text or flag rules change: it is part of the index version.
EXTRACTOR_VERSION: Final = 1
# Bump when the form of masked text changes. 2: numbered tags, values sealed (ADR-0019).
TAGS_VERSION: Final = 2
NO_TEXT: Final = "no_text"


@dataclass(frozen=True, slots=True)
class SourceDocument:
    """One approved version, as the document store lists it."""

    document_id: str
    version: int
    title: str
    doc_type: str
    venues: tuple[str, ...]
    language: str
    approved_at: datetime
    sha256: str


@dataclass(frozen=True, slots=True)
class IndexedDocument:
    source: SourceDocument
    title: str  # masked
    pages: int
    flags: frozenset[str]
    masked: Mapping[str, int]  # entity type -> count
    hidden: Mapping[str, int]  # reason -> characters removed
    chunks: tuple[Chunk, ...]
    embeddings: Vectors  # one row per chunk
    values: tuple[SealedPlaceholder, ...] = ()  # sealed, one per numbered tag


@dataclass(frozen=True, slots=True)
class IndexVersion:
    name: str
    components: Mapping[str, Any]
    dimensions: int


class DocumentProcessor(Protocol):
    @property
    def index_version(self) -> IndexVersion: ...

    def process(self, source: SourceDocument, data: bytes) -> IndexedDocument: ...


class Pipeline:
    def __init__(
        self,
        *,
        masker: Masker,
        embedder: Embedder,
        vault: DocumentValueVault,
        chunker: TopicChunker | None = None,
    ) -> None:
        self._masker = masker
        self._embedder = embedder
        self._vault = vault
        self._chunker = chunker or TopicChunker(embedder)
        self._index_version = index_version_of(
            masker=masker.identity(), chunker=self._chunker.identity(), embedder=embedder
        )

    @property
    def index_version(self) -> IndexVersion:
        return self._index_version

    def process(self, source: SourceDocument, data: bytes) -> IndexedDocument:
        """Index one PDF; raises ExtractionError or UnsupportedLanguageError."""
        extracted = extract_pdf(data)
        masked_counts: Counter[str] = Counter()
        values: list[Placeholder] = []  # numbered per document: one value, one tag
        units = []
        for block in extracted.blocks:
            # Flags look at the visible text before masking, so a masked address still counts.
            spans = self._masker.find(block.text, source.language)
            masked_counts.update(entity for _, _, entity in spans)
            masked, new = assign(block.text, spans, values)
            values.extend(new)
            units.append(
                Unit(
                    kind=block.kind,
                    text=masked,
                    page=block.page,
                    level=block.level,
                    flags=text_flags(block.text),
                )
            )
        # Titles keep unnumbered tags: they label sources and are never filled in.
        title = self._masker.mask(source.title, source.language)
        masked_counts.update(title.found)
        chunks = tuple(self._chunker.chunk(units))
        embeddings = (
            self._embedder.embed_passages([embedding_text(title.text, chunk) for chunk in chunks])
            if chunks
            else np.zeros((0, self._embedder.dimensions), dtype=np.float32)
        )
        hidden: Counter[str] = Counter()
        for item in extracted.hidden:
            hidden[item.reason] += item.characters
        flags = set().union(*(chunk.flags for chunk in chunks))
        if hidden:
            flags.add(HIDDEN_TEXT_REMOVED)
        if not chunks:
            flags.add(NO_TEXT)
        return IndexedDocument(
            source=source,
            title=title.text,
            pages=extracted.pages,
            flags=frozenset(flags),
            masked=dict(masked_counts),
            hidden=dict(hidden),
            chunks=chunks,
            embeddings=embeddings,
            values=tuple(
                self._vault.seal(source.document_id, source.version, value) for value in values
            ),
        )


def embedding_text(title: str, chunk: Chunk) -> str:
    """The text embedded for a chunk: its document title and headings give it context."""
    return "\n".join(part for part in (title, " > ".join(chunk.heading_path), chunk.text) if part)


def index_version_of(
    *, masker: Mapping[str, str], chunker: Mapping[str, str], embedder: Embedder
) -> IndexVersion:
    components = {
        "extractor": str(EXTRACTOR_VERSION),
        "tags": str(TAGS_VERSION),
        "masker": dict(masker),
        "chunker": dict(chunker),
        "embedder": embedder.identity(),
    }
    canonical = json.dumps(components, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode()).hexdigest()[:12]
    return IndexVersion(name=f"ix-{digest}", components=components, dimensions=embedder.dimensions)


def serving_index_version(embedder: Embedder) -> IndexVersion:
    """The index version this build of the code writes and searches, with default settings.

    Computed without loading the masking models, so the API can name the index it searches.
    """
    return index_version_of(
        masker=Masker.identity(), chunker=TopicChunker(embedder).identity(), embedder=embedder
    )
