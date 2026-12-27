"""The player's picture drawn on a thread of its own.

Each video surface is a native window of its own (a QWindow in a
QWidget.createWindowContainer) that a render thread draws mpv's frames into
and swaps itself: mpv's update callback wakes that thread - nothing goes
through the window's thread - and the waits for a frame's display time and
for vsync are that thread's alone. Nothing the window does can slow the
picture, and the picture slows nothing in the window: the window has no GL
widget left, so a scroll repaints only what it moved again.

What the window shows over the picture (the loading indicator, the DVR row
and timeline, stats, badges, the fullscreen controls, multiview's labels)
stays the Qt widgets it always was, where it always was - its clicks,
hover, tooltips and cursor are Qt's own, because the native window takes
no input (WindowTransparentForInput: the window under it gets it). A native
window covers what Qt paints beneath it, so what those widgets show is
drawn into the picture as well, by mpv itself (`overlay-add`): each one is
drawn again only when it changes. While mpv has no picture to show (before
the first frame, sound alone, stopped) the native window is not shown and
everything is plain Qt.

The render thread's GL context is a strategy of its own: Qt's
QOpenGLContext, made and current on that thread (`_QtGL`, Linux and
Windows), or on macOS an NSOpenGLContext of the app's own
(media/video_macos.py's `MacGL`) - there Qt's context cannot be made
current on another thread (AppKit's main-thread rule), so that one is put
on its view by the window's thread (`attach`) and only drawn with and
flushed on the render thread. The renderer and the surface are the same
for both.

On macOS the native window is not a Qt child window either but a view of
the app's own (video_macos.PictureView) kept over a plain placeholder box
(`_Placement`): Qt's cocoa plugin drops every mouse move over a child
window, transparent for input or not, so the widgets got no hover there,
and a widget made native later (a menu makes its siblings native) put its
own view over the picture for good. The app's own view is never the
mouse's, follows its box into whichever native view holds it, and stays
on top there.

The window's own thread (media/video_surface.py's _MpvGLWidget, exactly as
it always was) is used when this is switched off (core/video_mode.py) or
could not start; then the reason is logged and kept for Nerd > Diagnostics
and the error report.
"""

from __future__ import annotations

import contextlib
import ctypes
import functools
import os
import sys
import threading
import time
import weakref
from typing import Any, Callable

from PyQt6 import sip
from PyQt6.QtCore import (
    QCoreApplication, QEvent, QObject, QPoint, QRect, Qt, QThread, QTimer, pyqtSignal,
)
from PyQt6.QtGui import (
    QColor, QGuiApplication, QImage, QOffscreenSurface, QOpenGLContext, QPainter, QRegion,
    QSurface, QSurfaceFormat, QWindow,
)
from PyQt6.QtWidgets import QSizePolicy, QVBoxLayout, QWidget

from ..core import video_mode
from ..core.log import log
from ..core.platform_macos import thread_first
from .frame_pace import FramePace
from . import show_thread
from .players import _libmpv, _register_error_callback
from .show_thread import ShowRenderer
from .video_surface import (
    _MpvGLWidget, build_core, hwdec_choice, make_render_context, stop_at_exit,
)

#: How long the window's thread waits for the render thread's GL context and
#: mpv render context at the first show, before it gives up on them.
START_TIMEOUT_S = 8.0
#: A picture mpv has but the render thread could not show for this long is
#: a failure of this way of drawing (the window's thread takes over).
STUCK_S = 4.0
#: Where mpv's update callback is not used (Windows), how often the render
#: thread asks mpv for a new frame while none is waiting.
POLL_S = 0.008
#: At most this often an overlay is drawn again (it changes far less often).
OVERLAY_MS = 25
#: An overlay this big (logical pixels) is drawn again at most this often.
BIG_OVERLAY_PX = 400_000
BIG_OVERLAY_MS = 100
#: mpv's overlay ids; mpv draws them in this order (lowest underneath).
OVERLAY_IDS = 64
#: How often what floats over the picture is looked at again for a change
#: where its paint events cannot be counted on (full screen, or a window the
#: system says is not seen): only while something floats there.
LOOK_MS = 150
#: macOS: a change to the context's view the window's thread could not make
#: (the render thread was in a frame) is tried again this soon, at most
#: this many times in a row before the surface gives up.
ATTACH_RETRY_MS = 4
ATTACH_TRIES = 500
#: Platforms where Qt cannot hand a window's GL to another thread.
_NO_THREAD_PLATFORMS = frozenset({"offscreen", "minimal", "vnc", "linuxfb"})
#: The render thread's GL context: Qt's own, or macOS's NSOpenGLContext.
QT_GL, NSGL = "qt", "nsgl"
_GL_COLOR_BUFFER_BIT = 0x00004000
#: A window moved to a screen with another pixel ratio: its size in pixels
#: changed too (Qt 6.6 names the event; older ones send a screen change).
_PLATFORM_SURFACE = int(QEvent.Type.PlatformSurface)
_DPR_EVENTS = frozenset(int(t) for t in (
    getattr(QEvent.Type, "DevicePixelRatioChange", None),
    getattr(QEvent.Type, "ScreenChangeInternal", None)) if t is not None)


def _surface_format() -> QSurfaceFormat:
    fmt = QSurfaceFormat.defaultFormat()
    if sys.platform == "darwin":
        fmt.setVersion(4, 1)
        fmt.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
    fmt.setDepthBufferSize(0)
    fmt.setStencilBufferSize(0)
    return fmt


def gl_kind(platform: str) -> str:
    """Which GL context the render thread draws with on *platform*
    (sys.platform): macOS's own NSOpenGLContext there, Qt's elsewhere."""
    return NSGL if platform == "darwin" else QT_GL


def _kind() -> str:
    return gl_kind(sys.platform)


def can_start() -> str:
    """Why this system cannot draw the picture on a thread of its own ("":
    it can try)."""
    if _libmpv is None:
        return "libmpv not loaded"
    if not hasattr(_libmpv.MPV, "_do_overlay_add"):
        return "dopeplayer does not draw the window's widgets over the picture yet"
    name = QGuiApplication.platformName()
    if name in _NO_THREAD_PLATFORMS:
        return f"the {name} platform"
    if _kind() == NSGL:
        # Qt says cocoa has no OpenGL on other threads - true of its own
        # context, not of the one media/video_macos.py makes for it.
        from . import video_macos
        why = video_macos.unavailable()
        if why:
            return f"{name}: {why}"
    else:
        try:
            if not QOpenGLContext.supportsThreadedOpenGL():
                return f"{name}: no OpenGL on other threads"
        except Exception as e:
            return f"{type(e).__name__}: {e}"
    if video_mode.failed():
        return video_mode.failed()
    return ""


def make_video_surface(parent: QWidget | None = None) -> QWidget:
    """The player's video surface: drawn on a thread of its own unless that
    is switched off or cannot be done here, else the window's own
    (_MpvGLWidget, as it always was). Logged either way."""
    want, why = video_mode.wanted()
    if want:
        why = can_start()
        if not why:
            video_mode.chosen(video_mode.THREAD)
            return ThreadedVideoSurface(parent)
        log.warning("video: drawn on the window's thread (fallback: %s)", why)
        video_mode.note(video_mode.WINDOW, f"fallback: {why}")
    else:
        log.info("video: drawn on the window's thread (%s)", why)
        video_mode.note(video_mode.WINDOW, why)
    return _MpvGLWidget(parent)


def native_menu(menu: QWidget, platform: str | None = None) -> None:
    """macOS: *menu* made a native window before it shows (the menus over
    the video: ui/widgets.popup_menu_over_video, the player's options). A
    widget made native makes every other child of its parent native with it
    - for a menu of the main window, its central widget, whose native view
    then lay over the picture's own for good: the picture black after a
    right-click. So while the picture may be drawn on a thread of its own,
    the menu goes native alone; with the window's thread, as it always did.
    (*platform*: sys.platform; tests.)"""
    if (platform or sys.platform) != "darwin":
        return
    alone = video_mode.wanted()[0] and not video_mode.failed()
    attr = Qt.ApplicationAttribute.AA_DontCreateNativeWidgetSiblings
    was = QCoreApplication.testAttribute(attr)
    if alone and not was:
        QCoreApplication.setAttribute(attr, True)
    try:
        menu.setAttribute(Qt.WidgetAttribute.WA_NativeWindow, True)
        menu.winId()
    finally:
        if alone and not was:
            QCoreApplication.setAttribute(attr, False)


def swap_for_fallback(old: QWidget, wire: Callable[[QWidget], None]) -> QWidget:
    """Put a window-thread surface (_MpvGLWidget) where *old* (a threaded
    surface that could not start) was: in its layout slot, with its
    children (labels over the picture) and its settings, wired by *wire*.
    Returns the new surface; *old* goes."""
    parent = old.parentWidget()
    new = _MpvGLWidget(parent)
    new.variant_picker = bool(getattr(old, "variant_picker", False))
    pref = getattr(old, "hwdec_pref", None)
    if pref is not None:
        new.hwdec_pref = pref
    new.EXTRA_OPTS = dict(getattr(old, "EXTRA_OPTS", {}) or {})
    new.setMinimumSize(old.minimumSize())
    new.setMaximumSize(old.maximumSize())
    new.setSizePolicy(old.sizePolicy())
    new.setMouseTracking(old.hasMouseTracking())
    box = getattr(old, "_box", None)
    for child in list(old.children()):
        if isinstance(child, QWidget) and child is not box and not child.isWindow():
            visible = child.isVisibleTo(old)
            child.setParent(new)
            child.setVisible(visible)
    lay = parent.layout() if parent is not None else None
    if lay is not None:
        lay.replaceWidget(old, new)
    else:
        new.setGeometry(old.geometry())
    wire(new)
    new.setVisible(old.isVisibleTo(parent) if parent is not None else True)
    old.hide()
    old.deleteLater()
    return new


#: Windows (#68): the picture's own window is never exactly its screen's
#: size. Some drivers (an AMD Radeon in #68) flip the OpenGL buffer of a
#: child window that covers the whole screen straight onto the screen - an
#: exclusive full screen of their own - and the menus and tooltips, windows
#: of their own, are never seen over it. One pixel taller than the screen,
#: past its bottom edge where nobody sees it, the buffer is no longer the
#: screen's and Windows keeps drawing the windows over it (`fit_picture`).
TALLER_THAN_SCREEN = sys.platform == "win32"
#: How much taller, in the window's own pixels.
TALLER_BY = 1


def covers_its_screen(widget: Any) -> bool:
    """Whether *widget* lies on the whole of the screen it is on, each edge
    on the screen's give or take a pixel (a scale that is no whole number
    rounds either way)."""
    try:
        if not widget.isVisible():
            return False
        screen = widget.screen()
        if screen is None:
            return False
        s = screen.geometry()
        tl = widget.mapToGlobal(QPoint(0, 0))
    except RuntimeError:                 # a widget on its way out
        return False
    w, h = widget.width(), widget.height()
    return (abs(tl.x() - s.x()) <= 1 and abs(tl.y() - s.y()) <= 1
            and abs(tl.x() + w - (s.x() + s.width())) <= 1
            and abs(tl.y() + h - (s.y() + s.height())) <= 1)


