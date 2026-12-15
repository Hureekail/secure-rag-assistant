"""The operator commands, against the stand-ins."""

import json
import secrets

import httpx2
import pytest

from exhibition_assistant.config import Settings
from exhibition_assistant.tools.__main__ import CHECKS, call, check
from exhibition_assistant.tools.check import ToolRequest
from exhibition_assistant.tools.runner import Caller
from tests import documents
from tests.fakes import make_settings
from tests.lookups import api_client, http_client, user_token

pytestmark = pytest.mark.anyio


async def test_check_passes_against_the_stand_ins(collections_database: Settings) -> None:
    async with api_client() as http:
        assert await check(collections_database, http) == dict.fromkeys(CHECKS, True)


async def test_check_fails_for_systems_it_cannot_reach() -> None:
    def unreachable(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("connection refused", request=request)

    settings = make_settings(collections_db_port=9, collections_db_host="127.0.0.1")
    async with http_client(httpx2.MockTransport(unreachable)) as http:
        assert await check(settings, http) == dict.fromkeys(CHECKS, False)


async def test_check_fails_when_an_api_answers_without_a_token() -> None:
    open_door = httpx2.MockTransport(lambda _: httpx2.Response(200, json={}))
    settings = make_settings(collections_db_port=9, collections_db_host="127.0.0.1")
    async with http_client(open_door) as http:
        results = await check(settings, http)
    assert results["fleet_refuses_anonymous_calls"] is False
    assert results["carrier_refuses_anonymous_calls"] is False


async def test_call_runs_one_request_as_the_assistant_would(
    collections_database: Settings,
) -> None:
    caller = Caller(venues=("A",), tools=("get_transport",), access_token=user_token())
    async with api_client() as http:
        result = await call(
            collections_database, http, ToolRequest("get_transport", '{"id": "TR-1"}'), caller
        )

    assert (result["tool"], result["outcome"]) == ("get_transport", "found")
    assert result["sources"][0] == {"system": "fleet", "record_id": "TR-1", "venue": "A"}
    text = json.dumps(result)
    assert [value for value in documents.system_canaries() if documents.contains(text, value)] == []


async def test_call_needs_the_collections_password() -> None:
    caller = Caller(venues=("A",), tools=("get_exhibit",), access_token=secrets.token_hex(8))
    async with api_client() as http:
        with pytest.raises(RuntimeError, match="collections_db_password"):
            await call(make_settings(), http, ToolRequest("get_exhibit", "{}"), caller)
