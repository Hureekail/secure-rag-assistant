"""What the graph's nodes hand to each other.

State is saved after every step (``checkpoints``), so it holds masked text and sealed values
only. The raw question, the access token and opened values stay in the runtime context
(``context``).

Two rules keep a saved state readable and safe: every text sits inside a record, because a
checkpointer stores top-level strings unencrypted; and records are Pydantic dataclasses, which
restore tuples and nested records from the lists and dicts a checkpoint gives back.
"""

from datetime import datetime
from operator import add
from typing import Annotated, Final, TypedDict
from uuid import UUID

from pydantic.dataclasses import dataclass

from exhibition_assistant.llm.calls import ModelCall
from exhibition_assistant.llm.model import Completion, Message, ToolCall
from exhibition_assistant.privacy.placeholders import SealedPlaceholder
from exhibition_assistant.retrieval.search import Passage, PassageSentence
from exhibition_assistant.tools.registry import RecordKind
from exhibition_assistant.tools.runner import RecordSource
from exhibition_assistant.workflow.metrics import Step
from exhibition_assistant.workflow.output_check import AnswerPart
from exhibition_assistant.workflow.sources import LookupSource
from exhibition_assistant.workflow.store import Outcome, StoredMessage


@dataclass(frozen=True, slots=True)
class Run:
    """One question being answered; the message it ends with has the same ID."""

    id: UUID
    chat_id: UUID
    graph_version: str
    asked_at: datetime


@dataclass(frozen=True, slots=True)
class Measured:
    """What one step cost, so a question that continues later still counts it."""

    step: Step
    ms: float
    ended_ms: float  # on the question's own clock, which stands still while it is stopped
    calls: tuple[ModelCall, ...] = ()


@dataclass(frozen=True, slots=True)
class CleanQuestion:
    masked: str
    new: tuple[SealedPlaceholder, ...] = ()  # placeholders the chat did not have yet


@dataclass(frozen=True, slots=True)
class Exchange:
    """An earlier question of the chat and its answer, both masked."""

    question: str
    answer: str | None


@dataclass(frozen=True, slots=True)
class LookupResult:
    source: LookupSource | None = None
    requests: int = 0
    rejections: int = 0
    last_tool: str | None = None
    last_outcome: str | None = None
    missing: RecordKind | None = None  # the user is asked for its ID
    measured: tuple[Measured, ...] = ()


@dataclass(frozen=True, slots=True)
class Verdict:
    outcome: Outcome
    answer: str | None = None
    reason: str | None = None
    cited: tuple[str, ...] = ()
    parts: tuple[AnswerPart, ...] = ()
    support: float | None = None  # the lowest support score of the parts, if scored
    weak_support: bool = False

    def sources(self) -> tuple[str, ...]:
        """The cited sources, S1 for S1.2, in order of first citation."""
        return tuple(dict.fromkeys(cited.split(".", 1)[0] for cited in self.cited))


class QuestionState(TypedDict, total=False):
    run: Run
    question: CleanQuestion
    history: list[Exchange]
    passages: list[Passage]
    lookup: LookupResult
    reply: Completion
    verdict: Verdict
    message: StoredMessage
    measured: Annotated[list[Measured], add]


class LookupInput(TypedDict):
    question: CleanQuestion
    history: list[Exchange]


class LookupOutput(TypedDict):
    question: CleanQuestion  # with the ID the user was asked for
    lookup: LookupResult


class LookupState(TypedDict, total=False):
    question: CleanQuestion
    history: list[Exchange]
    requested: Message  # the tool request to check next
    refused: Annotated[list[Message], add]  # refused requests and why, for the next try
    lookup: LookupResult


# Every record a checkpoint may hold; anything else is refused when it is read back.
RECORDS: Final = (
    Run,
    Measured,
    ModelCall,
    CleanQuestion,
    SealedPlaceholder,
    Exchange,
    Passage,
    PassageSentence,
    LookupResult,
    LookupSource,
    RecordSource,
    Completion,
    ToolCall,
    Message,
    Verdict,
    AnswerPart,
    StoredMessage,
)
