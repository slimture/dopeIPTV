"""Which way the player's picture is drawn, and how that stands.

The picture is drawn on a thread of its own, on every system: the player's
(media/show_thread.py), or where that cannot be the app's render thread
(media/video_thread.py). Nothing the window does can slow the picture and the
picture slows nothing in the window. The window's own thread
(media/video_surface.py, the way it always was) is what is left when neither
could start; then the reason is kept here, for Nerd > Diagnostics and the
error report. There is no setting for it: up to 2.0.4 `video_own_thread` was
one, no longer read. DOPEIPTV_VIDEO_THREAD=0 is for finding a fault.

macOS: the player's thread shows it with Metal (media/video_metal.py) unless
OpenGL is chosen (`mac_picture`, Settings > Picture and sound) or Metal could
not (`metal`).

No Qt here: the player's side tells this module what it did.
"""

from __future__ import annotations

import os
import sys

ENV = "DOPEIPTV_VIDEO_THREAD"
METAL_ENV = "DOPEIPTV_VIDEO_METAL"
#: The Mac's choice: OPENGL, or anything else for METAL. This computer's.
MAC_KEY = "mac_picture"
METAL, OPENGL = "metal", "opengl"
#: HDR to a screen that shows it, instead of made over to an ordinary picture
#: (Settings > Picture and sound). Never chosen, it is on on a Mac, where it was
#: seen on a real HDR screen, and off elsewhere. This computer's.
HDR_KEY = "hdr_screen"
HDR_ENV = "DOPEIPTV_HDR"

THREAD = "thread"
WINDOW = "window"

_OFF = frozenset({"0", "no", "off", "false"})
_ON = frozenset({"1", "yes", "on", "true"})

_state: dict[str, str] = {"mode": "", "why": "", "failed": "", "chosen": "", "mac": "", "no_metal": "", "with": "", "hdr": ""}


def wanted() -> tuple[bool, str]:
    """(a thread of its own is wanted, why not)."""
    if os.environ.get(ENV, "").strip().lower() in _OFF:
        return False, f"switched off ({ENV}=0)"
    return True, ""


def mac_way(value: object) -> str:
    """The stored choice as one of the two."""
    return OPENGL if str(value or "").strip().lower() == OPENGL else METAL


def choose_mac_way(value: object) -> bool:
    """The Mac's choice as the settings hold it; True when it is another.
    Chosen anew, Metal is tried again though it failed before."""
    way = mac_way(value)
    changed = way != mac_way(_state["mac"])
    _state["mac"] = way
    if changed:
        _state["no_metal"] = ""
    return changed


def is_hdr(value: object) -> bool:
    """The stored choice of HDR_KEY; never chosen, the system's own."""
    text = str(value if value is not None else "").strip().lower()
    return text in _ON if text else sys.platform == "darwin"


def choose_hdr(value: object) -> None:
    """HDR to the screen or not, as the settings hold it."""
    _state["hdr"] = "1" if is_hdr(value) else ""


def hdr() -> bool:
    """HDR goes to a screen that shows it. DOPEIPTV_HDR=1 or 0 goes before
    the setting."""
    said = os.environ.get(HDR_ENV, "").strip().lower()
    return said in _ON if said in _ON | _OFF else bool(_state["hdr"])


def metal() -> tuple[bool, str]:
    """(Metal shows the picture on a Mac, why not)."""
    if os.environ.get(METAL_ENV, "").strip().lower() in _OFF:
        return False, f"switched off ({METAL_ENV}=0)"
    if mac_way(_state["mac"]) == OPENGL:
        return False, "OpenGL chosen"
    return not _state["no_metal"], _state["no_metal"]


def note_metal_failed(reason: str) -> None:
    """Every picture after that is shown with OpenGL in this run."""
    _state["no_metal"] = reason or "unknown"


def shown_with(what: str) -> None:
    """What the Mac's picture is shown with now, for the report's line."""
    _state["with"] = what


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


def with_what() -> str:
    """What the Mac's picture is shown with ("" elsewhere, or not yet)."""
    return _state["with"] if _state["mode"] == THREAD else ""


def mode() -> str:
    return _state["mode"]


def why() -> str:
    return _state["why"]


def line() -> str:
    """The report's line: "Video: own thread", "Video: window thread
    (fallback: ...)", or nothing known yet."""
    m = _state["mode"]
    if m == THREAD:
        what = f" ({_state['with']})" if _state["with"] else ""
        return "Video: own thread" + what
    if m == WINDOW:
        return f"Video: window thread ({_state['why']})" if _state["why"] else "Video: window thread"
    if pending():
        return "Video: own thread (not started yet)"
    return "Video: not started yet"


def reset() -> None:
    """Tests only: as at start."""
    _state.update(dict.fromkeys(_state, ""))
