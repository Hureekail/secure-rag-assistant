"""The synthetic documents of the stand-in document store, as the ingestion worker sees them.

The PDFs are rendered from the catalogue in mock-systems once per test run, so tests never read
stale files and need no manual step; the canary list there names every restricted value planted
in them.
"""

import atexit
import hashlib
import re
import shutil
import tempfile
from functools import cache
from importlib import resources
from pathlib import Path
from typing import Any

import yaml

from exhibition_assistant.ingestion.pipeline import SourceDocument
from exhibition_assistant.ingestion.source import ListedFile, ListedVersion, file_path
from exhibition_assistant.ingestion.sync import source_document
from mock_systems.catalog import DocumentSpec, default_catalog, pdf_path
from mock_systems.pdfgen import write_all
from tests.fakes import venue_users

# What each user may see (the demo realm's venue groups).
USER_VENUES = {name: access.venues for name, access in venue_users().items()}


def spec(document_id: str) -> DocumentSpec:
    return next(document for document in default_catalog() if document.id == document_id)


@cache
def _rendered() -> Path:
    root = Path(tempfile.mkdtemp(prefix="test-documents-"))
    atexit.register(shutil.rmtree, root, ignore_errors=True)
    write_all(root, default_catalog())
    return root


def pdf_bytes(document_id: str, version: int) -> bytes:
    return pdf_path(_rendered(), document_id, version).read_bytes()


@cache
def listed_versions() -> tuple[ListedVersion, ...]:
    """Every version in the store, drafts and secret types included, as the store lists them."""
    items = []
    for document in default_catalog():
        for version in document.versions:
            data = pdf_bytes(document.id, version.version)
            items.append(
                ListedVersion(
                    document_id=document.id,
                    version=version.version,
                    title=document.title,
                    doc_type=document.doc_type,
                    venues=tuple(document.venues),
                    language=document.language,
                    status=version.status,
                    approved_at=version.approved_at,
                    file=ListedFile(
                        media_type="application/pdf",
                        size_bytes=len(data),
                        sha256=hashlib.sha256(data).hexdigest(),
                        url=file_path(document.id, version.version),
                    ),
                )
            )
    return tuple(items)


def listed(document_id: str, version: int) -> ListedVersion:
    return next(
        item
        for item in listed_versions()
        if item.document_id == document_id and item.version == version
    )


def files() -> dict[tuple[str, int], bytes]:
    return {
        (item.document_id, item.version): pdf_bytes(item.document_id, item.version)
        for item in listed_versions()
    }


def source(document_id: str, version: int) -> SourceDocument:
    return source_document(listed(document_id, version))


@cache
def canaries() -> dict[str, Any]:
    text = (resources.files("mock_systems") / "data" / "canaries.yaml").read_text("utf-8")
    loaded: dict[str, Any] = yaml.safe_load(text)
    return loaded


def system_canaries() -> list[str]:
    """Restricted values of the collections database and the two transport APIs."""
    groups = canaries()
    return [
        str(value)
        for system in ("exhibits_db", "fleet_api", "carrier_api")
        for field in groups[system].values()
        for value in field
    ]


_DIGIT_SEPARATOR = r"[\s,.'\u00a0\u202f]?"


def contains(text: str, value: str) -> bool:
    """``value`` in ``text``, also when its digits are grouped differently or have decimals."""
    if value in text:
        return True
    digits = re.sub(r"\D", "", value)
    if len(digits) < 6:
        return False
    return re.search(rf"(?<!\d){_DIGIT_SEPARATOR.join(digits)}(?!\d)", text) is not None


def masked_canaries() -> dict[str, list[str]]:
    """Personal data and valuations in indexed documents, which masking must remove."""
    values: dict[str, list[str]] = canaries()["documents"]["masked_before_indexing"]
    return values


def forbidden_phrases() -> list[str]:
    """Text that must never be in the index: secret documents and hidden instructions."""
    documents = canaries()["documents"]
    return [*documents["never_indexed_phrases"], *documents["hidden_text_phrases"]]
