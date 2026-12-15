"""Per-request context: a request ID on every log line and response, plus an access log.

The access log records method, path, status and duration. It never records query
strings or bodies, because those can contain user text. When telemetry is exported (ADR-0025),
each request is also the root span of a trace, named after its route, with the same fields.
"""

import re
import time
import uuid
from contextlib import nullcontext

import structlog
from opentelemetry.trace import INVALID_SPAN, StatusCode
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from exhibition_assistant.observability import telemetry

REQUEST_ID_HEADER = "x-request-id"
SERVER_ERROR = 500
_SAFE_REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")

logger = structlog.get_logger(__name__)


def resolve_request_id(inbound: str | None) -> str:
    """Keep an inbound request ID only if it is safe to log; otherwise create one."""
    if inbound is not None and _SAFE_REQUEST_ID.fullmatch(inbound):
        return inbound
    return uuid.uuid4().hex


class RequestContextMiddleware:
    """Pure ASGI middleware, so the context also covers streaming responses."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        inbound = dict(scope["headers"]).get(REQUEST_ID_HEADER.encode())
        request_id = resolve_request_id(inbound.decode("latin-1") if inbound else None)
        started = time.perf_counter()
        status_code = 500

        async def send_with_request_id(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
                MutableHeaders(scope=message).append(REQUEST_ID_HEADER, request_id)
            await send(message)

        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)
        method, path = scope["method"], scope["path"]
        traced = (
            nullcontext(INVALID_SPAN)
            if path in telemetry.UNTRACED_PATHS
            else telemetry.span(
                method, {"http.request.method": method, "url.path": path, "request_id": request_id}
            )
        )
        with traced as current:
            try:
                await self.app(scope, receive, send_with_request_id)
            finally:
                # The route is known once routing has run: "/api/chats/{chat_id}", not the IDs.
                route = getattr(scope.get("route"), "path", None)
                if isinstance(route, str):
                    current.update_name(f"{method} {route}")
                    current.set_attribute("http.route", route)
                current.set_attribute("http.response.status_code", status_code)
                if status_code >= SERVER_ERROR:
                    current.set_status(StatusCode.ERROR)
                # Written inside the span, so an exported line joins the request's trace.
                logger.info(
                    "http_request",
                    method=method,
                    path=path,
                    status=status_code,
                    duration_ms=round((time.perf_counter() - started) * 1000, 1),
                )
                structlog.contextvars.clear_contextvars()
