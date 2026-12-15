"""A guess of the language a question is written in: English, Ukrainian, German or French.

There is no language model: Cyrillic letters mean Ukrainian, the only supported language that
uses them, and otherwise the guess is the language whose common short words (articles,
prepositions, question words, pronouns and auxiliary verbs) the text uses clearly more than
any other's. Four known languages are easy to tell apart this way, even in a short question.
When the words give no clear answer, such as in "And TR-1?" or a bare name, there is no guess
and callers do what they did without one (ADR-0022). The guess decides which language's grammar
judges the names that masking finds in a question, and the language of "I don't know".
"""

import re
from typing import Final

Language = str

# Placeholders such as [PERSON_1] stand for values, not for words of the question.
_TAG = re.compile(r"\[[A-Z]+(?:_\d+)?\]")
_WORD = re.compile(r"[^\W\d_]+")
_CYRILLIC = re.compile(r"[\u0400-\u04ff]")  # the Cyrillic block
_LATIN = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿ]")


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


_COMMON_WORDS: Final[dict[Language, frozenset[str]]] = {
    "en": _words(
        """
        a an the this that these those it its i you we they my your our their me us them
        and or but if of to in on at by for from with about into after before during
        is are was were be been being am do does did can could may might must should would will
        shall have has had not no how what which who whom whose when where why much many long
        often there here any all each every some
        """
    ),
    "de": _words(
        """
        der die das den dem des ein eine einen einem einer eines dieser diese dieses
        und oder aber wenn von vom zu zum zur im in an am auf aus für mit bei beim nach vor
        über unter während ohne gegen um ist sind war waren sein bin bist wird werden wurde
        wurden kann können darf dürfen muss müssen soll sollen will wollen hat haben hatte
        nicht kein keine wie was welche welcher welches welchen wer wen wem wann wo woher
        wohin warum wieso viel viele lange oft ich du wir ihr sie es er mein meine dein
        unser man sich noch auch schon dort hier
        """
    ),
    "fr": _words(
        """
        le la les l un une des du de d au aux ce cet cette ces et ou mais si à en dans
        sur sous pour par avec sans après avant pendant chez vers est sont était être
        été ai as avons avez ont peut peuvent doit doivent faut fait font va vont ne pas
        plus comment quel quelle quels quelles qui que qu quoi quand où pourquoi combien
        je tu il elle nous vous ils elles on me te se mon ma mes ton ta tes son sa ses
        notre votre leur leurs y
        """
    ),
}

# The winner needs at least this many common words, and twice as many as the runner-up.
_MIN_WORDS: Final = 1
_LEAD: Final = 2


def guess_language(text: str) -> Language | None:
    """The language of ``text``, or ``None`` when its words do not make it clear."""
    text = _TAG.sub(" ", text)
    cyrillic = len(_CYRILLIC.findall(text))
    if cyrillic and cyrillic >= len(_LATIN.findall(text)):
        return "uk"
    words = [word.lower() for word in _WORD.findall(text)]
    counts = sorted(
        ((sum(word in common for word in words), language)
         for language, common in _COMMON_WORDS.items()),
        reverse=True,
    )  # fmt: skip
    (best, language), (second, _) = counts[0], counts[1]
    if best >= _MIN_WORDS and best >= _LEAD * second:
        return language
    return None
