"""The words of the player's own settings and scripts, in Swedish and
English: each said where it is used, ``say("svenska", "English")``. They are
long and still changing; the app's other languages show the English until
the words settle and move to i18n.py.
"""
from __future__ import annotations

from typing import Iterable

from ..i18n import current_language


def swedish() -> bool:
    return current_language() == "sv"


def say(sv: str, en: str) -> str:
    return sv if swedish() else en


def nearest(word: str, known: Iterable[str]) -> str:
    """The one of *known* that *word* most likely was meant to be, or ""."""
    from difflib import get_close_matches
    found = get_close_matches(word[:60].lower(), list(known), 1, 0.6)
    return found[0] if found else ""


def did_you_mean(word: str, known: Iterable[str]) -> str:
    near = nearest(word, known)
    return say(f' Menade du "{near}"?', f' Did you mean "{near}"?') if near else ""
