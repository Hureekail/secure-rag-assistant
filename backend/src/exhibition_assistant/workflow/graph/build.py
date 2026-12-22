"""The question's graph: its nodes, its edges and their limits.

clean, then search and choose_lookup side by side, then gather, answer, check and store. With no
source at all, gather goes straight to store.
"""

import hashlib
import json
from typing import Any, Final

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import RetryPolicy
from psycopg import OperationalError
from pydantic import TypeAdapter

from exhibition_assistant.workflow.graph import nodes
from exhibition_assistant.workflow.graph.context import Limits, QuestionContext
from exhibition_assistant.workflow.graph.lookup import build_lookup_graph
from exhibition_assistant.workflow.graph.state import LookupState, QuestionState

QuestionGraph = CompiledStateGraph[QuestionState, QuestionContext, QuestionState, QuestionState]


# One more try after a lost database connection. Model steps get none: the model adapter retries
# by itself and keeps to the provider's waiting time (ADR-0030).
_RECONNECT: Final = RetryPolicy(max_attempts=2, retry_on=OperationalError)


def build_question_graph(
    limits: Limits, checkpointer: BaseCheckpointSaver[Any] | None = None
) -> QuestionGraph:
    graph = StateGraph(QuestionState, context_schema=QuestionContext)
    graph.add_node("clean", nodes.clean)
    graph.add_node(
        "search",
        nodes.search,
        retry_policy=_RECONNECT,
        timeout=limits.database_seconds,
    )
    graph.add_node("choose_lookup", build_lookup_graph())
    graph.add_node("gather", nodes.gather)
    graph.add_node("answer", nodes.answer)
    graph.add_node("check", nodes.check)
    graph.add_node("store", nodes.store, retry_policy=_RECONNECT, timeout=limits.database_seconds)
    graph.add_edge(START, "clean")
    graph.add_edge("clean", "search")
    graph.add_edge("clean", "choose_lookup")
    graph.add_edge(["search", "choose_lookup"], "gather")
    graph.add_edge("answer", "check")
    graph.add_edge("check", "store")
    graph.add_edge("store", END)
    return graph.compile(checkpointer, name="question")


def graph_version(graph: QuestionGraph, prompt_version: str) -> str:
    """Names the graph's shape, its state and its prompts: a question saved under another
    version cannot continue."""
    parts = [
        graph.get_graph(xray=1).draw_mermaid(),
        *(TypeAdapter(state).json_schema() for state in (QuestionState, LookupState)),
        prompt_version,
    ]
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:16]


def recursion_limit(limits: Limits) -> int:
    """A backstop above the longest path, a lookup refused every time."""
    return 10 + 2 * (1 + limits.tool_retries)
