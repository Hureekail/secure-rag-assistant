"""The sources an answer may cite: document passages (S1, S2, ...) and the lookup (T1).

Passages travel as indexing left them, with their document's numbered placeholders and sealed
values. ``read_documents`` swaps those placeholders for the chat's, so the model and the output
check see one set of tags and no document value (ADR-0019).
"""

import json
from collections.abc import Collection, Mapping, Sequence
from dataclasses import replace
from typing import Any, Final

import structlog
from pydantic.dataclasses import dataclass

from exhibition_assistant.auth.crypto import SealError
from exhibition_assistant.llm.prompting import PromptSource
from exhibition_assistant.privacy.placeholders import DocumentValueVault, Placeholder, adopt
from exhibition_assistant.retrieval.search import Passage, PassageSentence
from exhibition_assistant.tools.runner import RecordSource

logger = structlog.get_logger(__name__)

# Ingestion flags worth a warning to the answer model; "hidden text removed" is not one.
_WARNING_FLAGS: Final = frozenset({"instruction_like_text", "external_link"})


@dataclass(frozen=True, slots=True)
class DocumentSource:
    id: str
    passage: Passage
    numbered: bool = False  # sentences cited as S1.1, S1.2 (prompt v3, ADR-0021)

    def sentences(self) -> dict[str, PassageSentence]:
        """The passage's sentences by the IDs the answer cites."""
        if not self.numbered:
            return {}
        return {
            f"{self.id}.{number}": sentence
            for number, sentence in enumerate(self.passage.numbered(), start=1)
        }

    def evidence(self) -> dict[str, str]:
        """What each ID the answer may cite says: each sentence, or the whole passage."""
        if not self.numbered:
            return {self.id: self.passage.text}
        return {sentence_id: s.text for sentence_id, s in self.sentences().items()}

    def prompt(self) -> PromptSource:
        passage = self.passage
        pages = str(passage.page_start)
        if passage.page_end != passage.page_start:
            pages = f"{passage.page_start}-{passage.page_end}"
        attributes = {
            "title": passage.title,
            "type": passage.doc_type,
            "version": str(passage.version),
            "pages": pages,
        }
        warnings = sorted(passage.flags & _WARNING_FLAGS)
        if warnings:
            attributes["flags"] = " ".join(warnings)
        body = passage.text
        if self.numbered:
            body = "\n".join(
                f"[{sentence_id}] {' '.join(sentence.text.split())}"
                for sentence_id, sentence in self.sentences().items()
            )
        return PromptSource(id=self.id, kind="document", body=body, attributes=attributes)

    def view(self, cited: Collection[str] = ()) -> dict[str, Any]:
        """The source as the chat keeps it; with sentences, the cited ones and their neighbours."""
        passage = self.passage
        view: dict[str, Any] = {
            "id": self.id,
            "kind": "document",
            "document_id": passage.document_id,
            "version": passage.version,
            "title": passage.title,
            "pages": [passage.page_start, passage.page_end],
            "language": passage.language,
            "flagged": bool(passage.flags & _WARNING_FLAGS),
        }
        if self.numbered:
            view["sentences"] = [
                {"id": sentence_id, "page": sentence.page, "text": sentence.text}
                for sentence_id, sentence in self._excerpt(cited)
            ]
        return view

    def _excerpt(self, cited: Collection[str]) -> list[tuple[str, PassageSentence]]:
        """Each cited sentence with the sentence before and after it, in order."""
        numbered = list(self.sentences().items())
        kept: set[int] = set()
        for position, (sentence_id, _) in enumerate(numbered):
            if sentence_id in cited:
                kept.update(range(max(position - 1, 0), min(position + 2, len(numbered))))
        return [numbered[position] for position in sorted(kept)]


@dataclass(frozen=True, slots=True)
class LookupSource:
    id: str
    tool: str
    outcome: str
    content: Mapping[str, Any]
    records: tuple[RecordSource, ...]

    def prompt(self) -> PromptSource:
        return PromptSource(
            id=self.id,
            kind="lookup",
            body=json.dumps(self.content, ensure_ascii=False, default=str),
            attributes={"tool": self.tool, "outcome": self.outcome},
        )

    def evidence(self) -> dict[str, str]:
        return {self.id: self.prompt().body}

    def view(self, cited: Collection[str] = ()) -> dict[str, Any]:
        del cited  # a lookup is cited whole
        return {
            "id": self.id,
            "kind": "lookup",
            "tool": self.tool,
            "outcome": self.outcome,
            "records": [
                {"system": record.system, "record_id": record.record_id} for record in self.records
            ],
        }


Source = DocumentSource | LookupSource


def read_documents(
    passages: Sequence[Passage],
    known: Sequence[Placeholder],
    vault: DocumentValueVault,
    *,
    numbered: bool,
) -> tuple[list[DocumentSource], list[Placeholder]]:
    """The passages as sources, with the chat's placeholders, and the document values found.

    A passage's text and its sentences go through one numbering, so a value gets the same tag in
    both. The same passages and placeholders always give the same tags.
    """
    texts = []
    for passage in passages:
        values = _document_values(passage, vault)
        texts.append((passage.text, values))
        texts.extend((sentence.text, values) for sentence in passage.sentences)
    swapped, found = adopt(texts, known)
    remaining = iter(swapped)
    documents = []
    for number, passage in enumerate(passages, start=1):
        text = next(remaining)
        sentences = tuple(replace(sentence, text=next(remaining)) for sentence in passage.sentences)
        read = replace(passage, text=text, values=(), sentences=sentences)
        documents.append(DocumentSource(f"S{number}", read, numbered))
    return documents, found


def _document_values(passage: Passage, vault: DocumentValueVault) -> dict[str, Placeholder]:
    values = {}
    for sealed in passage.values:
        try:
            values[sealed.tag] = vault.open(passage.document_id, passage.version, sealed)
        except SealError:
            # Sealed with an earlier document key: the tag goes out unnumbered, unfilled.
            logger.warning(
                "document_value_unreadable", document_id=passage.document_id, tag=sealed.tag
            )
    return values
