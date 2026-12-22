"""Answer ratings as scores on their traces in Langfuse (ADR-0032).

When the traces go to Langfuse (ADR-0025), a user's thumbs up or down on an answer also becomes
a score on the trace that answered it, so Langfuse shows the rating beside the answer's steps and
model calls, and its filters, review queues and dashboards can use it. A score carries the
trace ID, a score ID made from the message ID, the rating and the environment: never a user,
a question or an answer. Rating again replaces the score; taking the rating back deletes it.

The chat keeps the rating whatever happens here: a failed call is logged and dropped.
"""

from collections.abc import Mapping
from http import HTTPStatus
from typing import Final, Protocol
from uuid import UUID

import httpx2
import structlog

from exhibition_assistant.workflow.store import Rating

logger = structlog.get_logger(__name__)

SCORE_NAME: Final = "user_rating"
# Where Langfuse takes traces over OpenTelemetry; its score API is a sibling of it.
LANGFUSE_OTEL_PATH: Final = "/api/public/otel"
_VALUES: Final[Mapping[Rating, int]] = {"up": 1, "down": 0}


class RatingScores(Protocol):
    async def rated(self, message_id: UUID, trace_id: str, rating: Rating | None) -> None: ...


def scores_url(otel_endpoint: str) -> str:
    """Langfuse's score API, beside the OpenTelemetry endpoint the traces go to."""
    base = otel_endpoint.rstrip("/")
    if not base.endswith(LANGFUSE_OTEL_PATH):
        msg = f"not a Langfuse OpenTelemetry endpoint: it must end in {LANGFUSE_OTEL_PATH}"
        raise ValueError(msg)
    return base.removesuffix(LANGFUSE_OTEL_PATH) + "/api/public/scores"


class LangfuseRatingScores:
    def __init__(
        self,
        http: httpx2.AsyncClient,
        *,
        otel_endpoint: str,
        headers: Mapping[str, str],
        environment: str,
    ) -> None:
        self._http = http
        self._url = scores_url(otel_endpoint)
        self._headers = dict(headers)
        self._environment = environment

    async def rated(self, message_id: UUID, trace_id: str, rating: Rating | None) -> None:
        score_id = f"rating-{message_id}"
        try:
            if rating is None:
                response = await self._http.delete(f"{self._url}/{score_id}", headers=self._headers)
            else:
                response = await self._http.post(
                    self._url,
                    headers=self._headers,
                    json={
                        "id": score_id,
                        "traceId": trace_id,
                        "name": SCORE_NAME,
                        "value": _VALUES[rating],
                        "dataType": "BOOLEAN",
                        "environment": self._environment,
                    },
                )
        except httpx2.HTTPError as error:
            logger.warning("rating_score_failed", error_type=type(error).__name__)
            return
        if response.is_success or (rating is None and response.status_code == HTTPStatus.NOT_FOUND):
            return
        logger.warning("rating_score_failed", status=response.status_code)
