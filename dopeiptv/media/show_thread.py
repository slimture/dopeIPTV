"""The picture shown by the player's own thread (dopeplayer's `Show`).

The thread that waits for a picture, draws it and swaps is the player's:
nothing on it is Python, so nothing the app does - a window being resized, a
list being painted, a garbage collection - can make a picture late by holding
Python's lock. The same on Linux, macOS and Windows; only what draws
differs. Linux: a GL context the player makes on the picture's native window.
Windows: Direct3D 11 in that window, and OpenGL by itself where that does not
work or DOPE_OPENGL is set (the log says which). macOS: Metal, in the app's layer (media/video_metal.MacMetal), or
the app's NSOpenGLContext (media/video_macos.MacGL), which the window's thread
puts on its view while the thread is held still.

`ShowRenderer` stands where media/video_thread.py's `_Renderer` stands and
answers to the same calls, all from the window's thread. Where the player
cannot do it (`OSError`: no EGL, a Wayland older than 1.23...) that one draws
as before; `DOPEIPTV_VIDEO_SHOW=0` asks for it.

HDR is made over to an ordinary picture until Settings > Picture and sound >
HDR on HDR screens is on (core/video_mode.hdr): then a film in HDR goes to a
screen that shows it as it is. The player goes over between films by itself,
and makes it over as before where the screen or the system cannot.
"""
from __future__ import annotations

import os
import sys
import threading
import time
import weakref
from typing import Any

from PyQt6.QtCore import QObject, Qt, QTimer
from PyQt6.QtGui import QGuiApplication, QSurface, QSurfaceFormat, QWindow

from ..core import video_mode
from ..core.log import log

ENV = "DOPEIPTV_VIDEO_SHOW"
#: How long a window that is going waits for the frame being drawn into it.
LET_GO_MS = 1000
#: How long the end waits for a frame that does not end.
END_MS = 5000
#: Looked at this often: until the first picture, and after it.
FIRST_LOOK_MS, LOOK_MS = 100, 2000
#: Uneven: a gap this many times the usual, and this many ms, over it. One
#: longer than STOP_MS is a pause or a jump.
LATE_TIMES, LATE_MS, STOP_MS = 1.5, 12.0, 2000.0
#: The first picture in a window seen again is waited for this long, to say so.
BACK_S = 10.0
#: Every picture shown this way now, told as the choice of HDR changes.
_LIVE: weakref.WeakSet[ShowRenderer] = weakref.WeakSet()


def wanted() -> bool:
    return os.environ.get(ENV, "").strip().lower() not in ("0", "no", "off", "false")


def hdr_chosen() -> None:
    """HDR was turned on or off: every picture at once, no stream touched."""
    for r in list(_LIVE):
        r.sync_hdr()


def _mac_room(window: Any) -> float:
    """How many times brighter than white the screen *window* (the picture's
    own, with its NSView) is on can go; any screen's before it is on one.
    1.0: an ordinary screen."""
    from AppKit import NSScreen
    view = getattr(window, "nsview", None)
    nswin = view.window() if view is not None else None
    screen = nswin.screen() if nswin is not None else None
    screens = [screen] if screen is not None else list(NSScreen.screens())
    return max((float(s.maximumPotentialExtendedDynamicRangeColorComponentValue()) for s in screens), default=1.0)


def hdr_here() -> bool:
    """HDR is chosen and may reach a screen here: what a site is asked for its
    HDR picture by. On a Mac it is on without being chosen, so its screens are
    asked; elsewhere the person's choice is enough."""
    if not video_mode.hdr() or sys.platform != "darwin":
        return video_mode.hdr()
    try:
        return video_mode.metal()[0] and _mac_room(None) > 1.0
    except Exception:
        return False


