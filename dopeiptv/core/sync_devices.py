"""The devices that sync with each other: the synced copy's ``devices``
category (docs/SYNC_PROTOCOL.md, 7.8). Plain data: what a device writes of
itself (``write``, ``leave``) and what it reads of them all (``read``).

Each device writes its own entry alone, under an id made here at random and
kept on it alone (core/sync.State.device) - never the hardware's, never in a
backup, a new one with a new code. Names come from other devices: read as from
outside. core/sync.round_trip writes a ``Mine`` along in a round,
core/sync.sign_off takes it out as this device stops; the window shows the list
(ui/sync_devices_card.py).
"""
from __future__ import annotations

import re
import secrets
from dataclasses import dataclass, field
from typing import Any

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

#: The name the person gave this device (the settings; never in a backup nor
#: synced but as this entry).
K_NAME = "sync_device_name"
#: What it is called until then: its system, never the computer's own name,
#: which often holds a person's.
SYSTEM_NAMES = {"linux": "Linux", "macos": "Mac", "windows": "Windows"}

_ID = re.compile(r"[0-9a-f]{16}")


def _clean(text: Any, limit: int) -> str:
    from . import outside_text      # not at the start, which reads this module
    return outside_text.clean(text, limit)


def new_id() -> str:
    return secrets.token_hex(8)


def ident_of(value: Any) -> str:
    """*value* as an id, "" for what is none."""
    return value if isinstance(value, str) and _ID.fullmatch(value) else ""


def value_of(name: str, kind: str, platform: str, version: str) -> dict[str, str]:
    return {"n": _clean(name, NAME_MAX), "k": kind, "p": platform,
            "a": _clean(version, VERSION_MAX)}


@dataclass(frozen=True)
class Mine:
    """What this device writes of itself in a round: under which id, and
    the one it takes should that be out of reach (``write``)."""
    ident: str
    value: dict[str, str]
    fresh_id: str = field(default_factory=new_id)


def own_name(settings: Any) -> str:
    """The name the person gave this device, "" for none."""
    return _clean(settings.value(K_NAME, ""), NAME_MAX)


def value_here(settings: Any, system: str, kind: str = "computer") -> dict[str, str]:
    """This computer's own value, on *system* (core/sync.system_of)."""
    from .. import __version__
    return value_of(own_name(settings) or SYSTEM_NAMES.get(system, ""), kind,
                    _word(system, PLATFORMS), __version__)


def server_kind(entries: dict[str, Any], ident: str) -> str:
    """What a server without a window calls itself: a computer where the
    app's window has synced under the same id, else a server."""
    v = (entries.get(ident) or {}).get("v")
    return "computer" if isinstance(v, dict) and v.get("k") == "computer" else "server"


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
            ident, _clean(v.get("n"), NAME_MAX), _word(v.get("k"), KINDS),
            _word(v.get("p"), PLATFORMS), _clean(v.get("a"), VERSION_MAX),
            seen, None if ago < RECENT_S else ago // 86_400, ident == own))
    found.sort(key=lambda d: (not d.own, -d.seen, d.ident))
    return found[:SHOWN_MAX]
