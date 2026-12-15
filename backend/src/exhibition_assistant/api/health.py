"""Liveness and readiness probes."""

from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status

router = APIRouter(tags=["health"])

DatabaseProbe = Callable[[], Awaitable[bool]]


def get_database_probe(request: Request) -> DatabaseProbe:
    """The database check of the running app's services."""
    probe: DatabaseProbe = request.app.state.services.database_probe
    return probe


@router.get("/healthz")
def liveness() -> dict[str, str]:
    """The process is up. Touches no dependency, so a slow database never restarts the app."""
    return {"status": "ok"}


@router.get("/readyz")
async def readiness(
    response: Response,
    probe: Annotated[DatabaseProbe, Depends(get_database_probe)],
) -> dict[str, str]:
    """The app can serve traffic: its database answers."""
    if await probe():
        return {"status": "ok"}
    response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return {"status": "unavailable"}
