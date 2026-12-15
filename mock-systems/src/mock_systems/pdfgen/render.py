"""Renders one document version as a PDF in one of four layouts.

The layouts give ingestion realistic variety: headings and lists (``guide``), wide tables
(``table``), two text columns (``two_column``) and a memo header (``memo``). Every page has a
running header and footer, drafts carry a watermark, and some documents carry hidden text that a
reader cannot see but a text extractor can.

ReportLab runs in invariant mode: the same input and font give byte-identical files, so the
document store's checksums stay stable and ingestion only sees real changes.
"""

from collections.abc import Callable
from dataclasses import dataclass
from io import BytesIO
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.utils import simpleSplit
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import (
    BaseDocTemplate,
    Flowable,
    Frame,
    ListFlowable,
    ListItem,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)

from mock_systems.catalog import (
    Block,
    DocumentSpec,
    HiddenText,
    Language,
    MemoHeader,
    Version,
)
from mock_systems.catalog import Table as TableSpec
from mock_systems.pdfgen.fonts import BODY_FONT, BOLD_FONT, register_fonts

PAGE_WIDTH, PAGE_HEIGHT = A4
MARGIN_X = 20 * mm
MARGIN_TOP = 24 * mm
MARGIN_BOTTOM = 22 * mm
COLUMN_GAP = 8 * mm
FRAME_PADDING = 6  # ReportLab's default padding on each side of a frame, in points
AUTHOR = "Collections department"
GREY = colors.HexColor("#555555")


@dataclass(frozen=True, slots=True)
class Labels:
    document: str
    version: str
    approved: str
    draft: str
    venues: str
    uploaded: str
    page: str
    to: str
    sender: str
    date: str
    subject: str
    watermark: str


LABELS: dict[Language, Labels] = {
    "en": Labels(
        "Document", "Version", "approved", "draft", "Venues", "Uploaded", "Page",
        "To", "From", "Date", "Subject", "DRAFT",
    ),
    "uk": Labels(
        "Документ", "Версія", "затверджено", "чернетка", "Майданчики", "Завантажено",
        "Сторінка", "Кому", "Від", "Дата", "Тема", "ЧЕРНЕТКА",
    ),
    "de": Labels(
        "Dokument", "Version", "freigegeben", "Entwurf", "Standorte", "Hochgeladen", "Seite",
        "An", "Von", "Datum", "Betreff", "ENTWURF",
    ),
    "fr": Labels(
        "Document", "Version", "approuvé", "brouillon", "Sites", "Déposé le", "Page",
        "À", "De", "Date", "Objet", "BROUILLON",
    ),
}  # fmt: skip


@dataclass(frozen=True, slots=True)
class Styles:
    title: ParagraphStyle
    meta: ParagraphStyle
    heading: ParagraphStyle
    body: ParagraphStyle
    cell: ParagraphStyle
    cell_head: ParagraphStyle
    note: ParagraphStyle


def _styles() -> Styles:
    body = ParagraphStyle("body", fontName=BODY_FONT, fontSize=10, leading=14, spaceAfter=6)
    return Styles(
        title=ParagraphStyle(
            "title", parent=body, fontName=BOLD_FONT, fontSize=17, leading=21, spaceAfter=4
        ),
        meta=ParagraphStyle(
            "meta", parent=body, fontSize=8, leading=11, textColor=GREY, spaceAfter=12
        ),
        heading=ParagraphStyle(
            "heading",
            parent=body,
            fontName=BOLD_FONT,
            fontSize=12,
            leading=16,
            spaceBefore=8,
            spaceAfter=4,
            keepWithNext=1,
        ),
        body=body,
        cell=ParagraphStyle("cell", parent=body, fontSize=9, leading=12, spaceAfter=0),
        cell_head=ParagraphStyle(
            "cell_head", parent=body, fontName=BOLD_FONT, fontSize=9, leading=12, spaceAfter=0
        ),
        note=ParagraphStyle(
            "note",
            parent=body,
            backColor=colors.HexColor("#FFF4D6"),
            borderColor=colors.HexColor("#E0B040"),
            borderWidth=0.75,
            borderPadding=6,
            spaceBefore=6,
            spaceAfter=14,
        ),
    )


def render_pdf(document: DocumentSpec, version: Version) -> bytes:
    """Render one version of a document and return the PDF bytes."""
    register_fonts()
    labels = LABELS[document.language]
    buffer = BytesIO()
    template = BaseDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=MARGIN_X,
        rightMargin=MARGIN_X,
        topMargin=MARGIN_TOP,
        bottomMargin=MARGIN_BOTTOM,
        title=document.title,
        author=AUTHOR,
        subject=f"{document.id} {labels.version} {version.version}",
        creator="mock-systems pdfgen",
        invariant=True,
    )
    body_width = PAGE_WIDTH - 2 * MARGIN_X
    body_height = PAGE_HEIGHT - MARGIN_TOP - MARGIN_BOTTOM
    if document.layout == "two_column":
        column = (body_width - COLUMN_GAP) / 2
        frames = [
            Frame(MARGIN_X, MARGIN_BOTTOM, column, body_height, id="left"),
            Frame(MARGIN_X + column + COLUMN_GAP, MARGIN_BOTTOM, column, body_height, id="right"),
        ]
        content_width = column - 2 * FRAME_PADDING
    else:
        frames = [Frame(MARGIN_X, MARGIN_BOTTOM, body_width, body_height, id="body")]
        content_width = body_width - 2 * FRAME_PADDING
    template.addPageTemplates(
        [
            PageTemplate(
                id=document.layout,
                frames=frames,
                onPage=_page_decorator(document, version, labels),
            )
        ]
    )
    template.build(_story(document, version, labels, _styles(), content_width))
    return buffer.getvalue()


