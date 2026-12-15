"""Settings of the stand-in API, read from ``MOCK_*`` environment variables."""

from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="MOCK_", frozen=True, extra="ignore")

    environment: Literal["development", "test", "production"] = "production"
    # Tokens carry the public issuer URL; keys are fetched over the internal network.
    jwt_issuer: str = "http://localhost:8081/realms/exhibitions"
    jwt_audience: str = "existing-systems"
    jwks_url: str = "http://keycloak:8080/realms/exhibitions/protocol/openid-connect/certs"
    # The assistant's back end calls the lookup APIs with the signed-in user's token; the
    # ingestion job reads the document store with its own service account.
    web_client_id: str = "assistant-web"
    ingestion_client_id: str = "assistant-ingestion"
    documents_dir: Path = Path("/app/documents")

    @property
    def docs_enabled(self) -> bool:
        return self.environment != "production"
