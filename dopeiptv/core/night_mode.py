"""Night mode for the sound: loud adverts, bangs and scenes brought down
towards the level of speech, so the volume can stay where it is late at
night. Never louder than without it, and plain speech - the news - is left
as it is.

The player does it (player/src/audio/effects/night.rs), told with a word of
its own, ``night-mode``. It is applied on the fly, the stream keeps playing,
and it holds from stream to stream on that core: through channel changes,
the rewind buffer and the pop-out. Sound sent untouched to an amplifier is
left alone.
"""

from __future__ import annotations

from typing import Any, Protocol

#: The setting (QSettings key), "true" / "false".
KEY = "night_mode"


class Readable(Protocol):
    def value(self, key: str, default: Any = None) -> Any: ...


class Writable(Readable, Protocol):
    def setValue(self, key: str, value: Any) -> None: ...  # noqa: N802 - Qt's name


def enabled(settings: Readable | None) -> bool:
    """Whether night mode is on (off unless the user turned it on)."""
    if settings is None:
        return False
    try:
        return str(settings.value(KEY, "false")).lower() == "true"
    except Exception:
        return False


def store(settings: Writable | None, on: bool) -> None:
    """Remember night mode for the next start."""
    if settings is not None:
        settings.setValue(KEY, "true" if on else "false")


def is_on(core: Any) -> bool:
    """Whether *core* plays with night mode now."""
    return str(core["night-mode"]) == "yes"


def apply(core: Any, on: bool) -> bool:
    """Night mode on or off on *core*. Whether it took; never raises."""
    try:
        core["night-mode"] = "yes" if on else "no"
        return True
    except Exception:
        return False
