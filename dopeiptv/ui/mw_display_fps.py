"""Nerd's display sync and motion interpolation told the screen's refresh
rate, in the window (``_DisplayFpsMixin``).

The picture is drawn through libmpv's render API, whose output tells mpv
no refresh rate: with Nerd > Player's Display sync (video-sync
display-resample or display-vdrop) mpv fell back to audio sync, and motion
interpolation - which needs display sync - never engaged. While either is
on (``nerd.Nerd.display_fps_wanted``), mpv's display-fps-override is the
refresh rate of the screen the picture is on: the pop-out's while the
picture is popped out, else the player's own window's (QScreen's
refreshRate). It follows that window to another screen
(QWindow.screenChanged) and the screen's rate as it changes
(QScreen.refreshRateChanged - Nerd's refresh rate that follows the video
switches it, ui/mw_refresh.py). Both off, it is put back to 0 - mpv's own:
no override - on the core it was set on; for everyone else nothing is ever
told.

Looked at as a stream begins (the player's ``first_frame``: a core made
since - the first, a fallback's - gets it), as Nerd's settings change, as
the picture pops out or comes back, and on those two signals: no timer.
Only the window's thread sets the property, as it sets every other; the
picture's own thread is never touched. Mixed into MainWindow; it never
raises.
"""
from __future__ import annotations

import weakref
from typing import Any

from PyQt6.QtCore import QTimer

from ..core import nerd
from ..core.log import log

#: A refresh rate a screen may say, in Hz: anything else is no rate.
RATE_MIN, RATE_MAX = 10.0, 1000.0
#: What display-fps-override goes back to: mpv's own, no override.
UNSET = 0.0


def screen_rate(screen: Any) -> float | None:
    """*screen*'s refresh rate, or None for none it can say."""
    if screen is None:
        return None
    try:
        rate = float(screen.refreshRate())
    except Exception:
        return None
    if not RATE_MIN <= rate <= RATE_MAX:        # NaN is no rate either
        return None
    return round(ntsc(rate), 3)


#: Whole rates a system says for a screen that runs at n * 1000/1001 Hz:
#: Windows' display settings give 59 for 59.94 and 23 for 23.976.
_NTSC_BELOW = (23, 29, 47, 59, 71, 119, 143, 239)


def ntsc(rate: float) -> float:
    """*rate* as the screen really runs it: a whole 59 (Windows rounds
    59.94 Hz down) is 60 * 1000/1001 - display sync timed to 59 drifts."""
    if rate.is_integer() and int(rate) in _NTSC_BELOW:
        return (rate + 1) * 1000 / 1001
    return rate


def _disconnect(signal_of, slot) -> None:
    """*slot* off a signal of an object that may be gone already."""
    try:
        signal_of().disconnect(slot)
    except (TypeError, RuntimeError):
        pass


