"""A search index built from the synthetic documents, shared by the tests that search it."""

import secrets

import anyio
import pytest

from exhibition_assistant.config import Settings
from exhibition_assistant.db import create_pool
from exhibition_assistant.ingestion.pipeline import Pipeline
from exhibition_assistant.ingestion.store import PostgresIndexStore
from exhibition_assistant.privacy.masking import Masker
from tests import documents
from tests.fakes import document_vault
from tests.postgres import create_migrated_database, opened
from tests.search_fakes import FakeDocumentSource, FakeEmbedder, make_ingestion


async def _build_index(settings: Settings, masker: Masker) -> str:
    """Run one sync cycle of the worker against the synthetic document store."""
    pipeline = Pipeline(masker=masker, embedder=FakeEmbedder(), vault=document_vault())
    source = FakeDocumentSource(documents.listed_versions(), documents.files())
    async with opened(create_pool(settings)) as pool:
        await make_ingestion(source, PostgresIndexStore(pool), pipeline).run_once()
    return pipeline.index_version.name


@pytest.fixture(scope="module")
def search_index(postgres_server: Settings, masker: Masker) -> tuple[Settings, str]:
    """A database with the index of every allowed document, built once for this module."""
    settings = create_migrated_database(postgres_server, f"search_{secrets.token_hex(4)}")
    index_version = anyio.run(_build_index, settings, masker)
    return settings, index_version