class _PictureLayout(QVBoxLayout):
    """The box the picture is drawn in, filling its owner as a plain layout
    does - `taller` pixels taller where its owner covers its screen
    (`fit_picture`): the extra row lies past the screen's bottom edge."""

    def __init__(self, owner: QWidget, box: QWidget) -> None:
        super().__init__(owner)
        self.setContentsMargins(0, 0, 0, 0)
        self.addWidget(box)
        self._box = box
        self.taller = 0

    def setGeometry(self, r: QRect) -> None:
        super().setGeometry(r)
        box = self._box
        if self.taller and _alive(box) and not box.isHidden():
            box.setGeometry(QRect(r.x(), r.y(), r.width(), r.height() + self.taller))


def fit_picture(owner: Any, platform: str | None = None) -> int:
    """The picture's window as tall as *owner* (a ThreadedVideoSurface or
    the pop-out's ThreadedMirror), or on Windows `TALLER_BY` taller while
    the owner covers its whole screen - full screen, a maximised multiview
    cell (#68). Only that window changes: no border, nothing of Qt's full
    screen touched, the window the person sees exactly as before. How much
    taller it is now. (*platform*: sys.platform; tests.)"""
    lay = getattr(owner, "_pic_layout", None)
    if lay is None:
        return 0
    windows = TALLER_THAN_SCREEN if platform is None else platform == "win32"
    taller = TALLER_BY if windows and covers_its_screen(owner) else 0
    if taller != lay.taller:
        lay.taller = taller
        log.info("video: the picture's window %s (%s)",
                 f"{taller} px taller than its screen" if taller else "as tall as its place",
                 type(owner).__name__)
        lay.invalidate()
        lay.activate()
    return taller


def window_change() -> Any:
    """media/video_macos's `window_change`: around a change of a window
    that holds a picture which AppKit may draw at once. Nothing where no
    macOS context is (every other system)."""
    from . import video_macos
    return video_macos.window_change()


class WindowChanges:
    """A top-level window that holds a picture, before its Qt class in the
    bases: full screen on or off, maximized, minimized, normal, its state,
    flags, size, brought forward - asked from Python inside `window_change`.

    On macOS AppKit draws the picture's view itself during such a change
    (the full screen transition flushes Core Animation there and then) and
    waits for the context's CGL lock, holding Python's lock as it was asked;
    a render thread in a frame holds that CGL lock and waits for Python's -
    the app hung for good entering and leaving TV mode. Inside
    `window_change` no render thread is in a frame. Everywhere else it is
    nothing.

    Nothing of the window itself changes for Windows' full screen (#68):
    the picture's own window inside it is made a pixel taller there
    (`fit_picture`). A border on the window - WS_BORDER behind Qt's back,
    then Qt's own `HasBorderInFullScreen` - kept the menus too, but showed as
    a line round the picture, and the first made Qt take the window for one
    out of full screen: leaving it gave back a window without its title
    bar."""

    def showFullScreen(self) -> None:
        with window_change():
            super().showFullScreen()  # type: ignore[misc]

    def showMaximized(self) -> None:
        with window_change():
            super().showMaximized()  # type: ignore[misc]

    def showMinimized(self) -> None:
        with window_change():
            super().showMinimized()  # type: ignore[misc]

    def showNormal(self) -> None:
        with window_change():
            super().showNormal()  # type: ignore[misc]

    def setWindowState(self, state: Any) -> None:
        with window_change():
            super().setWindowState(state)  # type: ignore[misc]

    def setWindowFlags(self, flags: Any) -> None:
        with window_change():
            super().setWindowFlags(flags)  # type: ignore[misc]

    def setGeometry(self, *args: Any) -> None:
        with window_change():
            super().setGeometry(*args)  # type: ignore[misc]

    def resize(self, *args: Any) -> None:
        with window_change():
            super().resize(*args)  # type: ignore[misc]

    def raise_(self) -> None:
        with window_change():
            super().raise_()  # type: ignore[misc]

    def activateWindow(self) -> None:
        with window_change():
            super().activateWindow()  # type: ignore[misc]


def _alive(obj: Any) -> bool:
    """A Qt object whose C++ side still exists (a widget over the picture
    can be deleted at any time - a notice, a dialog, the pop-out's button)."""
    try:
        return obj is not None and not sip.isdeleted(obj)
    except TypeError:
        return False


# -- the native window ------------------------------------------------------------


class _VideoWindow(QWindow):
    """The native window the render thread draws into. It takes no input
    and no focus: the widgets under it - the surface, the overlays - get
    the mouse and the keys, exactly as before."""

    def __init__(self, changed: Callable[[], None],
                 going: Callable[["_VideoWindow"], None] | None = None) -> None:
        super().__init__()
        self._changed = changed
        self._going = going
        self.shown_once = False
        # Its native surface is about to go or went: never drawn into again
        # until it is made anew (a recreated window says SurfaceCreated).
        self.gone = False
        self.setSurfaceType(QSurface.SurfaceType.OpenGLSurface)
        self.setFormat(_surface_format())
        self.setFlags(self.flags() | Qt.WindowType.WindowTransparentForInput
                      | Qt.WindowType.WindowDoesNotAcceptFocus)
        # Another screen: another pixel ratio, so another size in pixels.
        self.screenChanged.connect(self._screen_changed)
        self.visibleChanged.connect(self._visible_changed)

    def _screen_changed(self, _screen) -> None:
        self._tell()

    def _visible_changed(self, on: bool) -> None:
        # Wayland: hiding a window ends its surface, with no word of it from
        # Qt but this one, just before.
        if not on and self._going is not None and _HIDDEN_IS_GONE[0]:
            try:
                self._going(self)
            except Exception as e:
                log.debug("video window hidden: %s", e)

    def _tell(self) -> None:
        # Called from Qt's events: whatever the owner does must not raise
        # out of them (it may be on its way out itself).
        try:
            self._changed()
        except Exception as e:
            log.debug("video window: %s", e)

    def exposeEvent(self, e) -> None:
        if self.isExposed():
            self.shown_once = True
        self._tell()

    def resizeEvent(self, e) -> None:
        self._tell()

    def event(self, e) -> bool:
        t = int(e.type())
        if t in _DPR_EVENTS:
            self._tell()
        elif t == _PLATFORM_SURFACE:
            kind = e.surfaceEventType()
            if kind == e.SurfaceEventType.SurfaceAboutToBeDestroyed:
                # The native window goes (a window recreated: frameless, on
                # top, a reparent; or deleted - QWindowContainer destroys it
                # explicitly first): the render thread lets go of it first.
                self.gone = True
                if self._going is not None:
                    try:
                        self._going(self)
                    except Exception as ex:
                        log.debug("video window going: %s", ex)
            elif kind == e.SurfaceEventType.SurfaceCreated:
                self.gone = False
        return super().event(e)


class _Target:
    """Where the render thread draws: a window, its size in pixels, whether
    it is on screen."""
    __slots__ = ("window", "w", "h", "exposed")

    def __init__(self, window: QWindow | None, w: int, h: int, exposed: bool) -> None:
        self.window, self.w, self.h, self.exposed = window, w, h, exposed


_WAYLAND = [False]        # set when the first surface is made (the platform)
#: Set once the player's own thread draws on Wayland: it draws into the
#: window's surface itself, so it lets go of it before the window hides.
_HIDDEN_IS_GONE = [False]


def _on_screen(win: QWindow) -> bool:
    """Whether to draw into *win*. Its own isExposed() is not enough: on
    Wayland a child window is exposed only while its parent is, and a
    compositor sends no frame callbacks to a surface covered entirely - the
    window under a fullscreen picture - so Qt took the parent, and with it
    the picture, for gone. Once shown, the picture goes on while its window
    is visible and the top-level window is neither hidden nor minimized."""
    if win.isExposed():
        return True
    # Elsewhere a window not exposed is one that cannot be seen (minimized,
    # occluded - macOS says so): nothing is drawn, and a vsync'd swap into
    # it could wait for as long as it stays hidden.
    if not _WAYLAND[0]:
        return False
    if not (getattr(win, "shown_once", False) and win.isVisible()):
        return False
    top = win.parent()
    while top is not None and top.parent() is not None:
        top = top.parent()
    return top is None or (top.isVisible()
                           and not top.windowStates() & Qt.WindowState.WindowMinimized)


def _usable(win: Any) -> bool:
    if getattr(type(win), "native_picture", False):  # macOS's own view
        return not win.gone
    return _alive(win) and not getattr(win, "gone", False)


def _target_of(win: QWindow | None, shown: bool) -> _Target:
    if win is None or not _usable(win):
        return _Target(None, 0, 0, False)
    dpr = win.devicePixelRatio() or 1.0
    w, h = max(1, round(win.width() * dpr)), max(1, round(win.height() * dpr))
    return _Target(win, w, h, bool(shown and win.width() > 0 and win.height() > 0
                                   and _on_screen(win)))


def _picture_window(owner: QWidget, changed: Callable[[], None], going: Callable[[Any], bool | None],
                    failed: Callable[[str], None]) -> tuple[Any, QWidget, "_Placement | None"]:
    """(what the picture is drawn into, the box holding its place in
    *owner*, the placement keeping it there or None). Linux and Windows: a
    native child window in a window container. macOS: a view of the app's
    own that no mouse event is for, kept over a plain box (_Placement)."""
    if _kind() == NSGL:
        from . import video_macos
        view = video_macos.PictureView()
        box = QWidget(owner)
        place: _Placement | None = _Placement(box, view, changed, going, failed)
        win: Any = view
    else:
        win = _VideoWindow(changed, going)
        box = QWidget.createWindowContainer(win, owner)
        place = None
    box.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    box.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
    box.hide()
    return win, box, place


def _owner_target(owner: QWidget) -> _Target:
    """Where *owner* (the surface, or the pop-out's mirror) has the picture
    drawn now: its native window (Linux, Windows) or, on macOS, its own
    view as its placement has it."""
    shown = owner.isVisible() and owner._box.isVisible()
    p = getattr(owner, "_place", None)
    if p is None:
        return _target_of(owner._win, shown)
    p.sync(tell=False)
    return p.target(shown)


# -- macOS: the picture's own view kept in place ----------------------------------

_E = QEvent.Type
_MOVED = frozenset(int(t) for t in (_E.Move, _E.Resize))
_ANCESTOR_EVENTS = _MOVED | frozenset(int(t) for t in (
    _E.Show, _E.Hide, _E.ParentChange, _E.WinIdChange))
_REWATCH = frozenset(int(t) for t in (_E.ParentChange, _E.WinIdChange))
_EXPOSE = int(_E.Expose)
_TOP_EVENTS = _DPR_EVENTS | frozenset(int(t) for t in (
    _E.Expose, _E.WindowStateChange, _E.Show, _E.Hide, _E.PlatformSurface))
#: Looked at again this often while shown, whatever was said.
PLACE_CHECK_MS = 1000
#: macOS says a window is not seen through its whole way into or out of full
#: screen (about half a second), though the person sees it all the time: the
#: picture goes on this long after such a word.
UNSEEN_S = 1.5
#: Looked at this often while covered, so that the picture is there at once.
PEEK_MS = 50


