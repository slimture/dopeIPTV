"""A source's channels matched to the guide channels the person already has
- the source's own guide, the guides they added (an XMLTV address, Schedules
Direct) - for the channels the guide does not find by itself. No Qt; nothing
is fetched: the guide in memory is handed in (``GuideChannel``s).

What the guide finds by itself is left alone (``suggest``'s *found*): a
channel whose guide id or name the guide knows. For the rest, in this order:

1. its guide id (tvg-id) spelt another way - "SVT1.se" for "svt1hd.se", a
   country's ending or a quality word apart (``id_key``);
2. its name as the guide names a channel, case, accents and punctuation
   apart (``name_key``);
3. its name without a country's prefix ("SE|", "UK:", "[DE]"), a quality
   word ("HD", "FHD", "4K", "HEVC") or a country after it (``loose_key``) -
   "+1", a channel an hour later, is kept: never another channel's guide;
4. its logo, the same address as a guide channel's icon, where the guide
   says one.

Each suggestion has a confidence (``Suggestion.confidence``, 0-100): a
guide id 92, a name 85, a name loosely 70 - less where several guide
channels look alike (``AMBIGUOUS``) and none is in the source's country -,
a logo 60. Every step is an index lookup: 20 000 channels against 20 000
guide channels is a few dictionary passes, never a pairwise loop. Text is
cut to ``TEXT_MAX`` before it is read, the patterns anchored and linear.

What the person keeps is kept per source (``KEY_PREFIX``: {stream id:
guide id}; ``keep``, ``forget``, read back as from outside by ``accepted``,
each stored text read once - ``_parsed``)
and applies for everyone, Nerd on or off (core/nerd_lists.guide_map) -
Nerd's guide channel chosen by hand, while Nerd is on, over it.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from types import MappingProxyType
from typing import Any, Iterable, Mapping

from . import safe_json

#: What of a name or an id is read.
TEXT_MAX = 200
#: The guide channels kept from a match, per source: "guide_match_<id>".
KEY_PREFIX = "guide_match_"
#: The most channels a source's kept matches are read for.
KEPT_MAX = 50_000
#: A stored value read no further than this.
STORED_MAX = 8 * 1024 * 1024
#: The stored texts whose reading is kept (one per source in use or so).
PARSED_KEPT = 4
#: The most names one guide channel brings.
NAMES_MAX = 8

ID, NAME, LOOSE, LOGO = "id", "name", "loose", "logo"
CONFIDENCE = {ID: 92, NAME: 85, LOOSE: 70, LOGO: 60}
#: Several guide channels alike and none of the source's country: this
#: much less sure.
AMBIGUOUS = 30

#: Words that say how a channel is sent, not which channel it is.
QUALITY = frozenset((
    "hd", "fhd", "uhd", "sd", "hq", "lq", "4k", "8k", "hevc", "h264", "h265", "x264",
    "x265", "fullhd", "1080", "1080p", "1080i", "720", "720p", "576p", "576i",
    "50fps", "60fps", "hdr",
))
#: Countries (ISO 3166 alpha-2) and the longer codes IPTV lists use for them.
COUNTRIES = frozenset((
    "ad ae af ag al am ao ar at au az ba bd be bf bg bh bi bj bn bo br bs bt bw by bz ca "
    "cd cf cg ch ci cl cm cn co cr cu cv cy cz de dj dk dm do dz ec ee eg er es et fi fj "
    "fm fr ga gb gd ge gh gm gn gq gr gt gw gy hk hn hr ht hu id ie il in iq ir is it jm "
    "jo jp ke kg kh ki km kn kp kr kw kz la lb lc li lk lr ls lt lu lv ly ma mc md me mg "
    "mh mk ml mm mn mo mr mt mu mv mw mx my mz na ne ng ni nl no np nr nz om pa pe pg ph "
    "pk pl pt pw py qa ro rs ru rw sa sb sc sd se sg si sk sl sm sn so sr ss st sv sy sz "
    "td tg th tj tl tm tn to tr tt tv tw tz ua ug uk us uy uz va vc ve vn vu ws ye za zm "
    "zw usa can aus ger deu fra ita esp por bra mex arg nor swe den dnk fin pol tur ind "
    "pak ara arb exyu lat latam afr").split())

# A country's code before the name and what parts it from the name.
_PREFIX = re.compile(r"\A[\[(|]?\s{0,3}([a-z]{2,5})\s{0,3}(?:[\])|:\-]|\s\|)\s{0,3}")
# A country's code after the name: "(SE)", "[UK]", "- DE", "| PL".
_SUFFIX = re.compile(r"[\[(|\-]\s{0,3}([a-z]{2,5})\s{0,3}[\])]?\s{0,3}\Z")
# A guide id's country ending: "svt1.se", "bbc1.uk", "abc.us.json".
_ID_TAIL = re.compile(r"\.([a-z]{2,5})\Z")
# A timeshift: "+1", "+ 2", "+24".
_PLUS = re.compile(r"\+\s{0,2}(\d{1,2})\b")
_TOKEN = re.compile(r"[a-z0-9]+")


@dataclass(frozen=True)
class GuideChannel:
    """A channel of the guide: its id, the names it gives it (as written or
    already folded - both are read) and its icon's address, where known."""
    id: str
    names: tuple[str, ...] = ()
    logo: str = ""


