import logging
import os
from collections.abc import Iterator, MutableMapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import structlog
from fastapi import FastAPI
from fastapi.testclient import TestClient
from opentelemetry.sdk.logs.export import InMemoryLogRecordExporter
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from exhibition_assistant.config import Settings
from exhibition_assistant.embedding import OnnxEmbedder
from exhibition_assistant.main import create_app
from exhibition_assistant.observability import telemetry
from exhibition_assistant.privacy.masking import Masker
from exhibition_assistant.services import Services
from tests.fakes import Clock, FakeProvider, MemorySessionStore, make_services, make_settings

pytest_plugins = ["tests.postgres", "tests.indexed"]

MODEL_DIR = Path(__file__).resolve().parents[1] / "models" / "multilingual-e5-small"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@dataclass(frozen=True, slots=True)
class Exported:
    spans: InMemorySpanExporter
    logs: InMemoryLogRecordExporter


@pytest.fixture
def exported() -> Iterator[Exported]:
    """Telemetry export to memory (ADR-0025), sent at once, for the length of the test."""
    exporters = Exported(InMemorySpanExporter(), InMemoryLogRecordExporter())
    telemetry.install(exporters.spans, exporters.logs, environment="test", batch=False)
    try:
        yield exporters
    finally:
        telemetry.uninstall()


@pytest.fixture
def captured_logs() -> Iterator[list[MutableMapping[str, Any]]]:
    """Every log event of the test, whatever level an earlier test configured."""
    config = structlog.get_config()
    structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.DEBUG))
    try:
        with structlog.testing.capture_logs() as logs:
            yield logs
    finally:
        structlog.configure(**config)


@pytest.fixture
def settings() -> Settings:
    return make_settings()


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def provider() -> FakeProvider:
    return FakeProvider()


@pytest.fixture
def store() -> MemorySessionStore:
    return MemorySessionStore()


@pytest.fixture
def services(
    settings: Settings, provider: FakeProvider, store: MemorySessionStore, clock: Clock
) -> Services:
    return make_services(settings, provider, store, clock)


@pytest.fixture
def app(settings: Settings, services: Services) -> FastAPI:
    return create_app(settings, services=services)


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app, follow_redirects=False) as test_client:
        yield test_client


@pytest.fixture(scope="session")
def masker() -> Masker:
    """The real masking models; loading them takes a few seconds, so once per run."""
    return Masker()


@pytest.fixture(scope="session")
def embedding_model() -> OnnxEmbedder:
    """The real embedding model, fetched by `make models`. CI always has it."""
    if not (MODEL_DIR / "manifest.json").is_file():
        message = "the embedding model is not downloaded (run `make models`)"
        if os.environ.get("CI"):
            pytest.fail(message)
        pytest.skip(message)
    return OnnxEmbedder(MODEL_DIR)
