"""The search index in Postgres: what the worker writes (see retrieval for the reads)."""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from exhibition_assistant.ingestion.pipeline import IndexedDocument, IndexVersion


class IndexVersionConflictError(RuntimeError):
    """An index version of this name exists with other components."""


@dataclass(frozen=True, slots=True)
class IndexedEntry:
    """What an index version holds for one document."""

    version: int
    file_sha256: str


class IndexStore(Protocol):
    async def register(self, index_version: IndexVersion, now: datetime) -> None: ...

    async def entries(self, index_version: str) -> dict[str, IndexedEntry]: ...

    async def venue_tags(self) -> dict[str, set[tuple[str, ...]]]:
        """Venues of every indexed document, across all index versions."""
        ...

    async def save(self, index_version: str, document: IndexedDocument, now: datetime) -> None:
        """Replace the document in this index version, in one transaction."""
        ...

    async def remove(
        self, document_ids: Collection[str], *, index_version: str | None = None
    ) -> int:
        """Delete documents from one index version, or from all of them."""
        ...

    async def set_venues(self, document_id: str, venues: Sequence[str]) -> None:
        """Retag a document in every index version."""
        ...

    async def mark_ready(self, index_version: str, now: datetime) -> None: ...


def vector_literal(vector: Sequence[float]) -> str:
    """pgvector's text form, e.g. ``[0.1,0.2]``."""
    return "[" + ",".join(f"{float(value):.8g}" for value in vector) + "]"


class PostgresIndexStore:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def register(self, index_version: IndexVersion, now: datetime) -> None:
        async with self._pool.connection() as connection:
            await connection.execute(
                """
                INSERT INTO app.index_versions (name, components, dimensions, created_at)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (name) DO NOTHING
                """,
                (
                    index_version.name,
                    Jsonb(dict(index_version.components)),
                    index_version.dimensions,
                    now,
                ),
            )
            cursor = await connection.execute(
                "SELECT components FROM app.index_versions WHERE name = %s",
                (index_version.name,),
            )
            row = await cursor.fetchone()
        if row is None or row[0] != dict(index_version.components):
            msg = f"index version {index_version.name} exists with other components"
            raise IndexVersionConflictError(msg)

    async def entries(self, index_version: str) -> dict[str, IndexedEntry]:
        async with self._pool.connection() as connection:
            cursor = await connection.execute(
                """
                SELECT document_id, version, file_sha256
                FROM app.indexed_documents WHERE index_version = %s
                """,
                (index_version,),
            )
            rows = await cursor.fetchall()
        return {row[0]: IndexedEntry(version=row[1], file_sha256=row[2]) for row in rows}

    async def venue_tags(self) -> dict[str, set[tuple[str, ...]]]:
        async with self._pool.connection() as connection:
            cursor = await connection.execute(
                "SELECT DISTINCT document_id, venues FROM app.indexed_documents"
            )
            rows = await cursor.fetchall()
        tags: dict[str, set[tuple[str, ...]]] = {}
        for document_id, venues in rows:
            tags.setdefault(document_id, set()).add(tuple(sorted(venues)))
        return tags

    async def save(self, index_version: str, document: IndexedDocument, now: datetime) -> None:
        source = document.source
        async with self._pool.connection() as connection, connection.transaction():
            await connection.execute(
                "DELETE FROM app.indexed_documents WHERE index_version = %s AND document_id = %s",
                (index_version, source.document_id),
            )
            await connection.execute(
                """
                INSERT INTO app.indexed_documents (
                    index_version, document_id, version, title, doc_type, language, venues,
                    approved_at, file_sha256, pages, flags, masked, hidden, indexed_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    index_version,
                    source.document_id,
                    source.version,
                    document.title,
                    source.doc_type,
                    source.language,
                    sorted(source.venues),
                    source.approved_at,
                    source.sha256,
                    document.pages,
                    sorted(document.flags),
                    Jsonb(dict(document.masked)),
                    Jsonb(dict(document.hidden)),
                    now,
                ),
            )
            async with connection.cursor() as cursor:
                await cursor.executemany(
                    """
                    INSERT INTO app.chunks (
                        index_version, document_id, ordinal, heading_path, page_start, page_end,
                        text, flags, embedding, sentence_starts, sentence_pages
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::vector, %s, %s)
                    """,
                    _chunk_rows(index_version, document),
                )
                if document.values:
                    await cursor.executemany(
                        """
                        INSERT INTO app.document_values (
                            index_version, document_id, tag, entity, sealed_value
                        ) VALUES (%s, %s, %s, %s, %s)
                        """,
                        [
                            (index_version, source.document_id, v.tag, v.entity, v.sealed_value)
                            for v in document.values
                        ],
                    )

    async def remove(
        self, document_ids: Collection[str], *, index_version: str | None = None
    ) -> int:
        if not document_ids:
            return 0
        async with self._pool.connection() as connection:
            if index_version is None:
                cursor = await connection.execute(
                    "DELETE FROM app.indexed_documents WHERE document_id = ANY(%s)",
                    (list(document_ids),),
                )
            else:
                cursor = await connection.execute(
                    """
                    DELETE FROM app.indexed_documents
                    WHERE index_version = %s AND document_id = ANY(%s)
                    """,
                    (index_version, list(document_ids)),
                )
            return cursor.rowcount

    async def set_venues(self, document_id: str, venues: Sequence[str]) -> None:
        async with self._pool.connection() as connection:
            await connection.execute(
                "UPDATE app.indexed_documents SET venues = %s WHERE document_id = %s",
                (sorted(venues), document_id),
            )

    async def mark_ready(self, index_version: str, now: datetime) -> None:
        async with self._pool.connection() as connection:
            await connection.execute(
                """
                UPDATE app.index_versions SET ready_at = COALESCE(ready_at, %s)
                WHERE name = %s
                """,
                (now, index_version),
            )


def _chunk_rows(index_version: str, document: IndexedDocument) -> list[tuple[object, ...]]:
    return [
        (
            index_version,
            document.source.document_id,
            chunk.ordinal,
            list(chunk.heading_path),
            chunk.page_start,
            chunk.page_end,
            chunk.text,
            sorted(chunk.flags),
            vector_literal(embedding.tolist()),
            list(chunk.sentence_starts),
            list(chunk.sentence_pages),
        )
        for chunk, embedding in zip(document.chunks, document.embeddings, strict=True)
    ]