class _Placement(QObject):
    """macOS: the picture's own view (media/video_macos.PictureView) kept
    over *box*, the surface's placeholder: in the NSView of the box's
    nearest native ancestor - the window's, or a widget made native since
    (a menu made native makes its siblings native, and a native view put
    over the picture left it black for good) -, at the box's place there, on
    top, hidden while the box is. Followed through the events of the box
    and of its ancestors below the window (moved, resized, shown, hidden,
    reparented, made native) and of the top-level window (exposed - macOS
    says covered or uncovered there -, minimized, another screen, its
    native window going), and looked at again once a second while shown.
    Each change ends in *changed* (the surface's _window_changed); *going*
    is told before the window's native view goes, *failed* of an error."""

    def __init__(self, box: QWidget, view: Any, changed: Callable[[], None],
                 going: Callable[[Any], bool | None], failed: Callable[[str], None]) -> None:
        super().__init__(box)
        self._box = box
        self.view = view
        self._changed = changed
        self._going = going
        self._failed = failed
        self._widgets: list[QWidget] = []
        self._top: QWindow | None = None
        self._top_exposed: bool | None = None
        self._was_seen = False          # the window has been on screen
        self.again = False              # seen again: to be drawn at once
        #: Metal: the picture stays in a covered window. Nothing of the player's
        #: waits for a screen that takes no picture, and it is back in some 4 ms,
        #: let go of and handed over anew in some 80 (measured on a Mac).
        self.through = False
        self._peek = QTimer(self)       # while covered: is it seen again?
        self._peek.setInterval(PEEK_MS)
        self._peek.timeout.connect(self._look_again)
        self._unseen_since = 0.0        # since when macOS says it is not (0: it is)
        self._unseen_end = QTimer(self)
        self._unseen_end.setSingleShot(True)
        self._unseen_end.setInterval(int(UNSEEN_S * 1000) + 50)
        self._unseen_end.timeout.connect(self._sync_and_tell)
        self._stale = True              # the watched widgets to be looked up again
        self._closed = False
        self.moved = False              # put on another view or raised: attach again
        self._soon = QTimer(self)
        self._soon.setSingleShot(True)
        self._soon.setInterval(0)
        self._soon.timeout.connect(self._sync_and_tell)
        self._tick = QTimer(self)
        self._tick.setInterval(PLACE_CHECK_MS)
        self._tick.timeout.connect(self._sync_and_tell)

    # -- what it watches ----------------------------------------------------------
    def _rewatch(self) -> None:
        self._stale = False
        for w in self._widgets:
            if _alive(w):
                w.removeEventFilter(self)
        self._widgets = []
        box = self._box
        top_w = box.window()
        w: QWidget | None = box
        while w is not None and w is not top_w:
            w.installEventFilter(self)
            self._widgets.append(w)
            w = w.parentWidget()
        top = top_w.windowHandle() if top_w is not None else None
        if top is not self._top:
            if self._top is not None and _alive(self._top):
                self._top.removeEventFilter(self)
            self._top = top
            self._was_seen, self._unseen_since = False, 0.0
            if top is not None:
                top.installEventFilter(self)

    def eventFilter(self, obj, event) -> bool:
        # Never raises (every widget here can go at any moment), never
        # takes an event.
        if getattr(self, "_closed", True):
            return False
        try:
            t = int(event.type())
            if obj is self._top:
                if t not in _TOP_EVENTS:
                    return False
                if t == _PLATFORM_SURFACE:
                    kind = event.surfaceEventType()
                    if kind == event.SurfaceEventType.SurfaceAboutToBeDestroyed:
                        self._host_going()
                        return False
                elif t == _EXPOSE:
                    # A window's repaint can say it too: only covered or
                    # uncovered counts.
                    now = bool(obj.isExposed())
                    if now == self._top_exposed:
                        return False
                    self._top_exposed = now
                self._soon.start()
            elif t in _ANCESTOR_EVENTS:
                if t in _REWATCH:
                    self._stale = True
                if t in _MOVED:
                    self.sync(tell=False)       # follows a resize step by step
                self._soon.start()
        except Exception as e:
            log.debug("video: the picture's place: %s", e)
        return False

    def _host_going(self) -> None:
        """The window's native view goes (a window made again): the context
        and the render thread let go of the picture's view, which leaves it
        - placed again once the window is back."""
        try:
            if self._going(self.view) is False:
                return
        except Exception as e:
            log.debug("video: letting go of the picture's view: %s", e)
        self.view.unhost()
        self._stale = True
        log.info("video: the picture's view left its window (that window's view goes)")
        self._soon.start()

    # -- where it goes --------------------------------------------------------------
    def _sync_and_tell(self) -> None:
        self.sync(tell=True)

    def sync(self, tell: bool = True) -> None:
        if self._closed or not _alive(self._box):
            return
        if self._stale or self._top is None:
            self._rewatch()
        box = self._box
        try:
            visible = box.isVisible() and box.width() > 0 and box.height() > 0
            host = box.nativeParentWidget() if visible else None
            ptr = int(host.winId()) if host is not None else 0
            pos = box.mapTo(host, QPoint(0, 0)) if host is not None else QPoint()
            self.view.scale = box.devicePixelRatioF() or 1.0
            changes = self.view.place(ptr, (pos.x(), pos.y(), box.width(), box.height()),
                                      visible)
        except Exception as e:
            self._closed = True
            self._failed(f"the picture's view: {type(e).__name__}: {e}")
            return
        if changes:
            self._say(changes, host, ptr)
        if self.view.shown:
            if not self._tick.isActive():
                self._tick.start()
        elif self._tick.isActive():
            self._tick.stop()
        if tell:
            self._changed()

    def _say(self, changes: list[str], host: QWidget | None, ptr: int) -> None:
        if "host" in changes or "raised" in changes:
            self.moved = True
        if "host" in changes and host is not None:
            what = "the window" if host is self._box.window() else (
                f"{type(host).__name__} {host.objectName()!r}, a widget made native")
            log.info("video: the picture's view on NSView %#x (%s)", ptr, what)
        if "raised" in changes:
            log.info("video: the picture's view raised over a native view put on top of it")
        for word in ("shown", "hidden"):
            if word in changes:
                log.info("video: the picture's view %s", word)

    def _uncovered(self, top: QWindow) -> bool:
        """Qt says a window covered whole is exposed, on some versions of
        macOS at least: the system itself is asked too - but not of a window
        just opened, which it calls covered for up to a second: the pop-out
        was black for as long, waiting for the picture."""
        return bool(top.isExposed()) and not (self._was_seen and self.view.covered() is True)

    def _look_again(self) -> None:
        top = self._top
        if self._closed or top is None or not _alive(top):
            self._peek.stop()
        elif self._uncovered(top):
            self._peek.stop()
            self._sync_and_tell()

    def _seen(self, top: QWindow) -> bool:
        """Whether *top* is on screen, or was until a moment ago (UNSEEN_S):
        covered, it draws for nothing that long; on its way into full screen
        the picture would stand still."""
        if self._uncovered(top):
            if self._unseen_since:
                self.again = True
                self._peek.stop()
            self._was_seen, self._unseen_since = True, 0.0
            return True
        if not self._was_seen or not top.isVisible():
            return False
        if not self._unseen_since:
            self._unseen_since = time.monotonic()
            self._unseen_end.start()
            self._peek.start()
        return self.through or time.monotonic() - self._unseen_since < UNSEEN_S

    def target(self, shown: bool) -> _Target:
        v = self.view
        if v.gone or self._closed:
            return _Target(None, 0, 0, False)
        box, top = self._box, self._top
        on = bool(shown and v.shown and top is not None and self._seen(top)
                  and not top.windowStates() & Qt.WindowState.WindowMinimized)
        v.on_screen = on
        dpr = v.scale or 1.0
        return _Target(v, max(1, round(box.width() * dpr)), max(1, round(box.height() * dpr)), on)

    @property
    def closed(self) -> bool:
        return self._closed

    def covered(self) -> str:
        """Why the picture is not on screen, in the log's words."""
        top = self._top
        if not self.view.shown:
            return "its view is hidden"
        if top is None or not self._uncovered(top):
            return "its window is covered, hidden or on no screen"
        return "its window is minimized"

    def close(self) -> None:
        """For good: nothing watched, the view out of its window."""
        if self._closed and self.view.gone:
            return
        self._closed = True
        self._soon.stop()
        self._unseen_end.stop()
        self._peek.stop()
        self._tick.stop()
        for w in [*self._widgets, self._top]:
            if w is not None and _alive(w):
                try:
                    w.removeEventFilter(self)
                except RuntimeError:
                    pass
        self._widgets, self._top = [], None
        self.view.remove()


# -- the render thread's GL context -------------------------------------------------

_NO_LOCK = contextlib.nullcontext()

#: QOpenGLContext::swapBuffers(QSurface *), called past PyQt (_free_swap):
#: None not looked for yet, False not to be had.
_SWAP: Any = None


def _free_swap() -> Any:
    """Qt's own swapBuffers called without holding Python's lock, or None.

    A Wayland compositor gives a window that cannot be seen - covered,
    minimised, on another workspace, behind the lock screen - no frame
    callbacks, and Qt then waits 100 ms in every swap. PyQt keeps Python's
    lock through that call, so the window's thread and every thread of the
    home server got one turn per frame: a channel change from a phone took
    tens of seconds or was refused. The very same function through ctypes
    lets go of the lock while it waits; every frame is drawn as before."""
    global _SWAP
    if _SWAP is None:
        _SWAP = False
        try:
            if QGuiApplication.platformName().startswith("wayland"):
                lib = ctypes.CDLL("libQt6Gui.so.6", mode=os.RTLD_NOLOAD | os.RTLD_NOW)
                fn = lib["_ZN14QOpenGLContext11swapBuffersEP8QSurface"]
                fn.argtypes, fn.restype = [ctypes.c_void_p, ctypes.c_void_p], None
                _SWAP = fn
        except Exception as e:  # noqa: BLE001 - PyQt's own call then, as before
            log.warning("video thread: a covered window may slow the app down (%s)", e)
    return _SWAP or None


class _QtGL:
    """Qt's own QOpenGLContext, made and current on the render thread -
    current on the offscreen surface while there is no window to draw into
    (Linux, Windows). The strategy the renderer draws through; macOS's is
    media/video_macos.py's MacGL, with the same calls.

    The render thread: create, get_proc_address, idle (current with no
    window), keep (current somewhere), section (a GL call outside a frame:
    nothing to hold here), begin (current on a window), fbo, present
    (swap), end, free, abandon. The window's thread: attach (the target as
    it is), detach, close - nothing to do for Qt's."""

    render_args: dict = {}
    measured = False

    def __init__(self, offscreen: QOffscreenSurface | None, fmt: QSurfaceFormat | None) -> None:
        self._off = offscreen
        self._fmt = fmt
        self._ctx: QOpenGLContext | None = None
        self.info = ""

    def create(self) -> str:
        ctx = QOpenGLContext()
        ctx.setFormat(self._fmt)
        if not ctx.create():
            return "the OpenGL context could not be made"
        if not ctx.makeCurrent(self._off):
            return "the OpenGL context could not be made current"
        self._ctx = ctx
        return ""

    def get_proc_address(self, name: bytes) -> int:
        ctx = self._ctx
        if ctx is None:
            return 0
        try:
            addr = ctx.getProcAddress(name)
            return int(addr) if addr else 0
        except Exception:
            return 0

    def idle(self) -> None:
        self._ctx.makeCurrent(self._off)

    def keep(self) -> None:
        if QOpenGLContext.currentContext() is not self._ctx:
            self._ctx.makeCurrent(self._off)

    def section(self):
        return _NO_LOCK

    def begin(self, window: QWindow, again: bool) -> bool:
        ctx = self._ctx
        if again or QOpenGLContext.currentContext() is not ctx:
            return bool(ctx.makeCurrent(window))
        return True

    def fbo(self) -> int:
        return int(self._ctx.defaultFramebufferObject())

    def present(self, window: QWindow) -> None:
        ctx, swap = self._ctx, _free_swap()
        if swap is None:
            ctx.swapBuffers(window)
        else:                       # a QWindow's QSurface part: sip moves the pointer to it
            swap(sip.unwrapinstance(ctx), sip.unwrapinstance(sip.cast(window, QSurface)))

    def end(self, ok) -> None:
        pass

    def free(self, rctx) -> None:
        ctx = self._ctx
        try:
            ctx.makeCurrent(self._off)
            rctx.free()
        except Exception as e:
            log.info("video thread: render context free: %s", e)
        try:
            ctx.doneCurrent()
        except Exception:
            pass
        self._ctx = None

    def abandon(self) -> None:
        self._ctx.doneCurrent()
        self._ctx = None

    def attach(self, target: "_Target") -> "_Target":
        return target

    def forget(self) -> None:
        pass

    def detach(self, window) -> None:
        pass

    def close(self) -> None:
        pass


