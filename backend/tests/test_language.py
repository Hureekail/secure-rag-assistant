"""The language guess for questions (ADR-0022)."""

import pytest

from exhibition_assistant.language import guess_language


@pytest.mark.parametrize(
    ("question", "language"),
    [
        ("How should porcelain be packed for transport?", "en"),
        ("What are the climate limits for EX-1?", "en"),
        ("Is EX-1 in room 3?", "en"),
        ("Wie werden Objekte innerhalb des Hauses transportiert?", "de"),
        ("Welche Handschuhe trage ich beim Umgang mit Objekten?", "de"),
        ("Mit wie viel Lux darf Porzellan beleuchtet werden?", "de"),
        ("Was ist EX-1?", "de"),
        ("Wo ist TR-1?", "de"),
        ("Comment emballer la porcelaine pour le transport ?", "fr"),
        ("Quel éclairement pour les œuvres sur papier ?", "fr"),
        ("Où est TR-1 ?", "fr"),
        ("Скільки часу ящик може чекати після доставки?", "uk"),
        ("Де TR-1?", "uk"),
        ("Чи можна показати EX-7 у залі 3?", "uk"),
    ],
)
def test_the_language_of_a_question_is_guessed_from_its_common_words(
    question: str, language: str
) -> None:
    assert guess_language(question) == language


@pytest.mark.parametrize(
    "question",
    [
        "",
        "EX-1?",
        "TR-1, EX-7",
        "Olena Hrytsenko?",
        "Porzellan?",
        "Was kostet EX-1?",  # "was" is English and German: no clear lead
    ],
)
def test_no_guess_when_the_words_do_not_tell(question: str) -> None:
    assert guess_language(question) is None


def test_placeholders_do_not_count_as_words() -> None:
    assert guess_language("[PERSON_1] [PHONE_2]?") is None
    assert guess_language("Wie erreiche ich [PERSON_1]?") == "de"
