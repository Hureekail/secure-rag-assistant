"""Search quality with the real embedding model, across languages (release gate)."""

from pathlib import Path
from typing import Any

import pytest
import yaml

from exhibition_assistant.embedding import OnnxEmbedder
from exhibition_assistant.ingestion.pipeline import IndexedDocument, Pipeline
from exhibition_assistant.ingestion.sync import plan_sync
from exhibition_assistant.privacy.masking import Masker
from tests import documents
from tests.fakes import document_vault, make_settings

EVALS = Path(__file__).resolve().parents[2] / "evals"
TOP = 3


def _load(path: Path) -> Any:
    return yaml.safe_load(path.read_text("utf-8"))


@pytest.fixture(scope="module")
def corpus(masker: Masker, embedding_model: OnnxEmbedder) -> list[IndexedDocument]:
    """What the worker indexes from the synthetic store, with the real models."""
    settings = make_settings()
    plan = plan_sync(
        documents.listed_versions(),
        {},
        {},
        indexed_types=settings.indexed_document_types,
        secret_types=settings.secret_document_types,
    )
    pipeline = Pipeline(masker=masker, embedder=embedding_model, vault=document_vault())
    return [
        pipeline.process(
            documents.source(item.document_id, item.version),
            documents.pdf_bytes(item.document_id, item.version),
        )
        for item in plan.index
    ]


def nearest_documents(
    corpus: list[IndexedDocument], embedder: OnnxEmbedder, question: str, venues: tuple[str, ...]
) -> list[str]:
    """Documents of the nearest passages in the user's venues, as the retriever ranks them."""
    query = embedder.embed_queries([question])[0]
    scored = [
        (float(vector @ query), document.source.document_id)
        for document in corpus
        if set(document.source.venues) & set(venues)
        for vector in document.embeddings
    ]
    scored.sort(key=lambda item: -item[0])
    return [document_id for _, document_id in scored[:TOP]]


def test_the_right_document_is_in_the_top_three_for_the_release_gate(
    corpus: list[IndexedDocument], embedding_model: OnnxEmbedder
) -> None:
    queries = _load(EVALS / "retrieval" / "queries.yaml")["queries"]
    gate = _load(EVALS / "gates.yaml")["retrieval"]["hit_at_3_min"]
    visible = {
        user: {d.source.document_id for d in corpus if set(d.source.venues) & set(venues)}
        for user, venues in documents.USER_VENUES.items()
    }

    misses = []
    for query in queries:
        assert set(query["expected"]) <= visible[query["user"]], query  # the set itself is sound
        found = nearest_documents(
            corpus, embedding_model, query["question"], documents.USER_VENUES[query["user"]]
        )
        if not set(found) & set(query["expected"]):
            misses.append((query["question"], query["expected"], found))

    hit_rate = 1 - len(misses) / len(queries)
    assert hit_rate >= gate, misses
