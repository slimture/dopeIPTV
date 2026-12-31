"""macOS: the picture shown with Metal - the first choice there.

The player's own thread (media/show_thread.py) hands each picture over ahead
of time with the moment it is to be seen, and the system shows it then:
OpenGL on a Mac can only draw at the right moment and hope. `MacMetal` stands
where media/video_macos.MacGL stands for the surface and answers to the same
calls, all from the window's thread (AppKit's rule).

It owns one CAMetalLayer, laid in the picture's own view
(video_macos.PictureView) over the whole of it. The pop-out's view gets that
same layer when the picture goes there, so the picture goes along with
nothing made anew and no black in between. The player sets up all that is
drawn with (the graphics card, the colours, the surfaces); the layer's place
and scale are this side's.

No lock is shared with the drawing: AppKit never draws the layer, so a
window going to full screen holds no picture back (video_macos.window_change
is for OpenGL's context alone).

Where it cannot start, or stops, the surface goes over to OpenGL with the
stream playing on (video_thread.ThreadedVideoSurface._other_way). It is
chosen in Settings > Picture and sound, or with DOPEIPTV_VIDEO_METAL=0
(core/video_mode.py).
"""

from __future__ import annotations

import contextlib
import threading
from typing import Any

from ..core.log import log
from .video_macos import MacGLError, _main_only, backing_size

#: CAAutoresizingMask: width and height follow the view's.
WIDTH_AND_HEIGHT = (1 << 1) | (1 << 4)
#: What Core Animation would otherwise fade or slide by itself.
STILL = ("bounds", "position", "contents", "contentsScale", "hidden", "onOrderIn", "onOrderOut")


class MacMetal:
    """The CAMetalLayer the player's thread shows the picture in. *appkit*
    and *objc_mod* stand in for the real ones in tests."""

    #: The player is asked for Metal (show_thread.ShowRenderer).
    metal = True
    format = "Metal"

    def __init__(self, appkit: Any = None, objc_mod: Any = None) -> None:
        self._appkit = appkit
        self._objc = objc_mod
        self._layer: Any = None
        self._window: Any = None        # the picture's view it lies in
        self._at: tuple | None = None   # (its layer, width, height, scale) as last put there
        self.changes = 0                # times it was put somewhere or changed size
        self.info = ""                  # the graphics card, for the log

    def prepare(self) -> str:
        """The layer ("" when made, else why not)."""
        _main_only("the picture's layer")
        try:
            if self._appkit is None or self._objc is None:
                import AppKit
                import objc
                self._appkit, self._objc = AppKit, objc
            with self._pool():
                layer = self._objc.lookUpClass("CAMetalLayer").alloc().init()
                if layer is None:
                    return "no CAMetalLayer"
                layer.setAutoresizingMask_(WIDTH_AND_HEIGHT)
                still = self._appkit.NSNull.null()
                layer.setActions_(dict.fromkeys(STILL, still))
        except Exception as e:
            return f"CAMetalLayer: {type(e).__name__}: {e}"
        self._layer = layer
        return ""

    @property
    def handle(self) -> int:
        """The layer's address, as the player's thread is told of it."""
        return self._id(self._layer)

    def for_show(self) -> int:
        _main_only("the picture's layer")
        if self._layer is None:
            raise MacGLError("no Metal layer")
        return self.handle

    def shown_by(self, show: Any) -> None:
        """The player's thread draws in it now: it has chosen the card."""
        if show is None:
            return
        try:
            self.info = str(self._layer.device().name())
        except Exception as e:
            log.debug("video thread: the graphics card's name: %s", e)

    def in_hdr(self) -> bool:
        """The player has the layer in HDR now (it goes over by itself with
        the film)."""
        try:
            return bool(self._layer.wantsExtendedDynamicRangeContent())
        except Exception:
            return False

    @staticmethod
    def lock_held_ms() -> float:
        return 0.0

    def attach(self, target: Any) -> Any:
        """The layer over the whole of *target*'s view as it is now. Returns
        the target with its size in the screen's pixels."""
        win = target.window
        if win is None or not target.exposed:
            return target
        _main_only("the picture's view")
        layer = self._layer
        if layer is None:
            raise MacGLError("no Metal layer")
        view = win.nsview
        if view is None:                # not made yet
            return type(target)(win, target.w, target.h, False)
        with self._pool():
            under = view.layer()
            if under is None:
                raise MacGLError("the picture's view has no layer")
            nswin = view.window()
            scale = float(nswin.backingScaleFactor() if nswin is not None else win.devicePixelRatio()) or 1.0
            size = view.bounds().size
            wide, high = float(size.width), float(size.height)
            at = (self._id(under), wide, high, scale)
            lies = self._id(layer.superlayer()) == at[0]
            if at != self._at or not lies:
                if not lies:
                    under.addSublayer_(layer)       # leaves the one it was in
                    log.info("video thread: the Metal layer on view %#x (%.0fx%.0f, scale %g)",
                             self._id(view), wide, high, scale)
                layer.setFrame_(((0.0, 0.0), (wide, high)))
                layer.setContentsScale_(scale)
                self._at = at
                self.changes += 1
        self._window = win
        w, h = backing_size(wide, high, scale) if wide > 0 and high > 0 else (target.w, target.h)
        return type(target)(win, w, h, True)

    def forget(self) -> None:
        """Looked at anew at the next attach (its view was moved or raised)."""
        self._at = None

    def detach(self, window: Any) -> None:
        """*window*'s view is going: the layer out of it."""
        if window is None or window is not self._window:
            return
        _main_only("letting go of the picture's view")
        self._out()

    def close(self) -> None:
        """Once the player's thread has let go of it."""
        if self._layer is None:
            return
        if threading.current_thread() is threading.main_thread():
            self._out()
        self._layer = None

    def _out(self) -> None:
        with self._pool():
            self._layer.removeFromSuperlayer()
        self._window, self._at = None, None

    def _pool(self) -> Any:
        make = getattr(self._objc, "autorelease_pool", None)
        return make() if make is not None else contextlib.nullcontext()

    def _id(self, obj: Any) -> int:
        return 0 if obj is None else int(self._objc.pyobjc_id(obj))
