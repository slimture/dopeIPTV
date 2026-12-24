"""Sound beside the picture: one's own songs, or a radio station, on a core
of their own.

A song started while a video plays - or a video started while a song plays -
goes on here, beside the docked player, instead of taking its place
(ui/mw_side_music.py decides). This is a second libmpv core that plays
sound alone: no video output, no window, no render context (``vid=no``,
``vo=null``), mpv's own scripts left out, the hook on what mpv opens by
itself installed as on every other core (media/open_guard.py). It is made
for the first song and ended (``close``) with the last, so nothing of it is
held while no music plays beside a video.

What it is handed is the person's own file, the home server's relay on
this computer (mw_music_server) or a radio station's address: never a
source's stream, so no rewind buffer and no account connection - one
connection stays one. A station (*station*) is opened as the docked player
opens one: judged as an address from outside, through the app's bridge, its
certificate checked (core/nerd.apply_stream) - or not at all. A core plays
one kind only: from a song to a station, or back, a new one is made, so
nothing of the one's way out is the other's.

``ended`` and ``failed`` come from mpv's event thread; Qt queues them onto
the thread the object lives on. ``ended`` is said once a song played to its
end and the core went idle; a song replaced by the next says nothing.
"""

from __future__ import annotations

import sys
from typing import Any

from PyQt6.QtCore import QObject, pyqtSignal

from ..core import sound_output
from ..core.log import log

#: mpv's own scripts this core never needs (an older libmpv that lacks some
#: of these options is tried with fewer, then none).
_UNUSED: tuple[dict[str, str], ...] = (
    {"load_scripts": "no", "ytdl": "no", "load_stats_overlay": "no", "load_osd_console": "no"},
    {"load_scripts": "no", "ytdl": "no"},
    {},
)


