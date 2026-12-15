import re

import pytest
from fastapi.testclient import TestClient

from exhibition_assistant.observability.request_context import resolve_request_id


def test_every_response_gets_a_request_id(client: TestClient) -> None:
    response = client.get("/healthz")

    assert re.fullmatch(r"[0-9a-f]{32}", response.headers["x-request-id"])


def test_a_safe_inbound_request_id_is_kept(client: TestClient) -> None:
    response = client.get("/healthz", headers={"X-Request-ID": "edge-7f3a.1"})

    assert response.headers["x-request-id"] == "edge-7f3a.1"


@pytest.mark.parametrize(
    "inbound",
    ["", "x" * 65, "has space", "line\nbreak", '{"json":1}', "<script>", "ünïcode"],
)
def test_an_unsafe_inbound_request_id_is_replaced(inbound: str) -> None:
    resolved = resolve_request_id(inbound)

    assert resolved != inbound
    assert re.fullmatch(r"[0-9a-f]{32}", resolved)


def test_a_missing_request_id_is_generated() -> None:
    assert re.fullmatch(r"[0-9a-f]{32}", resolve_request_id(None))
