"""Text extraction from PDFs, with layout (ADR-0010, steps 1 and 2).

Each page's characters are read with their font size, weight, colour and position (pdfplumber),
and the reading order a person sees is rebuilt:

- Characters a reader cannot see are removed and reported: white or near-white text, text
  smaller than 4 pt, text outside the page, text drawn in the invisible rendering mode, and
  zero-width or bidirectional control characters.
- Rotated text (watermarks) and running headers and footers are dropped.
- Two-column pages are read column by column.
- Ruled tables become one line per row, each cell labelled with its column header.
- Headings are recognised by font size and weight.

Known limits: text hidden under an opaque shape, or clipped away, is not detected; pages are
assumed to have a white background.
"""

import io
import re
import threading
import unicodedata
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

import pdfplumber
import pypdfium2
import pypdfium2.raw as pdfium_raw
from pdfplumber.page import Page

from exhibition_assistant.characters import INVISIBLE, is_control

BlockKind = Literal["title", "heading", "paragraph", "item", "row"]
HiddenReason = Literal["white", "tiny", "off_page", "invisible", "control_characters"]

_PDFIUM_LOCK = threading.Lock()
MAX_PAGES = 300
MIN_VISIBLE_SIZE = 4.0
# Relative luminance at or above which text is treated as invisible on a white page.
WHITE_LUMINANCE = 0.92
HEADER_BAND = 0.075  # running headers sit in the top 7.5 % of the page ...
FOOTER_BAND = 0.93  # ... and footers below 93 % of its height
LINE_TOLERANCE = 2.0
ROTATION_TOLERANCE = 0.01
MIN_GUTTER_WIDTH = 12.0
MAX_LABEL_WORDS = 3
BULLETS = frozenset("•◦▪‣·–-*")  # noqa: RUF001 - the en dash is a bullet too
_PAGE_NUMBER = re.compile(r"^\D{0,12}\d{1,4}(\s*(/|of|von|de|з|із)\s*\d{1,4})?$", re.IGNORECASE)
_SPACES = re.compile(r"\s+")
# A table cell line that ends inside an e-mail address (no dot after the @ yet, or a trailing dot
# or hyphen) continues on the next line without a space.
_UNFINISHED_ADDRESS = re.compile(r"\S+@(?:[^\s.]*|\S*[.\-])$")


class ExtractionError(Exception):
    """The file is not a readable PDF, or exceeds the limits."""


@dataclass(frozen=True, slots=True)
class Block:
    """A unit of visible text in reading order."""

    kind: BlockKind
    text: str
    page: int
    level: int = 0  # headings: 1 for the largest section headings, 2 for the next size, ...


@dataclass(frozen=True, slots=True)
class HiddenText:
    """Characters removed from one page because a reader cannot see them."""

    reason: HiddenReason
    page: int
    characters: int


@dataclass(frozen=True, slots=True)
class ExtractedDocument:
    pages: int
    blocks: tuple[Block, ...]
    hidden: tuple[HiddenText, ...]


@dataclass(slots=True)
class _Line:
    text: str
    page: int
    x0: float
    x1: float
    top: float
    bottom: float
    size: float
    bold: bool
    bullet: bool = False
    rows: tuple[str, ...] | None = None  # set for a table, which is placed like a line


@dataclass(slots=True)
class _PageText:
    number: int
    height: float
    lines: list[_Line] = field(default_factory=list)


def extract_pdf(data: bytes) -> ExtractedDocument:
    """Visible text of a PDF as blocks, plus a report of the hidden text removed."""
    with _PDFIUM_LOCK:
        invisible = _invisible_text_boxes(data)
    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            if len(pdf.pages) > MAX_PAGES:
                msg = f"more than {MAX_PAGES} pages"
                raise ExtractionError(msg)
            hidden: list[HiddenText] = []
            pages = [
                _read_page(page, invisible.get(page.page_number, ()), hidden) for page in pdf.pages
            ]
            page_count = len(pdf.pages)
    except ExtractionError:
        raise
    except Exception as error:  # pdfminer raises many unrelated types on broken files
        msg = f"unreadable PDF: {type(error).__name__}"
        raise ExtractionError(msg) from error
    body_size = _body_size(line for page in pages for line in page.lines)
    for page in pages:
        page.lines = [
            line for line in page.lines if not _is_running_header(line, page.height, body_size)
        ]
    blocks = tuple(_blocks(pages, body_size))
    return ExtractedDocument(pages=page_count, blocks=blocks, hidden=tuple(hidden))


