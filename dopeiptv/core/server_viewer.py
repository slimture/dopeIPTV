"""Who this computer is on the paired home server (docs/design/server-api.md,
9.6; the server's side is services/server_continue.py) - no Qt, every call
blocking: a worker's.

The server keeps what is a person's own - their music playlists and starred
songs, where a film got to - by the household's profiles, and a paired
device says which of them it watches as:

- ``viewers``: the household's profiles as the server tells them (never a
  PIN, only whether one has one) and the one this device watches as.
- ``choose``: this device watches as a profile from now on; a profile with
  a PIN wants it (``PinError``: ``NEEDED``, ``WRONG`` with the seconds the
  next try waits, ``WAIT`` while wrong ones make it wait).
- ``leave``: it watches as nobody.
- ``pick``: which profile a profile of this computer's is there without
  asking anybody - pure: the one it chose before (``kept``, by the server
  it was chosen on), else its namesake, else the household's only grown-up
  one - and never one with a PIN, which is asked for.

Everything the server says is read as from outside: an id only in its own
form, a name through ``server_link.text``, a colour one of the app's, an
emoji a few printable characters, at most ``MOST`` profiles, each id once.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any

from . import server_link as sl
from .profiles import COLOURS, initials

#: The setting a profile of this computer's keeps its choice in (a
#: profile's own, core/profiles.OWN_KEYS): "<server id>:<profile id>".
KEY = "home_server_viewer"
#: Profiles read at most, a name's and an emoji's most characters, a PIN's.
MOST = 64
NAME_MAX = 60
EMOJI_MAX = 8
PIN_MAX = 64
_ID = re.compile(r"[A-Za-z0-9_-]{1,32}")
#: What an emoji is joined and styled with (ZWJ, VS16): never drawn themselves.
_JOINERS = "\u200d\ufe0f"

#: Why a profile was not chosen (PinError.kind).
NEEDED, WRONG, WAIT = "needed", "wrong", "wait"
_PIN_CODES = {"pin_needed": NEEDED, "pin_wrong": WRONG, "pin_wait": WAIT}


@dataclass(frozen=True)
class Viewer:
    """One of the household's profiles on the server, as a device is told
    of it. It reads as a profile to what draws one (ui/profiles_ui.py)."""
    id: str
    name: str
    colour: str = "blue"
    emoji: str = ""
    kids: bool = False
    pin: bool = False

    @property
    def has_pin(self) -> bool:
        return self.pin

    def initials(self) -> str:
        return initials(self.name)


@dataclass(frozen=True)
class Viewers:
    """The household's profiles and the one this device watches as ("" for
    nobody)."""
    items: tuple[Viewer, ...] = ()
    chosen: str = ""

    def of(self, pid: str) -> Viewer | None:
        return next((v for v in self.items if v.id == pid), None) if pid else None

    @property
    def who(self) -> Viewer | None:
        return self.of(self.chosen)


class PinError(Exception):
    """A profile's PIN is wanted, was wrong, or wrong ones make it wait
    (``kind``); ``wait``: the seconds before the next try."""

    def __init__(self, kind: str, wait: int = 0) -> None:
        super().__init__(kind)
        self.kind, self.wait = kind, wait


def _emoji(value: Any) -> str:
    """An avatar's emoji as it may be drawn: a few characters, none of them
    a control or format character but the joiners an emoji is made with."""
    if not isinstance(value, str) or not 0 < len(value) <= EMOJI_MAX:
        return ""
    for ch in value:
        if ch in _JOINERS:
            continue
        if ch.isascii() or unicodedata.category(ch)[0] in ("C", "Z"):
            return ""
    return value


def read_viewer(row: Any) -> Viewer | None:
    """One profile of an answer; None for one that does not read."""
    if not isinstance(row, dict):
        return None
    pid, name = row.get("id"), sl.text(row.get("name"), NAME_MAX)
    if not isinstance(pid, str) or not _ID.fullmatch(pid) or not name:
        return None
    colour = row.get("colour")
    return Viewer(pid, name, colour if isinstance(colour, str) and colour in COLOURS else "blue",
                  _emoji(row.get("emoji")), row.get("kids") is True, row.get("pin") is True)


def read_viewers(answer: Any) -> Viewers:
    """``GET /api/v1/viewers``; LinkError(BAD_ANSWER) for no object."""
    if not isinstance(answer, dict):
        raise sl.LinkError(sl.BAD_ANSWER)
    items: list[Viewer] = []
    seen: set[str] = set()
    for row in sl._rows(answer.get("items"), MOST):
        v = read_viewer(row)
        if v is not None and v.id not in seen:
            seen.add(v.id)
            items.append(v)
    chosen = answer.get("chosen")
    return Viewers(tuple(items), chosen if isinstance(chosen, str) and chosen in seen else "")


def api_code(e: sl.LinkError) -> str:
    """The API's own word for a refusal ("" for none that reads)."""
    code = e.error.get("code")
    return code if isinstance(code, str) and len(code) <= 40 else ""