# -- the render thread ------------------------------------------------------------


class _Renderer(QThread):
    """Owns mpv's render context and draws through its GL context (*gl*:
    Qt's, else macOS's); renders each frame mpv has into the target window
    and presents it. Only *wake*, *set_target*, *set_blank*, *redraw*,
    *release* and *stop* are called from other threads."""

    def __init__(self, core, offscreen: QOffscreenSurface | None, fmt: QSurfaceFormat | None,
                 name: str, told: "_Told", gl: Any = None, hwdec: str = "no") -> None:
        super().__init__()
        self.setObjectName(name)
        self._core = core
        # The decode mode the render context is made for: with hardware
        # decoding on Linux it gets the GPU's render node (core/hwdec.py),
        # held until the context is freed.
        self._hwdec = hwdec
        self._device: Any = None
        self._gl = gl if gl is not None else _QtGL(offscreen, fmt)
        self._told = told
        self._wake = threading.Event()
        self._lock = threading.Lock()
        self._target = _Target(None, 0, 0, False)
        self._blank = False
        self._redraw = True
        self._quit = False
        self._release: QWindow | None = None     # a window to let go of
        # makeCurrent again before the next frame: the GL context takes a
        # resize, a move or another screen there.
        self._remake = True
        self._released = threading.Event()
        # Windows: mpv's update callback from its own thread crashed there
        # (see _MpvGLWidget._create_render_context), so this thread asks
        # mpv itself, at the display's pace.
        self._poll = (sys.platform == "win32"
                      or os.environ.get("DOPEIPTV_VIDEO_POLL") == "1")
        self.ready = threading.Event()
        self.error = ""
        self.frames = 0          # frames shown
        self.pending_since = 0.0  # a frame mpv has, not shown yet (monotonic)
        self.render_ms = 0.0     # the last render + swap
        # macOS: uneven frames in the log, with where their time went.
        self._pace = FramePace(name) if getattr(self._gl, "measured", False) else None
        self._glClear: Any = None
        self._glClearColor: Any = None
        self._proc_fn: Any = None
        self.rctx: Any = None

    # -- other threads ------------------------------------------------------------
    def wake(self) -> None:
        self._wake.set()

    def set_target(self, target: _Target) -> None:
        with self._lock:
            self._target = target
            self._redraw = True
            self._remake = True      # size, screen or window changed
        self._wake.set()

    def set_blank(self, blank: bool) -> None:
        with self._lock:
            self._blank = blank
            self._redraw = True
        self._wake.set()

    def redraw(self) -> None:
        with self._lock:
            self._redraw = True
        self._wake.set()

    def stop(self) -> None:
        self._quit = True
        self._wake.set()

    def release(self, window: QWindow, timeout: float = 1.0) -> bool:
        """The window's thread: *window*'s native surface is about to go.
        The render thread stops drawing into it and lets it go (Qt's context
        moves to the offscreen surface) before this returns."""
        if not self.isRunning():
            return True
        with self._lock:
            if self._target.window is window:
                self._target = _Target(None, 0, 0, False)
            self._released.clear()
            self._release = window
        self._wake.set()
        ok = self._released.wait(timeout)
        if not ok:
            log.warning("video thread: did not let go of a window in %.1f s", timeout)
        return ok

    def _drop_target(self, window: Any) -> None:
        with self._lock:
            if self._target.window is window:
                self._target = _Target(None, 0, 0, False)

    def finish(self, *_args) -> bool:
        """Stop and wait: before what it draws into or with goes."""
        self.stop()
        if self.isRunning() and not self.wait(5000):
            log.error("video thread: %s did not stop", self.objectName())
            return False
        return True

    # -- this thread --------------------------------------------------------------
    def _get_proc_address(self, _ctx, name: bytes) -> int:
        try:
            return self._gl.get_proc_address(name)
        except Exception:
            return 0

    def _fn(self, name: bytes, restype, *argtypes):
        addr = self._get_proc_address(None, name)
        if not addr:
            return None
        return ctypes.CFUNCTYPE(restype, *argtypes)(addr)

    def run(self) -> None:
        if thread_first():
            log.info("video thread: goes before the other threads (%s)", self.objectName())
        gl = self._gl
        error = gl.create()
        if error:
            self.error = error
            self.ready.set()
            return
        try:
            self._proc_fn = _libmpv.MpvGlGetProcAddressFn(self._get_proc_address)
            with gl.section():
                self._device, rctx = make_render_context(self._core, self._proc_fn,
                                                         self._hwdec, lib=_libmpv)
        except Exception as e:
            self.error = f"mpv render context: {type(e).__name__}: {e}"
            gl.abandon()
            self.ready.set()
            return
        self._glClearColor = self._fn(b"glClearColor", None, ctypes.c_float, ctypes.c_float,
                                      ctypes.c_float, ctypes.c_float)
        self._glClear = self._fn(b"glClear", None, ctypes.c_uint)
        if not self._poll:
            rctx.update_cb = self._wake.set
        self.rctx = rctx
        # The context stays current on this thread from here on - on the
        # offscreen surface when there is no window to draw into: mpv may
        # do GL work in any render API call, update() included.
        self.ready.set()
        try:
            self._loop(gl, rctx)
        except Exception as e:
            log.error("video thread: stopped by %s: %s", type(e).__name__, e)
            self._told.failed.emit(f"{type(e).__name__}: {e}")
        finally:
            # Not update_cb = None first: python-mpv drops the callback it
            # holds before it hands mpv the new one, so mpv's thread could
            # still call the freed one - a crash on closing multiview. free()
            # ends the callbacks itself; rctx keeps ours alive until then.
            gl.free(rctx)
            self.rctx = None
            # The render node only after mpv let go of its context.
            device, self._device = self._device, None
            if device is not None:
                device.close()

    def _clear_black(self) -> None:
        if self._glClearColor is not None and self._glClear is not None:
            self._glClearColor(0.0, 0.0, 0.0, 1.0)
            self._glClear(_GL_COLOR_BUFFER_BIT)

    def _skip(self, gl, rctx) -> None:
        # Consume the frame without waiting for its presentation time.
        # During a zap with the surface covered that wait can stall mpv
        # and a GUI command updating an overlay at the same time.
        with gl.section():
            rctx.render(skip_rendering=True, block_for_target_time=False)
        self.pending_since = 0.0

    def _loop(self, gl, rctx) -> None:
        current = None              # the window drawn into last
        failed_makes = 0
        while not self._quit:
            if self._poll:
                self._wake.wait(POLL_S)
            else:
                self._wake.wait(0.5)
            self._wake.clear()
            if self._quit:
                break
            with self._lock:
                target, blank, redraw = self._target, self._blank, self._redraw
                remake, self._remake = self._remake, False
                self._redraw = False
                release, self._release = self._release, None
            if release is not None:
                if current is release:
                    gl.idle()
                    current = None
                self._released.set()
                if target.window is release:
                    continue
            if current is None:
                gl.keep()
            pace = self._pace
            if pace is not None:
                pace.woken()
            with gl.section():
                try:
                    frame = bool(rctx.update())
                except Exception:
                    frame = True
            if frame and not self.pending_since:
                self.pending_since = time.monotonic()
            if target.window is None or not target.exposed:
                if pace is not None:
                    pace.rest()
                if current is not None:
                    gl.idle()
                    current = None
                if frame:
                    self._skip(gl, rctx)
                continue
            if not (frame or redraw):
                continue
            if not _usable(target.window):
                # Its window went (or is going) before the window's thread
                # said so: nothing to draw into, an ordinary state.
                self._drop_target(target.window)
                if current is not None:
                    gl.idle()
                    current = None
                if frame:
                    self._skip(gl, rctx)
                continue
            t0 = time.monotonic()
            try:
                ok = gl.begin(target.window, remake or current is not target.window)
                if ok is None:
                    # macOS: the window's thread is putting the context on
                    # this window's view - drawn once it is there.
                    continue
                try:
                    if ok:
                        if pace is not None:
                            pace.begun()
                        current = target.window
                        failed_makes = 0
                        if blank:
                            self._clear_black()
                        else:
                            rctx.render(flip_y=True, opengl_fbo={
                                "fbo": gl.fbo(), "w": target.w, "h": target.h},
                                **gl.render_args)
                        if pace is not None:
                            pace.drawn()
                        gl.present(target.window)
                finally:
                    gl.end(ok)
                if not ok:
                    failed_makes += 1
                    if failed_makes in (1, 50):
                        log.warning("video thread: the window could not be drawn into (%d)",
                                    failed_makes)
                    gl.idle()
                    current = None
                    continue
            except RuntimeError as e:
                # sip: the window's wrapper was deleted under us. Not a
                # failure of the render thread - the window is gone.
                log.info("video thread: its window went (%s)", e)
                self._drop_target(target.window)
                gl.idle()
                current = None
                continue
            if not blank:
                rctx.report_swap()
            self.render_ms = (time.monotonic() - t0) * 1000.0
            self.pending_since = 0.0
            self.frames += 1
            if pace is not None:
                pace.shown(new=frame and not blank, size=(target.w, target.h))
            if self.frames == 1:
                self._told.shown.emit()
            if self.frames % 1500 == 0:
                log.debug("video thread: %d frames, last %.1f ms, %dx%d",
                          self.frames, self.render_ms, target.w, target.h)


class _Told(QObject):
    """What the render thread tells the window's thread (queued)."""
    shown = pyqtSignal()
    failed = pyqtSignal(str)
    vo = pyqtSignal(bool)


# -- what sits over the picture ---------------------------------------------------


