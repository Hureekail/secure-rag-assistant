"""Records served by the stand-ins, loaded once at start-up.

The rendered PDFs must already exist (the Docker build creates them). Start-up fails if one is
missing, so a broken image never serves a partial document store.
"""

import hashlib
import json
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any

from mock_systems.catalog import DocumentSpec, Version, default_catalog, pdf_path

JsonRecord = dict[str, Any]


@dataclass(frozen=True, slots=True)
class StoredVersion:
    document: DocumentSpec
    version: Version
    path: Path
    size_bytes: int
    sha256: str


@dataclass(frozen=True, slots=True)
class MockData:
    fleet: dict[str, JsonRecord]
    carrier: dict[str, JsonRecord]
    versions: tuple[StoredVersion, ...]

    def find_version(self, document_id: str, number: int) -> StoredVersion | None:
        for stored in self.versions:
            if stored.document.id == document_id and stored.version.version == number:
                return stored
        return None


def _load_records(name: str) -> list[JsonRecord]:
    text = (resources.files("mock_systems") / "data" / name).read_text(encoding="utf-8")
    records: list[JsonRecord] = json.loads(text)
    return records


def load_data(documents_dir: Path, catalog: tuple[DocumentSpec, ...] | None = None) -> MockData:
    fleet = {record["transport_id"]: record for record in _load_records("fleet_transports.json")}
    carrier = {
        record["shipment"]["ref"]: record for record in _load_records("carrier_shipments.json")
    }
    versions: list[StoredVersion] = []
    for document in catalog if catalog is not None else default_catalog():
        for version in document.versions:
            path = pdf_path(documents_dir, document.id, version.version)
            if not path.is_file():
                msg = (
                    f"{path} is missing. Render the documents first: "
                    f"python -m mock_systems.pdfgen --out {documents_dir}"
                )
                raise FileNotFoundError(msg)
            content = path.read_bytes()
            versions.append(
                StoredVersion(
                    document=document,
                    version=version,
                    path=path,
                    size_bytes=len(content),
                    sha256=hashlib.sha256(content).hexdigest(),
                )
            )
    return MockData(fleet=fleet, carrier=carrier, versions=tuple(versions))
