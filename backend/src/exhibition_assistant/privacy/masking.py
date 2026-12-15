"""Masking of restricted data with Presidio, in English, Ukrainian, German and French.

Person names, phone numbers, e-mail addresses and every currency amount are replaced with
``[PERSON]``, ``[PHONE]``, ``[EMAIL]`` and ``[AMOUNT]``. Places, venue names, dates and links stay
readable (design section 6: an injected link is stopped by later checks, not by masking).

Names come from the spaCy named-entity model of each language plus a rule for titled names
("Dr. Jonas Becker", "Frau Vogel"). Phone numbers, e-mail addresses and amounts come from
patterns, which behave the same in every language: an amount is a number next to a currency, or
a large number next to a word such as "insured value". Presidio's own e-mail and phone
recognizers are not used: they validate against public registries (top-level domains, numbering
plans) that the synthetic test data deliberately avoids, and that would need network access.

Recall per language is a release gate, measured on ``evals/masking`` (ADR-0010).
"""

from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from importlib.metadata import version
from typing import Final

import spacy
from presidio_analyzer import (
    AnalyzerEngine,
    EntityRecognizer,
    Pattern,
    PatternRecognizer,
    RecognizerRegistry,
    RecognizerResult,
)
from presidio_analyzer.context_aware_enhancers import LemmaContextAwareEnhancer
from presidio_analyzer.nlp_engine import NerModelConfiguration, NlpArtifacts, SpacyNlpEngine
from spacy.language import Language as SpacyLanguage
from spacy.tokens import Doc, Span, Token

from exhibition_assistant.language import guess_language

Language = str

SPACY_MODELS: Final[Mapping[Language, str]] = {
    "en": "en_core_web_sm",
    "uk": "uk_core_news_sm",
    "de": "de_core_news_sm",
    "fr": "fr_core_news_sm",
}
LANGUAGES: Final = tuple(SPACY_MODELS)

PERSON, PHONE, EMAIL, AMOUNT = "PERSON", "PHONE_NUMBER", "EMAIL_ADDRESS", "AMOUNT"
# Placeholder names per entity, short enough for a model to copy exactly.
NAMES: Final[Mapping[str, str]] = {
    PERSON: "PERSON",
    PHONE: "PHONE",
    EMAIL: "EMAIL",
    AMOUNT: "AMOUNT",
}
TAGS: Final = {entity: f"[{name}]" for entity, name in NAMES.items()}
# When spans overlap, the merged span takes the first of these labels it contains.
PRIORITY: Final = (EMAIL, PHONE, AMOUNT, PERSON)
# Bump when a pattern, context word or threshold changes: it is part of the index version.
RULES_VERSION: Final = 1
SCORE_THRESHOLD: Final = 0.4
MIN_NAME_WORDS: Final = 2
# Entity labels of the spaCy models: OntoNotes in English, WikiNER-style in the other languages.
# Person labels feed the name recognizer. Every other label is dropped on purpose: places,
# organisations and dates stay readable, and amounts have their own patterns.
PERSON_LABELS: Final = ("PER", "PERSON")
IGNORED_LABELS: Final = (
    "CARDINAL", "DATE", "EVENT", "FAC", "GPE", "LANGUAGE", "LAW", "LOC", "MISC", "MONEY",
    "NORP", "ORDINAL", "ORG", "PERCENT", "PRODUCT", "QUANTITY", "TIME", "WORK_OF_ART",
)  # fmt: skip

_DIGITS = r"(?:\d{1,3}(?:[ ,.'\u00a0\u202f]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?)"
_SCALE = r"(?:\s?(?:million|millions|milliards?|billion|bn|Mio\.?|Mrd\.?|млн|млрд|тис\.?))?"
_CURRENCY_BEFORE = r"(?:€|EUR|£|GBP|US\$|\$|USD|CHF|UAH|₴|PLN|грн\.?)"
_CURRENCY_AFTER = (
    r"(?:€|EUR|euros?|Euro|£|GBP|pounds?|\$|USD|dollars?|CHF|Franken|francs?|UAH|₴|грн\.?"
    r"|гривень|гривні|гривня|гривнях|євро|доларів|долари|фунтів|PLN|zł|"
    r"d'euros|de dollars|de livres)"
)

# Titles in front of a name, and one capitalised word of a name (letters, apostrophes, hyphens).
# Presidio compiles patterns case-insensitively, so the titled-name pattern switches that off:
# otherwise "Mme Laurent at" or "M. Keep" would pass for names.
_TITLES = "|".join(
    (
        r"Dr\.", r"Prof\.", r"Mr\.?", r"Mrs\.?", r"Ms\.?", r"Mx\.?", r"Herrn?", "Frau",
        r"M\.", "Mme", "Mlle",
        "[Пп]ан", "[Пп]ані", "[Пп]ана", "[Дд]-р",  # noqa: RUF001 - Ukrainian titles
    )
)  # fmt: skip
_NAME_WORD = r"[A-ZÀ-ÖØ-ÞА-ЯІЇЄҐ][\w'\u2019-]+"