class _Overlays(QObject):
    """The widgets over the picture, drawn into it by mpv (overlay-add),
    each one again only when it changes. Which widgets: the surface's own
    children, and its siblings stacked above it that overlap it."""

    _WATCH = frozenset({QEvent.Type.Paint, QEvent.Type.Show, QEvent.Type.Hide, QEvent.Type.Move,
                        QEvent.Type.Resize, QEvent.Type.ZOrderChange, QEvent.Type.ParentChange,
                        QEvent.Type.ChildAdded, QEvent.Type.LayoutRequest})

    def __init__(self, surface: "ThreadedVideoSurface") -> None:
        super().__init__(surface)
        self._surface = surface
        self._over: QWidget = surface        # the surface they are placed over
        self._watched: weakref.WeakSet = weakref.WeakSet()
        self._shown: list[tuple[int, QWidget, tuple]] = []  # (id, widget, (x, y, w, h))
        self._imgs: dict[int, list[QImage]] = {}
        self._dirty: set[int] = set()        # ids of widgets painted again
        self._full = True
        self._rendering = False              # our own render() paints them too
        self._stopped = False                # uninstalled: for good
        self._touched = False                # an overlay added or taken off since a flush
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(OVERLAY_MS)
        self._timer.timeout.connect(self._flush)
        # Where a widget's paint never comes - a window the video covers
        # whole is not "seen" to some compositors (GNOME's full screen), and
        # Qt paints nothing in it - what floats is looked at itself.
        self._look = QTimer(self)
        self._look.setInterval(LOOK_MS)
        self._look.timeout.connect(self._look_again)
        # New overlays, moved siblings: looked for again now and then.
        self._scan = QTimer(self)
        self._scan.setInterval(300)
        self._scan.timeout.connect(self.relook)
        self._scan.start()

    def place_over(self, w: QWidget) -> None:
        """The widget the overlays are placed over (the pop-out's mirror
        while popped out)."""
        self._over = w
        self.relook()

    def relook(self) -> None:
        if self._stopped:
            return
        self._full = True
        if not self._timer.isActive():
            self._timer.start()

    def _over_alive(self) -> QWidget | None:
        over = self._over
        if not _alive(over):
            # The pop-out's mirror went before the surface was told: back
            # over the surface itself.
            over = self._over = self._surface
        return over if _alive(over) else None

    def _candidates(self) -> list[QWidget]:
        over = self._over_alive()
        if over is None:
            return []
        box = getattr(over, "_box", None)
        out = [c for c in over.children()
               if isinstance(c, QWidget) and c is not box and not c.isWindow()]
        parent = over.parentWidget()
        if parent is not None:
            sibs = [c for c in parent.children() if isinstance(c, QWidget) and not c.isWindow()]
            try:
                i = sibs.index(over)
            except ValueError:
                i = len(sibs)
            out += sibs[i + 1:]
        return out

    def _watch(self, w: QWidget) -> None:
        if w in self._watched:
            return              # its children come in through ChildAdded
        for c in [w, *w.findChildren(QWidget)]:
            if c in self._watched or not _alive(c):
                continue
            self._watched.add(c)
            c.installEventFilter(self)
            # A widget deleted is taken off the picture at once - nothing
            # here keeps hold of it (or asks it anything) after that.
            c.destroyed.connect(self._gone)

    def _gone(self, obj: Any = None) -> None:
        # *obj* is the wrapper sip finds for the address now - not always
        # the one held here (a Python-made widget's is already marked
        # deleted): both are let go.
        for w in list(self._watched):
            if w is obj or not _alive(w):
                self._watched.discard(w)
        self._prune(obj)
        self.relook()

    def _prune(self, obj: Any = None) -> bool:
        """Take the deleted widgets (and *obj*, going) out of what is shown,
        their mpv overlays with them. Whether there were any."""
        dead = [(oid, w) for oid, w, _g in self._shown if w is obj or not _alive(w)]
        if not dead:
            return False
        core = self._surface.mpv if _alive(self._surface) else None
        gone = {oid for oid, _w in dead}
        for oid in gone:
            if core is not None:
                self._remove(core, oid)
            else:
                self._imgs.pop(oid, None)
        self._shown = [e for e in self._shown if e[0] not in gone]
        self._dirty -= gone
        return True

    def eventFilter(self, obj, event) -> bool:
        # An event filter must never raise: every widget here can be deleted
        # at any moment. Anything odd - look at them all again.
        # (getattr: a filter can be called on its way out, its state gone.)
        if getattr(self, "_rendering", True) or getattr(self, "_stopped", True):
            return False
        try:
            t = event.type()
            if t not in self._WATCH:
                return False
            if t == QEvent.Type.ChildAdded:
                child = event.child()
                if isinstance(child, QWidget) and _alive(child):
                    self._watch(child)
                self._full = True
            elif t == QEvent.Type.Paint:
                self._prune()
                for oid, w, _g in self._shown:
                    if w is obj or (isinstance(obj, QWidget) and w.isAncestorOf(obj)):
                        self._dirty.add(oid)
                        break
                else:
                    self._full = True
            else:
                self._full = True
            if not self._timer.isActive():
                self._timer.start()
        except Exception as e:
            self._full = True
            log.debug("video overlays: event: %s", e)
        return False

    def _geometry(self, w: QWidget) -> tuple[int, int, int, int] | None:
        over = self._over_alive()
        if over is None or not _alive(w):
            return None
        if not w.isVisible() or w.width() <= 0 or w.height() <= 0:
            return None
        if w.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen):
            return None
        tl = over.mapFromGlobal(w.mapToGlobal(QPoint(0, 0)))
        r = QRect(tl, w.size())
        if not r.intersects(over.rect()):
            return None
        return r.x(), r.y(), r.width(), r.height()

    def _settle(self, w: QWidget) -> None:
        """*w* as its next paint will show it: the layout requests waiting
        for it and its children (a text that changed width, a button shown
        or hidden, a new size) carried out now, before it is drawn - so mpv
        is never handed a picture of it laid out the old way (the DVR row
        first squeezed, then its own size)."""
        if not w.isVisible():
            return
        self._rendering = True       # what settling moves is drawn just after
        try:
            for c in [w, *w.findChildren(QWidget)]:
                QCoreApplication.sendPostedEvents(c, QEvent.Type.LayoutRequest.value)
            lay = w.layout()
            if lay is not None:
                lay.activate()
        finally:
            self._rendering = False

    def _flush(self) -> None:
        if self._stopped:
            return
        if self._over is not self._surface and not _alive(self._over):
            self._over_alive()
            self._full = True
        self._prune()
        core = self._surface.mpv if _alive(self._surface) else None
        if core is None:
            return
        try:
            if self._full:
                self._full = False
                want: list[tuple[QWidget, tuple]] = []
                for w in self._candidates():
                    if not _alive(w):
                        continue
                    self._watch(w)
                    self._settle(w)
                    g = self._geometry(w)
                    if g is not None:
                        want.append((w, g))
                want = want[:OVERLAY_IDS]
                old = {oid: (w, g) for oid, w, g in self._shown}
                shown = []
                for oid, (w, g) in enumerate(want):
                    prev = old.get(oid)
                    if prev is None or prev[0] is not w or prev[1] != g or oid in self._dirty:
                        self._add(core, oid, w, g)
                    shown.append((oid, w, g))
                for oid in sorted(set(old) - set(range(len(want)))):
                    self._remove(core, oid)
                self._shown = shown
            else:
                for oid, w, g in self._shown:
                    if oid in self._dirty:
                        self._settle(w)
                        if self._geometry(w) != g:
                            self._full = True
                            break
                        self._add(core, oid, w, g)
            # A big one changing all the time (the loading indicator over a
            # fullscreen picture) is drawn again less often.
            big = any(g[2] * g[3] > BIG_OVERLAY_PX for oid, _w, g in self._shown
                      if oid in self._dirty)
            self._timer.setInterval(BIG_OVERLAY_MS if big else OVERLAY_MS)
            self._dirty.clear()
            if self._touched:
                self._touched = False
                self._redraw_paused(core)
        except Exception as e:
            # A widget deleted half-way: shown again from scratch.
            self._full = True
            log.debug("video overlays: %s", e)
        if self._full and not self._stopped:
            self._timer.start()
        self._sync_look()

    def changed(self) -> None:
        """Something over the picture changed (the player's Pause turned to
        Play): every shown one drawn again now, whether its paint is seen
        or not - a look again alone hands on only what moved."""
        self._dirty.update(oid for oid, _w, _g in self._shown)
        self.relook()

    def _paint_unseen(self) -> bool:
        """Whether a widget's repaint may never reach this layer: its
        window full screen - covered by the picture whole - or one the
        system says is not seen. Qt paints no widget in a window that is not
        exposed, so a button turned from Pause to Play sent no paint event
        and the picture kept the old one (GNOME's full screen)."""
        over = self._over_alive()
        if over is None:
            return False
        top = over.window()
        try:
            if top.isFullScreen():
                return True
            handle = top.windowHandle()
            return handle is not None and not handle.isExposed()
        except RuntimeError:
            return False

    def _sync_look(self) -> None:
        want = bool(self._shown) and not self._stopped and self._paint_unseen()
        if want and not self._look.isActive():
            self._look.start()
        elif not want and self._look.isActive():
            self._look.stop()

    def _look_again(self) -> None:
        """Each shown overlay drawn afresh and compared with what mpv has:
        handed on only where it changed."""
        if self._stopped or not self._shown or not self._paint_unseen():
            self._look.stop()
            return
        core = self._surface.mpv if _alive(self._surface) else None
        if core is None:
            return
        try:
            for oid, w, g in list(self._shown):
                if not _alive(w):
                    self.relook()
                    return
                self._settle(w)
                if self._geometry(w) != g:
                    self.relook()
                    return
                img = self._image_of(w, g)
                kept = self._imgs.get(oid)
                if img is not None and not (kept and kept[-1] == img):
                    self._add(core, oid, w, g, img)
            if self._touched:
                self._touched = False
                self._redraw_paused(core)
        except Exception as e:
            self._full = True
            log.debug("video overlays: looking again: %s", e)

    def _redraw_paused(self, core) -> None:
        """A paused picture drawn again with what changed over it. mpv asks
        for that itself as an overlay changes, and does so on most systems;
        with hardware decoding drawing the frame where it was decoded
        ("On - direct") a paused picture was seen to keep the old overlay -
        full screen's Pause stayed a pause. One redraw of the frame there is
        is all it costs."""
        try:
            if not core.pause:
                return
        except Exception:
            return
        r = getattr(self._surface, "_renderer", None) if _alive(self._surface) else None
        if r is not None:
            r.redraw()

    def _add(self, core, oid: int, w: QWidget, g: tuple, img: QImage | None = None) -> None:
        over = self._over_alive()
        if over is None or not _alive(w):
            return
        if img is None:
            img = self._image_of(w, g)
        if img is None:
            return
        dpr = img.devicePixelRatio() or 1.0
        pw, ph = img.width(), img.height()
        keep = self._imgs.setdefault(oid, [])
        keep.append(img)
        del keep[:-2]            # the one mpv copies now, and the one before
        addr = int(img.constBits())
        core.command("overlay-add", oid, round(g[0] * dpr), round(g[1] * dpr), f"&{addr}", 0,
                     "bgra", pw, ph, img.bytesPerLine())
        self._touched = True

    def _image_of(self, w: QWidget, g: tuple) -> QImage | None:
        """*w* as mpv is handed it: what it paints itself, at the window's
        pixel ratio."""
        over = self._over_alive()
        if over is None or not _alive(w):
            return None
        dpr = over.devicePixelRatioF() or 1.0
        pw, ph = max(1, round(g[2] * dpr)), max(1, round(g[3] * dpr))
        img = QImage(pw, ph, QImage.Format.Format_ARGB32_Premultiplied)
        img.setDevicePixelRatio(dpr)
        img.fill(Qt.GlobalColor.transparent)
        p = QPainter(img)
        self._rendering = True
        try:
            # Only what the widget paints itself, as over the old surface:
            # DrawWindowBackground fills its rectangle with the palette's
            # window colour first - a square box around the round centre
            # button. A widget that fills its background (autoFillBackground,
            # a style sheet's) still does.
            # Qt maps the *masked* source's top left to the target origin.
            # Keep controls below the visualiser, aligned with hit testing.
            mask = w.mask()
            origin = mask.intersected(QRegion(w.rect())).boundingRect().topLeft() if not mask.isEmpty() else QPoint()
            w.render(p, origin, QRegion(), QWidget.RenderFlag.DrawChildren)
        finally:
            self._rendering = False
            p.end()
        return img

    def _remove(self, core, oid: int) -> None:
        try:
            core.command("overlay-remove", oid)
            self._touched = True
        except Exception:
            pass
        self._imgs.pop(oid, None)

    def clear(self) -> None:
        core = self._surface.mpv if _alive(self._surface) else None
        if core is not None:
            for oid, _w, _g in self._shown:
                self._remove(core, oid)
        self._shown = []
        self._imgs.clear()
        self._dirty.clear()
        self._full = True

    def stop(self) -> None:
        self._scan.stop()
        self._timer.stop()
        self._look.stop()

    def uninstall(self) -> None:
        """For good (the surface falls back or goes): no filter left on any
        widget, nothing held."""
        self._stopped = True
        self.stop()
        self.clear()
        for w in list(self._watched):
            if _alive(w):
                try:
                    w.removeEventFilter(self)
                    w.destroyed.disconnect(self._gone)
                except (RuntimeError, TypeError):
                    pass
        self._watched.clear()


