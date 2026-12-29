"""Where the sound goes: the system's default output, or a device the person
chose in the player's options menu ("Sound output"). No Qt.

The devices are the player's own (its ``audio-device-list``: a name it is opened
by and a description to show), read as from outside - at most
``DEVICES_MAX``, each name and description one line of plain text, cut
short. The choice is this computer's (``KEY``, the household's: never
synced nor in a backup - another computer has other devices); "System
default" (``AUTO``) stores nothing. A device chosen that is not there now
(a headset unplugged) is not handed to the player - the system's default plays,
and the player says so once (media/sound_output.py); the choice stays, so
the device is used again once it is back.
"""

from __future__ import annotations

import re
from typing import Any, Protocol

KEY = "audio_device"
#: The player's own word for the system's default output.
AUTO = "auto"
DEVICES_MAX = 64
NAME_MAX = 512
TEXT_MAX = 120


class Readable(Protocol):
    def value(self, key: str, default: Any = None) -> Any: ...


class Settings(Readable, Protocol):
    def setValue(self, key: str, value: Any) -> None: ...  # noqa: N802 - Qt's name


def _line(value: Any, most: int) -> str:
    if not isinstance(value, str):
        return ""
    text = "".join(c if c.isprintable() else " " for c in value[:most * 2])
    return " ".join(text.split())[:most]


def clean_name(value: Any) -> str:
    """A device's name as the player takes it: one line of printable text, at most
    NAME_MAX characters; "" for anything else."""
    return _line(value, NAME_MAX)


def chosen(settings: Readable | None) -> str:
    """The output chosen: a device's name, or AUTO."""
    if settings is None:
        return AUTO
    return clean_name(settings.value(KEY, "")) or AUTO


def store(settings: Settings | None, name: Any) -> str:
    """*name* chosen from now on (AUTO, or nothing, stores nothing); what
    is in force."""
    name = clean_name(name) or AUTO
    if settings is not None:
        if name == AUTO:
            remove = getattr(settings, "remove", None)
            if callable(remove):
                remove(KEY)
            else:
                settings.setValue(KEY, "")
        else:
            settings.setValue(KEY, name)
    return name


def devices(raw: Any) -> list[tuple[str, str]]:
    """The player's audio-device-list as (name, description) - its own "auto"
    left out (the menu has System default), each name once, at most
    DEVICES_MAX; a description it lacks is its name."""
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    if not isinstance(raw, list):
        return out
    for entry in raw[:DEVICES_MAX * 4]:
        if not isinstance(entry, dict):
            continue
        name = clean_name(entry.get("name"))
        if not name or name == AUTO or name in seen:
            continue
        seen.add(name)
        out.append((name, _line(entry.get("description"), TEXT_MAX) or _line(name, TEXT_MAX)))
        if len(out) >= DEVICES_MAX:
            break
    return out


#: How 2.0 and earlier named an output: the sound system, then the device.
_OLD = ("pulse/", "pipewire/", "wasapi/", "coreaudio/")


def renamed(name: str, raw: Any) -> str:
    """The device now listed that *name*, chosen in 2.0 or earlier, is: the
    same one under the player's name for it. *name* itself when it is listed
    as it is, is no such name, or its device is not there now."""
    if present(name, raw) or not name.startswith(_OLD):
        return name
    own = name.partition("/")[2]
    alike = [n for n, _d in devices(raw) if own and re.search(rf"[/:.]{re.escape(own)}$", n)]
    return alike[0] if len(alike) == 1 else name


def present(name: str, raw: Any) -> bool:
    """Whether the device *name* is among the player's now (AUTO always is)."""
    return name == AUTO or any(n == name for n, _d in devices(raw))
