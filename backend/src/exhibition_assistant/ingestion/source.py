"""Client for the document store, read with the ingestion service account.

The listing names every version with its status, venues, type and SHA-256. Files are downloaded
only from the store's own file path, never from a URL taken at face value, and are kept only when
their size and SHA-256 match the listing.
"""

import hashlib
import re
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from typing import Annotated, Final

import httpx2
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

from exhibition_assistant.auth.oidc import OidcClient, OidcError, ProviderUnavailableError
from exhibition_assistant.clock import Clock
from exhibition_assistant.http_client import bearer, read_limited

TOKEN_MARGIN: Final = timedelta(seconds=30)
_ID: Final = r"[A-Za-z0-9-]{1,100}"
# Document IDs as the store names them; the citation route accepts these only.
DOCUMENT_ID_PATTERN: Final = rf"^{_ID}$"
_FILE_PATH: Final = re.compile(rf"^/documents/{_ID}/versions/\d{{1,6}}/file$")


def file_path(document_id: str, version: int) -> str:
    """Where the store keeps the file of one version."""
    return f"/documents/{document_id}/versions/{version}/file"


class DocumentStoreError(Exception):
    """The store answered something unusable for one request."""


class DocumentStoreUnavailableError(DocumentStoreError):
    """The store or the SSO cannot be reached or failed; try the whole cycle again later."""


class FileRejectedError(DocumentStoreError):
    """A downloaded file does not match its listing, or is too large."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class ListedFile(_Model):
    media_type: str
    size_bytes: int = Field(ge=0)
    sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    url: str


class ListedVersion(_Model):
    document_id: Annotated[str, Field(pattern=DOCUMENT_ID_PATTERN)]
    version: int = Field(ge=1)
    title: str
    doc_type: str
    venues: tuple[str, ...] = Field(min_length=1)
    language: str
    status: str
    approved_at: AwareDatetime | None
    file: ListedFile


class _Listing(_Model):
    items: list[ListedVersion]


class ServiceTokens:
    """Access tokens of the ingestion service account, renewed shortly before they expire."""

    def __init__(self, oidc: OidcClient, clock: Clock) -> None:
        self._oidc = oidc
        self._clock = clock
        self._token: str | None = None
        self._expires_at = datetime.min.replace(tzinfo=UTC)

    async def get(self, *, renew: bool = False) -> str:
        if renew or self._token is None or self._clock() >= self._expires_at - TOKEN_MARGIN:
            try:
                tokens = await self._oidc.client_credentials()
            except ProviderUnavailableError as error:
                raise DocumentStoreUnavailableError(str(error)) from error
            except OidcError as error:
                msg = f"the SSO refused the ingestion client: {error}"
                raise DocumentStoreError(msg) from error
            self._token, self._expires_at = tokens.access_token, tokens.access_expires_at
        return self._token


class DocumentStoreClient:
    def __init__(
        self,
        *,
        base_url: str,
        tokens: ServiceTokens,
        http: httpx2.AsyncClient,
        max_bytes: int,
    ) -> None:
        self._base_url = base_url
        self._tokens = tokens
        self._http = http
        self._max_bytes = max_bytes

    async def list_versions(self) -> list[ListedVersion]:
        body = await self._fetch("/documents", limit=self._max_bytes)
        try:
            return _Listing.model_validate_json(body).items
        except ValidationError as error:
            msg = f"unexpected document listing ({error.error_count()} errors)"
            raise DocumentStoreError(msg) from error

    async def download(self, listed: ListedVersion) -> bytes:
        """The file of one version, checked against the listing's size and SHA-256."""
        path = listed.file.url
        if not _FILE_PATH.fullmatch(path):
            msg = "file URL outside the document store's file paths"
            raise FileRejectedError(msg)
        if listed.file.size_bytes > self._max_bytes:
            msg = f"file larger than {self._max_bytes} bytes"
            raise FileRejectedError(msg)
        data = await self._fetch(path, limit=listed.file.size_bytes)
        if len(data) != listed.file.size_bytes:
            msg = "file size differs from the listing"
            raise FileRejectedError(msg)
        if hashlib.sha256(data).hexdigest() != listed.file.sha256:
            msg = "file SHA-256 differs from the listing"
            raise FileRejectedError(msg)
        if not data.startswith(b"%PDF-"):
            msg = "file is not a PDF"
            raise FileRejectedError(msg)
        return data

    async def _fetch(self, path: str, *, limit: int) -> bytes:
        """GET a path of the store; a 401 renews the token once. Reads at most ``limit`` bytes."""
        for renew in (False, True):
            token = await self._tokens.get(renew=renew)
            try:
                async with self._http.stream(
                    "GET", self._base_url + path, headers=bearer(token, "*/*")
                ) as response:
                    if response.status_code == HTTPStatus.UNAUTHORIZED:
                        if renew:
                            msg = "document store refused the renewed token"
                            raise DocumentStoreError(msg)
                        continue  # the token expired early or was revoked
                    _check_status(response.status_code)
                    body, complete = await read_limited(response, limit)
                    if not complete:
                        msg = "response larger than expected"
                        raise FileRejectedError(msg)
                    return body
            except httpx2.HTTPError as error:
                raise DocumentStoreUnavailableError(type(error).__name__) from error
        raise AssertionError  # pragma: no cover - the second attempt returns or raises


def _check_status(status_code: int) -> None:
    if status_code != HTTPStatus.OK:
        msg = f"document store answered {status_code}"
        unavailable = status_code >= HTTPStatus.INTERNAL_SERVER_ERROR
        raise (DocumentStoreUnavailableError if unavailable else DocumentStoreError)(msg)
