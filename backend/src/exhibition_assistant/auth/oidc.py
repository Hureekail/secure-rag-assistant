"""OpenID Connect client for the backend-for-frontend login.

Authorization code flow with PKCE (S256), as a confidential client. The browser only ever sees
the login page of the SSO and a one-time code; tokens are exchanged and kept by the server.

The SSO may be reachable at two addresses: the public issuer, which browsers use and tokens
name, and an internal address for server-to-server calls. Discovery runs against the internal
address, and every server-to-server endpoint is rewritten to it.
"""

import base64
import hashlib
import hmac
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from http import HTTPStatus
from typing import Any
from urllib.parse import quote, urlencode

import httpx2
import jwt
from pydantic import SecretStr

from exhibition_assistant.clock import Clock, utc_now

ID_TOKEN_ALGORITHMS = ["RS256"]
CLOCK_SKEW_SECONDS = 30


class OidcError(Exception):
    """The provider's answer is not acceptable."""


class ProviderUnavailableError(OidcError):
    """The provider could not be reached or failed."""


class InvalidGrantError(OidcError):
    """The provider rejected a code or a refresh token (used, expired or revoked)."""


@dataclass(frozen=True, slots=True)
class ProviderMetadata:
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str
    end_session_endpoint: str


@dataclass(frozen=True, slots=True)
class TokenResponse:
    access_token: str
    access_expires_at: datetime
    refresh_token: str | None
    id_token: str | None


def new_pkce_pair() -> tuple[str, str]:
    """A PKCE code verifier and its S256 challenge."""
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


