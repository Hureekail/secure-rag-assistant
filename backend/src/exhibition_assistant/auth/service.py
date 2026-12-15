"""Login, session loading with token refresh, and logout.

* Login: a sealed, short-lived cookie binds the SSO round trip to this browser (state, nonce and
  PKCE verifier). The callback checks all three before a session exists.
* Session: a random ID in an HttpOnly cookie. The server keeps its hash, the user's venues and
  tools, a CSRF token and the sealed SSO tokens. Sessions end after an idle period, at an
  absolute limit, or when the SSO stops refreshing them.
* Refresh: when the access token expires, the session is refreshed at the SSO, and venues and
  tools are read again from the new ID token. A user removed from a venue group loses it within
  one token lifetime (5 minutes in the stand-in realm).
"""

import hashlib
import hmac
import json
import re
import secrets
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any, Self

import structlog

from exhibition_assistant.auth.crypto import Sealer, SealError
from exhibition_assistant.auth.identity import ADMIN_ROLE, access_from_groups
from exhibition_assistant.auth.oidc import (
    InvalidGrantError,
    OidcClient,
    OidcError,
    ProviderUnavailableError,
    TokenResponse,
    new_pkce_pair,
)
from exhibition_assistant.auth.sessions import SessionRecord, SessionStore
from exhibition_assistant.clock import Clock, utc_now

logger = structlog.get_logger(__name__)

LOGIN_TIMEOUT = timedelta(minutes=10)
REFRESH_MARGIN = timedelta(seconds=30)
TOUCH_INTERVAL = timedelta(minutes=1)
_SESSION_ID = re.compile(r"[A-Za-z0-9_-]{43}")


@dataclass(frozen=True, slots=True)
class Session:
    """The signed-in user, as the rest of the back end sees it."""

    subject: str
    username: str
    venues: tuple[str, ...]
    tools: tuple[str, ...]
    csrf_token: str
    expires_at: datetime
    access_token: str = field(repr=False)
    roles: tuple[str, ...] = ()

    @property
    def is_admin(self) -> bool:
        return ADMIN_ROLE in self.roles


@dataclass(frozen=True, slots=True)
class LoginStart:
    redirect_url: str
    transaction: str


@dataclass(frozen=True, slots=True)
class LoginResult:
    session_id: str
    session: Session