_PATTERNS: Final[Mapping[str, tuple[Pattern, ...]]] = {
    EMAIL: (
        Pattern(
            "email",
            r"(?<![\w.+-])[\w.%+-]+@[\w-]+(?:\.[\w-]+)*\.[^\W\d_]{2,}(?![\w-])",
            0.9,
        ),
    ),
    PHONE: (
        # International: +44 20 7946 0388, +49 (0)30 23125 077, +33 1 99 00 41 12
        Pattern(
            "international",
            r"(?<![\w+])\+\d{1,3}(?:[ \u00a0.\-/]?\(?\d{1,5}\)?){2,7}(?![\w])",
            0.7,
        ),
        # National, only next to a word such as "phone": 020 7946 0388, (030) 23125-077
        Pattern(
            "national",
            r"(?<![\w+])\(?0\d{1,5}\)?(?:[ \u00a0.\-/]?\d{2,5}){2,5}(?![\w])",
            0.25,
        ),
    ),
    AMOUNT: (
        Pattern(
            "currency_before",
            rf"(?<!\w){_CURRENCY_BEFORE}\s?{_DIGITS}{_SCALE}(?!\w)",
            0.85,
        ),
        Pattern(
            "currency_after",
            rf"(?<![\w.,]){_DIGITS}{_SCALE}\s?{_CURRENCY_AFTER}(?!\w)",
            0.85,
        ),
        # A large number without a currency, only next to a word such as "insured value".
        Pattern(
            "valuation",
            r"(?<![\w.,])(?:\d{1,3}(?:[ ,.'\u00a0\u202f]\d{3})+|\d{5,})(?:[.,]\d{1,2})?(?![\w])",
            0.25,
        ),
    ),
    PERSON: (
        # Titled names, whatever the NER model says: "Dr. Jonas Becker", "Mme Laurent".
        Pattern(
            "titled_name",
            rf"(?-i:(?<!\w)(?:{_TITLES})(?:\s(?:Dr\.|Prof\.))?\s{_NAME_WORD}(?:\s{_NAME_WORD})?)",
            0.6,
        ),
    ),
}

# Words that make a weak pattern match count. Matched as substrings of the words before a match.
_CONTEXT: Final[Mapping[str, Sequence[str]]] = {
    PHONE: (
        "phone", "tel", "mobile", "mob", "cell", "fax", "call", "ring",
        "telefon", "handy", "ruf",
        "téléphone", "portable", "appel",
        "телефон", "тел", "моб", "дзвон",
    ),
    AMOUNT: (
        "valu", "insur", "insured", "declared", "worth", "premium", "price", "cost",
        "wert", "versicher", "deklar", "preis", "kosten",
        "valeur", "assur", "déclar", "prix", "coût", "montant",
        "вартіст", "страх", "оцін", "ціна", "сума", "задеклар",
    ),
}  # fmt: skip


# Last words of organisation and building names, which the name model mistakes for people.
ORGANISATION_WORDS: Final = frozenset(
    {
        "gallery", "museum", "centre", "center", "institute", "foundation", "library",
        "archive", "archives", "company", "ltd", "university", "school", "hall", "studio",
        "galerie", "zentrum", "stiftung", "archiv", "bibliothek", "haus", "halle", "gmbh",
        "institut", "universität", "musée", "fondation", "bibliothèque", "maison", "salle",
        "université", "галерея", "музей", "центр", "фонд", "бібліотека", "архів", "інститут",
        "університет",
    }
)  # fmt: skip


class UnsupportedLanguageError(ValueError):
    """No masking model exists for this language, so the text must not be stored."""


class MaskingUnavailableError(RuntimeError):
    """A masking model is not installed."""


@dataclass(frozen=True, slots=True)
class MaskedText:
    text: str
    found: Mapping[str, int]  # count per entity type, e.g. {"PERSON": 1}


class _InstalledSpacyEngine(SpacyNlpEngine):
    """Loads installed spaCy packages only: never downloads a model at run time."""

    def load(self) -> None:
        loaded: dict[str, SpacyLanguage] = {}
        for model in self.models:
            name = model["model_name"]
            if not spacy.util.is_package(name):
                msg = f"spaCy model {name} is not installed"
                raise MaskingUnavailableError(msg)
            # The parser is not needed for entities, lemmas or context words.
            loaded[model["lang_code"]] = spacy.load(name, exclude=["parser"])
        self.nlp = loaded  # type: ignore[assignment]  # presidio declares the attribute as None
        self.pipelines: Mapping[Language, SpacyLanguage] = loaded


