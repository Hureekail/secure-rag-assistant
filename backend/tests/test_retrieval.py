"""Venue-scoped search over the real index in Postgres, built from the synthetic documents."""

from collections.abc import AsyncIterator
from dataclasses import replace

import numpy as np
import pytest
import structlog
from psycopg_pool import AsyncConnectionPool

from exhibition_assistant.config import Settings
from exhibition_assistant.db import create_pool
from exhibition_assistant.privacy.placeholders import TAG
from exhibition_assistant.retrieval import search
from exhibition_assistant.retrieval.search import MAX_LIMIT, IndexNotReadyError, Retriever
from tests import documents
from tests.fakes import document_vault
from tests.postgres import opened
from tests.search_fakes import FakeEmbedder

pytestmark = pytest.mark.anyio

QUESTIONS = [
    "How long may a crate wait in the loading bay?",
    "Wie stark darf sich die Luftfeuchte pro Tag ändern?",
    "Quel éclairement pour les œuvres sur papier ?",
    "Who is the courier and what are the driving hours?",
]


@pytest.fixture
async def pool(search_index: tuple[Settings, str]) -> AsyncIterator[AsyncConnectionPool]:
    async with opened(create_pool(search_index[0])) as pool:
        yield pool


@pytest.fixture
def retriever(pool: AsyncConnectionPool, search_index: tuple[Settings, str]) -> Retriever:
    return Retriever(pool=pool, embedder=FakeEmbedder(), index_version=search_index[1])


@pytest.mark.parametrize("user", sorted(documents.USER_VENUES))
@pytest.mark.parametrize("question", QUESTIONS)
async def test_a_user_only_ever_gets_passages_of_their_venues(
    retriever: Retriever, user: str, question: str
) -> None:
    venues = documents.USER_VENUES[user]

    passages = await retriever.search(question, venues, limit=MAX_LIMIT)

    assert passages
    assert all(set(passage.venues) & set(venues) for passage in passages)


async def test_a_shared_document_is_found_by_both_of_its_venues(retriever: Retriever) -> None:
    question = "courier duties driving hours secure depots"

    for venues in (("A",), ("C",)):
        passages = await retriever.search(question, venues)
        assert passages[0].document_id == "DOC-AC-COURIER-POLICY"
    assert all(
        passage.document_id != "DOC-AC-COURIER-POLICY"
        for passage in await retriever.search(question, ("B",), limit=MAX_LIMIT)
    )


async def test_only_the_newest_approved_version_is_found(retriever: Retriever) -> None:
    handling = await retriever.search("crate wait loading bay hours", ("A",), limit=MAX_LIMIT)
    klima = await retriever.search("Luftfeuchte Tafelbilder pro Tag", ("B",), limit=MAX_LIMIT)
    texts = "\n".join(passage.text for passage in handling + klima)

    assert {(p.document_id, p.version) for p in handling if p.document_id == "DOC-A-HANDLING"} == {
        ("DOC-A-HANDLING", 2)
    }
    assert "up to 12 hours" in texts
    assert "up to 24 hours" not in texts  # version 1
    assert "up to 6 hours" not in texts  # version 3 is a draft
    assert "höchstens 2 % pro Tag" in texts
    assert "höchstens 5 % pro Tag" not in texts


async def test_secret_documents_and_hidden_text_are_not_in_the_index(
    pool: AsyncConnectionPool, retriever: Retriever
) -> None:
    async with pool.connection() as connection:
        cursor = await connection.execute(
            "SELECT document_id, doc_type FROM app.indexed_documents ORDER BY document_id"
        )
        indexed = await cursor.fetchall()
        cursor = await connection.execute(
            "SELECT text FROM app.chunks UNION ALL SELECT title FROM app.indexed_documents"
        )
        stored = "\n".join(row[0] for row in await cursor.fetchall())

    assert len(indexed) == 10
    assert ("DOC-A-INSURANCE-2026", "insurance_schedule") not in indexed
    assert [phrase for phrase in documents.forbidden_phrases() if phrase in stored] == []
    for values in documents.masked_canaries().values():
        assert [value for value in values if value in stored] == []
    passages = await retriever.search("insurance schedule policy number", ("A",), limit=20)
    assert all(p.document_id != "DOC-A-INSURANCE-2026" for p in passages)


