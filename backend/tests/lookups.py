"""The stand-in lookup systems for tool tests, and records to build fakes from.

The fleet and carrier APIs run in process (the mock-systems app with its real token checks),
reached through an ASGI transport. Tokens are signed with a key made for the test run.
"""

import json
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from importlib import resources
from pathlib import Path
from typing import Any

import httpx2
import jwt
from fastapi import FastAPI

from exhibition_assistant.http_client import make_client
from exhibition_assistant.tools.records import CargoItem, Exhibit, Range, Transport
from exhibition_assistant.tools.transports import TransportReader
from mock_systems.api.auth import TokenVerifier
from mock_systems.api.data import JsonRecord, MockData
from mock_systems.api.main import create_app
from mock_systems.api.settings import Settings as MockSettings
from tests.fakes import rsa_key, venue_users

ISSUER = "http://localhost:8081/realms/exhibitions"
AUDIENCE = "existing-systems"
BASE_URL = "http://existing-api:8000"
FLEET_URL = f"{BASE_URL}/fleet/v1"
CARRIER_URL = f"{BASE_URL}/carriers/acme/v2"
NOW = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)

# The demo users of the realm: venues and tools from their SSO groups.
DEMO_USERS = {name: (access.venues, access.tools) for name, access in venue_users().items()}
SIGNING_KEY = "existing-systems"


def user_token(**overrides: Any) -> str:
    """An access token like Keycloak signs for the web client; keywords override claims."""
    now = datetime.now(UTC)
    claims: dict[str, Any] = {
        "iss": ISSUER,
        "aud": [AUDIENCE, "account"],
        "sub": "4f0c8a52-0b8e-4bd5-9d0f-2f0a6f1d9c11",
        "azp": "assistant-web",
        "iat": now,
        "exp": now + timedelta(minutes=5),
    }
    claims.update(overrides)
    return jwt.encode(claims, rsa_key(SIGNING_KEY), algorithm="RS256", headers={"kid": "k1"})


def package_records(name: str) -> list[JsonRecord]:
    text = (resources.files("mock_systems") / "data" / name).read_text(encoding="utf-8")
    records: list[JsonRecord] = json.loads(text)
    return records


def mock_data(
    *, fleet: Iterable[JsonRecord] | None = None, carrier: Iterable[JsonRecord] | None = None
) -> MockData:
    """The stand-in transport records; the document store is not needed here."""
    fleet = package_records("fleet_transports.json") if fleet is None else fleet
    carrier = package_records("carrier_shipments.json") if carrier is None else carrier
    return MockData(
        fleet={record["transport_id"]: record for record in fleet},
        carrier={record["shipment"]["ref"]: record for record in carrier},
        versions=(),
    )


def mock_api(data: MockData | None = None) -> FastAPI:
    public_key = rsa_key(SIGNING_KEY).public_key()
    settings = MockSettings(
        environment="test", jwt_issuer=ISSUER, documents_dir=Path("/nonexistent")
    )
    verifier = TokenVerifier(issuer=ISSUER, audience=AUDIENCE, resolve_key=lambda _: public_key)
    return create_app(settings, verifier=verifier, data=data or mock_data())


def http_client(transport: httpx2.AsyncBaseTransport) -> httpx2.AsyncClient:
    """A client configured like the app's own."""
    return make_client(timeout=5.0, transport=transport)


def api_client(app: FastAPI | None = None) -> httpx2.AsyncClient:
    return http_client(httpx2.ASGITransport(app=app or mock_api()))


def transport_reader(http: httpx2.AsyncClient, *, timeout: float = 5.0) -> TransportReader:
    return TransportReader(fleet_url=FLEET_URL, carrier_url=CARRIER_URL, http=http, timeout=timeout)


def exhibit(  # noqa: PLR0913 - a record with sensible defaults
    exhibit_id: str,
    venue: str = "A",
    *,
    temperature: tuple[float, float] = (18, 22),
    humidity: tuple[float, float] = (45, 55),
    weight_kg: float = 10.0,
    title: str = "Untitled",
) -> Exhibit:
    return Exhibit(
        id=exhibit_id,
        venue=venue,
        venue_name=f"Venue {venue}",
        title=title,
        artist="Unknown",
        object_type="painting",
        materials="oil on canvas",
        year_created=1900,
        height_cm=50,
        width_cm=40,
        depth_cm=5,
        weight_kg=weight_kg,
        temperature_c=Range(minimum=temperature[0], maximum=temperature[1]),
        humidity_pct=Range(minimum=humidity[0], maximum=humidity[1]),
        max_lux=50,
        handling_notes="Gloves.",
        updated_at=NOW,
    )


def transport(  # noqa: PLR0913 - a record with sensible defaults
    transport_id: str,
    venue: str = "A",
    *,
    cargo: Iterable[CargoItem | str] = ("EX-1",),
    temperature: tuple[float, float] = (20, 20),
    humidity: tuple[float, float] = (50, 50),
    departure_at: datetime = NOW + timedelta(days=3),
    hours: float = 30,
) -> Transport:
    return Transport(
        id=transport_id,
        system="fleet",
        venue=venue,
        status="scheduled",
        origin="Here",
        destination="There",
        departure_at=departure_at,
        arrival_at=departure_at + timedelta(hours=hours),
        vehicle="Van",
        temperature_c=Range(minimum=temperature[0], maximum=temperature[1]),
        humidity_pct=Range(minimum=humidity[0], maximum=humidity[1]),
        cargo=tuple(
            CargoItem(exhibit_id=item) if isinstance(item, str) else item for item in cargo
        ),
    )
