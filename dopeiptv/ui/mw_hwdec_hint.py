"""Hardware decoding suggested once, in the window (MainWindow mixin; what
it decides with is core/hwdec.py's ``Struggle``).

Software decoding is the default, and the right one wherever the processor
keeps up. Where it does not - 4K HEVC on an older computer - the picture
drops frames and nobody knows why. So while hardware decoding is off, not
chosen by the environment and not suggested before (``hwdec.suggest_wanted``),
a light look every ``TICK_MS`` reads the docked player's numbers (frames
dropped, the codec, what decodes, whether it plays) and the process's
processor time. When ``Struggle`` says the processor did not keep up, a
decision card says so once, ever, on this computer (``hwdec.SUGGESTED_KEY``),
whatever the answer: Turn on chooses "On - safe" (``hwdec.SAFE``) - it needs
no restart and works with any GL context - for the next stream; Settings >
Picture and sound has the rest. Nothing is said to a kids profile, and the
card names nothing of what plays. The look stops for good once it has said
it, or once hardware decoding is chosen.
"""

from __future__ import annotations

import os
import time

from PyQt6.QtCore import QTimer

from ..core import hwdec
from ..core.log import log
from ..i18n import tr
from ..media.players import lacks


class _HwdecHintMixin:
    #: How often the player's numbers are looked at while it watches.
    TICK_MS = 2000

    def _hwdec_hint_arm(self) -> None:
        """From the end of the window's ``__init__``: watch only while it
        could ever say something."""
        self._hwdec_timer = None
        self._hwdec_url = None
        self._hwdec_struggle = hwdec.Struggle()
        if not self._hwdec_hint_wanted():
            return
        t = QTimer(self)
        t.setInterval(self.TICK_MS)
        t.timeout.connect(self._hwdec_tick)
        t.start()
        self._hwdec_timer = t

    def _hwdec_hint_wanted(self) -> bool:
        try:
            return not lacks("hwdec") and hwdec.suggest_wanted(
                self.settings.value("hwdec_mode", ""), os.environ, self.settings.value(hwdec.SUGGESTED_KEY, ""))
        except Exception:
            return False

    def _hwdec_hint_stop(self) -> None:
        t = getattr(self, "_hwdec_timer", None)
        if t is not None:
            t.stop()
            self._hwdec_timer = None

    def _hwdec_tick(self) -> None:
        if not self._hwdec_hint_wanted():
            self._hwdec_hint_stop()
            return
        p = getattr(self, "player", None)
        m = getattr(getattr(p, "video", None), "mpv", None)
        url = getattr(p, "current_url", None)
        if p is None or m is None or url is None:
            self._hwdec_struggle.reset()
            self._hwdec_url = None
            return
        if url != self._hwdec_url:
            self._hwdec_struggle.reset()
            self._hwdec_url = url
        try:
            seen = self.isVisible() and not self.isMinimized() and p.video.isVisible()
            playing = (seen and not p.audio_only()
                       and not (m.pause or m.paused_for_cache or m.seeking or m.core_idle)
                       and m.video_params is not None)
            drops = int(m.frame_drop_count or 0) + int(m.decoder_frame_drop_count or 0)
            kind, _name = hwdec.in_use(m.hwdec_current, True)
            codec, fps = m.video_format, m.container_fps
        except Exception:
            return
        if self._hwdec_struggle.feed(time.monotonic(), drops, time.process_time(),
                                     playing=playing, software=kind == hwdec.CPU,
                                     codec=codec, fps=fps):
            self._hwdec_suggest()

    def _hwdec_suggest(self) -> None:
        self._hwdec_hint_stop()
        if self._profile_kids():
            return
        log.info("hardware decoding suggested: the processor did not keep up "
                 "(frames dropped while it was busy)")
        self.settings.setValue(hwdec.SUGGESTED_KEY, "1")
        self._show_action_toast(tr("hwdec_struggle"), 0, self._hwdec_turn_on,
                                label=tr("hwdec_struggle_on"), decide=True,
                                key="hwdec_struggle")

    def _hwdec_turn_on(self) -> None:
        """The card's Turn on: "On - safe" from the next stream, as Settings
        stages it."""
        self.settings.setValue("hwdec_mode", hwdec.SAFE)
        p = getattr(self, "player", None)
        if p is not None and getattr(p, "video", None) is not None:
            p.video.hwdec_pref = hwdec.SAFE
        log.info("hardware decoding turned on from the suggestion (On - safe)")
        self._flash_status(tr("hwdec_struggle_done"), 8000)

    def _decoder_now(self) -> tuple[str, str]:
        """What decodes the docked player's picture now (``hwdec.in_use``):
        Settings > Picture and sound says it under its choice."""
        p = getattr(self, "player", None)
        m = getattr(getattr(p, "video", None), "mpv", None)
        if p is None or m is None or getattr(p, "current_url", None) is None:
            return hwdec.IDLE, ""
        try:
            has = not p.audio_only() and m.video_params is not None
            return hwdec.in_use(m.hwdec_current if has else None, has)
        except Exception:
            return hwdec.IDLE, ""


def decoder_words(kind: str, name: str) -> str:
    """The line under Settings' hardware decoding: what decodes now."""
    if kind == hwdec.ZERO_COPY:
        return tr("hwdec_now_direct").format(name=name)
    if kind == hwdec.COPY:
        return tr("hwdec_now_copy").format(name=name)
    if kind == hwdec.CPU:
        return tr("hwdec_now_cpu")
    return tr("hwdec_now_idle")
