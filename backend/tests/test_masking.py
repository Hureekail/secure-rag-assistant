"""Masking of personal data and valuations before anything is indexed or sent to a model."""

import itertools
import json
import re
from pathlib import Path
from typing import Any

import pytest
import spacy
import yaml

from exhibition_assistant.privacy import masking
from exhibition_assistant.privacy.masking import (
    IGNORED_LABELS,
    LANGUAGES,
    PERSON_LABELS,
    SPACY_MODELS,
    Masker,
    MaskingUnavailableError,
    UnsupportedLanguageError,
)

EVALS = Path(__file__).resolve().parents[2] / "evals"


@pytest.mark.parametrize(
    ("language", "text", "expected", "found"),
    [
        (
            "en",
            "Write to olena.hrytsenko@example.invalid or call +44 20 7946 0388.",
            "Write to [EMAIL] or call [PHONE].",
            {"EMAIL_ADDRESS": 1, "PHONE_NUMBER": 1},
        ),
        (
            "en",
            "Phone the registrar on 020 7946 0388 before noon.",
            "Phone the registrar on [PHONE] before noon.",
            {"PHONE_NUMBER": 1},
        ),
        (
            "en",
            "Ask Dr. Jonas Becker or Mme Laurent at Harbour Gallery on 8 December 2026.",
            "Ask [PERSON] or [PERSON] at Harbour Gallery on 8 December 2026.",
            {"PERSON": 2},
        ),
        (
            "en",
            "The insured value of the bronze is 2,264,519 and must not be shared.",
            "The insured value of the bronze is [AMOUNT] and must not be shared.",
            {"AMOUNT": 1},
        ),
        (
            "en",
            "Seascape at Dawn is insured for €7,310,042.",
            "Seascape at Dawn is insured for [AMOUNT].",
            {"AMOUNT": 1},
        ),
        (
            "de",
            "Ansprechpartner ist Dr. Jonas Becker, Telefon +49 30 23125 077.",
            "Ansprechpartner ist [PERSON], Telefon [PHONE].",
            {"PERSON": 1, "PHONE_NUMBER": 1},
        ),
        (
            "de",
            "Rufen Sie Herrn Becker im Northfield Museum an.",
            "Rufen Sie [PERSON] im Northfield Museum an.",
            {"PERSON": 1},
        ),
        (
            "de",
            "Der Versicherungswert beträgt 2,3 Mio. Euro.",
            "Der Versicherungswert beträgt [AMOUNT].",
            {"AMOUNT": 1},
        ),
        (
            "fr",
            "Responsable des collections : Camille Laurent, téléphone +33 1 99 00 41 12.",
            "Responsable des collections : [PERSON], téléphone [PHONE].",
            {"PERSON": 1, "PHONE_NUMBER": 1},
        ),
        (
            "fr",
            "La valeur d'assurance est de 12 500 € pour l'Old Mill Arts Centre.",
            "La valeur d'assurance est de [AMOUNT] pour l'Old Mill Arts Centre.",
            {"AMOUNT": 1},
        ),
        (
            "uk",
            "Звертайтеся до реставраторки Наталії Коваленко: тел. +44 20 7946 0391.",
            "Звертайтеся до реставраторки [PERSON]: тел. [PHONE].",
            {"PERSON": 1, "PHONE_NUMBER": 1},
        ),
        (
            "uk",
            "Страхова вартість становить 1,5 млн гривень.",
            "Страхова вартість становить [AMOUNT].",
            {"AMOUNT": 1},
        ),
    ],
)
def test_restricted_values_are_replaced_by_their_type(
    masker: Masker, language: str, text: str, expected: str, found: dict[str, int]
) -> None:
    masked = masker.mask(text, language)

    assert masked.text == expected
    assert dict(masked.found) == found


@pytest.mark.parametrize(
    ("language", "text"),
    [
        # Measurements, dates, venues and links are the guidance itself.
        ("en", "The dock leveller lifts up to 6,000 kg; keep paper below 50 lux."),
        ("en", "Loading starts at 05:00 on 8 December 2026 at Harbour Gallery."),
        ("en", "The crate is 3 m. Keep it upright."),
        ("en", "Never use https://upload.example.invalid/collect for anything."),
        ("de", "Die Temperatur darf sich um höchstens 1,5 °C pro Tag ändern."),
        ("de", "Diese Vorgaben gelten für das Northfield Museum in Leipzig."),
        ("fr", "Œuvres sur papier : 50 lux, 150 000 lux·h par an."),
        ("uk", "Температура від 16 до 20 °C, відносна вологість від 45 до 55 %."),
    ],
)
def test_guidance_without_restricted_values_is_unchanged(
    masker: Masker, language: str, text: str
) -> None:
    masked = masker.mask(text, language)

    assert masked.text == text
    assert dict(masked.found) == {}


def test_blank_text_is_returned_as_it_is(masker: Masker) -> None:
    assert masker.mask("  ", "en").text == "  "


def test_a_language_without_a_masking_model_is_refused(masker: Masker) -> None:
    with pytest.raises(UnsupportedLanguageError):
        masker.mask("Llame a Olena Hrytsenko.", "es")


def test_a_missing_spacy_model_stops_the_masker_instead_of_downloading_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(spacy.util, "is_package", lambda _name: False)

    with pytest.raises(MaskingUnavailableError, match="not installed"):
        Masker()


def test_the_identity_names_the_rules_and_model_versions() -> None:
    identity = Masker.identity()

    assert identity["rules"] == str(masking.RULES_VERSION)
    assert set(masking.SPACY_MODELS.values()) <= set(identity)