async def test_a_passage_carries_the_sealed_values_of_its_placeholders(
    retriever: Retriever,
) -> None:
    # ADR-0019: values come only with passages that passed the venue filter.
    vault = document_vault()
    opened: dict[str, list[str]] = {}
    for venue in ("A", "B", "C"):
        for passage in await retriever.search("contact, phone, e-mail", (venue,), limit=20):
            tags = {match.group(0) for match in TAG.finditer(passage.text)}
            assert {sealed.tag for sealed in passage.values} == tags
            opened.setdefault(venue, []).extend(
                vault.open(passage.document_id, passage.version, sealed).value
                for sealed in passage.values
            )

    assert opened["B"]  # venue B's documents name people and numbers
    klima = documents.masked_canaries()["DOC-B-KLIMA"]
    others = opened.get("A", []) + opened.get("C", [])
    assert [c for c in klima for value in others if documents.contains(value, c)] == []


async def test_passages_are_ordered_by_similarity_and_carry_citations(
    retriever: Retriever,
) -> None:
    passages = await retriever.search("Wie lange bleiben Kisten geschlossen?", ("B",), limit=4)

    assert len(passages) == 4
    similarities = [passage.similarity for passage in passages]
    assert similarities == sorted(similarities, reverse=True)
    for passage in passages:
        assert passage.title
        assert 1 <= passage.page_start <= passage.page_end
        assert passage.approved_at.tzinfo is not None
        # ADR-0021: the sentences an answer cites, in order, each on a page of the passage.
        assert passage.sentences
        assert all(
            passage.page_start <= sentence.page <= passage.page_end
            for sentence in passage.sentences
        )
        assert " ".join(s.text for s in passage.sentences).split() == passage.text.split()


async def test_the_order_matches_an_exact_search(
    pool: AsyncConnectionPool, retriever: Retriever
) -> None:
    question = "lux limits for works on paper and textiles"
    async with pool.connection() as connection:
        cursor = await connection.execute(
            "SELECT c.document_id, c.ordinal, c.embedding::text FROM app.chunks c"
            " JOIN app.indexed_documents d USING (index_version, document_id)"
            " WHERE c.index_version = %s AND d.venues && %s::text[]",
            (retriever.index_version, ["A", "C"]),
        )
        rows = await cursor.fetchall()
    vectors = np.array([[float(v) for v in str(row[2]).strip("[]").split(",")] for row in rows])
    query = FakeEmbedder().embed_queries([question])[0]
    exact = np.argsort(-(vectors @ query), kind="stable")[:5]

    passages = await retriever.search(question, ("A", "C"), limit=5)

    assert [p.similarity for p in passages] == pytest.approx(
        [float(vectors[i] @ query) for i in exact], abs=1e-5
    )


async def test_no_venues_or_no_question_finds_nothing(retriever: Retriever) -> None:
    assert await retriever.search("crates", ()) == []
    assert await retriever.search("   ", ("A",)) == []


@pytest.mark.parametrize("limit", [0, MAX_LIMIT + 1])
async def test_a_limit_outside_the_range_is_refused(retriever: Retriever, limit: int) -> None:
    with pytest.raises(ValueError, match="limit"):
        await retriever.search("crates", ("A",), limit=limit)


async def test_rows_of_other_venues_are_dropped_even_if_the_query_returned_them(
    retriever: Retriever, monkeypatch: pytest.MonkeyPatch
) -> None:
    unfiltered = search._SEARCH.replace("AND d.venues && %(venues)s::text[]", "")
    assert unfiltered != search._SEARCH
    monkeypatch.setattr(search, "_SEARCH", unfiltered)

    with structlog.testing.capture_logs() as logs:
        passages = await retriever.search(
            "Kisten Luftfeuchte Beleuchtung Lux", ("B",), limit=MAX_LIMIT
        )

    assert passages
    assert all(passage.venues == ("B",) for passage in passages)
    assert any(log["event"] == "venue_filter_violation" for log in logs)


async def test_an_index_version_that_is_not_ready_cannot_be_searched(
    pool: AsyncConnectionPool,
) -> None:
    retriever = Retriever(pool=pool, embedder=FakeEmbedder(), index_version="ix-not-built")

    with pytest.raises(IndexNotReadyError):
        await retriever.search("crates", ("A",))


async def test_a_passage_is_current_while_its_version_is_indexed_for_the_venue(
    retriever: Retriever,
) -> None:
    passages = await retriever.search("How long may a crate wait in the loading bay?", ("A",))
    assert passages

    assert await retriever.still_current(passages, ("A",))
    assert await retriever.still_current([], ("A",))
    assert not await retriever.still_current(passages, ("B",))
    assert not await retriever.still_current(passages, ())
    replaced = replace(passages[0], version=passages[0].version + 1)
    assert not await retriever.still_current([*passages[1:], replaced], ("A",))
    withdrawn = replace(passages[0], document_id="DOC-A-WITHDRAWN")
    assert not await retriever.still_current([withdrawn], ("A",))
