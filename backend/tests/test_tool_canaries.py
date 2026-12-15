"""Every tool, record and demo user against the real stand-ins: venues hold, nothing leaks.

The collections database runs its own init scripts, and the fleet and carrier APIs run in
process with their real token checks. No restricted value of any system may reach a tool
result, a citation or a log line.
"""

import json
from collections.abc import AsyncIterator, MutableMapping
from dataclasses import asdict
from typing import Any

import pytest

from exhibition_assistant.config import Settings
from exhibition_assistant.tools.check import ToolRequest
from exhibition_assistant.tools.exhibits import ExhibitReader, create_collections_pool
from exhibition_assistant.tools.runner import Caller, ToolResult, ToolRunner
from tests import documents
from tests.lookups import DEMO_USERS, NOW, api_client, transport_reader, user_token
from tests.postgres import opened

pytestmark = pytest.mark.anyio

EXHIBIT_IDS = [f"EX-{number}" for number in range(1, 12)]
TRANSPORT_IDS = ["TR-1", "TR-2", "TR-3", "TR-4", "TR-101", "TR-102", "TR-103", "TR-999"]
EXHIBIT_VENUES = {f"EX-{number}": "A" for number in range(1, 5)} | {
    **{f"EX-{number}": "B" for number in range(5, 8)},
    **{f"EX-{number}": "C" for number in range(8, 11)},
}
TRANSPORT_VENUES = {
    "TR-1": "A",
    "TR-2": "B",
    "TR-3": "C",
    "TR-4": "A",
    "TR-101": "B",
    "TR-102": "C",
    "TR-103": "A",
}


@pytest.fixture
async def runner(collections_database: Settings) -> AsyncIterator[ToolRunner]:
    async with (
        opened(create_collections_pool(collections_database)) as pool,
        api_client() as http,
    ):
        yield ToolRunner(
            exhibits=ExhibitReader(pool), transports=transport_reader(http), clock=lambda: NOW
        )


async def run(runner: ToolRunner, caller: Caller, tool: str, record_id: str) -> ToolResult:
    return await runner.handle(ToolRequest(tool, json.dumps({"id": record_id})), caller)


def leaked(value: object) -> list[str]:
    text = json.dumps(value, default=str, ensure_ascii=False)
    return [canary for canary in documents.system_canaries() if documents.contains(text, canary)]


def test_the_scan_would_notice_a_leak() -> None:
    assert leaked({"insured": "EUR 7 310 042.00", "contact": "Petro Shevchuk"}) == [
        "7310042",
        "Petro Shevchuk",
    ]


@pytest.mark.parametrize("user", sorted(DEMO_USERS))
async def test_a_demo_user_sees_their_venues_only_and_nothing_restricted(
    runner: ToolRunner, user: str, captured_logs: list[MutableMapping[str, Any]]
) -> None:
    venues, tools = DEMO_USERS[user]
    caller = Caller(venues=venues, tools=tools, access_token=user_token())
    found: dict[str, set[str]] = {"get_exhibit": set(), "get_transport": set()}

    for tool, ids in (("get_exhibit", EXHIBIT_IDS), ("get_transport", TRANSPORT_IDS)):
        for record_id in ids:
            result = await run(runner, caller, tool, record_id)
            assert leaked(result.content) == [], (tool, record_id)
            assert leaked([asdict(source) for source in result.sources]) == []
            assert {source.venue for source in result.sources} <= set(venues)
            if result.outcome == "found":
                found[tool].add(record_id)
            else:
                assert result.outcome in {"not_found", "rejected"}, result

    allowed = set(tools)
    expected_exhibits = {i for i, venue in EXHIBIT_VENUES.items() if venue in venues}
    expected_transports = {i for i, venue in TRANSPORT_VENUES.items() if venue in venues}
    assert found["get_exhibit"] == (expected_exhibits if "get_exhibit" in allowed else set())
    assert found["get_transport"] == (expected_transports if "get_transport" in allowed else set())
    assert any(log["event"] == "tool_finished" for log in captured_logs)
    assert leaked(captured_logs) == []


async def test_the_planted_climate_mismatches_are_found(runner: ToolRunner) -> None:
    # TR-3 keeps 24 °C for EX-9 (16-22 °C); TR-101 allows up to 21 °C for EX-7 (up to 20 °C).
    # The second caller has no get_exhibit: the limits are read for the check anyway.
    claire = Caller(
        venues=("A", "C"), tools=("get_exhibit", "get_transport"), access_token=user_token()
    )
    transports_only = Caller(venues=("B",), tools=("get_transport",), access_token=user_token())

    fleet = await run(runner, claire, "get_transport", "TR-3")
    carrier = await run(runner, transports_only, "get_transport", "TR-101")

    (ex9,) = fleet.content["checks"]["climate"]
    assert (ex9["exhibit_id"], ex9["temperature_c"]["fit"]) == ("EX-9", "outside")
    assert ex9["temperature_c"]["above_maximum_by"] == 2
    assert ex9["humidity_pct"]["fit"] == "within"
    (ex7,) = carrier.content["checks"]["climate"]
    assert (ex7["exhibit_id"], ex7["temperature_c"]["fit"]) == ("EX-7", "partly_outside")
    assert ex7["temperature_c"]["above_maximum_by"] == 1
    assert carrier.content["checks"]["weight"] == {
        "total_kg": 145.0,
        "basis": "crates",
        "complete": True,
    }


async def test_the_weight_of_a_fleet_transport_comes_from_the_exhibits(runner: ToolRunner) -> None:
    anna = Caller(venues=("A",), tools=("get_transport",), access_token=user_token())
    result = await run(runner, anna, "get_transport", "TR-1")
    assert result.content["checks"]["weight"] == {
        "total_kg": 60.5,  # EX-1 18.5 kg and EX-3 42 kg
        "basis": "exhibits",
        "complete": True,
    }
    assert result.content["checks"]["days_until_departure"] == -4  # left on 8 December
