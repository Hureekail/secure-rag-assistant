"""Venue-scoped semantic search over the indexed PDF chunks (ADR-0009, ADR-0013).

PDF retrieval is not a tool the model chooses: the caller passes the user's question after
masking, it is embedded locally, and the nearest chunks are found by cosine distance (pgvector,
HNSW). Only the index version this build of the code writes is searched, so question and chunk
vectors always come from the same model. Each document is indexed at its newest approved
version only (ingestion.sync), so there is no version to choose here.

The venue filter is part of the SQL query: another venue's passages never leave the database.
Every row is checked again before it is returned, as a second line of defence. A passage carries
the sealed values of the placeholders in its text (ADR-0019); the workflow opens them, and only
the documents that passed both checks are asked for theirs.

A passage also carries its sentences (list items and table rows count as sentences), each with
its page, so an answer can cite one sentence and the reader sees exactly that text (ADR-0021).
"""

import asyncio
from collections.abc import Collection, Sequence
from dataclasses import replace
from datetime import datetime
from typing import Any, Final

import structlog
from psycopg_pool import AsyncConnectionPool
from pydantic.dataclasses import dataclass

from exhibition_assistant.embedding import Embedder
from exhibition_assistant.ingestion.chunking import pieces_of
from exhibition_assistant.ingestion.store import vector_literal
from exhibition_assistant.privacy.placeholders import TAG, SealedPlaceholder

logger = structlog.get_logger(__name__)

DEFAULT_LIMIT: Final = 5
MAX_LIMIT: Final = 20

_SEARCH: Final = """
    SELECT d.document_id, d.version, d.title, d.doc_type, d.language, d.venues, d.approved_at,
           c.heading_path, c.page_start, c.page_end, c.text, c.flags,
           1 - (c.embedding <=> %(query)s::vector) AS similarity,
           c.sentence_starts, c.sentence_pages
    FROM app.chunks AS c
    JOIN app.indexed_documents AS d
      ON d.index_version = c.index_version AND d.document_id = c.document_id
    WHERE c.index_version = %(index_version)s AND d.venues && %(venues)s::text[]
    ORDER BY c.embedding <=> %(query)s::vector, d.document_id, c.ordinal
    LIMIT %(limit)s
"""
_VALUES: Final = """
    SELECT document_id, tag, entity, sealed_value
    FROM app.document_values
    WHERE index_version = %(index_version)s AND document_id = ANY(%(documents)s)
"""


_CURRENT: Final = """
    SELECT document_id, version
    FROM app.indexed_documents
    WHERE index_version = %(index_version)s AND document_id = ANY(%(documents)s)
      AND venues && %(venues)s::text[]
"""


class IndexNotReadyError(RuntimeError):
    """The index version has not finished its first build yet; try again shortly."""


@dataclass(frozen=True, slots=True)
class PassageSentence:
    """A sentence, list item or table row of a passage, masked like the passage."""

    text: str
    page: int


@dataclass(frozen=True, slots=True)
class Passage:
    """One chunk of an approved document, with what a citation needs."""

    document_id: str
    version: int
    title: str
    doc_type: str
    language: str
    venues: tuple[str, ...]
    approved_at: datetime
    heading_path: tuple[str, ...]
    page_start: int
    page_end: int
    text: str  # masked at ingestion
    flags: frozenset[str]
    similarity: float  # cosine similarity, 1 is identical
    values: tuple[SealedPlaceholder, ...] = ()  # sealed values of the tags in the text
    sentences: tuple[PassageSentence, ...] = ()  # the text cut into sentences, in order

    def numbered(self) -> tuple[PassageSentence, ...]:
        """The sentences that answers cite as S1.1, S1.2 and so on: the whole text if none."""
        return self.sentences or (PassageSentence(self.text, self.page_start),)


