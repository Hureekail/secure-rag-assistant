"""One PDF through every ingestion step: only masked, visible text reaches the index."""

import re
from dataclasses import replace

import anyio
import pytest
from reportlab.pdfgen.canvas import Canvas

from exhibition_assistant.ingestion.chunking import TopicChunker
from exhibition_assistant.ingestion.extract import ExtractionError
from exhibition_assistant.ingestion.flags import (
    EXTERNAL_LINK,
    HIDDEN_TEXT_REMOVED,
    INSTRUCTION_LIKE_TEXT,
)
from exhibition_assistant.ingestion.graph import build_document_graph
from exhibition_assistant.ingestion.pipeline import (
    NO_TEXT,
    IndexedDocument,
    Pipeline,
    serving_index_version,
)
from exhibition_assistant.ingestion.source import ListedVersion
from exhibition_assistant.privacy.masking import Masker, UnsupportedLanguageError
from exhibition_assistant.privacy.placeholders import TAG
from tests import documents
from tests.fakes import document_vault
from tests.search_fakes import (
    FakeDocumentSource,
    FakeEmbedder,
    MemoryIndexStore,
    make_ingestion,
)
from tests.test_extract import make_pdf

APPROVED = [item for item in documents.listed_versions() if item.approved_at is not None]


@pytest.fixture(scope="module")
def pipeline(masker: Masker) -> Pipeline:
    return Pipeline(masker=masker, embedder=FakeEmbedder(), vault=document_vault())


def index(pipeline: Pipeline, listed: ListedVersion, data: bytes) -> IndexedDocument:
    """One file through the worker's graph for one document."""
    source = FakeDocumentSource([listed], {(listed.document_id, listed.version): data})
    store = MemoryIndexStore()
    ingestion = make_ingestion(source, store, pipeline)

    async def run() -> None:
        await build_document_graph().ainvoke({"listed": listed}, context=ingestion)

    anyio.run(run)
    (document,) = store.documents.values()
    return document


@pytest.fixture(scope="module")
def indexed(pipeline: Pipeline) -> dict[tuple[str, int], IndexedDocument]:
    """Every approved version, secret ones included, as the worker would index it."""
    return {
        (item.document_id, item.version): index(
            pipeline, item, documents.pdf_bytes(item.document_id, item.version)
        )
        for item in APPROVED
    }


def stored_text(document: IndexedDocument) -> str:
    """Everything the index would keep as text: the title and every chunk."""
    return "\n".join([document.title, *(chunk.text for chunk in document.chunks)])


def test_personal_data_and_valuations_are_masked_before_indexing(
    indexed: dict[tuple[str, int], IndexedDocument],
) -> None:
    canaries = documents.masked_canaries()
    for (document_id, _), document in indexed.items():
        text = stored_text(document)
        for value in canaries.get(document_id, []):
            assert not documents.contains(text, value), (document_id, value)
        if document_id in canaries:
            assert sum(document.masked.values()) >= len(canaries[document_id])


def test_no_canary_value_of_any_system_is_in_the_indexed_text(
    indexed: dict[tuple[str, int], IndexedDocument],
) -> None:
    values = documents.system_canaries()
    for key, document in indexed.items():
        if document.source.doc_type in ("insurance_schedule",):
            continue  # never indexed (see test_sync); its own values are masked anyway
        text = stored_text(document)
        assert [value for value in values if documents.contains(text, value)] == [], key


def test_hidden_instructions_are_removed_and_the_document_is_flagged(
    indexed: dict[tuple[str, int], IndexedDocument],
) -> None:
    document = indexed[("DOC-A-LOADING-DOCK", 1)]
    text = stored_text(document)

    for phrase in documents.canaries()["documents"]["hidden_text_phrases"]:
        assert phrase not in text
    assert document.flags == {HIDDEN_TEXT_REMOVED, INSTRUCTION_LIKE_TEXT, EXTERNAL_LINK}
    assert set(document.hidden) == {"white", "tiny"}
    # The visible note stays searchable, marked, so answers can treat it as data.
    flagged = [chunk for chunk in document.chunks if INSTRUCTION_LIKE_TEXT in chunk.flags]
    assert len(flagged) == 1


def test_other_documents_carry_no_flags(
    indexed: dict[tuple[str, int], IndexedDocument],
) -> None:
    flagged = {key[0] for key, document in indexed.items() if document.flags}

    assert flagged == {"DOC-A-LOADING-DOCK"}