class LoginError(Exception):
    """The login cannot complete; ``reason`` is a short code for logs, never shown to users."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class _Tokens:
    access_token: str
    access_expires_at: datetime
    refresh_token: str | None

    def to_bytes(self) -> bytes:
        return json.dumps(
            {
                "access_token": self.access_token,
                "access_expires_at": self.access_expires_at.isoformat(),
                "refresh_token": self.refresh_token,
            }
        ).encode("utf-8")

    @classmethod
    def from_bytes(cls, raw: bytes) -> Self:
        data = json.loads(raw)
        return cls(
            access_token=data["access_token"],
            access_expires_at=datetime.fromisoformat(data["access_expires_at"]),
            refresh_token=data["refresh_token"],
        )


def _hash(session_id: str) -> bytes:
    return hashlib.sha256(session_id.encode("ascii")).digest()


class AuthService:
    def __init__(  # noqa: PLR0913 - collaborators and limits, all required
        self,
        *,
        oidc: OidcClient,
        store: SessionStore,
        master_key: bytes,
        idle: timedelta,
        lifetime: timedelta,
        clock: Clock = utc_now,
    ) -> None:
        self._oidc = oidc
        self._store = store
        self._idle = idle
        self._lifetime = lifetime
        self._clock = clock
        self._token_sealer = Sealer(master_key, "session-tokens")
        self._login_sealer = Sealer(master_key, "login-transaction")

    @property
    def lifetime(self) -> timedelta:
        return self._lifetime

    async def start_login(self) -> LoginStart:
        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        verifier, challenge = new_pkce_pair()
        url = await self._oidc.authorization_url(state=state, nonce=nonce, code_challenge=challenge)
        payload = json.dumps(
            {
                "state": state,
                "nonce": nonce,
                "verifier": verifier,
                "issued_at": self._clock().isoformat(),
            }
        ).encode("utf-8")
        return LoginStart(redirect_url=url, transaction=self._login_sealer.seal_text(payload))

    async def complete_login(
        self,
        *,
        transaction: str | None,
        state: str | None,
        code: str | None,
        error: str | None,
    ) -> LoginResult:
        login = self._open_transaction(transaction)
        if state is None or not hmac.compare_digest(state.encode(), login["state"].encode()):
            raise LoginError("state_mismatch")
        if error is not None:
            raise LoginError("provider_error")
        if not code:
            raise LoginError("no_code")
        try:
            tokens = await self._oidc.exchange_code(code, login["verifier"])
            if tokens.id_token is None:
                raise LoginError("no_id_token")
            claims = await self._oidc.validate_id_token(tokens.id_token, nonce=login["nonce"])
        except InvalidGrantError as failure:
            raise LoginError("code_rejected") from failure
        except ProviderUnavailableError:
            raise
        except OidcError as failure:
            raise LoginError("invalid_provider_response") from failure

        access = access_from_groups(claims.get("groups"))
        subject = str(claims["sub"])
        username = claims.get("preferred_username")
        now = self._clock()
        session_id = secrets.token_urlsafe(32)
        id_hash = _hash(session_id)
        sealed = _Tokens(tokens.access_token, tokens.access_expires_at, tokens.refresh_token)
        record = SessionRecord(
            id_hash=id_hash,
            subject=subject,
            username=username if isinstance(username, str) and username else subject,
            venues=access.venues,
            tools=access.tools,
            roles=access.roles,
            csrf_token=secrets.token_urlsafe(32),
            sealed_tokens=self._token_sealer.seal(sealed.to_bytes(), id_hash),
            tokens_expire_at=tokens.access_expires_at,
            created_at=now,
            last_seen_at=now,
            expires_at=now + self._lifetime,
        )
        await self._store.delete_expired(now, self._idle)
        await self._store.insert(record)
        logger.info(
            "login_succeeded", subject=subject, venues=len(access.venues), tools=len(access.tools)
        )
        return LoginResult(session_id=session_id, session=self._session(record, sealed))

    async def load(self, session_id: str, *, refresh: bool = True) -> Session | None:
        """The session behind a cookie value, refreshed at the SSO when its token expired."""
        record = await self._find(session_id)
        if record is None:
            return None
        now = self._clock()
        tokens = await self._usable_tokens(record, now)
        if tokens is None:
            return None
        if refresh and now >= tokens.access_expires_at - REFRESH_MARGIN:
            refreshed = await self._refresh(record, tokens)
            if refreshed is None:
                return None
            record, tokens = refreshed
        if now - record.last_seen_at >= TOUCH_INTERVAL:
            await self._store.touch(record.id_hash, now)
        return self._session(record, tokens)

    async def logout(self, session_id: str) -> None:
        """End the session here and at the SSO. The SSO part is best effort."""
        record = await self._find(session_id)
        if record is None:
            return
        await self._store.delete(record.id_hash)
        logger.info("logout", subject=record.subject)
        try:
            tokens = self._open_tokens(record)
        except SealError:
            return
        if tokens.refresh_token is not None:
            try:
                await self._oidc.end_session(tokens.refresh_token)
            except OidcError as failure:
                logger.warning("provider_logout_failed", error_type=type(failure).__name__)

    async def discard(self, session_id: str) -> None:
        """Forget a session locally, e.g. the old one when the same browser logs in again."""
        if _SESSION_ID.fullmatch(session_id):
            await self._store.delete(_hash(session_id))

    def _open_transaction(self, transaction: str | None) -> dict[str, str]:
        if not transaction:
            raise LoginError("no_login_cookie")
        try:
            login = json.loads(self._login_sealer.open_text(transaction))
            issued_at = datetime.fromisoformat(login["issued_at"])
        except (SealError, ValueError, KeyError, TypeError) as failure:
            raise LoginError("bad_login_cookie") from failure
        if not issued_at <= self._clock() <= issued_at + LOGIN_TIMEOUT:
            raise LoginError("login_timed_out")
        return {key: str(login[key]) for key in ("state", "nonce", "verifier")}

    async def _find(self, session_id: str) -> SessionRecord | None:
        if not _SESSION_ID.fullmatch(session_id):
            return None
        return await self._store.get(_hash(session_id))

    def _open_tokens(self, record: SessionRecord) -> _Tokens:
        return _Tokens.from_bytes(self._token_sealer.open(record.sealed_tokens, record.id_hash))

    async def _usable_tokens(self, record: SessionRecord, now: datetime) -> _Tokens | None:
        """The session's tokens, or None after ending a session that is over or unreadable."""
        if now >= record.expires_at:
            reason = "lifetime_reached"
        elif now >= record.last_seen_at + self._idle:
            reason = "idle_timeout"
        else:
            try:
                return self._open_tokens(record)
            except SealError:
                reason = "tokens_unreadable"
        await self._end(record, reason)
        return None

    async def _refresh(
        self, record: SessionRecord, tokens: _Tokens
    ) -> tuple[SessionRecord, _Tokens] | None:
        outcome = await self._renew(tokens)
        if isinstance(outcome, str):
            await self._end(record, outcome)
            return None
        response, claims = outcome
        if str(claims["sub"]) != record.subject:
            await self._end(record, "subject_changed")
            return None

        access = access_from_groups(claims.get("groups"))
        renewed = _Tokens(
            response.access_token,
            response.access_expires_at,
            response.refresh_token or tokens.refresh_token,
        )
        updated = replace(
            record,
            venues=access.venues,
            tools=access.tools,
            roles=access.roles,
            sealed_tokens=self._token_sealer.seal(renewed.to_bytes(), record.id_hash),
            tokens_expire_at=renewed.access_expires_at,
        )
        await self._store.update_tokens(updated)
        if (updated.venues, updated.tools, updated.roles) != (
            record.venues,
            record.tools,
            record.roles,
        ):
            logger.info("session_access_changed", subject=record.subject)
        return updated, renewed

    async def _renew(self, tokens: _Tokens) -> tuple[TokenResponse, dict[str, Any]] | str:
        """New tokens with validated ID token claims, or why the session must end."""
        if tokens.refresh_token is None:
            return "no_refresh_token"
        try:
            response = await self._oidc.refresh(tokens.refresh_token)
            if response.id_token is None:
                return "refresh_without_id_token"
            claims = await self._oidc.validate_id_token(response.id_token, nonce=None)
        except InvalidGrantError:
            return "refresh_rejected"
        except ProviderUnavailableError:
            raise
        except OidcError:
            return "refresh_invalid"
        return response, claims

    async def _end(self, record: SessionRecord, reason: str) -> None:
        await self._store.delete(record.id_hash)
        logger.info("session_ended", subject=record.subject, reason=reason)

    @staticmethod
    def _session(record: SessionRecord, tokens: _Tokens) -> Session:
        return Session(
            subject=record.subject,
            username=record.username,
            venues=record.venues,
            tools=record.tools,
            csrf_token=record.csrf_token,
            expires_at=record.expires_at,
            access_token=tokens.access_token,
            roles=record.roles,
        )
