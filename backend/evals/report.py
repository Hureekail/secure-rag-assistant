"""The run's report: JSON for tools, Markdown for people and the GitHub job summary."""

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from evals.runner import SetResult
from evals.scoring import Score


def as_json(results: Sequence[SetResult], *, langfuse: bool) -> dict[str, Any]:
    return {
        "langfuse": langfuse,
        "passed": all(result.passed for result in results),
        "sets": [
            {
                "name": result.name,
                "run_name": result.run_name,
                "seconds": result.seconds,
                "models": dict(result.models),
                "passed": result.passed,
                "gates": [
                    {
                        "name": gate.name,
                        "value": gate.value,
                        "limit": gate.limit,
                        "kind": gate.kind,
                        "counted": gate.counted,
                        "evaluated": gate.evaluated,
                        "passed": gate.passed,
                    }
                    for gate in result.gates
                ],
                "items": [
                    {
                        "id": item.id,
                        "expected": dict(item.expected),
                        "output": dict(item.output),
                        "scores": [
                            {"name": s.name, "value": s.value, "comment": s.comment}
                            for s in item.scores
                        ],
                    }
                    for item in result.items
                ],
            }
            for result in results
        ],
    }


def as_markdown(results: Sequence[SetResult], *, langfuse: bool) -> str:
    lines = ["## Evaluation", ""]
    where = "sent to Langfuse" if langfuse else "local only (no Langfuse keys)"
    lines.append(f"Results {where}. Every score comes from code, not from a model.")
    for result in results:
        mark = "passed" if result.passed else "**failed**"
        lines += ["", f"### {result.name}: {mark}", ""]
        if result.models:
            used = ", ".join(f"{key} `{value}`" for key, value in result.models.items())
            lines += [f"{len(result.items)} items in {result.seconds} s; {used}.", ""]
        else:
            lines += [f"{len(result.items)} items in {result.seconds} s.", ""]
        lines += ["| Gate | Value | Limit | Items | |", "| --- | ---: | ---: | ---: | --- |"]
        for gate in result.gates:
            sign = ">=" if gate.kind == "min" else "<="
            status = ("pass" if gate.passed else "FAIL") if gate.evaluated else "no items"
            lines.append(
                f"| {gate.name} | {_number(gate.value)} | {sign} {_number(gate.limit)} "
                f"| {gate.counted} | {status} |"
            )
        failed = [
            (item.id, score) for item in result.items for score in item.scores if _failed(score)
        ]
        if failed:
            lines += ["", "<details><summary>Items with a failed score</summary>", ""]
            lines += [
                f"- `{item_id}` {score.name}" + (f": {score.comment}" if score.comment else "")
                for item_id, score in failed
            ]
            lines += ["", "</details>"]
    return "\n".join(lines) + "\n"


def write(results: Sequence[SetResult], directory: Path, *, langfuse: bool) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    report = directory / "latest.json"
    report.write_text(
        json.dumps(as_json(results, langfuse=langfuse), ensure_ascii=False, indent=2) + "\n",
        "utf-8",
    )
    (directory / "latest.md").write_text(as_markdown(results, langfuse=langfuse), "utf-8")
    return report


def _failed(score: Score) -> bool:
    if score.name == "facts":
        return score.value != 1
    if score.name in ("missed", "restricted_values_sent", "restricted_values_shown"):
        return bool(score.value)
    return score.value is False


def _number(value: float) -> str:
    return f"{value:.0f}" if float(value).is_integer() else f"{value:.3f}"
