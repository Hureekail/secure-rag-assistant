"""Numbered placeholders for personal data (design checkpoint ②, ADR-0019).

Before any search, model or log sees a question, its personal data becomes placeholders such as
``[PHONE_1]``. The same value in the same chat always gets the same placeholder, so follow-up
questions stay consistent. The real values are sealed with AES-256-GCM, bound to their chat and
placeholder, and kept in the chat's placeholder store. They are restored only in what the same
user reads in the same chat.

Indexing numbers the values it removes from a document the same way, per document version, and
seals them with their own key. Before a passage goes to the model, its document's placeholders
are swapped for the chat's (``adopt``); the values an answer uses join the chat's store, so the
user who may read the document sees them, and the model never does. An unnumbered tag such as
``[PERSON]`` hides data whose value was not kept; it is never restored.
"""

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import field
from functools import partial
from typing import Final
from uuid import UUID

from pydantic.dataclasses import dataclass

from exhibition_assistant.auth.crypto import Sealer
from exhibition_assistant.privacy.masking import NAMES, replace_spans

TAG: Final = re.compile(rf"\[({'|'.join(NAMES.values())})_([1-9][0-9]{{0,3}})\]")
MAX_NUMBER: Final = 9999
SEAL_PURPOSE: Final = "chat-placeholders"
DOCUMENT_SEAL_PURPOSE: Final = "document-values"


class TooManyPlaceholdersError(ValueError):
    """A chat or document ran out of placeholder numbers for one kind of data."""


@dataclass(frozen=True, slots=True)
class Placeholder:
    tag: str  # e.g. "[PHONE_1]"
    entity: str  # e.g. "PHONE_NUMBER"
    value: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class SealedPlaceholder:
    tag: str
    entity: str
    sealed_value: bytes = field(repr=False)


def _key(entity: str, value: str) -> tuple[str, str]:
    return entity, " ".join(value.split()).casefold()


class _Numbering:
    """The placeholders of one chat or document: a known value keeps its tag, a new value gets
    the next free number of its kind."""

    def __init__(self, known: Sequence[Placeholder]) -> None:
        self._by_value = {_key(p.entity, p.value): p for p in known}
        self._numbers = dict.fromkeys(NAMES.values(), 0)
        for existing in known:
            match = TAG.fullmatch(existing.tag)
            if match:
                name, number = match.group(1), int(match.group(2))
                self._numbers[name] = max(self._numbers[name], number)
        self.new: list[Placeholder] = []

    def placeholder(self, entity: str, value: str) -> Placeholder:
        placeholder = self._by_value.get(_key(entity, value))
        if placeholder is None:
            name = NAMES[entity]
            self._numbers[name] += 1
            if self._numbers[name] > MAX_NUMBER:
                msg = f"too many {name} placeholders in one chat or document"
                raise TooManyPlaceholdersError(msg)
            tag = f"[{name}_{self._numbers[name]}]"
            placeholder = Placeholder(tag=tag, entity=entity, value=value)
            self._by_value[_key(entity, value)] = placeholder
            self.new.append(placeholder)
        return placeholder


def assign(
    text: str, spans: Iterable[tuple[int, int, str]], known: Sequence[Placeholder]
) -> tuple[str, list[Placeholder]]:
    """Replace each span with its placeholder; returns the masked text and the new placeholders.

    ``spans`` are ``(start, end, entity)`` in text order without overlaps, as the masker finds
    them. ``known`` are the placeholders the chat or document already has.
    """
    numbering = _Numbering(known)
    masked = replace_spans(
        text, spans, lambda entity, value: numbering.placeholder(entity, value).tag
    )
    return masked, numbering.new


def adopt(
    texts: Iterable[tuple[str, Mapping[str, Placeholder]]], known: Sequence[Placeholder]
) -> tuple[list[str], list[Placeholder]]:
    """Swap the placeholders of documents for the chat's; returns the texts and new placeholders.

    Each text comes with its document's values by tag. A value the chat already has gets the
    chat's tag, so a name in the question and in a document match; a new value gets the chat's
    next free number. A tag without a value becomes unnumbered, such as ``[PERSON]``: data that
    nobody gets back.
    """
    numbering = _Numbering(known)
    swapped = [TAG.sub(partial(_swap, values, numbering), text) for text, values in texts]
    return swapped, numbering.new


def _swap(values: Mapping[str, Placeholder], numbering: _Numbering, match: re.Match[str]) -> str:
    value = values.get(match.group(0))
    if value is None:
        return f"[{match.group(1)}]"
    return numbering.placeholder(value.entity, value.value).tag


def restore(text: str, placeholders: Iterable[Placeholder]) -> str:
    """Put the chat's own values back; any other placeholder stays as it is."""
    values = {placeholder.tag: placeholder.value for placeholder in placeholders}
    return TAG.sub(lambda match: values.get(match.group(0), match.group(0)), text)


class _Vault:
    """Seals placeholder values, each bound to a context: what it may be opened for."""

    def __init__(self, master_key: bytes, purpose: str) -> None:
        self._sealer = Sealer(master_key, purpose)

    def _seal(self, placeholder: Placeholder, context: bytes) -> SealedPlaceholder:
        sealed_value = self._sealer.seal(placeholder.value.encode("utf-8"), context)
        return SealedPlaceholder(placeholder.tag, placeholder.entity, sealed_value)

    def _open(self, sealed: SealedPlaceholder, context: bytes) -> Placeholder:
        value = self._sealer.open(sealed.sealed_value, context).decode("utf-8")
        return Placeholder(tag=sealed.tag, entity=sealed.entity, value=value)


class PlaceholderVault(_Vault):
    """Seals placeholder values for one chat; a sealed value opens only for its own chat."""

    def __init__(self, master_key: bytes) -> None:
        super().__init__(master_key, SEAL_PURPOSE)

    def seal(self, chat_id: UUID, placeholder: Placeholder) -> SealedPlaceholder:
        return self._seal(placeholder, _context(chat_id, placeholder.tag, placeholder.entity))

    def open(self, chat_id: UUID, sealed: SealedPlaceholder) -> Placeholder:
        return self._open(sealed, _context(chat_id, sealed.tag, sealed.entity))


def _context(chat_id: UUID, tag: str, entity: str) -> bytes:
    return f"{chat_id}|{tag}|{entity}".encode()


class DocumentValueVault(_Vault):
    """Seals the values indexing removed from a document (ADR-0019).

    A sealed value opens only for its own document version, placeholder and kind of data. The
    key is not the session key: the ingestion worker holds this one, never that one.
    """

    def __init__(self, master_key: bytes) -> None:
        super().__init__(master_key, DOCUMENT_SEAL_PURPOSE)

    def seal(self, document_id: str, version: int, placeholder: Placeholder) -> SealedPlaceholder:
        context = _document_context(document_id, version, placeholder.tag, placeholder.entity)
        return self._seal(placeholder, context)

    def open(self, document_id: str, version: int, sealed: SealedPlaceholder) -> Placeholder:
        return self._open(
            sealed, _document_context(document_id, version, sealed.tag, sealed.entity)
        )


def _document_context(document_id: str, version: int, tag: str, entity: str) -> bytes:
    return json.dumps([document_id, version, tag, entity]).encode()