_NAME_RECOGNIZER: Final = "names_"


class _NameRecognizer(EntityRecognizer):
    """Person names from the spaCy model, kept only when they look like names.

    The small models also tag capitalised common words ("Lift", "Datenlogger") and venue names
    ("Harbour Gallery"), and their part-of-speech tags often miss unfamiliar surnames. A match
    counts when it has at least two capitalised words, one of them tagged as a proper noun, and
    does not end in an organisation word. It is widened to neighbouring proper nouns, so a first
    name the model left out ("Taras" in "Taras Melnyk") is masked with the rest, and a second
    name joined by "and", "or" or a comma ("Sabine Wolf or Ines Bernard") is masked too.
    """

    def __init__(self, language: Language) -> None:
        super().__init__(
            supported_entities=[PERSON],
            supported_language=language,
            name=f"{_NAME_RECOGNIZER}{language}",
        )

    def load(self) -> None:
        """Nothing to load: the spaCy models belong to the NLP engine."""

    def analyze(
        self, text: str, entities: list[str], nlp_artifacts: NlpArtifacts | None = None
    ) -> list[RecognizerResult]:
        if PERSON not in entities or nlp_artifacts is None or nlp_artifacts.tokens is None:
            return []
        doc = nlp_artifacts.tokens
        names: list[tuple[int, int]] = []
        for entity in nlp_artifacts.entities:
            if entity.label_ != PERSON:
                continue
            start, end = entity.start, entity.end
            while start > 0 and _is_proper_noun(doc[start - 1]):
                start -= 1
            while end < len(doc) and _is_proper_noun(doc[end]):
                end += 1
            span = _name_span(doc[start:end])
            if span is not None:
                names.append(span)
        for start, end in list(names):
            names.extend(_coordinated_names(doc, start, end))
        return [
            RecognizerResult(
                entity_type=PERSON,
                start=doc[start].idx,
                end=doc[end - 1].idx + len(doc[end - 1]),
                score=0.85,
            )
            for start, end in names
        ]


def _common_words_only(result: RecognizerResult, tokens: Doc) -> bool:
    """Whether a name the models found holds no proper noun in the question's own language."""
    metadata = result.recognition_metadata or {}
    if result.entity_type != PERSON or not str(
        metadata.get(RecognizerResult.RECOGNIZER_NAME_KEY, "")
    ).startswith(_NAME_RECOGNIZER):
        return False
    words = [
        token
        for token in tokens
        if token.idx < result.end and token.idx + len(token) > result.start
        and _is_capitalised(token)
    ]  # fmt: skip
    return not any(token.pos_ == "PROPN" for token in words)


def _is_capitalised(token: Token) -> bool:
    word = token.text
    return word[:1].isupper() and (len(word) == 1 or word[1:2].islower()) and word[:1].isalpha()


def _is_proper_noun(token: Token) -> bool:
    return token.pos_ == "PROPN" and _is_capitalised(token)


def _name_span(words: Span) -> tuple[int, int] | None:
    """Token range from the first to the last capitalised word, if the span is a name."""
    capitalised = [word for word in words if _is_capitalised(word)]
    if len(capitalised) < MIN_NAME_WORDS or not any(w.pos_ == "PROPN" for w in capitalised):
        return None
    if capitalised[-1].lower_ in ORGANISATION_WORDS:
        return None
    return capitalised[0].i, capitalised[-1].i + 1


def _coordinated_names(doc: Doc, start: int, end: int) -> list[tuple[int, int]]:
    """Capitalised word runs joined to a name by a conjunction or a comma."""
    found = []
    position = end
    while position < len(doc) and (doc[position].pos_ == "CCONJ" or doc[position].text == ","):
        run_end = position + 1
        while run_end < len(doc) and _is_capitalised(doc[run_end]):
            run_end += 1
        span = _name_span(doc[position + 1 : run_end])
        if span is None:
            break
        found.append(span)
        position = run_end
    return found


