"""Earlier exchanges as both models see them."""

from collections.abc import Sequence

from exhibition_assistant.llm.model import Message
from exhibition_assistant.llm.prompting import NO_ANSWER
from exhibition_assistant.workflow.graph.state import Exchange
from exhibition_assistant.workflow.output_check import strip_citations


def history_messages(history: Sequence[Exchange]) -> list[Message]:
    """Masked; a refused or blocked answer is never shown to a model again."""
    messages = []
    for exchange in history:
        answer = strip_citations(exchange.answer) if exchange.answer else NO_ANSWER
        messages += [Message("user", exchange.question), Message("assistant", answer)]
    return messages
