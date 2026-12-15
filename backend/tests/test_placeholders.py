"""Numbered placeholders for personal data, and their sealed stores (checkpoint ②, ADR-0019)."""

import secrets
from uuid import uuid4

import pytest

from exhibition_assistant.auth.crypto import SealError
from exhibition_assistant.privacy.masking import AMOUNT, EMAIL, PERSON, PHONE
from exhibition_assistant.privacy.placeholders import (
    MAX_NUMBER,
    DocumentValueVault,
    Placeholder,
    PlaceholderVault,
    TooManyPlaceholdersError,
    adopt,
    assign,
    restore,
)

QUESTION = "Call Iryna Tkachenko on +44 20 7946 0958 or +44 20 7946 0958 today."
SPANS = [(5, 20, PERSON), (24, 40, PHONE), (44, 60, PHONE)]


def test_each_value_gets_a_numbered_placeholder_and_repeats_share_it() -> None:
    masked, new = assign(QUESTION, SPANS, [])

    assert masked == "Call [PERSON_1] on [PHONE_1] or [PHONE_1] today."
    assert [(p.tag, p.entity, p.value) for p in new] == [
        ("[PERSON_1]", PERSON, "Iryna Tkachenko"),
        ("[PHONE_1]", PHONE, "+44 20 7946 0958"),
    ]


def test_a_follow_up_reuses_known_values_and_continues_the_numbering() -> None:
    known = [
        Placeholder("[PHONE_1]", PHONE, "+44 20 7946 0958"),
        Placeholder("[PHONE_7]", PHONE, "+49 30 1234567"),
    ]
    text = "Is +44  20 7946 0958 still right, or +33 1 23 45 67 89?"

    masked, new = assign(text, [(3, 20, PHONE), (37, 54, PHONE)], known)

    assert masked == "Is [PHONE_1] still right, or [PHONE_8]?"
    assert [p.tag for p in new] == ["[PHONE_8]"]


def test_the_same_text_as_another_kind_of_data_is_a_new_placeholder() -> None:
    known = [Placeholder("[PERSON_1]", PERSON, "a.b@example.org")]
    masked, new = assign("a.b@example.org", [(0, 15, EMAIL)], known)
    assert masked == "[EMAIL_1]"
    assert len(new) == 1


def test_a_chat_cannot_run_past_the_highest_number() -> None:
    known = [Placeholder(f"[PHONE_{MAX_NUMBER}]", PHONE, "+1 555 0100")]
    with pytest.raises(TooManyPlaceholdersError):
        assign("+1 555 0199", [(0, 11, PHONE)], known)


def test_restore_puts_back_only_the_chats_own_values() -> None:
    placeholders = [Placeholder("[PHONE_1]", PHONE, "+44 20 7946 0958")]
    text = "Call [PHONE_1], not [PHONE_2]; the courier is [PERSON]."
    assert restore(text, placeholders) == (
        "Call +44 20 7946 0958, not [PHONE_2]; the courier is [PERSON]."
    )


def test_sealed_values_open_only_for_their_own_chat_and_tag() -> None:
    vault = PlaceholderVault(secrets.token_bytes(32))
    chat_id = uuid4()
    placeholder = Placeholder("[EMAIL_1]", EMAIL, "anna.k@example.org")

    sealed = vault.seal(chat_id, placeholder)

    assert b"anna.k" not in sealed.sealed_value
    assert "anna.k" not in repr(sealed)
    assert "anna.k" not in repr(placeholder)
    assert vault.open(chat_id, sealed) == placeholder
    with pytest.raises(SealError):
        vault.open(uuid4(), sealed)
    with pytest.raises(SealError):
        vault.open(chat_id, type(sealed)("[EMAIL_2]", EMAIL, sealed.sealed_value))
    with pytest.raises(SealError):
        PlaceholderVault(secrets.token_bytes(32)).open(chat_id, sealed)


# Document values (ADR-0019)

BECKER = Placeholder("[PERSON_1]", PERSON, "Jonas Becker")
BECKER_PHONE = Placeholder("[PHONE_1]", PHONE, "+49 30 23125 077")


def test_a_documents_placeholders_become_the_chats_and_known_values_keep_their_tag() -> None:
    known = [
        Placeholder("[PHONE_1]", PHONE, "+44 20 7946 0958"),  # from the user's question
        Placeholder("[PERSON_4]", PERSON, "Jonas  Becker"),  # an earlier answer showed him
    ]
    values = {BECKER.tag: BECKER, BECKER_PHONE.tag: BECKER_PHONE}

    texts, new = adopt([("Contact: [PERSON_1], phone [PHONE_1].", values)], known)

    assert texts == ["Contact: [PERSON_4], phone [PHONE_2]."]
    assert [(p.tag, p.value) for p in new] == [("[PHONE_2]", "+49 30 23125 077")]


def test_one_value_in_several_documents_gets_one_chat_tag() -> None:
    other = {"[PERSON_3]": Placeholder("[PERSON_3]", PERSON, "Jonas Becker")}
    texts, new = adopt(
        [("Ask [PERSON_1].", {BECKER.tag: BECKER}), ("Or [PERSON_3], at noon.", other)], []
    )
    assert texts == ["Ask [PERSON_1].", "Or [PERSON_1], at noon."]
    assert len(new) == 1


def test_a_document_tag_without_a_value_goes_out_unnumbered() -> None:
    # Nobody can fill it in, and it must never collide with a tag of the chat.
    known = [Placeholder("[AMOUNT_1]", AMOUNT, "250 000 EUR")]
    texts, new = adopt([("Insured for [AMOUNT_1]; ask [PERSON].", {})], known)
    assert texts == ["Insured for [AMOUNT]; ask [PERSON]."]
    assert new == []


def test_document_values_open_only_for_their_own_document_version_and_tag() -> None:
    vault = DocumentValueVault(secrets.token_bytes(32))

    sealed = vault.seal("DOC-B-KLIMA", 2, BECKER)

    assert b"Becker" not in sealed.sealed_value
    assert vault.open("DOC-B-KLIMA", 2, sealed) == BECKER
    for document_id, version, tag in (
        ("DOC-A-HANDLING", 2, BECKER.tag),
        ("DOC-B-KLIMA", 1, BECKER.tag),
        ("DOC-B-KLIMA", 2, "[PERSON_2]"),
    ):
        with pytest.raises(SealError):
            vault.open(document_id, version, type(sealed)(tag, PERSON, sealed.sealed_value))
    with pytest.raises(SealError):
        DocumentValueVault(secrets.token_bytes(32)).open("DOC-B-KLIMA", 2, sealed)


def test_a_document_value_never_opens_as_a_chat_value() -> None:
    key = secrets.token_bytes(32)
    sealed = DocumentValueVault(key).seal("DOC-B-KLIMA", 2, BECKER)
    with pytest.raises(SealError):
        PlaceholderVault(key).open(uuid4(), sealed)
