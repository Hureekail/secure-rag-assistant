"""Application factory. Run with ``uvicorn exhibition_assistant.main:create_app --factory``."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, nullcontext

from fastapi import FastAPI

from exhibition_assistant import __version__
from exhibition_assistant.api import admin, chats, documents, health, me
from exhibition_assistant.api.errors import add_error_handlers
from exhibition_assistant.auth import routes as auth_routes
from exhibition_assistant.config import Settings, get_settings
from exhibition_assistant.observability.logging import configure_logging
from exhibition_assistant.observability.request_context import RequestContextMiddleware
from exhibition_assistant.observability.telemetry import configure_telemetry
from exhibition_assistant.services import Services, build_services
from exhibition_assistant.shutdown import on_stop_signal


def create_app(settings: Settings | None = None, *, services: Services | None = None) -> FastAPI:
    """Build the app. Tests pass ``services``; otherwise they are built at startup."""
    settings = settings or get_settings()
    configure_logging(settings.log_level)
    telemetry = configure_telemetry(
        settings.telemetry_endpoint,
        settings.telemetry_headers.get_secret_value(),
        environment=settings.environment,
        logs=settings.telemetry_logs,
        text=settings.telemetry_text,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        opened = build_services(settings) if services is None else nullcontext(services)
        try:
            # Leaving the task group waits for questions whose browser has gone.
            async with opened as app.state.services, asyncio.TaskGroup() as app.state.questions:
                with on_stop_signal(app.state.services.assistant.stop):
                    yield
        finally:
            # Sends what is still queued; the export never holds up a request before this.
            if telemetry is not None:
                telemetry.shutdown()

    app = FastAPI(
        title="Safe exhibition assistant",
        version=__version__,
        docs_url="/api/docs" if settings.docs_enabled else None,
        redoc_url=None,
        openapi_url="/api/openapi.json" if settings.docs_enabled else None,
        lifespan=lifespan,
        # FastAPI's built-in OpenTelemetry records exception messages and the input of failed
        # validation, which can quote a question. Our own spans and log export replace it
        # (ADR-0025), so it stays off even if a global provider is ever set.
        telemetry={
            "tracing": False,
            "metrics": False,
            "logs": False,
            "operation_spans": False,
            "auto_configure": False,
        },
    )
    app.state.settings = settings
    app.add_middleware(RequestContextMiddleware)
    add_error_handlers(app)
    app.include_router(health.router)
    app.include_router(auth_routes.router)
    app.include_router(chats.router)
    app.include_router(documents.router)
    app.include_router(admin.router)
    app.include_router(me.router)
    return app
