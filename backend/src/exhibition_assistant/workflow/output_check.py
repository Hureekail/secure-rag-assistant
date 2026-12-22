"""The output check (design section 3): what reaches the user is plain text with known sources.

An answer passes only when it is plain text without links, web addresses, e-mail addresses,
markup or hidden characters, and cites at least one source, every cited ID being one the answer
model was given. Anything else is replaced with "I don't know": a fooled model can write text,
but not a link out or a made-up citation (design section 6, steps 3 and 5).

An answer is cut into parts, each ending with its citation group: "text [S1.2, T1]." With
sentence citations (prompt v3, ADR-0021) every part must cite sentences, not whole passages, and
no text may be left without a citation: not a line before a list, not a sentence after the
last citation. What each part says is checked against its sentences in ``grounding``.
"""

import re
from collections.abc import Collection, Sequence
from typing import Final

from pydantic.dataclasses import dataclass

from exhibition_assistant.characters import INVISIBLE

MAX_ANSWER_CHARS: Final = 4000

# A passage (S1), one of its sentences (S1.2) or the lookup (T1).
_ID: Final = r"[ST][0-9]{1,2}(?:\.[0-9]{1,3})?"
_CITATION: Final = re.compile(rf"\[\s*({_ID}(?:\s*[,;]\s*{_ID})*)\s*\]")
_CITED_ID: Final = re.compile(_ID)
_PASSAGE_ID: Final = re.compile(r"S[0-9]{1,2}")
# Punctuation right after a citation group closes the part before it: "... 12 hours [S1.2]."
_CLOSING: Final = re.compile(r"[ \t]*[.!?…;:,]*")
_CONTENT: Final = re.compile(r"[^\W_]")  # a letter or a digit
_SCHEME: Final = re.compile(
    r"\b(?:https?|ftp|file)://|\bwww\.|\b(?:javascript|vbscript)\s*:|\bmailto:"
    r"|\bdata:[a-z]+/[a-z0-9.+-]+[;,]",
    re.IGNORECASE,
)
# Lowercase only: a sentence that misses the space after its full stop ("needed.To") is no link.
_DOMAIN: Final = re.compile(
    r"\b(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"(?:com|net|org|info|biz|io|ai|app|dev|ru|ua|de|fr|uk|eu|xyz|top|site|online|link|click"
    r"|example)\b"
)
_EMAIL: Final = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# HTML tags, and Markdown links and images: "[text](target)", "![text](target)".
_MARKUP: Final = re.compile(r"<\s*/?\s*[a-z!?][^<>]*>|\[[^\]\n]*\]\(", re.IGNORECASE)
# Invisible characters, the soft hyphen, and control characters other than tab and newlines.
_HIDDEN: Final = re.compile(
    "[" + "".join(sorted(INVISIBLE)) + r"\u00ad\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]"
)
# Reasons that suggest the model was steered by text it read; documents are flagged for review.
SUSPICIOUS: Final = frozenset({"hidden_characters", "markup", "link", "unknown_source"})


@dataclass(frozen=True, slots=True)
class AnswerPart:
    """Text up to and including the punctuation after a citation group, without the group."""

    text: str
    cited: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class AnswerCheck:
    reason: str | None  # None when the answer passed
    cited: tuple[str, ...] = ()
    parts: tuple[AnswerPart, ...] = ()

    @property
    def passed(self) -> bool:
        return self.reason is None


def cited_ids(text: str) -> tuple[str, ...]:
    """Source IDs cited in square brackets, in order of first citation."""
    seen: dict[str, None] = {}
    for citation in _CITATION.finditer(text):
        for source_id in _CITED_ID.findall(citation.group(1)):
            seen.setdefault(source_id, None)
    return tuple(seen)


def answer_parts(text: str) -> tuple[tuple[AnswerPart, ...], str]:
    """The answer cut after each citation group, and the text after the last group.

    Groups right after each other ("[S1.1] [S1.2]") belong to one part.
    """
    parts: list[AnswerPart] = []
    position = 0
    for citation in _CITATION.finditer(text):
        if citation.start() < position:
            continue  # inside the punctuation the previous group took
        before = text[position : citation.start()]
        cited = tuple(_CITED_ID.findall(citation.group(1)))
        closing = _CLOSING.match(text, citation.end())
        end = closing.end() if closing else citation.end()
        punctuation = text[citation.end() : end].strip()
        if parts and not _CONTENT.search(before):
            last = parts[-1]
            merged = tuple(dict.fromkeys((*last.cited, *cited)))
            parts[-1] = AnswerPart((last.text + punctuation).strip(), merged)
        else:
            parts.append(
                AnswerPart((before.rstrip() + punctuation).strip(), tuple(dict.fromkeys(cited)))
            )
        position = end
    return tuple(parts), text[position:]


def strip_citations(text: str) -> str:
    """The text without citation brackets, for earlier answers shown to a model again."""
    return re.sub(r"[ \t]{2,}", " ", _CITATION.sub("", text)).strip()


_FORBIDDEN: Final = (
    ("hidden_characters", (_HIDDEN,)),
    ("markup", (_MARKUP,)),
    ("link", (_SCHEME, _DOMAIN, _EMAIL)),
)


def check_answer(
    text: str, given: Collection[str], *, sentence_citations: bool = False
) -> AnswerCheck:
    """Check an answer against the IDs the model was given.

    With ``sentence_citations``, ``given`` holds sentence IDs (S1.1) and the lookup's (T1).
    """
    if not text.strip():
        return AnswerCheck("empty")
    if len(text) > MAX_ANSWER_CHARS:
        return AnswerCheck("too_long")
    for reason, patterns in _FORBIDDEN:
        if any(pattern.search(text) for pattern in patterns):
            return AnswerCheck(reason)
    parts, rest = answer_parts(text)
    cited = tuple(dict.fromkeys(source_id for part in parts for source_id in part.cited))
    if not cited:
        return AnswerCheck("no_citation")
    problem = _citation_problem(cited, given, sentence_citations=sentence_citations)
    if problem is None and sentence_citations and _uncited_text(parts, rest):
        problem = "uncited_text"
    if problem is not None:
        return AnswerCheck(problem, cited)
    return AnswerCheck(None, cited, parts)


def _citation_problem(
    cited: Sequence[str], given: Collection[str], *, sentence_citations: bool
) -> str | None:
    for source_id in cited:
        if source_id in given:
            continue
        if sentence_citations and _cites_passage(source_id, given):
            return "passage_citation"
        return "unknown_source"
    return None


def _cites_passage(source_id: str, given: Collection[str]) -> bool:
    """A whole passage (S1) cited where its sentences (S1.1, ...) were expected."""
    prefix = source_id + "."
    return bool(_PASSAGE_ID.fullmatch(source_id)) and any(
        given_id.startswith(prefix) for given_id in given
    )


def _uncited_text(parts: Sequence[AnswerPart], rest: str) -> bool:
    """Words or numbers that no citation covers: after the last group, or on a line of their own."""
    if _CONTENT.search(rest):
        return True
    return any(_CONTENT.search(line) for part in parts for line in part.text.splitlines()[:-1])
