"""Test doubles for the login (an OpenID provider, a session store, a clock) and settings."""

import base64
import hashlib
import os
import re
import secrets
import time
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, unquote_plus, urlsplit
from uuid import UUID

import httpx2
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver

from exhibition_assistant.auth.identity import Access, access_from_groups
from exhibition_assistant.auth.service import Session
from exhibition_assistant.auth.sessions import SessionRecord
from exhibition_assistant.config import Settings
from exhibition_assistant.ingestion.chunking import split_sentences
from exhibition_assistant.llm.model import ChatModel, Completion, Message, Purpose
from exhibition_assistant.llm.prompting import load_prompts
from exhibition_assistant.llm.simulated import SimulatedModel
from exhibition_assistant.observability.scores import RatingScores
from exhibition_assistant.privacy.masking import EMAIL, PHONE
from exhibition_assistant.privacy.placeholders import (
    DocumentValueVault,
    PlaceholderVault,
    SealedPlaceholder,
)
from exhibition_assistant.retrieval.search import IndexNotReadyError, Passage, PassageSentence
from exhibition_assistant.services import Services, create_auth_service
from exhibition_assistant.tools.records import (
    Exhibit,
    LookupFailedError,
    LookupUnavailableError,
    Transport,
)
from exhibition_assistant.tools.runner import ToolRunner
from exhibition_assistant.workflow.assistant import Assistant
from exhibition_assistant.workflow.citations import (
    CitedFile,
    CitedFileNotFoundError,
    CitedFileUnavailableError,
)
from exhibition_assistant.workflow.graph.checkpoints import state_serializer
from exhibition_assistant.workflow.graph.context import Limits, PassageSearch
from exhibition_assistant.workflow.grounding import SupportScorer
from exhibition_assistant.workflow.metrics import (
    NO_FILTER,
    MetricsFilter,
    MetricsStore,
    QuestionMetrics,
    QuestionSort,
)
from exhibition_assistant.workflow.store import (
    Chat,
    ChatStore,
    RateResult,
    Rating,
    ReviewFlag,
    StoredMessage,
)

ISSUER = "http://sso.test/realms/exhibitions"
INTERNAL_URL = "http://sso.internal/realms/exhibitions"
CLIENT_ID = "assistant-web"
CLIENT_SECRET = "test-only-client-secret"  # noqa: S105 - a fixture value, not a credential
INGESTION_CLIENT_ID = "assistant-ingestion"
INGESTION_CLIENT_SECRET = "test-only-ingestion-secret"  # noqa: S105 - a fixture value
TOKEN_LIFETIME_SECONDS = 300
# A fresh session master key for each test run (32 bytes, hex), so none is ever committed.
TEST_SESSION_KEY = os.environ.get("TEST_SESSION_KEY") or secrets.token_hex(32)
TEST_DOCUMENT_KEY = secrets.token_hex(32)

_OIDC = "/protocol/openid-connect"
_INTERNAL_HOST = urlsplit(INTERNAL_URL).hostname
_REALM_PATH = urlsplit(INTERNAL_URL).path


_KEYS: dict[str, rsa.RSAPrivateKey] = {}


def rsa_key(name: str) -> rsa.RSAPrivateKey:
    """One RSA key per name for the whole test run, because generating keys is slow."""
    if name not in _KEYS:
        _KEYS[name] = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return _KEYS[name]


@dataclass
class FakeUser:
    subject: str
    username: str
    groups: list[str]


def demo_users() -> dict[str, FakeUser]:
    """The demo users of the stand-in realm (mock-systems/keycloak)."""
    return {
        "anna": FakeUser(
            "0b5e1d0c-anna", "anna", ["/venues/A", "/tools/get_exhibit", "/tools/get_transport"]
        ),
        "bohdan": FakeUser("6f2a9c41-bohdan", "bohdan", ["/venues/B", "/tools/get_exhibit"]),
        "claire": FakeUser(
            "d83c7e5a-claire",
            "claire",
            ["/venues/A", "/venues/C", "/tools/get_exhibit", "/tools/get_transport"],
        ),
        "admin": FakeUser("4c19e7b2-admin", "admin", ["/roles/admin"]),
    }


