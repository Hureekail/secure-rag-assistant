"""The model interface of the workflow, whatever the provider (ADR-0004, ADR-0016).

Two purposes use two models: a small one picks at most one lookup tool, a larger one writes the
answer and never gets tools. Everything a model returns is untrusted (design section 3): a tool
request is only a suggestion that the code check decides on, and an answer passes the output
check before anyone sees it.
"""

from collections.abc import Mapping, Sequence
from dataclasses import field
from typing import Any, Literal, Protocol, get_args

from pydantic.dataclasses import dataclass

Purpose = Literal["tool_choice", "answer"]
Role = Literal["system", "user", "assistant", "tool"]
PURPOSES: tuple[Purpose, ...] = get_args(Purpose)


@dataclass(frozen=True, slots=True)
class ToolCall:
    id: str
    name: str
    arguments: str  # JSON text exactly as the model wrote it; the code check parses it
    # Opaque provider data that must go back with the call when the conversation is replayed:
    # Gemini 3 refuses a replayed call without its thought signature (400).
    replay: Mapping[str, Any] | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class Message:
    role: Role
    content: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_id: str | None = None  # for role "tool": the call this message answers


@dataclass(frozen=True, slots=True)
class Completion:
    text: str
    tool_calls: tuple[ToolCall, ...]
    model: str
    input_tokens: int
    output_tokens: int
    truncated: bool = False  # the model stopped at its output token limit


class ModelUnavailableError(RuntimeError):
    """The provider gave no usable answer: network error, timeout, refusal or server error."""


class ModelBusyError(ModelUnavailableError):
    """The provider kept refusing because of its rate limit."""


class ChatModel(Protocol):
    @property
    def provider(self) -> str:
        """Short provider name for logs and stored messages, e.g. ``simulated``."""
        ...

    def model_id(self, purpose: Purpose) -> str: ...

    async def complete(
        self,
        purpose: Purpose,
        messages: Sequence[Message],
        *,
        tools: Sequence[Mapping[str, Any]] = (),
    ) -> Completion:
        """One completion. ``tools`` are allowed for ``tool_choice`` only."""
        ...


def check_tools_allowed(purpose: Purpose, tools: Sequence[Mapping[str, Any]]) -> None:
    """The answer-writing model has no tools at all (design section 6, step 3)."""
    if purpose == "answer" and tools:
        msg = "the answer model gets no tools"
        raise ValueError(msg)
