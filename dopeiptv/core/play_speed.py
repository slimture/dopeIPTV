"""Playback speed: what a film, an episode, a recording, one's own file or a
programme from the archive plays at, from half speed to twice it.

Seven steps (``SPEEDS``) and nothing in between, so the keys and the menu
always land on one of them. The player keeps the pitch at any of them (its
audio-pitch-correction, on by default - the player never turns it off),
so voices stay voices. Only what has a length or is played from the
archive is offered it (``offered``): a live channel at its live edge has
nothing ahead to go faster into, and a stream that cannot be sought has no
length to speak of. Every stream starts at normal speed again - the player
puts it back as the next one opens - and a room of Watch together keeps
everyone at normal speed, so its members stay in step.

No Qt: the player (media/speed.py) asks this, and TV mode's Options, and
the window's keys through it.
"""

from __future__ import annotations

import math
from typing import Any

#: The speeds offered, slowest first.
SPEEDS: tuple[float, ...] = (0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0)
NORMAL = 1.0
#: The seek modes a speed is offered in (the player's ``_seek_mode``): a
#: title with a length, and a programme from the archive. Never "live" nor
#: "timeline" - a live channel at, or just behind, its live edge.
MODES = ("vod", "program")


def snap(value: Any) -> float:
    """*value* as the nearest of SPEEDS; NORMAL for anything that is no
    finite number."""
    if isinstance(value, bool):
        return NORMAL
    try:
        v = float(value)
    except (TypeError, ValueError):
        return NORMAL
    if not math.isfinite(v):
        return NORMAL
    return min(SPEEDS, key=lambda s: (abs(s - v), s))


def step(current: Any, direction: int) -> float:
    """The speed one step slower (*direction* < 0) or faster (> 0) than
    *current*, never past the first or the last; *current* for 0."""
    i = SPEEDS.index(snap(current))
    if direction < 0:
        i = max(0, i - 1)
    elif direction > 0:
        i = min(len(SPEEDS) - 1, i + 1)
    return SPEEDS[i]


def cycle(current: Any) -> float:
    """The next speed round the list - TV mode's OK on its tile: on to the
    fastest, then the slowest, and on up to normal again."""
    i = SPEEDS.index(snap(current))
    return SPEEDS[(i + 1) % len(SPEEDS)]


def label(speed: Any, point: str = ".") -> str:
    """How a speed is written: "1.5×", "0.75×", "2×" - with the language's
    decimal *point*."""
    v = snap(speed)
    text = f"{v:.2f}".rstrip("0").rstrip(".")
    return text.replace(".", point or ".") + "×"


def offered(seek_mode: str, duration: Any, playing: bool = True) -> bool:
    """Whether a speed may be chosen for what plays: something plays, in a
    mode of MODES - and, for a title, with a length the player knows (a web
    stream or a radio station in the title's mode has none)."""
    if not playing or seek_mode not in MODES:
        return False
    if seek_mode == "program":
        return True
    try:
        d = float(duration or 0)
    except (TypeError, ValueError):
        return False
    return math.isfinite(d) and d > 1
