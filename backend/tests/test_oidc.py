import time
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2
import jwt
import pytest
from pydantic import SecretStr

from exhibition_assistant.auth.oidc import (
    InvalidGrantError,
    OidcClient,
    OidcError,
    ProviderUnavailableError,
    TokenResponse,
    new_pkce_pair,
)
from tests.fakes import (
    CLIENT_ID,
    INGESTION_CLIENT_ID,
    INTERNAL_URL,
    ISSUER,
    FakeProvider,
    rsa_key,
)

pytestmark = pytest.mark.anyio

REDIRECT_URI = "http://testserver/api/auth/callback"
NOW = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)


def make_client(
    provider: FakeProvider, *, secret: str | None = None, jwks_min_refresh_seconds: float = 30.0
) -> OidcClient:
    return OidcClient(
        issuer=ISSUER,
        internal_url=INTERNAL_URL,
        client_id=CLIENT_ID,
        client_secret=SecretStr(provider.client_secret if secret is None else secret),
        redirect_uri=REDIRECT_URI,
        http=provider.http_client(),
        clock=lambda: NOW,
        jwks_min_refresh_seconds=jwks_min_refresh_seconds,
    )


async def sign_in(
    provider: FakeProvider, client: OidcClient, username: str = "anna"
) -> tuple[TokenResponse, str]:
    """Run the authorization code flow; return the tokens and the login's nonce."""
    verifier, challenge = new_pkce_pair()
    url = await client.authorization_url(state="state-1", nonce="nonce-1", code_challenge=challenge)
    callback = provider.approve(url, username)
    return await client.exchange_code(callback["code"], verifier), "nonce-1"


async def test_server_to_server_calls_use_the_internal_address(provider: FakeProvider) -> None:
    client = make_client(provider)

    metadata = await client.metadata()
    tokens, _ = await sign_in(provider, client)
    assert tokens.refresh_token is not None
    await client.end_session(tokens.refresh_token)

    assert metadata.authorization_endpoint.startswith(ISSUER + "/")
    assert metadata.token_endpoint.startswith(INTERNAL_URL + "/")
    assert metadata.jwks_uri.startswith(INTERNAL_URL + "/")
    assert metadata.end_session_endpoint.startswith(INTERNAL_URL + "/")
    assert {request.url.host for request in provider.requests} == {"sso.internal"}


async def test_discovery_runs_once(provider: FakeProvider) -> None:
    client = make_client(provider)

    await client.metadata()
    await client.metadata()

    assert len(provider.requests_to("/openid-configuration")) == 1


async def test_a_provider_naming_another_issuer_is_refused(provider: FakeProvider) -> None:
    provider.discovery_issuer = "http://sso.attacker.test/realms/exhibitions"

    with pytest.raises(OidcError, match="issuer"):
        await make_client(provider).metadata()


async def test_an_unreachable_provider_is_reported_as_unavailable(provider: FakeProvider) -> None:
    provider.available = False

    with pytest.raises(ProviderUnavailableError):
        await make_client(provider).metadata()


async def test_the_authorization_url_carries_pkce_state_and_nonce(provider: FakeProvider) -> None:
    url = await make_client(provider).authorization_url(
        state="the-state", nonce="the-nonce", code_challenge="the-challenge"
    )

    query = {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}
    assert query == {
        "response_type": "code",
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT_URI,
        "scope": "openid",
        "state": "the-state",
        "nonce": "the-nonce",
        "code_challenge": "the-challenge",
        "code_challenge_method": "S256",
    }


async def test_a_code_gives_tokens_with_a_valid_id_token(provider: FakeProvider) -> None:
    client = make_client(provider)

    tokens, nonce = await sign_in(provider, client)
    assert tokens.id_token is not None
    claims = await client.validate_id_token(tokens.id_token, nonce=nonce)

    assert claims["preferred_username"] == "anna"
    assert claims["groups"] == ["/venues/A", "/tools/get_exhibit", "/tools/get_transport"]
    assert tokens.access_expires_at == NOW + timedelta(seconds=300)


async def test_a_code_works_only_once(provider: FakeProvider) -> None:
    client = make_client(provider)
    verifier, challenge = new_pkce_pair()
    url = await client.authorization_url(state="s", nonce="n", code_challenge=challenge)
    code = provider.approve(url, "anna")["code"]
    await client.exchange_code(code, verifier)

    with pytest.raises(InvalidGrantError):
        await client.exchange_code(code, verifier)


