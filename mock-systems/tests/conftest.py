from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mock_systems.api.auth import TokenVerifier
from mock_systems.api.main import create_app
from mock_systems.api.settings import Settings
from mock_systems.catalog import DocumentSpec, default_catalog
from mock_systems.pdfgen import write_all

ISSUER = "http://localhost:8081/realms/exhibitions"
AUDIENCE = "existing-systems"

TokenFactory = Callable[..., str]


@pytest.fixture(scope="session")
def catalog() -> tuple[DocumentSpec, ...]:
    return default_catalog()


@pytest.fixture(scope="session")
def pdf_dir(tmp_path_factory: pytest.TempPathFactory, catalog: tuple[DocumentSpec, ...]) -> Path:
    root = tmp_path_factory.mktemp("documents")
    write_all(root, catalog)
    return root


@pytest.fixture(scope="session")
def signing_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="session")
def make_token(signing_key: rsa.RSAPrivateKey) -> TokenFactory:
    """Sign a token like Keycloak would; keyword arguments override or remove claims."""

    def factory(*, key: Any = None, algorithm: str = "RS256", **overrides: Any) -> str:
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
        claims = {name: value for name, value in claims.items() if value is not None}
        return jwt.encode(claims, key or signing_key, algorithm=algorithm, headers={"kid": "k1"})

    return factory


@pytest.fixture
def settings(pdf_dir: Path) -> Settings:
    return Settings(environment="test", documents_dir=pdf_dir, jwt_issuer=ISSUER)


@pytest.fixture
def app(settings: Settings, signing_key: rsa.RSAPrivateKey) -> FastAPI:
    public_key = signing_key.public_key()
    verifier = TokenVerifier(
        issuer=ISSUER, audience=AUDIENCE, resolve_key=lambda _token: public_key
    )
    return create_app(settings, verifier=verifier)


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def user_headers(make_token: TokenFactory) -> dict[str, str]:
    return {"Authorization": f"Bearer {make_token()}"}


@pytest.fixture
def ingestion_headers(make_token: TokenFactory) -> dict[str, str]:
    token = make_token(azp="assistant-ingestion", sub="service-account-assistant-ingestion")
    return {"Authorization": f"Bearer {token}"}
