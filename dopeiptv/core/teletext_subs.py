"""Teletext and DVB subtitles as subtitle tracks.

The player has a track for each teletext subtitle page a channel names (199
for Swedish, 333 for Finnish...), its page in ``teletext-page``, and one for
each DVB subtitle. Here: what the subtitle menu calls them, which one a
language plays, and the page chosen per channel (``teletext_pages``, for
everyone - not one of Nerd's channel settings, which apply only while Nerd
is on).
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Iterable, Protocol

from . import channel_prefs
from . import safe_json
from .teletext import is_decimal, page_from_text, page_text

SETTING = "teletext_pages"
CAP = 500
TELETEXT, DVBSUB = "teletext", "dvbsub"


class Readable(Protocol):
    def value(self, key: str, default: Any = None) -> Any: ...


class Settings(Readable, Protocol):
    def setValue(self, key: str, value: Any) -> None: ...  # noqa: N802 - Qt's name


@dataclass(frozen=True)
class Choice:
    """One entry of the subtitle menu for a teletext or DVB subtitle track."""
    track: Any                  # the player's track id
    kind: str                   # TELETEXT or DVBSUB
    lang: str = ""              # as the stream tags it ("swe")
    page: int | None = None     # the teletext page (0x199) when known
    hoh: bool = False           # for the hard of hearing


def track_kind(track: dict) -> str:
    codec = str(track.get("codec") or "").lower()
    if codec == "dvb_teletext":
        return TELETEXT
    if codec == "dvb_subtitle":
        return DVBSUB
    return ""


def track_lang(track: dict) -> str:
    """A track's language ("swe"), "" when it names none."""
    code = channel_prefs.lang(track.get("lang"))
    return "" if code in ("und", "unk", "mis", "zxx") else code


def choice(track: dict) -> Choice | None:
    """What the menu calls *track* (an entry of the track list); None for
    one that is neither teletext nor a DVB subtitle."""
    kind = track_kind(track)
    if not kind:
        return None
    page = page_from_text(str(track.get("teletext-page") or "")) if kind == TELETEXT else None
    return Choice(track.get("id"), kind, track_lang(track), page, bool(track.get("hearing-impaired")))


def choices(tracks: Iterable[dict]) -> list[Choice]:
    return [c for c in map(choice, tracks) if c is not None]


def _matches(code: str, wanted: str) -> bool:
    return bool(code) and code in channel_prefs.spellings(wanted)


def pick(options: Iterable[Choice], langs: Iterable[str]) -> Choice | None:
    """The teletext entry for the first of *langs* that has one: a page for
    everyone before one for the hard of hearing."""
    opts = [c for c in options if c.kind == TELETEXT]
    for wanted in langs:
        if not channel_prefs.lang(wanted):
            continue
        hits = [c for c in opts if _matches(c.lang, wanted)]
        hits.sort(key=lambda c: (c.hoh, c.page is None))
        if hits:
            return hits[0]
    return None


# -- the page chosen per channel ---------------------------------------------------

class PageStore:
    """The teletext subtitles each channel plays, by the channel key of
    core/channel_prefs (source and stream id): its page ("p": "199"), else
    its language ("l": "swe") when no page was known."""

    def __init__(self, settings: Settings | None, key: str = SETTING, cap: int = CAP) -> None:
        self.settings = settings
        self.key = key
        self.cap = cap

    def _all(self) -> dict[str, dict[str, Any]]:
        if self.settings is None:
            return {}
        raw = self.settings.value(self.key, "")
        try:
            data = safe_json.loads(raw) if isinstance(raw, str) and raw else {}
        except (ValueError, RecursionError):        # a backup's, nested past Python's limit
            return {}
        return data if isinstance(data, dict) else {}

    def get(self, ckey: str | None) -> tuple[int | None, str] | None:
        """(page, language) kept for *ckey*, or None."""
        if not ckey:
            return None
        entry = self._all().get(ckey)
        if not isinstance(entry, dict):
            return None
        page = page_from_text(str(entry.get("p") or ""))
        lang = channel_prefs.lang(entry.get("l"))
        return None if page is None and not lang else (page, lang)

    def put(self, ckey: str | None, choice: Choice) -> None:
        if not ckey or self.settings is None or choice.kind != TELETEXT:
            return
        entry: dict[str, Any] = {}
        if choice.page is not None and is_decimal(choice.page):
            entry["p"] = page_text(choice.page)
        elif channel_prefs.lang(choice.lang):
            entry["l"] = channel_prefs.lang(choice.lang)
        else:
            return
        data = self._all()
        data.pop(ckey, None)
        data[ckey] = entry                      # last changed last: the cap keeps it
        while len(data) > self.cap:
            data.pop(next(iter(data)))
        self.settings.setValue(self.key, json.dumps(data, separators=(",", ":")))

    def forget(self, ckey: str | None) -> None:
        if not ckey or self.settings is None:
            return
        data = self._all()
        if data.pop(ckey, None) is not None:
            self.settings.setValue(self.key, json.dumps(data, separators=(",", ":"))
                                   if data else "")

    def find(self, ckey: str | None, options: Iterable[Choice]) -> Choice | None:
        """The entry among *options* this channel played last: its page, or
        where a language was kept, that language's."""
        kept = self.get(ckey)
        if kept is None:
            return None
        page, lang = kept
        if page is None:
            return pick(options, [lang])
        return next((c for c in options if c.kind == TELETEXT and c.page == page), None)