async def test_a_code_needs_the_matching_pkce_verifier(provider: FakeProvider) -> None:
    client = make_client(provider)
    _, challenge = new_pkce_pair()
    other_verifier, _ = new_pkce_pair()
    url = await client.authorization_url(state="s", nonce="n", code_challenge=challenge)
    code = provider.approve(url, "anna")["code"]

    with pytest.raises(InvalidGrantError):
        await client.exchange_code(code, other_verifier)


async def test_client_credentials_are_form_encoded(provider: FakeProvider) -> None:
    provider.client_secret = "a:b/c+d%e f&g"  # noqa: S105 - characters Basic auth must encode

    tokens, _ = await sign_in(provider, make_client(provider))

    assert tokens.access_token


async def test_a_wrong_client_secret_is_an_error_not_an_outage(provider: FakeProvider) -> None:
    client = make_client(provider, secret="wrong-secret")  # noqa: S106

    with pytest.raises(OidcError) as failure:
        await sign_in(provider, client)

    assert not isinstance(failure.value, ProviderUnavailableError)


@pytest.mark.parametrize("status_code", [500, 502, 503])
async def test_a_failing_token_endpoint_is_an_outage(
    provider: FakeProvider, status_code: int
) -> None:
    provider.token_response = lambda: httpx2.Response(status_code)

    with pytest.raises(ProviderUnavailableError):
        await sign_in(provider, make_client(provider))


@pytest.mark.parametrize(
    "response",
    [
        httpx2.Response(200, text="not json"),
        httpx2.Response(200, json=["a", "list"]),
        httpx2.Response(200, json={"token_type": "Bearer", "expires_in": 300}),
        httpx2.Response(200, json={"access_token": "", "token_type": "Bearer", "expires_in": 300}),
        httpx2.Response(
            200, json={"access_token": "a", "token_type": "Bearer", "expires_in": "300"}
        ),
        httpx2.Response(200, json={"access_token": "a", "token_type": "Bearer", "expires_in": 0}),
        httpx2.Response(200, json={"access_token": "a", "token_type": "mac", "expires_in": 300}),
        httpx2.Response(400, json={"error": "invalid_request"}),
    ],
)
async def test_unexpected_token_responses_are_refused(
    provider: FakeProvider, response: httpx2.Response
) -> None:
    provider.token_response = lambda: response

    with pytest.raises(OidcError) as failure:
        await sign_in(provider, make_client(provider))

    assert not isinstance(failure.value, InvalidGrantError | ProviderUnavailableError)


async def test_refresh_gives_new_tokens(provider: FakeProvider) -> None:
    client = make_client(provider)
    tokens, _ = await sign_in(provider, client)
    assert tokens.refresh_token is not None

    renewed = await client.refresh(tokens.refresh_token)

    assert renewed.access_token != tokens.access_token
    assert renewed.id_token is not None


async def test_a_revoked_refresh_token_is_an_invalid_grant(provider: FakeProvider) -> None:
    client = make_client(provider)
    tokens, _ = await sign_in(provider, client)
    assert tokens.refresh_token is not None
    provider.revoke("anna")

    with pytest.raises(InvalidGrantError):
        await client.refresh(tokens.refresh_token)


async def test_end_session_ends_the_sso_session(provider: FakeProvider) -> None:
    client = make_client(provider)
    tokens, _ = await sign_in(provider, client)
    assert tokens.refresh_token is not None

    await client.end_session(tokens.refresh_token)

    assert provider.logged_out == ["anna"]
    with pytest.raises(InvalidGrantError):
        await client.refresh(tokens.refresh_token)


def make_service_client(provider: FakeProvider) -> OidcClient:
    """The ingestion service account: client credentials, no login and no redirect URI."""
    return OidcClient(
        issuer=ISSUER,
        internal_url=INTERNAL_URL,
        client_id=INGESTION_CLIENT_ID,
        client_secret=SecretStr(provider.ingestion_secret),
        http=provider.http_client(),
        clock=lambda: NOW,
    )


async def test_a_service_account_gets_an_access_token_only(provider: FakeProvider) -> None:
    tokens = await make_service_client(provider).client_credentials()

    assert tokens.access_token in provider.service_tokens
    assert tokens.access_expires_at > NOW
    assert (tokens.refresh_token, tokens.id_token) == (None, None)


