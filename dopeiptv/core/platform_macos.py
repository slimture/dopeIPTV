"""macOS platform support: OpenGL, wakelock, player paths."""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import subprocess
import sys
from typing import Any


def setup_opengl() -> None:
    """Request OpenGL 4.1 Core Profile (the player draws with it on macOS)."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QSurfaceFormat
    from PyQt6.QtWidgets import QApplication

    QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
    fmt = QSurfaceFormat()
    fmt.setVersion(4, 1)
    fmt.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
    fmt.setDepthBufferSize(0)
    fmt.setStencilBufferSize(0)
    QSurfaceFormat.setDefaultFormat(fmt)


def apply_widget_surface_format(widget) -> None:
    """Set the OpenGL 4.1 Core Profile format on a specific widget."""
    from PyQt6.QtGui import QSurfaceFormat

    fmt = QSurfaceFormat()
    fmt.setVersion(4, 1)
    fmt.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
    widget.setFormat(fmt)


_opengl_dll = None
try:
    _opengl_dll = ctypes.cdll.LoadLibrary(
        ctypes.util.find_library("OpenGL"))  # type: ignore[arg-type,unused-ignore]
except Exception:
    pass


def gl_get_proc_address_fallback(name: bytes) -> int:
    """Resolve an OpenGL function via the macOS OpenGL framework.

    Qt's getProcAddress can fail for core GL functions on macOS;
    this loads them directly from the framework as a fallback.
    """
    if _opengl_dll is None:
        return 0
    try:
        return ctypes.cast(
            getattr(_opengl_dll, name.decode("utf-8")),
            ctypes.c_void_p).value or 0
    except (AttributeError, OSError):
        return 0


_cursor_hidden = False
_hidden_at: tuple[int, int] | None = None


def set_cursor_hidden(hidden: bool) -> None:
    """Hide/show the mouse cursor over the video on macOS.

    Per-widget ``setCursor(BlankCursor)`` does not reliably hide the pointer
    over a QOpenGLWidget on macOS (the native view keeps its own cursor
    rect), so an application override cursor is set. That is still a cursor
    rect on Qt's own view, though: over the picture's own native view (the
    video drawn on its own thread, media/video_macos.PictureView) AppKit put
    the arrow back and the pointer never went. So AppKit is asked as well,
    the way a video player on the Mac does it: hidden until the mouse moves
    (``NSCursor setHiddenUntilMouseMoves:``), whichever view is under it.
    Kept balanced via the module flag so the push/pop stack never drifts.
    macOS only - Linux uses the widget cursor."""
    global _cursor_hidden, _hidden_at
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QCursor
    from PyQt6.QtWidgets import QApplication
    if hidden and not _cursor_hidden:
        QApplication.setOverrideCursor(QCursor(Qt.CursorShape.BlankCursor))
        _cursor_hidden = True
        pos = QCursor.pos()
        _hidden_at = (pos.x(), pos.y())
        _appkit_hidden(True)
    elif not hidden and _cursor_hidden:
        QApplication.restoreOverrideCursor()
        _cursor_hidden = False
        _hidden_at = None
        _appkit_hidden(False)


def cursor_is_hidden() -> bool:
    return _cursor_hidden


def cursor_moved(x: int, y: int) -> bool:
    """Whether a mouse move at (*x*, *y*) is the pointer really moving: a
    move Qt sends while the pointer rests where it was hidden (a widget
    shown or hidden under it) must not bring it back."""
    return not _cursor_hidden or _hidden_at != (x, y)


def button_held() -> bool:
    """Whether a mouse button is down now, asked of macOS: Qt goes on
    thinking so when the release was lost as the window's frame changed (the
    second click of the double click that left full screen)."""
    try:
        import AppKit
        return bool(AppKit.NSEvent.pressedMouseButtons())
    except Exception:  # no PyObjC
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QApplication
        return QApplication.mouseButtons() != Qt.MouseButton.NoButton


def _appkit_hidden(hidden: bool) -> None:
    try:
        import AppKit
        AppKit.NSCursor.setHiddenUntilMouseMoves_(bool(hidden))
    except Exception as e:  # no PyObjC: the override cursor alone
        from .log import log
        log.debug("macOS: the pointer not hidden through AppKit: %s", e)


#: How a multiview cell decodes on macOS: the graphics card through
#: VideoToolbox, copying each frame back. The docked player is told the
#: setting's on every play, a cell never is - so this is what decodes there.
CELL_HWDEC = "videotoolbox-copy"


def cell_mpv_opts() -> dict:
    """A multiview cell's own player options on macOS: its surface's
    EXTRA_OPTS (ui/multiview_cell.py), set before Nerd's."""
    return {"hwdec": CELL_HWDEC}


