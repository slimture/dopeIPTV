"""Profile-local sport preferences and matching of guide titles. No network or Qt."""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from functools import cached_property
from typing import Any

from . import safe_json
from .genres import fold

MAX_WATCHES = 40
MAX_TERM = 80
_KEY = "sport_watch"
_WORDS = re.compile(r"[^\W_]+")
_UNSPACED = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\u0e00-\u0e7f]")


@dataclass(frozen=True)
class Watch:
    term: str
    kind: str = "team"
    remind: bool = False
    record: bool = False
    extra: int = 0
    extend: bool = False

    @cached_property
    def needle(self) -> str:
        # Keep the normalized name for this scan, never in a process-wide
        # cache that outlives the profile.
        key = _words(self.term)
        return key if not key or _UNSPACED.search(key) else f" {key} "


@dataclass(frozen=True)
class Preferences:
    watches: tuple[Watch, ...] = ()
    spoilers: bool = False


def _words(text: str) -> str:
    return " ".join(_WORDS.findall(fold(text)))


def valid(prefs: Preferences) -> bool:
    if (not isinstance(prefs, Preferences) or not isinstance(prefs.watches, tuple)
            or len(prefs.watches) > MAX_WATCHES or type(prefs.spoilers) is not bool):
        return False
    seen: set[str] = set()
    for w in prefs.watches:
        if (not isinstance(w, Watch) or w.kind not in ("team", "league")
                or not isinstance(w.term, str) or not 2 <= len(w.term) <= MAX_TERM
                or w.term.strip() != w.term or not w.term.isprintable()
                or type(w.extra) is not int or not 0 <= w.extra <= 120
                or any(type(v) is not bool for v in (w.remind, w.record, w.extend))):
            return False
        key = _words(w.term)
        if len(key.replace(" ", "")) < 2 or key in seen:
            return False
        seen.add(key)
    return True


def load(settings: Any) -> Preferences:
    if settings is None:
        return Preferences()
    raw = settings.value(_KEY, "")
    if not isinstance(raw, str) or not raw or len(raw) > 65536:
        return Preferences()
    try:
        data = safe_json.loads(raw)
        if not isinstance(data, dict) or data.get("version") != 1:
            return Preferences()
        rows = data.get("watches")
        if not isinstance(rows, list) or len(rows) > MAX_WATCHES:
            return Preferences()
        prefs = Preferences(tuple(Watch(**row) for row in rows), data.get("spoilers", False))
        if valid(prefs):
            return prefs
    except (ValueError, TypeError):
        pass
    return Preferences()


def save(settings: Any, prefs: Preferences) -> bool:
    if settings is None or not valid(prefs):
        return False
    try:
        settings.setValue(_KEY, json.dumps(dict(version=1, **asdict(prefs))))
    except (ValueError, TypeError, RuntimeError, OSError):
        return False
    return True


def _fields(entry: dict) -> tuple[str, ...]:
    # Boundaries prevent a team name matching part of another word. Some
    # scripts routinely write adjacent names without intervening spaces.
    return tuple(f" {_words(value[:1024])} " for key in ("title", "subtitle")
                 if isinstance(value := entry.get(key), str) and value)


def matching(entry: dict, watches: tuple[Watch, ...]) -> tuple[Watch, ...]:
    if not watches:
        return ()
    fields = _fields(entry)
    return tuple(w for w in watches if w.needle and any(w.needle in f for f in fields))


def matches(entry: dict, query: str) -> bool:
    query = query.strip()
    return not query or (len(query) <= MAX_TERM and bool(matching(entry, (Watch(query),))))


def hidden_entry(entry: dict, label: str) -> dict:
    """Whitelist the clock only. Descriptions, icons and IDs can include scores."""
    return {"title": label, **{k: entry[k] for k in ("start_timestamp", "stop_timestamp")
                              if k in entry}}