class Retriever:
    def __init__(
        self,
        *,
        pool: AsyncConnectionPool,
        embedder: Embedder,
        index_version: str,
    ) -> None:
        self._pool = pool
        self._embedder = embedder
        self._index_version = index_version
        self._ready = False

    @property
    def index_version(self) -> str:
        return self._index_version

    async def search(
        self, question: str, venues: Collection[str], *, limit: int = DEFAULT_LIMIT
    ) -> list[Passage]:
        """The passages nearest to ``question`` among documents of ``venues``, nearest first.

        Raises IndexNotReadyError until the first build of the index version has finished.
        """
        allowed = sorted(set(venues))
        if not allowed or not question.strip():
            return []
        if not 1 <= limit <= MAX_LIMIT:
            msg = f"limit must be between 1 and {MAX_LIMIT}"
            raise ValueError(msg)
        await self._check_ready()
        vectors = await asyncio.to_thread(self._embedder.embed_queries, [question])
        parameters = {
            "query": vector_literal(vectors[0].tolist()),
            "index_version": self._index_version,
            "venues": allowed,
            "limit": limit,
        }
        async with self._pool.connection() as connection, connection.transaction():
            # With a filter, keep walking the HNSW graph until enough rows pass it, in order.
            await connection.execute("SET LOCAL hnsw.iterative_scan = strict_order")
            cursor = await connection.execute(_SEARCH, parameters)
            passages = self._checked(await cursor.fetchall(), allowed)
            if not any(TAG.search(passage.text) for passage in passages):
                return passages
            cursor = await connection.execute(
                _VALUES,
                {
                    "index_version": self._index_version,
                    "documents": sorted({passage.document_id for passage in passages}),
                },
            )
            sealed: dict[str, list[SealedPlaceholder]] = {}
            for document_id, tag, entity, value in await cursor.fetchall():
                sealed.setdefault(document_id, []).append(SealedPlaceholder(tag, entity, value))
        return [
            replace(
                passage,
                values=tuple(
                    value
                    for value in sealed.get(passage.document_id, ())
                    if value.tag in passage.text
                ),
            )
            for passage in passages
        ]

    async def still_current(self, passages: Collection[Passage], venues: Collection[str]) -> bool:
        """Whether each passage's document is still indexed, in that version and for ``venues``."""
        found = {(passage.document_id, passage.version) for passage in passages}
        if not found:
            return True
        async with self._pool.connection() as connection:
            cursor = await connection.execute(
                _CURRENT,
                {
                    "index_version": self._index_version,
                    "documents": sorted({document_id for document_id, _ in found}),
                    "venues": sorted(set(venues)),
                },
            )
            return found <= {(row[0], row[1]) for row in await cursor.fetchall()}

    @staticmethod
    def _checked(rows: Sequence[Sequence[Any]], allowed: Collection[str]) -> list[Passage]:
        """The rows as passages, each checked again against the user's venues."""
        passages = []
        for row in rows:
            passage = Passage(
                document_id=row[0],
                version=row[1],
                title=row[2],
                doc_type=row[3],
                language=row[4],
                venues=tuple(row[5]),
                approved_at=row[6],
                heading_path=tuple(row[7]),
                page_start=row[8],
                page_end=row[9],
                text=row[10],
                flags=frozenset(row[11]),
                similarity=float(row[12]),
                sentences=tuple(
                    PassageSentence(text, page)
                    for text, page in pieces_of(row[10], row[13], row[14], row[8])
                ),
            )
            if set(passage.venues).isdisjoint(allowed):
                logger.error("venue_filter_violation", document_id=passage.document_id)
                continue
            passages.append(passage)
        return passages

    async def _check_ready(self) -> None:
        if self._ready:
            return
        async with self._pool.connection() as connection:
            cursor = await connection.execute(
                "SELECT ready_at FROM app.index_versions WHERE name = %s",
                (self._index_version,),
            )
            row = await cursor.fetchone()
        if row is None or row[0] is None:
            msg = f"index {self._index_version} is still being built"
            raise IndexNotReadyError(msg)
        self._ready = True  # an index version, once ready, stays ready