def venue_users() -> dict[str, Access]:
    """The demo users who have venues, with the access their groups grant."""
    access = {name: access_from_groups(user.groups) for name, user in demo_users().items()}
    return {name: granted for name, granted in access.items() if granted.venues}


@dataclass(frozen=True)
class _Grant:
    username: str
    redirect_uri: str
    code_challenge: str
    nonce: str


def _s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _form(request: httpx2.Request) -> dict[str, str]:
    return {key: values[0] for key, values in parse_qs(request.content.decode()).items()}


def _oauth_error(status_code: int, code: str) -> httpx2.Response:
    return httpx2.Response(status_code, json={"error": code})


class FakeProvider:
    """A small OpenID provider served through ``httpx2.MockTransport``.

    It covers what the assistant uses: discovery, signing keys, the authorization code grant
    with PKCE, refresh and logout for the web client, and the client credentials grant for the
    ingestion service account. As Keycloak does behind a public hostname, discovery names public
    URLs, while the provider answers only on its internal address.
    """

    def __init__(self) -> None:
        self.users = demo_users()
        self.available = True
        self.client_secret = CLIENT_SECRET
        self.ingestion_secret = INGESTION_CLIENT_SECRET
        # Access tokens of the ingestion service account; a resource server accepts these.
        self.service_tokens: list[str] = []
        self.discovery_issuer = ISSUER
        self.signing_kid = "key-1"
        self.published_kids = ["key-1"]
        self.include_id_token = True
        # Merged into every ID token issued from now on; a value of None removes the claim.
        self.claim_overrides: dict[str, Any] = {}
        # When set, the token endpoint answers with this instead of issuing tokens.
        self.token_response: Callable[[], httpx2.Response] | None = None
        self.requests: list[httpx2.Request] = []
        self.issued: list[str] = []
        self.logged_out: list[str] = []
        self._codes: dict[str, _Grant] = {}
        self._refresh_tokens: dict[str, str] = {}
        self.transport = httpx2.MockTransport(self._handle)

    def http_client(self) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=self.transport)

    def approve(self, authorization_url: str, username: str) -> dict[str, str]:
        """Play the user signing in on the login page; return the callback's query."""
        parts = urlsplit(authorization_url)
        assert f"{parts.scheme}://{parts.netloc}{parts.path}" == f"{ISSUER}{_OIDC}/auth"
        query = {key: values[0] for key, values in parse_qs(parts.query).items()}
        assert query["response_type"] == "code"
        assert query["client_id"] == CLIENT_ID
        assert query["scope"] == "openid"
        assert query["code_challenge_method"] == "S256"
        code = secrets.token_urlsafe(24)
        self._codes[code] = _Grant(
            username=username,
            redirect_uri=query["redirect_uri"],
            code_challenge=query["code_challenge"],
            nonce=query["nonce"],
        )
        return {"code": code, "state": query["state"]}

    def revoke(self, username: str) -> None:
        """End the user's SSO session, as an administrator or a logout would."""
        self._refresh_tokens = {
            token: owner for token, owner in self._refresh_tokens.items() if owner != username
        }

    def id_token(
        self, username: str, *, nonce: str | None = None, kid: str | None = None, **claims: Any
    ) -> str:
        """An ID token for ``username``; ``claims`` override or, when None, remove claims."""
        user = self.users[username]
        now = int(time.time())
        body: dict[str, Any] = {
            "iss": ISSUER,
            "sub": user.subject,
            "aud": CLIENT_ID,
            "azp": CLIENT_ID,
            "iat": now,
            "exp": now + TOKEN_LIFETIME_SECONDS,
            "preferred_username": user.username,
            "groups": list(user.groups),
            "nonce": nonce,
        }
        body.update(self.claim_overrides)
        body.update(claims)
        kid = kid or self.signing_kid
        return jwt.encode(
            {key: value for key, value in body.items() if value is not None},
            rsa_key(kid),
            algorithm="RS256",
            headers={"kid": kid},
        )

    def requests_to(self, path: str) -> list[httpx2.Request]:
        return [request for request in self.requests if request.url.path.endswith(path)]

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if not self.available:
            message = "connection refused"
            raise httpx2.ConnectError(message, request=request)
        if request.url.host != _INTERNAL_HOST:
            return httpx2.Response(404)
        routes: dict[tuple[str, str], Callable[[httpx2.Request], httpx2.Response]] = {
            ("GET", "/.well-known/openid-configuration"): self._discovery,
            ("GET", f"{_OIDC}/certs"): self._keys,
            ("POST", f"{_OIDC}/token"): self._token,
            ("POST", f"{_OIDC}/logout"): self._logout,
        }
        route = routes.get((request.method, request.url.path.removeprefix(_REALM_PATH)))
        return route(request) if route else httpx2.Response(404)

    def _discovery(self, _request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            json={
                "issuer": self.discovery_issuer,
                "authorization_endpoint": f"{ISSUER}{_OIDC}/auth",
                "token_endpoint": f"{ISSUER}{_OIDC}/token",
                "jwks_uri": f"{ISSUER}{_OIDC}/certs",
                "end_session_endpoint": f"{ISSUER}{_OIDC}/logout",
            },
        )

    def _keys(self, _request: httpx2.Request) -> httpx2.Response:
        keys = []
        for kid in self.published_kids:
            jwk = RSAAlgorithm.to_jwk(rsa_key(kid).public_key(), as_dict=True)
            keys.append({**jwk, "kid": kid, "use": "sig", "alg": "RS256"})
        return httpx2.Response(200, json={"keys": keys})

    def _authenticated_client(self, request: httpx2.Request) -> str | None:
        """The client ID of a request with valid client credentials (HTTP Basic)."""
        scheme, _, encoded = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() != "basic":
            return None
        try:
            decoded = base64.b64decode(encoded, validate=True).decode("utf-8")
        except ValueError:
            return None
        client_id, _, secret = (unquote_plus(part) for part in decoded.partition(":"))
        secrets_by_client = {
            CLIENT_ID: self.client_secret,
            INGESTION_CLIENT_ID: self.ingestion_secret,
        }
        expected = secrets_by_client.get(client_id)
        return client_id if expected is not None and secret == expected else None

    def _token(self, request: httpx2.Request) -> httpx2.Response:  # noqa: PLR0911
        client = self._authenticated_client(request)
        if client is None:
            return _oauth_error(401, "invalid_client")
        if self.token_response is not None:
            return self.token_response()
        form = _form(request)
        if client == INGESTION_CLIENT_ID:
            # A service account: client credentials only, no refresh token, no ID token.
            if form.get("grant_type") != "client_credentials":
                return _oauth_error(400, "unauthorized_client")
            return self._issue_service_token()
        grants = {"authorization_code": self._redeem_code, "refresh_token": self._redeem_refresh}
        redeem = grants.get(form.get("grant_type", ""))
        if redeem is None:
            return _oauth_error(400, "unsupported_grant_type")
        granted = redeem(form)
        if granted is None:
            return _oauth_error(400, "invalid_grant")
        username, nonce = granted
        return self._issue(username, nonce=nonce)

    def _redeem_code(self, form: dict[str, str]) -> tuple[str, str | None] | None:
        """The user and nonce of an unused code, if the request matches its login."""
        grant = self._codes.pop(form.get("code", ""), None)
        if (
            grant is None
            or grant.redirect_uri != form.get("redirect_uri")
            or grant.code_challenge != _s256(form.get("code_verifier", ""))
        ):
            return None
        return grant.username, grant.nonce

    def _redeem_refresh(self, form: dict[str, str]) -> tuple[str, str | None] | None:
        """The user of a current refresh token; each refresh token works once."""
        username = self._refresh_tokens.pop(form.get("refresh_token", ""), None)
        return None if username is None else (username, None)

    def _issue(self, username: str, *, nonce: str | None) -> httpx2.Response:
        access_token = "at-" + secrets.token_urlsafe(32)
        refresh_token = "rt-" + secrets.token_urlsafe(32)
        id_token = self.id_token(username, nonce=nonce)
        self._refresh_tokens[refresh_token] = username
        self.issued += [access_token, refresh_token, id_token]
        body: dict[str, Any] = {
            "access_token": access_token,
            "token_type": "Bearer",
            "expires_in": TOKEN_LIFETIME_SECONDS,
            "refresh_token": refresh_token,
            "scope": "openid",
        }
        if self.include_id_token:
            body["id_token"] = id_token
        return httpx2.Response(200, json=body)

    def _issue_service_token(self) -> httpx2.Response:
        access_token = "st-" + secrets.token_urlsafe(32)
        self.service_tokens.append(access_token)
        self.issued.append(access_token)
        return httpx2.Response(
            200,
            json={
                "access_token": access_token,
                "token_type": "Bearer",
                "expires_in": TOKEN_LIFETIME_SECONDS,
                "scope": "profile",
            },
        )

    def _logout(self, request: httpx2.Request) -> httpx2.Response:
        if self._authenticated_client(request) != CLIENT_ID:
            return _oauth_error(401, "invalid_client")
        username = self._refresh_tokens.get(_form(request).get("refresh_token", ""))
        if username is None:
            return _oauth_error(400, "invalid_grant")
        self.revoke(username)
        self.logged_out.append(username)
        return httpx2.Response(204)


