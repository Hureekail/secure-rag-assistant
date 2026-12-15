"""Characters that render as nothing but change what a reader or a model gets.

One list for every check: PDF extraction drops them, and the output check refuses answers that
hold them. Control characters are Unicode category Cc (C0, DEL and C1); each check says which
whitespace it keeps.
"""

import unicodedata
from typing import Final

# Zero-width spaces and joiners, direction marks and overrides, the byte order mark.
INVISIBLE: Final = frozenset(
    "\u200b\u200c\u200d\u200e\u200f\u2060\u2061\u2062\u2063\u2064\ufeff\u180e"
    "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
)


def is_control(character: str) -> bool:
    return unicodedata.category(character) == "Cc"