def viewers(paired: sl.Paired) -> Viewers:
    """The household's profiles and who this device is. LinkError when the
    server cannot be asked or the device may not."""
    return read_viewers(sl.request(paired, "GET", "/api/v1/viewers"))


def choose(paired: sl.Paired, pid: str, pin: str = "") -> Viewer:
    """This device watches as the profile *pid* from now on: the profile.
    PinError where its PIN is wanted or wrong; LinkError otherwise."""
    if not isinstance(pid, str) or not _ID.fullmatch(pid):
        raise sl.LinkError(sl.NOT_FOUND)
    body: dict[str, str] = {"profile": pid}
    if pin:
        if len(pin) > PIN_MAX:
            raise PinError(WRONG)
        body["pin"] = pin
    try:
        answer = sl.request(paired, "PUT", "/api/v1/viewer", body)
    except sl.LinkError as e:
        kind = _PIN_CODES.get(api_code(e))
        if kind is None:
            raise
        raise PinError(kind, sl._whole(e.error.get("wait"), 0, 24 * 3600) or 0) from None
    got = read_viewer(answer.get("profile") if isinstance(answer, dict) else None)
    if got is None or got.id != pid:
        raise sl.LinkError(sl.BAD_ANSWER)
    return got


def leave(paired: sl.Paired) -> None:
    """This device watches as nobody."""
    sl.request(paired, "DELETE", "/api/v1/viewer", expected=(204,))


def kept(value: Any, sid: str) -> str:
    """The profile kept under ``KEY`` for the server *sid* ("" for none, or
    one kept for another server)."""
    if not isinstance(value, str) or len(value) > 80:
        return ""
    server, _, pid = value.partition(":")
    return pid if server == sid and _ID.fullmatch(pid) else ""


def keep(sid: str, pid: str) -> str:
    """What ``KEY`` holds for the profile *pid* of the server *sid*."""
    return f"{sid}:{pid}" if pid else ""


def _fold(name: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", name).casefold().split())


def pick(have: Viewers, mine: str, name: str, alone: bool) -> tuple[str, bool]:
    """Who a profile of this computer's is on the server, with nobody
    asked: (the profile's id - "" when the person has to say -, whether it
    has to be chosen there first).

    *mine*: the profile it chose before (``kept``); *name*: its own name
    here; *alone*: this computer has no other profile, so what the device
    watches as already is its own. A profile with a PIN is never chosen
    here: the PIN is the person's to give."""
    was = have.of(mine)
    if was is not None:
        if was.id == have.chosen:
            return was.id, False
        return ("", False) if was.pin else (was.id, True)
    if alone and have.who is not None:
        return have.chosen, False
    grown = [v for v in have.items if not v.kids]
    same = [v for v in grown if _fold(v.name) == _fold(name)] if name else []
    found = same[0] if len(same) == 1 else grown[0] if len(grown) == 1 else None
    if found is None:
        return "", False
    if found.id == have.chosen:
        return found.id, False
    return ("", False) if found.pin else (found.id, True)