async def test_a_client_without_a_redirect_uri_cannot_log_users_in(
    provider: FakeProvider,
) -> None:
    client = make_service_client(provider)
    verifier, challenge = new_pkce_pair()

    with pytest.raises(OidcError, match="redirect URI"):
        await client.authorization_url(state="s", nonce="n", code_challenge=challenge)
    with pytest.raises(OidcError, match="redirect URI"):
        await client.exchange_code("code", code_verifier=verifier)


async def test_the_web_client_cannot_use_the_service_grant(provider: FakeProvider) -> None:
    with pytest.raises(OidcError):
        await make_client(provider).client_credentials()


def _hs256_token(provider: FakeProvider) -> str:
    claims = jwt.decode(provider.id_token("anna"), options={"verify_signature": False})
    return jwt.encode(claims, "a-shared-secret-long-enough-for-hs256!", algorithm="HS256")


def _unsigned_token(provider: FakeProvider) -> str:
    claims = jwt.decode(provider.id_token("anna"), options={"verify_signature": False})
    return jwt.encode(claims, "", algorithm="none")


def _signed_by_attacker(provider: FakeProvider, kid: str) -> str:
    claims = jwt.decode(
        provider.id_token("anna", nonce="nonce-1"), options={"verify_signature": False}
    )
    return jwt.encode(claims, rsa_key("attacker"), algorithm="RS256", headers={"kid": kid})


def _expired(provider: FakeProvider) -> str:
    now = int(time.time())
    return provider.id_token("anna", nonce="nonce-1", iat=now - 900, exp=now - 600)


BAD_ID_TOKENS: dict[str, Any] = {
    "wrong nonce": lambda p: p.id_token("anna", nonce="another-login"),
    "no nonce": lambda p: p.id_token("anna"),
    "another audience": lambda p: p.id_token("anna", nonce="nonce-1", aud="another-client"),
    "another issuer": lambda p: p.id_token(
        "anna", nonce="nonce-1", iss="http://sso.attacker.test/realms/exhibitions"
    ),
    "expired": _expired,
    "no subject": lambda p: p.id_token("anna", nonce="nonce-1", sub=None),
    "no expiry": lambda p: p.id_token("anna", nonce="nonce-1", exp=None),
    "several audiences, another client authorized": lambda p: p.id_token(
        "anna", nonce="nonce-1", aud=[CLIENT_ID, "another-client"], azp="another-client"
    ),
    "unknown key": lambda p: _signed_by_attacker(p, "unpublished"),
    "forged signature, known key ID": lambda p: _signed_by_attacker(p, "key-1"),
    "HS256": _hs256_token,
    "unsigned": _unsigned_token,
    "garbage": lambda _p: "not.a.jwt",
}


@pytest.mark.parametrize("case", BAD_ID_TOKENS)
async def test_bad_id_tokens_are_refused(provider: FakeProvider, case: str) -> None:
    token = BAD_ID_TOKENS[case](provider)

    with pytest.raises(OidcError):
        await make_client(provider).validate_id_token(token, nonce="nonce-1")


async def test_several_audiences_are_accepted_when_authorized_for_us(
    provider: FakeProvider,
) -> None:
    token = provider.id_token("anna", nonce="nonce-1", aud=[CLIENT_ID, "existing-systems"])

    claims = await make_client(provider).validate_id_token(token, nonce="nonce-1")

    assert claims["azp"] == CLIENT_ID


async def test_rotated_signing_keys_are_fetched_again(provider: FakeProvider) -> None:
    client = make_client(provider, jwks_min_refresh_seconds=0)
    await client.validate_id_token(provider.id_token("anna"), nonce=None)
    provider.published_kids = ["key-1", "key-2"]
    provider.signing_kid = "key-2"

    claims = await client.validate_id_token(provider.id_token("anna"), nonce=None)

    assert claims["preferred_username"] == "anna"
    assert len(provider.requests_to("/certs")) == 2


async def test_unknown_key_ids_do_not_flood_the_provider(provider: FakeProvider) -> None:
    client = make_client(provider)
    await client.validate_id_token(provider.id_token("anna"), nonce=None)

    for attempt in range(5):
        with pytest.raises(OidcError, match="unknown key"):
            await client.validate_id_token(
                _signed_by_attacker(provider, f"forged-{attempt}"), nonce=None
            )

    assert len(provider.requests_to("/certs")) == 1
