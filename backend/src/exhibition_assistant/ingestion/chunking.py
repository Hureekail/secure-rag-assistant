"""Topic chunking of masked text (ADR-0010, step 4).

Headings make sections. A section longer than the chunk limit is cut where the meaning shifts
most between neighbouring sentences (the largest cosine distance between their embeddings), and
each part is cut again until every part fits. A section shorter than the minimum is merged with
its neighbour under the same parent heading. Each chunk keeps its heading path and page range,
so an answer can cite "section 6, page 1".

Each chunk also records where its pieces start and on which page each one is (ADR-0021): an
answer cites single sentences, list items or table rows, and the server shows the exact piece
it cited, with its own page.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Final

import numpy as np

from exhibition_assistant.embedding import Embedder
from exhibition_assistant.ingestion.extract import BlockKind

CHUNKER_VERSION: Final = 2  # 2: sentence offsets and pages (ADR-0021)
MAX_TOKENS: Final = 320  # leaves room for the title and headings in the model's 512 tokens
MIN_TOKENS: Final = 24
# A paragraph break counts a little extra when choosing where to cut.
BLOCK_BOUNDARY_BONUS: Final = 0.05

_SENTENCE_END = re.compile(r"(?<=[.!?…])\s+(?=[\"'«„“(]?[^\W\d_]|\d)")
_ABBREVIATIONS: Final = frozenset(
    {
        "dr", "prof", "mr", "mrs", "ms", "mx", "st", "no", "nr", "ca", "approx", "e.g", "i.e",
        "z.b", "bzw", "usw", "vgl", "abb", "tel", "mme", "mlle", "env", "cf", "p", "s",
        "т", "тел", "р", "ст", "див", "напр",  # noqa: RUF001 - Ukrainian abbreviations
    }
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class Unit:
    """A masked block of text: the chunker's input."""

    kind: BlockKind
    text: str
    page: int
    level: int = 0
    flags: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class Chunk:
    ordinal: int
    heading_path: tuple[str, ...]
    page_start: int
    page_end: int
    text: str
    flags: frozenset[str]
    # Where each piece (sentence, list item or table row) starts in ``text``, and its page.
    sentence_starts: tuple[int, ...] = ()
    sentence_pages: tuple[int, ...] = ()

    def sentences(self) -> list[tuple[str, int]]:
        """The chunk's pieces with their pages; the whole text when no offsets were kept."""
        return pieces_of(self.text, self.sentence_starts, self.sentence_pages, self.page_start)


@dataclass(frozen=True, slots=True)
class _Piece:
    """A sentence, list item or table row, and how it joins the piece before it."""

    text: str
    page: int
    tokens: int
    new_block: bool
    flags: frozenset[str]


@dataclass(slots=True)
class _Section:
    path: tuple[str, ...]
    pieces: list[_Piece] = field(default_factory=list)
    flags: frozenset[str] = frozenset()

    @property
    def tokens(self) -> int:
        return sum(piece.tokens for piece in self.pieces)


