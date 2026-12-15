"""The login as a browser sees it: redirects, cookies, sessions, refresh, CSRF and logout."""

import base64
import hashlib
from collections.abc import Callable
from dataclasses import replace
from http.cookies import SimpleCookie
from typing import Any
from unittest.mock import ANY
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from structlog.testing import capture_logs

from exhibition_assistant.main import create_app
from tests.fakes import (
    ISSUER,
    Clock,
    FakeProvider,
    MemorySessionStore,
    make_services,
    make_settings,
)

ORIGIN = "http://testserver"
SESSION_COOKIE = "assistant_session"
LOGIN_COOKIE = "assistant_login"
COOKIE_DOMAIN = "testserver.local"  # where the test client's cookie jar files testserver cookies
SIGNED_OUT = {"authenticated": False}


def cookie_attributes(response: httpx2.Response, name: str) -> dict[str, str]:
    """The value and attributes of the response's Set-Cookie for ``name``."""
    for header in response.headers.get_list("set-cookie"):
        cookie: SimpleCookie = SimpleCookie()
        cookie.load(header)
        if name in cookie:
            morsel = cookie[name]
            attributes = {key: str(value).lower() for key, value in morsel.items() if value}
            return {"value": morsel.value, **attributes}
    message = f"no Set-Cookie for {name}"
    raise AssertionError(message)


def sets_cookie(response: httpx2.Response, name: str) -> bool:
    return any(header.startswith(f"{name}=") for header in response.headers.get_list("set-cookie"))


def start_login(
    client: TestClient, provider: FakeProvider, username: str = "anna"
) -> dict[str, str]:
    """Open the login page and sign in at the provider; return the query for the callback."""
    response = client.get("/api/auth/login")
    assert response.status_code == 302
    return provider.approve(response.headers["location"], username)


def sign_in(client: TestClient, provider: FakeProvider, username: str = "anna") -> httpx2.Response:
    response = client.get("/api/auth/callback", params=start_login(client, provider, username))
    assert response.headers["location"] == "/"
    return response


def session_view(client: TestClient) -> dict[str, Any]:
    response = client.get("/api/auth/session")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    view: dict[str, Any] = response.json()
    return view


def logout(client: TestClient, headers: dict[str, str] | None = None) -> httpx2.Response:
    if headers is None:
        headers = {"Origin": ORIGIN, "X-CSRF-Token": session_view(client)["csrf_token"]}
    return client.post("/api/auth/logout", headers=headers)


# Login


def test_login_redirects_to_the_provider_and_binds_the_round_trip(
    client: TestClient,
) -> None:
    response = client.get("/api/auth/login")

    assert response.status_code == 302
    assert response.headers["cache-control"] == "no-store"
    location = response.headers["location"]
    assert location.startswith(f"{ISSUER}/protocol/openid-connect/auth?")
    query = parse_qs(urlsplit(location).query)
    assert query["code_challenge_method"] == ["S256"]
    assert query["redirect_uri"] == [f"{ORIGIN}/api/auth/callback"]
    cookie = cookie_attributes(response, LOGIN_COOKIE)
    assert cookie["httponly"] == "true"
    assert cookie["samesite"] == "lax"
    assert cookie["path"] == "/"
    assert cookie["max-age"] == "600"
    # The cookie is sealed: the browser cannot read the nonce or the PKCE verifier from it.
    sealed = base64.urlsafe_b64decode(cookie["value"] + "=" * (-len(cookie["value"]) % 4))
    assert query["nonce"][0].encode() not in sealed


def test_a_successful_login_starts_a_session(
    client: TestClient, provider: FakeProvider, store: MemorySessionStore
) -> None:
    response = sign_in(client, provider, "anna")

    assert response.status_code == 302
    assert response.headers["cache-control"] == "no-store"
    cookie = cookie_attributes(response, SESSION_COOKIE)
    assert cookie["httponly"] == "true"
    assert cookie["samesite"] == "strict"
    assert cookie["path"] == "/"
    assert cookie["max-age"] == str(8 * 60 * 60)
    assert "domain" not in cookie
    assert cookie_attributes(response, LOGIN_COOKIE)["max-age"] == "0"
    assert session_view(client) == {
        "authenticated": True,
        "username": "anna",
        "venues": ["A"],
        "tools": ["get_exhibit", "get_transport"],
        "roles": [],
        "csrf_token": ANY,
        "expires_at": ANY,
    }
    assert len(store.records) == 1


