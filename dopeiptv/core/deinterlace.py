"""Deinterlacing: Automatic (the default), Always or Off. No Qt.

An interlaced live channel - 1080i and 576i are common on TV - shown as it
comes has combing on everything that moves, what people call a grainy
picture. Automatic is mpv's ``deinterlace=auto``: only the frames the stream
flags as interlaced are deinterlaced, so a progressive channel, a film or
one's own file is left as it is. Always is ``yes``, Off ``no``. Either one
doubles the frames (25i plays as 50 a second: more work). Automatic is the
default (``DEFAULT``): the app's own player looks at each picture and
touches only those really sent as two fields, not all that are flagged so.

The setting (``KEY``, Settings > Picture and sound, and the player's Video
menu): never written reads as the default, Automatic; a stored "true" - the old
switch turned on - as Always, "false" as Off (``mode``). Settings writes
"auto", "true" or "false" (``stored``), so an older app still reads Always
as on and anything else as off.

A libmpv older than the one that added ``auto`` (0.37 refuses it) gets
``no`` in its place unless Always was chosen (``mpv_value``; the player
finds out once per core and says it in the log once - never on screen, and
never a play that fails for it). A channel's own Nerd setting
(core/channel_prefs.py) wins over all of it.
"""
from __future__ import annotations

from typing import Any

KEY = "video_deinterlace"
AUTO = "auto"
ALWAYS = "always"
OFF = "off"
MODES = (AUTO, ALWAYS, OFF)
#: What a key never written means.
DEFAULT = AUTO         # dopeplayer touches only pictures sent as fields
_READ = {"auto": AUTO, "true": ALWAYS, "yes": ALWAYS, "on": ALWAYS, "always": ALWAYS,
         "false": OFF, "no": OFF, "off": OFF}
_STORED = {AUTO: "auto", ALWAYS: "true", OFF: "false"}


def mode(value: Any) -> str:
    """The mode a stored value means: none (never written) or anything
    unread is the default (Automatic); "auto" Automatic, "true" Always, "false"
    Off."""
    if isinstance(value, bool):
        return ALWAYS if value else OFF
    return _READ.get(str(value).strip().lower(), DEFAULT) if value is not None else DEFAULT


def stored(choice: str) -> str:
    """What Settings writes for *choice*."""
    return _STORED.get(choice, _STORED[DEFAULT])


#: The parts of an mpv message's prefix that are the deinterlacing filter's:
#: the video chain ("vf"), the filter that puts it in ("userdeint") and the
#: wrapper that makes bwdif, VA-API's vavpp (zero-copy decoding) or
#: d3d11vpp for it ("user_filter_wrapper": "Creating filter 'vavpp'
#: failed." - libmpv 0.37's own words, tests/test_deinterlace.py).
FILTER_NAMES = frozenset(("vf", "userdeint", "deint", "user_filter_wrapper", "vavpp",
                          "bwdif", "yadif", "d3d11vpp", "autoconvert", "auto_filters"))
#: Words in a message's text that say it is about deinterlacing.
FILTER_WORDS = ("deinterlac", "bwdif", "vavpp", "yadif", "d3d11vpp")


def about_filter(prefix: Any, text: Any = "") -> bool:
    """Whether an mpv message from *prefix* saying *text* is the
    deinterlacing filter's."""
    parts = str(prefix or "").strip().lower().split("/")
    if any(p in FILTER_NAMES for p in parts):
        return True
    said = str(text or "")[:400].lower()
    return any(w in said for w in FILTER_WORDS)


def mpv_value(choice: str, takes_auto: bool = True) -> str:
    """mpv's ``deinterlace`` for *choice*: "auto", "yes" or "no" - "no" for
    Automatic on a libmpv that does not take "auto"."""
    if choice == ALWAYS:
        return "yes"
    if choice == AUTO:
        return "auto" if takes_auto else "no"
    return "no"


def words(choice: str, active: Any = None, takes_auto: bool = True) -> str:
    """The stats' line: the mode, and what this core does with it."""
    if choice == AUTO and not takes_auto:
        return "auto - off (this libmpv has no auto)"
    if choice == AUTO and isinstance(active, bool):
        return "auto - " + ("on" if active else "off")
    return {AUTO: "auto", ALWAYS: "on", OFF: "off"}.get(choice, "auto")