# -- the surface --------------------------------------------------------------------


_WAITING: set[_Ending] = set()


class _Ending:
    """What a surface leaves running - its render thread, its GL context,
    its mpv core - ended if the surface is destroyed without shutdown() (its
    destroyed signal: nothing is asked of the surface itself then, it is
    gone). The thread first (mpv's render context goes with it), then the
    context (macOS: off its view, on this thread), then the core."""

    def __init__(self) -> None:
        self.renderer: _Renderer | ShowRenderer | None = None
        self.gl: Any = None
        self.view: Any = None            # macOS: the picture's own view
        self.core: Any = None
        self.offscreen: Any = None
        self.after: Callable[[], None] | None = None
        self.mirrors: list[Any] = []

    def remove_mirrors(self) -> None:
        for view in self.mirrors:
            try:
                view.remove()
            except Exception as e:
                log.debug("video: the pop-out's view: %s", e)
        self.mirrors.clear()

    def defer(self) -> None:
        # Keep the thread and everything it can touch together even after
        # the widget is gone. Never block the GUI for a second timeout.
        if self not in _WAITING:
            _WAITING.add(self)
            QTimer.singleShot(250, self._check)

    def _check(self) -> None:
        if self.renderer is not None and self.renderer.isRunning():
            QTimer.singleShot(250, self._check)
            return
        _WAITING.discard(self)
        self.renderer = None
        self.end()
        after, self.after = self.after, None
        if after is not None:
            after()

    def end(self, *_args) -> None:
        if self in _WAITING:
            return
        if self.renderer is not None and self.renderer.finish() is False:
            self.defer()
            return
        self.renderer = None
        g, self.gl = self.gl, None
        if g is not None:
            try:
                g.close()
            except Exception as e:
                log.warning("video thread: the GL context did not close: %s", e)
        self.remove_mirrors()
        v, self.view = self.view, None
        if v is not None:
            try:
                v.remove()
            except Exception as e:
                log.warning("video: the picture's view did not go: %s", e)
        m, self.core = self.core, None
        if m is not None:
            try:
                m.terminate()
            except Exception:
                pass
        off, self.offscreen = self.offscreen, None
        if off is not None:
            off.destroy()


_LIVE: "weakref.WeakSet[ThreadedVideoSurface]" = weakref.WeakSet()
_QUIT_HOOKED = [False]


def mac_way_chosen() -> None:
    """macOS: Metal or OpenGL chosen in Settings (video_mode.choose_mac_way):
    every surface goes over to it as it plays."""
    for s in list(_LIVE):
        if _alive(s) and s._renderer is not None and s._metal != video_mode.metal()[0] and not s._other_way():
            s._render_failed("the picture could not go over to the other way")


def _stop_all() -> None:
    """At quit: every surface's render thread ends (a QThread destroyed while
    it runs aborts the process)."""
    for s in list(_LIVE):
        try:
            s.shutdown()
        except Exception as e:
            log.debug("video thread: shutdown at quit: %s", e)


def _end_waiting() -> None:
    """At exit: the surfaces that went while their render thread was in a
    long frame. Nothing waits for them any more, so it is done here."""
    for ending in list(_WAITING):
        if ending.renderer is None or ending.renderer.finish():
            _WAITING.discard(ending)
            ending.renderer = None
            ending.end()


