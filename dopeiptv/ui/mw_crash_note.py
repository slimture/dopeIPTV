"""What plays, in the crash file, from the window (`_CrashNoteMixin`):
core/crash_note.py's lines, so a crash outside Python is told with what
played then - technical words alone.

A look every `LOOK_MS` (`_crash_note_tick`, armed at the end of __init__
only where this run has a crash file - none from a terminal): the docked
player's group and way, what its core says of the stream and its decoding,
where the picture is drawn, the music core and multiview's cells beside it;
written only when it changed (core/crash_note.Note), emptied when nothing
plays. While what plays is private (privacy.playing_private) or the demo
keeps nothing (privacy.keeping_nothing) the note is empty: nothing of it is
kept. The window's close says so in it (`_crash_note_closing`, closeEvent's
first step once closing is decided). It only reads, never raises, and sets
nothing on any core."""

from __future__ import annotations

import os
from typing import Any
from urllib.parse import urlsplit

from PyQt6.QtCore import QTimer

from ..core.log import log

#: How often what plays is looked at.
LOOK_MS = 3000
_LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def route_of(url: str, buffer: bool, proxy: str, bridged: bool) -> str:
    """How the stream at *url* comes to the player: the rewind buffer, a
    server on this computer, a file, the app's bridge or another proxy, or
    straight - a word of core/crash_note.ROUTES, the address never kept."""
    if buffer:
        return "buffer"
    text = str(url or "")
    parts = urlsplit(text)
    if parts.scheme in ("", "file") or os.path.isabs(text):
        return "file"
    if (parts.hostname or "") in _LOOPBACK:
        return "local"
    if proxy:
        return "bridge" if bridged else "proxy"
    return "direct"


def _read(core: Any, name: str) -> Any:
    """A property of *core* as python-mpv reads it, None for one it has
    not or cannot say."""
    if core is None:
        return None
    try:
        return getattr(core, name)
    except Exception:
        return None


class _CrashNoteMixin:
    _crash_note: Any = None
    _crash_note_on = False
    _crash_note_timer: QTimer | None = None

    def _crash_note_arm(self) -> None:
        """The look begins - only where this run writes a crash file. The
        words themselves (core/crash_note) are read at the first look, off
        the start."""
        try:
            from ..core import report
            if report._crash_fh is None:
                return
            self._crash_note_on = True
            t = QTimer(self)
            t.setInterval(LOOK_MS)
            t.timeout.connect(self._crash_note_tick)
            t.start()
            self._crash_note_timer = t
        except Exception as e:
            log.debug("crash note: not armed: %s", e)

    def _crash_note_now(self) -> Any:
        """The note, made at its first use; None where it is not armed."""
        if self._crash_note is None and self._crash_note_on:
            from ..core import crash_note, report
            self._crash_note = crash_note.Note(report.note_playing)
        return self._crash_note

    def _crash_note_tick(self) -> None:
        try:
            note = self._crash_note_now()
        except Exception as e:
            log.debug("crash note: not made: %s", e)
            return
        if note is None:
            return
        try:
            note.update(self._crash_note_lines())
        except Exception as e:
            log.debug("crash note: not written: %s", e)

    def _crash_note_closing(self) -> None:
        """The window closes: said in the note, the look stopped."""
        t, self._crash_note_timer = self._crash_note_timer, None
        if t is not None:
            t.stop()
        try:
            note = self._crash_note_now()
            if note is None:
                return
            note.update(self._crash_note_lines())
            note.closing()
        except Exception as e:
            log.debug("crash note: closing not written: %s", e)

    def _crash_note_beside(self) -> list[str]:
        out = []
        try:
            if self._sm_on():
                out.append("radio (sound only)" if self._sm_station() else "music (sound only)")
        except Exception:
            pass
        win = getattr(self, "_multiview_win", None)
        try:
            if win is not None and win.isVisible():
                cells = [c for c in getattr(win, "cells", ()) if getattr(c, "url", None)]
                if cells:
                    out.append(f"multiview, {len(cells)} cells playing")
        except Exception:
            pass
        return out

    def _crash_note_lines(self) -> list[str]:
        """What plays now as the note says it, [] when nothing does or what
        plays is private."""
        from ..core import crash_note, privacy, video_mode
        if privacy.playing_private() or privacy.keeping_nothing():
            return []
        beside = self._crash_note_beside()
        p = getattr(self, "player", None)
        url = getattr(p, "current_url", None) if p is not None else None
        if not url:
            return crash_note.beside_words(beside)
        core = getattr(getattr(p, "video", None), "mpv", None)
        proxy, bridged = "", False
        if core is not None:
            try:
                proxy = str(core["http-proxy"] or "")
            except Exception:
                proxy = ""
            if proxy:
                from ..core import net_bridge
                bridged = net_bridge.bridge_at(proxy) is not None
        route = route_of(str(url), getattr(p, "_dvr", None) is not None, proxy, bridged)
        from ..core.player_info import decoder, decoder_words
        params = _read(core, "video_params") or {}
        if not isinstance(params, dict):
            params = {}
        try:
            from PyQt6.QtGui import QGuiApplication
            platform = QGuiApplication.platformName()
        except Exception:
            platform = ""
        return crash_note.words(
            group=str(getattr(self, "_playing_group", None) or ""), route=route,
            container=_read(core, "file_format"), video=_read(core, "video_format"),
            width=params.get("w"), height=params.get("h"),
            audio=_read(core, "audio_codec_name"), asked=_read(core, "hwdec"),
            decoding=decoder_words(*decoder(core)) if core is not None else "",
            picture=video_mode.line().removeprefix("Video: "), platform=platform,
            beside=beside)