class OidcClient:
    def __init__(  # noqa: PLR0913 - every argument is a distinct, required setting
        self,
        *,
        issuer: str,
        internal_url: str,
        client_id: str,
        client_secret: SecretStr,
        redirect_uri: str | None = None,
        http: httpx2.AsyncClient,
        clock: Clock = utc_now,
        jwks_min_refresh_seconds: float = 30.0,
    ) -> None:
        self._issuer = issuer
        self._internal_url = internal_url
        self._client_id = client_id
        self._client_secret = client_secret
        self._redirect_uri = redirect_uri
        self._http = http
        self._clock = clock
        self._jwks_min_refresh_seconds = jwks_min_refresh_seconds
        self._metadata: ProviderMetadata | None = None
        self._keys: dict[str, Any] = {}
        self._keys_fetched_at: float | None = None

    def _login_redirect_uri(self) -> str:
        if self._redirect_uri is None:
            msg = "this client has no redirect URI: it cannot log users in"
            raise OidcError(msg)
        return self._redirect_uri

    def _internal(self, url: str) -> str:
        """Rewrite a public provider URL to its internal address for server-to-server calls."""
        if url.startswith(self._issuer + "/"):
            return self._internal_url + url.removeprefix(self._issuer)
        return url

    async def metadata(self) -> ProviderMetadata:
        if self._metadata is None:
            document = await self._get_json(
                f"{self._internal_url}/.well-known/openid-configuration"
            )
            if document.get("issuer") != self._issuer:
                msg = "the provider's issuer does not match the configured issuer"
                raise OidcError(msg)
            try:
                self._metadata = ProviderMetadata(
                    issuer=self._issuer,
                    authorization_endpoint=str(document["authorization_endpoint"]),
                    token_endpoint=self._internal(str(document["token_endpoint"])),
                    jwks_uri=self._internal(str(document["jwks_uri"])),
                    end_session_endpoint=self._internal(str(document["end_session_endpoint"])),
                )
            except KeyError as error:
                msg = f"discovery document lacks {error}"
                raise OidcError(msg) from error
        return self._metadata

    async def authorization_url(self, *, state: str, nonce: str, code_challenge: str) -> str:
        redirect_uri = self._login_redirect_uri()
        metadata = await self.metadata()
        query = urlencode(
            {
                "response_type": "code",
                "client_id": self._client_id,
                "redirect_uri": redirect_uri,
                "scope": "openid",
                "state": state,
                "nonce": nonce,
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
            }
        )
        return f"{metadata.authorization_endpoint}?{query}"

    async def exchange_code(self, code: str, code_verifier: str) -> TokenResponse:
        return await self._token_request(
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self._login_redirect_uri(),
                "code_verifier": code_verifier,
            }
        )

    async def client_credentials(self) -> TokenResponse:
        """An access token for this client itself (a service account, no user)."""
        return await self._token_request({"grant_type": "client_credentials"})

    async def refresh(self, refresh_token: str) -> TokenResponse:
        return await self._token_request(
            {"grant_type": "refresh_token", "refresh_token": refresh_token}
        )

    async def end_session(self, refresh_token: str) -> None:
        """End the user's session at the provider, server to server."""
        metadata = await self.metadata()
        response = await self._post(metadata.end_session_endpoint, {"refresh_token": refresh_token})
        if response.status_code >= HTTPStatus.BAD_REQUEST:
            msg = f"logout answered {response.status_code}"
            raise OidcError(msg)

    async def validate_id_token(self, id_token: str, *, nonce: str | None) -> dict[str, Any]:
        """Check signature, issuer, audience, times and, at login, the nonce."""
        try:
            header = jwt.get_unverified_header(id_token)
        except jwt.InvalidTokenError as error:
            msg = "malformed ID token"
            raise OidcError(msg) from error
        if header.get("alg") not in ID_TOKEN_ALGORITHMS:
            msg = "unexpected ID token algorithm"
            raise OidcError(msg)
        key = await self._signing_key(str(header.get("kid", "")))
        try:
            claims: dict[str, Any] = jwt.decode(
                id_token,
                key,
                algorithms=ID_TOKEN_ALGORITHMS,
                audience=self._client_id,
                issuer=self._issuer,
                leeway=CLOCK_SKEW_SECONDS,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
        except jwt.InvalidTokenError as error:
            msg = f"invalid ID token: {type(error).__name__}"
            raise OidcError(msg) from error
        audience = claims["aud"]
        several_audiences = isinstance(audience, list) and len(audience) > 1
        if several_audiences and claims.get("azp") != self._client_id:
            msg = "ID token issued to another client"
            raise OidcError(msg)
        if nonce is not None and not hmac.compare_digest(str(claims.get("nonce", "")), nonce):
            msg = "ID token nonce does not match the login"
            raise OidcError(msg)
        return claims

    async def _signing_key(self, kid: str) -> Any:
        # An unknown key ID means the provider rotated its keys: fetch them again, but not more
        # often than the minimum interval, so forged key IDs cannot flood the provider.
        if kid not in self._keys and self._may_fetch_keys():
            await self._fetch_keys()
        try:
            return self._keys[kid]
        except KeyError:
            msg = "ID token signed with an unknown key"
            raise OidcError(msg) from None

    def _may_fetch_keys(self) -> bool:
        last = self._keys_fetched_at
        return last is None or time.monotonic() - last >= self._jwks_min_refresh_seconds

    async def _fetch_keys(self) -> None:
        metadata = await self.metadata()
        document = await self._get_json(metadata.jwks_uri)
        keys: dict[str, Any] = {}
        for entry in document.get("keys", []):
            if not isinstance(entry, dict) or entry.get("use", "sig") != "sig":
                continue
            if entry.get("kty") != "RSA" or "kid" not in entry:
                continue
            try:
                keys[str(entry["kid"])] = jwt.PyJWK(entry).key
            except jwt.PyJWKError:
                continue
        self._keys = keys
        self._keys_fetched_at = time.monotonic()

    async def _token_request(self, form: dict[str, str]) -> TokenResponse:
        metadata = await self.metadata()
        response = await self._post(metadata.token_endpoint, form)
        status = response.status_code
        if status == HTTPStatus.BAD_REQUEST and _error_code(response) == "invalid_grant":
            raise InvalidGrantError
        if status != HTTPStatus.OK:
            msg = f"token endpoint answered {status}"
            unavailable = status >= HTTPStatus.INTERNAL_SERVER_ERROR
            raise (ProviderUnavailableError if unavailable else OidcError)(msg)
        return self._parse_tokens(response)

    def _parse_tokens(self, response: httpx2.Response) -> TokenResponse:
        try:
            body = response.json()
            access_token = body["access_token"]
            expires_in = body["expires_in"]
            token_type = body["token_type"]
        except (ValueError, KeyError, TypeError) as error:
            msg = "malformed token response"
            raise OidcError(msg) from error
        valid = (
            isinstance(access_token, str)
            and access_token
            and isinstance(expires_in, int)
            and expires_in > 0
            and isinstance(token_type, str)
            and token_type.lower() == "bearer"
        )
        if not valid:
            msg = "unexpected token response"
            raise OidcError(msg)
        refresh_token = body.get("refresh_token")
        id_token = body.get("id_token")
        return TokenResponse(
            access_token=access_token,
            access_expires_at=self._clock() + timedelta(seconds=expires_in),
            refresh_token=refresh_token if isinstance(refresh_token, str) else None,
            id_token=id_token if isinstance(id_token, str) else None,
        )

    async def _get_json(self, url: str) -> dict[str, Any]:
        try:
            response = await self._http.get(url, headers={"Accept": "application/json"})
        except httpx2.HTTPError as error:
            raise ProviderUnavailableError(type(error).__name__) from error
        if response.status_code != HTTPStatus.OK:
            msg = f"{url} answered {response.status_code}"
            raise ProviderUnavailableError(msg)
        try:
            document = response.json()
        except ValueError as error:
            msg = f"{url} did not answer JSON"
            raise OidcError(msg) from error
        if not isinstance(document, dict):
            msg = f"{url} did not answer a JSON object"
            raise OidcError(msg)
        return document

    async def _post(self, url: str, form: dict[str, str]) -> httpx2.Response:
        # client_secret_basic: both parts are form-encoded first (RFC 6749, section 2.3.1).
        auth = (
            quote(self._client_id, safe=""),
            quote(self._client_secret.get_secret_value(), safe=""),
        )
        try:
            return await self._http.post(
                url, data=form, auth=auth, headers={"Accept": "application/json"}
            )
        except httpx2.HTTPError as error:
            raise ProviderUnavailableError(type(error).__name__) from error


def _error_code(response: httpx2.Response) -> str | None:
    try:
        body = response.json()
    except ValueError:
        return None
    error = body.get("error") if isinstance(body, dict) else None
    return error if isinstance(error, str) else None