@pytest.mark.parametrize(
    ("username", "venues", "tools"),
    [
        ("anna", ["A"], ["get_exhibit", "get_transport"]),
        ("bohdan", ["B"], ["get_exhibit"]),
        ("claire", ["A", "C"], ["get_exhibit", "get_transport"]),
    ],
)
def test_venues_and_tools_come_from_the_sso_groups(
    client: TestClient, provider: FakeProvider, username: str, venues: list[str], tools: list[str]
) -> None:
    sign_in(client, provider, username)

    view = session_view(client)

    assert (view["username"], view["venues"], view["tools"]) == (username, venues, tools)


def test_nobody_is_signed_in_without_a_session_cookie(client: TestClient) -> None:
    assert session_view(client) == SIGNED_OUT


def test_tokens_stay_on_the_server(
    client: TestClient, provider: FakeProvider, store: MemorySessionStore
) -> None:
    callback = sign_in(client, provider)
    view = client.get("/api/auth/session")

    seen_by_browser = " ".join(
        [*callback.headers.get_list("set-cookie"), callback.headers["location"], view.text]
    )
    assert len(provider.issued) == 3
    for token in provider.issued:
        assert token not in seen_by_browser

    (record,) = store.records.values()
    session_id = client.cookies[SESSION_COOKIE]
    assert record.id_hash == hashlib.sha256(session_id.encode()).digest()
    assert session_id.encode() not in record.sealed_tokens
    for token in provider.issued:
        assert token.encode() not in record.sealed_tokens


# Logins that must fail. Each returns the callback query an attacker or a broken flow produces.

LoginSetup = Callable[[TestClient, FakeProvider, Clock], dict[str, str]]


def _without_the_login_cookie(
    client: TestClient, provider: FakeProvider, _: Clock
) -> dict[str, str]:
    query = start_login(client, provider)
    client.cookies.clear()
    return query


def _with_a_tampered_login_cookie(
    client: TestClient, provider: FakeProvider, _: Clock
) -> dict[str, str]:
    query = start_login(client, provider)
    sealed = client.cookies[LOGIN_COOKIE]
    tampered = sealed[:-2] + ("A" if sealed[-2] != "A" else "B") + sealed[-1]
    client.cookies.set(LOGIN_COOKIE, tampered, COOKIE_DOMAIN)
    return query


def _with_a_forged_state(client: TestClient, provider: FakeProvider, _: Clock) -> dict[str, str]:
    return {**start_login(client, provider), "state": "forged"}


def _with_a_code_from_another_login(
    client: TestClient, provider: FakeProvider, _: Clock
) -> dict[str, str]:
    # Login CSRF: an attacker's own code and state, sent to a browser with a login of its own.
    attackers_query = start_login(client, provider, "bohdan")
    client.get("/api/auth/login")
    return attackers_query


def _denied_by_the_provider(client: TestClient, provider: FakeProvider, _: Clock) -> dict[str, str]:
    return {"error": "access_denied", "state": start_login(client, provider)["state"]}


def _without_a_code(client: TestClient, provider: FakeProvider, _: Clock) -> dict[str, str]:
    return {"state": start_login(client, provider)["state"]}


def _after_the_login_timed_out(
    client: TestClient, provider: FakeProvider, clock: Clock
) -> dict[str, str]:
    query = start_login(client, provider)
    clock.advance(minutes=11)
    return query


def _with_an_id_token_for_another_login(
    client: TestClient, provider: FakeProvider, _: Clock
) -> dict[str, str]:
    provider.claim_overrides["nonce"] = "nonce-of-another-login"
    return start_login(client, provider)


def _with_an_id_token_from_another_issuer(
    client: TestClient, provider: FakeProvider, _: Clock
) -> dict[str, str]:
    provider.claim_overrides["iss"] = "http://sso.attacker.test/realms/exhibitions"
    return start_login(client, provider)


def _with_an_id_token_for_another_client(
    client: TestClient, provider: FakeProvider, _: Clock
) -> dict[str, str]:
    provider.claim_overrides["aud"] = "another-client"
    return start_login(client, provider)


def _without_an_id_token(client: TestClient, provider: FakeProvider, _: Clock) -> dict[str, str]:
    provider.include_id_token = False
    return start_login(client, provider)


