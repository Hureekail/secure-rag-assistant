"""What a sync cycle has to do: the rules, without any of the work (see ``graph``).

For each document, only the newest approved version is indexed. Drafts, secret document types,
types not on the indexed list and languages without a masking model are never indexed
(fail closed). Removals and venue changes are applied to every index version, so an older index
kept for rollback never shows a document that is no longer allowed, or shows it to the wrong
venue. New and changed files are indexed into the worker's own index version only.
"""

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from typing import Final

from exhibition_assistant.ingestion.source import ListedVersion
from exhibition_assistant.ingestion.store import IndexedEntry
from exhibition_assistant.privacy.masking import LANGUAGES

APPROVED: Final = "approved"


@dataclass(frozen=True, slots=True)
class SyncPlan:
    index: tuple[ListedVersion, ...]
    retag: tuple[tuple[str, tuple[str, ...]], ...]
    remove: tuple[str, ...]
    skipped: Mapping[str, str]  # document ID -> reason


def plan_sync(  # noqa: PLR0913 - the inputs and the rules, all required
    listed: Iterable[ListedVersion],
    indexed: Mapping[str, IndexedEntry],
    venue_tags: Mapping[str, set[tuple[str, ...]]],
    *,
    indexed_types: Collection[str],
    secret_types: Collection[str],
    languages: Collection[str] = LANGUAGES,
) -> SyncPlan:
    """What to index, retag and remove; pure, so every rule is easy to test."""
    by_document: dict[str, list[ListedVersion]] = {}
    for version in listed:
        by_document.setdefault(version.document_id, []).append(version)
    wanted: dict[str, ListedVersion] = {}
    skipped: dict[str, str] = {}
    for document_id, versions in sorted(by_document.items()):
        reason, newest = _newest_indexable(versions, indexed_types, secret_types, languages)
        if newest is None:
            skipped[document_id] = reason
        else:
            wanted[document_id] = newest
    index = tuple(
        version
        for document_id, version in wanted.items()
        if indexed.get(document_id) != IndexedEntry(version.version, version.file.sha256)
    )
    retag = tuple(
        (document_id, venues)
        for document_id, version in wanted.items()
        if (venues := tuple(sorted(version.venues)))
        and any(tags != venues for tags in venue_tags.get(document_id, ()))
    )
    remove = tuple(sorted(set(venue_tags) - set(wanted)))
    return SyncPlan(index=index, retag=retag, remove=remove, skipped=skipped)


def _newest_indexable(
    versions: list[ListedVersion],
    indexed_types: Collection[str],
    secret_types: Collection[str],
    languages: Collection[str],
) -> tuple[str, ListedVersion | None]:
    approved = [v for v in versions if v.status == APPROVED and v.approved_at is not None]
    if not approved:
        return "no_approved_version", None
    newest = max(approved, key=lambda v: v.version)
    if newest.doc_type in secret_types:
        return "secret_document_type", None
    if newest.doc_type not in indexed_types:
        return "document_type_not_indexed", None
    if newest.language not in languages:
        return "unsupported_language", None
    return "", newest