class ThreadedVideoSurface(QWidget):
    """The video surface whose picture a thread of its own draws: the same
    signals and attributes the player and multiview use on _MpvGLWidget."""

    threaded = True
    frame_ready = pyqtSignal()           # never per frame here (parity only)
    playback_error = pyqtSignal(str)
    eof_event = pyqtSignal()
    video_mouse_press = pyqtSignal(object)
    video_mouse_move = pyqtSignal(object)
    video_mouse_release = pyqtSignal(object)
    video_dbl_click = pyqtSignal()
    video_key_press = pyqtSignal(object)
    video_key_release = pyqtSignal(object)
    #: This surface could not draw; the owner puts a window-thread surface
    #: in its place (swap_for_fallback). The reason as text.
    fallback = pyqtSignal(str)

    EXTRA_OPTS: dict = {}
    variant_picker = False

    _SEEK_KEYS = (Qt.Key.Key_Left, Qt.Key.Key_Right)
    _PLAYER_KEYS = (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down)
    _count = 0

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        ThreadedVideoSurface._count += 1
        self._name = f"dopeiptv-video-{ThreadedVideoSurface._count}"
        _WAYLAND[0] = QGuiApplication.platformName().startswith("wayland")
        _LIVE.add(self)
        app = QGuiApplication.instance()
        if app is not None and not _QUIT_HOOKED[0]:
            _QUIT_HOOKED[0] = True
            app.aboutToQuit.connect(_stop_all)
        stop_at_exit(self, _end_waiting)
        self.setMinimumHeight(190)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAutoFillBackground(True)
        pal = self.palette()
        pal.setColor(self.backgroundRole(), QColor(0, 0, 0))
        self.setPalette(pal)
        self.mpv = None
        self._render_suspended = False   # parity with _MpvGLWidget
        self._blank = False
        self._vo = False                 # mpv has a picture to show
        self._failed = ""
        self._renderer: _Renderer | ShowRenderer | None = None
        self._gl: Any = None                 # the render thread's GL context
        self._offscreen: QOffscreenSurface | None = None
        self._attach_timer: QTimer | None = None
        self._attach_tries = 0
        self._fail_why = ""
        self._told = _Told()
        self._told.shown.connect(self._first_frame)
        self._told.failed.connect(self._render_failed)
        self._told.vo.connect(self._vo_changed)
        # Where the picture goes: this surface's own window, or the pop-out's.
        self._ending = _Ending()
        self._win, self._box, self._place = _picture_window(
            self, self._window_changed, self._window_going, self._fail_soon)
        if self._place is not None:
            self._ending.view = self._win
            # The box goes before the surface says so: what draws into its
            # view ends first (the window-thread surface's container does
            # the same for its window).
            self._box.destroyed.connect(self._ending.end)
        self._pic_layout = _PictureLayout(self, self._box)
        self._mirror: ThreadedMirror | None = None
        self._until_mirror = 0.0        # macOS: drawn here until the pop-out is up, since when
        self._overlays = _Overlays(self)
        self._starting = False
        self._shutting_down = False
        self._watchdog = QTimer(self)
        self._watchdog.setInterval(1000)
        self._watchdog.timeout.connect(self._check_stuck)
        self._started_at = 0.0
        self._drawn: bool | None = None      # the picture drawn, as last said
        self._sent: tuple | None = None      # macOS: the target last handed over
        self.destroyed.connect(self._ending.end)

    # -- what the player reads ----------------------------------------------------
    @property
    def _ctx(self):
        r = self._renderer
        return r.rctx if r is not None else None

    @property
    def _paint_state(self) -> str:
        r = self._renderer
        return "render" if r is not None and r.frames > 0 else ""

    @property
    def _paint_n(self) -> int:
        r = self._renderer
        return r.frames if r is not None else 0

    frames_shown = _paint_n

    # -- start --------------------------------------------------------------------
    def showEvent(self, e) -> None:
        super().showEvent(e)
        if self.mpv is None and not self._failed and not self._starting:
            self._starting = True
            # After the show, not inside it: a surface that cannot start is
            # replaced by its owner, which must not happen in its own event.
            QTimer.singleShot(0, self._start)
        fit_picture(self)
        self._window_changed()

    def hideEvent(self, e) -> None:
        super().hideEvent(e)
        self._window_changed()

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        fit_picture(self)
        self._window_changed()

    def moveEvent(self, e) -> None:
        super().moveEvent(e)
        fit_picture(self)

    def ensure_started(self) -> None:
        """Start for an explicit play, including one requested remotely."""
        if self.mpv is not None or self._failed:
            return
        # A Linux server window can be hidden before its first play. Its
        # renderer starts offscreen, then draws when the window returns.
        # Never force a native window or start an explicitly hidden page.
        top = self.window()
        if self.isVisible() or (sys.platform.startswith("linux") and top.windowHandle() is not None
                                and not top.isVisible() and self.isVisibleTo(top)):
            self._start()

    def _start(self) -> None:
        self._starting = False
        if self.mpv is not None or self._failed or self._shutting_down:
            return
        why = can_start()
        if why:
            self._give_up(why)
            return
        t0 = time.monotonic()
        mac = _kind() == NSGL
        try:
            # macOS: mpv's render does not wait for the frame's display time
            # there (media/video_macos.py), so mpv hands each frame over at
            # that time instead of 50 ms early - DOPEIPTV_GUI_RENDER=tuned's
            # timing.
            self.mpv = build_core(self, tuned=True) if mac else build_core(self)
        except Exception as e:
            self.mpv = None
            self._give_up(f"mpv: {type(e).__name__}: {e}")
            return
        self._ending.core = self.mpv
        reason = self._new_renderer(mac)
        if reason:
            if self._stop_renderer():
                self._kill_core()
            self._give_up(reason)
            return
        shows = isinstance(self._renderer, ShowRenderer)
        _register_error_callback(self.mpv, self)
        told = self._told

        def on_vo(_name, value) -> None:            # mpv's event thread
            try:
                told.vo.emit(bool(value))
            except RuntimeError:
                pass
        try:
            self.mpv.observe_property("vo-configured", on_vo)
        except Exception as e:
            log.warning("video thread: vo-configured not observed (%s)", e)
            self._vo = True
        self._started_at = time.monotonic()
        self._watchdog.start()
        video_mode.note(video_mode.THREAD)
        log.info("video: drawn on %s (%s, %s, ready in %.0f ms)",
                 "the player's own thread" if shows else "a thread of its own",
                 self._name, QGuiApplication.platformName(), (time.monotonic() - t0) * 1000)
        self._sync_box()
        self._window_changed()

    def _new_renderer(self, mac: bool) -> str:
        """What draws the core's picture, made and started ("" or why not)."""
        r = None
        if mac:
            r = self._make_metal()
            if r is None:
                # The context is the app's own, whoever draws with it.
                self._gl, why = self._make_gl(mac)
                if why:
                    return why
        if r is None:
            r = self._make_show(self._gl)
        if r is None:
            if not mac:
                self._gl, why = self._make_gl(mac)
                if why:
                    return why
            r = _Renderer(self.mpv, self._offscreen, None, self._name, self._told, gl=self._gl,
                          hwdec=hwdec_choice(self))
        self._ending.gl = self._gl
        self._renderer = self._ending.renderer = r
        r.start()
        if not r.ready.wait(START_TIMEOUT_S) or r.error:
            return r.error or "the render thread did not start"
        if mac:
            log.info("video thread: %s", self.gl_info)
            video_mode.shown_with("Metal" if self._metal else "OpenGL")
        return ""

    @property
    def _metal(self) -> bool:
        return getattr(self._gl, "metal", False) is True

    def _make_metal(self) -> ShowRenderer | None:
        """macOS: the player's own thread with Metal, or None: OpenGL then."""
        want, why = video_mode.metal()
        if not want or not show_thread.wanted():
            log.info("video thread: not with Metal (%s)", why or "not the player's own thread")
            return None
        from . import video_metal
        layer = video_metal.MacMetal()
        try:
            why = layer.prepare()
            if not why:
                r = ShowRenderer(self.mpv, self._name, self._told, layer)
                self._gl = layer
                return r
        except Exception as e:
            why = f"{type(e).__name__}: {e}"
        layer.close()
        video_mode.note_metal_failed(why)
        log.warning("video thread: not with Metal (%s) - with OpenGL", why)
        return None

    def _other_way(self) -> bool:
        """macOS: the picture shown with what video_mode says now, the core
        and its stream left alone. False when that could not be: the surface
        is without anything that draws then."""
        r = self._renderer
        if r is None or _kind() != NSGL or self._shutting_down or r.finish() is False:
            return False
        if self._attach_timer is not None:
            self._attach_timer.stop()
        self._attach_tries, self._fail_why, self._sent = 0, "", None
        self._stop_renderer()
        m = self._live_mirror()
        for place in (self._place, getattr(m, "_place", None)):
            if place is not None:
                if place.closed:            # its view itself failed
                    return False
                place.view.renew()
        why = self._new_renderer(True)
        if why:
            log.warning("video thread: %s", why)
            return False
        self._started_at = time.monotonic()
        self._renderer.set_blank(self._blank)
        self._window_changed()
        return True

    def _make_show(self, gl: Any) -> ShowRenderer | None:
        """The player's own thread for the picture, or None: then this
        module's draws it."""
        if not show_thread.wanted():
            return None
        try:
            r = ShowRenderer(self.mpv, self._name, self._told, gl, _surface_format())
        except Exception as e:
            log.warning("video thread: not the player's own (%s: %s)", type(e).__name__, e)
            return None
        _HIDDEN_IS_GONE[0] = _WAYLAND[0]
        return r

    def _make_gl(self, mac: bool) -> tuple[Any, str]:
        """The render thread's GL context: (the strategy, "") or (None,
        why not). macOS's NSOpenGLContext is made here, on the main thread;
        Qt's is made on the render thread, with the offscreen surface made
        here for it."""
        if mac:
            from . import video_macos
            gl = video_macos.MacGL()
            try:
                why = gl.prepare()
            except Exception as e:
                why = f"NSOpenGLContext: {type(e).__name__}: {e}"
            return (None, why) if why else (gl, "")
        fmt = _surface_format()
        off = QOffscreenSurface(self.screen())
        off.setFormat(fmt)
        off.create()
        if not off.isValid():
            return None, "no offscreen GL surface"
        self._offscreen = self._ending.offscreen = off
        return _QtGL(off, fmt), ""

    @property
    def gl_info(self) -> str:
        """What the render thread draws with, for the log ("" for Qt's)."""
        gl = self._gl
        if gl is None or _kind() != NSGL:
            return ""
        way = "Metal" if self._metal else f"NSOpenGLContext ({gl.format})"
        return f"{way}, {gl.info or 'renderer unknown'}"

    def _give_up(self, reason: str) -> None:
        self._failed = reason
        self._overlays.uninstall()
        if self._place is not None:
            # macOS: the view of its own leaves the window at once - never a
            # last frame left over the surface that takes its place.
            self._place.close()
        video_mode.note_failed(reason)
        log.warning("video: drawn on the window's thread (fallback: %s)", reason)
        self.fallback.emit(reason)

    def _kill_core(self) -> None:
        self._ending.core = None
        m, self.mpv = self.mpv, None
        if m is not None:
            try:
                m.terminate()
            except Exception:
                pass

    def _stop_renderer(self) -> bool:
        r, self._renderer = self._renderer, None
        if r is not None and r.finish() is False:
            self._ending.renderer = r
            self._ending.gl, self._gl = self._gl, None
            self._ending.core, self.mpv = self.mpv, None
            self._ending.offscreen, self._offscreen = self._offscreen, None
            self._place = None
            self._ending.defer()
            return False
        self._ending.renderer = None
        # Once its thread has ended: macOS's context off its view, here.
        self._ending.gl = None
        gl, self._gl = self._gl, None
        if gl is not None:
            try:
                gl.close()
            except Exception as e:
                log.warning("video thread: the GL context did not close: %s", e)

        self._ending.remove_mirrors()
        return True

    # -- the picture: where it goes, whether it shows ---------------------------------
    def _live_mirror(self) -> "ThreadedMirror | None":
        """The pop-out's mirror - or none if it was deleted before
        drop_mirror() (its window going away with it)."""
        m = self._mirror
        if m is not None and not _alive(m):
            self._mirror = m = None
            self._overlays.place_over(self)
        return m

    def _window_changed(self) -> None:
        r = self._renderer
        if r is None or not _alive(self):
            return
        owner: QWidget = self
        try:
            m = self._live_mirror()
            owner = m if m is not None else self
            # Not before a first picture: until then one that waits long means
            # that Metal cannot (_check_stuck), and covered they all may.
            through = self._metal and r.frames > 0
            for place in (self._place, getattr(m, "_place", None)):
                if place is not None:
                    place.through = through
            t = _owner_target(owner)
            if self._until_mirror and not t.exposed:
                # The pop-out is on its way: the picture goes on where it is.
                owner, t = self, _owner_target(self)
        except RuntimeError:            # a window on its way out
            t = _Target(None, 0, 0, False)
        gl = self._gl
        p = getattr(owner, "_place", None)
        if p is not None and p.moved and gl is not None:
            # On another view, or raised: AppKit may have let go of the
            # context's drawable - put on the view again.
            p.moved = False
            gl.forget()
        if gl is not None:
            t = self._attach(gl, t)
            if t is None:
                return
        self._say_drawn(t, p)
        handed = self._until_mirror if owner is not self else 0.0
        if handed:
            self._until_mirror = 0.0
        if p is not None:
            # macOS looks again on its own (events, once a second): the same
            # target with the same drawable is no new frame to draw.
            if p.again and t.exposed:
                p.again, self._sent = False, None
                back = getattr(r, "back", None)
                if back is not None:
                    back()
            key = (id(t.window), t.w, t.h, t.exposed, getattr(gl, "changes", 0))
            if key == self._sent:
                return
            self._sent = key
        r.set_target(t)
        if handed:
            self._box.hide()
            log.info("video: the picture went over to the pop-out, %.0f ms after it was asked for",
                     (time.monotonic() - handed) * 1000)

    def _say_drawn(self, t: _Target, place: "_Placement | None") -> None:
        """Whether the picture is drawn, in the log once per change (macOS:
        why not - its view hidden, its window covered or minimized)."""
        drawn = t.window is not None and t.exposed
        if drawn == self._drawn:
            return
        first, self._drawn = self._drawn is None, drawn
        if drawn:
            log.info("video: the picture is drawn (%s)", self._name)
        elif not first:
            why = place.covered() if place is not None else "its window is hidden or covered"
            log.info("video: the picture is not drawn now - %s (%s)", why, self._name)

    def _attach(self, gl: Any, t: _Target) -> _Target | None:
        """The GL context on the target's window, on this thread (macOS:
        its NSView; Qt's: nothing to do). None: not now - the render thread
        draws on where it was, and this is tried again in a moment."""
        try:
            got = gl.attach(t)
        except Exception as e:
            self._fail_soon(f"the picture's window: {type(e).__name__}: {e}")
            return None
        if got is not None:
            self._attach_tries = 0
            return got
        self._attach_tries += 1
        if self._attach_tries > ATTACH_TRIES:
            self._fail_soon("the picture's window stayed busy")
            return None
        if self._attach_timer is None:
            self._attach_timer = QTimer(self)
            self._attach_timer.setSingleShot(True)
            self._attach_timer.setInterval(ATTACH_RETRY_MS)
            self._attach_timer.timeout.connect(self._window_changed)
        if not self._attach_timer.isActive():
            self._attach_timer.start()
        return None

    def _fail_soon(self, reason: str) -> None:
        # Not inside the event that found it: the owner replaces this
        # surface on its fallback signal.
        if not self._fail_why:
            self._fail_why = reason
            QTimer.singleShot(0, self._fail_now)

    def _fail_now(self) -> None:
        if self._fail_why:
            self._render_failed(self._fail_why)

    def _let_go(self, win: QWindow) -> bool:
        """*win*'s native window is going: the render thread lets go of it,
        then (macOS) the context is taken off its view, on this thread."""
        self._sent = None                # handed over again when it is back
        if self._ending in _WAITING:
            return False
        r = self._renderer
        if r is not None and r.release(win) is False:
            r.stop()
            self._fail_soon("the render thread did not release its window")
            return False
        gl = self._gl
        if gl is not None:
            try:
                gl.detach(win)
            except Exception as e:
                log.warning("video thread: the GL context did not let go of its window: %s", e)

        return True

    def _window_going(self, win: QWindow) -> bool:
        if not _alive(self):
            # This surface is being destroyed (its window goes with it):
            # its thread and core end here, before the window does.
            self._ending.end()
            return self._ending not in _WAITING
        if not self._let_go(win):
            return False
        QTimer.singleShot(0, self._window_changed)
        return True

    def overlays_changed(self) -> None:
        """What floats over the picture changed in a way its paint may not
        tell (Pause turned to Play): drawn into the picture again now."""
        self._overlays.changed()

    def _vo_changed(self, on: bool) -> None:
        self._vo = on
        self._sync_box()

    def _sync_box(self) -> None:
        """The native window shows only while mpv has a picture: before the
        first frame, for sound alone and when stopped, what is under it (the
        loading indicator, black) is plain Qt."""
        show = self._vo and not self._blank and self.mpv is not None
        m = self._live_mirror()
        if m is not None:
            m._box.setVisible(show)
            self._box.setVisible(show and bool(self._until_mirror))
        else:
            self._box.setVisible(show)
        self._overlays.relook()
        self._window_changed()

    def _first_frame(self) -> None:
        log.info("video thread: first frame shown (%s)", self._name)

    def _check_stuck(self) -> None:
        r = self._renderer
        if r is None or self._failed:
            return
        since = r.pending_since
        if since and r.frames == 0 and time.monotonic() - since > STUCK_S:
            self._render_failed("no frame could be shown")

    def _render_failed(self, reason: str) -> None:
        if self._failed or self._shutting_down:
            return
        log.error("video thread: %s", reason)
        if self._metal:
            video_mode.note_metal_failed(reason)
            log.warning("video thread: Metal stopped - on with OpenGL, the stream left as it is")
            if self._other_way():
                return
        self._watchdog.stop()
        if self._attach_timer is not None:
            self._attach_timer.stop()
        self._overlays.stop()
        if not self._stop_renderer():
            # A replacement must not open another stream while this core
            # still owns the provider connection.
            self._failed = reason
            self._ending.after = lambda: self._give_up(reason) if _alive(self) else None
            return
        self._kill_core()
        self._give_up(reason)

    def set_blank(self, blank: bool) -> None:
        self._blank = blank
        r = self._renderer
        if r is not None:
            r.set_blank(blank)
        self._sync_box()

    def update(self, *a) -> None:
        super().update(*a)
        r = self._renderer
        if r is not None and not a:
            r.redraw()

    # -- the pop-out ----------------------------------------------------------------
    def make_mirror(self, parent: QWidget) -> "ThreadedMirror":
        """The pop-out's surface: its own native window, which this
        surface's render thread draws into instead of its own while it is
        there. Nothing GL is moved between windows (on macOS the one
        context is put on its view instead, on this thread - once that view
        is on screen: until then the picture goes on here, not still for as
        long as the window takes to make)."""
        self._until_mirror = time.monotonic() if self._place is not None and self._drawn else 0.0
        m = ThreadedMirror(self, parent)
        self._mirror = m
        self._overlays.place_over(m)
        self._sync_box()
        return m

    def drop_mirror(self) -> None:
        m, self._mirror = self._mirror, None
        self._until_mirror = 0.0
        self._overlays.place_over(self)
        self._sync_box()
        if m is not None:
            m._owner = None
            # Let go of its window now, not when it is deleted: the thread
            # may still be drawing the frame it began there.
            if _alive(m):
                self._let_go(m._win)
            if _alive(m):
                m.hide()
                m.deleteLater()

    # -- input (the widget itself gets it: the native window takes none) -------------
    def keyPressEvent(self, event) -> None:
        if (event.key() in self._PLAYER_KEYS
                and event.modifiers() == Qt.KeyboardModifier.NoModifier):
            self.video_key_press.emit(event)
            event.accept()
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event) -> None:
        if (event.key() in self._SEEK_KEYS
                and event.modifiers() == Qt.KeyboardModifier.NoModifier):
            self.video_key_release.emit(event)
            event.accept()
            return
        super().keyReleaseEvent(event)

    def mousePressEvent(self, event) -> None:
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        self.video_mouse_press.emit(event)

    def mouseMoveEvent(self, event) -> None:
        self.video_mouse_move.emit(event)

    def mouseReleaseEvent(self, event) -> None:
        self.video_mouse_release.emit(event)

    def mouseDoubleClickEvent(self, event) -> None:
        self.video_dbl_click.emit()

    # -- end ------------------------------------------------------------------------
    def shutdown(self) -> None:
        self._shutting_down = True
        self._watchdog.stop()
        if self._attach_timer is not None:
            self._attach_timer.stop()
        self._overlays.uninstall()
        self._ending.after = None
        if self._ending in _WAITING or not self._stop_renderer():
            return
        if self._place is not None:
            self._place.close()           # after the context let go of it
        self._kill_core()
        self._ending.offscreen = None
        off, self._offscreen = self._offscreen, None
        if off is not None:
            off.destroy()


