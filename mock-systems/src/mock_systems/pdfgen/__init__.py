"""Synthetic PDF generator for the stand-in document store."""

from pathlib import Path

from mock_systems.catalog import DocumentSpec, default_catalog, pdf_path
from mock_systems.pdfgen.render import render_pdf

__all__ = ["render_pdf", "write_all"]


def write_all(root: Path, catalog: tuple[DocumentSpec, ...] | None = None) -> int:
    """Render every version of every document under ``root``; return the number of files."""
    written = 0
    for document in catalog if catalog is not None else default_catalog():
        for version in document.versions:
            path = pdf_path(root, document.id, version.version)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(render_pdf(document, version))
            written += 1
    return written
