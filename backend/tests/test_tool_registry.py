import json

import pytest

from exhibition_assistant.auth.identity import access_from_groups
from exhibition_assistant.tools.registry import (
    GET_EXHIBIT,
    GET_TRANSPORT,
    REGISTRY,
    ExhibitArguments,
    Registry,
    Tool,
)


def test_v1_has_two_read_only_tools() -> None:
    assert REGISTRY.names == {"get_exhibit", "get_transport"}
    assert all(REGISTRY.get(name).read_only for name in REGISTRY.names)  # type: ignore[union-attr]


def test_a_tool_cannot_be_registered_twice() -> None:
    with pytest.raises(ValueError, match="registered twice"):
        Registry([GET_EXHIBIT, GET_EXHIBIT])


def test_the_model_is_offered_only_the_tools_the_user_may_use() -> None:
    names = [item["function"]["name"] for item in REGISTRY.definitions(["get_exhibit"])]
    assert names == ["get_exhibit"]
    assert REGISTRY.definitions([]) == []
    assert REGISTRY.definitions(["export_valuations"]) == []


@pytest.mark.parametrize(
    ("tool", "pattern"),
    [(GET_EXHIBIT, "^EX-[0-9]{1,6}$"), (GET_TRANSPORT, "^TR-[0-9]{1,6}$")],
)
def test_each_tool_has_a_strict_schema_with_one_id_and_no_venue(tool: Tool, pattern: str) -> None:
    definition = tool.definition()
    parameters = definition["function"]["parameters"]

    assert definition["type"] == "function"
    assert definition["function"]["strict"] is True
    assert parameters["type"] == "object"
    assert parameters["required"] == ["id"]
    assert parameters["additionalProperties"] is False
    assert list(parameters["properties"]) == ["id"]
    assert parameters["properties"]["id"]["type"] == "string"
    assert parameters["properties"]["id"]["pattern"] == pattern
    assert '"title"' not in json.dumps(parameters)


def test_argument_models_are_exact() -> None:
    assert ExhibitArguments.model_validate({"id": "EX-1"}).id == "EX-1"
    for wrong in ({"id": "EX-1", "venue": "B"}, {"id": 1}, {"id": "ex-1"}, {}):
        with pytest.raises(ValueError, match="validation error"):
            ExhibitArguments.model_validate(wrong)


def test_tool_groups_name_registered_tools_only() -> None:
    access = access_from_groups(["/venues/A", "/tools/get_exhibit", "/tools/export_valuations"])
    assert access.tools == ("get_exhibit",)
