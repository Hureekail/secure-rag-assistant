"""The support score with the real embedding model, across languages (ADR-0021).

Parts that restate their cited sentence must mostly score at or above the threshold the app
uses, and parts that restate another sentence of the same document mostly below it. The score
only flags answers in the metrics, so the gates leave room for misses either way.
"""

from pathlib import Path
from typing import Any

import pytest
import yaml

from exhibition_assistant.embedding import OnnxEmbedder
from exhibition_assistant.workflow.grounding import EmbeddingSupport, check_grounding
from exhibition_assistant.workflow.output_check import AnswerPart
from tests.fakes import make_settings

EVALS = Path(__file__).resolve().parents[2] / "evals"


def _load(path: Path) -> Any:
    return yaml.safe_load(path.read_text("utf-8"))


@pytest.fixture(scope="module")
def pairs() -> dict[str, list[dict[str, str]]]:
    loaded: dict[str, list[dict[str, str]]] = _load(EVALS / "grounding" / "pairs.yaml")
    return loaded


def test_the_support_score_meets_the_release_gates(
    pairs: dict[str, list[dict[str, str]]], embedding_model: OnnxEmbedder
) -> None:
    gates = _load(EVALS / "gates.yaml")["grounding"]
    support = EmbeddingSupport(embedding_model, make_settings().support_threshold)

    supported = support.scores([(case["part"], case["source"]) for case in pairs["supported"]])
    wrong = support.scores([(case["part"], case["source"]) for case in pairs["wrong_sentence"]])

    above = sum(score >= support.threshold for score in supported) / len(supported)
    below = sum(score < support.threshold for score in wrong) / len(wrong)
    assert above >= gates["supported_at_or_above_threshold_min"], sorted(supported)
    assert below >= gates["wrong_sentence_below_threshold_min"], sorted(wrong)


def test_supported_parts_pass_the_number_check_in_every_language(
    pairs: dict[str, list[dict[str, str]]],
) -> None:
    # The eval set doubles as a test that translated numbers and units still match.
    failures = [
        case
        for case in pairs["supported"]
        if check_grounding([AnswerPart(case["part"], ("S1.1",))], {"S1.1": case["source"]})
    ]
    assert failures == []