class ShowRenderer(QObject):
    """The player's thread for one surface. OSError when it cannot be."""

    def __init__(self, core: Any, name: str, told: Any, gl: Any = None,
                 fmt: QSurfaceFormat | None = None) -> None:
        super().__init__()
        self.setObjectName(name)
        self._core, self._told, self._gl = core, told, gl
        self.error = ""
        self.ready = threading.Event()
        self._window: Any = None        # what it draws into
        self._on = 0                    # its native handle, as the thread has it
        self._shown = 0
        self._back: QTimer | None = None
        self._few = False
        self._first = self._failed = self._stopping = False
        self._entry: Any = None
        self._show: Any = self._make(gl, fmt)
        self._hdr = False               # the player was told it may show HDR
        self._hdr_said = ""
        self.sync_hdr()
        if gl is not None:
            gl.shown_by(self._show)
        core.picture_to(self._show)
        self._timer = QTimer(self)
        self._timer.setInterval(FIRST_LOOK_MS)
        self._timer.timeout.connect(self._look)
        self._timer.start()
        self.ready.set()
        _LIVE.add(self)

    # -- HDR --------------------------------------------------------------------------
    def _hdr_can(self) -> tuple[bool, str]:
        """(HDR may be handed to the screen, what the log says). On Wayland
        and Windows the player sees for itself whether the screen is in HDR;
        on a Mac it is told, of the screen the picture is on now."""
        if not video_mode.hdr():
            return False, "off"
        if sys.platform != "darwin":
            if QGuiApplication.platformName() == "xcb":
                return False, "not on X11"
            return True, "on, where the screen is in HDR"
        if not getattr(self._gl, "metal", False):
            return False, "only with Metal"
        try:
            room = _mac_room(self._window)
        except Exception as e:
            return False, f"the screen was not asked ({type(e).__name__})"
        if room <= 1.0:
            return False, "this screen does not show it"
        return True, f"on (the screen goes to {room:.1f} times white)"

    def sync_hdr(self) -> None:
        """The player told anew where the choice or the screen is another."""
        if self._show is None:
            return
        can, said = self._hdr_can()
        if can != self._hdr:
            self._hdr = can
            self._show.hdr(can)
            self._show.redraw()
        if said != self._hdr_said:
            if self._hdr_said or video_mode.hdr():
                log.info("HDR: %s (%s)", said, self.objectName())
            self._hdr_said = said

    def hdr_shown(self) -> bool | None:
        """A film in HDR is shown in HDR now, as the player says of the last
        picture (on a Mac its own layer does)."""
        if self._show is None or not self._hdr:
            return False
        if sys.platform != "darwin":
            return bool(self._numbers().hdr)
        seen = getattr(self._gl, "in_hdr", None)
        return bool(seen()) if callable(seen) else None

    @staticmethod
    def _make(gl: Any, fmt: QSurfaceFormat | None) -> Any:
        import dopeplayer
        if gl is not None:
            if getattr(gl, "metal", False):
                return dopeplayer.Show(gl.for_show(), metal=True)
            return dopeplayer.Show(gl.for_show())
        # The thread starts on a window never shown, let go of at once: the
        # picture's own has no native surface before there is a picture, and
        # the first one should not wait for all this.
        first = QWindow()
        first.setSurfaceType(QSurface.SurfaceType.OpenGLSurface)
        if fmt is not None:
            first.setFormat(fmt)
        first.create()
        wayland = QGuiApplication.platformName().startswith("wayland")
        show = dopeplayer.Show(int(first.winId()), wayland or None)
        if not show.window(None, END_MS):
            show.close()
            raise OSError("the first window was not let go of")
        first.destroy()
        return show

    # -- as _Renderer ---------------------------------------------------------------
    @property
    def rctx(self) -> Any:
        return self._show

    @property
    def frames(self) -> int:
        return self._numbers().shown if self._show is not None else self._shown

    @property
    def pending_since(self) -> float:
        """Since when a picture waits to be shown (0: none does, or there is
        nowhere to show it)."""
        if self._show is None or not self._on:
            return 0.0
        waiting = self._numbers().waiting_ms
        return time.monotonic() - waiting / 1000 if waiting else 0.0

    def start(self) -> None:
        pass

    def wake(self) -> None:
        pass

    def set_target(self, target: Any) -> None:
        show = self._show
        if show is None:
            return
        window = target.window if target.exposed else None
        if window is None:
            self._leave()
            return
        # A window made again has another handle, or the same number anew:
        # then release() was told of the old one first.
        handle = getattr(self._gl, "handle", 1) if self._gl is not None else int(window.winId())
        self._core.picture_size(target.w, target.h)
        show.size(target.w, target.h)
        if handle != self._on:
            if not show.window(handle, LET_GO_MS):
                log.warning("video thread: slow to go over to another window")
            self._on = handle
        self._window = window
        show.redraw()

    def _leave(self) -> bool:
        if self._on and self._show is not None:
            if not self._show.window(None, LET_GO_MS):
                # Still drawn into: let go of again when asked. The thread does
                # leave it once it is free, so it is handed over anew when it
                # is shown again (-1: no window's handle).
                self._on = -1
                return False
            self._on = 0
        self._window = None
        return True

    def release(self, window: Any) -> bool:
        """*window*'s native surface is about to go: nothing is drawn into it
        once this returns True."""
        if self._window is not window:
            return True
        ok = self._leave()
        if not ok:
            log.warning("video thread: did not let go of a window in %.1f s", LET_GO_MS / 1000)
        return ok

    def set_blank(self, blank: bool) -> None:
        if self._show is not None:
            self._show.black(blank)

    def redraw(self) -> None:
        if self._show is not None:
            self._show.redraw()

    def stop(self) -> None:
        self._stopping = True

    def isRunning(self) -> bool:
        if self._stopping:
            self._end(0)
        return self._show is not None

    def finish(self, *_args: Any) -> bool:
        """Before what it draws into or with goes."""
        self._stopping = True
        if self._end(END_MS):
            return True
        log.error("video thread: %s did not stop", self.objectName())
        return False

    def _end(self, wait_ms: int) -> bool:
        show = self._show
        if show is None:
            return True
        # close() waits for the thread however long it takes, so a frame that
        # never ends is found here.
        if not show.pause(wait_ms):
            return False
        self._shown = show.numbers.shown
        self._timer.stop()
        self._show, self._window, self._on = None, None, 0
        self._core.picture_to(None)
        if self._gl is not None:
            self._gl.shown_by(None)
        show.close()
        return True

    # -- how it goes ------------------------------------------------------------------
    def _numbers(self) -> Any:
        """The player forgets the longest gap each time it is asked: kept
        here for the next look."""
        n = self._show.numbers
        kept = getattr(self, "_worst", None)
        if kept is None or n.longest_ms > kept.longest_ms:
            self._worst = n
        return n

    def back(self) -> None:
        """Its window is seen again after being covered: how long the next
        picture took, in the log."""
        if self._show is None:
            return
        since, before = time.monotonic(), self._numbers().shown

        def look() -> None:
            took = time.monotonic() - since
            if self._show is None or self._back is not timer:
                timer.stop()
            elif self._numbers().shown > before or took > BACK_S:
                timer.stop()
                log.info("video: its window is seen again - the next picture after %.0f ms%s", took * 1000,
                         "" if took <= BACK_S else ": none yet")
        timer = self._back = QTimer(self)
        timer.setInterval(20)
        timer.timeout.connect(look)
        timer.start()

    def _seen_how(self) -> str:
        front = QGuiApplication.applicationState() == Qt.ApplicationState.ApplicationActive
        ask = getattr(self._window, "covered", None)
        covered = ask() if callable(ask) else None
        return "the app %s, its window %s" % (
            "in front" if front else "behind",
            "seen or not is not said" if covered is None else "covered" if covered else "seen")

    def _look(self) -> None:
        if self._show is None:
            return
        self.sync_hdr()                 # the window may be on another screen
        n = self._numbers()
        worst, self._worst = self._worst, None
        held = self._gl.lock_held_ms() if self._gl is not None else 0.0
        if not n.running:
            if not self._failed:
                self._failed = True
                self._told.failed.emit("the player's picture thread ended")
            return
        if n.shown and not self._first:
            self._first = True
            self._timer.setInterval(LOOK_MS)
            self._told.shown.emit()
        core = self._core
        entry, usual = core.picture_pace()
        same, self._entry = entry == self._entry, entry
        shown, self._shown = n.shown - self._shown, n.shown
        gap = worst.longest_ms
        if same and usual and gap >= STOP_MS:
            log.info("video: it stood still for %.1f s and goes on (%d pictures, %s) (%s)",
                     gap / 1000, shown, self._seen_how(), self.objectName())
        # macOS takes next to no pictures of one that is covered, and need not
        # say that it is covered: what it does say, once each time.
        few = bool(same and usual and self._on and n.waiting_ms and shown * usual < LOOK_MS / 2)
        if few and not self._few:
            log.info("video: few pictures reach the screen (%d in %.0f s, %s) (%s)",
                     shown, LOOK_MS / 1000, self._seen_how(), self.objectName())
        self._few = few
        if not same or not usual or not max(usual * LATE_TIMES, usual + LATE_MS) < gap < STOP_MS:
            return
        # Everywhere measured; in an ordinary log only on macOS, as before.
        (log.info if sys.platform == "darwin" else log.debug)(
            "video: uneven - the longest gap %.0f ms (usually %.0f): woken late %.0f, lock %.0f, "
            "drawing %.0f (the picture to the card %.0f), screen %.0f (the app held it %.0f); %d pictures (%s)",
            gap, usual, worst.late_ms, worst.lock_ms, worst.draw_ms, worst.upload_ms, worst.swap_ms, held,
            shown, self.objectName())