def fix_app_name(name: str) -> None:
    """Set the macOS application-menu name so it reads 'dopeIPTV' instead of
    'python' when the app is run from source. Needs pyobjc; if it isn't
    installed this is a no-op and the menu keeps the process name (a proper
    .app bundle with CFBundleName in Info.plist fixes it for good - see the
    packaging docs). Must run before QApplication is created."""
    try:
        import objc  # noqa: F401
        bundle = objc.lookUpClass("NSBundle").mainBundle()
        info = bundle.localizedInfoDictionary() or bundle.infoDictionary()
        if info is not None:
            info["CFBundleName"] = name
            info["CFBundleDisplayName"] = name
        try:
            objc.lookUpClass("NSProcessInfo").processInfo().setProcessName_(
                name)
        except Exception:
            pass
    except Exception:
        pass


#: NSActivityUserInitiatedAllowingIdleSystemSleep: work the person asked for.
#: The computer still goes to sleep as it is set to.
USER_ASKED = 0x00EFFFFF
_awake: Any = None


def no_nap(info: Any = None) -> bool:
    """macOS slows down an app whose windows cannot be seen (App Nap): its
    timers run seldom, its network and disk wait. A server for the home, a
    recording, a phone's remote and the picture in a covered window go on as
    ever, so it is told, for as long as the app runs. Whether it took."""
    global _awake
    if _awake is not None:
        return True
    try:
        if info is None:
            if sys.platform != "darwin":
                return False
            import objc
            info = objc.lookUpClass("NSProcessInfo").processInfo()
        _awake = info.beginActivityWithOptions_reason_(USER_ASKED, "TV, recordings and the home server")
    except Exception as e:
        from .log import log
        log.warning("macOS: the app may be slowed down behind other windows: %s", e)
        return False
    return _awake is not None


#: The file a custom icon of a folder (and so of an app bundle) is kept in,
#: at the bundle's root beside Contents - written by Finder's Get Info and
#: by NSWorkspace's setIcon:forFile:options: alike.
CUSTOM_ICON = "Icon\r"


def set_bundle_icon(bundle: str, png: bytes | None) -> bool:
    """Give the app bundle at *bundle* the icon *png* (PNG bytes) as its own
    custom icon, the one Finder, the Dock and Launchpad show while the app is
    not running - or, with None, take a custom icon away so the bundle's own
    .icns shows again. Apple's NSWorkspace setIcon:forFile:options:, as Get
    Info does it: an ``Icon\\r`` file at the bundle's root and the folder's
    custom-icon flag; nothing in Contents changes, so the signed code and
    resources stay as they were. True when it took."""
    from .log import log
    try:
        import AppKit
        if png is None:
            image = None
        else:
            data = AppKit.NSData.dataWithBytes_length_(png, len(png))
            image = AppKit.NSImage.alloc().initWithData_(data)
            if image is None:
                return False
        space = AppKit.NSWorkspace.sharedWorkspace()
        done = bool(space.setIcon_forFile_options_(image, bundle, 0))
        if done:
            try:
                os.utime(bundle, None)          # the Dock and Finder look again
                space.noteFileSystemChanged_(bundle)
            except Exception:
                pass
        return done
    except Exception as e:
        log.warning("macOS: the app's icon not kept on the bundle: %s", e)
        return False


