"""Deinterlacing: Automatic (the default), Always or Off. No Qt.

An interlaced live channel - 1080i and 576i are common on TV - shown as it
comes has combing on everything that moves, what people call a grainy
picture. Automatic, the default (``DEFAULT``): the player looks at each
picture and touches only those really sent as two fields, so a progressive
channel, a film or one's own file is left as it is. Always is ``yes``, Off
``no``. Either one doubles the frames (25i plays as 50 a second: more work).

The setting (``KEY``, Settings > Picture and sound, and the player's Video
menu): never written reads as the default, Automatic; a stored "true" - the old
switch turned on - as Always, "false" as Off (``mode``). Settings writes
"auto", "true" or "false" (``stored``), so an older app still reads Always
as on and anything else as off.

A channel's own Nerd setting (core/channel_prefs.py) wins over all of it.
"""
from __future__ import annotations

from typing import Any

KEY = "video_deinterlace"
AUTO = "auto"
ALWAYS = "always"
OFF = "off"
MODES = (AUTO, ALWAYS, OFF)
#: What a key never written means.
DEFAULT = AUTO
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


def player_value(choice: str) -> str:
    """The player's ``deinterlace`` for *choice*: "auto", "yes" or "no"."""
    return {ALWAYS: "yes", AUTO: "auto"}.get(choice, "no")


def words(choice: str, active: Any = None) -> str:
    """The stats' line: the mode, and what the player does with it."""
    if choice == AUTO and isinstance(active, bool):
        return "auto - " + ("on" if active else "off")
    return {AUTO: "auto", ALWAYS: "on", OFF: "off"}.get(choice, "auto")
