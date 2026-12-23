"""Sound beside a picture: one's own music or a radio station, and a
channel, a film or an episode, at once - or one of them. No Qt.

One choice with three answers (``KEY``, the household's, synced): ask, the
default; both; one at a time. An older app's switch (``OLD_KEY``) turned
off means one at a time, and is written along with the new one so that such
an app follows it. ``decide`` says what a start does, the question itself
is the window's (ui/mw_side_music.py)."""
from __future__ import annotations

from typing import Any, Protocol

KEY = "sound_beside_video"
OLD_KEY = "music_with_video"
ASK, BOTH, ONE = "ask", "both", "one"
CHOICES = (ASK, BOTH, ONE)


class Settings(Protocol):
    def value(self, key: str, default: Any = None) -> Any: ...
    def setValue(self, key: str, value: Any) -> None: ...  # noqa: N802 - Qt's name


def choice(settings: Settings | None) -> str:
    """The choice in force."""
    if settings is None:
        return ASK
    got = str(settings.value(KEY, "") or "")
    if got in CHOICES:
        return got
    return ONE if str(settings.value(OLD_KEY, "true")).lower() == "false" else ASK


def old_value(new: str) -> str:
    """What an older app reads for *new*."""
    return "false" if new == ONE else "true"


def store(settings: Settings, new: str) -> None:
    if new in CHOICES:
        settings.setValue(KEY, new)
        settings.setValue(OLD_KEY, old_value(new))


def decide(chosen: str, *, already: bool, asked: bool, radio: bool) -> str:
    """BOTH, ONE or ASK for a start that would have a sound and a picture at
    once. *already*: they play so now (it was answered). *asked*: a person
    at this screen started it - nobody else can answer (the phone remote, a
    paired device, Home Assistant): then as it was before there was a
    question, music beside the picture and a station (*radio*) alone."""
    if chosen != ASK:
        return chosen
    if already:
        return BOTH
    if asked:
        return ASK
    return ONE if radio else BOTH