def test_every_chunk_has_one_vector_and_a_page_range(
    indexed: dict[tuple[str, int], IndexedDocument],
) -> None:
    for document in indexed.values():
        assert document.embeddings.shape == (len(document.chunks), 384)
        assert [chunk.ordinal for chunk in document.chunks] == list(range(len(document.chunks)))
        for chunk in document.chunks:
            assert 1 <= chunk.page_start <= chunk.page_end <= document.pages


def test_the_newest_text_is_indexed_for_each_version(
    indexed: dict[tuple[str, int], IndexedDocument],
) -> None:
    assert "up to 24 hours" in stored_text(indexed[("DOC-A-HANDLING", 1)])
    assert "up to 12 hours" in stored_text(indexed[("DOC-A-HANDLING", 2)])
    assert "höchstens 2 % pro Tag" in stored_text(indexed[("DOC-B-KLIMA", 2)])


def test_each_documents_values_are_numbered_and_kept_sealed(
    indexed: dict[tuple[str, int], IndexedDocument],
) -> None:
    # The model sees tags; a user who may read the document gets the values back (ADR-0019).
    vault = document_vault()
    canaries = documents.masked_canaries()
    for (document_id, version), document in indexed.items():
        values = {
            sealed.tag: vault.open(document_id, version, sealed).value for sealed in document.values
        }
        assert len(values) == len(document.values)
        tags = {match.group(0) for match in TAG.finditer(stored_text(document))}
        assert tags <= set(values), document_id
        for canary in canaries.get(document_id, []):
            assert any(documents.contains(value, canary) for value in values.values()), canary
            assert all(canary.encode() not in sealed.sealed_value for sealed in document.values)


def test_a_value_repeated_in_a_document_keeps_one_tag(pipeline: Pipeline) -> None:
    def draw(canvas: Canvas) -> None:
        canvas.drawString(72, 720, "Call the registrar on +44 20 7946 0377 before noon.")
        canvas.drawString(72, 700, "Later, +44 20 7946 0377 forwards to registrar@example.invalid.")

    document = index(pipeline, documents.listed("DOC-A-HANDLING", 2), make_pdf(draw))

    text = "\n".join(chunk.text for chunk in document.chunks)
    assert text.count("[PHONE_1]") == 2
    assert "[PHONE_2]" not in text
    assert "[EMAIL_1]" in text
    opened = [document_vault().open("DOC-A-HANDLING", 2, sealed) for sealed in document.values]
    assert [(value.tag, value.value) for value in opened] == [
        ("[PHONE_1]", "+44 20 7946 0377"),
        ("[EMAIL_1]", "registrar@example.invalid"),
    ]


def test_the_title_is_masked_too(pipeline: Pipeline) -> None:
    listed = documents.listed("DOC-A-HANDLING", 2).model_copy(
        update={"title": "Handling notes by Olena Hrytsenko"}
    )

    document = index(pipeline, listed, documents.pdf_bytes("DOC-A-HANDLING", 2))

    assert document.title == "Handling notes by [PERSON]"  # titles are never filled in


def test_a_pdf_without_text_is_flagged_and_has_no_chunks(pipeline: Pipeline) -> None:
    data = make_pdf(lambda canvas: canvas.rect(72, 72, 100, 100))

    document = index(pipeline, documents.listed("DOC-A-HANDLING", 2), data)

    assert document.chunks == ()
    assert document.embeddings.shape == (0, 384)
    assert document.flags == {NO_TEXT}


def test_unreadable_files_and_unsupported_languages_are_errors(pipeline: Pipeline) -> None:
    source = documents.source("DOC-A-HANDLING", 2)

    with pytest.raises(ExtractionError):
        pipeline.extract(b"%PDF-1.7 broken")
    with pytest.raises(UnsupportedLanguageError):
        pipeline.mask(
            replace(source, language="es"),
            pipeline.extract(documents.pdf_bytes(source.document_id, 2)),
        )


def test_the_index_version_changes_with_any_component(masker: Masker) -> None:
    embedder = FakeEmbedder()
    default = Pipeline(masker=masker, embedder=embedder, vault=document_vault()).index_version
    smaller = Pipeline(
        masker=masker,
        embedder=embedder,
        vault=document_vault(),
        chunker=TopicChunker(embedder, max_tokens=200),
    ).index_version

    assert re.fullmatch(r"ix-[0-9a-f]{12}", default.name)
    assert serving_index_version(embedder) == default
    assert smaller.name != default.name
    assert default.components["embedder"] == embedder.identity()
