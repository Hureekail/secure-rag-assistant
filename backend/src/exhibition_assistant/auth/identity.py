"""Venues and tools come from SSO groups, and from nowhere else (design checkpoint ①).

Groups use full paths: ``/venues/A`` gives venue A, ``/tools/get_exhibit`` gives that tool and
``/roles/admin`` the admin role, which opens the metrics page (ADR-0020). Anything else is ignored,
including tools and roles the assistant does not have.
"""

import re
from dataclasses import dataclass

from exhibition_assistant.tools.registry import REGISTRY

VENUE_GROUP_PREFIX = "/venues/"
TOOL_GROUP_PREFIX = "/tools/"
ROLE_GROUP_PREFIX = "/roles/"
ADMIN_ROLE = "admin"
ROLES = frozenset({ADMIN_ROLE})

_VENUE_ID = re.compile(r"[A-Z0-9]{1,16}")


@dataclass(frozen=True, slots=True)
class Access:
    venues: tuple[str, ...]
    tools: tuple[str, ...]
    roles: tuple[str, ...] = ()


def access_from_groups(groups: object) -> Access:
    """Map the ``groups`` claim to sorted venues, tools and roles; anything else is ignored."""
    if not isinstance(groups, list):
        return Access(venues=(), tools=())
    venues: set[str] = set()
    tools: set[str] = set()
    roles: set[str] = set()
    for group in groups:
        if not isinstance(group, str):
            continue
        if group.startswith(VENUE_GROUP_PREFIX):
            venue = group.removeprefix(VENUE_GROUP_PREFIX)
            if _VENUE_ID.fullmatch(venue):
                venues.add(venue)
        elif group.startswith(TOOL_GROUP_PREFIX):
            tool = group.removeprefix(TOOL_GROUP_PREFIX)
            if tool in REGISTRY.names:
                tools.add(tool)
        elif group.startswith(ROLE_GROUP_PREFIX):
            role = group.removeprefix(ROLE_GROUP_PREFIX)
            if role in ROLES:
                roles.add(role)
    return Access(
        venues=tuple(sorted(venues)), tools=tuple(sorted(tools)), roles=tuple(sorted(roles))
    )
