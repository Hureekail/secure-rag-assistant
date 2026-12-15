"""One sync cycle: make the index match the document store.

For each document, only the newest approved version is indexed. Drafts, secret document types,
types not on the indexed list and languages without a masking model are never indexed
(fail closed). Removals and venue changes are applied to every index version, so an older index
kept for rollback never shows a document that is no longer allowed, or shows it to the wrong
venue. New and changed files are indexed into the worker's own index version only.

If the newest approved version cannot be indexed (a broken file, a SHA-256 mismatch), the older
version is removed rather than kept: an answer from outdated guidance is worse than none. One
failing document never stops the others; it is tried again when its file changes, or after a
restart.
"""

import asyncio
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Final, Protocol

import structlog

from exhibition_assistant.clock import Clock
from exhibition_assistant.ingestion.extract import ExtractionError
from exhibition_assistant.ingestion.pipeline import DocumentProcessor, SourceDocument
from exhibition_assistant.ingestion.source import (
    DocumentStoreError,
    DocumentStoreUnavailableError,
    ListedVersion,
)
from exhibition_assistant.ingestion.store import IndexedEntry, IndexStore
from exhibition_assistant.privacy.masking import LANGUAGES, UnsupportedLanguageError

logger = structlog.get_logger(__name__)

APPROVED: Final = "approved"


class DocumentSource(Protocol):
    async def list_versions(self) -> list[ListedVersion]: ...

    async def download(self, listed: ListedVersion) -> bytes: ...


@dataclass(frozen=True, slots=True)
class SyncPlan:
    index: tuple[ListedVersion, ...]
    retag: tuple[tuple[str, tuple[str, ...]], ...]
    remove: tuple[str, ...]
    skipped: Mapping[str, str]  # document ID -> reason


@dataclass(slots=True)
class SyncReport:
    indexed: list[str] = field(default_factory=list)
    retagged: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    skipped: dict[str, str] = field(default_factory=dict)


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


class Syncer:
    def __init__(  # noqa: PLR0913 - collaborators and rules, all required
        self,
        *,
        source: DocumentSource,
        store: IndexStore,
        processor: DocumentProcessor,
        indexed_types: Collection[str],
        secret_types: Collection[str],
        clock: Clock,
        on_progress: Callable[[], None] = lambda: None,
    ) -> None:
        self._source = source
        self._store = store
        self._processor = processor
        self._indexed_types = frozenset(indexed_types)
        self._secret_types = frozenset(secret_types)
        self._clock = clock
        self._on_progress = on_progress
        # Files that failed for a reason a retry cannot fix; tried again when the file changes.
        self._rejected: set[tuple[str, int, str]] = set()
        self._registered = False

    @property
    def index_version(self) -> str:
        return self._processor.index_version.name

    async def run_once(self) -> SyncReport:
        """One cycle; raises DocumentStoreUnavailableError when it should be retried later."""
        if not self._registered:
            await self._store.register(self._processor.index_version, self._clock())
            self._registered = True
        listed = await self._source.list_versions()
        plan = plan_sync(
            listed,
            await self._store.entries(self.index_version),
            await self._store.venue_tags(),
            indexed_types=self._indexed_types,
            secret_types=self._secret_types,
        )
        report = SyncReport(skipped=dict(plan.skipped))
        # Removals and retags first: they take access away, so they must not wait for indexing.
        if plan.remove:
            await self._store.remove(plan.remove)
            report.removed.extend(plan.remove)
        for document_id, venues in plan.retag:
            await self._store.set_venues(document_id, venues)
            report.retagged.append(document_id)
        for listed_version in plan.index:
            if await self._index(listed_version):
                report.indexed.append(listed_version.document_id)
            else:
                report.failed.append(listed_version.document_id)
            self._on_progress()
        await self._store.mark_ready(self.index_version, self._clock())
        return report

    async def _index(self, listed: ListedVersion) -> bool:
        key = (listed.document_id, listed.version, listed.file.sha256)
        if key in self._rejected:
            return False
        log = logger.bind(document_id=listed.document_id, version=listed.version)
        try:
            data = await self._source.download(listed)
            document = await asyncio.to_thread(
                self._processor.process, source_document(listed), data
            )
        except DocumentStoreUnavailableError:
            raise
        except (DocumentStoreError, ExtractionError, UnsupportedLanguageError) as error:
            log.warning("document_rejected", error_type=type(error).__name__, reason=str(error))
            await self._reject(key)
            return False
        except Exception as error:  # one bad file must not stop the others
            # The message is not logged: it could quote the document's unmasked text.
            log.error("document_failed", error_type=type(error).__name__)
            await self._reject(key)
            return False
        await self._store.save(self.index_version, document, self._clock())
        log.info(
            "document_indexed",
            chunks=len(document.chunks),
            pages=document.pages,
            flags=sorted(document.flags),
            masked=dict(document.masked),
            hidden_characters=sum(document.hidden.values()),
        )
        return True

    async def _reject(self, key: tuple[str, int, str]) -> None:
        self._rejected.add(key)
        # An older version must not stand in for the newest approved one.
        await self._store.remove([key[0]], index_version=self.index_version)


def source_document(listed: ListedVersion) -> SourceDocument:
    """What the pipeline needs to know of a listed version."""
    if listed.approved_at is None:  # excluded by the plan; kept for the type checker
        msg = "only approved versions are indexed"
        raise ValueError(msg)
    return SourceDocument(
        document_id=listed.document_id,
        version=listed.version,
        title=listed.title,
        doc_type=listed.doc_type,
        venues=tuple(sorted(listed.venues)),
        language=listed.language,
        approved_at=listed.approved_at,
        sha256=listed.file.sha256,
    )
