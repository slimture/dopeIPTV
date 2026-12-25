"""FFmpeg's reconnect that asks for a finished file again and again (issue #83).

An answer that says no length (chunked, or ended by the connection closing)
has no end FFmpeg's HTTP reader knows. With ``reconnect`` on, the versions
named here take its ordinary end for a dropped connection and ask again from
there; a server that ignores the range answers with the whole file, and so
on, thousands of times in ten seconds. A playlist or a segment read that way
never ends, and an HLS channel never starts. FFmpeg's own fix is 6865eb18
(2026-11-19): in 9.0.3 and on its 9.1 branch, not in 9.1 itself.

So an HLS playlist is opened without FFmpeg's reconnect on those versions
(``off_for``): the HLS reader asks for its list over and over by itself, and
the app opens a channel that stops again. Everything else keeps it - a plain
endless stream has no list to go back to.
"""

from __future__ import annotations

import re
import subprocess
from urllib.parse import urlsplit

from .log import log
from .player_exec import NO_WINDOW

_VERSION = re.compile(r"n?(\d{1,3})\.(\d{1,3})(?:\.(\d{1,3}))?(?![\d.])")
_said: dict[str, str] = {}


def faulty(version: object) -> bool:
    """Whether FFmpeg *version* ("n9.1", "6.1.1-3ubuntu5") has the fault: all
    before 9.0.3, and 9.1.0. A build from git says no number: taken as new."""
    m = _VERSION.match(str(version or "").strip())
    if m is None:
        return False
    number = (int(m[1]), int(m[2]), int(m[3] or 0))
    return number < (9, 0, 3) or number == (9, 1, 0)


def is_hls(address: str) -> bool:
    """An http(s) address of an HLS playlist, by its path."""
    try:
        parts = urlsplit(address)
    except ValueError:
        return False
    return (parts.scheme.lower() in ("http", "https")
            and parts.path.lower().endswith((".m3u8", ".m3u")))


def off_for(address: str, version: object) -> bool:
    """Whether *address* is opened without FFmpeg's reconnect."""
    return is_hls(address) and faulty(version)


def program_version(exe: str) -> str:
    """The version the ffmpeg program *exe* says, asked once; "" for none."""
    if exe not in _said:
        said = ""
        try:
            out = subprocess.run([exe, "-hide_banner", "-version"], capture_output=True,
                                 text=True, errors="replace", timeout=10,
                                 creationflags=NO_WINDOW, stdin=subprocess.DEVNULL)
            m = re.match(r"ffmpeg version (\S+)", out.stdout)
            said = m[1] if m else ""
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            log.debug("ffmpeg: its version not read (%s)", type(e).__name__)
        _said[exe] = said
    return _said[exe]


def program_reconnects(address: str, exe: str | None) -> bool:
    """Whether the ffmpeg program *exe* is given its reconnect options for
    *address*. The program is only asked about an HLS playlist."""
    return not (exe and is_hls(address) and faulty(program_version(exe)))
