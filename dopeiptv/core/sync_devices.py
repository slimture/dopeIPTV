"""The devices that sync with each other: the synced copy's ``devices``
category (docs/SYNC_PROTOCOL.md, 7.8). Plain data: what a device writes of
itself (``write``, ``leave``) and what it reads of them all (``read``).

Each device writes its own entry alone, under an id made here at random and
kept on it alone - never the hardware's, never in a backup, a new one with a
new code. Names come from other devices: read as from outside.
"""
from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from typing import Any

from . import outside_text

CATEGORY = "devices"
#: An entry is written again once it is this old, in a round run anyway -
#: and one of its own further ahead than this was made by a wrong clock.
AGAIN_S = 86_400
#: Seen since this is "Recently": the time itself can be a day old.
RECENT_S = 2 * 86_400
NAME_MAX = 40
VERSION_MAX = 20
SHOWN_MAX = 50
KINDS = ("phone", "tablet", "tv", "computer", "server")
PLATFORMS = ("ios", "ipados", "tvos", "android", "androidtv", "linux", "macos", "windows")

_ID = re.compile(r"[0-9a-f]{16}")


def new_id() -> str:
    return secrets.token_hex(8)


def value_of(name: str, kind: str, platform: str, version: str) -> dict[str, str]:
    return {"n": outside_text.clean(name, NAME_MAX), "k": kind, "p": platform,
            "a": outside_text.clean(version, VERSION_MAX)}


def write(entries: dict[str, Any], ident: str, value: dict[str, str], now: int,
          fresh_id: str) -> tuple[str, dict[str, Any]]:
    """This device's entry brought up to *now*: the id it has from here on
    and what of *entries* to put in (nothing when it is as it should be).
    *fresh_id* is taken when its own lies too far ahead: no later time of a
    right clock would win over that one."""
    old = entries.get(ident)
    if old is None:
        return ident, {ident: {"t": now, "v": value}}
    then = int(old["t"])
    if then > now + AGAIN_S:
        out: dict[str, Any] = {fresh_id: {"t": now, "v": value}}
        if "v" in old:
            out[ident] = {"t": then + 1, "d": 1}
        return fresh_id, out
    if "v" in old and old["v"] == value and now - then < AGAIN_S:
        return ident, {}
    return ident, {ident: {"t": max(now, then + 1), "v": value}}


def leave(entries: dict[str, Any], ident: str, now: int) -> dict[str, Any]:
    """Entry *ident* as removed: this device stops, or the person takes one
    that is gone off the list."""
    old = entries.get(ident)
    if old is None or "v" not in old:
        return {}
    return {ident: {"t": max(now, int(old["t"]) + 1), "d": 1}}


@dataclass(frozen=True)
class Device:
    ident: str
    name: str           # "" for none: its kind is shown
    kind: str           # "" for one this version does not know
    platform: str
    version: str
    seen: int
    days: int | None    # whole days since; None: recently
    own: bool


def _word(value: Any, known: tuple[str, ...]) -> str:
    return value if isinstance(value, str) and value in known else ""


def read(entries: dict[str, Any], own: str, now: int) -> list[Device]:
    """The devices to show: this one first, then the one seen last first, at
    most SHOWN_MAX. A time ahead counts as now."""
    found = []
    for ident, e in entries.items():
        v = e.get("v")
        if not _ID.fullmatch(ident) or not isinstance(v, dict):
            continue
        seen = max(0, min(int(e["t"]), now))
        ago = now - seen
        found.append(Device(
            ident, outside_text.clean(v.get("n"), NAME_MAX), _word(v.get("k"), KINDS),
            _word(v.get("p"), PLATFORMS), outside_text.clean(v.get("a"), VERSION_MAX),
            seen, None if ago < RECENT_S else ago // 86_400, ident == own))
    found.sort(key=lambda d: (not d.own, -d.seen, d.ident))
    return found[:SHOWN_MAX]
