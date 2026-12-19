"""Ephemeral recommendations from one profile's visible movie or series list."""
from __future__ import annotations

import heapq
import re
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from .genres import fold
from .num import number

_SPLIT = re.compile(r"[,/|;·]")
_UNKNOWN = frozenset({"", "-", "n/a", "n.a.", "unknown", "none", "null", "na", "other"})
_FIELDS = {"genre": 3, "director": 4, "category": 1}


@dataclass(frozen=True)
class Tip:
    row: dict
    reason: str
    label: str


def _id(value: object) -> str:
    if type(value) is int and 0 <= value < 2**64:
        return str(value)
    if isinstance(value, str) and len(value) <= 128 and value.isprintable():
        return value.strip()
    return ""


def _identity(row: dict, mode: str) -> str:
    if mode == "series":
        return _id(row.get("series_id"))
    if mode == "vod" and row.get("stream_type") not in ("live", "radio", "created_live"):
        return _id(row.get("stream_id"))
    return ""


def _field(value: object) -> str:
    if isinstance(value, str) and len(value) <= 400 and value.strip().casefold() not in _UNKNOWN:
        return value
    return ""


def _tags(row: dict, categories: bool = True) -> dict[tuple[str, str], str]:
    got: dict[tuple[str, str], str] = {}
    info = row.get("_info")
    for kind in ("genre", "director"):
        field = _field(row.get(kind))
        if not field and isinstance(info, dict):
            field = _field(info.get(kind))
        if not field:
            continue
        for part in _SPLIT.split(field, 8):
            text = part.strip()
            if 2 <= len(text) <= 60 and text.isprintable() and text.casefold() not in _UNKNOWN:
                got[kind, fold(text)] = text
    category = _id(row.get("category_id"))
    if categories and category not in ("", "0", "-1"):
        got["category", category] = ""
    return got


def _signals(rows: Iterable[dict], mode: str, source: str) -> set[str]:
    ids = set()
    for row in rows:
        if not isinstance(row, dict) or row.get('_xs') not in (source, None, ''):
            continue
        if mode == "vod" and row.get("_kind") in ("movie", "vod"):
            ids.add(_id(row.get("_key")) or _identity(row, mode))
        elif mode == "series" and row.get("_kind") == "episode":
            ctx = row.get("_series_ctx")
            if isinstance(ctx, dict) and ctx.get('_xs') in (source, None, ''):
                ids.add(_identity(ctx, mode))
    return ids - {""}


def picks(rows: list, mode: str, favorites: list, history: list, resume: list,
          keep: Callable[[dict], bool], source: str, *,
          status: Callable[[dict], str] | None = None) -> list[Tip]:
    """Resolve signals by exact id against this list, never old names or metadata.

    A series counts once even if its episodes fill History. Ignore ambiguous
    ids. Category alone cannot distinguish titles in a single-category list.
    """
    if mode not in ("vod", "series") or not source:
        return []
    fav = {_identity(r, mode) for r in favorites
           if isinstance(r, dict) and r.get("_xs") in (source, None, "")} - {""}
    seen = _signals(history, mode, source)
    known = fav | seen | _signals(resume, mode, source)
    if not (fav or seen):
        return []
    unique: dict[str, dict | None] = {}
    categories: set[str] = set()
    for row in rows:
        if (not isinstance(row, dict) or row.get("_xs") not in (source, None, "")
                or not (key := _identity(row, mode)) or not keep(row)):
            continue
        unique[key] = None if key in unique else row
        if len(categories) < 2 and (cat := _id(row.get("category_id"))):
            categories.add(cat)
    weights: Counter[tuple[str, str]] = Counter()
    for key in fav | seen:
        if item := unique.get(key):
            for tag in _tags(item, len(categories) > 1):
                weights[tag] += 2 if key in fav else 1
    if not weights:
        return []

    def ranked() -> Iterable[tuple[int, int, Tip]]:
        for i, (key, item) in enumerate(unique.items()):
            if (not item or key in known or item.get("_played")
                    or number(item.get("_resume_pos"), 0.0) > 0
                    or number(item.get("_server_pos"), 0.0) > 0
                    or not (item.get("name") or item.get("title"))):
                continue
            tags = _tags(item, len(categories) > 1)
            score, best, reason, label = 0, 0, "", ""
            for tag, text in tags.items():
                points = _FIELDS[tag[0]] * min(weights[tag], 5)
                score += points
                if points > best:
                    best, reason, label = points, tag[0], text
            # A watched favourite still informs the ranking. Exclude
            # watched and started candidates before taking the best 100.
            if score and (status is None or status(item) == "unseen"):
                yield score, -i, Tip(item, reason, label)

    # Leave enough candidates for the UI to deduplicate display names.
    return [t for _, _, t in heapq.nlargest(100, ranked(), key=lambda p: p[:2])]