def _mirror_gone(owner_ref: Any, view: Any, *_args) -> None:
    """macOS: a mirror's box went - its owner's render thread and context
    let go of its view (if its owner is still there), then the view goes."""
    o = owner_ref()
    try:
        if o is not None and _alive(o) and not o._let_go(view):
            o._ending.mirrors.append(view)
            return
    except Exception as e:
        log.debug("video: the pop-out's view: %s", e)
    view.remove()


class ThreadedMirror(QWidget):
    """The pop-out's video surface while the threaded surface's picture is
    shown there: a native window of its own, drawn by the owner's render
    thread. The mouse and the cursor are this widget's, as the old mirrors'."""

    video_mouse_press = pyqtSignal(object)
    video_mouse_move = pyqtSignal(object)
    video_mouse_release = pyqtSignal(object)
    video_dbl_click = pyqtSignal()

    def __init__(self, owner: ThreadedVideoSurface, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._owner: ThreadedVideoSurface | None = owner
        self.mpv = None
        self._ctx = None
        self.setMinimumHeight(120)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setAutoFillBackground(True)
        pal = self.palette()
        pal.setColor(self.backgroundRole(), QColor(0, 0, 0))
        self.setPalette(pal)
        self.setMouseTracking(True)
        self._win, self._box, self._place = _picture_window(
            self, self._changed, self._going, self._failed)
        if self._place is not None:
            # Its view goes with it - its owner's thread let go of it first.
            self._box.destroyed.connect(functools.partial(_mirror_gone, weakref.ref(owner),
                                                          self._win))
        self._pic_layout = _PictureLayout(self, self._box)

    def _changed(self) -> None:
        o = self._owner
        if o is not None:
            o._window_changed()

    def _going(self, win: Any) -> bool:
        o = self._owner
        return o is None or o._window_going(win)

    def _failed(self, reason: str) -> None:
        o = self._owner
        if o is not None:
            o._fail_soon(reason)

    def showEvent(self, e) -> None:
        super().showEvent(e)
        fit_picture(self)
        self._changed()

    def hideEvent(self, e) -> None:
        super().hideEvent(e)
        self._changed()

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        fit_picture(self)
        self._changed()

    def moveEvent(self, e) -> None:
        super().moveEvent(e)
        fit_picture(self)

    def mousePressEvent(self, e) -> None:
        self.video_mouse_press.emit(e)

    def mouseMoveEvent(self, e) -> None:
        self.video_mouse_move.emit(e)

    def mouseReleaseEvent(self, e) -> None:
        self.video_mouse_release.emit(e)

    def mouseDoubleClickEvent(self, _e) -> None:
        self.video_dbl_click.emit()


# -- the packaging check -------------------------------------------------------------

#: --video-check's exit codes: drawn, could not try here, tried and failed.
CHECK_OK, CHECK_SKIPPED, CHECK_FAILED = 0, 3, 1


def _check_film(path: str, frames: int = 100, rate: int = 25) -> None:
    """What it plays: a moving picture made here, JPEGs in an AVI."""
    import struct

    from PyQt6.QtCore import QBuffer, QIODevice

    def chunk(name: bytes, data: bytes) -> bytes:
        return name + struct.pack("<I", len(data)) + data + b"\0" * (len(data) % 2)

    wide, high, movie = 320, 240, b""
    for i in range(frames):
        img = QImage(wide, high, QImage.Format.Format_RGB32)
        img.fill(QColor.fromHsv(i * 7 % 360, 200, 200))
        out = QBuffer()
        out.open(QIODevice.OpenModeFlag.WriteOnly)
        img.save(out, "JPG")
        movie += chunk(b"00dc", bytes(out.data()))
    head = chunk(b"avih", struct.pack("<14I", 1000000 // rate, 0, 0, 0, frames, 0, 1, 0, wide, high, 0, 0, 0, 0))
    stream = chunk(b"strh", b"vidsMJPG" + struct.pack("<10I4H", 0, 0, 0, 1, rate, 0, frames, 0, 0, 0, 0, 0, wide, high))
    stream += chunk(b"strf", struct.pack("<IiiHH4s5I", 40, wide, high, 1, 24, b"MJPG", 0, 0, 0, 0, 0))
    lists = chunk(b"LIST", b"hdrl" + head + chunk(b"LIST", b"strl" + stream)) + chunk(b"LIST", b"movi" + movie)
    with open(path, "wb") as f:
        f.write(chunk(b"RIFF", b"AVI " + lists))


def video_check(seconds: float = 20.0) -> int:
    """`--video-check`: _check_once - on macOS with Metal first, whose
    failure is said but is no failure of the app's (it goes over to OpenGL),
    then with OpenGL, whose answer is the check's."""
    if _kind() == NSGL and video_mode.metal()[0] and not can_start():
        if _check_once(seconds, "Metal") != CHECK_OK:
            log.warning("video-check: nothing shown with Metal here")
        video_mode.note_metal_failed("the check's second round")
    return _check_once(seconds)


def _check_once(seconds: float, way: str = "") -> int:
    """Can this machine draw the picture on a thread of its
    own? A small window plays a generated test picture until the render
    thread has shown frames - on macOS with the app's own layer or
    NSOpenGLContext, the way the app draws there. CHECK_SKIPPED when
    it cannot try (no OpenGL on other threads or no PyObjC, no pixel format,
    no window on screen), CHECK_FAILED when it could and drew nothing - the
    app would fall back to the window's thread there."""
    import tempfile

    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(sys.argv[:1])
    why = can_start()
    if why:
        log.info("video-check: skipped (%s)", why)
        return CHECK_SKIPPED
    host = QWidget()
    host.setWindowTitle("dopeIPTV video check")
    host.resize(320, 240)
    lay = QVBoxLayout(host)
    lay.setContentsMargins(0, 0, 0, 0)
    surface = ThreadedVideoSurface(host)
    lay.addWidget(surface)
    gave_up: list[str] = []
    errors: list[str] = []
    surface.fallback.connect(gave_up.append)
    surface.playback_error.connect(errors.append)
    host.show()
    end = time.monotonic() + seconds

    def spin(until: Callable[[], bool]) -> bool:
        while time.monotonic() < end:
            app.processEvents()
            if until():
                return True
            time.sleep(0.02)
        return False

    film = ""
    try:
        if not spin(lambda: surface.mpv is not None or bool(gave_up)) or gave_up:
            reason = gave_up[0] if gave_up else "did not start"
            log.info("video-check: skipped (%s)", reason)
            return CHECK_SKIPPED
        fd, film = tempfile.mkstemp(suffix=".avi")
        os.close(fd)
        _check_film(film)
        surface.mpv.play(film)
        spin(lambda: surface.frames_shown >= 3 or bool(errors) or bool(gave_up))
        shown = surface.frames_shown
        if way and not surface.gl_info.startswith(way):
            log.info("video-check: went over to %s", surface.gl_info or "the window's thread")
            return CHECK_FAILED
        if shown >= 1 and not gave_up:
            where = QGuiApplication.platformName()
            if surface.gl_info:
                where = f"{where}, {surface.gl_info}"
            log.info("video-check: OK (%d frames drawn on the render thread, %s)", shown, where)
            return CHECK_OK
        if not surface._win.isExposed():
            log.info("video-check: skipped (the window was never on screen)")
            return CHECK_SKIPPED
        log.error("video-check: FAILED (%s)", gave_up[0] if gave_up else
                  (f"playback error: {errors[0]}" if errors else f"{shown} frames in {seconds:.0f} s"))
        return CHECK_FAILED
    finally:
        surface.shutdown()
        host.close()
        app.processEvents()
        if film:
            try:
                os.unlink(film)
            except OSError:
                pass