class MemorySessionStore:
    """A ``SessionStore`` in memory, following the rules of the Postgres store."""

    def __init__(self) -> None:
        self.records: dict[bytes, SessionRecord] = {}

    async def insert(self, record: SessionRecord) -> None:
        if record.id_hash in self.records:
            msg = "duplicate session"
            raise KeyError(msg)
        self.records[record.id_hash] = record

    async def get(self, id_hash: bytes) -> SessionRecord | None:
        return self.records.get(id_hash)

    async def update_tokens(self, record: SessionRecord) -> None:
        stored = self.records.get(record.id_hash)
        if stored is not None:
            self.records[record.id_hash] = replace(
                stored,
                venues=record.venues,
                tools=record.tools,
                roles=record.roles,
                sealed_tokens=record.sealed_tokens,
                tokens_expire_at=record.tokens_expire_at,
            )

    async def touch(self, id_hash: bytes, seen_at: datetime) -> None:
        record = self.records.get(id_hash)
        if record is not None and record.last_seen_at < seen_at:
            self.records[id_hash] = replace(record, last_seen_at=seen_at)

    async def delete(self, id_hash: bytes) -> None:
        self.records.pop(id_hash, None)

    async def delete_expired(self, now: datetime, idle: timedelta) -> int:
        expired = [
            id_hash
            for id_hash, record in self.records.items()
            if record.expires_at <= now or record.last_seen_at <= now - idle
        ]
        for id_hash in expired:
            del self.records[id_hash]
        return len(expired)