class WakeLockMacOS:
    """Keeps the screen awake (*screen* False: the computer alone, the screen
    may go dark) via a caffeinate child process."""

    def __init__(self, screen: bool = True) -> None:
        self._what = ["-d", "-i"] if screen else ["-i"]
        self._proc: subprocess.Popen | None = None

    @property
    def held(self) -> bool:
        return self._proc is not None

    def acquire(self, reason: str = "Playing video") -> None:
        if self.held:
            return
        # -d prevents display sleep, -i prevents idle system sleep; tying it to
        # our own PID (-w) makes the OS release the assertion if we crash. Use
        # the absolute path so it resolves even under a Finder-launched app's
        # minimal PATH.
        exe = "/usr/bin/caffeinate"
        if not os.path.exists(exe):
            exe = "caffeinate"
        try:
            self._proc = subprocess.Popen(
                [exe, *self._what, "-w", str(os.getpid())],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass

    def release(self) -> None:
        if self._proc:
            try:
                self._proc.terminate()
            except Exception:
                pass
            self._proc = None


#: sys/qos.h's QOS_CLASS_USER_INTERACTIVE, as the player's sound thread has it.
QOS_USER_INTERACTIVE = 0x21


def thread_first(lib: Any = None) -> bool:
    """The thread this is asked on goes before the others: one that shows the
    picture. Without it macOS lets it queue behind the decoders, which use
    every core, and a frame in fifty came late. Whether it took; nothing
    elsewhere."""
    if lib is None:
        if sys.platform != "darwin":
            return False
        lib = ctypes.CDLL(None)
    try:
        ask = lib.pthread_set_qos_class_self_np
        ask.argtypes, ask.restype = [ctypes.c_uint, ctypes.c_int], ctypes.c_int
        return ask(QOS_USER_INTERACTIVE, 0) == 0
    except (AttributeError, OSError):
        return False


# NSApplicationPresentationOptions: the Dock and the menu bar step aside and
# come at the screen's edge, as in macOS's own full screen.
_AUTO_HIDE_DOCK, _AUTO_HIDE_MENU_BAR = 1, 4
#: What the app showed before a window took the screen; None while none has it.
_shown_before: int | None = None


_TITLED = 1        # NSWindowStyleMaskTitled


def screen_to_itself(on: bool, kit: Any = None) -> bool:
    """The Dock and the menu bar out of the way of a window that fills the
    screen (*on*), and back as they were. AppKit keeps it to the times the app
    is the active one. Whether it took."""
    global _shown_before
    if on == (_shown_before is not None):
        return True
    try:
        if kit is None:
            import AppKit
            kit = AppKit
        app = kit.NSApplication.sharedApplication()
        if on:
            before = int(app.presentationOptions())
            app.setPresentationOptions_(_AUTO_HIDE_DOCK | _AUTO_HIDE_MENU_BAR)
            _shown_before = before
        else:
            back, _shown_before = _shown_before or 0, None
            app.setPresentationOptions_(back)
        return True
    except Exception as e:
        from .log import log
        log.info("macOS: the Dock and the menu bar as they were: %s", e)
        return False


def notch_height(screen_name: str, kit: Any = None) -> int:
    """How much of the top of the screen of that name the camera's notch takes,
    in points: macOS's own full screen leaves it out too. 0 for none."""
    try:
        if kit is None:
            import AppKit
            kit = AppKit
        for screen in kit.NSScreen.screens():
            if str(screen.localizedName()) == screen_name:
                return max(0, round(float(screen.safeAreaInsets().top)))
    except Exception as e:      # before macOS 12 no screen has one
        from .log import log
        log.debug("macOS: the notch not asked about: %s", e)
    return 0


def appears_at_once(view: int, kit: Any = None, bridge: Any = None) -> None:
    """The window of the NSView *view* comes and goes without AppKit's
    animation."""
    try:
        if kit is None or bridge is None:
            import AppKit
            import objc
            kit, bridge = AppKit, objc
        window = bridge.objc_object(c_void_p=view).window()
        window.setAnimationBehavior_(kit.NSWindowAnimationBehaviorNone)
    except Exception as e:
        from .log import log
        log.debug("macOS: the window keeps its animation: %s", e)


def _framed(view: int, mask: int | None, bridge: Any) -> int | None:
    """The window of the NSView *view* with the style *mask* (None: what it
    has, less its title bar): what it had, None where it could not be."""
    try:
        if bridge is None:
            import objc
            bridge = objc
        window = bridge.objc_object(c_void_p=view).window()
        was = int(window.styleMask())
        # AppKit lets go of all three as the title bar comes or goes.
        title, first, key = window.title(), window.firstResponder(), window.isKeyWindow()
        window.setStyleMask_(was & ~_TITLED if mask is None else mask)
        window.setTitle_(title)
        window.makeFirstResponder_(first)
        # Nor does it go on sending the pointer's moves by itself.
        window.setAcceptsMouseMovedEvents_(True)
        window.contentView().updateTrackingAreas()
        if key:
            window.makeKeyWindow()
        return was
    except Exception as e:
        from .log import log
        log.info("macOS: the window's title bar as it was: %s", e)
        return None


def follow_pointer(view: int, bridge: Any = None) -> None:
    """The pointer's moves over the window of the NSView *view* asked for
    anew, once its new size is in place: a change of its style can leave the
    view's tracking areas there but silent, so each is taken off and put
    back, and the cursor's shape is asked for again."""
    try:
        if bridge is None:
            import objc
            bridge = objc
        window = bridge.objc_object(c_void_p=view).window()
        window.setAcceptsMouseMovedEvents_(True)
        inside = window.contentView()
        for area in list(inside.trackingAreas()):
            inside.removeTrackingArea_(area)
            inside.addTrackingArea_(area)
        window.enableCursorRects()
        window.invalidateCursorRectsForView_(inside)
    except Exception as e:
        from .log import log
        log.debug("macOS: the pointer not followed anew: %s", e)


def key_again(view: int, kit: Any = None, bridge: Any = None) -> None:
    """The window of the NSView *view* the one that gets keys and the pointer
    again, if the app is in front and none of its windows is: its frame's
    change can end with nobody key, and then the first click is spent on
    that."""
    try:
        if kit is None or bridge is None:
            import AppKit
            import objc
            kit, bridge = AppKit, objc
        app = kit.NSApplication.sharedApplication()
        window = bridge.objc_object(c_void_p=view).window()
        if app.isActive() and app.keyWindow() is None and window.isVisible():
            window.makeKeyAndOrderFront_(None)
            from .log import log
            log.info("macOS: the window is key again after full screen")
    except Exception as e:
        from .log import log
        log.debug("macOS: the key window not seen to: %s", e)


def pointer_state(view: int, kit: Any = None, bridge: Any = None) -> str:
    """What decides whether the window of the NSView *view* feels the pointer,
    for the log."""
    try:
        if kit is None or bridge is None:
            import AppKit
            import objc
            kit, bridge = AppKit, objc
        window = bridge.objc_object(c_void_p=view).window()
        return "active=%d key=%d main=%d moves=%d areas=%d style=%x buttons=%d" % (
            kit.NSApplication.sharedApplication().isActive(), window.isKeyWindow(),
            window.isMainWindow(), window.acceptsMouseMovedEvents(),
            len(window.contentView().trackingAreas()), window.styleMask(),
            kit.NSEvent.pressedMouseButtons())
    except Exception as e:
        return f"not known: {type(e).__name__}"


def hand_move(view: int, kit: Any = None, bridge: Any = None) -> bool:
    """A move of the pointer to where it is, given to the NSView *view* as
    macOS gives one: Qt then knows which window it is in, what is under it
    is entered, and the pointer takes its shape. False where it could not."""
    try:
        if kit is None or bridge is None:
            import AppKit
            import objc
            kit, bridge = AppKit, objc
        inside = bridge.objc_object(c_void_p=view)
        window = inside.window()
        make = kit.NSEvent.mouseEventWithType_location_modifierFlags_timestamp_windowNumber_context_eventNumber_clickCount_pressure_  # noqa: E501
        event = make(kit.NSEventTypeMouseMoved, window.mouseLocationOutsideOfEventStream(),
                     0, kit.NSProcessInfo.processInfo().systemUptime(), window.windowNumber(),
                     None, 0, 0, 0.0)
        inside.mouseMoved_(event)
        inside.cursorUpdate_(event)
        return True
    except Exception as e:
        from .log import log
        log.debug("macOS: a move not handed over: %s", e)
        return False


def frame_away(view: int, bridge: Any = None) -> int | None:
    """The title bar and the edges of the window of the NSView *view* taken
    away, the window itself the same: what `frame_back` puts back, None
    where they are still there."""
    return _framed(view, None, bridge)


def frame_back(view: int, mask: int, bridge: Any = None) -> None:
    """The title bar and the edges back, as `frame_away` found them."""
    _framed(view, mask, bridge)


def window_shadow(view: int, on: bool, bridge: Any = None) -> bool | None:
    """The shadow of the window of the NSView *view*: whether it had one, None
    where that could not be asked. With it macOS draws a thin light line along
    a dark window's edges, which over the whole screen is a frame round the
    picture."""
    try:
        if bridge is None:
            import objc
            bridge = objc
        window = bridge.objc_object(c_void_p=view).window()
        had = bool(window.hasShadow())
        window.setHasShadow_(on)
        return had
    except Exception as e:
        from .log import log
        log.info("macOS: the window's shadow as it was: %s", e)
        return None


def set_window_level(view: int, level: int = 0, kit: Any = None, bridge: Any = None) -> int | None:
    """The window of the NSView *view* on *level* (0: an ordinary window's):
    what it was on, None where that could not be asked."""
    try:
        if kit is None or bridge is None:
            import AppKit
            import objc
            kit, bridge = AppKit, objc
        window = bridge.objc_object(c_void_p=view).window()
        was = int(window.level())
        window.setLevel_(level)
        return was
    except Exception as e:
        from .log import log
        log.debug("macOS: the window's level as it was: %s", e)
        return None
