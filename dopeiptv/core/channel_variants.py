"""Review variants of a TV station within one source's visible channels.

Manual by default. Automatic choices are recalculated from local evidence
when the list is built. Only manual choices and exceptions are saved.
``candidates`` is strict and may group by itself. ``proposals`` looks further
and only ever suggests.
The list still contains real provider rows, without added fields. No Qt,
stream lookups, health checks or changes to playback and failover.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from . import safe_json
from .guide_match import COUNTRIES, QUALITY, TEXT_MAX, country_of
from .guide_rows import section_heading

MAX_CHOICES = 2000
MANUAL, PICTURE, STABLE, ORDER = "manual", "picture", "stable", "order"
MODES = (MANUAL, PICTURE, STABLE, ORDER)
SEPARATE = "!"  # Cannot be a stream id.
_STORED_MAX = 512 * 1024
_STREAM = re.compile(r"[A-Za-z0-9_-]{1,64}")
_KEY = re.compile(r"[a-f0-9]{64}")
_NO_GUIDE = frozenset(("", "0", "-", "null", "none", "n/a", "unknown"))
# Keep bare channel numbers, punctuation, country and time markers.
_SUFFIXES = (QUALITY - {"720", "1080"}) | {"backup", "h.264", "h.265", "2160p"}
_LINES = {"8k": 4320, "4k": 2160, "uhd": 2160, "2160p": 2160,
          "fullhd": 1080, "fhd": 1080, "1080i": 1080, "1080p": 1080,
          "hd": 720, "720p": 720, "sd": 576, "576p": 576, "576i": 576}
# Words a proposal looks past wherever they stand in a name.
_ASIDE = QUALITY | {"2160p", "1440p", "480p", "360p", "backup", "bkp", "repuesto", "respaldo",
                    "reserva", "reserve", "rezerva", "secours", "yedek"}
# A name shared by more rows than this is a placeholder, not a station.
PROPOSAL_MAX = 40
_RAISED = re.compile("[\u00b2\u00b3\u00b9\u02b0-\u02b8\u1d2c-\u1d6a\u1d9b-\u1dbf\u2070-\u207f\u2c7d]+")
_FLAG = re.compile("([\U0001f1e6-\U0001f1ff])([\U0001f1e6-\U0001f1ff])")
_SPLIT_WORDS = ((re.compile(r"\bfull[ _-]?hd\b"), "fhd"), (re.compile(r"\bultra[ _-]?hd\b"), "uhd"),
                (re.compile(r"\bh\.26([45])\b"), r"h26\1"))
_LEAD = re.compile(r"\W{0,3}\b([a-z]{2,5})\s{0,3}[\])|:\-\u2013\u2022]")
_BRACKETED = re.compile(r"[\[(|]\s{0,3}([a-z]{2,5})\s{0,3}(?:[\])|]|\Z)")
_MULTI = re.compile(r"[\[(]\s{0,3}multi(?:[ -]?(?:audio|sub))?\s{0,3}[\])]")
_SHIFTED = re.compile(r"([+-])\s{0,2}(?=\d{1,2}(?!\d))")
_ALIKE = {"uk": "gb", "usa": "us", "can": "ca", "aus": "au", "ger": "de", "deu": "de", "fra": "fr",
          "ita": "it", "esp": "es", "por": "pt", "bra": "br", "mex": "mx", "arg": "ar", "nor": "no",
          "swe": "se", "den": "dk", "dnk": "dk", "fin": "fi", "pol": "pl", "tur": "tr", "ind": "in",
          "pak": "pk", "arb": "ara"}


@dataclass(frozen=True)
class Group:
    """A proposal in list order. Without a provider guide the name alone matched.

    ``loose``: found by ``proposals`` - alike, and for a person to judge.
    """

    key: str
    name: str
    rows: tuple[dict, ...]
    manual_only: bool
    loose: bool = False


@dataclass(frozen=True)
class Observation:
    """Just the numeric facts the list can use. No error texts or addresses."""

    width: int = 0
    height: int = 0
    starts: int = 0
    fails: int = 0
    drops: int = 0
    pictures: int = 0

    @property
    def trouble(self) -> bool:
        return self.fails >= 2 or self.drops >= 2

    @property
    def stability(self) -> float:
        if self.trouble:
            return -(self.drops + self.fails) / max(self.starts, 1)
        if self.pictures >= 2:
            return self.pictures / (self.pictures + self.fails + self.drops)
        return 0


@dataclass
class Evidence:
    """A snapshot for a single source, already scoped to this viewer."""

    observations: dict[str, Observation] = field(default_factory=dict)
    order: dict[int, int] = field(default_factory=dict)

    def for_row(self, row: dict) -> Observation:
        return self.observations.get(str(row.get("stream_id")), _UNKNOWN)


_UNKNOWN = Observation()


def observation(info: dict, health: dict, now: float) -> Observation:
    """Require a complete frame size. Ignore stale or inconsistent counters."""
    def number(row: dict, key: str, limit: int) -> int:
        n = row.get(key)
        return n if type(n) is int and 0 < n <= limit else 0

    w, h = (number(info, k, 32768) for k in ("width", "height"))
    if not (w and h):
        w = h = 0
    starts, fails, drops, pictures = (number(health, k, 10**8)
                                      for k in ("starts", "fails", "drops", "ttff_n"))
    at = number(health, "at", 2**40)
    if (starts and at and 0 <= now - at <= 30 * 86400
            and max(fails, pictures) <= starts):
        return Observation(w, h, starts, fails, drops, pictures)
    return Observation(w, h)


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


def _parts(name: str) -> tuple[str, int, bool]:
    """Remove whole trailing quality words, including just before a country."""
    words = name.split()
    country = ""
    lines, backup = 0, False
    while words:
        last = _word(words[-1])
        if last in _SUFFIXES:
            words.pop()
            backup |= last == "backup"
            if last == "hd" and words and _word(words[-1]) == "full":
                words.pop()
                last = "fullhd"
            lines = max(lines, _LINES.get(last, 0))
            if words and words[-1] in ("-", "|"):
                words.pop()
        elif len(words) > 1 and not country and last in COUNTRIES:
            country = words.pop()
        else:
            break
    if not words:
        return "", 0, False
    if country:
        words.append(country)
    return " ".join(words), lines, backup


def _identity(row: dict, station: str, *, category: str | None = None) -> tuple:
    # Provider guide id and any override must both agree. A manual mapping
    # to the same guide does not make different provider ids compatible.
    guide = _text(row.get("epg_channel_id"))
    own = _text(row.get("_epg_own", guide))
    shift = _text(row.get("tvg_shift")) or "0"
    if not re.fullmatch(r"[+-]?[0-9]{1,5}", shift) or abs(int(shift)) > 86400:
        raise ValueError
    # In a cross-source comparison only, ids are source-local. Require
    # matching category names instead of comparing their numeric ids.
    prefix = ("_xs", "source_id", "source", "playlist_id", "category_id", "category_name")
    local = tuple(_text(row.get(key)) for key in prefix) if category is None else (category,)
    fields = local + tuple(_text(row.get(field)) for field in (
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
            station = _parts(name)[0]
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
        manual = any(g.casefold() in _NO_GUIDE for g in identity[:2])
        result.append(Group(_digest((identity, lineup)), _parts(members[0][1])[0],
                            tuple(row for _, _, row in members), manual_only=manual))
    return result


def _country(code: str) -> str:
    # Tuvalu's code is a word in every other station's name.
    return _ALIKE.get(code, code) if code in COUNTRIES and code != "tv" else ""


def _loose(name: str) -> tuple[str, str]:
    """A station's name as a person reads it, and the country it says.

    Case, accents, spaces, decoration, and the words for quality and backup
    are looked past wherever they stand. Every other word and number, "+1"
    and an unknown mark in brackets stay: they may be another station.
    """
    text = _RAISED.sub(lambda m: f" {m.group()} ", name)
    text = unicodedata.normalize("NFKC", text)[:2 * TEXT_MAX]
    text = _FLAG.sub(lambda m: "[" + "".join(chr(ord(c) - 0x1F1E6 + 97) for c in m.groups()) + "] ", text)
    shouted = {w.casefold() for w in re.findall(r"[A-Z]{2,5}", text.rstrip(" ])|*")[-5:])}
    # An accent on a Latin letter only: elsewhere a mark is its own letter.
    out: list[str] = []
    for c in unicodedata.normalize("NFKD", text.casefold()):
        if not ("\u0300" <= c <= "\u036f" and out and out[-1].isascii()):
            out.append(c)
    text = "".join(out)
    for pattern, word in _SPLIT_WORDS:
        text = pattern.sub(word, text)
    text = _MULTI.sub(" ", text)

    country = ""
    lead = _LEAD.match(text)
    if lead and _country(lead.group(1)) and any(c.isalpha() for c in text[lead.end():]):
        country, text = _country(lead.group(1)), text[lead.end():]
    for found in _BRACKETED.finditer(text):
        code = _country(found.group(1))
        if code and found.start() and (not country or code == country):
            country, text = code, text[:found.start()] + " " + text[found.end():]
            break

    # "TV -1" is an hour behind "TV 1", "TV-1" is that station.
    text = _SHIFTED.sub(lambda m: " plus" if m.group(1) == "+" else (
        " minus" if m.start() and text[m.start() - 1].isspace() and not m.group().endswith(" ") else " "),
        text).replace("+", " plus ").replace("&", " and ")
    words = []
    word = ""
    for i, c in enumerate(text):
        if c.isalnum() or unicodedata.category(c) in ("Mn", "Mc"):
            word += c
        elif c in "./" and word[-1:].isdigit() and text[i + 1:i + 2].isdigit():
            word += c
        elif word:
            words.append(word)
            word = ""
    if word:
        words.append(word)
    words = [w for w in words if w not in _ASIDE]
    if len(words) > 1 and not country and words[-1] in shouted and _country(words[-1]):
        country = _country(words.pop())
    # "TV 1 2" is not "TV 12".
    key = ""
    for word in words:
        key += ("_" if key[-1:].isdigit() and word[0].isdigit() else "") + word
    return key, country


def proposals(rows: list[dict], groups: list[Group],
              categories: Mapping[str, str] | None = None) -> list[Group]:
    """Further groups for a person to judge, never applied by themselves.

    ``groups`` is what ``candidates`` found in these rows. A proposal may
    hold one of those and more: names spelt another way, another category,
    another guide id. What contradicts itself is never proposed: two
    countries, time shifts, languages or regions. ``categories`` names the
    source's categories by id, where the rows do not.
    """
    categories = categories or {}
    counts = Counter(str(row.get("stream_id")) for row in rows if isinstance(row, dict))
    named: dict[str, list[tuple[str, str, str, dict]]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            sid = _text(row.get("stream_id"))
            if (not _STREAM.fullmatch(sid) or sid != str(row["stream_id"]) or counts[sid] != 1
                    or row.get("_header") or row.get("stream_type") not in (None, "", "live")
                    or not isinstance(row.get("name"), str)):
                continue
            name = " ".join(_text(row["name"]).split())
            if not name or "://" in name:
                continue
            key, country = _loose(name)
        except ValueError:
            continue
        if key:
            named.setdefault(key, []).append((sid, name, country, row))

    within = {id(row): group.key for group in groups for row in group.rows}
    result = []
    for key, members in named.items():
        if not 1 < len(members) <= PROPOSAL_MAX:
            continue
        kinds: dict[tuple, dict[str, list[tuple[str, str, dict]]]] = {}
        for sid, name, country, row in members:
            if section_heading(name) is not None:
                continue
            try:
                identity = _identity(row, key)
                if not country:
                    raw = _text(row.get("category_name")) or categories.get(str(row.get("category_id")), "")
                    country = _country(country_of(raw)) or _country(country_of(name))
                if not country:
                    country = _country(identity[1].casefold().rpartition(".")[2]) if "." in identity[1] else ""
            except ValueError:
                continue
            # The source, the time shift and the marked language and region.
            kind = (identity[3], identity[4][:4], identity[4][6:])
            kinds.setdefault(kind, {}).setdefault(country, []).append((sid, name, row))
        for kind, countries in kinds.items():
            # A name without a country joins the only one there is.
            if len(countries) == 2 and "" in countries:
                countries = {"": [m for part in countries.values() for m in part]}
            for part in countries.values():
                units = {within.get(id(row), sid) for sid, _, row in part}
                if len(units) < 2:
                    continue
                if len(countries) == 1:
                    place = {id(m[3]): i for i, m in enumerate(members)}
                    part = sorted(part, key=lambda m: place[id(m[2])])
                lineup = sorted((sid, name.casefold(), *(str(row.get(k)) for k in (
                    "category_id", "category_name", "epg_channel_id"))) for sid, name, row in part)
                result.append(Group(_digest(("loose", kind, lineup)), _parts(part[0][1])[0] or part[0][1],
                                    tuple(row for _, _, row in part), manual_only=True, loose=True))
    return result


def automatic(group: Group, mode: str) -> bool:
    return mode in (PICTURE, STABLE, ORDER) and not group.manual_only


def recommend(group: Group, mode: str, evidence: Evidence) -> str:
    """Choose one real row. HEVC says nothing about the picture size.

    Prefer alternatives to repeatedly failing streams even in
    picture mode. With no observations, compare advertised sizes only.
    """
    def rank(row: dict) -> tuple[float, ...]:
        seen = evidence.for_row(row)
        _, lines, backup = _parts(row["name"])
        quality = seen.height or lines
        order = -evidence.order.get(id(row), 0)
        stable = seen.stability
        if mode == ORDER:
            return (order, -int(backup), quality, stable) if evidence.order else (0,)
        if mode == STABLE:
            return stable, quality, -int(backup), order
        return -int(seen.trouble), quality, stable, -int(backup), order

    return str(max(group.rows, key=rank)["stream_id"])


@dataclass(frozen=True)
class SourceRow:
    """A visible Every source row with its original metadata, never a URL lookup."""

    priority: int
    source_name: str
    category: str
    original: dict
    shown: dict
    guide_delay: int


def compare(rows: Iterable[SourceRow]) -> tuple[list[Group], Evidence, dict[str, dict]]:
    """Strict cross-source matches for explicit play, never saved as groups.

    Category ids and stream ids are local to a provider. Compare category
    names and issue a temporary key per row for the dialog. Only the exact
    displayed object, retained separately, can be passed back to Play.
    """
    counts: Counter[tuple[int, str]] = Counter()
    buckets: dict[tuple, list[tuple[str, SourceRow]]] = {}
    for member in rows:
        row = member.original
        try:
            sid = _text(row.get("stream_id"))
            if not _STREAM.fullmatch(sid) or sid != str(row["stream_id"]):
                continue
            counts[member.priority, sid] += 1
            if not isinstance(row.get("name"), str) or type(member.guide_delay) is not int:
                continue
            name = _text(row["name"])
            station = _parts(name)[0]
            # M3U supplies the group on the row, Xtream often only in
            # the category list. When both say, the two must agree.
            raw = _text(row.get("category_name")).casefold()
            category = _text(member.category).casefold() or raw
            if raw and raw != category:
                continue
            if (not category or not station or "://" in name or not any(c.isalnum() for c in station)
                    or row.get("_header") or row.get("stream_type") not in (None, "", "live")
                    or section_heading(name) is not None or section_heading(station) is not None):
                continue
            # Compare the source's guide adjustment in addition to the
            # channel's own tvg-shift. Neither cancels the other.
            identity = _identity(row, station, category=category) + (member.guide_delay,)
        except ValueError:
            continue
        if any(g.casefold() in _NO_GUIDE for g in identity[:2]):
            continue
        buckets.setdefault(identity, []).append((sid, member))

    groups: list[Group] = []
    evidence = Evidence()
    actual: dict[str, dict] = {}
    for members in buckets.values():
        if len(members) < 2 or len({m.priority for _, m in members}) < 2:
            continue
        if any(counts[m.priority, sid] > 1 for sid, m in members):
            continue
        options = []
        for _, member in members:
            key = f"row{len(actual)}"
            actual[key] = member.shown
            option = {"name": member.original["name"], "stream_id": key,
                      "_variant_source": member.source_name}
            options.append(option)
            evidence.order[id(option)] = member.priority
        groups.append(Group(str(len(groups)), _parts(options[0]["name"])[0], tuple(options), False))
    return groups, evidence, actual


def checks(rows: list[dict], groups: list[Group], evidence: Evidence) -> dict[str, list[dict]]:
    """No cache misses or network failures inferred from an empty image cache.

    Different images in a matched group merit a look, but a logo shared
    across stations is common. A quality label is a minimum except SD.
    """
    def logo(row: dict) -> str:
        raw = row.get("stream_icon")
        if isinstance(raw, str) and len(raw) <= 8192:
            return raw.strip().partition("?")[0].partition("#")[0]
        return ""

    different: set[int] = set()
    for group in groups:
        if not group.manual_only and len({logo(r) for r in group.rows} - {""}) > 1:
            different.update(id(r) for r in group.rows)
    result: dict[str, list[dict]] = {k: [] for k in ("logo_none", "logo_check", "playback", "size")}
    for row in rows:
        icon = logo(row)
        raw = row.get("stream_icon")
        if not raw or (isinstance(raw, str) and len(raw) <= 8192 and not raw.strip()):
            result["logo_none"].append(row)
        elif (id(row) in different or not icon.lower().startswith(("https://", "http://", "file://", "/"))
              or icon.endswith("://")):
            result["logo_check"].append(row)
        seen = evidence.for_row(row)
        if seen.trouble:
            result["playback"].append(row)
        name = row.get("name")
        if seen.height and isinstance(name, str) and len(name) <= TEXT_MAX:
            lines = _parts(name)[1]
            if (lines == 576 and seen.height >= 720) or (lines >= 720 and seen.height < lines):
                result["size"].append(row)
    return result


def collapse(rows: list[dict], choices: dict[str, str],
             grouped: dict[str, Group] | None = None, *,
             groups: list[Group] | None = None, mode: str = MANUAL,
             evidence: Evidence | None = None) -> list[dict]:
    """Show the chosen row at the first variant's place, leaving real rows intact.

    Pass groups only when already computed for these very rows. If supplied,
    grouped receives the applied groups by preferred stream id for the UI.
    """
    if grouped is not None:
        grouped.clear()
    if not choices and mode == MANUAL:
        return rows
    evidence = evidence or Evidence()
    # Never reintroduce a filtered channel through an earlier review.
    visible = {id(row) for row in rows} if groups is not None else None
    replacements: dict[int, dict | None] = {}
    # An approved proposal holds the strict group it grew from: it goes first.
    for group in sorted(candidates(rows) if groups is None else groups, key=lambda g: not g.loose):
        sid = choices.get(group.key)
        if sid is None and automatic(group, mode):
            sid = recommend(group, mode, evidence)
        if not sid or sid == SEPARATE:
            continue
        if visible is not None and any(id(r) not in visible for r in group.rows):
            continue
        chosen = next((r for r in group.rows if str(r["stream_id"]) == sid), None)
        if chosen is None or any(id(r) in replacements for r in group.rows):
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
                and isinstance(sid, str) and (sid == SEPARATE or _STREAM.fullmatch(sid))):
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


def load_mode(settings: Any, source_id: str) -> str:
    mode = settings.value(_setting(source_id) + "_mode", MANUAL) if source_id else MANUAL
    return mode if isinstance(mode, str) and mode in MODES else MANUAL


def save_mode(settings: Any, source_id: str, mode: str) -> None:
    if source_id and mode in MODES:
        settings.setValue(_setting(source_id) + "_mode", mode)
