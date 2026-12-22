"""The steps that turn one PDF version into its index entry (ADR-0010); ``graph`` orders them.

extract (with layout, hidden text stripped), mask (restricted data, after flagging
instruction-like text), chunk by topic, embed. Masking numbers the values of each document
(``[PERSON_1]``) and keeps them sealed, so they can be shown to a reader of the document later,
never to the model (ADR-0019). Only ``extract`` returns unmasked text; what the later steps
return holds masked text, sealed values, vectors and counts only.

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
from typing import Any, Final, Self

import numpy as np

from exhibition_assistant.embedding import Embedder, Vectors
from exhibition_assistant.ingestion.chunking import Chunk, TopicChunker, Unit
from exhibition_assistant.ingestion.extract import ExtractedDocument, extract_pdf
from exhibition_assistant.ingestion.flags import HIDDEN_TEXT_REMOVED, text_flags
from exhibition_assistant.ingestion.source import ListedVersion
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

    @classmethod
    def of(cls, listed: ListedVersion) -> Self:
        if listed.approved_at is None:  # excluded by the plan; kept for the type checker
            msg = "only approved versions are indexed"
            raise ValueError(msg)
        return cls(
            document_id=listed.document_id,
            version=listed.version,
            title=listed.title,
            doc_type=listed.doc_type,
            venues=tuple(sorted(listed.venues)),
            language=listed.language,
            approved_at=listed.approved_at,
            sha256=listed.file.sha256,
        )


@dataclass(frozen=True, slots=True)
class MaskedDocument:
    source: SourceDocument
    title: str  # masked
    pages: int
    units: tuple[Unit, ...]  # masked
    masked: Mapping[str, int]  # entity type -> count
    hidden: Mapping[str, int]  # reason -> characters removed
    values: tuple[SealedPlaceholder, ...]  # sealed, one per numbered tag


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

    def extract(self, data: bytes) -> ExtractedDocument:
        """The visible text of a PDF; raises ExtractionError."""
        return extract_pdf(data)

    def mask(self, source: SourceDocument, extracted: ExtractedDocument) -> MaskedDocument:
        """Restricted data as tags, its values sealed; raises UnsupportedLanguageError."""
        counts: Counter[str] = Counter()
        values: list[Placeholder] = []  # numbered per document: one value, one tag
        units = []
        for block in extracted.blocks:
            # Flags look at the visible text before masking, so a masked address still counts.
            spans = self._masker.find(block.text, source.language)
            counts.update(entity for _, _, entity in spans)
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
        counts.update(title.found)
        hidden: Counter[str] = Counter()
        for item in extracted.hidden:
            hidden[item.reason] += item.characters
        return MaskedDocument(
            source=source,
            title=title.text,
            pages=extracted.pages,
            units=tuple(units),
            masked=dict(counts),
            hidden=dict(hidden),
            values=tuple(
                self._vault.seal(source.document_id, source.version, value) for value in values
            ),
        )

    def chunk(self, masked: MaskedDocument) -> tuple[Chunk, ...]:
        return tuple(self._chunker.chunk(list(masked.units)))

    def embed(self, masked: MaskedDocument, chunks: tuple[Chunk, ...]) -> IndexedDocument:
        embeddings = (
            self._embedder.embed_passages([embedding_text(masked.title, chunk) for chunk in chunks])
            if chunks
            else np.zeros((0, self._embedder.dimensions), dtype=np.float32)
        )
        flags = set().union(*(chunk.flags for chunk in chunks))
        if masked.hidden:
            flags.add(HIDDEN_TEXT_REMOVED)
        if not chunks:
            flags.add(NO_TEXT)
        return IndexedDocument(
            source=masked.source,
            title=masked.title,
            pages=masked.pages,
            flags=frozenset(flags),
            masked=masked.masked,
            hidden=masked.hidden,
            chunks=chunks,
            embeddings=embeddings,
            values=masked.values,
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