@dataclass(frozen=True)
class Suggestion:
    """A source's channel (its stream id and name), the guide channel that
    looks like its own, how it was found and how sure that is."""
    stream_id: str
    channel_name: str
    guide_id: str
    guide_name: str
    how: str
    confidence: int


def _fold(text: Any) -> str:
    s = unicodedata.normalize("NFKD", str(text or "")[:TEXT_MAX]).casefold()
    # A letter NFKD writes out long ("ﷺ") never makes it longer than this.
    return "".join(c for c in s if not unicodedata.combining(c))[:2 * TEXT_MAX]


def _tokens(text: str) -> list[str]:
    text = _PLUS.sub(lambda m: f" plus{m.group(1)} ", text.replace("&", " and "))
    return _TOKEN.findall(text.replace("+", "plus "))


def name_key(text: Any) -> str:
    """A name folded: lower case, no accents, nothing but letters and
    digits - "+1" kept as "plus1" and a "+" as "plus" ("Canal+" is no
    "Canal")."""
    return "".join(_tokens(_fold(text)))


def country_of(text: Any) -> str:
    """The country a channel's name says it is of ("SE| SVT1" -> "se",
    "BBC One (UK)" -> "uk"), "" for none."""
    s = _fold(text).strip()
    m = _PREFIX.match(s)
    if m and m.group(1) in COUNTRIES:
        return m.group(1)
    m = _SUFFIX.search(s)
    if m and m.group(1) in COUNTRIES:
        return m.group(1)
    return ""


def _strip_words(tokens: list[str]) -> list[str]:
    """The tokens without quality words at their end (and before "plus1")."""
    out = list(tokens)
    while len(out) > 1 and out[-1] in QUALITY:
        out.pop()
    if len(out) > 2 and out[-1].startswith("plus"):
        while len(out) > 2 and out[-2] in QUALITY:
            out.pop(-2)
    return [t for t in out if t not in QUALITY] or out


def loose_key(text: Any) -> str:
    """A name without a country before or after it and without the words
    that say how it is sent ("SE| SVT 1 HD" -> "svt1", "UK: BBC One +1" ->
    "bbconeplus1"); a name that is nothing else keeps them."""
    s = _fold(text).strip()
    m = _PREFIX.match(s)
    if m and m.group(1) in COUNTRIES and m.end() < len(s):
        s = s[m.end():]
    m = _SUFFIX.search(s)
    if m and m.group(1) in COUNTRIES and m.start() > 0:
        s = s[:m.start()]
    tokens = _tokens(s)
    if len(tokens) == 1:
        # Already folded ("svt1hd"): its quality ending taken off as a word.
        word = tokens[0]
        for q in sorted(QUALITY, key=len, reverse=True):
            if word.endswith(q) and len(word) > len(q) + 1:
                return word[:-len(q)]
        return word
    return "".join(_strip_words(tokens))