class _DisplayFpsMixin:
    #: The core display-fps-override was set on (weakly), the rate and the
    #: option name that took.
    _dfps_core: weakref.ReferenceType | None = None
    _dfps_rate = UNSET
    _dfps_name = ""
    #: The window and the screen it follows while it is wanted.
    _dfps_window: Any = None
    _dfps_screen: Any = None

    def _dfps_arm(self) -> None:
        """The window is up: looked at as each stream begins, and now."""
        p = getattr(self, "player", None)
        if p is not None:
            try:
                p.first_frame.connect(self._dfps_frame)
            except (AttributeError, TypeError) as e:
                log.debug("display fps: not told as streams begin (%s)", e)
        self._dfps_sync()

    def _dfps_frame(self, _ahead: float = 0.0) -> None:
        self._dfps_sync()

    def _dfps_soon(self) -> None:
        """Once the window the picture is on is settled (the pop-out shown
        or gone)."""
        QTimer.singleShot(0, self._dfps_sync)

    def _dfps_sync(self, *_args: Any) -> None:
        try:
            self._dfps_apply()
        except Exception as e:
            log.debug("display fps: %s", e)

    def _dfps_picture_window(self) -> Any:
        """The QWindow the picture is on: the pop-out's while it is up,
        else the player's own window's."""
        pop = getattr(self, "_popout_win", None)
        p = getattr(self, "player", None)
        win = pop if pop is not None else (p.window() if p is not None else None)
        try:
            return win.windowHandle() if win is not None else None
        except RuntimeError:
            return None

    def _dfps_core_now(self) -> Any:
        p = getattr(self, "player", None)
        return getattr(getattr(p, "video", None), "mpv", None)

    def _dfps_apply(self) -> None:
        n = nerd.current()
        if not n.display_fps_wanted():
            self._dfps_follow(None, None)
            if self._dfps_core is not None:
                # The person's own mpv options setting it now are theirs:
                # left as those options put it on the core, only forgotten
                # here.
                self._dfps_put_back(theirs=bool(n.typed_keys() & set(nerd.DISPLAY_FPS)))
            return
        handle = self._dfps_picture_window()
        try:
            screen = handle.screen() if handle is not None else None
        except RuntimeError:
            handle, screen = None, None
        self._dfps_follow(handle, screen)
        rate = screen_rate(screen)
        core = self._dfps_core_now()
        if core is not None and rate is not None:
            self._dfps_set(core, rate)

    def _dfps_follow(self, handle: Any, screen: Any) -> None:
        """Followed: *handle* to another screen, *screen*'s rate as it
        changes - each only while it is the one the picture is on."""
        if handle is not self._dfps_window:
            old, self._dfps_window = self._dfps_window, None
            if old is not None:
                _disconnect(lambda: old.screenChanged, self._dfps_sync)
            if handle is not None:
                try:
                    handle.screenChanged.connect(self._dfps_sync)
                    self._dfps_window = handle
                except (AttributeError, RuntimeError, TypeError) as e:
                    log.debug("display fps: the window not followed (%s)", e)
        if screen is not self._dfps_screen:
            old, self._dfps_screen = self._dfps_screen, None
            if old is not None:
                _disconnect(lambda: old.refreshRateChanged, self._dfps_sync)
            if screen is not None:
                try:
                    screen.refreshRateChanged.connect(self._dfps_sync)
                    self._dfps_screen = screen
                except (AttributeError, RuntimeError, TypeError) as e:
                    log.debug("display fps: the screen not followed (%s)", e)

    def _dfps_set(self, core: Any, rate: float) -> None:
        """*rate* as *core*'s display-fps-override - by its older name on a
        libmpv that refuses the newer one; once per core and rate."""
        held = self._dfps_core() if self._dfps_core is not None else None
        if held is core and self._dfps_rate == rate:
            return
        names = (self._dfps_name,) if held is core and self._dfps_name else nerd.DISPLAY_FPS
        for name in names:
            try:
                core[name] = rate
            except Exception as e:
                log.debug("display fps: mpv refused %s (%s)", name, e)
                continue
            try:
                self._dfps_core = weakref.ref(core)
            except TypeError:
                self._dfps_core = None
            self._dfps_rate, self._dfps_name = rate, name
            log.info("display fps: mpv told the screen's %.3f Hz (Nerd's display sync)", rate)
            return

    def _dfps_put_back(self, theirs: bool = False) -> None:
        """Neither on: the override off again (mpv's own) on the core it
        was set on, while that is still the player's - unless the person's
        own options set it now (*theirs*)."""
        ref, self._dfps_core = self._dfps_core, None
        name, self._dfps_name = self._dfps_name, ""
        self._dfps_rate = UNSET
        core = ref() if ref is not None else None
        if theirs or core is None or not name or core is not self._dfps_core_now():
            return
        try:
            core[name] = UNSET
            log.info("display fps: back to mpv's own (Nerd's display sync off)")
        except Exception as e:
            log.debug("display fps: not put back (%s)", e)
