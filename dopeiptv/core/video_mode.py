"""Which way the player's picture is drawn, and how that stands.

The picture is drawn on a thread of its own, on every system: the player's
(media/show_thread.py), or where that cannot be the app's render thread
(media/video_thread.py). Nothing the window does can slow the picture and the
picture slows nothing in the window. The window's own thread
(media/video_surface.py, the way it always was) is what is left when neither
could start; then the reason is kept here, for Nerd > Diagnostics and the
error report. There is no setting for it: up to 2.0.4 `video_own_thread` was
one, no longer read. DOPEIPTV_VIDEO_THREAD=0 is for finding a fault.

No Qt here: the player's side tells this module what it did.
"""

from __future__ import annotations

import os

ENV = "DOPEIPTV_VIDEO_THREAD"

THREAD = "thread"
WINDOW = "window"

_OFF = frozenset({"0", "no", "off", "false"})

_state: dict[str, str] = {"mode": "", "why": "", "failed": "", "chosen": ""}


def wanted() -> tuple[bool, str]:
    """(a thread of its own is wanted, why not)."""
    if os.environ.get(ENV, "").strip().lower() in _OFF:
        return False, f"switched off ({ENV}=0)"
    return True, ""


def failed() -> str:
    """Why the own thread could not start in this run ("" when it could, or
    was not tried): every player after that uses the window's thread."""
    return _state["failed"]


def note_failed(reason: str) -> None:
    _state["failed"] = reason or "unknown"
    note(WINDOW, f"fallback: {_state['failed']}")


def chosen(mode: str) -> None:
    """The surface made for the player: the own thread starts with the first
    video, so until then this is what is known (Nerd > Diagnostics said
    "window thread" before anything had played)."""
    _state["chosen"] = mode


def pending() -> bool:
    """The own thread was chosen and has not started (nor failed) yet."""
    return _state["mode"] == "" and _state["chosen"] == THREAD


def note(mode: str, why: str = "") -> None:
    """What the player uses now (THREAD or WINDOW) and, for the window's
    thread, why."""
    _state["mode"], _state["why"] = mode, why


def mode() -> str:
    return _state["mode"]


def why() -> str:
    return _state["why"]


def line() -> str:
    """The report's line: "Video: own thread", "Video: window thread
    (fallback: ...)", or nothing known yet."""
    m = _state["mode"]
    if m == THREAD:
        return "Video: own thread"
    if m == WINDOW:
        return f"Video: window thread ({_state['why']})" if _state["why"] else "Video: window thread"
    if pending():
        return "Video: own thread (not started yet)"
    return "Video: not started yet"


def reset() -> None:
    """Tests only: as at start."""
    _state.update(mode="", why="", failed="", chosen="")