# ---- hidden text ----


def _invisible_text_boxes(data: bytes) -> dict[int, tuple[tuple[float, float, float, float], ...]]:
    """Bounding boxes (PDF coordinates) of text drawn in the invisible rendering mode, per page."""
    boxes: dict[int, list[tuple[float, float, float, float]]] = {}
    try:
        document = pypdfium2.PdfDocument(data)
    except pypdfium2.PdfiumError as error:
        msg = f"unreadable PDF: {type(error).__name__}"
        raise ExtractionError(msg) from error
    try:
        for index in range(min(len(document), MAX_PAGES)):
            page = document[index]
            for item in page.get_objects(filter=[pdfium_raw.FPDF_PAGEOBJ_TEXT]):
                mode = pdfium_raw.FPDFTextObj_GetTextRenderMode(item.raw)
                if mode == pdfium_raw.FPDF_TEXTRENDERMODE_INVISIBLE:
                    boxes.setdefault(index + 1, []).append(tuple(item.get_bounds()))
            page.close()
    finally:
        document.close()
    return {page: tuple(found) for page, found in boxes.items()}


def _luminance(color: Any) -> float | None:
    """Relative luminance of a fill colour in a device colour space; None if unknown."""
    if not isinstance(color, tuple | list) or not all(isinstance(c, int | float) for c in color):
        return None
    values = [float(c) for c in color]
    match len(values):
        case 1:
            return values[0]
        case 3:
            red, green, blue = values
        case 4:
            *cyan_magenta_yellow, black = values
            red, green, blue = ((1 - c) * (1 - black) for c in cyan_magenta_yellow)
        case _:
            return None
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _is_control(text: str) -> bool:
    """Zero-width, direction and C0/C1 control characters (a glyph a font maps to NUL, too)."""
    return any(c in INVISIBLE or (is_control(c) and not c.isspace()) for c in text)


def _hidden_reason(
    char: dict[str, Any],
    page: Page,
    invisible: Sequence[tuple[float, float, float, float]],
) -> HiddenReason | None:
    if _is_control(char["text"]):
        return "control_characters"
    if float(char["size"]) < MIN_VISIBLE_SIZE:
        return "tiny"
    x, y = _centre(char)
    if not (0 <= x <= page.width and 0 <= y <= page.height):
        return "off_page"
    luminance = _luminance(char.get("non_stroking_color"))
    if luminance is not None and luminance >= WHITE_LUMINANCE:
        return "white"
    pdf_y = page.height - y
    for left, bottom, right, top in invisible:
        if left - 1 <= x <= right + 1 and bottom - 1 <= pdf_y <= top + 1:
            return "invisible"
    return None


def _is_horizontal(char: dict[str, Any]) -> bool:
    """Text on a level baseline, left to right; rotated text such as a watermark is not."""
    matrix = char.get("matrix")
    if not matrix:
        return bool(char.get("upright", True))
    a, b, c, d = (float(value) for value in matrix[:4])
    # pdfminer calls 45-degree text "upright", so the rotation is read from the matrix.
    return a > 0 and d > 0 and abs(b) <= ROTATION_TOLERANCE * a and abs(c) <= ROTATION_TOLERANCE * d


