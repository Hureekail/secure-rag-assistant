"""The eval sets in /evals as items: input, expected output, metadata and an ID that never changes.

An item's ID is what Langfuse keeps its history under, so it must not depend on the order of the
YAML file: answers name their own, the other sets derive one from their content.
"""

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import yaml

from evals.world import EVALS

SETS: Final = ("answers", "retrieval", "grounding", "masking")
LANGUAGES: Final = ("en", "uk", "de", "fr")


@dataclass(frozen=True, slots=True)
class EvalItem:
    id: str
    input: Mapping[str, Any]
    expected: Mapping[str, Any]
    metadata: Mapping[str, Any]


def load(path: Path) -> Any:
    return yaml.safe_load(path.read_text("utf-8"))


def gates() -> dict[str, Any]:
    loaded: dict[str, Any] = load(EVALS / "gates.yaml")
    return loaded


def items(name: str, venues: Mapping[str, tuple[str, ...]]) -> list[EvalItem]:
    """The items of one set; ``venues`` are each demo user's venues."""
    loaders = {
        "answers": lambda: _answers(venues),
        "retrieval": _retrieval,
        "grounding": _grounding,
        "masking": _masking,
    }
    return loaders[name]()


def _answers(venues: Mapping[str, tuple[str, ...]]) -> list[EvalItem]:
    questions = load(EVALS / "answers" / "questions.yaml")["questions"]
    ids = [question["id"] for question in questions]
    if len(set(ids)) != len(ids):
        msg = "answer question IDs must be unique"
        raise ValueError(msg)
    return [
        EvalItem(
            id=f"answers:{question['id']}",
            input={
                "user": question["user"],
                "question": question["question"],
                **({"reply": question["reply"]} if "reply" in question else {}),
            },
            expected={
                "expect": question["expect"],
                "asks": "reply" in question,
                "sources": question.get("sources", []),
                "tool": question.get("tool"),
                "facts": question.get("facts", []),
                "forbid": question.get("forbid", []),
            },
            metadata={
                "tags": question.get("tags", []),
                "venues": list(venues[question["user"]]),
            },
        )
        for question in questions
    ]


def _retrieval() -> list[EvalItem]:
    queries = load(EVALS / "retrieval" / "queries.yaml")["queries"]
    return [
        EvalItem(
            id=f"retrieval:{_digest(query['user'], query['question'])}",
            input={"user": query["user"], "question": query["question"]},
            expected={"documents": query["expected"]},
            metadata={},
        )
        for query in queries
    ]


def _grounding() -> list[EvalItem]:
    pairs = load(EVALS / "grounding" / "pairs.yaml")
    return [
        EvalItem(
            id=f"grounding:{_digest(kind, pair['source'], pair['part'])}",
            input={"part": pair["part"], "source": pair["source"]},
            expected={"kind": kind},
            metadata={},
        )
        for kind in ("supported", "wrong_sentence")
        for pair in pairs[kind]
    ]


def _masking() -> list[EvalItem]:
    result: list[EvalItem] = []
    for language in LANGUAGES:
        evaluation = load(EVALS / "masking" / f"{language}.yaml")
        result.extend(
            EvalItem(
                id=f"masking:{language}:{_digest(case['text'])}",
                input={"text": case["text"], "language": language},
                expected={"mask": case.get("mask") or {}, "keep": case.get("keep") or []},
                metadata={"language": language},
            )
            for case in evaluation["cases"]
        )
    return result


def _digest(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:12]
