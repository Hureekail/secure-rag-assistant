"""Grounding: each part of an answer says only what its cited sentences say (ADR-0021)."""

from decimal import Decimal

import pytest

from exhibition_assistant.workflow.grounding import (
    EmbeddingSupport,
    check_grounding,
    number_values,
    support_pairs,
)
from exhibition_assistant.workflow.output_check import AnswerPart
from tests.search_fakes import FakeEmbedder

EVIDENCE = {
    "S1.1": "Die Temperatur darf sich um höchstens 1,5 °C pro Tag ändern.",
    "S1.2": "Kisten bleiben nach der Ankunft mindestens 24 Stunden geschlossen, Tafelbilder 48.",
    "S1.3": "Raum: Saal 1; Temperatur (°C): 18–22; Relative Luftfeuchte (%): 45–55",
    "S1.4": "Ansprechpartner ist [PERSON_1], Telefon [PHONE_1].",
    "S1.5": "Ab dem 12.03.2026 gelten 1.000 lx als Obergrenze für 2.500 Objekte.",
    "S2.1": "Les œuvres sur papier sont exposées à 50 lux au maximum.",
    "T1": '{"exhibit": {"id": "EX-12", "max_lux": 150, "temperature_c": {"minimum": 18}}}',
}


def check(text: str, *cited: str, question: str = "") -> str | None:
    return check_grounding([AnswerPart(text, cited)], EVIDENCE, question)


@pytest.mark.parametrize(
    ("text", "cited"),
    [
        ("The temperature may change by at most 1.5 °C a day.", ("S1.1",)),
        ("Температура може змінюватися щонайбільше на 1,5 °C на день.", ("S1.1",)),
        ("Crates stay closed for 24 hours, panel paintings for 48.", ("S1.2",)),
        ("Hall 1: 18 to 22 °C and 45 to 55 % relative humidity.", ("S1.3",)),
        ("Call [PERSON_1] on [PHONE_1].", ("S1.4",)),
        ("From 12 March 2026, 1000 lux are the limit for 2,500 objects.", ("S1.5",)),
        ("A partir du 12/03/2026, 1 000 lux au plus.", ("S1.5",)),
        ("Works on paper: 50 lux at most.", ("S2.1",)),
        ("EX-12 takes at most 150 lux and at least 18 °C.", ("T1",)),
        ("1. Crates stay closed for 24 hours.", ("S1.2",)),
        ("Crates stay closed, panel paintings longer.", ("S1.2",)),  # no numbers at all
        ("Die Regel: „mindestens 24 Stunden geschlossen“.", ("S1.2",)),
        ("Le texte dit « exposées à 50 lux au maximum ».", ("S2.1",)),
        ("It says “Kisten bleiben nach der Ankunft”.", ("S1.2",)),
        ('Labelled "Keep upright".', ("S1.2",)),  # under three words: may be a translated label
    ],
)
def test_parts_that_restate_their_sentences_pass(text: str, cited: tuple[str, ...]) -> None:
    assert check(text, *cited) is None


@pytest.mark.parametrize(
    ("text", "cited", "reason"),
    [
        ("The temperature may change by at most 2 °C a day.", ("S1.1",), "number_not_in_source"),
        ("Crates stay closed for 12 hours.", ("S1.2",), "number_not_in_source"),
        ("Hall 1: 18 to 24 °C.", ("S1.3",), "number_not_in_source"),
        ("Works on paper: 80 lux at most.", ("S2.1",), "number_not_in_source"),
        ("Crates stay closed for 1.5 days.", ("S1.2", "S2.1"), "number_not_in_source"),
        ("Call [PERSON_2].", ("S1.4",), "placeholder_not_in_source"),
        ("Call [PERSON_1] on [PHONE_1].", ("S1.1",), "placeholder_not_in_source"),
        ("EX-12 takes at most [PARAM_1] lux.", ("T1",), "placeholder_not_in_source"),
        ("EX-12 takes at most [PAR_NUM] lux.", ("T1",), "placeholder_not_in_source"),
        ("EX-12 takes at most [max_lux] lux.", ("T1",), "placeholder_not_in_source"),
        ("Le texte dit « exposées à 80 lux ».", ("S2.1",), "number_not_in_source"),
        ("Le texte dit « les œuvres restent dans le noir ».", ("S2.1",), "misquoted"),
        ('The guide says "crates must stay sealed".', ("S1.2",), "misquoted"),
    ],
)
def test_parts_that_say_more_than_their_sentences_fail(
    text: str, cited: tuple[str, ...], reason: str
) -> None:
    assert check(text, *cited) == reason


def test_a_number_from_another_sentence_does_not_count() -> None:
    assert check("Works on paper: 50 lux at most.", "S1.1") == "number_not_in_source"


def test_what_the_user_asked_about_may_be_repeated() -> None:
    question = "Can [PERSON_2] keep EX-7 closed for 30 hours?"
    assert (
        check("[PERSON_2] may not: EX-7 waits 24 hours at most.", "S1.2", question=question) is None
    )


def test_the_first_failing_part_gives_the_reason() -> None:
    parts = [
        AnswerPart("Crates stay closed for 24 hours.", ("S1.2",)),
        AnswerPart("Paper: 80 lux.", ("S2.1",)),
    ]
    assert check_grounding(parts, EVIDENCE) == "number_not_in_source"


@pytest.mark.parametrize(
    ("text", "values"),
    [
        ("1,5", {Decimal(1), Decimal(5), Decimal("1.5")}),
        ("2.500", {Decimal(2), Decimal(500), Decimal("2.5"), Decimal(2500)}),
        ("1.234,5", {Decimal(1), Decimal(234), Decimal(5), Decimal("1234.5")}),
        ("12.03.2026", {Decimal(12), Decimal(3), Decimal(2026)}),
        ("1 000", {Decimal(1), Decimal(0), Decimal(1000)}),
        ("09:00", {Decimal(9), Decimal(0)}),
        ("[PERSON_12] at 18", {Decimal(18)}),
    ],
)
def test_numbers_are_read_every_way_they_may_be_meant(text: str, values: set[Decimal]) -> None:
    assert number_values(text) == values


def test_only_parts_citing_sentences_are_scored() -> None:
    parts = [
        AnswerPart("Crates stay closed for 24 hours.", ("S1.2",)),
        AnswerPart("EX-12 takes at most 150 lux.", ("T1",)),
        AnswerPart("Paper and crates.", ("S2.1", "S1.2", "T1")),
    ]
    sentences = {key: text for key, text in EVIDENCE.items() if key.startswith("S")}

    assert support_pairs(parts, sentences) == [
        ("Crates stay closed for 24 hours.", EVIDENCE["S1.2"]),
        ("Paper and crates.", f"{EVIDENCE['S2.1']} {EVIDENCE['S1.2']}"),
    ]


def test_support_is_the_cosine_similarity_of_part_and_sentences() -> None:
    support = EmbeddingSupport(FakeEmbedder(), threshold=0.5)

    same, other, empty = support.scores(
        [
            ("- Crates stay closed.", "Crates stay closed."),
            ("Crates stay closed.", "Paper is shown at 50 lux."),
            ("Crates", "crates"),
        ]
    )

    assert same == pytest.approx(1.0)
    assert other == pytest.approx(0.0)
    assert empty == pytest.approx(1.0)
    assert support.threshold == 0.5
    assert support.scores([]) == []