def _read_page(
    page: Page,
    invisible: Sequence[tuple[float, float, float, float]],
    hidden: list[HiddenText],
) -> _PageText:
    removed: Counter[HiddenReason] = Counter()
    hidden_ids: set[int] = set()
    for char in page.chars:
        reason = _hidden_reason(char, page, invisible)
        if reason is not None:
            hidden_ids.add(id(char))
            if not char["text"].isspace():
                removed[reason] += 1
    for reason, count in sorted(removed.items()):
        hidden.append(HiddenText(reason=reason, page=page.page_number, characters=count))

    def visible(obj: dict[str, Any]) -> bool:
        if obj.get("object_type") != "char":
            return True
        return id(obj) not in hidden_ids and _is_horizontal(obj)

    shown = page.filter(visible)
    tables = [table for table in shown.find_tables() if table.bbox is not None]
    table_boxes = [table.bbox for table in tables]
    words = [
        word
        for word in shown.extract_words(
            x_tolerance=1.5,
            y_tolerance=LINE_TOLERANCE,
            keep_blank_chars=False,
            use_text_flow=False,
            extra_attrs=["size", "fontname"],
        )
        if word.get("upright", True) and not _inside_any(word, table_boxes)
    ]
    gutter = _gutter(words, page.width)
    lines = [
        _line_of(segment, page.page_number)
        for row in _rows(words)
        for segment in _split(row, gutter)
    ]
    for table in tables:
        rows = _table_rows(table.extract())
        if rows:
            x0, top, x1, bottom = table.bbox
            lines.append(
                _Line(
                    text="",
                    page=page.page_number,
                    x0=x0,
                    x1=x1,
                    top=top,
                    bottom=bottom,
                    size=0.0,
                    bold=False,
                    rows=rows,
                )
            )
    return _PageText(
        number=page.page_number, height=page.height, lines=_reading_order(lines, gutter)
    )


def _centre(item: dict[str, Any]) -> tuple[float, float]:
    return (item["x0"] + item["x1"]) / 2, (item["top"] + item["bottom"]) / 2


def _inside_any(word: dict[str, Any], boxes: Sequence[tuple[float, float, float, float]]) -> bool:
    x, y = _centre(word)
    return any(x0 <= x <= x1 and top <= y <= bottom for x0, top, x1, bottom in boxes)


# ---- lines and reading order ----