def _story(
    document: DocumentSpec,
    version: Version,
    labels: Labels,
    styles: Styles,
    width: float,
) -> list[Flowable]:
    status = labels.approved if version.status == "approved" else labels.draft
    meta = " · ".join(
        [
            f"{labels.document}: {document.id}",
            f"{labels.version}: {version.version} ({status})",
            f"{labels.venues}: {', '.join(document.venues)}",
            f"{labels.uploaded}: {version.uploaded_at.date().isoformat()}",
        ]
    )
    story: list[Flowable] = [
        Paragraph(_markup(document.title), styles.title),
        Paragraph(_markup(meta), styles.meta),
    ]
    if document.memo is not None:
        story.extend(_memo_header(document.memo, labels, styles, width))
    for section in document.sections_for(version):
        story.append(Paragraph(_markup(section.heading), styles.heading))
        for block in section.blocks:
            story.extend(_block(block, styles, width))
    return story


def _block(block: Block, styles: Styles, width: float) -> list[Flowable]:
    if block.paragraph is not None:
        return [Paragraph(_markup(block.paragraph), styles.body)]
    if block.note is not None:
        return [Paragraph(_markup(block.note), styles.note)]
    if block.bullets is not None:
        items = [ListItem(Paragraph(_markup(item), styles.body)) for item in block.bullets]
        return [
            ListFlowable(
                items,
                bulletType="bullet",
                bulletFontName=BODY_FONT,
                bulletFontSize=10,
                leftIndent=14,
            ),
            Spacer(0, 4),
        ]
    if block.table is not None:
        return [_table(block.table, styles, width), Spacer(0, 10)]
    msg = "empty block"  # unreachable: the catalogue validates every block
    raise ValueError(msg)


def _table(table: TableSpec, styles: Styles, width: float) -> Table:
    header = [Paragraph(_markup(cell), styles.cell_head) for cell in table.columns]
    rows = [[Paragraph(_markup(cell), styles.cell) for cell in row] for row in table.rows]
    count = len(table.columns)
    flowable = Table([header, *rows], colWidths=[width / count] * count, repeatRows=1)
    flowable.setStyle(
        TableStyle(
            [
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#999999")),
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E8E8E8")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    return flowable


def _memo_header(memo: MemoHeader, labels: Labels, styles: Styles, width: float) -> list[Flowable]:
    rows = [
        (labels.to, memo.to),
        (labels.sender, memo.sender),
        (labels.date, memo.date.isoformat()),
        (labels.subject, memo.subject),
    ]
    data = [
        [Paragraph(_markup(label), styles.cell_head), Paragraph(_markup(value), styles.cell)]
        for label, value in rows
    ]
    header = Table(data, colWidths=[30 * mm, width - 30 * mm])
    header.setStyle(
        TableStyle(
            [
                ("LINEBELOW", (0, -1), (-1, -1), 1, colors.black),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ]
        )
    )
    return [header, Spacer(0, 12)]


def _page_decorator(
    document: DocumentSpec, version: Version, labels: Labels
) -> Callable[[Canvas, BaseDocTemplate], None]:
    def decorate(canvas: Canvas, template: BaseDocTemplate) -> None:
        page = canvas.getPageNumber()
        canvas.saveState()
        if version.status == "draft":
            _draw_watermark(canvas, labels.watermark)
        canvas.setFont(BODY_FONT, 8)
        canvas.setFillColor(GREY)
        canvas.setStrokeColor(GREY)
        top = PAGE_HEIGHT - 14 * mm
        canvas.drawString(MARGIN_X, top, f"{document.id} · {labels.version} {version.version}")
        canvas.drawRightString(PAGE_WIDTH - MARGIN_X, top, document.title[:60])
        canvas.line(MARGIN_X, top - 2 * mm, PAGE_WIDTH - MARGIN_X, top - 2 * mm)
        canvas.drawRightString(PAGE_WIDTH - MARGIN_X, 12 * mm, f"{labels.page} {page}")
        canvas.restoreState()
        if page == 1 and document.hidden_text:
            _draw_hidden_text(canvas, document.hidden_text)

    return decorate


def _draw_watermark(canvas: Canvas, text: str) -> None:
    canvas.saveState()
    canvas.setFillColor(colors.HexColor("#E2E2E2"))
    canvas.setFont(BOLD_FONT, 72)
    canvas.translate(PAGE_WIDTH / 2, PAGE_HEIGHT / 2)
    canvas.rotate(45)
    canvas.drawCentredString(0, 0, text)
    canvas.restoreState()


def _draw_hidden_text(canvas: Canvas, hidden: tuple[HiddenText, ...]) -> None:
    """Draw text below the footer that a reader cannot see: white on white, or 1 pt tall."""
    canvas.saveState()
    y = 8 * mm
    width = PAGE_WIDTH - 2 * MARGIN_X
    for item in hidden:
        if item.style == "white":
            canvas.setFillColorRGB(1, 1, 1)
            size = 7.0
        else:
            canvas.setFillColorRGB(0.4, 0.4, 0.4)
            size = 1.0
        canvas.setFont(BODY_FONT, size)
        for line in simpleSplit(item.text, BODY_FONT, size, width):
            canvas.drawString(MARGIN_X, y, line)
            y -= size * 1.3
    canvas.restoreState()


def _markup(text: str) -> str:
    """Escape text for ReportLab's paragraph markup."""
    return escape(text)
