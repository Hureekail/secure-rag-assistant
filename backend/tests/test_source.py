"""The document store client: service-account tokens, the listing and checked downloads."""

import hashlib
from collections.abc import AsyncIterator

import httpx2
import pytest
from pydantic import SecretStr

from exhibition_assistant.auth.oidc import OidcClient
from exhibition_assistant.ingestion.source import (
    DocumentStoreClient,
    DocumentStoreError,
    DocumentStoreUnavailableError,
    FileRejectedError,
    ListedFile,
    ListedVersion,
    ServiceTokens,
)
from tests import documents
from tests.fakes import (
    INGESTION_CLIENT_ID,
    INTERNAL_URL,
    ISSUER,
    TOKEN_LIFETIME_SECONDS,
    Clock,
    FakeProvider,
)

pytestmark = pytest.mark.anyio

STORE_URL = "http://store.test"
MAX_BYTES = 1024 * 1024


class FakeDocumentStore:
    """The document store's two endpoints, accepting the ingestion account's tokens only."""

    def __init__(self, provider: FakeProvider) -> None:
        self.provider = provider
        self.listing: object = {
            "items": [item.model_dump(mode="json") for item in documents.listed_versions()]
        }
        self.files = documents.files()
        self.status_code: int | None = None
        self.reachable = True
        self.rejected_tokens: set[str] = set()
        self.requests: list[httpx2.Request] = []
        self.transport = httpx2.MockTransport(self._handle)

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if not self.reachable:
            message = "connection refused"
            raise httpx2.ConnectError(message, request=request)
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        if (
            scheme != "Bearer"
            or token not in self.provider.service_tokens
            or token in self.rejected_tokens
        ):
            return httpx2.Response(401)
        if self.status_code is not None:
            return httpx2.Response(self.status_code)
        if request.url.path == "/documents":
            return httpx2.Response(200, json=self.listing)
        parts = request.url.path.split("/")  # /documents/{id}/versions/{n}/file
        data = self.files.get((parts[2], int(parts[4])))
        return httpx2.Response(404) if data is None else httpx2.Response(200, content=data)


@pytest.fixture
def store(provider: FakeProvider) -> FakeDocumentStore:
    return FakeDocumentStore(provider)


@pytest.fixture
async def http(
    provider: FakeProvider, store: FakeDocumentStore
) -> AsyncIterator[httpx2.AsyncClient]:
    async with httpx2.AsyncClient(
        transport=provider.transport, mounts={STORE_URL: store.transport}
    ) as client:
        yield client


def make_client(
    provider: FakeProvider, http: httpx2.AsyncClient, clock: Clock, *, secret: str | None = None
) -> DocumentStoreClient:
    oidc = OidcClient(
        issuer=ISSUER,
        internal_url=INTERNAL_URL,
        client_id=INGESTION_CLIENT_ID,
        client_secret=SecretStr(provider.ingestion_secret if secret is None else secret),
        http=http,
        clock=clock,
    )
    return DocumentStoreClient(
        base_url=STORE_URL, tokens=ServiceTokens(oidc, clock), http=http, max_bytes=MAX_BYTES
    )


@pytest.fixture
def client(provider: FakeProvider, http: httpx2.AsyncClient, clock: Clock) -> DocumentStoreClient:
    return make_client(provider, http, clock)


def token_requests(provider: FakeProvider) -> int:
    return len(provider.requests_to("/token"))


async def test_the_listing_is_read_with_a_service_account_token(
    client: DocumentStoreClient, store: FakeDocumentStore, provider: FakeProvider
) -> None:
    listed = await client.list_versions()

    assert listed == list(documents.listed_versions())
    assert store.requests[0].headers["authorization"] == f"Bearer {provider.service_tokens[0]}"


async def test_a_download_is_checked_against_the_listing(client: DocumentStoreClient) -> None:
    item = documents.listed("DOC-A-HANDLING", 2)

    data = await client.download(item)

    assert hashlib.sha256(data).hexdigest() == item.file.sha256
    assert data == documents.pdf_bytes("DOC-A-HANDLING", 2)


async def test_the_token_is_reused_until_shortly_before_it_expires(
    client: DocumentStoreClient, provider: FakeProvider, clock: Clock
) -> None:
    await client.list_versions()
    await client.list_versions()
    assert token_requests(provider) == 1

    clock.advance(seconds=TOKEN_LIFETIME_SECONDS - 20)
    await client.list_versions()

    assert token_requests(provider) == 2


async def test_a_refused_token_is_renewed_once(
    client: DocumentStoreClient, store: FakeDocumentStore, provider: FakeProvider
) -> None:
    await client.list_versions()
    store.rejected_tokens.add(provider.service_tokens[0])  # revoked before it expired

    assert await client.list_versions()
    assert token_requests(provider) == 2


