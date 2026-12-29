"""Nerd: an A–B loop and one frame at a time, in the player.

While Nerd is on, for what can be sought (a film, an episode, a recording,
one's own file - never a live channel, nor a programme from the archive,
which is loaded anew for every seek): the options menu's "Loop from here
(A)", "…to here (B)" - once A is set and the picture is past it - and "Stop
looping" (the player's ab-loop-a and ab-loop-b, which loop between them by
themselves); the loop's stretch is shaded on the seek bars. The window's
keys step one frame forward or back while paused (the player's frame-step and
frame-back-step). Every stream starts with no loop: the last one's is taken
off as the next opens (``_ab_fresh``, written only when there was one).

Mixed into EmbeddedPlayer; it reads the player's attributes.
"""
from __future__ import annotations

import math

from ..core import nerd
from ..core.log import log
from ..i18n import tr

#: How far past A the picture must be before B can be set (s).
MIN_SPAN = 0.2


class AbLoopMixin:
    def _ab_init(self) -> None:
        self._ab_a: float | None = None
        self._ab_b: float | None = None

    def _ab_seekable(self) -> tuple[float, float] | None:
        """(position, length) of what plays when it can be sought, else
        None."""
        m = self.video.mpv
        if (m is None or self.current_url is None or self._seek_mode != "vod"
                or getattr(self, "_local_buffer_enabled", False)):
            return None
        try:
            pos, dur = m.playback_time, m.duration
            pos, dur = float(pos), float(dur)
        except Exception:
            return None
        if not (math.isfinite(pos) and math.isfinite(dur)) or dur <= 1:
            return None
        return max(0.0, min(pos, dur)), dur

    def ab_offered(self) -> bool:
        """Nerd on, and something that can be sought plays."""
        return nerd.current().on and self._ab_seekable() is not None

    def ab_loop_from_here(self) -> bool:
        """A at the picture's place now; a B before it goes."""
        got = self._ab_seekable() if nerd.current().on else None
        if got is None:
            return False
        pos = got[0]
        try:
            m = self.video.mpv
            m["ab-loop-a"] = pos
            if self._ab_b is not None and self._ab_b <= pos + MIN_SPAN:
                m["ab-loop-b"] = "no"
                self._ab_b = None
        except Exception as e:
            log.debug("A-B loop: A not set: %s", e)
            return False
        self._ab_a = pos
        self._ab_marks()
        return True

    def ab_loop_to_here(self) -> bool:
        """B at the picture's place now, past A: the loop runs."""
        got = self._ab_seekable() if nerd.current().on else None
        if got is None or self._ab_a is None or got[0] < self._ab_a + MIN_SPAN:
            return False
        try:
            m = self.video.mpv
            m["ab-loop-b"] = got[0]
            # The picture is at B already: round from here, never waited for.
            m.command("seek", self._ab_a, "absolute+exact")
        except Exception as e:
            log.debug("A-B loop: B not set: %s", e)
            return False
        self._ab_b = got[0]
        self._ab_marks()
        return True

    def ab_loop_stop(self) -> None:
        m = self.video.mpv
        if m is not None:
            self._ab_fresh(m)

    def _ab_fresh(self, m) -> None:
        """No loop: written to *m* only when there was one."""
        if self._ab_a is None and self._ab_b is None:
            return
        self._ab_a = self._ab_b = None
        for prop in ("ab-loop-a", "ab-loop-b"):
            try:
                m[prop] = "no"
            except Exception as e:
                log.debug("A-B loop: %s not taken off: %s", prop, e)
        self._ab_marks()

    def _ab_marks(self) -> None:
        """The loop's stretch shaded on both seek bars (none without A)."""
        got = self._ab_seekable()
        span = None
        if got is not None and self._ab_a is not None:
            dur = got[1]
            span = (self._ab_a / dur, self._ab_b / dur if self._ab_b is not None else None)
        for bar in (self.seek, self.fs_seek):
            bar.set_span(span)

    def frame_step(self, back: bool) -> bool:
        """One frame forward (or back) while paused - Nerd on, something that
        can be sought. True when asked of the player."""
        m = self.video.mpv
        if m is None or not self.ab_offered():
            return False
        try:
            if not m.pause:
                return False
            m.command("frame-back-step" if back else "frame-step")
            return True
        except Exception as e:
            log.debug("frame step: %s", e)
            return False

    def fill_ab_loop(self, menu) -> None:
        """The options menu's loop entries, only where they apply."""
        got = self._ab_seekable() if nerd.current().on else None
        if got is None:
            return
        menu.addAction(tr("ab_from_here"), self.ab_loop_from_here)
        if self._ab_a is not None and got[0] >= self._ab_a + MIN_SPAN:
            menu.addAction(tr("ab_to_here"), self.ab_loop_to_here)
        if self._ab_a is not None or self._ab_b is not None:
            menu.addAction(tr("ab_stop"), self.ab_loop_stop)
