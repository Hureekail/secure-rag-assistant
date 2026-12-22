"""One tool request from the model, checked and run (design checkpoints ③ and ④).

The runner checks the request, runs the tool with the caller's venues and token, and returns
JSON for the model plus the records it came from, for citations. A rejected or failed request
becomes an error the model can act on. Logs name the tool, the outcome and the duration; they
never hold arguments or results.
"""

import time
from collections.abc import Awaitable, Callable, Collection
from dataclasses import field
from typing import Any, Literal, Protocol

import structlog
from pydantic.dataclasses import dataclass

from exhibition_assistant.clock import Clock
from exhibition_assistant.tools.calculations import transport_checks
from exhibition_assistant.tools.check import (
    Rejection,
    RejectionReason,
    ToolRequest,
    check_request,
)
from exhibition_assistant.tools.records import (
    Exhibit,
    FailureOutcome,
    LookupFailedError,
    RecordSystem,
    Transport,
)
from exhibition_assistant.tools.registry import (
    GET_EXHIBIT,
    GET_TRANSPORT,
    REGISTRY,
    Arguments,
    ExhibitArguments,
    Registry,
    TransportArguments,
)

logger = structlog.get_logger(__name__)

Outcome = Literal["found", "not_found", "rejected", "unavailable", "invalid_record", "ambiguous"]


@dataclass(frozen=True, slots=True)
class Caller:
    """The signed-in user, as the tools see them: venues and tools from the SSO groups."""

    venues: tuple[str, ...]
    tools: tuple[str, ...]
    access_token: str = field(repr=False)
    # The IDs the conversation names; None for the operator's command line, which has none.
    named_ids: frozenset[str] | None = None


@dataclass(frozen=True, slots=True)
class RecordSource:
    """A record an answer may cite."""

    system: RecordSystem
    record_id: str
    venue: str


@dataclass(frozen=True, slots=True)
class ToolResult:
    tool: str | None  # the registered tool, if the request named one
    outcome: Outcome
    content: dict[str, Any]  # JSON for the model
    sources: tuple[RecordSource, ...] = ()
    rejection: RejectionReason | None = None


class ExhibitLookup(Protocol):
    async def get(
        self, exhibit_ids: Collection[str], venues: Collection[str]
    ) -> dict[str, Exhibit]: ...


class TransportLookup(Protocol):
    async def get(
        self, transport_id: str, *, venues: Collection[str], token: str
    ) -> Transport | None: ...


Executor = Callable[[Arguments, Caller], Awaitable[ToolResult]]

_FAILURES: dict[FailureOutcome, str] = {
    "unavailable": "the {kind} lookup is unavailable right now; try again later",
    "invalid_record": "the {kind} record could not be read",
    "ambiguous": "more than one system has a {kind} with this ID, so it cannot be shown",
}


class ToolRunner:
    def __init__(
        self,
        *,
        exhibits: ExhibitLookup,
        transports: TransportLookup,
        clock: Clock,
        registry: Registry = REGISTRY,
    ) -> None:
        self._exhibits = exhibits
        self._transports = transports
        self._clock = clock
        self._registry = registry
        self._executors: dict[str, tuple[str, Executor]] = {
            GET_EXHIBIT.name: ("exhibit", self._get_exhibit),
            GET_TRANSPORT.name: ("transport", self._get_transport),
        }
        missing = registry.names - set(self._executors)
        if missing:
            msg = f"registered tools without an executor: {sorted(missing)}"
            raise ValueError(msg)

    def definitions(self, caller: Caller) -> list[dict[str, Any]]:
        """The tools to offer the model: only those the caller may use."""
        return self._registry.definitions(caller.tools)

    async def handle(self, request: ToolRequest, caller: Caller) -> ToolResult:
        started = time.perf_counter()
        checked = check_request(
            request, allowed_tools=caller.tools, registry=self._registry, named=caller.named_ids
        )
        if isinstance(checked, Rejection):
            logger.warning("tool_rejected", tool=checked.tool, reason=checked.reason.value)
            return ToolResult(
                checked.tool, "rejected", {"error": checked.message}, rejection=checked.reason
            )
        name = checked.tool.name
        kind, executor = self._executors[name]
        try:
            result = await executor(checked.arguments, caller)
        except LookupFailedError as failure:
            message = _FAILURES[failure.outcome].format(kind=kind)
            result = ToolResult(name, failure.outcome, {"error": message})
        logger.info(
            "tool_finished",
            tool=name,
            outcome=result.outcome,
            sources=len(result.sources),
            duration_ms=round((time.perf_counter() - started) * 1000, 1),
        )
        return result

    async def _get_exhibit(self, arguments: Arguments, caller: Caller) -> ToolResult:
        if not isinstance(arguments, ExhibitArguments):
            raise TypeError(type(arguments).__name__)
        exhibit = (await self._exhibits.get([arguments.id], caller.venues)).get(arguments.id)
        if exhibit is None:
            return _not_found(GET_EXHIBIT.name, "exhibit", arguments.id)
        return ToolResult(
            GET_EXHIBIT.name,
            "found",
            {"exhibit": exhibit.model_dump(mode="json")},
            (RecordSource("collections", exhibit.id, exhibit.venue),),
        )

    async def _get_transport(self, arguments: Arguments, caller: Caller) -> ToolResult:
        if not isinstance(arguments, TransportArguments):
            raise TypeError(type(arguments).__name__)
        transport = await self._transports.get(
            arguments.id, venues=caller.venues, token=caller.access_token
        )
        if transport is None:
            return _not_found(GET_TRANSPORT.name, "transport", arguments.id)
        exhibit_ids = [item.exhibit_id for item in transport.cargo]
        try:
            exhibits = await self._exhibits.get(exhibit_ids, caller.venues)
            available = True
        except LookupFailedError:
            # The transport itself is still worth showing; the checks say what is missing.
            exhibits, available = {}, False
        checks = transport_checks(
            transport, exhibits, now=self._clock(), exhibits_available=available
        )
        sources = (
            RecordSource(transport.system, transport.id, transport.venue),
            *(RecordSource("collections", e.id, e.venue) for e in exhibits.values()),
        )
        return ToolResult(
            GET_TRANSPORT.name,
            "found",
            {
                "transport": transport.model_dump(mode="json"),
                "checks": checks.model_dump(mode="json"),
            },
            sources,
        )


def _not_found(tool: str, kind: str, record_id: str) -> ToolResult:
    return ToolResult(tool, "not_found", {"error": f"no {kind} {record_id} in your venues"})
