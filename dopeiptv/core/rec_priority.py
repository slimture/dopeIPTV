"""Which scheduled recording records when two want the one connection, no
Qt (core/recording.py and core/series_rules.py ask it).

A series rule has a priority - ``LOW``, ``NORMAL`` or ``HIGH`` - and so has
a recording scheduled once (``KEY`` in the rule and in each job it
schedules; NORMAL is kept as no key at all, so a rule or a job from before
there was a choice is NORMAL). Equal priorities change nothing: the recorder
does exactly what it always did.

**Due at once** (``in_turn``): of the recordings a tick finds due, the one
of the higher priority asks for its connection first - and gets it when the
account (core/connections.py) or a box's tuners hold only one; the rest
keep their order, so equal ones go as before.

**One records already** (``victim``): a recording due that is held for
room may take the place of one of a lower priority of the same source that
records here over a connection of its own. That one stops: what it
recorded stays a recording of its own, and the rest of it waits, held -
"a higher-priority recording uses the connection" (``HELD``) - and starts,
into a recording of its own, if room comes before its stop
(core/recording.py's ``_yield``). Only when its going makes the room
(``_way_without``: asked of those who count, with it left out) - never
stopped for nothing while the player, a device or a box's own recording
holds the connection too. Never one started by hand (``BY_HAND``),
one riding what the player plays or a device watches (no connection of its
own), or one the other recorder makes: the claims say whose each is
(core/rec_claims.py), and only its own recorder stops it.

**Planning** (core/series_rules.plan): an airing is left out for the
account's connections only when recordings of its priority or higher fill
them - a higher one is planned beside a lower one and decided as it comes
due.

``of`` reads a priority as from outside: a job's list may come from a
backup, a hand edit or another computer's copy.
"""
from __future__ import annotations

from typing import Any, Callable, Iterable

#: The key in a rule and a job.
KEY = "priority"
LOW, NORMAL, HIGH = -1, 0, 1
LEVELS = (LOW, NORMAL, HIGH)
#: Why a held job waits (its ``_held_why``, never stored).
HELD = "priority"
#: What a job started by hand keeps (ui/mw_recording.py's BY_HAND): never
#: stopped for another.
BY_HAND = "by_hand"


def of(obj: Any) -> int:
    """*obj*'s priority - a rule's or a job's - NORMAL for none and for
    anything that is not one of LEVELS."""
    if not isinstance(obj, dict):
        return NORMAL
    value = obj.get(KEY)
    if isinstance(value, bool) or not isinstance(value, int):
        return NORMAL
    return value if value in LEVELS else NORMAL


def stored(level: Any) -> dict[str, int]:
    """What a rule or a job keeps for *level*: nothing for NORMAL."""
    level = of({KEY: level})
    return {} if level == NORMAL else {KEY: level}


def in_turn(jobs: list[dict], due: Callable[[dict], bool]) -> list[dict]:
    """*jobs* in the order a tick takes them: those *due* sorted by their
    priority, the highest first, into the places they held among the rest -
    equal priorities in their own order, every other job where it was."""
    out = list(jobs)
    places = [i for i, j in enumerate(out) if due(j)]
    if len(places) < 2:
        return out
    ordered = sorted((out[i] for i in places), key=lambda j: -of(j))
    for i, j in zip(places, ordered, strict=True):
        out[i] = j
    return out


def _since(j: dict) -> float:
    for key in ("_since", "start"):
        value = j.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
    return 0.0


def victim(jobs: Iterable[dict], j: dict) -> dict | None:
    """The recording that gives its connection to *j*, due and held: of
    *j*'s source (both known), of a lower priority, recording here over a
    connection of its own, never one started by hand - the lowest, the last
    begun of them; None for none."""
    src = str(j.get("source") or "")
    level = of(j)
    if not src or level == LOW:
        return None
    found = [k for k in jobs
             if k is not j and isinstance(k, dict) and k.get("status") == "recording"
             and not k.get("_elsewhere") and not k.get("inplayer") and k.get("_own")
             and not k.get(BY_HAND) and str(k.get("source") or "") == src
             and of(k) < level]
    if not found:
        return None
    return min(found, key=lambda k: (of(k), -_since(k)))


def outranked(jobs: Iterable[dict], j: dict) -> bool:
    """Whether a recording of a higher priority than *j*'s records now -
    here or by the other recorder - from *j*'s source (or one not known):
    what *j*, held, waits for."""
    src = str(j.get("source") or "")
    level = of(j)
    for k in jobs:
        if (k is j or not isinstance(k, dict) or k.get("status") != "recording"
                or of(k) <= level):
            continue
        theirs = str(k.get("source") or "")
        if not src or not theirs or src == theirs:
            return True
    return False