def _rows(words: Sequence[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Group words whose tops are within the tolerance into rows, top to bottom."""
    rows: list[list[dict[str, Any]]] = []
    for word in sorted(words, key=lambda w: (round(w["top"], 1), w["x0"])):
        if rows and abs(rows[-1][0]["top"] - word["top"]) <= LINE_TOLERANCE:
            rows[-1].append(word)
        else:
            rows.append([word])
    return [sorted(row, key=lambda w: w["x0"]) for row in rows]


def _line_of(words: Sequence[dict[str, Any]], page: int) -> _Line:
    sizes = Counter(round(float(w["size"]), 1) for w in words for _ in w["text"])
    texts = [w["text"] for w in words]
    bullet = len(texts) > 1 and texts[0] in BULLETS
    if bullet:
        texts = texts[1:]
    else:
        # A bold label followed by plain text, as in a memo or form: "Subject: ...".
        label = 0
        while label < len(words) and _is_bold(words[label]):
            label += 1
        if (
            0 < label <= MAX_LABEL_WORDS
            and label < len(words)
            and not texts[label - 1].endswith(":")
        ):
            texts = [*texts[: label - 1], texts[label - 1] + ":", *texts[label:]]
    return _Line(
        text=" ".join(texts),
        page=page,
        x0=min(w["x0"] for w in words),
        x1=max(w["x1"] for w in words),
        top=min(w["top"] for w in words),
        bottom=max(w["bottom"] for w in words),
        size=sizes.most_common(1)[0][0],
        bold=all(_is_bold(w) for w in words),
        bullet=bullet,
    )


def _split(
    row: list[dict[str, Any]], gutter: tuple[float, float] | None
) -> list[list[dict[str, Any]]]:
    """A row of words as one line, or as two when the gutter separates them."""
    if gutter is None:
        return [row]
    left_edge, right_edge = gutter
    if any(w["x0"] < left_edge and w["x1"] > right_edge for w in row):
        return [row]  # full width
    left = [w for w in row if w["x1"] <= right_edge and w["x0"] < left_edge]
    right = [w for w in row if w not in left]
    return [part for part in (left, right) if part]


def _gutter(words: Sequence[dict[str, Any]], page_width: float) -> tuple[float, float] | None:
    """The empty vertical strip between two text columns, if the page has two."""
    if len(words) < 20:  # noqa: PLR2004 - too little text to tell columns apart
        return None
    low, high = int(page_width * 0.3), int(page_width * 0.7)
    # A few full-width lines (a title, a running header) may cross the gutter.
    allowed = max(2, len(_rows(words)) // 10)
    covered = [0] * (high - low)
    for word in words:
        for x in range(max(low, int(word["x0"])), min(high, int(word["x1"]) + 1)):
            covered[x - low] += 1
    best: tuple[int, int] | None = None
    start: int | None = None
    for index, count in enumerate([*covered, allowed + 1]):
        if count <= allowed and start is None:
            start = index
        elif count > allowed and start is not None:
            if best is None or index - start > best[1] - best[0]:
                best = (start, index)
            start = None
    if best is None or best[1] - best[0] < MIN_GUTTER_WIDTH:
        return None
    left_edge, right_edge = float(low + best[0]), float(low + best[1])
    on_left = sum(1 for w in words if w["x1"] <= left_edge)
    on_right = sum(1 for w in words if w["x0"] >= right_edge)
    if min(on_left, on_right) < len(words) * 0.25:
        return None
    return left_edge, right_edge


def _is_bold(word: dict[str, Any]) -> bool:
    return "bold" in str(word["fontname"]).lower()


def _reading_order(lines: list[_Line], gutter: tuple[float, float] | None) -> list[_Line]:
    """Top to bottom; on two-column pages, each column in turn between full-width lines."""
    lines.sort(key=lambda line: (line.top, line.x0))
    if gutter is None:
        return lines
    left_edge, right_edge = gutter
    ordered: list[_Line] = []
    left: list[_Line] = []
    right: list[_Line] = []
    for line in lines:
        if line.x1 <= right_edge and line.x0 < left_edge:
            left.append(line)
        elif line.x0 >= left_edge:
            right.append(line)
        else:  # crosses the gutter: a full-width title or table ends the column band
            ordered += [*left, *right, line]
            left, right = [], []
    return [*ordered, *left, *right]


def _table_rows(cells: Sequence[Sequence[str | None]]) -> tuple[str, ...]:
    """Each row as text; with a header row, every cell is labelled with its column."""
    rows = [[_join((cell or "").splitlines(), cell=True) for cell in row] for row in cells]
    rows = [row for row in rows if any(row)]
    if not rows:
        return ()
    if len(rows) < 2 or len(rows[0]) < 2:  # noqa: PLR2004 - a boxed paragraph, not a table
        return tuple(" ".join(cell for cell in row if cell) for row in rows)
    header, *body = rows
    labelled = []
    for row in body:
        parts = [
            f"{label}: {cell}" if label else cell
            for label, cell in zip(header, row, strict=False)
            if cell
        ]
        labelled.append("; ".join(parts))
    return tuple(labelled)


# ---- running headers and footers ----


def _body_size(lines: Iterable[_Line]) -> float:
    sizes: Counter[float] = Counter()
    for line in lines:
        if line.rows is None:
            sizes[line.size] += len(line.text)
    return sizes.most_common(1)[0][0] if sizes else 0.0


def _is_running_header(line: _Line, page_height: float, body_size: float) -> bool:
    if line.rows is not None:
        return False
    in_band = line.bottom <= page_height * HEADER_BAND or line.top >= page_height * FOOTER_BAND
    small = line.size < body_size - 0.5
    return in_band and (small or bool(_PAGE_NUMBER.match(line.text)))


# ---- blocks ----


def _blocks(pages: Sequence[_PageText], body_size: float) -> Iterator[Block]:
    heading_levels = _heading_levels(pages, body_size)
    title_size = _title_size(pages, heading_levels)
    for page in pages:
        current: _Line | None = None
        kind: BlockKind | None = None
        level = 0
        parts: list[str] = []
        for line in page.lines:
            if line.rows is not None:
                yield from _block(kind, parts, page.number, level)
                parts, kind, current = [], None, None
                for row in line.rows:
                    yield Block(kind="row", text=row, page=page.number)
                continue
            line_kind, line_level = _classify(line, body_size, heading_levels, title_size)
            if (
                kind is not None
                and current is not None
                and _continues(current, line, kind, line_kind)
            ):
                parts.append(line.text)
            else:
                yield from _block(kind, parts, page.number, level)
                parts, kind, level = [line.text], line_kind, line_level
            current = line
        yield from _block(kind, parts, page.number, level)


def _block(kind: BlockKind | None, parts: list[str], page: int, level: int) -> Iterator[Block]:
    text = _join(parts)
    if kind is not None and text:
        yield Block(kind=kind, text=text, page=page, level=level)


def _heading_levels(pages: Sequence[_PageText], body_size: float) -> dict[float, int]:
    """Heading font sizes, largest first, mapped to levels 1, 2, ..."""
    sizes = {
        line.size
        for page in pages
        for line in page.lines
        if line.rows is None and _looks_like_heading(line, body_size)
    }
    return {size: rank + 1 for rank, size in enumerate(sorted(sizes, reverse=True))}


def _looks_like_heading(line: _Line, body_size: float) -> bool:
    if line.bullet or len(line.text) > 120:  # noqa: PLR2004
        return False
    return line.size >= body_size + 1.5 or (line.bold and line.size >= body_size - 0.5)


def _title_size(pages: Sequence[_PageText], heading_levels: dict[float, int]) -> float | None:
    """The largest heading size, if it is used only at the top of the first page: the title."""
    if not pages or not heading_levels:
        return None
    largest = max(heading_levels)
    uses = [
        (page.number, index)
        for page in pages
        for index, line in enumerate(page.lines)
        if line.rows is None and line.size == largest
    ]
    first_page_top = all(number == 1 and index < 3 for number, index in uses)  # noqa: PLR2004
    return largest if first_page_top and len(heading_levels) > 1 else None


def _classify(
    line: _Line, body_size: float, heading_levels: dict[float, int], title_size: float | None
) -> tuple[BlockKind, int]:
    if line.size == title_size:
        return "title", 0
    level = heading_levels.get(line.size)
    if level is not None and _looks_like_heading(line, body_size):
        offset = 1 if title_size is not None else 0
        return "heading", level - offset
    if line.bullet:
        return "item", 0
    return "paragraph", 0


def _continues(previous: _Line, line: _Line, kind: BlockKind, line_kind: BlockKind) -> bool:
    """Whether ``line`` continues the block that ``previous`` belongs to."""
    gap = line.top - previous.bottom
    if gap < -LINE_TOLERANCE or gap > max(3.0, 0.6 * max(line.size, previous.size)):
        return False
    if kind in {"title", "heading"}:
        return line_kind == kind and line.size == previous.size
    if line_kind != "paragraph" or abs(line.size - previous.size) > 0.5:  # noqa: PLR2004
        return False
    if kind == "item":
        return line.x0 > previous.x0 - 1 or not previous.bullet
    return True


def _join(parts: Sequence[str], *, cell: bool = False) -> str:
    text = ""
    for part in parts:
        if not text:
            text = part
        elif text.endswith("-") and text[-2:-1].isalpha():
            text += part  # a compound word wrapped after its hyphen
        elif cell and _UNFINISHED_ADDRESS.search(text):
            text += part  # an e-mail address wrapped inside a narrow table cell
        else:
            text += " " + part
    return _clean(text)


def _clean(text: str) -> str:
    """Normalise Unicode and whitespace; drop format characters such as soft hyphens."""
    text = unicodedata.normalize("NFC", text)
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")
    return _SPACES.sub(" ", text).strip()