class Clock:
    """A clock that tests move by hand."""

    def __init__(self) -> None:
        self.now = datetime.now(UTC).replace(microsecond=0)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> None:
        self.now += timedelta(**delta)


def make_settings(**overrides: Any) -> Settings:
    """Settings for tests: the fake provider, and plain HTTP cookies for the test client.

    ``model_validate`` skips environment variables and secret files, so nothing on the
    machine running the tests leaks in.
    """
    values: dict[str, Any] = {
        "environment": "test",
        "log_level": "WARNING",
        "public_url": "http://testserver",
        "oidc_issuer": ISSUER,
        "oidc_internal_url": INTERNAL_URL,
        "oidc_client_id": CLIENT_ID,
        "oidc_client_secret": CLIENT_SECRET,
        "session_key": TEST_SESSION_KEY,
        "document_key": TEST_DOCUMENT_KEY,
        "cookie_secure": False,
    }
    values.update(overrides)
    return Settings.model_validate(values)


async def _database_ready() -> bool:
    return True


class MemoryExhibits:
    """Exhibit lookups from memory, filtered by venue like the real reader."""

    def __init__(self, exhibits: Iterable[Exhibit] = (), *, available: bool = True) -> None:
        self.exhibits = {exhibit.id: exhibit for exhibit in exhibits}
        self.available = available
        self.calls: list[tuple[tuple[str, ...], tuple[str, ...]]] = []

    async def get(
        self, exhibit_ids: Collection[str], venues: Collection[str]
    ) -> dict[str, Exhibit]:
        self.calls.append((tuple(exhibit_ids), tuple(venues)))
        if not self.available:
            raise LookupUnavailableError("collections")
        return {
            exhibit_id: exhibit
            for exhibit_id in exhibit_ids
            if (exhibit := self.exhibits.get(exhibit_id)) is not None and exhibit.venue in venues
        }


