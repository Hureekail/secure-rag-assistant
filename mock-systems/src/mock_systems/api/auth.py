"""Bearer-token checks for the stand-in APIs.

Like the real systems, the stand-ins accept only access tokens from the SSO: an RS256 signature
checked against the realm's published keys, plus issuer, audience and expiry. Each API also
checks which client the token was issued to. The stand-ins know nothing about venues: filtering
by venue is the assistant's job (design checkpoint ④), so its tests cannot lean on ours.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any, Self

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from mock_systems.api.settings import Settings

KeyResolver = Callable[[str], Any]
"""Returns the public key that should have signed the given token."""

ALGORITHMS = ["RS256"]
REQUIRED_CLAIMS = ["exp", "iat", "iss", "aud", "sub", "azp"]


@dataclass(frozen=True, slots=True)
class Caller:
    subject: str
    client_id: str


class TokenVerifier:
    def __init__(self, *, issuer: str, audience: str, resolve_key: KeyResolver) -> None:
        self._issuer = issuer
        self._audience = audience
        self._resolve_key = resolve_key

    @classmethod
    def from_jwks_url(cls, *, issuer: str, audience: str, jwks_url: str) -> Self:
        client = jwt.PyJWKClient(jwks_url, cache_keys=True, lifespan=300, timeout=5)

        def resolve_key(token: str) -> Any:
            return client.get_signing_key_from_jwt(token).key

        return cls(issuer=issuer, audience=audience, resolve_key=resolve_key)

    def verify(self, token: str) -> Caller:
        """Return the caller, or raise a :mod:`jwt` error if the token is not acceptable."""
        claims = jwt.decode(
            token,
            self._resolve_key(token),
            algorithms=ALGORITHMS,
            audience=self._audience,
            issuer=self._issuer,
            leeway=10,
            options={"require": REQUIRED_CLAIMS},
        )
        return Caller(subject=str(claims["sub"]), client_id=str(claims["azp"]))


_bearer = HTTPBearer(auto_error=False)


def _unauthorized() -> HTTPException:
    return HTTPException(
        status.HTTP_401_UNAUTHORIZED,
        "invalid or missing access token",
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_caller(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Caller:
    if credentials is None:
        raise _unauthorized()
    verifier: TokenVerifier = request.app.state.verifier
    try:
        return verifier.verify(credentials.credentials)
    except jwt.PyJWKClientConnectionError as error:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "identity provider unavailable"
        ) from error
    except (jwt.InvalidTokenError, jwt.PyJWKClientError) as error:
        raise _unauthorized() from error


def _require(caller: Caller, allowed: set[str]) -> Caller:
    if caller.client_id not in allowed:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "client not allowed")
    return caller


def user_caller(
    caller: Annotated[Caller, Depends(get_caller)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> Caller:
    """Lookup APIs: only the assistant, calling with the signed-in user's token."""
    return _require(caller, {settings.web_client_id})


def ingestion_caller(
    caller: Annotated[Caller, Depends(get_caller)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> Caller:
    """Document listing: only the ingestion service account."""
    return _require(caller, {settings.ingestion_client_id})


def document_reader(
    caller: Annotated[Caller, Depends(get_caller)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> Caller:
    """File downloads: the ingestion job, and the assistant for citation links."""
    return _require(caller, {settings.ingestion_client_id, settings.web_client_id})