FAILED_LOGINS: list[LoginSetup] = [
    _without_the_login_cookie,
    _with_a_tampered_login_cookie,
    _with_a_forged_state,
    _with_a_code_from_another_login,
    _denied_by_the_provider,
    _without_a_code,
    _after_the_login_timed_out,
    _with_an_id_token_for_another_login,
    _with_an_id_token_from_another_issuer,
    _with_an_id_token_for_another_client,
    _without_an_id_token,
]


@pytest.mark.parametrize("setup", FAILED_LOGINS, ids=lambda setup: setup.__name__.strip("_"))
def test_a_login_that_cannot_be_verified_starts_no_session(
    client: TestClient,
    provider: FakeProvider,
    clock: Clock,
    store: MemorySessionStore,
    setup: LoginSetup,
) -> None:
    query = setup(client, provider, clock)

    response = client.get("/api/auth/callback", params=query)

    assert response.status_code == 302
    assert response.headers["location"] == "/?login=failed"
    assert not sets_cookie(response, SESSION_COOKIE)
    assert store.records == {}
    assert session_view(client) == SIGNED_OUT


def test_a_used_code_cannot_sign_in_again(
    client: TestClient, provider: FakeProvider, store: MemorySessionStore
) -> None:
    stolen = start_login(client, provider)
    client.get("/api/auth/callback", params=stolen)
    client.cookies.clear()
    fresh_state = start_login(client, provider)["state"]

    response = client.get("/api/auth/callback", params={**stolen, "state": fresh_state})

    assert response.headers["location"] == "/?login=failed"
    assert not sets_cookie(response, SESSION_COOKIE)
    assert len(store.records) == 1


def test_login_while_the_sso_is_down_shows_a_notice(
    client: TestClient, provider: FakeProvider
) -> None:
    provider.available = False

    response = client.get("/api/auth/login")

    assert response.status_code == 302
    assert response.headers["location"] == "/?login=unavailable"
    assert not sets_cookie(response, LOGIN_COOKIE)


def test_a_callback_while_the_sso_is_down_shows_a_notice(
    client: TestClient, provider: FakeProvider, store: MemorySessionStore
) -> None:
    query = start_login(client, provider)
    provider.available = False

    response = client.get("/api/auth/callback", params=query)

    assert response.headers["location"] == "/?login=unavailable"
    assert store.records == {}


def test_login_replaces_the_session_the_browser_had(
    client: TestClient, provider: FakeProvider, store: MemorySessionStore
) -> None:
    sign_in(client, provider, "anna")
    first = client.cookies[SESSION_COOKIE]

    sign_in(client, provider, "claire")

    assert client.cookies[SESSION_COOKIE] != first
    assert len(store.records) == 1
    assert session_view(client)["username"] == "claire"


def test_a_planted_session_id_is_never_adopted(client: TestClient, provider: FakeProvider) -> None:
    planted = "P" * 43
    client.cookies.set(SESSION_COOKIE, planted, COOKIE_DOMAIN)

    sign_in(client, provider)

    assert client.cookies[SESSION_COOKIE] != planted


@pytest.mark.parametrize("value", ["P" * 43, "short", "x" * 500, "../../etc/passwd"])
def test_an_unknown_session_cookie_is_cleared(client: TestClient, value: str) -> None:
    client.cookies.set(SESSION_COOKIE, value, COOKIE_DOMAIN)

    response = client.get("/api/auth/session")

    assert response.json() == SIGNED_OUT
    assert cookie_attributes(response, SESSION_COOKIE)["max-age"] == "0"


def test_secure_deployments_use_host_prefixed_secure_cookies(
    provider: FakeProvider, store: MemorySessionStore, clock: Clock
) -> None:
    settings = make_settings(public_url="https://testserver", cookie_secure=True)
    app = create_app(settings, services=make_services(settings, provider, store, clock))

    with TestClient(app, base_url="https://testserver", follow_redirects=False) as client:
        login = client.get("/api/auth/login")
        callback = client.get(
            "/api/auth/callback", params=provider.approve(login.headers["location"], "anna")
        )
        view = session_view(client)

    for response, name in [
        (login, "__Host-assistant_login"),
        (callback, "__Host-assistant_session"),
    ]:
        cookie = cookie_attributes(response, name)
        assert cookie["secure"] == "true"
        assert cookie["path"] == "/"
        assert "domain" not in cookie
    assert view["authenticated"] is True


