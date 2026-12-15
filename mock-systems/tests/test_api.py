from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from jwt import PyJWKClientConnectionError

from mock_systems.api.auth import TokenVerifier
from mock_systems.api.data import load_data
from tests.conftest import AUDIENCE, ISSUER, TokenFactory


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_health_needs_no_token(client: TestClient) -> None:
    assert client.get("/healthz").json() == {"status": "ok"}


def test_missing_token_is_rejected(client: TestClient) -> None:
    response = client.get("/fleet/v1/transports/TR-1")

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize(
    "claims",
    [
        {"exp": datetime.now(UTC) - timedelta(minutes=1)},
        {"aud": "account"},
        {"iss": "http://evil.invalid/realms/exhibitions"},
        {"azp": None},
        {"sub": None},
    ],
    ids=["expired", "wrong-audience", "wrong-issuer", "no-azp", "no-sub"],
)
def test_invalid_tokens_are_rejected(
    client: TestClient, make_token: TokenFactory, claims: dict[str, Any]
) -> None:
    response = client.get("/fleet/v1/transports/TR-1", headers=_auth(make_token(**claims)))

    assert response.status_code == 401


def test_token_signed_with_another_key_is_rejected(
    client: TestClient, make_token: TokenFactory
) -> None:
    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    token = make_token(key=other_key)

    assert client.get("/fleet/v1/transports/TR-1", headers=_auth(token)).status_code == 401


def test_symmetric_algorithm_is_rejected(client: TestClient, make_token: TokenFactory) -> None:
    token = make_token(key="a-shared-secret-of-at-least-32-bytes!", algorithm="HS256")

    assert client.get("/fleet/v1/transports/TR-1", headers=_auth(token)).status_code == 401


def test_garbage_token_is_rejected(client: TestClient) -> None:
    response = client.get("/fleet/v1/transports/TR-1", headers=_auth("not-a-jwt"))

    assert response.status_code == 401


def test_identity_provider_outage_is_a_503(client: TestClient, make_token: TokenFactory) -> None:
    def unreachable(_token: str) -> Any:
        msg = "connection refused"
        raise PyJWKClientConnectionError(msg)

    client.app.state.verifier = TokenVerifier(  # type: ignore[attr-defined]
        issuer=ISSUER, audience=AUDIENCE, resolve_key=unreachable
    )

    assert client.get("/fleet/v1/transports/TR-1", headers=_auth(make_token())).status_code == 503


def test_lookup_apis_accept_only_the_assistant_client(
    client: TestClient, ingestion_headers: dict[str, str]
) -> None:
    assert client.get("/fleet/v1/transports/TR-1", headers=ingestion_headers).status_code == 403
    assert (
        client.get("/carriers/acme/v2/shipments/TR-101", headers=ingestion_headers).status_code
        == 403
    )


def test_fleet_returns_the_flat_record_with_restricted_fields(
    client: TestClient, user_headers: dict[str, str]
) -> None:
    record = client.get("/fleet/v1/transports/TR-1", headers=user_headers).json()

    assert record["transport_id"] == "TR-1"
    assert record["venue_id"] == "A"
    # A legacy system returns everything; the assistant's tools must drop these.
    assert record["declared_value_eur"] == 9574561
    assert record["driver_phone"] == "+44 20 7946 0211"


@pytest.mark.parametrize(
    ("query", "expected"),
    [("venue=A", 200), ("venue=B&venue=A", 200), ("venue=B", 404), ("venue=B&venue=C", 404)],
)
def test_fleet_venue_filter(
    client: TestClient, user_headers: dict[str, str], query: str, expected: int
) -> None:
    response = client.get(f"/fleet/v1/transports/TR-1?{query}", headers=user_headers)

    assert response.status_code == expected


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/fleet/v1/transports/TR-999", 404),
        ("/fleet/v1/transports/tr-1", 422),
        ("/fleet/v1/transports/TR-1%27%20OR%201=1", 422),
        ("/fleet/v1/transports/TR-1?venue=Z", 422),
    ],
)
def test_fleet_rejects_unknown_and_malformed_ids(
    client: TestClient, user_headers: dict[str, str], path: str, expected: int
) -> None:
    assert client.get(path, headers=user_headers).status_code == expected