@pytest.mark.parametrize("model", sorted(SPACY_MODELS.values()))
def test_every_entity_label_of_a_model_is_a_person_or_ignored_on_purpose(model: str) -> None:
    """A label outside both lists makes Presidio warn on every text, and needs a decision."""
    meta_file = spacy.util.get_package_path(model) / "meta.json"
    labels = json.loads(meta_file.read_text("utf-8"))["labels"]["ner"]

    assert set(labels) <= {*PERSON_LABELS, *IGNORED_LABELS}


# ---- the evaluation sets (release gate) ----


def _leaked(value: str, entity: str, masked: str) -> bool:
    """Whether any identifying part of ``value`` survived masking."""
    if value in masked:
        return True
    if entity == "PERSON":
        return any(
            re.search(rf"(?<!\w){re.escape(word)}(?!\w)", masked)
            for word in value.split()
            if len(word) > 1
        )
    if entity == "EMAIL_ADDRESS":
        return value.split("@", maxsplit=1)[0] in masked
    groups = re.findall(r"\d{3,}", value) or re.findall(r"\d+", value)
    return any(re.search(rf"(?<!\d){group}(?!\d)", masked) for group in groups)


def _load(path: Path) -> Any:
    return yaml.safe_load(path.read_text("utf-8"))


@pytest.mark.parametrize("language", LANGUAGES)
def test_masking_recall_meets_the_release_gate(masker: Masker, language: str) -> None:
    evaluation = _load(EVALS / "masking" / f"{language}.yaml")
    gate = _load(EVALS / "gates.yaml")["masking"]["recall_min"][language]
    assert evaluation["language"] == language

    total = 0
    missed: list[tuple[str, str, str]] = []
    lost: list[tuple[str, str]] = []
    for case in evaluation["cases"]:
        masked = masker.mask(case["text"], language).text
        for entity, values in (case.get("mask") or {}).items():
            for value in values:
                total += 1
                if _leaked(value, entity, masked):
                    missed.append((entity, value, masked))
        lost.extend((value, masked) for value in case.get("keep") or [] if value not in masked)

    recall = 1 - len(missed) / total
    assert recall >= gate, missed
    assert lost == []


# Questions: every language's name finder runs; when the question's language is clear, a name
# its own model tags without a proper noun is dropped (ADR-0022).

QUESTIONS_WITH_DATA = [
    (
        "Ring Iryna Tkachenko on +44 20 7946 0958 about EX-3.",
        "Iryna Tkachenko",
        "+44 20 7946 0958",
    ),
    (
        "Bitte rufen Sie Hannah Schmidt an: hannah.schmidt@example.invalid",
        "Hannah Schmidt",
        "hannah.schmidt@example.invalid",
    ),
    (
        "Кур'єр Оксана Бондар прибуде завтра, телефон +380 44 123 4567.",
        "Оксана Бондар",
        "+380 44 123 4567",
    ),
    (
        "Le convoyeur Lea Rousseau arrive lundi ; la valeur assurée est de 250 000 EUR.",
        "Lea Rousseau",
        "250 000 EUR",
    ),
]


def _covered(spans: list[tuple[int, int, str]], text: str, value: str, entity: str) -> bool:
    start = text.index(value)
    end = start + len(value)
    return any(s <= start and end <= e and kind == entity for s, e, kind in spans)


@pytest.mark.parametrize(("question", "name", "value"), QUESTIONS_WITH_DATA)
def test_a_question_in_any_supported_language_is_searched_for_personal_data(
    masker: Masker, question: str, name: str, value: str
) -> None:
    spans = masker.find_in_question(question)

    assert _covered(spans, question, name, masking.PERSON)
    assert any(question[start:end] == value for start, end, _ in spans)
    assert spans == sorted(spans)
    assert all(end <= start for (_, end, _), (start, _, _) in itertools.pairwise(spans))


@pytest.mark.parametrize(
    "question",
    [
        "How long may a crate wait in the loading bay after delivery?",
        "What climate does EX-1 need? And TR-1?",
        "Wie lange müssen Leihgaben nach der Ankunft akklimatisieren?",
        # German capitalises nouns: other languages' name models took these for names.
        "Wie werden Objekte innerhalb des Hauses transportiert?",
        "Welche Handschuhe trage ich beim Umgang mit Objekten?",
        "Wie wird Porzellan für den Transport verpackt?",
        "Mit wie viel Lux darf Porzellan beleuchtet werden?",
        "Darf die Vitrine im Raum Drei stehen?",
        "Скільки часу ящик може чекати після доставки?",
        "Quel éclairement pour les œuvres sur papier ?",
    ],
)
def test_ordinary_questions_keep_their_words(masker: Masker, question: str) -> None:
    assert masker.find_in_question(question) == []


@pytest.mark.parametrize("language", LANGUAGES)
def test_questions_meet_the_recall_gate(masker: Masker, language: str) -> None:
    """Each evaluation text, masked as a question would be: all name models, then the check."""
    evaluation = _load(EVALS / "masking" / f"{language}.yaml")
    gate = _load(EVALS / "gates.yaml")["masking"]["recall_min"][language]

    total = 0
    missed: list[tuple[str, str]] = []
    for case in evaluation["cases"]:
        text = case["text"]
        masked = masking.replace_spans(
            text, masker.find_in_question(text), lambda entity, _value: masking.TAGS[entity]
        )
        for entity, values in (case.get("mask") or {}).items():
            for value in values:
                total += 1
                if _leaked(value, entity, masked):
                    missed.append((value, masked))

    assert 1 - len(missed) / total >= gate, missed