class TopicChunker:
    def __init__(
        self, embedder: Embedder, *, max_tokens: int = MAX_TOKENS, min_tokens: int = MIN_TOKENS
    ) -> None:
        if not 0 < min_tokens < max_tokens:
            msg = "need 0 < min_tokens < max_tokens"
            raise ValueError(msg)
        self._embedder = embedder
        self._max = max_tokens
        self._min = min_tokens

    def identity(self) -> dict[str, str]:
        """What the chunks depend on; part of the index version."""
        return {
            "version": str(CHUNKER_VERSION),
            "max_tokens": str(self._max),
            "min_tokens": str(self._min),
        }

    def chunk(self, units: Sequence[Unit]) -> list[Chunk]:
        parts: list[_Section] = []
        for section in self._sections(units):
            parts.extend(self._split(section))
        chunks = []
        for ordinal, part in enumerate(self._merge_small(parts)):
            text, starts = _text(part.pieces)
            chunks.append(
                Chunk(
                    ordinal=ordinal,
                    heading_path=part.path,
                    page_start=min(piece.page for piece in part.pieces),
                    page_end=max(piece.page for piece in part.pieces),
                    text=text,
                    flags=part.flags.union(*(piece.flags for piece in part.pieces)),
                    sentence_starts=starts,
                    sentence_pages=tuple(piece.page for piece in part.pieces),
                )
            )
        return chunks

    def _sections(self, units: Sequence[Unit]) -> list[_Section]:
        headings: list[str] = []
        sections = [_Section(path=())]
        for unit in units:
            if unit.kind == "title":
                continue  # the document title travels with every chunk instead
            if unit.kind == "heading":
                level = max(1, unit.level)
                headings = [*headings[: level - 1], unit.text]
                sections.append(_Section(path=tuple(headings), flags=unit.flags))
                continue
            prefix = "- " if unit.kind == "item" else ""
            for index, sentence in enumerate(split_sentences(unit.text)):
                text = prefix + sentence if index == 0 else sentence
                sections[-1].pieces.append(
                    _Piece(
                        text=text,
                        page=unit.page,
                        tokens=self._embedder.count_tokens(text),
                        new_block=index == 0,
                        flags=unit.flags,
                    )
                )
        return [section for section in sections if section.pieces]

    def _split(self, section: _Section) -> list[_Section]:
        if section.tokens <= self._max or len(section.pieces) < 2:  # noqa: PLR2004
            return [section]
        vectors = self._embedder.embed_passages([piece.text for piece in section.pieces])
        similarity = np.einsum("ij,ij->i", vectors[:-1], vectors[1:])
        distances = [
            float(1.0 - similarity[index]) + (BLOCK_BOUNDARY_BONUS if piece.new_block else 0.0)
            for index, piece in enumerate(section.pieces[1:])
        ]
        return self._cut(section, section.pieces, distances)

    def _cut(
        self, section: _Section, pieces: list[_Piece], distances: list[float]
    ) -> list[_Section]:
        """Cut at the largest distance until every part fits; distances[i] precedes piece i+1."""
        total = sum(piece.tokens for piece in pieces)
        if total <= self._max or len(pieces) < 2:  # noqa: PLR2004
            return [_Section(path=section.path, pieces=pieces, flags=section.flags)]
        sizes = np.cumsum([piece.tokens for piece in pieces])
        positions = range(1, len(pieces))
        balanced = [k for k in positions if self._min <= sizes[k - 1] <= total - self._min]
        best = max(
            balanced or positions,
            key=lambda k: (distances[k - 1], -abs(float(sizes[k - 1]) - total / 2)),
        )
        return self._cut(section, pieces[:best], distances[: best - 1]) + self._cut(
            section, pieces[best:], distances[best:]
        )

    def _merge_small(self, parts: list[_Section]) -> list[_Section]:
        merged: list[_Section] = []
        for part in parts:
            if merged and self._should_merge(merged[-1], part):
                merged[-1] = self._merge(merged[-1], part)
            else:
                merged.append(part)
        return merged

    def _merge(self, left: _Section, right: _Section) -> _Section:
        """One section from two neighbours; headings below their common parent become text."""
        common = _common_prefix(left.path, right.path)
        pieces = []
        for side in (left, right):
            if len(side.path) > len(common):
                heading = side.path[-1]
                pieces.append(
                    _Piece(
                        text=heading,
                        page=side.pieces[0].page,
                        tokens=self._embedder.count_tokens(heading),
                        new_block=True,
                        flags=frozenset(),
                    )
                )
            pieces.extend(side.pieces)
        return _Section(path=common, pieces=pieces, flags=left.flags | right.flags)

    def _should_merge(self, left: _Section, right: _Section) -> bool:
        small = min(left.tokens, right.tokens) < self._min
        fits = left.tokens + right.tokens <= self._max
        siblings = left.path[:-1] == right.path[:-1] or left.path == right.path
        return small and fits and siblings


def _common_prefix(left: tuple[str, ...], right: tuple[str, ...]) -> tuple[str, ...]:
    prefix = []
    for a, b in zip(left, right, strict=False):
        if a != b:
            break
        prefix.append(a)
    return tuple(prefix)


def _text(pieces: Sequence[_Piece]) -> tuple[str, tuple[int, ...]]:
    """The chunk text, and where each piece starts in it."""
    text = ""
    starts = []
    for piece in pieces:
        if text:
            text += "\n" if piece.new_block else " "
        starts.append(len(text))
        text += piece.text
    return text, tuple(starts)


def pieces_of(
    text: str, starts: Sequence[int], pages: Sequence[int], page: int
) -> list[tuple[str, int]]:
    """The pieces of a chunk text cut at ``starts``, each with its page.

    Without offsets (an index built before they were kept), the whole text is one piece.
    """
    if not starts or len(starts) != len(pages):
        return [(text.strip(), page)]
    ends = [*starts[1:], len(text)]
    pieces = []
    for start, end, piece_page in zip(starts, ends, pages, strict=True):
        piece = text[start:end].strip()
        if piece:
            pieces.append((piece, piece_page))
    return pieces


def split_sentences(text: str) -> list[str]:
    """Sentences of a paragraph; abbreviations such as "Dr." or "z. B." do not end one."""
    sentences: list[str] = []
    for candidate in _SENTENCE_END.split(text.strip()):
        if sentences and _ends_with_abbreviation(sentences[-1]):
            sentences[-1] += " " + candidate
        elif candidate:
            sentences.append(candidate)
    return sentences


def _ends_with_abbreviation(sentence: str) -> bool:
    last = sentence.rsplit(maxsplit=1)[-1].rstrip(".").lower()
    return last in _ABBREVIATIONS or (len(last) == 1 and last.isalpha())