class MemoryTransports:
    """Transport lookups from memory, filtered by venue like the real reader."""

    def __init__(
        self, transports: Iterable[Transport] = (), *, failure: LookupFailedError | None = None
    ) -> None:
        self.transports = {transport.id: transport for transport in transports}
        self.failure = failure
        self.calls: list[tuple[str, tuple[str, ...], str]] = []

    async def get(
        self, transport_id: str, *, venues: Collection[str], token: str
    ) -> Transport | None:
        self.calls.append((transport_id, tuple(venues), token))
        if self.failure is not None:
            raise self.failure
        transport = self.transports.get(transport_id)
        return transport if transport is not None and transport.venue in venues else None


class MemoryChatStore:
    """Chats in memory, with the same rules as the Postgres store."""

    def __init__(self) -> None:
        self.chats: dict[UUID, Chat] = {}
        self.busy: dict[UUID, datetime] = {}
        self.sealed: dict[UUID, list[SealedPlaceholder]] = {}
        self.stored: list[StoredMessage] = []
        self.reviews: list[tuple[ReviewFlag, UUID]] = []

    async def create_chat(self, chat: Chat) -> None:
        self.chats[chat.id] = chat

    async def get_chat(self, chat_id: UUID, subject: str) -> Chat | None:
        chat = self.chats.get(chat_id)
        return chat if chat is not None and chat.subject == subject else None

    async def list_chats(self, subject: str, limit: int = 50) -> list[Chat]:
        own = [chat for chat in self.chats.values() if chat.subject == subject]
        own.sort(key=lambda chat: chat.updated_at, reverse=True)
        listed = []
        for chat in own[:limit]:
            first = next((m.question for m in self.stored if m.chat_id == chat.id), None)
            listed.append(replace(chat, title=first))
        return listed

    async def delete_chat(self, chat_id: UUID, subject: str) -> bool:
        if await self.get_chat(chat_id, subject) is None:
            return False
        del self.chats[chat_id]
        self.sealed.pop(chat_id, None)
        self.stored = [m for m in self.stored if m.chat_id != chat_id]
        return True

    async def claim(self, chat_id: UUID, now: datetime, until: datetime) -> bool:
        if chat_id not in self.chats:
            return False
        busy = self.busy.get(chat_id)
        if busy is not None and busy > now:
            return False
        self.busy[chat_id] = until
        return True

    async def release(self, chat_id: UUID) -> None:
        self.busy.pop(chat_id, None)

    async def is_busy(self, chat_id: UUID, now: datetime) -> bool:
        busy = self.busy.get(chat_id)
        return busy is not None and busy > now

    async def placeholders(self, chat_ids: Sequence[UUID]) -> dict[UUID, list[SealedPlaceholder]]:
        return {chat_id: list(self.sealed.get(chat_id, [])) for chat_id in chat_ids}

    async def messages(self, chat_id: UUID, *, last: int | None = None) -> list[StoredMessage]:
        found = [message for message in self.stored if message.chat_id == chat_id]
        if last is not None:
            return found[len(found) - last :] if last else []
        return found

    async def save_turn(
        self,
        message: StoredMessage,
        placeholders: Sequence[SealedPlaceholder],
        reviews: Sequence[ReviewFlag],
    ) -> None:
        if any(stored.id == message.id for stored in self.stored):
            return
        known = {sealed.tag for sealed in self.sealed.get(message.chat_id, [])}
        assert not known & {sealed.tag for sealed in placeholders}, "placeholder stored twice"
        self.sealed.setdefault(message.chat_id, []).extend(placeholders)
        self.stored.append(message)
        self.reviews.extend((review, message.id) for review in reviews)
        chat = self.chats[message.chat_id]
        self.chats[chat.id] = replace(chat, updated_at=max(chat.updated_at, message.created_at))

    async def rate(
        self, chat_id: UUID, message_id: UUID, rating: Rating | None
    ) -> tuple[RateResult, str | None]:
        for index, message in enumerate(self.stored):
            if message.id == message_id and message.chat_id == chat_id:
                if message.outcome != "answered":
                    return "not_an_answer", None
                self.stored[index] = replace(message, rating=rating)
                return "rated", message.trace_id
        return "not_found", None


