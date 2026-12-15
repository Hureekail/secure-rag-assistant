"""The code check (design checkpoint ③).

A tool request from the model runs only if the tool exists, is read-only, is allowed for this
user, and gets valid arguments. The request is untrusted text: its arguments arrive as a JSON
string and are parsed strictly, as one JSON object of at most 1 KB without duplicate keys,
holding exactly the schema's fields with exact types and formats.

A rejected request goes back to the model as an error message. The message repeats a tool name
only when it is a plain identifier, and never repeats the arguments.
"""

import json
import re
from collections.abc import Collection
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Final

from pydantic import ValidationError

from exhibition_assistant.tools.registry import REGISTRY, Arguments, Registry, Tool

MAX_ARGUMENT_BYTES: Final = 1024
_PLAIN_NAME: Final = re.compile(r"[a-z][a-z0-9_]{0,63}")


class RejectionReason(StrEnum):
    UNKNOWN_TOOL = "unknown_tool"
    NOT_READ_ONLY = "not_read_only"
    NOT_ALLOWED = "not_allowed"
    INVALID_ARGUMENTS = "invalid_arguments"


@dataclass(frozen=True, slots=True)
class ToolRequest:
    """A tool call as the model sends it: a name, and the arguments as JSON text."""

    name: str
    arguments: str


@dataclass(frozen=True, slots=True)
class ApprovedCall:
    tool: Tool
    arguments: Arguments


@dataclass(frozen=True, slots=True)
class Rejection:
    reason: RejectionReason
    message: str  # for the model
    tool: str | None  # the registered tool, if the name was one; safe to log


def check_request(
    request: ToolRequest, *, allowed_tools: Collection[str], registry: Registry = REGISTRY
) -> ApprovedCall | Rejection:
    name = request.name if isinstance(request.name, str) else ""
    tool = registry.get(name)
    if tool is None:
        shown = f"tool '{name}'" if _PLAIN_NAME.fullmatch(name) else "the requested tool"
        return Rejection(RejectionReason.UNKNOWN_TOOL, f"{shown} does not exist", None)
    if not tool.read_only:
        message = f"tool '{tool.name}' is not read-only"
        return Rejection(RejectionReason.NOT_READ_ONLY, message, tool.name)
    if tool.name not in allowed_tools:
        message = f"user has no access to '{tool.name}'"
        return Rejection(RejectionReason.NOT_ALLOWED, message, tool.name)
    arguments = _parse(request.arguments, tool.arguments)
    if arguments is None:
        message = f"invalid arguments for '{tool.name}': expected {tool.expected} and nothing else"
        return Rejection(RejectionReason.INVALID_ARGUMENTS, message, tool.name)
    return ApprovedCall(tool=tool, arguments=arguments)


class _DuplicateKeyError(ValueError):
    pass


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateKeyError(key)
        result[key] = value
    return result


def _no_constants(name: str) -> None:
    msg = f"{name} is not JSON"
    raise ValueError(msg)


def _parse(text: object, schema: type[Arguments]) -> Arguments | None:
    if not isinstance(text, str) or len(text.encode("utf-8", "replace")) > MAX_ARGUMENT_BYTES:
        return None
    try:
        value = json.loads(text, object_pairs_hook=_unique_keys, parse_constant=_no_constants)
    except (ValueError, RecursionError):
        return None
    if not isinstance(value, dict):
        return None
    try:
        return schema.model_validate(value)
    except ValidationError:
        return None
