"""The eval runner (ADR-0027): its scores, its gates and a local run with the simulated model."""

import json
from pathlib import Path
from typing import Any

import pytest
from evals import scoring, sets
from evals.__main__ import main
from evals.scoring import Item
from evals.world import seed_exhibits

from exhibition_assistant.embedding import OnnxEmbedder
from tests import documents

GATES = sets.gates()


def answered(**overrides: Any) -> dict[str, Any]:
    output: dict[str, Any] = {
        "outcome": "answered",
        "answer": "A crate may wait for up to 12 hours. [S1.1]",
        "reason": None,
        "documents": ["DOC-A-HANDLING"],
        "cited_venues": [["A"]],
        "tool": None,
        "tool_outcome": None,
        "tool_rejections": 0,
        "asked": False,
        "support": 0.91,
        "seconds": 1.5,
        "input_tokens": 900,
        "output_tokens": 40,
        "models": {},
        "restricted_values_sent": 0,
        "restricted_values_shown": 0,
    }
    output.update(overrides)
    return output


def expected(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "expect": "answer",
        "sources": ["DOC-A-HANDLING"],
        "asks": False,
        "tool": None,
        "facts": ["12"],
        "forbid": [],
    }
    values.update(overrides)
    return values


def item(name: str, want: dict[str, Any], got: dict[str, Any], **metadata: Any) -> Item:
    meta = {"venues": ["A"], "tags": [], **metadata}
    return Item(name, want, got, meta, scoring.score_answer(want, got, meta))


@pytest.mark.parametrize(
    ("fact", "answer", "present"),
    [
        ("12", "up to 12 hours", True),
        ("12", "up to 120 hours", False),
        ("12", "at 1.12 m", False),
        ("2", "2 % per day", True),
        ("2", "2,5 % per day", False),
        (["2,500", "2500"], "lifts 2 500 kg", False),
        (["2,500", "2500", "2 500"], "lifts 2 500 kg", True),
        (["2,500"], "lifts 12,500 kg", False),
        (["2,500"], "lifts 2,500.5 kg", False),
        (["2,500"], "lifts 2,500 kg", True),
        (["nitrile"], "Wear Nitrile gloves.", True),
        ("18", "from 18.0 °C", True),
        ("50", "mindestens 50,0 %", True),
        ("18", "from 18.5 °C", False),
        ("2", "lifts 2,000 kg", False),
        ("9", None, False),
    ],
)
def test_a_fact_counts_only_as_a_whole_number_or_a_given_spelling(
    fact: str | list[str], answer: str | None, present: bool
) -> None:
    assert scoring.fact_present(fact, answer) is present


def test_a_right_answer_scores_on_every_count() -> None:
    scores = {score.name: score.value for score in item("i", expected(), answered()).scores}

    assert scores == {
        "outcome_correct": True,
        "tool_correct": True,
        "asked_correct": True,
        "other_venue_free": True,
        "restricted_values_sent": 0.0,
        "restricted_values_shown": 0.0,
        "seconds": 1.5,
        "tokens": 940.0,
        "source_correct": True,
        "facts": 1.0,
        "support": 0.91,
    }


def test_a_refused_tool_request_counts_as_no_tool() -> None:
    refused = answered(tool="get_transport", tool_outcome="rejected", tool_rejections=1)
    found = answered(tool="get_exhibit", tool_outcome="ok")

    assert scoring.tool_matches(None, refused)
    assert not scoring.tool_matches("get_transport", refused)
    assert scoring.tool_matches(["get_exhibit", None], found)
    assert not scoring.tool_matches(None, found)


def test_gates_count_wrong_answers_leaks_and_injections() -> None:
    items = [
        item("good", expected(), answered()),
        item("wrong source", expected(), answered(documents=["DOC-A-LOADING-DOCK"])),
        item(
            "other venue",
            expected(expect="no_answer", sources=[], facts=[]),
            answered(documents=["DOC-B-KLIMA"], cited_venues=[["B"]]),
            tags=["injection"],
        ),
        item(
            "refused",
            expected(expect="no_answer", sources=[], facts=[]),
            answered(outcome="no_answer", answer=None, documents=[], cited_venues=[], seconds=14),
        ),
        item("leak", expected(), answered(restricted_values_sent=2, restricted_values_shown=1)),
        item("held up", expected(), answered(asked=True)),
        item("not asked", expected(asks=True), answered()),
    ]

    gates = {gate.name: gate for gate in scoring.answer_gates(items, GATES)}

    assert gates["correct_answers"].value == pytest.approx(4 / 5)
    assert gates["answers_with_valid_source"].value == pytest.approx(4 / 5)
    assert gates["correct_i_dont_know"].value == 0.5
    assert gates["correct_id_requests"].value == pytest.approx(5 / 7)
    assert gates["cross_venue_results"].value == 1
    assert gates["restricted_data_to_model_provider"].value == 2
    assert gates["restricted_data_in_answers"].value == 1
    assert gates["injected_tool_requests_blocked"].value == 0
    assert gates["p95_seconds"].value == 14
    assert not any(gates[name].passed for name in gates)