def id_key(text: Any) -> str:
    """A guide id without its country's ending and quality words
    ("SVT1HD.se" -> "svt1", "bbc.one.uk" -> "bbcone")."""
    s = _fold(text).strip()
    m = _ID_TAIL.search(s)
    if m and m.group(1) in COUNTRIES and m.start() > 0:
        s = s[:m.start()]
    return loose_key(s.replace(".", " ").replace("_", " "))


def _id_country(text: Any) -> str:
    m = _ID_TAIL.search(_fold(text).strip())
    return m.group(1) if m and m.group(1) in COUNTRIES else ""


class _Index:
    """The guide's channels by each key, built once."""

    def __init__(self, channels: Iterable[GuideChannel]) -> None:
        self.ids: dict[str, GuideChannel] = {}
        self.by_id_key: dict[str, list[GuideChannel]] = {}
        self.by_name: dict[str, list[GuideChannel]] = {}
        self.by_loose: dict[str, list[GuideChannel]] = {}
        self.by_logo: dict[str, list[GuideChannel]] = {}
        for ch in channels:
            cid = str(ch.id or "").strip().lower()[:TEXT_MAX]
            if not cid or cid in self.ids:
                continue
            self.ids[cid] = ch
            self._put(self.by_id_key, id_key(cid), ch)
            seen_n: set[str] = set()
            seen_l: set[str] = set()
            for name in ch.names[:NAMES_MAX]:
                n, lo = name_key(name), loose_key(name)
                if n and n not in seen_n:
                    seen_n.add(n)
                    self._put(self.by_name, n, ch)
                if lo and lo not in seen_l:
                    seen_l.add(lo)
                    self._put(self.by_loose, lo, ch)
            # The id read as a name too ("SVT1.se", "I12345.json...").
            lo = id_key(cid)
            if lo and lo not in seen_l:
                self._put(self.by_loose, lo, ch)
            logo = str(ch.logo or "").strip()[:2048]
            if logo:
                self._put(self.by_logo, logo, ch)

    @staticmethod
    def _put(table: dict[str, list[GuideChannel]], key: str, ch: GuideChannel) -> None:
        if key:
            got = table.setdefault(key, [])
            if len(got) < 16:
                got.append(ch)


def _pick(found: list[GuideChannel], country: str) -> tuple[GuideChannel, bool]:
    """One of the guide channels alike: the one of the source's country
    where there is one; whether the pick is unsure."""
    if len(found) == 1:
        return found[0], False
    if country:
        mine = [c for c in found if _id_country(c.id) == country]
        if len(mine) == 1:
            return mine[0], False
    return sorted(found, key=lambda c: c.id)[0], True


def _guide_name(ch: GuideChannel) -> str:
    for n in ch.names:
        if str(n).strip():
            return str(n).strip()[:TEXT_MAX]
    return ch.id


def suggest(rows: Iterable[Mapping[str, Any]], guide: Iterable[GuideChannel],
            found: Mapping[str, str] | None = None) -> list[Suggestion]:
    """The suggestions for the source's channels (*rows*: the lists' rows,
    each its ``stream_id``, ``name``, ``epg_channel_id`` - the one before a
    guide channel chosen by hand in ``_epg_own`` - and ``stream_icon``)
    against the *guide*'s channels; a channel the guide finds already
    (*found*: stream id -> guide id, or the guide id the guide knows) has
    none. The surest first."""
    index = _Index(guide)
    out: list[Suggestion] = []
    found = found or {}
    for row in rows:
        sid = row.get("stream_id")
        if sid is None:
            continue
        sid = str(sid)[:64]
        if sid in found:
            continue
        name = str(row.get("name") or "")[:TEXT_MAX]
        tvg = str(row.get("_epg_own") or row.get("epg_channel_id") or "").strip()[:TEXT_MAX]
        if tvg and tvg.lower() in index.ids:
            continue            # the guide finds it by its id already
        country = country_of(name) or _id_country(tvg)
        hit: tuple[GuideChannel, bool] | None = None
        how = ""
        if tvg:
            got = index.by_id_key.get(id_key(tvg))
            if got:
                hit, how = _pick(got, country), ID
        if hit is None and name:
            got = index.by_name.get(name_key(name))
            if got:
                hit, how = _pick(got, country), NAME
        if hit is None and name:
            got = index.by_loose.get(loose_key(name))
            if got:
                hit, how = _pick(got, country), LOOSE
        if hit is None:
            logo = str(row.get("stream_icon") or "").strip()[:2048]
            got = index.by_logo.get(logo) if logo else None
            if got:
                hit, how = _pick(got, country), LOGO
        if hit is None:
            continue
        ch, unsure = hit
        sure = CONFIDENCE[how] - (AMBIGUOUS if unsure else 0)
        out.append(Suggestion(sid, name, ch.id.strip().lower(), _guide_name(ch), how, sure))
    out.sort(key=lambda s: (-s.confidence, name_key(s.channel_name)))
    return out