# Session lifetime and refresh


def test_an_idle_session_ends(
    client: TestClient, provider: FakeProvider, clock: Clock, store: MemorySessionStore
) -> None:
    sign_in(client, provider)
    clock.advance(minutes=30)

    response = client.get("/api/auth/session")

    assert response.json() == SIGNED_OUT
    assert cookie_attributes(response, SESSION_COOKIE)["max-age"] == "0"
    assert store.records == {}


def test_activity_keeps_a_session_alive(
    client: TestClient, provider: FakeProvider, clock: Clock
) -> None:
    sign_in(client, provider)

    for _ in range(4):
        clock.advance(minutes=25)
        assert session_view(client)["authenticated"] is True


def test_a_session_ends_at_its_absolute_lifetime_despite_activity(
    client: TestClient, provider: FakeProvider, clock: Clock
) -> None:
    sign_in(client, provider)

    for _ in range(23):  # 7 hours 40 minutes of activity
        clock.advance(minutes=20)
        assert session_view(client)["authenticated"] is True
    clock.advance(minutes=20)

    assert session_view(client) == SIGNED_OUT


def test_group_changes_apply_when_the_access_token_is_refreshed(
    client: TestClient, provider: FakeProvider, clock: Clock, store: MemorySessionStore
) -> None:
    sign_in(client, provider, "claire")
    provider.users["claire"].groups.remove("/venues/C")
    provider.users["claire"].groups.remove("/tools/get_transport")

    clock.advance(minutes=4)
    assert session_view(client)["venues"] == ["A", "C"]

    clock.advance(minutes=2)
    view = session_view(client)

    assert (view["venues"], view["tools"]) == (["A"], ["get_exhibit"])
    (record,) = store.records.values()
    assert (record.venues, record.tools) == (("A",), ("get_exhibit",))
    assert len(provider.requests_to("/token")) == 2


SsoChange = Callable[[FakeProvider], None]


def _session_revoked(provider: FakeProvider) -> None:
    provider.revoke("anna")


def _subject_changed(provider: FakeProvider) -> None:
    provider.claim_overrides["sub"] = "someone-else"


def _id_token_missing(provider: FakeProvider) -> None:
    provider.include_id_token = False


def _id_token_for_another_client(provider: FakeProvider) -> None:
    provider.claim_overrides["aud"] = "another-client"


@pytest.mark.parametrize(
    "change",
    [_session_revoked, _subject_changed, _id_token_missing, _id_token_for_another_client],
    ids=lambda change: change.__name__.strip("_"),
)
def test_a_session_ends_when_the_sso_stops_vouching_for_it(
    client: TestClient,
    provider: FakeProvider,
    clock: Clock,
    store: MemorySessionStore,
    change: SsoChange,
) -> None:
    sign_in(client, provider)
    change(provider)
    clock.advance(minutes=6)

    assert session_view(client) == SIGNED_OUT
    assert store.records == {}


def test_an_sso_outage_during_refresh_answers_503_and_keeps_the_session(
    client: TestClient, provider: FakeProvider, clock: Clock, store: MemorySessionStore
) -> None:
    sign_in(client, provider)
    provider.available = False
    clock.advance(minutes=6)

    response = client.get("/api/auth/session")

    assert response.status_code == 503
    assert response.json() == {"detail": "sign-in service unavailable"}
    assert response.headers["retry-after"] == "10"
    assert response.headers["cache-control"] == "no-store"
    assert len(store.records) == 1
    provider.available = True
    assert session_view(client)["authenticated"] is True


def test_sealed_tokens_cannot_be_moved_to_another_session(
    app: FastAPI, provider: FakeProvider, store: MemorySessionStore
) -> None:
    with (
        TestClient(app, follow_redirects=False) as annas_browser,
        TestClient(app, follow_redirects=False) as claires_browser,
    ):
        sign_in(annas_browser, provider, "anna")
        sign_in(claires_browser, provider, "claire")
        annas, claires = store.records.values()
        store.records[annas.id_hash] = replace(annas, sealed_tokens=claires.sealed_tokens)

        assert session_view(annas_browser) == SIGNED_OUT
        assert session_view(claires_browser)["username"] == "claire"


