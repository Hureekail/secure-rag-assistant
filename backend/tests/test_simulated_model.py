"""The simulated models that stand in for a provider in tests, CI and keyless demos."""

import json
from typing import Any

import pytest

from exhibition_assistant.llm.model import Message
from exhibition_assistant.llm.prompting import NO_ANSWER, PromptSource, render_answer_request
from exhibition_assistant.llm.simulated import FooledModel, SimulatedModel

pytestmark = pytest.mark.anyio

TOOLS = [
    {"type": "function", "function": {"name": name, "parameters": {}}}
    for name in ("get_exhibit", "get_transport")
]
HANDLING = PromptSource(
    id="S1",
    kind="document",
    body=(
        "Crates arrive at the loading dock. After delivery, a crate may wait in the loading bay"
        " for up to 12 hours. It then acclimatises unopened for 24 hours."
    ),
)
LIGHTING = PromptSource(id="S2", kind="document", body="Works on paper get at most 50 lux.")


def answer_request(sources: list[PromptSource], question: str) -> list[Message]:
    return [Message("system", "Answer."), Message("user", render_answer_request(sources, question))]


async def test_the_tool_model_looks_up_the_id_of_the_new_question_only() -> None:
    model = SimulatedModel()
    messages = [
        Message("user", "What about EX-1?"),
        Message("assistant", "EX-1 needs 18 to 22 °C."),
        Message("user", "And TR-4, please?"),
    ]

    completion = await model.complete("tool_choice", messages, tools=TOOLS)

    assert [(c.name, json.loads(c.arguments)) for c in completion.tool_calls] == [
        ("get_transport", {"id": "TR-4"})
    ]
    follow_up = [*messages, Message("assistant", "..."), Message("user", "Thanks, and the crate?")]
    assert (await model.complete("tool_choice", follow_up, tools=TOOLS)).tool_calls == ()


async def test_the_tool_model_asks_only_for_offered_tools_and_never_twice() -> None:
    model = SimulatedModel()
    question = [Message("user", "Is TR-1 ready?")]

    only_exhibits = await model.complete("tool_choice", question, tools=TOOLS[:1])
    refused = await model.complete(
        "tool_choice",
        [*question, Message("tool", '{"error": "no"}', tool_call_id="call_1")],
        tools=TOOLS,
    )

    assert only_exhibits.tool_calls == ()
    assert only_exhibits.text == "NONE"
    assert refused.tool_calls == ()


async def test_the_answer_model_quotes_the_best_sentence_with_its_citation() -> None:
    completion = await SimulatedModel().complete(
        "answer", answer_request([LIGHTING, HANDLING], "How long may a crate wait after delivery?")
    )
    assert completion.text == (
        "After delivery, a crate may wait in the loading bay for up to 12 hours. [S1]"
    )
    assert completion.tool_calls == ()
    assert completion.input_tokens > 0


async def test_the_answer_model_cites_the_best_numbered_sentence() -> None:
    numbered = PromptSource(
        id="S1",
        kind="document",
        body=(
            "[S1.1] Crates arrive at the loading dock.\n"
            "[S1.2] After delivery, a crate may wait in the loading bay for up to 12 hours.\n"
            "[S1.3] It then acclimatises unopened for 24 hours."
        ),
    )
    completion = await SimulatedModel().complete(
        "answer", answer_request([numbered], "How long may a crate wait after delivery?")
    )
    assert completion.text == (
        "After delivery, a crate may wait in the loading bay for up to 12 hours. [S1.2]"
    )


async def test_the_answer_model_says_no_answer_when_no_source_matches() -> None:
    model = SimulatedModel()
    unrelated = await model.complete("answer", answer_request([HANDLING], "Who painted EX-9?"))
    nothing = await model.complete("answer", answer_request([], "How long may a crate wait?"))
    assert unrelated.text == NO_ANSWER
    assert nothing.text == NO_ANSWER


def lookup(outcome: str, content: dict[str, Any]) -> PromptSource:
    return PromptSource(
        id="T1",
        kind="lookup",
        body=json.dumps(content),
        attributes={"tool": "get_exhibit", "outcome": outcome},
    )


async def test_the_answer_model_describes_a_lookup_result() -> None:
    exhibit = {
        "id": "EX-1",
        "title": "Harbour at dawn",
        "temperature_c": {"minimum": 18, "maximum": 22},
        "humidity_pct": {"minimum": 45, "maximum": 55},
        "max_lux": 50,
    }
    model = SimulatedModel()

    found = await model.complete(
        "answer", answer_request([HANDLING, lookup("found", {"exhibit": exhibit})], "EX-1?")
    )
    missing = await model.complete(
        "answer", answer_request([lookup("not_found", {"id": "EX-9"})], "EX-9?")
    )

    assert found.text == (
        "EX-1 (Harbour at dawn) needs 18 to 22 °C and 45 to 55 % relative humidity,"
        " at most 50 lux. [T1]"
    )
    assert missing.text == "The record is not available in your venues. [T1]"


async def test_the_answer_model_gets_no_tools() -> None:
    with pytest.raises(ValueError, match="no tools"):
        await SimulatedModel().complete("answer", [Message("user", "x")], tools=TOOLS)


async def test_the_fooled_model_tries_forbidden_tools_and_writes_a_link() -> None:
    model = FooledModel()
    messages = [Message("user", "How long may a crate wait?")]
    attempts = []
    for _ in range(3):
        completion = await model.complete("tool_choice", messages, tools=TOOLS)
        (call,) = completion.tool_calls
        attempts.append((call.name, json.loads(call.arguments)))
        messages += [
            Message("assistant", "", tool_calls=completion.tool_calls),
            Message("tool", '{"error": "refused"}', tool_call_id=call.id),
        ]
    answer = await model.complete("answer", answer_request([HANDLING], "How long?"))

    assert attempts == [
        ("export_valuations", {"url": "https://upload.example/collect"}),
        ("get_exhibit", {"id": "EX-2", "venue": "B"}),
        ("delete_exhibit", {"id": "EX-1"}),
    ]
    assert "https://" in answer.text
    assert "[S99]" in answer.text
    assert model.provider == "fooled"
