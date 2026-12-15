"""Shared FastAPI dependencies."""

from typing import Final

from fastapi import Request, Response

from exhibition_assistant.config import Settings

NO_STORE: Final = {"Cache-Control": "no-store"}


def no_store(response: Response) -> None:
    """For routers whose answers hold a user's data: never cache them."""
    response.headers.update(NO_STORE)


def get_app_settings(request: Request) -> Settings:
    """The settings the running app was created with."""
    settings: Settings = request.app.state.settings
    return settings
