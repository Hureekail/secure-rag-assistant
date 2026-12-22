"""Versioned prompts and the layout of the request the answer model reads.

Prompts are files in ``llm/prompts/<version>/``: ``tool_choice.md`` and ``answer.md``.
The version is stored with every answer and switches back through config (design section 8).

The answer request puts each source in a ``<source>`` block with an ID the answer cites: S1, S2
and so on for document passages, T1 for the lookup. From v3 a passage is cut into numbered
sentences, one per line, and answers cite those: S1.1, S1.2 (ADR-0021). Text inside a block
cannot close it or open another one: the markers are neutralised in source text and questions.
"""

import html
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from importlib import resources
from typing import Final, Literal

PROMPT_VERSIONS: Final = ("v1", "v2", "v3", "v4", "v5")
# Prompt versions whose answers cite numbered sentences instead of whole passages (ADR-0021).
SENTENCE_CITATION_VERSIONS: Final = frozenset({"v3", "v4", "v5"})
# Prompt versions that tell the small model when to ask the user for a missing ID (ADR-0030).
ID_REQUEST_VERSIONS: Final = frozenset({"v5"})
# The whole reply of the answer model when the sources do not answer the question.
NO_ANSWER: Final = "NO_ANSWER"

SourceKind = Literal["document", "lookup"]

_MARKER = re.compile(r"<(/?)(sources?|question)\b", re.IGNORECASE)
_SOURCE = re.compile(
    r'<source id="(?P<id>[ST]\d{1,2})" kind="(?P<kind>document|lookup)"(?P<attributes>[^>]*)>\n'
    r"(?P<body>.*?)\n</source>",
    re.DOTALL,
)
_ATTRIBUTE = re.compile(r'(\w+)="([^"]*)"')
_QUESTION = re.compile(r"<question>\n(?P<question>.*?)\n</question>", re.DOTALL)


@dataclass(frozen=True, slots=True)
class Prompts:
    version: str
    tool_choice: str
    answer: str
    # Repeated after the question, where small models follow it best (from v2); empty: none.
    answer_reminder: str = ""
    # Answers cite numbered sentences, S1.2, rather than passages, S1 (from v3).
    sentence_citations: bool = False
    # The small model may ask the user for a missing record ID (from v5).
    id_requests: bool = False


@dataclass(frozen=True, slots=True)
class PromptSource:
    id: str
    kind: SourceKind
    body: str
    attributes: Mapping[str, str] = field(default_factory=dict)


def load_prompts(version: str) -> Prompts:
    if version not in PROMPT_VERSIONS:
        msg = f"unknown prompt version {version!r}; known: {PROMPT_VERSIONS}"
        raise ValueError(msg)
    folder = resources.files("exhibition_assistant.llm").joinpath("prompts", version)
    reminder = folder.joinpath("answer_reminder.md")
    return Prompts(
        version=version,
        tool_choice=folder.joinpath("tool_choice.md").read_text(encoding="utf-8").strip(),
        answer=folder.joinpath("answer.md").read_text(encoding="utf-8").strip(),
        answer_reminder=(
            reminder.read_text(encoding="utf-8").strip() if reminder.is_file() else ""
        ),
        sentence_citations=version in SENTENCE_CITATION_VERSIONS,
        id_requests=version in ID_REQUEST_VERSIONS,
    )


def neutralise(text: str) -> str:
    """Text that cannot open or close a source or question block."""
    return _MARKER.sub(lambda match: f"<{match.group(1)} {match.group(2)}", text)


def render_answer_request(
    sources: Sequence[PromptSource], question: str, reminder: str = ""
) -> str:
    blocks = []
    for source in sources:
        attributes = "".join(
            f' {name}="{html.escape(value, quote=True)}"'
            for name, value in source.attributes.items()
        )
        blocks.append(
            f'<source id="{source.id}" kind="{source.kind}"{attributes}>\n'
            f"{neutralise(source.body)}\n</source>"
        )
    listed = "\n".join(blocks) if blocks else "(none)"
    request = f"<sources>\n{listed}\n</sources>\n\n<question>\n{neutralise(question)}\n</question>"
    return f"{request}\n\n{reminder}" if reminder else request


def parse_answer_request(text: str) -> tuple[list[PromptSource], str]:
    """The sources and question of an answer request; used by the simulated models."""
    sources = [
        PromptSource(
            id=match["id"],
            kind="document" if match["kind"] == "document" else "lookup",
            body=match["body"],
            attributes={
                name: html.unescape(value)
                for name, value in _ATTRIBUTE.findall(match["attributes"])
            },
        )
        for match in _SOURCE.finditer(text)
    ]
    question = _QUESTION.search(text)
    return sources, question["question"] if question else ""