class SideMusic(QObject):
    """One song at a time on a sound-only core; the queue is the window's."""

    ended = pyqtSignal()
    failed = pyqtSignal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._core: Any = None
        self._device = sound_output.AUTO
        self.url = ""
        self.station = False
        self._applied = False
        #: The sound output and the audio filter asked for last.
        self._sound = (sound_output.AUTO, "")

    # -- the core ------------------------------------------------------------------------
    def _station_options(self, core: Any) -> None:
        """What the docked player's core has for a stream on the network."""
        for name, value in (("user-agent", "dopeIPTV/1.0"), ("network-timeout", 30),
                            ("demuxer-lavf-o", "reconnect=1,reconnect_streamed=1,"
                                               "reconnect_on_network_error=1,"
                                               "reconnect_delay_max=5"),
                            ("cache", "yes")):
            try:
                core[name] = value
            except Exception as e:
                log.debug("side music: %s not set (%s)", name, e)

    def _make(self) -> Any:
        from . import open_guard
        from .players import _libmpv, throwaway_mpv
        if _libmpv is None:
            return None
        last: Exception | None = None
        for extra in _UNUSED:
            try:
                core = throwaway_mpv(sound=True, vid="no", keep_open="no",
                                     force_window="no", **extra)
                break
            except Exception as e:      # an option this libmpv does not have
                last = e
        else:
            log.warning("side music: no core (%s)", last)
            return None
        if core is None:
            return None
        outputs = ""
        if sys.platform == "darwin":
            from ..core.platform_macos import extra_mpv_opts
            outputs = str(extra_mpv_opts().get("ao") or "")
        elif sys.platform.startswith("linux"):
            from .video_surface import _linux_audio_outputs
            outputs = _linux_audio_outputs(core)
        if outputs:
            try:
                core["ao"] = outputs
            except Exception as e:
                log.debug("side music: sound outputs not set (%s)", e)
        open_guard.install(core)

        @core.event_callback("end-file")
        def _on_end(evt: Any) -> None:
            try:
                data = evt.data
                reason = getattr(data, "reason", None)
                if reason == _libmpv.MpvEventEndFile.ERROR:
                    try:
                        why = _libmpv.ErrorCode.human_readable(data.error)
                    except Exception:
                        why = "playback failed"
                    self.failed.emit(str(why))
                elif reason == _libmpv.MpvEventEndFile.EOF:
                    self.ended.emit()
            except Exception:
                pass
        return core

    @property
    def made(self) -> bool:
        return self._core is not None

    # -- playing -------------------------------------------------------------------------
    def play(self, url: str, start: float = 0.0, volume: float | None = None,
             device: str = sound_output.AUTO, replaygain: str = "no", af: str = "",
             station: bool = False) -> bool:
        """*url* from *start* seconds, at *volume*, on *device*, with mpv's
        *replaygain* and the audio filter *af* ("" none: the equaliser's, as
        the docked player builds it); False where no core could be made or
        mpv would not take it. *station*: a radio station's address."""
        if station:
            from ..core import stream_address
            why = stream_address.refusal(url)       # a network stream alone
            if why:
                log.warning("side music: an address that is no stream (%s) is not opened", why)
                return False
        if self._core is not None and station != self.station:
            self.close()
        self.station = station
        if self._core is None:
            self._core = self._make()
            self._device = sound_output.AUTO
            if self._core is None:
                return False
            if station:
                self._station_options(self._core)
        self._sound = (device, af)
        core = self._core
        from . import open_guard
        try:
            if device != sound_output.AUTO and not sound_output.present(
                    device, core.audio_device_list):
                device = sound_output.AUTO
            if device != getattr(self, "_device", sound_output.AUTO):
                core["audio-device"] = device
                self._device = device
            if volume is not None:
                core["volume"] = max(0.0, min(130.0, float(volume)))
            core["start"] = f"{float(start):.3f}" if start > 0 else "none"
            for name, value in (("replaygain", replaygain), ("af", af)):
                try:
                    core[name] = value
                except Exception as e:
                    log.debug("side music: %s not set (%s)", name, e)
            core["pause"] = False
            if station:
                # Its way out and its certificate, as the docked player's:
                # one that cannot be checked is not opened (it raises).
                from ..core import nerd
                self._applied = nerd.apply_stream(core, None, self._applied,
                                                  url=url, opened=url)
            open_guard.expect(core, url)
            core.command("loadfile", url, "replace")
        except Exception as e:
            log.warning("side music: not opened (%s)", e)
            return False
        self.url = url
        return True

    def set_sound(self, device: str, af: str) -> None:
        """The sound output and the audio filter changed while a song plays:
        onto the core at once, nothing written while they are the same."""
        core = self._core
        if core is None or (device, af) == self._sound:
            return
        old, self._sound = self._sound, (device, af)
        try:
            if af != old[1]:
                core["af"] = af
            if device != old[0]:
                if device != sound_output.AUTO and not sound_output.present(
                        device, core.audio_device_list):
                    device = sound_output.AUTO
                if device != self._device:
                    core["audio-device"] = device
                    self._device = device
        except Exception as e:
            log.debug("side music: the sound not changed (%s)", e)

    def toggle_pause(self) -> None:
        self.set_paused(not self.paused)

    def set_paused(self, paused: bool) -> None:
        if self._core is not None:
            try:
                self._core["pause"] = bool(paused)
            except Exception:
                pass

    @property
    def paused(self) -> bool:
        try:
            return bool(self._core is not None and self._core.pause)
        except Exception:
            return False

    @property
    def idle(self) -> bool:
        """Nothing loaded: before the first song, or after the last ended."""
        try:
            return self._core is None or bool(self._core.idle_active)
        except Exception:
            return True

    def position(self) -> float:
        try:
            return float(self._core.playback_time or 0.0) if self._core is not None else 0.0
        except Exception:
            return 0.0

    def duration(self) -> float:
        try:
            return float(self._core.duration or 0.0) if self._core is not None else 0.0
        except Exception:
            return 0.0

    def icy_title(self) -> str:
        """What the station says is on now, or ""."""
        try:
            meta = (self._core.metadata if self._core is not None else None) or {}
        except Exception:
            return ""
        if not self.station or not isinstance(meta, dict):
            return ""
        return " ".join(str(meta.get("icy-title") or "").split())[:200]

    def seek(self, seconds: float) -> None:
        if self._core is not None:
            try:
                self._core.command("seek", f"{max(0.0, float(seconds)):.3f}", "absolute")
            except Exception:
                pass

    def set_volume(self, level: float) -> None:
        if self._core is not None:
            try:
                self._core["volume"] = max(0.0, min(130.0, float(level)))
            except Exception:
                pass

    def close(self) -> None:
        """The core ended - its sound output and memory let go. Never
        raises; never from mpv's own thread."""
        core, self._core, self.url = self._core, None, ""
        if core is None:
            return
        try:
            core.terminate()
        except Exception as e:
            log.debug("side music: core not ended cleanly (%s)", e)
