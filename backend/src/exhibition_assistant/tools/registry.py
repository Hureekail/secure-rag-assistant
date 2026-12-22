"""The tools of v1 and their strict argument schemas (design §2 and §7).

A tool exists only if it is registered here. Each one takes exactly the arguments its schema
names, with exact types and formats; the venues always come from the login, never from the
model. The same schemas are given to the model as strict JSON schemas, so a well-behaved model
never sends anything else, and the code check refuses whatever a fooled one does send.
"""

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from typing import Annotated, Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

EXHIBIT_ID_PATTERN: Final = r"^EX-[0-9]{1,6}$"
TRANSPORT_ID_PATTERN: Final = r"^TR-[0-9]{1,6}$"

ExhibitId = Annotated[str, StringConstraints(pattern=EXHIBIT_ID_PATTERN)]
TransportId = Annotated[str, StringConstraints(pattern=TRANSPORT_ID_PATTERN)]


RecordKind = Literal["exhibit", "transport"]


class Arguments(BaseModel):
    """Base of every argument schema: the named fields with exact types, and nothing else."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class ExhibitArguments(Arguments):
    id: ExhibitId = Field(description="Exhibit ID, for example EX-1.")


class TransportArguments(Arguments):
    id: TransportId = Field(description="Transport ID, for example TR-1.")


class MissingId(Arguments):
    kind: RecordKind


@dataclass(frozen=True, slots=True)
class Tool:
    name: str
    description: str
    arguments: type[Arguments]
    # What valid arguments look like, for the error message of a rejected request.
    expected: str
    read_only: bool = True

    def definition(self) -> dict[str, Any]:
        """The tool as the model sees it: a function with a strict JSON schema."""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": _without_titles(self.arguments.model_json_schema()),
                "strict": True,
            },
        }


class Registry:
    def __init__(self, tools: Iterable[Tool]) -> None:
        self._tools: dict[str, Tool] = {}
        for tool in tools:
            if tool.name in self._tools:
                msg = f"tool {tool.name!r} is registered twice"
                raise ValueError(msg)
            self._tools[tool.name] = tool

    @property
    def names(self) -> frozenset[str]:
        return frozenset(self._tools)

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def definitions(self, allowed: Collection[str]) -> list[dict[str, Any]]:
        """The tools a user may use, in a stable order; unknown names are ignored."""
        return [self._tools[name].definition() for name in sorted(self.names & set(allowed))]


def _without_titles(schema: Any) -> Any:
    """Pydantic adds a title to every schema and property; the model does not need them."""
    if isinstance(schema, dict):
        return {
            key: _without_titles(value)
            for key, value in schema.items()
            # A property may itself be called "title", so only drop titles that are strings.
            if not (key == "title" and isinstance(value, str))
        }
    if isinstance(schema, list):
        return [_without_titles(item) for item in schema]
    return schema


GET_EXHIBIT: Final = Tool(
    name="get_exhibit",
    description=(
        "Read one exhibit of the user's venues: title, artist, object type, materials, size, "
        "weight, temperature, humidity and light limits, and handling notes."
    ),
    arguments=ExhibitArguments,
    expected='{"id": "EX-<number>"}',
)
GET_TRANSPORT: Final = Tool(
    name="get_transport",
    description=(
        "Read one transport of the user's venues: status, route, dates, vehicle, climate and "
        "cargo. It also checks the climate against each exhibit's limits and gives the days "
        "until departure, the hours in transit and the total weight."
    ),
    arguments=TransportArguments,
    expected='{"id": "TR-<number>"}',
)

REGISTRY: Final = Registry([GET_EXHIBIT, GET_TRANSPORT])
LOOKUPS: Final[Mapping[RecordKind, Tool]] = {"exhibit": GET_EXHIBIT, "transport": GET_TRANSPORT}
KINDS: Final[Mapping[str, RecordKind]] = {tool.name: kind for kind, tool in LOOKUPS.items()}

ASK_FOR_ID: Final = "ask_for_id"


def ask_for_id(allowed: Collection[str]) -> dict[str, Any]:
    """Not a lookup: the model's way to say that the user must first name a record. Only the kind
    of record comes from the model; the server words the question."""
    return {
        "type": "function",
        "function": {
            "name": ASK_FOR_ID,
            "description": (
                "Ask the user for the ID of the one exhibit or transport the question is about, "
                "when neither the question nor the conversation names it."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "kind": {
                        "type": "string",
                        "enum": [kind for kind, tool in LOOKUPS.items() if tool.name in allowed],
                        "description": "What the missing ID names.",
                    }
                },
                "required": ["kind"],
                "additionalProperties": False,
            },
            "strict": True,
        },
    }
