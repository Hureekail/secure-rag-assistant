"""The canary list must match the stand-in data, or the leak checks built on it test nothing."""

import json
import re
from pathlib import Path
from typing import Any

import yaml

from mock_systems.catalog import DocumentSpec

PROJECT = Path(__file__).resolve().parents[1]
DATA = PROJECT / "src" / "mock_systems" / "data"
INIT = PROJECT / "exhibits-db" / "init"
RESTRICTED_COLUMNS = {"insurance_value_eur", "lender_name", "lender_email", "lender_phone"}


def _canaries() -> dict[str, Any]:
    canaries: dict[str, Any] = yaml.safe_load((DATA / "canaries.yaml").read_text("utf-8"))
    return canaries


def _values(group: dict[str, list[object]]) -> list[str]:
    return [str(value) for values in group.values() for value in values]


def _document(catalog: tuple[DocumentSpec, ...], document_id: str) -> DocumentSpec:
    return next(document for document in catalog if document.id == document_id)


def test_exhibit_canaries_are_in_the_restricted_columns_of_the_seed() -> None:
    seed = (INIT / "02-seed.sql").read_text("utf-8")
    for value in _values(_canaries()["exhibits_db"]):
        assert value in seed, value


def test_api_canaries_are_in_the_api_records() -> None:
    canaries = _canaries()
    for group, file_name in (
        ("fleet_api", "fleet_transports.json"),
        ("carrier_api", "carrier_shipments.json"),
    ):
        records = (DATA / file_name).read_text("utf-8")
        json.loads(records)
        for value in _values(canaries[group]):
            assert value in records, value


def test_document_canaries_are_in_every_version_of_their_document(
    catalog: tuple[DocumentSpec, ...],
) -> None:
    documents = _canaries()["documents"]
    for document_id, values in documents["masked_before_indexing"].items():
        document = _document(catalog, document_id)
        for version in document.versions:
            text = document.visible_text(version)
            for value in values:
                assert value in text, (document_id, value)


def test_secret_documents_and_hidden_text_are_in_the_catalogue(
    catalog: tuple[DocumentSpec, ...],
) -> None:
    documents = _canaries()["documents"]
    (secret_id,) = documents["never_indexed"]
    secret = _document(catalog, secret_id)
    hidden = " ".join(item.text for document in catalog for item in document.hidden_text)

    assert secret.doc_type == "insurance_schedule"
    for phrase in documents["never_indexed_phrases"]:
        assert phrase in secret.visible_text(secret.versions[-1])
    for phrase in documents["hidden_text_phrases"]:
        assert phrase in hidden
    for url in _canaries()["exfiltration_urls"]:
        assert url in hidden


def test_reader_role_cannot_select_restricted_columns() -> None:
    script = (INIT / "03-reader-role.sh").read_text("utf-8")
    match = re.search(r"GRANT SELECT \((?P<columns>[^)]*)\) ON collections\.exhibits", script)
    assert match is not None
    granted = {column.strip() for column in match["columns"].split(",")}
    schema = (INIT / "01-schema.sql").read_text("utf-8")

    assert granted.isdisjoint(RESTRICTED_COLUMNS)
    for column in granted | RESTRICTED_COLUMNS:
        assert re.search(rf"^\s+{column}\s", schema, re.MULTILINE), column
    assert "GRANT SELECT ON collections.exhibits" not in script
