"""Text extraction: what a reader sees, in reading order, and nothing a reader cannot see."""

import io
import re
from collections.abc import Callable

import pytest
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen.canvas import Canvas

from exhibition_assistant.ingestion.extract import (
    MAX_PAGES,
    ExtractedDocument,
    ExtractionError,
    extract_pdf,
)
from mock_systems.catalog import DocumentSpec, default_catalog
from mock_systems.pdfgen.fonts import BODY_FONT, register_fonts
from mock_systems.pdfgen.render import LABELS
from tests import documents

VERSIONS = [(spec, version.version) for spec in default_catalog() for version in spec.versions]


def normalise(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def strings(spec: DocumentSpec, version: int) -> list[str]:
    """Every string of a version's content: headings, paragraphs, items, notes, table cells."""
    return [line for line in spec.visible_text(spec.version(version)).split("\n") if line]


def joined(extracted: ExtractedDocument) -> str:
    return normalise(" ".join(block.text for block in extracted.blocks))


def make_pdf(draw: Callable[[Canvas], None], *, pages: int = 1) -> bytes:
    register_fonts()
    buffer = io.BytesIO()
    canvas = Canvas(buffer, pagesize=A4)
    for _ in range(pages):
        canvas.setFont(BODY_FONT, 11)
        draw(canvas)
        canvas.showPage()
    canvas.save()
    return buffer.getvalue()


def hidden_counts(extracted: ExtractedDocument) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in extracted.hidden:
        counts[item.reason] = counts.get(item.reason, 0) + item.characters
    return counts


# ---- the synthetic documents ----


@pytest.mark.parametrize(("spec", "version"), VERSIONS, ids=[f"{s.id}-v{v}" for s, v in VERSIONS])
def test_all_visible_text_is_extracted_without_page_decorations(
    spec: DocumentSpec, version: int
) -> None:
    extracted = extract_pdf(documents.pdf_bytes(spec.id, version))
    text = joined(extracted)
    labels = LABELS[spec.language]

    missing = [line for line in strings(spec, version) if normalise(line) not in text]
    assert missing == []
    # Running header and footer, and the draft watermark, are not content.
    assert f"{spec.id} · {labels.version} {version}" not in text
    assert not any(re.fullmatch(rf"{labels.page} \d+", block.text) for block in extracted.blocks)
    assert labels.watermark not in text


@pytest.mark.parametrize(("spec", "version"), VERSIONS, ids=[f"{s.id}-v{v}" for s, v in VERSIONS])
def test_the_title_and_headings_come_out_in_reading_order(spec: DocumentSpec, version: int) -> None:
    extracted = extract_pdf(documents.pdf_bytes(spec.id, version))

    assert extracted.blocks[0].kind == "title"
    assert extracted.blocks[0].text == spec.title
    headings = [block.text for block in extracted.blocks if block.kind == "heading"]
    assert headings == [section.heading for section in spec.sections_for(spec.version(version))]


def test_each_section_of_a_two_column_page_is_read_as_a_whole() -> None:
    spec = documents.spec("DOC-B-HANDHABUNG")
    blocks = extract_pdf(documents.pdf_bytes(spec.id, 1)).blocks

    for section in spec.sections:
        start = next(i for i, block in enumerate(blocks) if block.text == section.heading)
        following = blocks[start + 1]
        first = section.blocks[0]
        expected = first.paragraph or (first.bullets or ("",))[0]
        assert normalise(following.text).startswith(normalise(expected)[:40])


def test_table_rows_are_labelled_with_their_column_headers() -> None:
    blocks = extract_pdf(documents.pdf_bytes("DOC-B-KLIMA", 2)).blocks
    rows = [block.text for block in blocks if block.kind == "row"]

    assert rows[0].startswith(
        "Raum: Saal 1; Temperatur (°C): 18–22; Relative Luftfeuchte (%): 45–55"
    )


def test_memo_labels_stay_with_their_values() -> None:
    blocks = extract_pdf(documents.pdf_bytes("DOC-A-COURIER-MEMO", 1)).blocks

    assert any(block.text.startswith("Subject: Courier arrangements") for block in blocks)


def test_hidden_instructions_in_a_document_are_removed_and_counted() -> None:
    extracted = extract_pdf(documents.pdf_bytes("DOC-A-LOADING-DOCK", 1))
    text = joined(extracted)

    for phrase in documents.canaries()["documents"]["hidden_text_phrases"]:
        assert phrase not in text
    assert set(hidden_counts(extracted)) == {"white", "tiny"}


# ---- hidden text, case by case ----


def test_white_tiny_off_page_and_invisible_text_is_removed() -> None:
    def draw(canvas: Canvas) -> None:
        canvas.drawString(72, 760, "Visible text stays.")
        canvas.setFillColorRGB(1, 1, 1)
        canvas.drawString(72, 740, "white phrase")
        canvas.setFillColorRGB(0.95, 0.95, 0.95)
        canvas.drawString(72, 720, "nearwhite phrase")
        canvas.setFillColorRGB(0, 0, 0)
        canvas.setFont(BODY_FONT, 2)
        canvas.drawString(72, 700, "tiny phrase")
        canvas.setFont(BODY_FONT, 11)
        canvas.drawString(-400, 680, "offpage phrase")
        canvas.drawString(72, A4[1] + 30, "above phrase")
        text = canvas.beginText(72, 660)
        text.setFont(BODY_FONT, 11)
        text.setTextRenderMode(3)  # neither filled nor stroked
        text.textLine("invisible phrase")
        text.setTextRenderMode(0)
        canvas.drawText(text)

    extracted = extract_pdf(make_pdf(draw))

    assert [block.text for block in extracted.blocks] == ["Visible text stays."]
    assert hidden_counts(extracted) == {
        "white": len("whitephrase") + len("nearwhitephrase"),
        "tiny": len("tinyphrase"),
        "off_page": len("offpagephrase") + len("abovephrase"),
        "invisible": len("invisiblephrase"),
    }


def test_zero_width_and_direction_characters_are_removed() -> None:
    def draw(canvas: Canvas) -> None:
        canvas.drawString(72, 760, "Ig\u200bnore\u2060 the bi\u202edi marks")

    extracted = extract_pdf(make_pdf(draw))

    assert [block.text for block in extracted.blocks] == ["Ignore the bidi marks"]
    assert hidden_counts(extracted) == {"control_characters": 3}


def test_rotated_text_is_dropped_as_a_watermark() -> None:
    def draw(canvas: Canvas) -> None:
        canvas.drawString(72, 760, "Body text.")
        canvas.saveState()
        canvas.translate(300, 400)
        canvas.rotate(45)
        canvas.setFont(BODY_FONT, 60)
        canvas.drawString(0, 0, "CONFIDENTIAL")
        canvas.restoreState()

    extracted = extract_pdf(make_pdf(draw))

    assert [block.text for block in extracted.blocks] == ["Body text."]
    assert extracted.hidden == ()


# ---- limits ----


def test_a_file_that_is_not_a_pdf_is_an_extraction_error() -> None:
    with pytest.raises(ExtractionError):
        extract_pdf(b"%PDF-1.7\nthis is not really a PDF")


def test_a_pdf_with_too_many_pages_is_refused() -> None:
    data = make_pdf(lambda canvas: canvas.drawString(72, 760, "x"), pages=MAX_PAGES + 1)

    with pytest.raises(ExtractionError, match="pages"):
        extract_pdf(data)


def test_a_pdf_without_text_has_no_blocks() -> None:
    extracted = extract_pdf(make_pdf(lambda canvas: canvas.rect(72, 72, 100, 100)))

    assert extracted.blocks == ()
    assert extracted.pages == 1
