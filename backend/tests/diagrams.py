"""The graphs as docs/architecture.md shows them: ``python -m tests.diagrams`` redraws them."""

import re
from pathlib import Path
from typing import Any, Final

from langgraph.graph.state import CompiledStateGraph

from exhibition_assistant.ingestion.graph import build_sync_graph
from exhibition_assistant.workflow.graph.build import build_question_graph
from exhibition_assistant.workflow.graph.context import Limits

ARCHITECTURE: Final = Path(__file__).resolve().parents[2] / "docs" / "architecture.md"
_DIAGRAM: Final = re.compile(r"```mermaid\ngraph TD;.*?```", re.DOTALL)


def documented(graph: CompiledStateGraph[Any, Any, Any, Any]) -> str:
    """LangGraph's own drawing of ``graph``, as a Markdown block."""
    drawing = graph.get_graph(xray=1).draw_mermaid().split("---\n")[-1]
    body = "\n".join(line.rstrip() for line in drawing.strip().splitlines())
    return f"```mermaid\n{body}\n```"


def main() -> None:
    """Redraw the diagrams in the order the document shows them."""
    graphs = iter((build_sync_graph(), build_question_graph(Limits())))
    text = ARCHITECTURE.read_text("utf-8")
    ARCHITECTURE.write_text(_DIAGRAM.sub(lambda _: documented(next(graphs)), text), "utf-8")


if __name__ == "__main__":
    main()
