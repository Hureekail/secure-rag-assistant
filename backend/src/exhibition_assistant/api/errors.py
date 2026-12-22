"""Errors of the sign-in and the workflow, as HTTP answers: never cached, and with a
``Retry-After`` when trying again later can help."""

from collections.abc import Mapping
from typing import Final

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse
from langgraph.errors import NodeTimeoutError

from exhibition_assistant.api.dependencies import NO_STORE
from exhibition_assistant.auth.oidc import ProviderUnavailableError
from exhibition_assistant.llm.model import ModelBusyError, ModelUnavailableError
from exhibition_assistant.privacy.placeholders import TooManyPlaceholdersError
from exhibition_assistant.retrieval.search import IndexNotReadyError
from exhibition_assistant.workflow.assistant import (
    AssistantStoppingError,
    ChatBusyError,
    ChatNotFoundError,
    ChatVenuesChangedError,
    MessageNotFoundError,
    NotAnAnswerError,
    RunNotFoundError,
    RunOutdatedError,
    VenuesNotAllowedError,
    WrongRecordIdError,
)
from exhibition_assistant.workflow.citations import (
    CitedFileNotFoundError,
    CitedFileUnavailableError,
)

RETRY_AFTER_SECONDS: Final = "30"

# Exception type: status, detail, and the Retry-After value, if any.
_ERRORS: Final[Mapping[type[Exception], tuple[int, str, str | None]]] = {
    ProviderUnavailableError: (
        status.HTTP_503_SERVICE_UNAVAILABLE,
        "sign-in service unavailable",
        "10",
    ),
    ChatNotFoundError: (status.HTTP_404_NOT_FOUND, "chat not found", None),
    MessageNotFoundError: (status.HTTP_404_NOT_FOUND, "message not found", None),
    NotAnAnswerError: (status.HTTP_409_CONFLICT, "only answers can be rated", None),
    ChatVenuesChangedError: (
        status.HTTP_409_CONFLICT,
        "this chat used venues you no longer have; start a new chat",
        None,
    ),
    VenuesNotAllowedError: (
        status.HTTP_403_FORBIDDEN,
        "a chat may use only venues you have, and at least one",
        None,
    ),
    ChatBusyError: (
        status.HTTP_409_CONFLICT,
        "a question in this chat is still being answered",
        RETRY_AFTER_SECONDS,
    ),
    RunNotFoundError: (status.HTTP_404_NOT_FOUND, "no open question to continue", None),
    RunOutdatedError: (
        status.HTTP_409_CONFLICT,
        "this question can no longer be continued; ask it again",
        None,
    ),
    WrongRecordIdError: (
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        "this is not a record ID of the kind asked for",
        None,
    ),
    AssistantStoppingError: (
        status.HTTP_503_SERVICE_UNAVAILABLE,
        "the assistant is restarting",
        "10",
    ),
    TooManyPlaceholdersError: (
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        "this chat holds too much personal data; start a new chat",
        None,
    ),
    IndexNotReadyError: (
        status.HTTP_503_SERVICE_UNAVAILABLE,
        "documents are still being indexed",
        RETRY_AFTER_SECONDS,
    ),
    ModelBusyError: (
        status.HTTP_503_SERVICE_UNAVAILABLE,
        "the assistant is busy",
        RETRY_AFTER_SECONDS,
    ),
    ModelUnavailableError: (
        status.HTTP_503_SERVICE_UNAVAILABLE,
        "the assistant is unavailable",
        RETRY_AFTER_SECONDS,
    ),
    NodeTimeoutError: (
        status.HTTP_503_SERVICE_UNAVAILABLE,
        "the assistant is unavailable",
        RETRY_AFTER_SECONDS,
    ),
    CitedFileNotFoundError: (status.HTTP_404_NOT_FOUND, "document not found", None),
    CitedFileUnavailableError: (
        status.HTTP_502_BAD_GATEWAY,
        "the document store did not deliver the document",
        RETRY_AFTER_SECONDS,
    ),
}


def described(error: Exception) -> tuple[int, str, str | None] | None:
    """Status, detail and Retry-After value of an expected error; None for any other."""
    return next((_ERRORS[kind] for kind in type(error).__mro__ if kind in _ERRORS), None)


async def _error_answer(_request: Request, error: Exception) -> JSONResponse:
    answer = described(error)
    if answer is None:  # pragma: no cover - only registered exception types reach this handler
        raise error
    status_code, detail, retry_after = answer
    headers = dict(NO_STORE)
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    return JSONResponse({"detail": detail}, status_code=status_code, headers=headers)


def add_error_handlers(app: FastAPI) -> None:
    for kind in _ERRORS:
        app.add_exception_handler(kind, _error_answer)