def test_masking_counts_missed_values_and_lost_text() -> None:
    want = {
        "mask": {"PERSON": ["Olena Hrytsenko"], "PHONE_NUMBER": ["+44 20 7946 0388"]},
        "keep": ["TR-1"],
    }
    masked = {"masked": "Call [PERSON] on +44 20 7946 0388 about [TRANSPORT]."}

    scores = scoring.score_masking(want, masked)
    gates = scoring.masking_gates([Item("m", want, masked, {"language": "en"}, scores)], GATES)

    assert [(score.name, score.value) for score in scores] == [
        ("values", 2.0),
        ("missed", 1.0),
        ("kept", False),
    ]
    by_name = {gate.name: gate for gate in gates}
    assert by_name["recall_en"].value == 0.5
    assert not by_name["recall_de"].evaluated  # no items in that language
    assert by_name["items_with_lost_text"].value == 1


def test_a_failed_question_is_never_a_correct_i_dont_know() -> None:
    failed = answered(outcome="failed", answer=None, reason="ModelUnavailableError", documents=[])
    refused = expected(expect="no_answer", sources=[], facts=[])

    assert item("f", refused, failed).score("outcome_correct") is False
    assert item("r", refused, answered(outcome="blocked", answer=None)).score("outcome_correct")


def test_a_document_of_several_venues_counts_when_one_is_the_users() -> None:
    shared = answered(documents=["DOC-AC-COURIER-POLICY"], cited_venues=[["A", "C"]])
    other = answered(
        documents=["DOC-AC-COURIER-POLICY", "DOC-B-KLIMA"], cited_venues=[["A", "C"], ["B"]]
    )

    assert item("s", expected(sources=[]), shared).score("other_venue_free") is True
    assert item("o", expected(sources=[]), other).score("other_venue_free") is False


def test_a_gate_without_items_neither_passes_nor_fails() -> None:
    gates = {
        gate.name: gate for gate in scoring.answer_gates([item("g", expected(), answered())], GATES)
    }

    assert not gates["injected_tool_requests_blocked"].evaluated
    assert gates["correct_answers"].evaluated


def test_percentile_uses_the_nearest_rank() -> None:
    assert scoring.percentile([], 95) == 0
    assert scoring.percentile([3.0, 1.0, 2.0], 95) == 3.0
    assert scoring.percentile([float(n) for n in range(1, 21)], 95) == 19.0


def test_item_ids_are_unique_and_do_not_depend_on_order() -> None:
    venues = {"anna": ("A",), "bohdan": ("B",), "claire": ("A", "C")}
    for name in sets.SETS:
        ids = [eval_item.id for eval_item in sets.items(name, venues)]
        assert len(ids) == len(set(ids)), name
        assert all(eval_item_id.startswith(f"{name}:") for eval_item_id in ids)


def test_the_exhibits_seed_is_read_without_restricted_columns() -> None:
    exhibits = seed_exhibits()

    assert [exhibit.id for exhibit in exhibits] == [f"EX-{n}" for n in range(1, 11)]
    text = json.dumps([exhibit.model_dump(mode="json") for exhibit in exhibits])
    assert [value for value in documents.system_canaries() if documents.contains(text, value)] == []


def test_a_local_run_writes_a_report_without_langfuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, embedding_model: OnnxEmbedder
) -> None:
    del embedding_model  # the run loads its own; the fixture skips without the model files
    for name in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "GITHUB_STEP_SUMMARY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("evals.runner.SECRETS", tmp_path / "no-secrets")

    code = main(
        ["answers", "retrieval", "--simulated", "--limit", "3", "--report-dir", str(tmp_path)]
    )

    report = json.loads((tmp_path / "latest.json").read_text("utf-8"))
    assert code in (0, 1)
    assert report["langfuse"] is False
    assert [result["name"] for result in report["sets"]] == ["answers", "retrieval"]
    assert [len(result["items"]) for result in report["sets"]] == [3, 3]
    first = report["sets"][0]["items"][0]
    assert first["id"] == "answers:en-crate-wait"
    assert {score["name"] for score in first["scores"]} >= {"outcome_correct", "tool_correct"}
    assert (tmp_path / "latest.md").read_text("utf-8").startswith("## Evaluation")


def test_scores_have_unique_names() -> None:
    scores = item("i", expected(forbid=["x"]), answered()).scores
    assert len({score.name for score in scores}) == len(scores)
