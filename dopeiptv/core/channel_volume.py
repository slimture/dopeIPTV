"""The volume per channel, kept by itself. No Qt.

One general level - the volume slider's, as it always was (``volume``) -
and, for a channel that is louder or quieter than the others, an offset
from it: that channel plays at the general level plus its offset
(``level``), so turning everything down at night keeps every channel lower
by as much as before. An offset is at most ``LIMIT`` either way.

Which change is whose (``split``): a change made within ``ADJUST_S`` of
switching from one live channel to another is that channel's - the person
heard it was louder or quieter than the one before - and becomes its
offset; any other change - later on the same channel, on the first
channel after a film or the app's start, on a film, a station, one's own
file - moves the general level, and every channel with it, the offset of
the one playing kept. The level asked for is always what plays: the part
of a change past an offset's limit, or past the general level's own
limits, goes to the other.

A channel is its source's id and stream id (core/channel_prefs.channel_key,
as stream health keys it). Kept in one settings value (``KEY``, the
household's - the sound is the channel's, not the person's; in a backup,
never synced), at most ``CAP`` channels, the one changed last kept longest;
an offset of 0 is not kept. Nothing is applied from, nor kept of, a channel
watched privately - nor while the switch (``SWITCH``, on by default) is off.

A radio station counts as a channel here (``station_key``): radio is mastered
louder than television, and turning it down lowered every channel with it.
Its offset is its own, and the last one a station was given is what a station
without one starts at (``RADIO``) - radio turned down once is down for the
next station too. A station set level with the channels again keeps that as
its own (0), so the others' does not come over it.
"""

from __future__ import annotations

import json
import math
from typing import Any, Protocol

KEY = "channel_volume"
#: The general level of each kind of sound: turning music or the radio down
#: never moves television's. One never set follows television's.
TV, MUSIC, STATIONS = "tv", "music", "radio"
LEVEL_KEYS = {TV: "volume", MUSIC: "volume_music", STATIONS: "volume_radio"}
SWITCH = "channel_volume_on"
CAP = 500
LIMIT = 30
#: Seconds after switching from one live channel to another in which a
#: volume change is that channel's own.
ADJUST_S = 30.0
#: What a station's key begins with - and, alone, the key of the offset a
#: station without one of its own starts at.
RADIO = "radio:"


class Readable(Protocol):
    def value(self, key: str, default: Any = None) -> Any: ...


class Settings(Readable, Protocol):
    def setValue(self, key: str, value: Any) -> None: ...  # noqa: N802 - Qt's name


def enabled(settings: Readable | None) -> bool:
    """Whether channels keep a volume of their own (on unless switched off)."""
    if settings is None:
        return True
    v = settings.value(SWITCH, "true")
    return not (v is False or str(v).strip().lower() in ("false", "0", "no"))


def _whole(value: Any, lo: int, hi: int) -> int:
    if isinstance(value, bool):
        return 0 if lo <= 0 <= hi else lo
    try:
        v = float(value)
    except (TypeError, ValueError):
        return 0 if lo <= 0 <= hi else lo
    if not math.isfinite(v):
        return 0 if lo <= 0 <= hi else lo
    return int(max(lo, min(hi, round(v))))


def station_key(key: Any) -> str | None:
    """The radio station playing as *key* ("radio:<its id>"), as its volume
    is kept; None for one with no id."""
    return key if isinstance(key, str) and key.startswith(RADIO) and key != RADIO else None


def clamp_level(value: Any) -> int:
    """A volume, 0 to 100."""
    return _whole(value, 0, 100)


def clamp_offset(value: Any) -> int:
    """An offset, -LIMIT to LIMIT."""
    return _whole(value, -LIMIT, LIMIT)


def level(general: Any, offset: Any) -> int:
    """What a channel plays at: the general level and its offset."""
    return clamp_level(clamp_level(general) + clamp_offset(offset))


def general(settings: Readable | None, kind: str = TV) -> int:
    """The general level of *kind* (LEVEL_KEYS) as it is stored."""
    if settings is None:
        return 100
    own = settings.value(LEVEL_KEYS.get(kind, LEVEL_KEYS[TV]), None)
    if own is None or own == "":
        own = settings.value(LEVEL_KEYS[TV], 100)
    try:
        return clamp_level(float(own))
    except (TypeError, ValueError):
        return 100


def split(general: Any, offset: Any, new: Any, learn: bool) -> tuple[int, int]:
    """The person set the volume to *new* while a channel with *offset*
    plays over *general*: (the general level, the channel's offset) after
    it. *learn*: the change is the channel's (made just after switching to
    it); else the general level's. Either way level() of the two is *new*."""
    new = clamp_level(new)
    if learn:
        off = clamp_offset(new - clamp_level(general))
        return clamp_level(new - off), off
    gen = clamp_level(new - clamp_offset(offset))
    return gen, clamp_offset(new - gen)


def parse(raw: Any) -> dict[str, int]:
    """The stored value back as {channel: offset}; anything else as none."""
    if not isinstance(raw, (str, bytes)) or not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, int] = {}
    for key, off in list(data.items())[-CAP:]:
        if isinstance(key, str) and key and len(key) <= 512 and not isinstance(off, bool):
            kept = clamp_offset(off)
            if kept or (station_key(key) and off == 0):
                out[key] = kept
    return out


class ChannelVolume:
    """Every channel's offset: one settings value, read as it is now."""

    def __init__(self, settings: Settings | None, key: str = KEY, cap: int = CAP) -> None:
        self.settings = settings
        self.key = key
        self.cap = cap
        self._parsed: tuple[str, dict[str, int]] = ("", {})

    def entries(self) -> dict[str, int]:
        raw = self.settings.value(self.key, "") if self.settings is not None else ""
        raw = raw if isinstance(raw, str) else ""
        if raw != self._parsed[0]:
            self._parsed = (raw, parse(raw))
        return self._parsed[1]

    def offset(self, channel: str | None) -> int:
        """*channel*'s offset (0 for none; a station without one of its own:
        the one a station was given last)."""
        if not channel:
            return 0
        entries = self.entries()
        if station_key(channel) and channel not in entries:
            return entries.get(RADIO, 0)
        return entries.get(channel, 0)

    def put(self, channel: str, offset: Any) -> int:
        """*channel*'s offset from now on (0: none kept); what is kept."""
        off = clamp_offset(offset)
        if not channel or self.settings is None:
            return off
        entries = dict(self.entries())
        entries.pop(channel, None)
        if off or station_key(channel):
            entries[channel] = off          # the one changed last kept longest
        if station_key(channel):
            entries.pop(RADIO, None)
            if off:
                entries[RADIO] = off        # where the next station starts
        if len(entries) > self.cap:
            entries = dict(list(entries.items())[len(entries) - max(0, self.cap):])
        if entries:
            raw = json.dumps(entries, separators=(",", ":"), ensure_ascii=False)
            self.settings.setValue(self.key, raw)
        else:
            raw = ""
            remove = getattr(self.settings, "remove", None)
            if callable(remove):
                remove(self.key)
            else:
                self.settings.setValue(self.key, "")
        self._parsed = (raw, entries)
        return off
