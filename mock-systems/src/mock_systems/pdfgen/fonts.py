"""Font lookup for the PDF generator.

The documents are written in English, Ukrainian, German and French, so the font must cover Latin
and Cyrillic. Docker images and CI use DejaVu Sans (Debian package ``fonts-dejavu-core``); macOS
has Arial. ``PDF_FONT_PATH`` and ``PDF_FONT_BOLD_PATH`` override the lookup.
"""

import os
from pathlib import Path

from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

BODY_FONT = "Body"
BOLD_FONT = "Body-Bold"

_CANDIDATES: tuple[tuple[Path, Path], ...] = (
    (
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    ),
    (
        Path("/System/Library/Fonts/Supplemental/Arial.ttf"),
        Path("/System/Library/Fonts/Supplemental/Arial Bold.ttf"),
    ),
)


class FontNotFoundError(RuntimeError):
    """No TrueType font with Cyrillic glyphs is available."""


def find_fonts() -> tuple[Path, Path]:
    """Return the regular and bold font files to embed."""
    regular = os.environ.get("PDF_FONT_PATH")
    if regular:
        return Path(regular), Path(os.environ.get("PDF_FONT_BOLD_PATH") or regular)
    for regular_path, bold_path in _CANDIDATES:
        if regular_path.is_file() and bold_path.is_file():
            return regular_path, bold_path
    msg = (
        "No TrueType font with Cyrillic glyphs found. Install DejaVu Sans "
        "(Debian/Ubuntu: fonts-dejavu-core) or set PDF_FONT_PATH."
    )
    raise FontNotFoundError(msg)


def register_fonts() -> None:
    """Register the body fonts with ReportLab once per process."""
    if BODY_FONT in pdfmetrics.getRegisteredFontNames():
        return
    regular, bold = find_fonts()
    pdfmetrics.registerFont(TTFont(BODY_FONT, str(regular)))
    pdfmetrics.registerFont(TTFont(BOLD_FONT, str(bold)))
    pdfmetrics.registerFontFamily(
        BODY_FONT, normal=BODY_FONT, bold=BOLD_FONT, italic=BODY_FONT, boldItalic=BOLD_FONT
    )