def test_carrier_returns_the_nested_record(
    client: TestClient, user_headers: dict[str, str]
) -> None:
    record = client.get("/carriers/acme/v2/shipments/TR-102", headers=user_headers).json()

    assert record["shipment"] == {"ref": "TR-102", "state": "BOOKED", "venueCode": "C"}
    assert [item["exhibitRef"] for item in record["cargo"]] == ["EX-8", "EX-10"]
    assert record["cargo"][0]["insurance"]["valueEUR"] == 538914


def test_carrier_has_its_own_error_envelope(
    client: TestClient, user_headers: dict[str, str]
) -> None:
    response = client.get("/carriers/acme/v2/shipments/TR-1", headers=user_headers)

    assert response.status_code == 404
    assert response.json() == {
        "error": {"code": "SHIPMENT_NOT_FOUND", "message": "No shipment with this reference."}
    }


def test_document_list_is_only_for_the_ingestion_client(
    client: TestClient, user_headers: dict[str, str]
) -> None:
    assert client.get("/documents", headers=user_headers).status_code == 403


def test_document_list_includes_drafts_and_secret_types(
    client: TestClient, ingestion_headers: dict[str, str]
) -> None:
    items = client.get("/documents", headers=ingestion_headers).json()["items"]
    keys = {(item["document_id"], item["version"]): item for item in items}

    assert len(items) == 14
    assert keys[("DOC-A-HANDLING", 3)]["status"] == "draft"
    assert keys[("DOC-A-HANDLING", 3)]["approved_at"] is None
    assert keys[("DOC-A-INSURANCE-2026", 1)]["doc_type"] == "insurance_schedule"
    assert keys[("DOC-AC-COURIER-POLICY", 1)]["venues"] == ["A", "C"]
    changed = [item["changed_at"] for item in items]
    assert changed == sorted(changed)


def test_document_list_filters_by_change_time(
    client: TestClient, ingestion_headers: dict[str, str]
) -> None:
    response = client.get(
        "/documents", params={"changed_since": "2026-09-16T10:00:00Z"}, headers=ingestion_headers
    )
    found = [(item["document_id"], item["version"]) for item in response.json()["items"]]

    assert found == [
        ("DOC-C-PAPIER-PRET", 1),
        ("DOC-A-HANDLING", 3),
        ("DOC-A-COURIER-MEMO", 1),
    ]


def test_document_list_rejects_times_without_a_zone(
    client: TestClient, ingestion_headers: dict[str, str]
) -> None:
    response = client.get(
        "/documents", params={"changed_since": "2026-09-16T10:00:00"}, headers=ingestion_headers
    )

    assert response.status_code == 422


def test_download_matches_the_listed_checksum(
    client: TestClient, ingestion_headers: dict[str, str]
) -> None:
    items = client.get("/documents", headers=ingestion_headers).json()["items"]
    item = next(item for item in items if item["document_id"] == "DOC-B-KLIMA")
    response = client.get(item["file"]["url"], headers=ingestion_headers)

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["etag"] == f'"{item["file"]["sha256"]}"'
    assert len(response.content) == item["file"]["size_bytes"]


def test_assistant_may_download_files_for_citations(
    client: TestClient, user_headers: dict[str, str]
) -> None:
    response = client.get("/documents/DOC-A-HANDLING/versions/2/file", headers=user_headers)

    assert response.status_code == 200
    assert response.content.startswith(b"%PDF-")


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/documents/DOC-A-HANDLING/versions/9/file", 404),
        ("/documents/DOC-NOPE/versions/1/file", 404),
        ("/documents/doc-a-handling/versions/1/file", 422),
        ("/documents/DOC-A-HANDLING/versions/0/file", 422),
        ("/documents/..%2F..%2Fetc%2Fpasswd/versions/1/file", 404),
    ],
)
def test_download_rejects_unknown_and_malformed_paths(
    client: TestClient, ingestion_headers: dict[str, str], path: str, expected: int
) -> None:
    assert client.get(path, headers=ingestion_headers).status_code == expected


def test_start_up_fails_when_a_pdf_is_missing(tmp_path: Any) -> None:
    with pytest.raises(FileNotFoundError, match="Render the documents first"):
        load_data(tmp_path)


def test_api_docs_are_hidden_in_production(pdf_dir: Any, client: TestClient) -> None:
    from mock_systems.api.main import create_app  # noqa: PLC0415
    from mock_systems.api.settings import Settings  # noqa: PLC0415

    production = create_app(
        Settings(environment="production", documents_dir=pdf_dir),
        verifier=client.app.state.verifier,  # type: ignore[attr-defined]
    )

    assert production.openapi_url is None
    assert production.docs_url is None
