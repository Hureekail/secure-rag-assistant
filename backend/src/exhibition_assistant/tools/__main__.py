"""Operator commands for the lookup tools, run inside the API container.

``python -m exhibition_assistant.tools check``
    Connects to each lookup system as the assistant does and checks its guard rails: the
    database role reads the safe columns, is read-only and cannot read restricted columns, and
    both transport APIs refuse calls without a token. Prints one JSON line per check and exits
    with 1 if any failed. It never prints records.

``python -m exhibition_assistant.tools call TOOL ARGUMENTS --venues A,C --tools get_exhibit``
    Runs one tool request through the code check and the lookups, as the assistant would for a
    user with these venues and tools, and prints the result as one JSON line. The user's
    access token is read from stdin, so it never appears in a process list or shell history.
"""

import argparse
import asyncio
import json
import sys
from dataclasses import asdict
from http import HTTPStatus
from typing import Any

import httpx2
import psycopg
from psycopg import errors

from exhibition_assistant.config import Settings, get_settings
from exhibition_assistant.http_client import make_client
from exhibition_assistant.observability.logging import configure_logging
from exhibition_assistant.services import HTTP_TIMEOUT_SECONDS, create_tool_runner
from exhibition_assistant.tools.check import ToolRequest
from exhibition_assistant.tools.exhibits import collections_conninfo, create_collections_pool
from exhibition_assistant.tools.runner import Caller
from exhibition_assistant.tools.transports import TransportReader

CHECKS = (
    "collections_reachable",
    "collections_safe_columns_readable",
    "collections_read_only",
    "collections_restricted_columns_refused",
    "fleet_refuses_anonymous_calls",
    "carrier_refuses_anonymous_calls",
)


async def _check_collections(settings: Settings) -> dict[str, bool]:
    results: dict[str, bool] = {}
    try:
        connection = await psycopg.AsyncConnection.connect(collections_conninfo(settings))
    except psycopg.Error:
        return {"collections_reachable": False}
    async with connection:
        results["collections_reachable"] = True
        cursor = await connection.execute("SELECT count(id) FROM collections.exhibits")
        results["collections_safe_columns_readable"] = await cursor.fetchone() is not None
        cursor = await connection.execute("SHOW transaction_read_only")
        results["collections_read_only"] = await cursor.fetchone() == ("on",)
        try:
            await connection.execute("SELECT insurance_value_eur FROM collections.exhibits")
        except errors.InsufficientPrivilege:
            results["collections_restricted_columns_refused"] = True
        else:
            results["collections_restricted_columns_refused"] = False
    return results


async def _refuses_anonymous_calls(http: httpx2.AsyncClient, url: str) -> bool:
    try:
        response = await http.get(url)
    except httpx2.HTTPError:
        return False
    return response.status_code == HTTPStatus.UNAUTHORIZED


async def check(settings: Settings, http: httpx2.AsyncClient) -> dict[str, bool]:
    results = await _check_collections(settings)
    reader = TransportReader(
        fleet_url=settings.fleet_api_url, carrier_url=settings.carrier_api_url, http=http
    )
    for system, url in reader.endpoints("TR-0").items():
        results[f"{system}_refuses_anonymous_calls"] = await _refuses_anonymous_calls(http, url)
    # A check that could not run failed.
    return {name: results.get(name, False) for name in CHECKS}


async def call(
    settings: Settings, http: httpx2.AsyncClient, request: ToolRequest, caller: Caller
) -> dict[str, Any]:
    pool = create_collections_pool(settings)
    runner = create_tool_runner(settings, http=http, collections_pool=pool)
    await pool.open(wait=False)
    try:
        result = await runner.handle(request, caller)
    finally:
        await pool.close()
    return {
        "tool": result.tool,
        "outcome": result.outcome,
        "content": result.content,
        "sources": [asdict(source) for source in result.sources],
    }


def _names(text: str) -> tuple[str, ...]:
    return tuple(sorted({name.strip() for name in text.split(",") if name.strip()}))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m exhibition_assistant.tools",
        description="Operator commands for the lookup tools.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="check the guard rails of each lookup system")
    run = commands.add_parser(
        "call", help="run one tool request; the user's access token is read from stdin"
    )
    run.add_argument("tool")
    run.add_argument("arguments", help="the arguments as JSON text, as the model sends them")
    run.add_argument("--venues", required=True, help="comma-separated venue IDs of the user")
    run.add_argument("--tools", required=True, help="comma-separated tools the user may use")
    return parser


async def _check(settings: Settings) -> dict[str, bool]:
    async with make_client(timeout=HTTP_TIMEOUT_SECONDS) as http:
        return await check(settings, http)


async def _call(settings: Settings, request: ToolRequest, caller: Caller) -> dict[str, Any]:
    async with make_client(timeout=HTTP_TIMEOUT_SECONDS) as http:
        return await call(settings, http, request, caller)


def main(argv: list[str] | None = None) -> int:
    options = _parser().parse_args(argv)
    settings = get_settings()
    configure_logging(settings.log_level)
    if options.command == "check":
        results = asyncio.run(_check(settings))
        for name, ok in results.items():
            sys.stdout.write(json.dumps({"check": name, "ok": ok}) + "\n")
        return 0 if all(results.values()) else 1
    caller = Caller(
        venues=_names(options.venues),
        tools=_names(options.tools),
        access_token=sys.stdin.read().strip(),
    )
    request = ToolRequest(options.tool, options.arguments)
    sys.stdout.write(json.dumps(asyncio.run(_call(settings, request, caller))) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
