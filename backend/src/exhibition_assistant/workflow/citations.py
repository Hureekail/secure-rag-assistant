"""Cited PDFs, opened from an answer's source list (design: "citation link, venue re-checked").

The venue is checked again on every open, against the index and the signed-in user's venues
from the login, not against anything the answer or the browser claims. Only the version the
index holds can be opened. The file comes from the document store with the user's own token,
and must match the SHA-256 that ingestion recorded, so a file swapped in the store after
indexing is refused.
"""

import hashlib
import re
from collections.abc import Collection
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import Final, Protocol

import httpx2
import structlog
from psycopg_pool import AsyncConnectionPool

from exhibition_assistant.http_client import bearer, read_limited
from exhibition_assistant.ingestion.source import DOCUMENT_ID_PATTERN, file_path

logger = structlog.get_logger(__name__)

_DOCUMENT_ID: Final = re.compile(DOCUMENT_ID_PATTERN)


class CitedFileNotFoundError(LookupError):
    """No such version in the user's venues; the same error whether it exists elsewhere or not."""


class CitedFileUnavailableError(RuntimeError):
    """The document store did not deliver the file, or delivered a different one."""


@dataclass(frozen=True, slots=True)
class CitedFile:
    filename: str
    content: bytes = field(repr=False)


class CitedFileReader(Protocol):
    async def read(
        self, document_id: str, version: int, *, venues: Collection[str], token: str
    ) -> CitedFile: ...


class CitedFiles:
    def __init__(  # noqa: PLR0913 - every argument is a distinct setting
        self,
        *,
        pool: AsyncConnectionPool,
        index_version: str,
        store_url: str,
        http: httpx2.AsyncClient,
        max_bytes: int,
        timeout: float,
    ) -> None:
        self._pool = pool
        self._index_version = index_version
        self._store_url = store_url
        self._http = http
        self._max_bytes = max_bytes
        self._timeout = timeout

    async def read(
        self, document_id: str, version: int, *, venues: Collection[str], token: str
    ) -> CitedFile:
        if not _DOCUMENT_ID.fullmatch(document_id) or not venues:
            raise CitedFileNotFoundError
        async with self._pool.connection() as connection:
            cursor = await connection.execute(
                "SELECT file_sha256 FROM app.indexed_documents"
                " WHERE index_version = %s AND document_id = %s AND version = %s"
                " AND venues && %s::text[]",
                (self._index_version, document_id, version, sorted(set(venues))),
            )
            row = await cursor.fetchone()
        if row is None:
            raise CitedFileNotFoundError
        content = await self._download(document_id, version, token)
        if hashlib.sha256(content).hexdigest() != row[0] or not content.startswith(b"%PDF-"):
            logger.error("cited_file_mismatch", document_id=document_id, version=version)
            msg = "the stored file differs from the indexed one"
            raise CitedFileUnavailableError(msg)
        return CitedFile(filename=f"{document_id}-v{version}.pdf", content=content)

    async def _download(self, document_id: str, version: int, token: str) -> bytes:
        url = self._store_url + file_path(document_id, version)
        headers = bearer(token, "application/pdf")
        try:
            async with self._http.stream(
                "GET", url, headers=headers, timeout=self._timeout
            ) as response:
                if response.status_code == HTTPStatus.NOT_FOUND:
                    raise CitedFileNotFoundError
                if response.status_code != HTTPStatus.OK:
                    logger.warning("cited_file_failed", status=response.status_code)
                    msg = f"document store answered {response.status_code}"
                    raise CitedFileUnavailableError(msg)
                content, complete = await read_limited(response, self._max_bytes)
                if not complete:
                    msg = "file larger than allowed"
                    raise CitedFileUnavailableError(msg)
                return content
        except httpx2.HTTPError as error:
            logger.warning("cited_file_failed", error_type=type(error).__name__)
            raise CitedFileUnavailableError(type(error).__name__) from error
