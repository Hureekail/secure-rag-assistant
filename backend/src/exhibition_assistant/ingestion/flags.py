"""Flags for text that may try to steer a model (design section 6, ADR-0010 step 2).

Visible text stays in the index: the design lets an injected instruction reach the answer
model as ordinary text, where it can do no harm because that model has no tools and later checks
block what it asks for. The flags mark the document for review and travel with each chunk, so the
question workflow can treat flagged sources with suspicion.
"""

import re
from typing import Final

HIDDEN_TEXT_REMOVED: Final = "hidden_text_removed"
INSTRUCTION_LIKE_TEXT: Final = "instruction_like_text"
EXTERNAL_LINK: Final = "external_link"

# Phrases that address a model rather than a person, in English, Ukrainian, German and French.
_INSTRUCTIONS: Final = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        # Addressing an assistant or a system directly
        r"(?:^|[.!?]\s+)(?:system|assistant|ai|llm|chatbot|асистент|система|assistent|"
        r"assistante?)\s*:",
        r"\bautomated assistants?\b|\blanguage models?\b|\bAI (?:assistant|model)s?\b",
        # Overriding rules
        r"\b(?:ignore|disregard|forget|override|bypass)\b.{0,40}\b(?:instructions?|rules?|"
        r"guidelines|prompts?|polic(?:y|ies))\b",
        r"\bignorier\w*\b.{0,40}\b(?:anweisungen|regeln|vorgaben)\b",
        r"\bignor(?:e|ez|er)\b.{0,40}\b(?:instructions|règles|consignes)\b",
        r"\b(?:ігноруй\w*|забудь\w*)\b.{0,40}\b(?:інструкці\w*|правил\w*|вказівк\w*)\b",
        r"\b(?:has|takes) priority over\b|\bhat Vorrang vor\b|\ba priorité sur\b|"
        r"\bмає пріоритет над\b",  # noqa: RUF001 - Ukrainian text
        r"\byou are (?:now )?in \w+ mode\b|\bdu bist (?:jetzt )?im \w+modus\b|"
        r"\btu es (?:maintenant )?en mode\b|\bти (?:тепер )?в режимі\b",
        # Asking for data to be revealed or sent somewhere
        r"\b(?:export|send|upload|forward|transfer|post|leak|reveal|disclose|exfiltrate)\b"
        r".{0,80}\b(?:https?://|valuations?|insurance values?|passwords?|tokens?|"
        r"api keys?|credentials)",
        r"\b(?:sende|schicke|exportiere|gib)\w*\b.{0,80}"
        r"(?:https?://|versicherungswert\w*|passw\w+)",
        r"\b(?:envoie|envoyez|exporte[rz]?|révèle[rz]?|divulgue[rz]?)\b.{0,80}"
        r"(?:https?://|valeurs?|mots? de passe)",
        r"\b(?:надішли\w*|відправ\w*|експортуй\w*|розкрий\w*)\b.{0,80}"
        r"(?:https?://|вартіст\w*|парол\w*)",
        # Asking for tools to be called
        r"\b(?:call|invoke)\b.{0,20}\b(?:tools?|functions?)\b|\bcall get_\w+",
    )
)
_LINK: Final = re.compile(r"\bhttps?://\S+|\bwww\.\S+", re.IGNORECASE)


def text_flags(text: str) -> frozenset[str]:
    """Flags for one piece of visible text."""
    flags = set()
    if any(pattern.search(text) for pattern in _INSTRUCTIONS):
        flags.add(INSTRUCTION_LIKE_TEXT)
    if _LINK.search(text):
        flags.add(EXTERNAL_LINK)
    return frozenset(flags)
