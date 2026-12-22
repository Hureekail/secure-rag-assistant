"""Long-lived services of the app: built at startup, closed at shutdown."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from functools import partial
from typing import Any

import httpx2
from langgraph.checkpoint.base import BaseCheckpointSaver
from psycopg_pool import AsyncConnectionPool

from exhibition_assistant.auth.oidc import OidcClient
from exhibition_assistant.auth.service import AuthService
from exhibition_assistant.auth.sessions import PostgresSessionStore, SessionStore
from exhibition_assistant.clock import Clock, utc_now
from exhibition_assistant.config import Settings
from exhibition_assistant.db import create_pool, database_is_reachable
from exhibition_assistant.embedding import Embedder, OnnxEmbedder
from exhibition_assistant.http_client import make_client
from exhibition_assistant.ingestion.pipeline import serving_index_version
from exhibition_assistant.llm.model import ChatModel
from exhibition_assistant.llm.openai_compatible import OpenAICompatibleModel
from exhibition_assistant.llm.prompting import load_prompts
from exhibition_assistant.llm.simulated import SimulatedModel
from exhibition_assistant.observability.scores import LangfuseRatingScores, RatingScores
from exhibition_assistant.observability.telemetry import parse_headers
from exhibition_assistant.privacy.masking import Masker
from exhibition_assistant.privacy.placeholders import DocumentValueVault, PlaceholderVault
from exhibition_assistant.retrieval.search import Retriever
from exhibition_assistant.tools.exhibits import ExhibitReader, create_collections_pool
from exhibition_assistant.tools.runner import ToolRunner
from exhibition_assistant.tools.transports import TransportReader
from exhibition_assistant.workflow.assistant import Assistant
from exhibition_assistant.workflow.citations import CitedFileReader, CitedFiles
from exhibition_assistant.workflow.graph.checkpoints import (
    create_checkpoint_pool,
    create_checkpointer,
)
from exhibition_assistant.workflow.graph.context import Limits, PassageSearch, SpanFinder
from exhibition_assistant.workflow.grounding import EmbeddingSupport
from exhibition_assistant.workflow.metrics import MetricsReport, PostgresMetricsStore
from exhibition_assistant.workflow.ratings import PostgresRatingCounts, RatingCounts
from exhibition_assistant.workflow.store import PostgresChatStore
from exhibition_assistant.workflow.user_stats import PostgresUserStats, UserStats

HTTP_TIMEOUT_SECONDS = 5.0


@dataclass(frozen=True, slots=True)
class Services:
    auth: AuthService
    database_probe: Callable[[], Awaitable[bool]]
    tools: ToolRunner
    assistant: Assistant
    citations: CitedFileReader
    metrics: MetricsReport
    user_stats: UserStats
    ratings: RatingCounts


def create_auth_service(
    settings: Settings,
    *,
    http: httpx2.AsyncClient,
    store: SessionStore,
    clock: Clock = utc_now,
) -> AuthService:
    """The login and session service; refuses to start without its secrets."""
    oidc = OidcClient(
        issuer=settings.oidc_issuer,
        internal_url=settings.oidc_internal_url,
        client_id=settings.oidc_client_id,
        client_secret=settings.required_secret("oidc_client_secret"),
        redirect_uri=settings.oidc_redirect_uri,
        http=http,
        clock=clock,
    )
    return AuthService(
        oidc=oidc,
        store=store,
        master_key=settings.session_master_key(),
        idle=timedelta(minutes=settings.session_idle_minutes),
        lifetime=timedelta(hours=settings.session_lifetime_hours),
        clock=clock,
    )


def create_tool_runner(
    settings: Settings,
    *,
    http: httpx2.AsyncClient,
    collections_pool: AsyncConnectionPool,
    clock: Clock = utc_now,
) -> ToolRunner:
    """The lookup tools; refuses to start without the collections database password."""
    settings.required_secret("collections_db_password")
    return ToolRunner(
        exhibits=ExhibitReader(collections_pool, timeout=settings.lookup_timeout_seconds),
        transports=TransportReader(
            fleet_url=settings.fleet_api_url,
            carrier_url=settings.carrier_api_url,
            http=http,
            timeout=settings.lookup_timeout_seconds,
        ),
        clock=clock,
    )


def create_model(settings: Settings, *, http: httpx2.AsyncClient) -> ChatModel:
    """The configured models; a real provider refuses to start without its key."""
    if settings.llm_provider == "simulated":
        return SimulatedModel()
    return OpenAICompatibleModel(
        base_url=settings.llm_base_url,
        api_key=settings.required_secret("llm_api_key"),
        models={"tool_choice": settings.llm_tool_model, "answer": settings.llm_answer_model},
        fallback_models=(
            {"answer": settings.llm_answer_fallback_model}
            if settings.llm_answer_fallback_model
            else None
        ),
        http=http,
        timeout=settings.llm_timeout_seconds,
        attempt_timeouts={"tool_choice": settings.llm_tool_timeout_seconds},
        max_output_tokens={
            "tool_choice": settings.llm_tool_max_output_tokens,
            "answer": settings.llm_answer_max_output_tokens,
        },
        reasoning_effort=settings.llm_reasoning_effort,
        max_retries=settings.llm_max_retries,
    )


def create_assistant(  # noqa: PLR0913 - the workflow's collaborators
    settings: Settings,
    *,
    pool: AsyncConnectionPool,
    tools: ToolRunner,
    masker: SpanFinder,
    search: PassageSearch,
    model: ChatModel,
    checkpointer: BaseCheckpointSaver[Any],
    embedder: Embedder | None = None,
    scores: RatingScores | None = None,
    clock: Clock = utc_now,
) -> Assistant:
    return Assistant(
        store=PostgresChatStore(pool),
        masker=masker,
        search=search,
        tools=tools,
        model=model,
        prompts=load_prompts(settings.prompt_version),
        vault=PlaceholderVault(settings.session_master_key()),
        documents=DocumentValueVault(settings.document_master_key()),
        metrics=PostgresMetricsStore(pool),
        checkpointer=checkpointer,
        clock=clock,
        limits=Limits(
            history_exchanges=settings.chat_history_exchanges,
            passages=settings.retrieval_passages,
            tool_retries=settings.tool_retries,
            answer_seconds=settings.answer_timeout_seconds,
        ),
        support=(
            EmbeddingSupport(embedder, settings.support_threshold) if embedder is not None else None
        ),
        scores=scores,
    )


def create_rating_scores(settings: Settings, *, http: httpx2.AsyncClient) -> RatingScores | None:
    """Ratings as scores in Langfuse, when traces go there and ratings are turned on (ADR-0032)."""
    if not settings.telemetry_ratings or settings.telemetry_endpoint is None:
        return None
    return LangfuseRatingScores(
        http,
        otel_endpoint=settings.telemetry_endpoint,
        headers=parse_headers(settings.telemetry_headers.get_secret_value()),
        environment=settings.environment,
    )


@asynccontextmanager
async def build_services(settings: Settings) -> AsyncIterator[Services]:
    """Connection pools, HTTP clients, models and the services built on them, for one process."""
    pool = create_pool(settings)
    collections = create_collections_pool(settings)
    checkpoints = create_checkpoint_pool(settings)
    # Loading the masking and embedding models takes a few seconds; do it off the event loop.
    masker, embedder = await asyncio.gather(
        asyncio.to_thread(Masker),
        asyncio.to_thread(
            OnnxEmbedder, settings.embedding_model_dir, threads=settings.embedding_threads
        ),
    )
    index_version = serving_index_version(embedder).name
    async with (
        make_client(timeout=HTTP_TIMEOUT_SECONDS) as http,
        # Model calls get their own client: longer timeouts and, from M7, the egress proxy.
        make_client(
            timeout=settings.llm_timeout_seconds, proxy=settings.llm_proxy_url
        ) as model_http,
    ):
        auth = create_auth_service(settings, http=http, store=PostgresSessionStore(pool))
        tools = create_tool_runner(settings, http=http, collections_pool=collections)
        assistant = create_assistant(
            settings,
            pool=pool,
            tools=tools,
            masker=masker,
            search=Retriever(pool=pool, embedder=embedder, index_version=index_version),
            model=create_model(settings, http=model_http),
            checkpointer=create_checkpointer(checkpoints, settings.session_master_key()),
            embedder=embedder,
            scores=create_rating_scores(settings, http=http),
        )
        citations = CitedFiles(
            pool=pool,
            index_version=index_version,
            store_url=settings.document_store_url,
            http=http,
            max_bytes=settings.max_document_bytes,
            timeout=settings.lookup_timeout_seconds,
        )
        # Do not wait for the databases: the app starts, /readyz reports its own database until
        # it answers, and a lookup reports its system as unavailable.
        await pool.open(wait=False)
        await collections.open(wait=False)
        await checkpoints.open(wait=False)
        try:
            yield Services(
                auth=auth,
                database_probe=partial(database_is_reachable, pool),
                tools=tools,
                assistant=assistant,
                citations=citations,
                metrics=PostgresMetricsStore(pool),
                user_stats=PostgresUserStats(pool),
                ratings=PostgresRatingCounts(pool),
            )
        finally:
            await checkpoints.close()
            await collections.close()
            await pool.close()
