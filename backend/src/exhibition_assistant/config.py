"""Runtime settings.

Plain values come from environment variables prefixed with ``APP_``. Secrets come from
files in a secrets directory (Docker secrets inside containers), so they never live in
the repository, in images or in prompts.
"""

import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Literal, Self
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from exhibition_assistant.llm.prompting import PROMPT_VERSIONS

DEFAULT_SECRETS_DIR = Path("/run/secrets")

Environment = Literal["development", "test", "production"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR"]

_HEX_KEY = re.compile(r"[0-9a-fA-F]{64,}")
_MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}")


class Settings(BaseSettings):
    """Application settings, validated once at startup."""

    model_config = SettingsConfigDict(env_prefix="APP_", extra="ignore", frozen=True)

    environment: Environment = "development"
    log_level: LogLevel = "INFO"

    database_host: str = "localhost"
    database_port: int = 5432
    database_name: str = "assistant"
    database_user: str = "assistant"
    database_password: SecretStr = SecretStr("")

    # Where browsers reach the assistant; the OIDC redirect URI and the CSRF origin check use it.
    public_url: str = "http://localhost:8080"
    # The SSO: its public issuer (the `iss` claim, the login page) and the address the back end
    # uses for server-to-server calls (discovery, tokens, keys, logout).
    oidc_issuer: str = "http://localhost:8081/realms/exhibitions"
    oidc_internal_url: str = "http://keycloak:8080/realms/exhibitions"
    oidc_client_id: str = "assistant-web"
    oidc_client_secret: SecretStr = SecretStr("")

    # Master key for sealing tokens at rest and the login cookie: at least 32 bytes, hex.
    session_key: SecretStr = SecretStr("")
    # Master key for the values indexing removes from documents (ADR-0019): the worker seals
    # them, the API opens them. At least 32 bytes, hex; never the session key.
    document_key: SecretStr = SecretStr("")
    # Secure cookies need HTTPS; only a local HTTP stack may turn them off.
    cookie_secure: bool = True
    session_idle_minutes: int = Field(default=30, ge=5, le=240)
    session_lifetime_hours: int = Field(default=8, ge=1, le=24)

    # Local embedding model files (scripts/fetch_models.py), shared by ingestion and search.
    embedding_model_dir: Path = Path("/app/models/multilingual-e5-small")
    embedding_threads: int = Field(default=2, ge=1, le=16)

    # Ingestion worker: the document store and the service account it reads it with.
    document_store_url: str = "http://existing-api:8000"
    ingestion_client_id: str = "assistant-ingestion"
    ingestion_client_secret: SecretStr = SecretStr("")
    ingestion_interval_seconds: int = Field(default=60, ge=5, le=3600)
    max_document_bytes: int = Field(default=50 * 1024 * 1024, ge=1024)
    # Only these document types are indexed; secret types never are, even if listed above.
    indexed_document_types: tuple[str, ...] = (
        "handling_guide",
        "climate_spec",
        "lighting_spec",
        "courier_policy",
        "facility_guide",
        "memo",
        "loan_conditions",
    )
    secret_document_types: tuple[str, ...] = ("insurance_schedule",)
    worker_heartbeat_file: Path = Path("/tmp/worker-heartbeat")  # noqa: S108 - a tmpfs in Compose

    # Lookup systems for the tools (design checkpoint ④). The collections database is read with
    # a read-only role that may select the safe columns only; the transport APIs are called with
    # the signed-in user's own access token.
    collections_db_host: str = "existing-sql"
    collections_db_port: int = 5432
    collections_db_name: str = "collections"
    collections_db_user: str = "assistant_reader"
    collections_db_password: SecretStr = SecretStr("")
    fleet_api_url: str = "http://existing-api:8000/fleet/v1"
    carrier_api_url: str = "http://existing-api:8000/carriers/acme/v2"
    lookup_timeout_seconds: float = Field(default=5.0, gt=0, le=30)

    # Models (ADR-0016). "simulated" needs no key and never leaves the machine; any provider
    # with an OpenAI-compatible API works through base URL, key and model IDs. The default is
    # the free tier of Google's Gemini API: Gemini Flash-Lite picks tools and writes answers
    # (ADR-0028). A fallback model, if set, writes the answer when the answer model fails; none
    # by default. The key is the secret file app_llm_api_key.
    llm_provider: Literal["simulated", "openai-compatible"] = "simulated"
    llm_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai"
    llm_api_key: SecretStr = SecretStr("")
    llm_tool_model: str = "gemini-3.5-flash-lite"
    llm_answer_model: str = "gemini-3.5-flash-lite"
    llm_answer_fallback_model: str | None = None
    # Sent with every call when set. Gemma models on the Gemini API refuse it (400).
    llm_reasoning_effort: Literal["none", "minimal", "low", "medium", "high"] | None = None
    llm_timeout_seconds: float = Field(default=30.0, gt=0, le=120)
    # Tool choice is a short request: one attempt that takes longer is cut off and retried. The
    # free tier sometimes holds one for 10 to 25 seconds, and a second attempt is usually quick.
    llm_tool_timeout_seconds: float = Field(default=8.0, gt=0, le=120)
    llm_max_retries: int = Field(default=2, ge=0, le=5)
    llm_tool_max_output_tokens: int = Field(default=1024, ge=64, le=8192)
    llm_answer_max_output_tokens: int = Field(default=2048, ge=128, le=8192)
    # Outbound proxy for model calls, if any (the egress proxy of M7).
    llm_proxy_url: str | None = None
    # Free-tier requests a day per model, shown next to the day's count on the admin page
    # (ADR-0020); a model left out shows its count alone. JSON in the environment.
    # Optional export of logs and traces over OpenTelemetry (ADR-0025): the base URL of an
    # OTLP/HTTP receiver, as in OTEL_EXPORTER_OTLP_ENDPOINT; unset, nothing is exported. The
    # headers, usually the receiver's API key, are the secret file app_telemetry_headers, in the
    # format of OTEL_EXPORTER_OTLP_HEADERS.
    telemetry_endpoint: str | None = None
    telemetry_headers: SecretStr = SecretStr("")
    # Off sends traces only, for receivers that take no logs.
    telemetry_logs: bool = True
    # On adds the masked text of questions, prompts and answers to the traces: what the model
    # provider gets, before placeholders are filled in again (ADR-0026).
    telemetry_text: bool = False
    # On also sends each answer's rating as a score on its trace, when the traces go to Langfuse:
    # the endpoint must then be Langfuse's, ending in /api/public/otel (ADR-0032).
    telemetry_ratings: bool = False
    llm_daily_request_limits: dict[str, int] = Field(
        default_factory=lambda: {"gemini-3.5-flash": 20}
    )
    prompt_version: str = "v5"

    # One question (design section 3).
    chat_history_exchanges: int = Field(default=3, ge=0, le=10)
    retrieval_passages: int = Field(default=5, ge=1, le=20)
    tool_retries: int = Field(default=2, ge=0, le=2)
    # Time for the tool choice, lookup and answer of one question. It stays below the web
    # server's proxy_read_timeout (30 s), so a slow provider ends in a clean 503, not a 504.
    answer_timeout_seconds: float = Field(default=25.0, gt=0, le=120)
    # Answers whose weakest part scores below this, against the sentences it cites, count as
    # weakly supported in the metrics (ADR-0021); evals/grounding calibrates it.
    support_threshold: float = Field(default=0.84, ge=-1, le=1)

    @field_validator(
        "public_url",
        "oidc_issuer",
        "oidc_internal_url",
        "document_store_url",
        "fleet_api_url",
        "carrier_api_url",
    )
    @classmethod
    def _plain_http_url(cls, value: str) -> str:
        return _base_url(value, schemes={"http", "https"})

    @field_validator("llm_base_url")
    @classmethod
    def _https_provider(cls, value: str) -> str:
        return _base_url(value, schemes={"https"})

    @field_validator("llm_proxy_url")
    @classmethod
    def _proxy_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parts = urlsplit(value)
        if parts.scheme not in {"http", "https"} or not parts.netloc or parts.path.strip("/"):
            msg = f"{value!r} must be an http(s) proxy URL without a path"
            raise ValueError(msg)
        return value

    @field_validator("prompt_version")
    @classmethod
    def _known_prompt_version(cls, value: str) -> str:
        if value not in PROMPT_VERSIONS:
            msg = f"unknown prompt version {value!r}; known: {PROMPT_VERSIONS}"
            raise ValueError(msg)
        return value

    @field_validator("llm_tool_model", "llm_answer_model")
    @classmethod
    def _model_id(cls, value: str) -> str:
        if not _MODEL_ID.fullmatch(value):
            msg = f"{value!r} is not a model ID"
            raise ValueError(msg)
        return value

    @field_validator("llm_answer_fallback_model")
    @classmethod
    def _optional_model_id(cls, value: str | None) -> str | None:
        return cls._model_id(value) if value else None

    @field_validator("public_url")
    @classmethod
    def _served_at_the_root(cls, value: str) -> str:
        if urlsplit(value).path:
            msg = "the assistant is served at the root of public_url, without a path"
            raise ValueError(msg)
        return value

    @field_validator("telemetry_endpoint")
    @classmethod
    def _telemetry_endpoint(cls, value: str | None) -> str | None:
        if not value or not value.strip():
            return None
        parsed = urlsplit(value.strip())
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            msg = "telemetry_endpoint must be an http or https URL"
            raise ValueError(msg)
        if parsed.query or parsed.fragment or parsed.username or parsed.password:
            msg = "telemetry_endpoint takes no query, fragment or credentials; use the headers"
            raise ValueError(msg)
        return value.strip()

    @model_validator(mode="after")
    def _ratings_go_to_langfuse(self) -> Self:
        if self.telemetry_ratings and not (
            self.telemetry_endpoint
            and self.telemetry_endpoint.rstrip("/").endswith("/api/public/otel")
        ):
            msg = "telemetry_ratings needs a Langfuse telemetry_endpoint: .../api/public/otel"
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _production_is_https_only(self) -> Self:
        if self.environment == "production" and (
            not self.public_url.startswith("https://") or not self.cookie_secure
        ):
            msg = "production requires an https public_url and secure cookies"
            raise ValueError(msg)
        if (
            self.environment == "production"
            and self.telemetry_endpoint
            and not self.telemetry_endpoint.startswith("https://")
        ):
            msg = "production sends telemetry over https only"
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _secret_types_are_never_indexed(self) -> Self:
        overlap = set(self.indexed_document_types) & set(self.secret_document_types)
        if overlap:
            msg = f"secret document types cannot be indexed: {sorted(overlap)}"
            raise ValueError(msg)
        return self

    @property
    def docs_enabled(self) -> bool:
        """Interactive API docs are served outside production only."""
        return self.environment != "production"

    @property
    def public_origin(self) -> str:
        parts = urlsplit(self.public_url)
        return f"{parts.scheme}://{parts.netloc}"

    @property
    def oidc_redirect_uri(self) -> str:
        return f"{self.public_url}/api/auth/callback"

    @property
    def session_cookie_name(self) -> str:
        return self._cookie_name("assistant_session")

    @property
    def login_cookie_name(self) -> str:
        return self._cookie_name("assistant_login")

    def _cookie_name(self, base: str) -> str:
        # The __Host- prefix makes browsers refuse the cookie unless it is Secure, has Path=/
        # and no Domain: it cannot be set by a sibling domain or sent over plain HTTP.
        return f"__Host-{base}" if self.cookie_secure else base

    def required_secret(self, name: str) -> SecretStr:
        """A secret the caller cannot start without; raises if it is empty."""
        secret: SecretStr = getattr(self, name)
        if not secret.get_secret_value():
            msg = f"{name} is missing (secret file app_{name})"
            raise RuntimeError(msg)
        return secret

    def session_master_key(self) -> bytes:
        """The session master key as bytes; raises if it is missing or too short."""
        return _master_key("session_key", self.session_key)

    def document_master_key(self) -> bytes:
        """The document value key as bytes; raises if it is missing or too short."""
        return _master_key("document_key", self.document_key)


