"""Fixed texts the server writes itself, in the four supported languages.

They follow the language of the question when it is clear (ADR-0022), and otherwise the
browser's ``Accept-Language`` header, which the browser sends with every request; English is the
last fallback. Answers written by the model follow the language of the question too.
"""

from typing import Final

LANGUAGES: Final = ("en", "uk", "de", "fr")
DEFAULT_LANGUAGE: Final = "en"

NO_ANSWER_TEXT: Final = {
    "en": "I don't know. The documents and records available to you do not answer this question.",
    "uk": "Я не знаю. Документи та записи, доступні вам, не відповідають на це питання.",
    "de": (
        "Das weiß ich nicht. Die Dokumente und Datensätze, auf die Sie Zugriff haben, "
        "beantworten diese Frage nicht."
    ),
    "fr": (
        "Je ne sais pas. Les documents et les fiches auxquels vous avez accès ne répondent pas "
        "à cette question."
    ),
}

_MAX_ENTRIES: Final = 20


def pick_language(accept_language: str | None) -> str:
    """The supported language the client prefers most, from an ``Accept-Language`` header."""
    if not accept_language:
        return DEFAULT_LANGUAGE
    ranked: list[tuple[float, int, str]] = []
    for position, entry in enumerate(accept_language.split(",")[:_MAX_ENTRIES]):
        tag, _, parameters = entry.strip().partition(";")
        language = tag.strip().split("-")[0].lower()
        weight = 1.0
        for parameter in parameters.split(";"):
            name, _, value = parameter.strip().partition("=")
            if name.strip() == "q":
                try:
                    weight = float(value)
                except ValueError:
                    weight = 0.0
        if language in LANGUAGES and weight > 0:
            ranked.append((-weight, position, language))
    return min(ranked)[2] if ranked else DEFAULT_LANGUAGE
