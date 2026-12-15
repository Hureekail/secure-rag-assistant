"""The ingestion worker: ``python -m exhibition_assistant.ingestion``.

Every ``ingestion_interval_seconds`` it runs one sync cycle against the document store. It
touches a heartbeat file after every document and every 30 seconds while it waits; the container
health check (``ingestion.healthcheck``) reads the file's age, so a worker that hangs is reported
unhealthy. SIGTERM finishes the current document, then stops. A lost database connection ends
the process; Compose restarts it.
"""

import asyncio
import contextlib
import signal
import time
from pathlib import Path

import structlog

from exhibition_assistant.auth.oidc import OidcClient
from exhibition_assistant.clock import utc_now
from exhibition_assistant.config import Settings, get_settings
from exhibition_assistant.db import create_pool
from exhibition_assistant.embedding import OnnxEmbedder
from exhibition_assistant.http_client import make_client
from exhibition_assistant.ingestion.pipeline import Pipeline
from exhibition_assistant.ingestion.source import (
    DocumentStoreClient,
    DocumentStoreError,
    DocumentStoreUnavailableError,
    ServiceTokens,
)
from exhibition_assistant.ingestion.store import PostgresIndexStore
from exhibition_assistant.ingestion.sync import Syncer
from exhibition_assistant.observability.logging import configure_logging
from exhibition_assistant.privacy.masking import Masker
from exhibition_assistant.privacy.placeholders import DocumentValueVault

logger = structlog.get_logger(__name__)

HTTP_TIMEOUT_SECONDS = 30.0
HEARTBEAT_SECONDS = 30.0


async def run_cycles(
    syncer: Syncer, *, interval: float, heartbeat: Path, stop: asyncio.Event
) -> None:
    """Sync until ``stop`` is set; a failed cycle is logged and retried at the next interval."""
    while not stop.is_set():
        heartbeat.touch()
        started = time.monotonic()
        try:
            report = await syncer.run_once()
        except DocumentStoreUnavailableError as error:
            logger.warning("sync_postponed", error_type=type(error).__name__, reason=str(error))
        except DocumentStoreError as error:
            logger.error("sync_failed", error_type=type(error).__name__, reason=str(error))
        else:
            logger.info(
                "sync_finished",
                index_version=syncer.index_version,
                indexed=len(report.indexed),
                retagged=len(report.retagged),
                removed=len(report.removed),
                failed=len(report.failed),
                skipped=report.skipped,
                duration_s=round(time.monotonic() - started, 2),
            )
        await idle(interval, heartbeat=heartbeat, stop=stop)


async def idle(seconds: float, *, heartbeat: Path, stop: asyncio.Event) -> None:
    """Wait ``seconds``, or until ``stop`` is set, touching the heartbeat while waiting."""
    deadline = time.monotonic() + seconds
    while not stop.is_set() and (remaining := deadline - time.monotonic()) > 0:
        heartbeat.touch()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=min(remaining, HEARTBEAT_SECONDS))


async def run_worker(settings: Settings) -> None:
    client_secret = settings.required_secret("ingestion_client_secret")
    vault = DocumentValueVault(settings.document_master_key())  # fails early without the key
    # Loading the models takes a few seconds; do it before connecting anywhere.
    masker = await asyncio.to_thread(Masker)
    embedder = await asyncio.to_thread(
        OnnxEmbedder, settings.embedding_model_dir, threads=settings.embedding_threads
    )
    pipeline = Pipeline(masker=masker, embedder=embedder, vault=vault)
    logger.info("worker_started", index_version=pipeline.index_version.name)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signal_number in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(signal_number, stop.set)
    pool = create_pool(settings)
    async with make_client(timeout=HTTP_TIMEOUT_SECONDS) as http:
        oidc = OidcClient(
            issuer=settings.oidc_issuer,
            internal_url=settings.oidc_internal_url,
            client_id=settings.ingestion_client_id,
            client_secret=client_secret,
            http=http,
        )
        source = DocumentStoreClient(
            base_url=settings.document_store_url,
            tokens=ServiceTokens(oidc, utc_now),
            http=http,
            max_bytes=settings.max_document_bytes,
        )
        await pool.open(wait=True, timeout=30)
        try:
            syncer = Syncer(
                source=source,
                store=PostgresIndexStore(pool),
                processor=pipeline,
                indexed_types=settings.indexed_document_types,
                secret_types=settings.secret_document_types,
                clock=utc_now,
                on_progress=settings.worker_heartbeat_file.touch,
            )
            await run_cycles(
                syncer,
                interval=settings.ingestion_interval_seconds,
                heartbeat=settings.worker_heartbeat_file,
                stop=stop,
            )
        finally:
            await pool.close()
    logger.info("worker_stopped")


def main() -> int:
    settings = get_settings()
    configure_logging(settings.log_level)
    asyncio.run(run_worker(settings))
    return 0