# Logout and CSRF


def test_logout_ends_the_session_here_and_at_the_sso(
    client: TestClient, provider: FakeProvider, store: MemorySessionStore
) -> None:
    sign_in(client, provider)

    response = logout(client)

    assert response.status_code == 204
    assert response.headers["cache-control"] == "no-store"
    assert cookie_attributes(response, SESSION_COOKIE)["max-age"] == "0"
    assert store.records == {}
    assert provider.logged_out == ["anna"]
    assert session_view(client) == SIGNED_OUT


def test_logout_accepts_fetch_metadata_when_the_origin_header_is_missing(
    client: TestClient, provider: FakeProvider, store: MemorySessionStore
) -> None:
    sign_in(client, provider)
    token = session_view(client)["csrf_token"]

    response = logout(client, {"Sec-Fetch-Site": "same-origin", "X-CSRF-Token": token})

    assert response.status_code == 204
    assert store.records == {}


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Origin": "http://attacker.test"},
        {"Origin": "null"},
        {"Origin": "http://testserver:8443"},
        {"Origin": "https://testserver"},
        {"Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "same-site"},
        {"Origin": "http://attacker.test", "Sec-Fetch-Site": "same-origin"},
    ],
)
def test_logout_from_another_origin_is_refused(
    client: TestClient,
    provider: FakeProvider,
    store: MemorySessionStore,
    headers: dict[str, str],
) -> None:
    sign_in(client, provider)
    token = session_view(client)["csrf_token"]

    response = logout(client, {**headers, "X-CSRF-Token": token})

    assert response.status_code == 403
    assert len(store.records) == 1
    assert provider.logged_out == []


@pytest.mark.parametrize("token", [None, "", "forged", "x" * 43])
def test_logout_needs_the_sessions_csrf_token(
    client: TestClient, provider: FakeProvider, store: MemorySessionStore, token: str | None
) -> None:
    sign_in(client, provider)
    headers = {"Origin": ORIGIN} if token is None else {"Origin": ORIGIN, "X-CSRF-Token": token}

    response = logout(client, headers)

    assert response.status_code == 403
    assert len(store.records) == 1


def test_a_csrf_token_belongs_to_one_session(
    app: FastAPI, provider: FakeProvider, store: MemorySessionStore
) -> None:
    with (
        TestClient(app, follow_redirects=False) as annas_browser,
        TestClient(app, follow_redirects=False) as claires_browser,
    ):
        sign_in(annas_browser, provider, "anna")
        sign_in(claires_browser, provider, "claire")
        claires_token = session_view(claires_browser)["csrf_token"]

        response = logout(annas_browser, {"Origin": ORIGIN, "X-CSRF-Token": claires_token})

    assert response.status_code == 403
    assert len(store.records) == 2


def test_logout_works_while_the_sso_is_down(
    client: TestClient, provider: FakeProvider, clock: Clock, store: MemorySessionStore
) -> None:
    sign_in(client, provider)
    token = session_view(client)["csrf_token"]
    provider.available = False
    clock.advance(minutes=6)  # the access token has expired; logout must not try to refresh it

    response = logout(client, {"Origin": ORIGIN, "X-CSRF-Token": token})

    assert response.status_code == 204
    assert store.records == {}


def test_logout_without_a_session_is_harmless(client: TestClient) -> None:
    response = logout(client, {"Origin": ORIGIN})

    assert response.status_code == 204


def test_logs_carry_no_tokens_session_ids_or_codes(
    provider: FakeProvider, store: MemorySessionStore, clock: Clock
) -> None:
    settings = make_settings(log_level="DEBUG")
    app = create_app(settings, services=make_services(settings, provider, store, clock))

    with capture_logs() as logs, TestClient(app, follow_redirects=False) as client:
        query = start_login(client, provider)
        client.get("/api/auth/callback", params=query)
        session_id = client.cookies[SESSION_COOKIE]
        clock.advance(minutes=6)
        csrf_token = session_view(client)["csrf_token"]
        logout(client, {"Origin": ORIGIN, "X-CSRF-Token": csrf_token})

    events = [entry["event"] for entry in logs]
    assert {"login_succeeded", "logout", "http_request"} <= set(events)
    written = repr(logs)
    for secret in [*provider.issued, session_id, csrf_token, query["code"], query["state"]]:
        assert secret not in written