class RecordingModel:
    """Wraps a model and keeps every request it got, to check what a model may see."""

    def __init__(self, inner: ChatModel | None = None) -> None:
        self.inner = inner or SimulatedModel()
        self.calls: list[tuple[Purpose, list[Message], list[Mapping[str, Any]]]] = []

    @property
    def provider(self) -> str:
        return self.inner.provider

    def model_id(self, purpose: Purpose) -> str:
        return self.inner.model_id(purpose)

    async def complete(
        self,
        purpose: Purpose,
        messages: Sequence[Message],
        *,
        tools: Sequence[Mapping[str, Any]] = (),
    ) -> Completion:
        self.calls.append((purpose, list(messages), list(tools)))
        return await self.inner.complete(purpose, messages, tools=tools)

    def purposes(self) -> list[Purpose]:
        return [purpose for purpose, _, _ in self.calls]

    def seen_text(self) -> str:
        """Everything the models were sent, as one text."""
        return "\n".join(m.content for _, messages, _ in self.calls for m in messages)


class FakeSearch:
    """Search over given passages: venue filter as in production, no ranking."""

    def __init__(self, passages: Iterable[Passage] = (), *, ready: bool = True) -> None:
        self.passages = list(passages)
        self.ready = ready
        self.questions: list[tuple[str, tuple[str, ...]]] = []

    async def search(self, question: str, venues: Collection[str], *, limit: int) -> list[Passage]:
        self.questions.append((question, tuple(venues)))
        if not self.ready:
            msg = "index still being built"
            raise IndexNotReadyError(msg)
        found = [p for p in self.passages if set(p.venues) & set(venues)]
        return found[:limit] if limit is not None else found

    async def still_current(self, passages: Collection[Passage], venues: Collection[str]) -> bool:
        served = {(p.document_id, p.version) for p in self.passages if set(p.venues) & set(venues)}
        return {(p.document_id, p.version) for p in passages} <= served


def passage(  # noqa: PLR0913 - a passage with sensible defaults
    text: str = "After delivery, a crate may wait in the loading bay for up to 12 hours.",
    *,
    document_id: str = "DOC-A-HANDLING",
    version: int = 2,
    venues: tuple[str, ...] = ("A",),
    title: str = "Handling guide",
    flags: frozenset[str] = frozenset(),
    values: tuple[SealedPlaceholder, ...] = (),
) -> Passage:
    return Passage(
        document_id=document_id,
        version=version,
        title=title,
        doc_type="handling_guide",
        language="en",
        venues=venues,
        approved_at=datetime(2026, 11, 3, 9, 0, tzinfo=UTC),
        heading_path=("6. Arrival",),
        page_start=2,
        page_end=2,
        text=text,
        flags=flags,
        similarity=0.9,
        values=values,
        sentences=tuple(PassageSentence(sentence, 2) for sentence in split_sentences(text)),
    )


def document_vault() -> DocumentValueVault:
    """Seals and opens document values with the tests' document key (ADR-0019)."""
    return DocumentValueVault(bytes.fromhex(TEST_DOCUMENT_KEY))


