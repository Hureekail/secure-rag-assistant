"""FastAPI dependencies: the signed-in user, session cookies and CSRF protection."""

import hmac
from typing import Annotated, Any, Literal

from fastapi import Depends, HTTPException, Request, Response, status

from exhibition_assistant.api.dependencies import get_app_settings
from exhibition_assistant.auth.service import AuthService, Session
from exhibition_assistant.config import Settings

CSRF_HEADER = "X-CSRF-Token"

AppSettings = Annotated[Settings, Depends(get_app_settings)]


def get_auth(request: Request) -> AuthService:
    auth: AuthService = request.app.state.services.auth
    return auth


Auth = Annotated[AuthService, Depends(get_auth)]


def cookie_options(settings: Settings, samesite: Literal["strict", "lax"]) -> dict[str, Any]:
    """Options shared by every cookie of the app: the whole site, HTTPS only, not for scripts."""
    return {"path": "/", "secure": settings.cookie_secure, "httponly": True, "samesite": samesite}


def set_session_cookie(
    response: Response, settings: Settings, session_id: str, max_age: int
) -> None:
    options = cookie_options(settings, "strict")
    response.set_cookie(settings.session_cookie_name, session_id, max_age=max_age, **options)


def clear_session_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(settings.session_cookie_name, **cookie_options(settings, "strict"))


async def optional_session(
    request: Request, response: Response, auth: Auth, settings: AppSettings
) -> Session | None:
    """The signed-in user, or None. A stale cookie is cleared."""
    session_id = request.cookies.get(settings.session_cookie_name)
    if not session_id:
        return None
    session = await auth.load(session_id)
    if session is None:
        clear_session_cookie(response, settings)
    return session


async def require_session(
    session: Annotated[Session | None, Depends(optional_session)],
) -> Session:
    if session is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "not signed in")
    return session


def check_csrf(request: Request, settings: Settings, session: Session | None) -> None:
    """Refuse a state-changing request that did not come from the assistant's own page.

    Two independent checks: the browser-set Origin (or Sec-Fetch-Site) header must name our
    own origin, and the request must carry the session's CSRF token, which a page on another
    site cannot read. The session cookie is also SameSite=Strict.
    """
    origin = request.headers.get("origin")
    if origin is not None:
        if origin != settings.public_origin:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "cross-origin request refused")
    elif request.headers.get("sec-fetch-site") != "same-origin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "request origin unknown")
    if session is None:
        return
    token = request.headers.get(CSRF_HEADER, "")
    if not hmac.compare_digest(token.encode("utf-8"), session.csrf_token.encode("utf-8")):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "missing or invalid CSRF token")


async def require_csrf(
    request: Request,
    settings: AppSettings,
    session: Annotated[Session | None, Depends(optional_session)],
) -> None:
    """For every state-changing route that acts for the signed-in user."""
    check_csrf(request, settings, session)
