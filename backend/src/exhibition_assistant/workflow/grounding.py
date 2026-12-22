"""Grounding: each part of an answer says only what the sentences it cites say (ADR-0021).

Answers may be in another language than their sources, so words cannot be matched. What can be
matched in any language is checked in code, and a failure blocks the answer:

- numbers: every number in a part appears in its cited sentences ("1,5" and "1.5" match, and so
  do "1 000" and "1000"; a date "12.03.2026" needs 12, 3 and 2026);
- placeholders: every tag such as ``[PERSON_1]`` in a part appears in its cited sentences, and so
  does any other text in square brackets: a model may make up a tag where a value belongs;
- quotes: words in quotation marks, three or more of them, appear in the cited sentences as
  they are (case, spaces and quote characters aside).

The question counts as evidence too: an answer may repeat the number or name the user asked
about. Lookups (T1) are evidence as their JSON text.

Meaning is scored, not checked: the cosine similarity between a part and its cited sentences,
both embedded with the local multilingual model, works across languages but cannot tell "must"
from "must not". The lowest score of an answer goes to the metrics, and an answer below the
threshold counts as weakly supported; it is shown all the same.
"""

import re
import unicodedata
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Final, Protocol

from exhibition_assistant.embedding import Embedder
from exhibition_assistant.privacy.placeholders import TAG
from exhibition_assistant.workflow.output_check import AnswerPart

MIN_QUOTED_WORDS: Final = 3

_BRACKETED: Final = re.compile(r"\[[^\[\]\n]*\]")

# Digit groups joined by thousands separators (a space, a narrow space, an apostrophe) or by
# decimal points and commas: "1 000", "1,5", "1.234,5", "12.03.2026".
_NUMBER: Final = re.compile(r"[0-9]+(?:(?:[   '’][0-9]{3}(?![0-9]))|(?:[.,][0-9]+))*")  # noqa: RUF001
_SEPARATOR: Final = re.compile(r"[   '’.,]")  # noqa: RUF001
# "1. " or "2) " opening a line of a numbered list.
_LIST_NUMBER: Final = re.compile(r"^\s*[0-9]{1,2}[.)]\s+", re.MULTILINE)
_QUOTE: Final = re.compile(r"„([^“”\n]+)[“”]|“([^”\n]+)”|«([^»\n]+)»|»([^«\n]+)«|\"([^\"\n]+)\"")
_APOSTROPHES: Final = str.maketrans({"’": "'", "ʼ": "'", "‘": "'", "–": "-", "—": "-"})  # noqa: RUF001
_SPACES: Final = re.compile(r"\s+")
_EDGE_PUNCTUATION: Final = " .,;:!?…'\"-"


class SupportScorer(Protocol):
    """Scores how well each part's text is supported by its cited sentences."""

    @property
    def threshold(self) -> float: ...

    def scores(self, pairs: Sequence[tuple[str, str]]) -> list[float]:
        """Cosine similarity for each (part, cited sentences) pair, from -1 to 1."""
        ...


class EmbeddingSupport:
    """Support scores from the local multilingual embedding model, the same one search uses.

    Both sides are embedded as queries: E5 models use the "query: " prefix on both sides when
    two texts are compared with each other rather than a question with a document.
    """

    def __init__(self, embedder: Embedder, threshold: float) -> None:
        self._embedder = embedder
        self._threshold = threshold

    @property
    def threshold(self) -> float:
        return self._threshold

    def scores(self, pairs: Sequence[tuple[str, str]]) -> list[float]:
        if not pairs:
            return []
        texts = list(dict.fromkeys(_for_scoring(text) for pair in pairs for text in pair))
        vectors = self._embedder.embed_queries(texts)
        index = {text: vectors[position] for position, text in enumerate(texts)}
        return [
            float(index[_for_scoring(part)] @ index[_for_scoring(cited)]) for part, cited in pairs
        ]


def check_grounding(
    parts: Sequence[AnswerPart], evidence: Mapping[str, str], question: str = ""
) -> str | None:
    """The reason the first part that says more than its sources fails, or None."""
    for part in parts:
        cited = "\n".join(evidence[source_id] for source_id in part.cited if source_id in evidence)
        allowed = f"{cited}\n{question}"
        if not _placeholders_found(part.text, allowed):
            return "placeholder_not_in_source"
        if not _numbers_found(part.text, allowed):
            return "number_not_in_source"
        if not _quotes_found(part.text, allowed):
            return "misquoted"
    return None


def support_pairs(
    parts: Sequence[AnswerPart], sentences: Mapping[str, str]
) -> list[tuple[str, str]]:
    """(part, its cited sentences) for each part that cites document sentences."""
    pairs = []
    for part in parts:
        cited = [sentences[source_id] for source_id in part.cited if source_id in sentences]
        if cited and part.text.strip():
            pairs.append((part.text, " ".join(cited)))
    return pairs


# ---- numbers ----


def number_values(text: str) -> set[Decimal]:
    """Every value any number in the text may stand for."""
    values: set[Decimal] = set()
    for token in _NUMBER.findall(TAG.sub(" ", text)):
        for reading in _readings(token):
            values.update(reading)
    return values


def _numbers_found(part: str, evidence: str) -> bool:
    text = _LIST_NUMBER.sub("", TAG.sub(" ", part))
    tokens = _NUMBER.findall(text)
    if not tokens:
        return True
    available = number_values(evidence)
    return all(any(set(reading) <= available for reading in _readings(token)) for token in tokens)


def _readings(token: str) -> list[tuple[Decimal, ...]]:
    """What a number may mean: each group alone (dates, times), a decimal, a whole number."""
    groups = _SEPARATOR.split(token)
    readings = [tuple(Decimal(group) for group in groups)]
    if len(groups) == 1:
        return readings
    separators = _SEPARATOR.findall(token)
    *earlier, last = separators
    middle_are_thousands = all(len(group) == 3 for group in groups[1:-1])  # noqa: PLR2004
    if last in ".," and middle_are_thousands and all(sep != last for sep in earlier):
        readings.append((Decimal("".join(groups[:-1]) + "." + groups[-1]),))
    if len(set(separators)) == 1 and all(len(group) == 3 for group in groups[1:]):  # noqa: PLR2004
        readings.append((Decimal("".join(groups)),))
    return readings


# ---- placeholders and quotes ----


def _placeholders_found(part: str, evidence: str) -> bool:
    return all(tag in evidence for tag in _BRACKETED.findall(part))


def _quotes_found(part: str, evidence: str) -> bool:
    normal_evidence = _normal(evidence)
    for match in _QUOTE.finditer(part):
        quoted = next(group for group in match.groups() if group is not None)
        if len(quoted.split()) < MIN_QUOTED_WORDS:
            continue
        if _normal(quoted) not in normal_evidence:
            return False
    return True


def _normal(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold().translate(_APOSTROPHES)
    return _SPACES.sub(" ", text).strip(_EDGE_PUNCTUATION)


def _for_scoring(text: str) -> str:
    """A list item without its marker; the model sees what a reader sees."""
    return _SPACES.sub(" ", text.lstrip("-•* ").strip())
