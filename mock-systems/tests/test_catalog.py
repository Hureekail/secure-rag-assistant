from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from mock_systems.catalog import DocumentSpec, load_catalog


def _document(catalog: tuple[DocumentSpec, ...], document_id: str) -> DocumentSpec:
    return next(document for document in catalog if document.id == document_id)


def _spec(**overrides: Any) -> dict[str, Any]:
    spec: dict[str, Any] = {
        "id": "DOC-T-1",
        "title": "Test",
        "doc_type": "handling_guide",
        "venues": ["A"],
        "language": "en",
        "layout": "guide",
        "versions": [
            {
                "version": 1,
                "status": "approved",
                "uploaded_at": "2026-01-01T00:00:00Z",
                "approved_at": "2026-01-02T00:00:00Z",
            }
        ],
        "sections": [{"heading": "One", "blocks": [{"paragraph": "Keep crates closed."}]}],
    }
    spec.update(overrides)
    return spec


def test_catalogue_covers_every_language_layout_and_venue(
    catalog: tuple[DocumentSpec, ...],
) -> None:
    assert len(catalog) == 11
    assert {document.language for document in catalog} == {"en", "uk", "de", "fr"}
    assert {document.layout for document in catalog} == {"guide", "table", "two_column", "memo"}
    assert {venue for document in catalog for venue in document.venues} == {"A", "B", "C"}


def test_each_version_applies_its_own_replacements(catalog: tuple[DocumentSpec, ...]) -> None:
    handling = _document(catalog, "DOC-A-HANDLING")
    texts = [handling.visible_text(version) for version in handling.versions]

    assert [version.status for version in handling.versions] == ["approved", "approved", "draft"]
    assert "loading bay for up to 24 hours" in texts[0]
    assert "loading bay for up to 12 hours" in texts[1]
    assert "loading bay for up to 6 hours" in texts[2]


def test_conflicting_approved_documents_are_both_approved(
    catalog: tuple[DocumentSpec, ...],
) -> None:
    lighting = _document(catalog, "DOC-C-ECLAIRAGE")
    loans = _document(catalog, "DOC-C-PAPIER-PRET")

    assert "50 lux" in lighting.visible_text(lighting.versions[-1])
    assert "80 lux" in loans.visible_text(loans.versions[-1])
    assert lighting.versions[-1].status == loans.versions[-1].status == "approved"


def test_changed_at_is_the_approval_time_or_the_upload_for_drafts(
    catalog: tuple[DocumentSpec, ...],
) -> None:
    handling = _document(catalog, "DOC-A-HANDLING")
    approved, draft = handling.versions[1], handling.versions[2]

    assert approved.changed_at == approved.approved_at
    assert draft.changed_at == draft.uploaded_at


def test_replace_keys_must_occur_in_the_text() -> None:
    versions = _spec()["versions"] + [
        {
            "version": 2,
            "status": "draft",
            "uploaded_at": "2026-02-01T00:00:00Z",
            "replace": {"not in the text": "x"},
        }
    ]
    with pytest.raises(ValidationError, match="not found in the text"):
        DocumentSpec.model_validate(_spec(versions=versions))


@pytest.mark.parametrize(
    ("version", "message"),
    [
        ({"status": "approved", "approved_at": None}, "approved_at must be set"),
        ({"status": "draft", "approved_at": "2026-01-02T00:00:00Z"}, "approved_at must be set"),
        ({"approved_at": "2025-12-31T00:00:00Z"}, "approved before it was uploaded"),
        ({"version": 2}, "numbered 1..n"),
    ],
)
def test_versions_are_validated(version: dict[str, Any], message: str) -> None:
    versions = [_spec()["versions"][0] | version]
    with pytest.raises(ValidationError, match=message):
        DocumentSpec.model_validate(_spec(versions=versions))


def test_memo_layout_needs_a_memo_header() -> None:
    with pytest.raises(ValidationError, match="memo header"):
        DocumentSpec.model_validate(_spec(layout="memo"))


@pytest.mark.parametrize(
    "block",
    [{}, {"paragraph": "a", "note": "b"}],
)
def test_a_block_has_exactly_one_kind(block: dict[str, Any]) -> None:
    sections = [{"heading": "One", "blocks": [block]}]
    with pytest.raises(ValidationError, match="exactly one"):
        DocumentSpec.model_validate(_spec(sections=sections))


def test_table_rows_must_match_the_columns() -> None:
    table = {"columns": ["a", "b"], "rows": [["1"]]}
    sections = [{"heading": "One", "blocks": [{"table": table}]}]
    with pytest.raises(ValidationError, match="expected 2"):
        DocumentSpec.model_validate(_spec(sections=sections))


def test_unknown_fields_are_rejected() -> None:
    with pytest.raises(ValidationError, match="Extra inputs"):
        DocumentSpec.model_validate(_spec(classification="secret"))


def test_file_name_must_match_the_document_id(tmp_path: Path) -> None:
    (tmp_path / "DOC-OTHER.yaml").write_text(
        "id: DOC-T-1\ntitle: Test\ndoc_type: memo\nvenues: [A]\nlanguage: en\nlayout: guide\n"
        "versions: [{version: 1, status: draft, uploaded_at: '2026-01-01T00:00:00Z'}]\n"
        "sections: [{heading: One, blocks: [{paragraph: Text}]}]\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="must match the document ID"):
        load_catalog(tmp_path)
