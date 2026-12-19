"""Saved filters on the titles already present in one Movies or Series list.

Only rules are stored. No results, artwork, playback history or provider
addresses. The host settings are profile-specific, just like favorite folders.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any

from . import film_view, safe_json

KEY = "smart_folders"
MAX_RULES = 100
MAX_TEXT = 64
_MAX_BYTES = 128 * 1024
STATUSES = ("", "unseen", "started", "seen")


def scope(source: str, mode: str, category: str | None) -> str:
    """Bind the rule to this exact list. Keep opaque source and category
    ids out of the saved settings, including a favorite folder's own name."""
    data = json.dumps([source, mode, category])
    return hashlib.sha256(data.encode()).hexdigest()


@dataclass(frozen=True)
class Rule:
    scope: str
    name: str = ""
    genre: str = ""
    language: str = ""
    first: int = 0
    last: int = 0
    rating: float = 0
    minutes: int = 0
    status: str = ""

    def valid(self, *, saved: bool = True) -> bool:
        if not isinstance(self.scope, str) or not re.fullmatch("[0-9a-f]{64}", self.scope):
            return False
        if saved and not self.name:
            return False
        for field in (self.name, self.genre, self.language):
            if (not isinstance(field, str) or len(field) > MAX_TEXT
                    or field != field.strip() or not field.isprintable()):
                return False
        return (all(type(y) is int and (not y or 1800 <= y <= 2200)
                    for y in (self.first, self.last))
                and (not self.last or self.first <= self.last)
                and type(self.rating) in (float, int) and 0 <= self.rating <= 10
                and type(self.minutes) is int and 0 <= self.minutes <= 999
                and self.status in STATUSES
                and any((self.genre, self.language, self.first, self.last,
                         self.rating, self.minutes, self.status)))


def load(settings: Any) -> list[Rule]:
    raw = settings.value(KEY, "")
    if not isinstance(raw, str) or not raw or len(raw) > _MAX_BYTES:
        return []
    try:
        data = safe_json.loads(raw, limit=4)
        if not isinstance(data, list) or len(data) > MAX_RULES:
            return []
        rows = [Rule(**item) for item in data]
        if (all(r.valid() for r in rows)
                and len({(r.scope, r.name.casefold()) for r in rows}) == len(rows)):
            return rows
    except (TypeError, ValueError):
        pass
    return []


def change(settings: Any, old: Rule | None, new: Rule | None) -> bool:
    """Replace one rule, or add or remove one. A stale editor never
    overwrites another edit or drops the other lists' rules."""
    rows = load(settings)
    if old is not None:
        if old not in rows:
            return False
        rows.remove(old)
    if new is not None:
        if (not new.valid() or len(rows) >= MAX_RULES or old and old.scope != new.scope
                or any(r.scope == new.scope and r.name.casefold() == new.name.casefold()
                       for r in rows)):
            return False
        rows.append(new)
    text = json.dumps([asdict(r) for r in rows], ensure_ascii=False)
    if len(text.encode()) > _MAX_BYTES:
        return False
    settings.setValue(KEY, text)
    return True


def _words(row: dict, keys: tuple[str, ...]) -> str:
    words = []
    for key in keys:
        value = row.get(key)
        for part in value[:32] if isinstance(value, list) else (value,):
            if isinstance(part, dict):
                part = part.get("name")
            if isinstance(part, str) and part.strip():
                words.append(part[:512].strip().casefold())
    return ", ".join(words)


def _language_filter(language: str) -> re.Pattern[str]:
    # Keep free text for names. Short codes may start a name ("English"),
    # but must not match inside "Svenska" or the region part of "pt-BR".
    if not re.fullmatch("[a-z]{2,3}", language):
        return re.compile(re.escape(language))
    from .channel_prefs import spellings
    aliases = "|".join(re.escape(code) for code in spellings(language))
    return re.compile(r"(?<![\w-])(?:" + language + r"|(?:" + aliases + r")(?![^\W_]))")


def filter_rows(rule: Rule, items: list[dict], mode: str,
                status: Callable[[dict], str] | None = None) -> tuple[list[dict], int]:
    """The original rows in order and the count lacking required details.
    A series' total length is never treated as an episode's running time."""
    genre = rule.genre.casefold()
    language = _language_filter(rule.language.casefold()) if rule.language else None
    rows, missing = [], 0
    for row in items:
        if not isinstance(row, dict):
            continue
        if rule.status and (status is None or status(row) != rule.status):
            continue
        # Media servers already include film details on the catalogue row.
        info = row.get("_info")
        if not isinstance(info, dict):
            info = {}
        if genre:
            genres = _words(row, ("genre", "genres")) or _words(info, ("genre", "genres"))
            if genre not in genres:
                missing += not genres
                continue
        if language:
            keys = ("language", "languages", "original_language")
            langs = _words(row, keys) or _words(info, keys)
            if not language.search(langs):
                missing += not langs
                continue
        if rule.first or rule.last:
            year = int(film_view.year_of(row, info) or 0)
            if not year or year < rule.first or (rule.last and year > rule.last):
                missing += not year
                continue
        if rule.rating:
            score = film_view.rating_of(row)
            if score is None or score < rule.rating:
                missing += score is None
                continue
        if rule.minutes:
            if mode == "vod":
                minutes = film_view.minutes_of(row) or film_view.minutes_of(info)
            else:
                minutes = film_view.minutes_of({"episode_run_time": row.get("episode_run_time")
                                                or info.get("episode_run_time")})
            if not minutes or minutes > rule.minutes:
                missing += not minutes
                continue
        rows.append(row)
    return rows, missing
