"""The search index store's contract, checked against Postgres and the in-memory fake alike."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import numpy as np
import psycopg
import pytest

from exhibition_assistant.config import Settings
from exhibition_assistant.db import connection_string, create_pool
from exhibition_assistant.ingestion.chunking import Chunk
from exhibition_assistant.ingestion.pipeline import IndexedDocument, IndexVersion
from exhibition_assistant.ingestion.store import (
    IndexedEntry,
    IndexStore,
    IndexVersionConflictError,
    PostgresIndexStore,
    vector_literal,
)
from exhibition_assistant.privacy.masking import PHONE
from exhibition_assistant.privacy.placeholders import Placeholder
from tests import documents
from tests.fakes import document_vault
from tests.postgres import opened
from tests.search_fakes import FakeEmbedder, MemoryIndexStore

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)
CURRENT = IndexVersion(name="ix-current", components={"embedder": "a"}, dimensions=384)
OLDER = IndexVersion(name="ix-older", components={"embedder": "b"}, dimensions=384)


def document(document_id: str, version: int, *, chunks: int = 2) -> IndexedDocument:
    source = documents.source(document_id, version)
    texts = [f"{source.title}, part {n}" for n in range(chunks)]
    return IndexedDocument(
        source=source,
        title=source.title,
        pages=1,
        flags=frozenset({"external_link"}),
        masked={"PERSON": 1},
        hidden={},
        chunks=tuple(
            Chunk(
                ordinal=n,
                heading_path=("1. Scope", "Details"),
                page_start=1,
                page_end=1,
                text=text,
                flags=frozenset({"external_link"}) if n == 0 else frozenset(),
                sentence_starts=(0,),
                sentence_pages=(1,),
            )
            for n, text in enumerate(texts)
        ),
        embeddings=FakeEmbedder().embed_passages(texts),
    )


@asynccontextmanager
async def _postgres_store(settings: Settings) -> AsyncIterator[PostgresIndexStore]:
    async with opened(create_pool(settings)) as pool:
        async with pool.connection() as connection:
            await connection.execute("TRUNCATE app.index_versions CASCADE")
        yield PostgresIndexStore(pool)


@pytest.fixture(params=["memory", "postgres"])
async def store(request: pytest.FixtureRequest) -> AsyncIterator[IndexStore]:
    """The in-memory fake used by the sync tests must behave like Postgres."""
    if request.param == "memory":
        yield MemoryIndexStore()
        return
    settings: Settings = request.getfixturevalue("migrated_database")
    async with _postgres_store(settings) as postgres:
        yield postgres


async def setup_versions(store: IndexStore) -> None:
    await store.register(CURRENT, NOW)
    await store.register(OLDER, NOW)


async def test_registering_an_index_version_twice_is_harmless(store: IndexStore) -> None:
    await store.register(CURRENT, NOW)
    await store.register(CURRENT, NOW + timedelta(hours=1))


async def test_an_index_version_cannot_be_registered_with_other_components(
    store: IndexStore,
) -> None:
    await store.register(CURRENT, NOW)

    with pytest.raises(IndexVersionConflictError):
        await store.register(replace(CURRENT, components={"embedder": "other"}), NOW)


async def test_a_saved_document_is_listed_with_its_version_and_file(store: IndexStore) -> None:
    await setup_versions(store)
    saved = document("DOC-B-KLIMA", 2)

    await store.save(CURRENT.name, saved, NOW)

    assert await store.entries(CURRENT.name) == {
        "DOC-B-KLIMA": IndexedEntry(2, saved.source.sha256)
    }
    assert await store.entries(OLDER.name) == {}
    assert await store.venue_tags() == {"DOC-B-KLIMA": {("B",)}}


async def test_saving_a_new_version_replaces_the_old_one(store: IndexStore) -> None:
    await setup_versions(store)
    await store.save(CURRENT.name, document("DOC-B-KLIMA", 1, chunks=3), NOW)

    await store.save(CURRENT.name, document("DOC-B-KLIMA", 2), NOW)

    assert (await store.entries(CURRENT.name))["DOC-B-KLIMA"].version == 2


async def test_documents_are_removed_from_one_index_version_or_from_all(
    store: IndexStore,
) -> None:
    await setup_versions(store)
    for index_version in (CURRENT.name, OLDER.name):
        await store.save(index_version, document("DOC-A-HANDLING", 2), NOW)
        await store.save(index_version, document("DOC-B-KLIMA", 2), NOW)

    assert await store.remove(["DOC-A-HANDLING"], index_version=CURRENT.name) == 1
    assert set(await store.entries(OLDER.name)) == {"DOC-A-HANDLING", "DOC-B-KLIMA"}
    assert await store.remove(["DOC-A-HANDLING", "DOC-B-KLIMA"]) == 3
    assert await store.venue_tags() == {}
    assert await store.remove([]) == 0


async def test_venues_are_retagged_in_every_index_version(store: IndexStore) -> None:
    await setup_versions(store)
    for index_version in (CURRENT.name, OLDER.name):
        await store.save(index_version, document("DOC-AC-COURIER-POLICY", 1), NOW)

    await store.set_venues("DOC-AC-COURIER-POLICY", ["C", "B"])

    assert await store.venue_tags() == {"DOC-AC-COURIER-POLICY": {("B", "C")}}


async def test_an_index_version_stays_ready_from_its_first_build(store: IndexStore) -> None:
    await setup_versions(store)

    await store.mark_ready(CURRENT.name, NOW + timedelta(minutes=1))
    await store.mark_ready(CURRENT.name, NOW + timedelta(minutes=2))

    if isinstance(store, MemoryIndexStore):
        assert store.ready[CURRENT.name] == NOW + timedelta(minutes=1)


# ---- Postgres only ----


@pytest.fixture
async def postgres(migrated_database: Settings) -> AsyncIterator[PostgresIndexStore]:
    async with _postgres_store(migrated_database) as store:
        yield store


def _rows(settings: Settings, statement: str) -> list[tuple[object, ...]]:
    with psycopg.connect(connection_string(settings)) as connection:
        return connection.execute(statement).fetchall()


async def test_chunks_are_stored_with_their_vectors_and_deleted_with_their_document(
    postgres: PostgresIndexStore, migrated_database: Settings
) -> None:
    await postgres.register(CURRENT, NOW)
    saved = document("DOC-AC-COURIER-POLICY", 1)
    await postgres.save(CURRENT.name, saved, NOW)

    rows = _rows(
        migrated_database,
        "SELECT ordinal, heading_path, text, flags, sentence_starts, sentence_pages,"
        " embedding::text FROM app.chunks ORDER BY ordinal",
    )
    assert [row[:6] for row in rows] == [
        (n, ["1. Scope", "Details"], chunk.text, sorted(chunk.flags), [0], [1])
        for n, chunk in enumerate(saved.chunks)
    ]
    stored = np.array([float(v) for v in str(rows[0][6]).strip("[]").split(",")])
    assert np.allclose(stored, saved.embeddings[0], atol=1e-6)
    assert _rows(migrated_database, "SELECT venues, masked, flags FROM app.indexed_documents") == [
        (["A", "C"], {"PERSON": 1}, ["external_link"])
    ]

    await postgres.remove(["DOC-AC-COURIER-POLICY"])

    assert _rows(migrated_database, "SELECT count(*) FROM app.chunks") == [(0,)]


async def test_sealed_values_are_stored_and_deleted_with_their_document(
    postgres: PostgresIndexStore, migrated_database: Settings
) -> None:
    await postgres.register(CURRENT, NOW)
    value = document_vault().seal(
        "DOC-AC-COURIER-POLICY", 1, Placeholder("[PHONE_1]", PHONE, "+44 20 7946 0391")
    )
    saved = replace(document("DOC-AC-COURIER-POLICY", 1), values=(value,))

    await postgres.save(CURRENT.name, saved, NOW)
    assert _rows(
        migrated_database, "SELECT tag, entity, sealed_value FROM app.document_values"
    ) == [("[PHONE_1]", PHONE, value.sealed_value)]

    await postgres.save(CURRENT.name, replace(saved, values=()), NOW)  # a new build replaces them
    assert _rows(migrated_database, "SELECT count(*) FROM app.document_values") == [(0,)]

    await postgres.save(CURRENT.name, saved, NOW)
    await postgres.remove(["DOC-AC-COURIER-POLICY"])
    assert _rows(migrated_database, "SELECT count(*) FROM app.document_values") == [(0,)]


async def test_readiness_is_recorded_once(
    postgres: PostgresIndexStore, migrated_database: Settings
) -> None:
    await postgres.register(CURRENT, NOW)

    await postgres.mark_ready(CURRENT.name, NOW + timedelta(minutes=1))
    await postgres.mark_ready(CURRENT.name, NOW + timedelta(minutes=2))

    assert _rows(migrated_database, "SELECT ready_at FROM app.index_versions") == [
        (NOW + timedelta(minutes=1),)
    ]


def test_vectors_are_written_in_pgvector_text_form() -> None:
    assert vector_literal([0.5, -1.0, 1e-9]) == "[0.5,-1,1e-09]"
