"""The easier way of drawing tried where the picture loses frames (MainWindow
mixin; what it decides with is core/picture_ease.py's ``Trial``).

A computer without a graphics card is known by name as the picture starts
(media/video_surface.py); a weak one only by the frames it loses. A light
look every ``TICK_MS`` reads what the docked player says of itself - the
frames lost, the rate, whether it plays - and sets nothing but the scaling
options, on a picture that already stutters. It stops for good once the easy
way is kept, once it did not help ``Trial.TRIES`` times, and at once where
the picture was drawn the easy way from the start, or may not be
(``_MpvGLWidget.EASES``: the window-thread surface on macOS).
"""

from __future__ import annotations

import time

from PyQt6.QtCore import QTimer

from ..core import picture_ease
from ..core.log import log


class _PictureEaseMixin:
    #: How often the player's numbers are looked at.
    TICK_EASE_MS = 2000

    def _picture_ease_arm(self) -> None:
        """From the end of the window's ``__init__``."""
        self._ease_trial = picture_ease.Trial()
        self._ease_had: list = []
        self._ease_core = None
        self._ease_url = None
        t = QTimer(self)
        t.setInterval(self.TICK_EASE_MS)
        t.timeout.connect(self._picture_ease_tick)
        t.start()
        self._ease_timer = t

    def _picture_ease_stop(self) -> None:
        self._ease_timer.stop()
        self._ease_core = None

    def _picture_ease_tick(self) -> None:
        p = getattr(self, "player", None)
        m = getattr(getattr(p, "video", None), "mpv", None)
        url = getattr(p, "current_url", None)
        if m is None or url is None:
            self._picture_ease_do(self._ease_trial.stream())
            self._ease_url = None
            return
        if not getattr(p.video, "EASES", True) or (
                picture_ease.is_easy(m) and not self._ease_trial.trying):
            self._picture_ease_stop()
            return
        if url != self._ease_url or m is not self._ease_core:
            self._picture_ease_do(self._ease_trial.stream())
            self._ease_url, self._ease_core = url, m
        try:
            playing = (self.isVisible() and not self.isMinimized() and p.video.isVisible()
                       and not p.audio_only()
                       and not (m.pause or m.paused_for_cache or m.seeking or m.core_idle)
                       and m.video_params is not None)
            drops, fps = m.frame_drop_count, m.estimated_vf_fps or m.container_fps
        except Exception:
            return
        self._picture_ease_do(self._ease_trial.feed(time.monotonic(), drops, fps, playing=playing))
        if self._ease_trial.done:
            self._picture_ease_stop()

    def _picture_ease_do(self, what: str) -> None:
        if what == "ease":
            self._ease_had = picture_ease.ease(self._ease_core)
            log.info("picture: frames are lost - the easy scaling tried")
        elif what == "back":
            if self._ease_core is not None:
                picture_ease.put_back(self._ease_core, self._ease_had)
            self._ease_had = []
            log.info("picture: the scaling put back as it was")
        elif what == "keep":
            picture_ease.note_kept()
            log.info("picture: the easy scaling helped, and stays")