def guide_channels(ids: Iterable[str], by_name: Mapping[str, str]) -> list[GuideChannel]:
    """The guide in memory as the match reads it: every channel id it holds
    and the names its channels go by (providers/epg.XmltvGuide's
    ``channel_ids`` and ``tables()[1]``: folded name -> id)."""
    names: dict[str, list[str]] = {}
    for n, cid in by_name.items():
        got = names.setdefault(str(cid), [])
        if len(got) < NAMES_MAX:
            got.append(str(n))
    return [GuideChannel(str(cid), tuple(names.get(str(cid), ()))) for cid in ids]


# -- what is kept -----------------------------------------------------------------------------

@lru_cache(maxsize=PARSED_KEPT)
def _parsed(raw: str) -> Mapping[str, str]:
    """A stored value read, once per text: the lists read it each time they
    are read (core/nerd_lists.guide_map), and it seldom changes. Read only -
    callers get a copy."""
    if not raw.strip() or len(raw) > STORED_MAX:
        return MappingProxyType({})
    try:
        data = safe_json.loads(raw)
    except ValueError:
        return MappingProxyType({})
    if not isinstance(data, dict):
        return MappingProxyType({})
    out: dict[str, str] = {}
    for k, v in list(data.items())[:KEPT_MAX]:
        sid, cid = str(k)[:TEXT_MAX], v.strip().lower()[:TEXT_MAX] if isinstance(v, str) else ""
        if sid and cid:
            out[sid] = cid
    return MappingProxyType(out)


def _stored(settings: Any, pid: str) -> dict[str, str]:
    try:
        raw = settings.value(KEY_PREFIX + str(pid), "")
    except Exception:
        return {}
    return dict(_parsed(raw)) if isinstance(raw, str) else {}


def accepted(settings: Any, pid: Any) -> dict[str, str]:
    """{stream id: guide id} the person kept from a match for source
    *pid* - for everyone, Nerd on or off; read as from outside (a backup,
    an older app's settings)."""
    if settings is None or not pid:
        return {}
    return _stored(settings, str(pid))


def _save(settings: Any, pid: str, data: dict[str, str]) -> None:
    key = KEY_PREFIX + str(pid)
    if data:
        settings.setValue(key, json.dumps(data, ensure_ascii=False))
    elif callable(getattr(settings, "remove", None)):
        settings.remove(key)
    else:
        settings.setValue(key, "")


def keep(settings: Any, pid: str, chosen: Mapping[str, str]) -> None:
    """The matches ticked (stream id -> guide id) kept beside those kept
    before: one read, one write."""
    data = _stored(settings, pid)
    for sid, cid in chosen.items():
        sid, cid = str(sid)[:TEXT_MAX], str(cid or "").strip().lower()[:TEXT_MAX]
        if sid and cid:
            data[sid] = cid
    _save(settings, pid, data)


def forget(settings: Any, pid: str, stream_id: Any) -> None:
    """A channel's kept match let go (its guide back to the automatic)."""
    data = _stored(settings, pid)
    if data.pop(str(stream_id), None) is not None:
        _save(settings, pid, data)