class PatternFinder:
    """Finds phone numbers and e-mail addresses only; the real masker has its own tests."""

    _PATTERNS = (
        (PHONE, re.compile(r"\+\d[\d ]{6,}\d")),
        (EMAIL, re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")),
    )

    def find_in_question(self, text: str) -> list[tuple[int, int, str]]:
        spans = [
            (match.start(), match.end(), entity)
            for entity, pattern in self._PATTERNS
            for match in pattern.finditer(text)
        ]
        return sorted(spans)


@dataclass
class MemoryCitedFiles:
    """Cited files from memory: (document, version) to venues and content."""

    files: dict[tuple[str, int], tuple[tuple[str, ...], bytes]] = field(default_factory=dict)
    available: bool = True
    tokens: list[str] = field(default_factory=list)

    async def read(
        self, document_id: str, version: int, *, venues: Collection[str], token: str
    ) -> CitedFile:
        self.tokens.append(token)
        if not self.available:
            raise CitedFileUnavailableError
        stored = self.files.get((document_id, version))
        if stored is None or not set(stored[0]) & set(venues):
            raise CitedFileNotFoundError
        return CitedFile(filename=f"{document_id}-v{version}.pdf", content=stored[1])


def user_session(
    username: str = "anna",
    *,
    venues: tuple[str, ...] = ("A",),
    tools: tuple[str, ...] = ("get_exhibit", "get_transport"),
) -> Session:
    return Session(
        subject=f"subject-{username}",
        username=username,
        venues=venues,
        tools=tools,
        csrf_token=secrets.token_urlsafe(16),
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        access_token=secrets.token_urlsafe(16),
    )


def memory_checkpointer() -> InMemorySaver:
    """Checkpoints in memory, sealed and type-checked as in production."""
    return InMemorySaver(serde=state_serializer(bytes.fromhex(TEST_SESSION_KEY)))


def make_assistant(  # noqa: PLR0913 - every collaborator can be replaced
    *,
    clock: Callable[[], datetime],
    store: ChatStore | None = None,
    search: PassageSearch | None = None,
    tools: ToolRunner | None = None,
    model: ChatModel | None = None,
    limits: Limits | None = None,
    metrics: MetricsStore | None = None,
    prompt_version: str = "v5",
    support: SupportScorer | None = None,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    scores: RatingScores | None = None,
) -> Assistant:
    return Assistant(
        store=store or MemoryChatStore(),
        masker=PatternFinder(),
        search=search or FakeSearch(),
        tools=tools
        or ToolRunner(exhibits=MemoryExhibits(), transports=MemoryTransports(), clock=clock),
        model=model or SimulatedModel(),
        prompts=load_prompts(prompt_version),
        vault=PlaceholderVault(bytes.fromhex(TEST_SESSION_KEY)),
        documents=document_vault(),
        metrics=metrics if metrics is not None else MemoryMetricsStore(),
        checkpointer=checkpointer or memory_checkpointer(),
        clock=clock,
        limits=limits,
        support=support,
        scores=scores,
    )


class RecordingScores:
    """Keeps every rating the assistant would send to Langfuse (ADR-0032)."""

    def __init__(self) -> None:
        self.sent: list[tuple[UUID, str, Rating | None]] = []

    async def rated(self, message_id: UUID, trace_id: str, rating: Rating | None) -> None:
        self.sent.append((message_id, trace_id, rating))


class FixedSupport:
    """Support scores without the embedding model: a set score per part text, else ``score``."""

    def __init__(self, score: float = 0.9, threshold: float = 0.84, **by_part: float) -> None:
        self.score = score
        self.by_part = by_part
        self.pairs: list[tuple[str, str]] = []
        self._threshold = threshold

    @property
    def threshold(self) -> float:
        return self._threshold

    def scores(self, pairs: Sequence[tuple[str, str]]) -> list[float]:
        self.pairs.extend(pairs)
        return [self.by_part.get(part, self.score) for part, _ in pairs]


class MemoryMetricsStore:
    """Keeps saved question metrics and answers with simple views; the SQL has its own tests."""

    def __init__(self) -> None:
        self.saved: list[QuestionMetrics] = []
        self.reports: list[tuple[int, Mapping[str, int], MetricsFilter]] = []
        self.pages: list[dict[str, Any]] = []

    async def save(self, metrics: QuestionMetrics) -> None:
        self.saved.append(metrics)

    async def report(
        self,
        days: int,
        now: datetime,
        daily_limits: Mapping[str, int],
        *,
        filters: MetricsFilter = NO_FILTER,
    ) -> dict[str, Any]:
        self.reports.append((days, daily_limits, filters))
        return {"days": days, "generated_at": now.isoformat(), "questions": len(self.saved)}

    async def questions(  # noqa: PLR0913 - as the protocol
        self,
        days: int,
        now: datetime,
        *,
        filters: MetricsFilter = NO_FILTER,
        sort: QuestionSort = "newest",
        page: int = 1,
        page_size: int = 25,
    ) -> dict[str, Any]:
        self.pages.append(
            {"days": days, "filters": filters, "sort": sort, "page": page, "page_size": page_size}
        )
        found = [
            question
            for question in sorted(self.saved, key=lambda question: question.created_at)
            if filters.venue in {None, *question.venues}
            and filters.outcome in {None, question.outcome}
        ]
        if sort != "oldest":
            found.reverse()
        start = (page - 1) * page_size
        return {
            "days": days,
            "total": len(found),
            "page": page,
            "page_size": page_size,
            "sort": sort,
            "items": [question_view(question) for question in found[start : start + page_size]],
        }


def question_view(metrics: QuestionMetrics) -> dict[str, Any]:
    """A question as the metrics report shows it."""
    return {
        "id": str(metrics.id),
        "created_at": metrics.created_at.isoformat(),
        "venues": list(metrics.venues),
        "outcome": metrics.outcome,
        "reason": metrics.reason,
        "passages": metrics.passages,
        "tool": metrics.tool,
        "prompt_version": metrics.prompt_version,
        "steps_ms": dict(metrics.steps_ms),
        "total_ms": metrics.total_ms,
        "input_tokens": metrics.input_tokens,
        "output_tokens": metrics.output_tokens,
        "support": metrics.support,
        "weak_support": metrics.weak_support,
        "calls": [
            {
                "purpose": call.purpose,
                "model": call.model,
                "outcome": call.outcome,
                "status": call.status,
                "fallback": call.fallback,
                "attempts": call.attempts,
                "duration_ms": round(call.duration_ms),
                "input_tokens": call.input_tokens,
                "output_tokens": call.output_tokens,
            }
            for call in metrics.calls
        ],
    }


class MemoryUserStats:
    """Answers with an empty report, and notes whose report was asked for (ADR-0023)."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, int]] = []

    async def report(self, subject: str, days: int, now: datetime) -> dict[str, Any]:
        self.asked.append((subject, days))
        return {"days": days, "generated_at": now.isoformat(), "bucket": "day", "timeline": []}


class MemoryRatingCounts:
    """Answers with fixed counts, and notes what was asked for; the SQL has its own tests."""

    def __init__(self, answers: int = 0, helpful: int = 0, not_helpful: int = 0) -> None:
        self.counted = {"answers": answers, "helpful": helpful, "not_helpful": not_helpful}
        self.asked: list[tuple[int, MetricsFilter]] = []

    async def counts(
        self, days: int, now: datetime, *, filters: MetricsFilter = NO_FILTER
    ) -> dict[str, int]:
        del now  # the fake's counts do not depend on the time
        self.asked.append((days, filters))
        return dict(self.counted)


def make_services(  # noqa: PLR0913 - the fakes, plus optional replacements
    settings: Settings,
    provider: FakeProvider,
    store: MemorySessionStore,
    clock: Clock,
    *,
    assistant: Assistant | None = None,
    citations: MemoryCitedFiles | None = None,
    metrics: MemoryMetricsStore | None = None,
    user_stats: MemoryUserStats | None = None,
    ratings: MemoryRatingCounts | None = None,
) -> Services:
    """The app's services, wired as in production but to the fakes."""
    auth = create_auth_service(settings, http=provider.http_client(), store=store, clock=clock)
    tools = ToolRunner(exhibits=MemoryExhibits(), transports=MemoryTransports(), clock=clock)
    return Services(
        auth=auth,
        database_probe=_database_ready,
        tools=tools,
        assistant=assistant or make_assistant(clock=clock, tools=tools),
        citations=citations or MemoryCitedFiles(),
        metrics=metrics if metrics is not None else MemoryMetricsStore(),
        user_stats=user_stats if user_stats is not None else MemoryUserStats(),
        ratings=ratings if ratings is not None else MemoryRatingCounts(),
    )
