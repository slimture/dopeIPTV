"""Can this copy's player and ffmpeg read what streams come in, no Qt.

A player or an ffmpeg built without a reader opens nothing of that kind and
says only "invalid data": Homebrew's FFmpeg is built without libxml2, so the
Apple Silicon build up to 1.7.2 played no DASH (.mpd) channel at all,
ClearKey's included, and nothing said why. So:

- ``ffmpeg_lacks`` - what the app's ffmpeg cannot read or write of what it
  is asked to (``FFMPEG_NEEDS``: DASH, HLS, MP4 and MPEG-TS in, MPEG-TS and
  MP4 out), asked once per program; ``ffmpeg_reads`` one of them;
- ``mpv_lacks`` - the readers the player's libmpv has not (``MPV_NEEDS``),
  from its ``demuxer-lavf-list``; ``note_player`` keeps the player's list
  as its core is made, and ``player_reads`` says - True, False, or None
  while it is not known;
- ``--self-check`` fails a build whose player or ffmpeg lacks any of them
  (app.py), so a build without one never ships again.
"""
from __future__ import annotations

import subprocess
import threading
from collections.abc import Iterable
from typing import Any

from .log import log

#: What the app's ffmpeg is asked to do: read a channel of each kind (an
#: encrypted one into the rewind buffer, a recording, a cast) and write the
#: buffer's MPEG-TS and a recording's MP4.
FFMPEG_NEEDS: dict[str, tuple[str, ...]] = {
    "demuxers": ("dash", "hls", "mov", "mpegts"),
    "muxers": ("mpegts", "mp4"),
}
#: The readers the player opens a channel with by itself.
MPV_NEEDS: tuple[str, ...] = ("dash", "hls", "mov", "mpegts")

_lock = threading.Lock()
_ffmpeg: dict[str, dict[str, frozenset[str]]] = {}
_player: list[frozenset[str]] = []


def parse_formats(text: str) -> frozenset[str]:
    """The format names ``ffmpeg -demuxers`` or ``-muxers`` lists: each row
    after the ``--`` line, three flag columns (" D ", "DE ", "D d" - FFmpeg 7
    added the device column; older ones a space there) then its names,
    several joined by a comma ("mov,mp4,m4a,3gp,3g2,mj2")."""
    names: set[str] = set()
    rows = text.splitlines()
    start = next((i + 1 for i, row in enumerate(rows) if row.strip() == "--"), 0)
    for row in rows[start:]:
        flags, rest = row[1:4], row[4:].split()
        if not row.startswith(" ") or not rest or not flags.strip() \
                or not set(flags) <= set("DEd "):
            continue
        names.update(n for n in rest[0].split(",") if n)
    return frozenset(names)


def _formats(exe: str) -> dict[str, frozenset[str]]:
    with _lock:
        if exe in _ffmpeg:
            return _ffmpeg[exe]
    from .player_exec import NO_WINDOW
    got: dict[str, frozenset[str]] = {}
    for kind in FFMPEG_NEEDS:
        try:
            out = subprocess.run([exe, "-hide_banner", f"-{kind}"], capture_output=True,
                                 text=True, timeout=15, creationflags=NO_WINDOW,
                                 stdin=subprocess.DEVNULL)
            got[kind] = parse_formats(out.stdout)
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            log.info("media check: %s -%s could not be asked (%s)", exe, kind, type(e).__name__)
            got[kind] = frozenset()
    with _lock:
        _ffmpeg[exe] = got
    return got


def ffmpeg_lacks(exe: str) -> list[str]:
    """What of ``FFMPEG_NEEDS`` the ffmpeg at *exe* has not, as "dash
    reader" / "mp4 writer"; [] when it has it all."""
    have = _formats(exe)
    out = []
    for kind, names in FFMPEG_NEEDS.items():
        word = "reader" if kind == "demuxers" else "writer"
        out += [f"{n} {word}" for n in names if n not in have.get(kind, frozenset())]
    return out


def ffmpeg_reads(exe: str, name: str) -> bool:
    """Whether the ffmpeg at *exe* has the reader *name* ("dash")."""
    return name in _formats(exe).get("demuxers", frozenset())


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
        _ffmpeg.clear()
        _player.clear()
