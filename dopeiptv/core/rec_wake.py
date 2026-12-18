"""Waking the computer before a scheduled recording, no Qt - what to wake
for and when (core/wake_timer.py sets it, core/recording.py keeps it up to
date, Settings > Recording turns it on).

**Where** (``available``): Windows, through a wake timer of Task
Scheduler, and Linux where the computer lets this user set one without a
password (core/wake_timer.py finds out, and says what it found). Never on
macOS - not yet - nor in the Flatpak, whose sandbox has no way to the
system's clock.

**When** (``next_wake``): ``LEAD_S`` before the start of the next
scheduled recording that is not recording already - its start has the
padding in. One whose start is nearer than ``LEAST_AHEAD_S`` is left
alone: the computer is awake for it (``near``). Only the next wake is kept
set, moved as the jobs change and taken away when none is left - and as
the app closes, unless the other recorder runs on to record it
(core/recording.py's ``_wake_at_close``): the app must be running to
record, and a computer never switches itself on for nothing; it only
wakes - nothing is ever powered off or put to sleep by it. While offline
mode is on, only a recording of a source at home wakes it (the caller's
*allowed*).

**What it reads** (``parse_powercfg``, ``parse_wakealarm``,
``wake_alarm_capable``): what Windows' ``powercfg`` says of "Allow wake
timers", the RTC's alarm the kernel shows, a process's capabilities - each
read as from outside: bounded, numbers in range, None for anything else.
"""
from __future__ import annotations

import os
import re
import sys
from typing import Any, Callable, Iterable, Mapping, NamedTuple

from .num import number

#: Settings > Recording's switch (off by default; this computer's: never
#: synced or in a backup).
SETTING = "rec_wake"
#: The wake this computer set last - {"how", "at"} - so the next start
#: knows what to move or take away (this computer's alone).
KEPT_KEY = "rec_wake_set"
#: How long before a recording's start the computer wakes.
LEAD_S = 5 * 60.0
#: A start nearer than this is left alone: the computer is on for it.
LEAST_AHEAD_S = 2 * 60.0
#: A wake moved by less than this is left where it is.
SLACK_S = 60.0
#: Why there is no wake here at all (``available``).
MACOS, FLATPAK, SNAP, OTHER = "macos", "flatpak", "snap", "other"
#: What is read, at most.
TEXT_MAX = 64 * 1024
_TIME_MOST = 1e11
#: CAP_WAKE_ALARM's bit (linux/capability.h).
CAP_WAKE_ALARM = 35


class Wake(NamedTuple):
    """When to wake (``at``), for the recording that starts at ``start``."""
    at: float
    start: float
    job: str


def enabled(settings: Any) -> bool:
    try:
        return str(settings.value(SETTING, "false")).lower() in ("true", "1")
    except Exception:
        return False


def available(platform: str | None = None, env: Mapping[str, str] | None = None) -> str:
    """"" where a wake can be tried; MACOS, FLATPAK, SNAP or OTHER where not."""
    platform = platform or sys.platform
    env = os.environ if env is None else env
    if env.get("FLATPAK_ID"):
        return FLATPAK
    from . import snap
    if snap.in_snap(env):
        return SNAP
    if platform == "darwin":
        return MACOS
    if platform == "win32" or platform.startswith("linux"):
        return ""
    return OTHER


def near(start: float, now: float) -> bool:
    """Whether a recording starting at *start* is too near to wake for."""
    return start - now < LEAST_AHEAD_S


def next_wake(jobs: Iterable[Any], now: float, lead: float = LEAD_S,
              allowed: Callable[[dict], bool] | None = None) -> Wake | None:
    """When to wake for the next scheduled recording of *jobs* that is not
    recording and not near (*allowed* says which may wake it at all):
    *lead* before its start, never sooner than LEAST_AHEAD_S from now.
    None for none."""
    best: Wake | None = None
    for j in jobs or ():
        if not isinstance(j, dict) or j.get("status") != "scheduled" or j.get("_elsewhere"):
            continue
        start = number(j.get("start"), None, lo=0, hi=_TIME_MOST)
        stop = number(j.get("stop"), None, lo=0, hi=_TIME_MOST)
        if start is None or near(start, now) or (stop is not None and stop <= now):
            continue
        if allowed is not None and not allowed(j):
            continue
        at = max(start - lead, now + LEAST_AHEAD_S)
        if best is None or at < best.at:
            best = Wake(at, start, str(j.get("id") or ""))
    return best


def moved(old: float | None, new: float | None) -> bool:
    """Whether the wake set at *old* must be set again for *new* (None:
    none): one set or taken away, or moved by SLACK_S or more."""
    if old is None or new is None:
        return (old is None) != (new is None)
    return abs(old - new) >= SLACK_S


def kept(raw: Any) -> tuple[str, float] | None:
    """The wake this computer set last (KEPT_KEY), read as from outside:
    (how, at), None for none."""
    import json
    try:
        data = json.loads(raw) if isinstance(raw, str) and raw else raw
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    how, at = data.get("how"), number(data.get("at"), None, lo=1, hi=_TIME_MOST)
    if not isinstance(how, str) or not re.fullmatch(r"[a-z]{1,16}", how) or at is None:
        return None
    return how, at


# -- what the system says --------------------------------------------------------------------

_HEX = re.compile(r"0x([0-9a-fA-F]{1,8})\b")


def parse_powercfg(text: Any) -> tuple[int, int] | None:
    """``powercfg /q SCHEME_CURRENT SUB_SLEEP RTCWAKE``'s answer: (plugged
    in, on battery) - 0 off, 1 on, 2 only Windows' own important timers -
    from the last two values it gives (its words are in the system's
    language; its values are not). None when it says no such thing."""
    if not isinstance(text, str):
        return None
    found = _HEX.findall(text[:TEXT_MAX])
    if len(found) < 2:
        return None
    ac, dc = int(found[-2], 16), int(found[-1], 16)
    if ac > 2 or dc > 2:
        return None
    return ac, dc


def parse_wakealarm(text: Any) -> int | None:
    """The RTC's alarm as ``/sys/class/rtc/rtcN/wakealarm`` shows it: its
    time (seconds since the epoch), None for none."""
    if not isinstance(text, str):
        return None
    s = text[:64].strip()
    if not s.isdigit() or not s.isascii() or len(s) > 12:
        return None
    n = int(s)
    return n if 0 < n < _TIME_MOST else None


def wake_alarm_capable(status: Any) -> bool:
    """Whether a process's ``/proc/<pid>/status`` gives it CAP_WAKE_ALARM
    among its effective capabilities (its CapEff, hexadecimal)."""
    if not isinstance(status, str):
        return False
    m = re.search(r"^CapEff:\s*([0-9a-fA-F]{1,32})\s*$", status[:TEXT_MAX], re.MULTILINE)
    if m is None:
        return False
    return bool(int(m.group(1), 16) >> CAP_WAKE_ALARM & 1)