async def test_a_store_that_refuses_every_token_is_an_error(
    client: DocumentStoreClient, store: FakeDocumentStore, provider: FakeProvider
) -> None:
    store.rejected_tokens = _Everything()

    with pytest.raises(DocumentStoreError, match="renewed token") as raised:
        await client.list_versions()

    assert not isinstance(raised.value, DocumentStoreUnavailableError)
    assert token_requests(provider) == 2


class _Everything(set[str]):
    def __contains__(self, _item: object) -> bool:
        return True


@pytest.mark.parametrize(
    ("status_code", "error"),
    [
        (500, DocumentStoreUnavailableError),
        (503, DocumentStoreUnavailableError),
        (403, DocumentStoreError),
        (404, DocumentStoreError),
    ],
)
async def test_error_answers_are_outages_or_errors(
    client: DocumentStoreClient,
    store: FakeDocumentStore,
    status_code: int,
    error: type[Exception],
) -> None:
    store.status_code = status_code

    with pytest.raises(error) as raised:
        await client.list_versions()

    is_outage = isinstance(raised.value, DocumentStoreUnavailableError)
    assert is_outage == (status_code >= 500)


async def test_an_unreachable_store_or_sso_is_an_outage(
    client: DocumentStoreClient, store: FakeDocumentStore, provider: FakeProvider
) -> None:
    store.reachable = False
    with pytest.raises(DocumentStoreUnavailableError):
        await client.list_versions()

    provider.available = False
    with pytest.raises(DocumentStoreUnavailableError):
        await client.list_versions()


async def test_a_wrong_client_secret_is_an_error_not_an_outage(
    provider: FakeProvider, http: httpx2.AsyncClient, clock: Clock
) -> None:
    client = make_client(provider, http, clock, secret="wrong-secret")  # noqa: S106

    with pytest.raises(DocumentStoreError, match="refused the ingestion client") as raised:
        await client.list_versions()

    assert not isinstance(raised.value, DocumentStoreUnavailableError)


async def test_an_unexpected_listing_is_an_error(
    client: DocumentStoreClient, store: FakeDocumentStore
) -> None:
    store.listing = {"items": [{"document_id": "../etc", "version": 0}]}

    with pytest.raises(DocumentStoreError, match="unexpected document listing"):
        await client.list_versions()


@pytest.mark.parametrize(
    "url",
    [
        "https://elsewhere.example/documents/DOC-A-HANDLING/versions/2/file",
        "/documents/../admin/versions/2/file",
        "/documents/DOC-A-HANDLING/versions/2/file?redirect=1",
        "//elsewhere.example/documents/DOC-A-HANDLING/versions/2/file",
    ],
)
async def test_files_are_only_fetched_from_the_stores_file_paths(
    client: DocumentStoreClient, store: FakeDocumentStore, url: str
) -> None:
    item = documents.listed("DOC-A-HANDLING", 2)
    moved = item.model_copy(update={"file": item.file.model_copy(update={"url": url})})

    with pytest.raises(FileRejectedError, match="outside"):
        await client.download(moved)

    assert store.requests == []


def with_file(item: ListedVersion, **changes: object) -> ListedVersion:
    file = ListedFile.model_validate({**item.file.model_dump(), **changes})
    return item.model_copy(update={"file": file})


async def test_a_file_that_differs_from_the_listing_is_rejected(
    client: DocumentStoreClient,
) -> None:
    item = documents.listed("DOC-A-HANDLING", 2)

    with pytest.raises(FileRejectedError, match="SHA-256"):
        await client.download(with_file(item, sha256="0" * 64))
    with pytest.raises(FileRejectedError, match="larger than expected"):
        await client.download(with_file(item, size_bytes=item.file.size_bytes - 1))
    with pytest.raises(FileRejectedError, match="size differs"):
        await client.download(with_file(item, size_bytes=item.file.size_bytes + 1))


async def test_a_file_over_the_size_limit_is_not_downloaded(
    client: DocumentStoreClient, store: FakeDocumentStore
) -> None:
    item = with_file(documents.listed("DOC-A-HANDLING", 2), size_bytes=MAX_BYTES + 1)

    with pytest.raises(FileRejectedError, match="larger than"):
        await client.download(item)

    assert store.requests == []


async def test_a_file_that_is_not_a_pdf_is_rejected(
    client: DocumentStoreClient, store: FakeDocumentStore
) -> None:
    data = b"<html>not a pdf</html>"
    store.files[("DOC-A-HANDLING", 2)] = data
    item = with_file(
        documents.listed("DOC-A-HANDLING", 2),
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
    )

    with pytest.raises(FileRejectedError, match="not a PDF"):
        await client.download(item)
