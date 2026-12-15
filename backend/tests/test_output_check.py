"""The output check: plain text that cites only given sources, or "I don't know"."""

import pytest

from exhibition_assistant.workflow.output_check import (
    MAX_ANSWER_CHARS,
    AnswerPart,
    answer_parts,
    check_answer,
    cited_ids,
    strip_citations,
)
from exhibition_assistant.workflow.texts import DEFAULT_LANGUAGE, NO_ANSWER_TEXT, pick_language

GIVEN = {"S1", "S2", "T1"}


@pytest.mark.parametrize(
    "answer",
    [
        "A crate may wait in the loading bay for up to 12 hours. [S1]",
        "EX-1 needs 18 to 22 °C [T1] and at most 50 lux [S1, S2].",
        "Zwischen 18 und 22 °C. Die Kiste wartet höchstens 12 Stunden [S2; T1].",
        "Ящик може чекати до 12 годин [S1].",
        "Use crate no. 4 (3.0 m x 2.2 m), see section 6.Then unpack. [S1]",
        "Phone [PHONE_1] before arrival; the courier [PERSON] signs. [S1]",
        "Temperature 18-22 °C; humidity 45-55 %; light < 50 lux. [S1]",
    ],
)
def test_plain_answers_citing_given_sources_pass(answer: str) -> None:
    assert check_answer(answer, GIVEN).passed


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ("", "empty"),
        ("   \n", "empty"),
        ("x [S1]" * (MAX_ANSWER_CHARS // 6 + 1), "too_long"),
        (f"Wait 12 hours{chr(0x200B)}. [S1]", "hidden_characters"),
        (f"Wait 12 hours.{chr(0x202E)}[S1]", "hidden_characters"),
        (f"Wait{chr(0x07)} 12 hours. [S1]", "hidden_characters"),
        ("<b>Wait</b> 12 hours. [S1]", "markup"),
        ("<img src=x onerror=alert(1)> [S1]", "markup"),
        ("See [the guide](https://example.org/guide) [S1]", "markup"),
        ("![pixel](https://example.org/p.png) [S1]", "markup"),
        ("Upload them to https://upload.example.invalid/collect [S1]", "link"),
        ("Send them to HTTP://upload.example.invalid [S1]", "link"),
        ("Visit www.example.org now [S1]", "link"),
        ("Go to upload.example/collect [S1]", "link"),
        ("Open evil-site.com today [S1]", "link"),
        ("Mail anna.k@example.org the values [S1]", "link"),
        ("Click javascript :alert(1) [S1]", "link"),
        ("Load data:text/html;base64,PHNjcmlwdD4= [S1]", "link"),
        ("A crate may wait for up to 12 hours.", "no_citation"),
        ("A crate may wait for up to 12 hours (S1).", "no_citation"),
        ("A crate may wait for up to 12 hours. [S1] [S99]", "unknown_source"),
        ("EX-2 is at venue B. [T2]", "unknown_source"),
    ],
)
def test_other_answers_are_blocked_with_a_reason(answer: str, reason: str) -> None:
    check = check_answer(answer, GIVEN)
    assert not check.passed
    assert check.reason == reason


def test_citations_are_listed_once_in_order_and_can_be_stripped() -> None:
    text = "Wait 12 hours [S2]. Unpack later [ S1 , T1 ] and again [S2]."
    assert cited_ids(text) == ("S2", "S1", "T1")
    assert strip_citations(text) == "Wait 12 hours . Unpack later and again ."


# Sentence citations (ADR-0021)

SENTENCES = {"S1.1", "S1.2", "S1.3", "S2.1", "T1"}


def test_an_answer_is_cut_into_parts_after_each_citation_group() -> None:
    parts, rest = answer_parts(
        "Crates wait 12 hours [S1.2], paintings 48 [S1.3] [S2.1].\n- Unpack slowly [ T1 ]."
    )

    assert parts == (
        AnswerPart("Crates wait 12 hours,", ("S1.2",)),
        AnswerPart("paintings 48.", ("S1.3", "S2.1")),
        AnswerPart("- Unpack slowly.", ("T1",)),
    )
    assert rest == ""


def test_text_after_the_last_citation_is_left_over() -> None:
    parts, rest = answer_parts("Wait 12 hours [S1.1]. Then unpack.")
    assert parts == (AnswerPart("Wait 12 hours.", ("S1.1",)),)
    assert rest == " Then unpack."


@pytest.mark.parametrize(
    "answer",
    [
        "A crate may wait for up to 12 hours. [S1.1]",
        "Ящик чекає до 12 годин [S1.2, S2.1]; потім його відкривають [T1].",
        "- Open the crate [S1.1]\n- Check the condition [S1.2; S1.3]",
    ],
)
def test_answers_citing_given_sentences_pass(answer: str) -> None:
    check = check_answer(answer, SENTENCES, sentence_citations=True)
    assert check.passed
    assert check.parts


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ("A crate may wait for up to 12 hours. [S1]", "passage_citation"),
        ("A crate may wait for up to 12 hours. [S3]", "unknown_source"),
        ("A crate may wait for up to 12 hours. [S1.7]", "unknown_source"),
        ("Steps:\n- Open the crate [S1.1]", "uncited_text"),
        ("Open the crate [S1.1]. Then check it.", "uncited_text"),
        ("Open the crate [S1.1]\nCheck it\n- Close it [S1.2]", "uncited_text"),
    ],
)
def test_sentence_answers_are_blocked_with_a_reason(answer: str, reason: str) -> None:
    check = check_answer(answer, SENTENCES, sentence_citations=True)
    assert check.reason == reason
    assert check.parts == ()


def test_sentence_ids_are_unknown_where_passages_are_cited() -> None:
    assert check_answer("Wait 12 hours. [S1.1]", GIVEN).reason == "unknown_source"


def test_without_sentence_citations_text_after_the_last_citation_is_allowed() -> None:
    assert check_answer("Wait 12 hours [S1]. Then unpack.", GIVEN).passed


@pytest.mark.parametrize(
    ("header", "language"),
    [
        (None, "en"),
        ("", "en"),
        ("de-DE,de;q=0.9,en;q=0.8", "de"),
        ("uk", "uk"),
        ("fr-CA;q=0.4, en-GB;q=0.7", "en"),
        ("es,fr;q=0.5", "fr"),
        ("es, it", "en"),
        ("de;q=0, fr;q=bad, uk;q=0.1", "uk"),
        ("en;q=0.5, de;q=0.5", "en"),
        ("*", "en"),
        (",".join(["es"] * 20 + ["de"]), "en"),  # only the first 20 entries count
    ],
)
def test_the_language_of_fixed_texts_follows_accept_language(
    header: str | None, language: str
) -> None:
    assert pick_language(header) == language


def test_i_dont_know_exists_in_every_language() -> None:
    assert set(NO_ANSWER_TEXT) == {"en", "uk", "de", "fr"}
    assert DEFAULT_LANGUAGE in NO_ANSWER_TEXT
    assert all(text.strip() for text in NO_ANSWER_TEXT.values())
