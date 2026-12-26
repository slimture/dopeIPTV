"""Can this copy's player read what streams come in, no Qt.

A player built without a reader opens nothing of that kind and says only
"invalid data", and nothing said why. So:

- ``mpv_lacks`` - the readers the player has not (``MPV_NEEDS``), from its
  ``demuxer-lavf-list``; ``note_player`` keeps the player's list as its core
  is made, and ``player_reads`` says - True, False, or None while it is not
  known;
- ``--self-check`` fails a build whose player lacks any of them (app.py), so
  a build without one never ships.
"""
from __future__ import annotations

import threading
from collections.abc import Iterable
from typing import Any

from .log import log

#: The readers the player opens a channel with by itself.
MPV_NEEDS: tuple[str, ...] = ("dash", "hls", "mov", "mpegts")

_lock = threading.Lock()
_player: list[frozenset[str]] = []


def lavf_names(value: Any) -> frozenset[str]:
    """mpv's ``demuxer-lavf-list`` as names - each entry may join several
    with a comma, as FFmpeg names its readers."""
    if not isinstance(value, (list, tuple)):
        return frozenset()
    names: set[str] = set()
    for entry in value:
        names.update(n for n in str(entry).split(",") if n)
    return frozenset(names)


def player_names(core: Any) -> frozenset[str]:
    """The readers of the player's *core*: its ``demuxer-lavf-list``
    property (python-mpv's attribute - its item access reads an option)."""
    return lavf_names(core.demuxer_lavf_list)


def mpv_lacks(names: Iterable[str]) -> list[str]:
    """The readers of ``MPV_NEEDS`` that a player listing *names* has not."""
    have = set(names)
    return [n for n in MPV_NEEDS if n not in have]


def note_player(core: Any) -> None:
    """The player's readers, read from its core once (``demuxer-lavf-list``);
    one that lacks any of ``MPV_NEEDS`` said in the log."""
    with _lock:
        if _player:
            return
    try:
        names = player_names(core)
    except Exception as e:          # never in the way of playing
        log.debug("media check: the player's readers not read: %s", e)
        return
    if not names:
        return
    with _lock:
        if _player:
            return
        _player.append(names)
    missing = mpv_lacks(names)
    if missing:
        log.warning("media check: this player cannot read %s", ", ".join(missing))


def player_reads(name: str) -> bool | None:
    """Whether the player has the reader *name*; None while it is not known
    (no core made yet)."""
    with _lock:
        return (name in _player[0]) if _player else None


def forget() -> None:
    """Everything asked forgotten (the tests)."""
    with _lock:
        _player.clear()
