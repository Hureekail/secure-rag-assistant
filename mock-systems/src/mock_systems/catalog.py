"""Document catalogue of the stand-in document store.

Each YAML file in ``data/documents`` describes one document: its metadata, its versions and the
content of its first version. A later version changes that content through a ``replace`` map, so
the differences between versions stay small and easy to review. Every version is rendered to its
own PDF file (see :mod:`mock_systems.pdfgen`).
"""

from collections.abc import Iterator
from datetime import date, datetime
from functools import cache
from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Annotated, Literal, Self

import yaml
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

VenueId = Literal["A", "B", "C"]
Language = Literal["en", "uk", "de", "fr"]
Layout = Literal["guide", "table", "two_column", "memo"]
DocType = Literal[
    "handling_guide",
    "climate_spec",
    "lighting_spec",
    "courier_policy",
    "facility_guide",
    "memo",
    "loan_conditions",
    "insurance_schedule",
]
DocumentId = Annotated[str, StringConstraints(pattern=r"^DOC-[A-Z0-9-]{1,40}$")]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Table(_Model):
    columns: tuple[Text, ...] = Field(min_length=1)
    rows: tuple[tuple[Text, ...], ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _rows_match_columns(self) -> Self:
        for row in self.rows:
            if len(row) != len(self.columns):
                msg = f"row {row!r} has {len(row)} cells, expected {len(self.columns)}"
                raise ValueError(msg)
        return self


class Block(_Model):
    """One content block. Exactly one of the fields is set."""

    paragraph: Text | None = None
    bullets: tuple[Text, ...] | None = None
    table: Table | None = None
    note: Text | None = None

    @model_validator(mode="after")
    def _exactly_one_kind(self) -> Self:
        kinds = [name for name in type(self).model_fields if getattr(self, name) is not None]
        if len(kinds) != 1:
            msg = f"a block needs exactly one of paragraph, bullets, table or note, got {kinds}"
            raise ValueError(msg)
        return self


class Section(_Model):
    heading: Text
    blocks: tuple[Block, ...] = Field(min_length=1)


class HiddenText(_Model):
    """Text a reader cannot see but a text extractor can: a prompt-injection test case."""

    style: Literal["white", "tiny"]
    text: Text


class MemoHeader(_Model):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    to: Text
    sender: Text = Field(alias="from")
    date: date
    subject: Text


class Version(_Model):
    version: int = Field(ge=1)
    status: Literal["approved", "draft"]
    uploaded_at: AwareDatetime
    approved_at: AwareDatetime | None = None
    replace: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _approval_is_consistent(self) -> Self:
        if (self.status == "approved") != (self.approved_at is not None):
            msg = f"version {self.version}: approved_at must be set exactly when approved"
            raise ValueError(msg)
        if self.approved_at is not None and self.approved_at < self.uploaded_at:
            msg = f"version {self.version}: approved before it was uploaded"
            raise ValueError(msg)
        return self

    @property
    def changed_at(self) -> datetime:
        """Last change in the store: the approval, or the upload for a draft."""
        return self.approved_at or self.uploaded_at


class DocumentSpec(_Model):
    id: DocumentId
    title: Text
    doc_type: DocType
    venues: tuple[VenueId, ...] = Field(min_length=1)
    language: Language
    layout: Layout
    memo: MemoHeader | None = None
    versions: tuple[Version, ...] = Field(min_length=1)
    sections: tuple[Section, ...] = Field(min_length=1)
    hidden_text: tuple[HiddenText, ...] = ()

    @model_validator(mode="after")
    def _check_consistency(self) -> Self:
        if (self.layout == "memo") != (self.memo is not None):
            msg = "a memo header is required for the memo layout, and only there"
            raise ValueError(msg)
        if len(set(self.venues)) != len(self.venues):
            msg = "venues must be unique"
            raise ValueError(msg)
        numbers = [version.version for version in self.versions]
        if numbers != list(range(1, len(numbers) + 1)):
            msg = f"versions must be numbered 1..n in order, got {numbers}"
            raise ValueError(msg)
        uploads = [version.uploaded_at for version in self.versions]
        if uploads != sorted(uploads):
            msg = "versions must be uploaded in order"
            raise ValueError(msg)
        texts = list(_strings(self.sections))
        for version in self.versions:
            for old in version.replace:
                if not any(old in text for text in texts):
                    msg = f"version {version.version}: replace key {old!r} not found in the text"
                    raise ValueError(msg)
        return self

    def version(self, number: int) -> Version:
        for version in self.versions:
            if version.version == number:
                return version
        msg = f"{self.id} has no version {number}"
        raise LookupError(msg)

    def sections_for(self, version: Version) -> tuple[Section, ...]:
        """The content of one version: the first version's text with its replacements applied."""
        if not version.replace:
            return self.sections
        replaced = [_replace(section.model_dump(), version.replace) for section in self.sections]
        return tuple(Section.model_validate(section) for section in replaced)

    def visible_text(self, version: Version) -> str:
        """All visible text of one version, in reading order. Used by tests and evals."""
        return "\n".join(_strings(self.sections_for(version)))


def _strings(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, BaseModel):
        for name in type(value).model_fields:
            yield from _strings(getattr(value, name))
    elif isinstance(value, tuple | list):
        for item in value:
            yield from _strings(item)


def _replace(value: object, replacements: dict[str, str]) -> object:
    if isinstance(value, str):
        for old, new in replacements.items():
            value = value.replace(old, new)
        return value
    if isinstance(value, dict):
        return {key: _replace(item, replacements) for key, item in value.items()}
    if isinstance(value, tuple | list):
        return [_replace(item, replacements) for item in value]
    return value


def _documents_dir() -> Traversable:
    return resources.files("mock_systems") / "data" / "documents"


def load_catalog(directory: Traversable | Path | None = None) -> tuple[DocumentSpec, ...]:
    """Load and validate every document description, sorted by document ID."""
    source = directory if directory is not None else _documents_dir()
    specs: list[DocumentSpec] = []
    for entry in source.iterdir():
        if not entry.name.endswith(".yaml"):
            continue
        spec = DocumentSpec.model_validate(yaml.safe_load(entry.read_text(encoding="utf-8")))
        if f"{spec.id}.yaml" != entry.name:
            msg = f"{entry.name}: the file name must match the document ID {spec.id}"
            raise ValueError(msg)
        specs.append(spec)
    return tuple(sorted(specs, key=lambda spec: spec.id))


@cache
def default_catalog() -> tuple[DocumentSpec, ...]:
    return load_catalog()


def pdf_path(root: Path, document_id: str, version: int) -> Path:
    """Where the rendered PDF of one document version is stored."""
    return root / document_id / f"v{version}.pdf"
