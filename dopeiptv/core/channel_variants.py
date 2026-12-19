"""Review variants of a TV station within one source's visible channels.

Only an explicit choice for this exact set of variants changes the list.
The list still contains real provider rows, without added fields. No Qt,
stream lookups, health checks or changes to playback and failover.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

from . import safe_json
from .guide_match import COUNTRIES, QUALITY, TEXT_MAX
from .guide_rows import section_heading

MAX_CHOICES = 2000
_STORED_MAX = 512 * 1024
_STREAM = re.compile(r"[A-Za-z0-9_-]{1,64}")
_KEY = re.compile(r"[a-f0-9]{64}")
# Keep bare channel numbers, punctuation, country and time markers.
_SUFFIXES = (QUALITY - {"720", "1080"}) | {"backup", "h.264", "h.265", "2160p"}


@dataclass(frozen=True)
class Group:
    """A proposal in list order. Without a provider guide the name alone matched."""

    key: str
    name: str
    rows: tuple[dict, ...]
    manual_only: bool


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, separators=(",", ":")).encode()).hexdigest()


def _text(value: object) -> str:
    """Bound each provider field. Reject malformed data instead of matching on a prefix."""
    if value is None:
        return ""
    if type(value) is int and value.bit_length() <= 128:
        return str(value)
    if isinstance(value, str) and len(value) <= TEXT_MAX:
        return value.strip()
    raise ValueError


def _word(token: str) -> str:
    if (token[0], token[-1]) in (("[", "]"), ("(", ")")):
        token = token[1:-1]
    return token.casefold()


def _station(name: str) -> str:
    """Remove whole trailing quality words, including just before a country."""
    words = name.split()
    country = ""
    while words:
        last = _word(words[-1])
        if last in _SUFFIXES:
            words.pop()
            if last == "hd" and words and _word(words[-1]) == "full":
                words.pop()
            if words and words[-1] in ("-", "|"):
                words.pop()
        elif len(words) > 1 and not country and last in COUNTRIES:
            country = words.pop()
        else:
            break
    if not words:
        return ""
    if country:
        words.append(country)
    return " ".join(words)


def _identity(row: dict, station: str) -> tuple:
    # Provider guide id and any override must both agree. A manual mapping
    # to the same guide does not make different provider ids compatible.
    guide = _text(row.get("epg_channel_id"))
    own = _text(row.get("_epg_own", guide))
    shift = _text(row.get("tvg_shift")) or "0"
    if not re.fullmatch(r"[+-]?[0-9]{1,5}", shift) or abs(int(shift)) > 86400:
        raise ValueError
    fields = tuple(_text(row.get(field)) for field in (
        "_xs", "source_id", "source", "playlist_id", "category_id", "category_name",
        "language", "lang", "tvg_language", "tvg-language", "audio_language",
        "country", "tvg_country", "tvg-country", "region",
    ))
    return own, guide, station.casefold(), int(shift), fields


def candidates(rows: list[dict]) -> list[Group]:
    """Group only visible, unambiguous rows of one source, in first-seen order."""
    counts: Counter[str] = Counter()
    stations: Counter[str] = Counter()
    prepared = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            sid = _text(row.get("stream_id"))
            if not _STREAM.fullmatch(sid):
                continue
            counts[sid] += 1
            if (row.get("_header") or row.get("stream_type") not in (None, "", "live")
                    or sid != str(row["stream_id"]) or not isinstance(row.get("name"), str)):
                continue
            name = " ".join(_text(row["name"]).split())
            station = _station(name)
            if not station or "://" in name:
                continue
            stations[station.casefold()] += 1
            prepared.append((sid, name, station, row))
        except ValueError:
            continue

    # Most stations have no variant. Inspect headings and the full provider
    # metadata only for repeated names, still in the source's list order.
    buckets: dict[tuple, list[tuple[str, str, dict]]] = {}
    for sid, name, station, row in prepared:
        if stations[station.casefold()] < 2:
            continue
        if (not any(c.isalnum() for c in station) or section_heading(name) is not None
                or section_heading(station) is not None):
            continue
        try:
            identity = _identity(row, station)
        except ValueError:
            continue
        buckets.setdefault(identity, []).append((sid, name, row))

    result = []
    for identity, members in buckets.items():
        if len(members) < 2 or any(counts[sid] != 1 for sid, _, _ in members):
            continue
        # A provider may reuse a stream id or swap labels. Changing the
        # reviewed lineup then requires fresh consent; reordering it does not.
        lineup = sorted((sid, name.casefold()) for sid, name, _ in members)
        result.append(Group(_digest((identity, lineup)), _station(members[0][1]),
                            tuple(row for _, _, row in members), manual_only=not identity[0]))
    return result


def collapse(rows: list[dict], choices: dict[str, str],
             grouped: dict[str, Group] | None = None, *,
             groups: list[Group] | None = None) -> list[dict]:
    """Show the chosen row at the first variant's place, leaving real rows intact.

    Pass groups only when already computed for these very rows. If supplied,
    grouped receives the applied groups by preferred stream id for the UI.
    """
    if grouped is not None:
        grouped.clear()
    if not choices:
        return rows
    # Never reintroduce a filtered channel through an earlier review.
    visible = {id(row) for row in rows} if groups is not None else None
    replacements: dict[int, dict | None] = {}
    for group in candidates(rows) if groups is None else groups:
        sid = choices.get(group.key)
        if not sid:
            continue
        if visible is not None and any(id(r) not in visible for r in group.rows):
            continue
        chosen = next((r for r in group.rows if str(r["stream_id"]) == sid), None)
        if chosen is None:
            continue
        replacements[id(group.rows[0])] = chosen
        for row in group.rows[1:]:
            replacements[id(row)] = None
        if grouped is not None:
            grouped[sid] = group
    if not replacements:
        return rows
    return [shown for row in rows if (shown := replacements.get(id(row), row)) is not None]


def _clean(value: object) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    result = {}
    for key, sid in value.items():
        if (isinstance(key, str) and _KEY.fullmatch(key)
                and isinstance(sid, str) and _STREAM.fullmatch(sid)):
            result[key] = sid
            if len(result) == MAX_CHOICES:
                break
    return result


def _setting(source_id: str) -> str:
    # The leading underscore keeps these local choices out of full backups
    # (backup.covered). profiles.OWN_FAMILIES still separates the viewers.
    return "_channel_variants_" + _digest(source_id)


def load(settings: Any, source_id: str) -> dict[str, str]:
    """Read this source's choices from the profile's settings."""
    if not source_id:
        return {}
    raw = settings.value(_setting(source_id), "")
    if not isinstance(raw, str) or not raw or len(raw) > _STORED_MAX:
        return {}
    try:
        return _clean(safe_json.loads(raw))
    except ValueError:
        return {}


def save(settings: Any, source_id: str, choices: dict[str, str]) -> None:
    """Keep only group digests and preferred stream ids, never the channel rows."""
    if source_id:
        settings.setValue(_setting(source_id), json.dumps(_clean(choices)))
