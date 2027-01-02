"""The words that the headings of the player's settings and the scripts'
language are written in: Swedish or English, whatever language the app
speaks (``written``) - a text or a script means the same everywhere. All that
explains them is i18n.py's, in every language.
"""
from __future__ import annotations

import re
from typing import Iterable

from ..i18n import current_language, tr


def written(sv: str, en: str) -> str:
    """How something a person writes is shown: in Swedish to one who has the
    app in Swedish, else in English. Never for words that explain."""
    return sv if current_language() == "sv" else en


def lines_of(text: str) -> list[str]:
    """*text*'s lines as the editor shows them. ``str.splitlines`` ends a
    line at signs that show nothing there too (a next-line, a form feed): a
    command could stand in what looks like a comment."""
    lines = re.split(r"\r\n|[\r\n\u2028\u2029]", text)
    return lines if lines[-1] else lines[:-1]


def either(words: Iterable[str]) -> str:
    """*words* with "or" between."""
    first, *rest = words
    for word in rest:
        first = tr("own_or", one=first, other=word)
    return first


def nearest(word: str, known: Iterable[str]) -> str:
    """The one of *known* that *word* most likely was meant to be, or ""."""
    from difflib import get_close_matches
    found = get_close_matches(word[:60].lower(), list(known), 1, 0.6)
    return found[0] if found else ""


def did_you_mean(word: str, known: Iterable[str]) -> str:
    near = nearest(word, known)
    return " " + tr("own_near", word=near) if near else ""