def _base_url(value: str, *, schemes: set[str]) -> str:
    """A base URL that paths are appended to: no query, fragment or trailing slash."""
    parts = urlsplit(value)
    if parts.scheme not in schemes or not parts.netloc:
        msg = f"{value!r} must be an {'/'.join(sorted(schemes))} URL"
        raise ValueError(msg)
    if parts.query or parts.fragment or value.endswith("/"):
        msg = f"{value!r} must have no query, fragment or trailing slash"
        raise ValueError(msg)
    return value


def _master_key(name: str, secret: SecretStr) -> bytes:
    value = secret.get_secret_value().strip()
    if not _HEX_KEY.fullmatch(value) or len(value) % 2:
        msg = f"{name} must be at least 32 bytes, hex encoded (make secrets creates one)"
        raise ValueError(msg)
    return bytes.fromhex(value)


def load_settings(secrets_dir: Path | None = None) -> Settings:
    """Build settings, reading secret files from ``secrets_dir`` when it exists.

    A secret file is named after its variable, e.g. ``app_database_password``.
    """
    directory = secrets_dir or Path(os.environ.get("APP_SECRETS_DIR", DEFAULT_SECRETS_DIR))
    if directory.is_dir():
        return Settings(_secrets_dir=directory)
    return Settings()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Settings for the running process, loaded once."""
    return load_settings()
