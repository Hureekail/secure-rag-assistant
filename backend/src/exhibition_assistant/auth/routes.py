"""Login routes of the backend-for-frontend.

``GET /api/auth/login`` and ``GET /api/auth/callback`` are browser navigations, so they answer
with redirects. ``GET /api/auth/session`` and ``POST /api/auth/logout`` are called by the web app.
"""

from typing import Annotated, Literal

import structlog
from fastapi import APIRouter, Depends, Query, Request, Response, status
from fastapi.responses import RedirectResponse
from pydantic import AwareDatetime, BaseModel

from exhibition_assistant.api.dependencies import NO_STORE
from exhibition_assistant.auth.dependencies import (
    AppSettings,
    Auth,
    check_csrf,
    clear_session_cookie,
    cookie_options,
    optional_session,
    set_session_cookie,
)
from exhibition_assistant.auth.oidc import ProviderUnavailableError
from exhibition_assistant.auth.service import LOGIN_TIMEOUT, LoginError, Session
from exhibition_assistant.config import Settings

logger = structlog.get_logger(__name__)

router = APIRouter(prefix="/api/auth", tags=["auth"])


class SessionView(BaseModel):
    authenticated: Literal[True] = True
    username: str
    venues: list[str]
    tools: list[str]
    roles: list[str]
    csrf_token: str
    expires_at: AwareDatetime


class SignedOutView(BaseModel):
    authenticated: Literal[False] = False


def _redirect(location: str) -> RedirectResponse:
    return RedirectResponse(location, status_code=status.HTTP_302_FOUND, headers=NO_STORE)


def _clear_login_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(settings.login_cookie_name, **cookie_options(settings, "lax"))


@router.get("/login", response_class=RedirectResponse)
async def login(auth: Auth, settings: AppSettings) -> RedirectResponse:
    """Start the SSO login: redirect to the provider's login page."""
    try:
        start = await auth.start_login()
    except ProviderUnavailableError as failure:
        logger.warning("login_unavailable", error_type=type(failure).__name__)
        return _redirect("/?login=unavailable")
    response = _redirect(start.redirect_url)
    # Lax, not Strict: the provider sends the browser back with a cross-site navigation.
    response.set_cookie(
        settings.login_cookie_name,
        start.transaction,
        max_age=int(LOGIN_TIMEOUT.total_seconds()),
        **cookie_options(settings, "lax"),
    )
    return response


@router.get("/callback", response_class=RedirectResponse)
async def callback(  # noqa: PLR0913 - the provider's query parameters
    *,
    request: Request,
    auth: Auth,
    settings: AppSettings,
    code: Annotated[str | None, Query(max_length=4096)] = None,
    state: Annotated[str | None, Query(max_length=256)] = None,
    error: Annotated[str | None, Query(max_length=256)] = None,
) -> RedirectResponse:
    """Finish the SSO login and start a session. Never shows provider details to the user."""
    try:
        result = await auth.complete_login(
            transaction=request.cookies.get(settings.login_cookie_name),
            state=state,
            code=code,
            error=error,
        )
    except LoginError as failure:
        logger.warning("login_failed", reason=failure.reason)
        response = _redirect("/?login=failed")
    except ProviderUnavailableError as failure:
        logger.warning("login_unavailable", error_type=type(failure).__name__)
        response = _redirect("/?login=unavailable")
    else:
        previous = request.cookies.get(settings.session_cookie_name)
        if previous:
            await auth.discard(previous)
        response = _redirect("/")
        set_session_cookie(
            response, settings, result.session_id, int(auth.lifetime.total_seconds())
        )
    _clear_login_cookie(response, settings)
    return response


@router.get("/session")
async def session_info(
    response: Response,
    session: Annotated[Session | None, Depends(optional_session)],
) -> SessionView | SignedOutView:
    """Who is signed in, with which venues and tools, and the CSRF token for this session."""
    response.headers.update(NO_STORE)
    if session is None:
        return SignedOutView()
    return SessionView(
        username=session.username,
        venues=list(session.venues),
        tools=list(session.tools),
        roles=list(session.roles),
        csrf_token=session.csrf_token,
        expires_at=session.expires_at,
    )


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(request: Request, auth: Auth, settings: AppSettings) -> Response:
    """End the session here and at the SSO. Works even while the SSO is down."""
    session_id = request.cookies.get(settings.session_cookie_name)
    session = await auth.load(session_id, refresh=False) if session_id else None
    check_csrf(request, settings, session)
    if session_id:
        await auth.logout(session_id)
    response = Response(status_code=status.HTTP_204_NO_CONTENT, headers=NO_STORE)
    clear_session_cookie(response, settings)
    return response