class Masker:
    """Replaces restricted data with tags. Loading takes a few seconds; reuse one instance."""

    def __init__(self, *, score_threshold: float = SCORE_THRESHOLD) -> None:
        engine = _InstalledSpacyEngine(
            models=[{"lang_code": code, "model_name": name} for code, name in SPACY_MODELS.items()],
            ner_model_configuration=NerModelConfiguration(
                model_to_presidio_entity_mapping=dict.fromkeys(PERSON_LABELS, PERSON),
                labels_to_ignore=list(IGNORED_LABELS),
            ),
        )
        engine.load()
        self._engine = engine
        registry = RecognizerRegistry(supported_languages=list(LANGUAGES))
        for language in LANGUAGES:
            for recognizer in _recognizers(language):
                registry.add_recognizer(recognizer)
        self._analyzer = AnalyzerEngine(
            registry=registry,
            nlp_engine=engine,
            supported_languages=list(LANGUAGES),
            default_score_threshold=score_threshold,
            context_aware_enhancer=LemmaContextAwareEnhancer(
                context_similarity_factor=0.35,
                min_score_with_context_similarity=0.4,
                context_prefix_count=6,
                context_suffix_count=2,
            ),
        )

    @staticmethod
    def identity() -> dict[str, str]:
        """What the masking result depends on; part of the index version."""
        packages = ["presidio-analyzer", "spacy", *SPACY_MODELS.values()]
        return {
            "rules": str(RULES_VERSION),
            "threshold": str(SCORE_THRESHOLD),
            **{package: version(package) for package in packages},
        }

    def find(self, text: str, language: Language) -> list[tuple[int, int, str]]:
        """Spans of restricted data in text of a known language.

        Returns ``(start, end, entity)`` tuples in text order, without overlaps.
        """
        if language not in SPACY_MODELS:
            msg = f"no masking model for language {language!r}"
            raise UnsupportedLanguageError(msg)
        return self._spans(text, (language,))

    def mask(self, text: str, language: Language) -> MaskedText:
        """The text with each span replaced by an unnumbered tag, such as ``[PERSON]``."""
        spans = self.find(text, language)
        masked = replace_spans(text, spans, lambda entity, _value: TAGS[entity])
        return MaskedText(text=masked, found=dict(Counter(e for _, _, e in spans)))

    def find_in_any_language(self, text: str) -> list[tuple[int, int, str]]:
        """Spans of restricted data found with the rules of every language, merged.

        For text whose language is unknown: the patterns behave the same in every language,
        and the name model of each language adds the names it finds. Returns
        ``(start, end, entity)`` tuples in text order, without overlaps.
        """
        return self._spans(text, LANGUAGES)

    def find_in_question(self, text: str) -> list[tuple[int, int, str]]:
        """Spans of restricted data in a user's question, whose language is not given.

        The name model of every language runs, as each small model misses names in short
        questions that another one finds. But they also take capitalised words of other
        languages for names: the French model reads the German "Wie werden Objekte" as a
        person. So when the language of the question is clear, a name that its own model tags
        without a single proper noun is dropped (ADR-0022). Patterns and titled names are kept
        as found.
        """
        if not text.strip():
            return []
        results = self._results(text, LANGUAGES)
        language = guess_language(text)
        if language is not None:
            tokens = self._engine.pipelines[language](text)
            results = [r for r in results if not _common_words_only(r, tokens)]
        return _merge(results)

    def _spans(self, text: str, languages: Iterable[Language]) -> list[tuple[int, int, str]]:
        if not text.strip():
            return []
        return _merge(self._results(text, languages))

    def _results(self, text: str, languages: Iterable[Language]) -> list[RecognizerResult]:
        entities = list(TAGS)
        return [
            result
            for language in languages
            for result in self._analyzer.analyze(text=text, language=language, entities=entities)
        ]


def replace_spans(
    text: str, spans: Iterable[tuple[int, int, str]], replacement: Callable[[str, str], str]
) -> str:
    """The text with each ``(start, end, entity)`` span, in text order, replaced by
    ``replacement(entity, value)``."""
    parts: list[str] = []
    position = 0
    for start, end, entity in spans:
        parts.extend((text[position:start], replacement(entity, text[start:end])))
        position = end
    parts.append(text[position:])
    return "".join(parts)


def _recognizers(language: Language) -> list[EntityRecognizer]:
    recognizers: list[EntityRecognizer] = [_NameRecognizer(language)]
    for entity, patterns in _PATTERNS.items():
        recognizers.append(
            PatternRecognizer(
                supported_entity=entity,
                name=f"{entity.lower()}_{language}",
                patterns=list(patterns),
                context=list(_CONTEXT.get(entity, ())),
                supported_language=language,
            )
        )
    return recognizers


def _merge(results: Sequence[RecognizerResult]) -> list[tuple[int, int, str]]:
    """Union of overlapping spans, each labelled by the most specific entity it contains."""
    merged: list[tuple[int, int, set[str]]] = []
    for result in sorted(results, key=lambda r: (r.start, -r.end)):
        if merged and result.start < merged[-1][1]:
            start, end, entities = merged[-1]
            merged[-1] = (start, max(end, result.end), entities | {result.entity_type})
        else:
            merged.append((result.start, result.end, {result.entity_type}))
    return [
        (start, end, next(e for e in PRIORITY if e in entities)) for start, end, entities in merged
    ]
