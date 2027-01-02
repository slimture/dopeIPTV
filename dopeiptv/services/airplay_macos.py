"""macOS: AirPlay to an Apple TV through Apple's own frameworks, used the
way Apple documents them.

The cast plays in an AVPlayer that allows external playback. Apple's own
AirPlay button - AVKit's AVRoutePickerView with that player set - sits in a
small dark native panel of its own (an NSPanel in Apple's HUD style),
under a small AVPlayerLayer, the player's video output - which has to stay
on a real layer, or AirPlay sends sound only. The person never sees it: it
stands at the player all but transparent and lets clicks through
(``_Panel.veil``), and Apple's own list of Apple TVs opens from it by itself.
Only where the list does not open is the panel shown, its button to be
clicked. What the cast is doing is said in the cast strip, as for any
receiver; its AirPlay button opens the list again. The person picks the
Apple TV in it;
the Apple TV then fetches the stream itself: HLS or MP4 as it is, or what
providers/airplay_bridge.py makes of anything else.

Why a panel with AVRoutePickerView, and not AVPlayerView: AVRoutePickerView
with its `player` set (macOS 10.15+) is Apple's control for routing one
AVPlayer - the routes it lists are that player's, and picking one sends the
player's video, not the Mac's sound, to the Apple TV. AVPlayerView would
bring its own play button and timeline beside the cast strip, and its play
would play on this Mac. The panel is a window of its own, never an NSView
inside a Qt widget (there the two toolkits painted over each other, and
each refresh of the cast dialog's list made the button again); it is made
once per cast and nothing in the dialog touches it. The app opens Apple's
menu the way VoiceOver presses the button (``_Panel.open_menu``,
NSAccessibility), with the panel the key window and Apple TVs first
(prioritizesVideoDevices) - each step only where AppKit takes it, logged. It
floats over the app's own windows only while the app is in front: it hides
with the app (hidesOnDeactivate), never over other programs.

The player never plays on this Mac: it is paused and muted until
externalPlaybackActive has stayed on for ROUTE_SETTLE_S, muted the moment
it goes off and paused once it has stayed off as long - a route that blinks
while the Apple TV takes over neither starts nor stops anything.

Another channel while it casts (a zap, a track, the bridge's second try)
is a new item in the same player (replaceCurrentItemWithPlayerItem): the
route, Apple's button and the window stay, the Apple TV stays picked. The
bridge stops the old converter and starts the new one; a route that goes while
the Apple TV loads the new item does not end the cast (SWAP_GRACE_S).

Whether the cast dialog lists AirPlay is AVRouteDetector's answer while the
dialog is open (listed when it gives none).

AirPlayReceiver is one more kind of receiver behind CastHub (the window
adds it on macOS, ui/mw_airplay.py): it answers what the cast strip asks -
position, state, pause, seek, volume, stop - from what the GUI thread last
read off the player. AVFoundation and AppKit are driven on the GUI thread,
the main thread, only: calls from the cast's worker threads are queued onto
it, as the system's media controls are (services/media_session.py).
Key-value observing, which Apple may deliver on any thread, and the
notifications only queue a kick to that thread; a 1 s tick reads the
position and keeps the deadlines. An exception never crosses back into
Objective-C.

pyobjc-framework-AVFoundation and -AVKit are macOS-only requirements;
without them there is no AirPlay entry and the app runs as before.
"""
from __future__ import annotations

from dataclasses import replace

import hashlib
import importlib.util
import re
import sys
import threading
import time
import types
import weakref
from typing import Any, Callable, cast

from PyQt6.QtCore import QObject, QThread, QTimer, Qt, pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QWidget

from ..core import nerd, privacy
from ..core.log import log, redact
from ..i18n import LocalizedError, tr
from ..providers import airplay_bridge as ab
from ..providers import cast_picture
from .media_session import say_once

#: The entry in the cast dialog's list (CastHub routes it here).
NAME = "AirPlay (Apple TV)"
TICK_MS = 1000          # the position and the deadlines; changes come by KVO
ROUTE_SETTLE_S = 1.0    # externalPlaybackActive held this long is believed
ROUTE_WAIT_S = 120.0    # how long Apple's button may go unclicked
ROUTE_GRACE_S = 4.0     # moving to another Apple TV drops the route a moment
SWAP_GRACE_S = 20.0     # another stream on the route: the TV loading it
UNREACHED_S = 20.0      # on the TV that long and nothing asked the bridge
OPEN_WAIT_S = 10.0      # the GUI thread making the player
SETTLE_S = 2.0          # a provider still counting the player's connection
DETECT_AFTER_MS = 250   # the cast window is on screen before Apple's parts are loaded
DETECT_SETTLE_S = 3.0   # AVRouteDetector's first answer once it is on
MENU_HINT_S = 8.0       # Apple's menu closed this long, and still no route
OPEN_MENU_MS = 500      # the panel is on screen and the cast dialog gone before its menu opens
OPENED_MS = 1500        # Apple's menu is open by then, or the panel is shown for a click
ZAP_SETTLE_S = 0.3      # ... before a zap's first try; the rest of SETTLE_S if it is refused
BEGINS_S = 8.0          # on the TV this long, a pause nobody asked for is undone
LOADS_S = 5.0           # this long since the TV asked for something new, and not ready: it stands still
LOADS_MOST_S = 20.0     # ... or this long in all, whatever it asks for
HOLDS_EDGE_S = 25.0     # the end of what is made, not yet known to the TV
CLOCK_S = 10.0          # an item's own time has settled by then
LOADS_AGAIN = 2         # ... so many times it is handed over anew, before that is said
BEGINS_AGAIN = 3        # ... so many times: the TV's own remote may pause it
PANEL_HIDE_S = 0.2      # on the Apple TV (ROUTE_SETTLE_S held): the panel goes, and Apple's list with it
ERROR_LOG_MAX = 20      # AVFoundation error-log entries logged per cast
SEEN_MAX = 256          # streams whose codecs this session remembers

_NEEDS = ("objc", "Foundation", "AppKit", "AVFoundation", "AVKit")
# AVPlayerItemStatus, AVPlayerTimeControlStatus
_READY, _FAILED = 1, 2
_ITEM_STATUS = {0: "unknown", 1: "ready to play", 2: "failed"}
_TC_PAUSED, _TC_WAITING, _TC_PLAYING = 0, 1, 2
_TC_NAMES = {_TC_PAUSED: "paused", _TC_WAITING: "waiting",
             _TC_PLAYING: "playing"}
# CMTimeFlags: valid, and none of +inf, -inf, indefinite.
_CM_VALID, _CM_NOT_A_NUMBER = 1, 4 | 8 | 16
_KVO_NEW = 1            # NSKeyValueObservingOptionNew
_PLAYER_KEYS = ("externalPlaybackActive", "timeControlStatus")
_ITEM_KEYS = ("status",)
_ITEM_NOTES = (("AVPlayerItemDidPlayToEndTimeNotification", "end"),
               ("AVPlayerItemFailedToPlayToEndTimeNotification", "failed"),
               ("AVPlayerItemPlaybackStalledNotification", "stalled"),
               ("AVPlayerItemNewErrorLogEntryNotification", "errorlog"))
_ROUTES_NOTE = "AVRouteDetectorMultipleRoutesDetectedDidChangeNotification"
_URL = re.compile(r"https?://[^\s\"'<>]+")


def _frameworks() -> Any:
    import AppKit
    import AVFoundation
    import AVKit
    import Foundation
    return types.SimpleNamespace(av=AVFoundation, kit=AVKit, fd=Foundation,
                                 ak=AppKit)


def _index(track: Any) -> int | None:
    """Where a chosen track stands among its kind, None for none."""
    try:
        return max(0, int(track.get("index") or 0)) if isinstance(track, dict) else None
    except (TypeError, ValueError):
        return None


def _codecs_of(found: dict[str, Any]) -> list[str]:
    """The picture's and the sounds' codecs in ab.probe's answer."""
    return [c for c in [str(found.get("video") or "")] + [str(a) for a in found.get("audio") or []] if c]


def supported() -> bool:
    """macOS with PyObjC's AVFoundation and AVKit."""
    if sys.platform != "darwin":
        return False
    try:
        return all(importlib.util.find_spec(n) is not None for n in _NEEDS)
    except (ImportError, ValueError):
        return False


def check() -> None:
    """Raises when this build lacks what AirPlay uses (--self-check)."""
    f = _frameworks()
    for module, names in (
            (f.av, ("AVPlayer", "AVPlayerItem", "AVPlayerLayer",
                    "AVRouteDetector")),
            (f.kit, ("AVRoutePickerView",)),
            (f.fd, ("NSObject", "NSURL", "NSNotificationCenter",
                    "NSOperationQueue")),
            (f.ak, ("NSPanel", "NSView", "NSColor"))):
        for name in names:
            getattr(module, name)
    _observer_class()


def bundle_problem() -> str | None:
    """Why this build could not AirPlay, or None (--self-check)."""
    try:
        check()
    except Exception as e:
        return f"{type(e).__name__}: {e}"
    return None


def seconds(t: Any) -> float | None:
    """A CMTime in seconds; None for an invalid or endless one."""
    try:
        value, scale, flags = t.value, t.timescale, t.flags
    except AttributeError:
        try:
            value, scale, flags = t[0], t[1], t[2]
        except (TypeError, IndexError):
            return None
    try:
        if not int(flags) & _CM_VALID or int(flags) & _CM_NOT_A_NUMBER \
                or not scale:
            return None
        return float(value) / float(scale)
    except (TypeError, ValueError):
        return None


def cmtime(at: float) -> Any:
    try:
        import CoreMedia
        return CoreMedia.CMTimeMakeWithSeconds(float(at), 600)
    except Exception:
        # PyObjC takes a struct argument as a tuple: value, timescale,
        # flags (valid), epoch.
        return (int(round(float(at) * 600)), 600, _CM_VALID, 0)


def _external(player: Any) -> bool:
    for getter in ("isExternalPlaybackActive", "externalPlaybackActive"):
        fn = getattr(player, getter, None)
        if callable(fn):
            return bool(fn())
    return False


def _clean(text: str) -> str:
    """Text for the log: an address in it without its login - nothing of it
    for what plays privately - and no credential the app knows of."""
    return redact(_URL.sub(lambda m: privacy.url_for_log(m.group(0)), text))


def _error_text(err: Any) -> str:
    """An NSError as its domain, code and description, and the error under
    it - what tells an App Transport Security refusal from a playlist the
    TV could not read."""
    if err is None:
        return ""
    try:
        parts = [f"{err.domain()} {int(err.code())}: "
                 f"{err.localizedDescription()}"]
        info = err.userInfo()
        under = info.get("NSUnderlyingError") if info is not None else None
        if under is not None:
            parts.append(f"under it {under.domain()} {int(under.code())}: "
                         f"{under.localizedDescription()}")
        return _clean("; ".join(parts))
    except Exception:
        return _clean(str(err))


def _failure_of(note: Any) -> str:
    """The error an AVPlayerItemFailedToPlayToEndTime notification carries."""
    try:
        key = getattr(_frameworks().av,
                      "AVPlayerItemFailedToPlayToEndTimeErrorKey",
                      "AVPlayerItemFailedToPlayToEndTimeErrorKey")
        info = note.userInfo()
        return _error_text(info.get(key) if info is not None else None)
    except Exception:
        return ""


def _post(observer: Any, what: str) -> None:
    """From one of Apple's callbacks, on whichever thread Apple chose: a
    kick queued to the GUI thread, and nothing raised into Objective-C."""
    try:
        ref = getattr(observer, "sink", None)
        rx = ref() if callable(ref) else None
        if rx is not None:
            rx._kick.emit(what)
    except Exception:
        pass


def _note_block(receiver: AirPlayReceiver,
                what: str) -> Callable[[Any], None]:
    """A notification's block (run on the main queue): it writes down what
    happened and kicks the GUI thread."""
    ref = weakref.ref(receiver)

    def block(note: Any) -> None:
        try:
            rx = ref()
            if rx is None:
                return
            if what == "failed":
                rx._note_error = _failure_of(note)
            if what in ("end", "failed"):
                rx._note = what
            rx._kick.emit(what)
        except Exception:
            pass
    return block


_OBSERVER_CLASS: list[Any] = []


def _observer_class() -> Any:
    """The NSObject subclass Apple's callbacks go to - key-value observing
    and the route picker's delegate. Made once: the Objective-C runtime
    keeps a class by its name."""
    if _OBSERVER_CLASS:
        return _OBSERVER_CLASS[0]
    import objc
    base = _frameworks().fd.NSObject
    # AVRoutePickerViewDelegate's methods return nothing.
    returns_nothing = objc.typedSelector(b"v@:@")

    class DopeIPTVAirPlayObserver(base):  # type: ignore[misc,valid-type]
        def observeValueForKeyPath_ofObject_change_context_(
                self, path: Any, _obj: Any, _change: Any,
                _context: Any) -> None:
            _post(self, str(path))

        @returns_nothing
        def routePickerViewWillBeginPresentingRoutes_(self, _view: Any) -> None:
            _post(self, "menu_open")

        @returns_nothing
        def routePickerViewDidEndPresentingRoutes_(self, _view: Any) -> None:
            _post(self, "menu_closed")

    _OBSERVER_CLASS.append(DopeIPTVAirPlayObserver)
    return DopeIPTVAirPlayObserver


def _beside_front_window(width: float) -> tuple[float, float] | None:
    """Where the panel's top-left corner goes, in AppKit's screen points:
    beside the window in front (the cast dialog), or None to centre it."""
    try:
        from PyQt6.QtGui import QGuiApplication
        from PyQt6.QtWidgets import QApplication
        win = QApplication.activeModalWidget() or QApplication.activeWindow()
        primary = QGuiApplication.primaryScreen()
        if win is None or primary is None:
            return None
        frame = win.frameGeometry()
        room = (win.screen() or primary).availableGeometry()
        x = frame.right() + 12
        if x + width > room.right():
            x = frame.left() - 12 - int(width)
        if x < room.left():
            return None
        # Qt counts down from the top of the primary screen, AppKit up
        # from its bottom.
        return float(x), float(primary.geometry().height() - frame.top())
    except Exception:
        return None


def place_at_pointer(pointer: tuple[float, float], room: tuple[float, float, float, float],
                     primary_h: float, width: float, height: float,
                     button: tuple[float, float]) -> tuple[float, float]:
    """The panel's top-left corner, in AppKit's screen points, that puts
    Apple's button (*button*: its middle from the panel's top-left, y down)
    under the pointer (*pointer*, Qt's coordinates) - kept inside *room*
    (the screen's free area: x, y, width, height). Qt counts down from the
    top of the primary screen (*primary_h* tall), AppKit up from its
    bottom."""
    px, py = pointer
    rx, ry, rw, rh = room
    left = min(max(px - button[0], rx), rx + rw - width)
    top = min(max(py - button[1], ry), ry + rh - height)
    return float(left), float(primary_h - top)


def place_in(anchor: tuple[float, float, float, float],
             room: tuple[float, float, float, float], primary_h: float,
             width: float, height: float, inset: float = 16.0) -> tuple[float, float]:
    """The panel's top-left corner, in AppKit's screen points, at the top
    right inside *anchor* (the cast card: x, y, width, height in Qt's
    coordinates), *inset* in from its corner - kept inside *room* (the
    screen's free area)."""
    ax, ay, aw, _ah = anchor
    rx, ry, rw, rh = room
    left = min(max(ax + aw - inset - width, rx), rx + rw - width)
    top = min(max(ay + inset, ry), ry + rh - height)
    return float(left), float(primary_h - top)


def _in_anchor(anchor: tuple[int, int, int, int] | None, width: float,
               height: float) -> tuple[float, float] | None:
    """place_in for the window's cast card, or None when there is none."""
    if anchor is None:
        return None
    try:
        from PyQt6.QtCore import QPoint
        from PyQt6.QtGui import QGuiApplication
        x, y, w, h = anchor
        if w < width or h < 60:
            return None
        primary = QGuiApplication.primaryScreen()
        screen = QGuiApplication.screenAt(QPoint(x + w // 2, y + h // 2)) or primary
        if primary is None or screen is None:
            return None
        room = screen.availableGeometry()
        return place_in((float(x), float(y), float(w), float(h)),
                        (float(room.x()), float(room.y()),
                         float(room.width()), float(room.height())),
                        float(primary.geometry().height()), width, height)
    except Exception as e:
        log.debug("airplay: the cast card's place was not told: %s", e)
        return None


def _at_pointer(width: float, height: float,
                button: tuple[float, float]) -> tuple[float, float] | None:
    """place_at_pointer for where the pointer is now (the click that cast
    to AirPlay), or None when Qt cannot say."""
    try:
        from PyQt6.QtGui import QCursor, QGuiApplication
        primary = QGuiApplication.primaryScreen()
        pos = QCursor.pos()
        screen = QGuiApplication.screenAt(pos) or primary
        if primary is None or screen is None:
            return None
        room = screen.availableGeometry()
        return place_at_pointer((float(pos.x()), float(pos.y())),
                                (float(room.x()), float(room.y()),
                                 float(room.width()), float(room.height())),
                                float(primary.geometry().height()), width, height, button)
    except Exception as e:
        log.debug("airplay: where the pointer is was not told: %s", e)
        return None


class _Panel:
    """Apple's AirPlay button and a small video output, in a dark HUD panel
    of their own (the module's docstring says why)."""

    VIDEO_W, VIDEO_H, BUTTON, PAD = 160.0, 90.0, 32.0, 10.0
    W = VIDEO_W + 2 * PAD
    H = PAD + VIDEO_H + 6.0 + BUTTON + PAD
    #: About what a HUD panel's title bar takes above its content.
    TITLE = 22.0

    @classmethod
    def place(cls, anchor: tuple[int, int, int, int] | None = None
              ) -> tuple[float, float] | None:
        """Where the panel stands, and Apple's list opens: at the top
        right of the player, or the cast card in its place (*anchor*), else
        with its button under the pointer, else beside the window in front,
        else (None) centred. Under the pointer first, the list came up in the
        middle of the channels: the click had been in the cast window."""
        at = _in_anchor(anchor, cls.W, cls.H + cls.TITLE)
        if at is not None:
            log.info("airplay: Apple's list opens at the top right of the player")
            return at
        at = _at_pointer(cls.W, cls.H + cls.TITLE,
                         (cls.W / 2, cls.TITLE + cls.H - cls.PAD - cls.BUTTON / 2))
        if at is not None:
            return at
        return _beside_front_window(cls.W)

    def __init__(self, player: Any, delegate: Any,
                 top_left: tuple[float, float] | None) -> None:
        f = _frameworks()
        ak, av, kit = f.ak, f.av, f.kit
        style = (getattr(ak, "NSWindowStyleMaskTitled", 1)
                 | getattr(ak, "NSWindowStyleMaskClosable", 2)
                 | getattr(ak, "NSWindowStyleMaskUtilityWindow", 1 << 4)
                 | getattr(ak, "NSWindowStyleMaskHUDWindow", 1 << 13))
        panel = ak.NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            ((0.0, 0.0), (self.W, self.H)), style,
            getattr(ak, "NSBackingStoreBuffered", 2), False)
        panel.setReleasedWhenClosed_(False)
        panel.setTitle_(tr("airplay_window_title"))
        try:
            dark = ak.NSAppearance.appearanceNamed_(getattr(
                ak, "NSAppearanceNameVibrantDark", "NSAppearanceNameVibrantDark"))
            if dark is not None:
                panel.setAppearance_(dark)
        except Exception as e:
            log.debug("airplay: the panel's dark appearance: %s", e)
        # Above the cast dialog, and clickable while it is open: Qt runs a
        # modal dialog as an AppKit modal session, which passes clicks only
        # to the modal window and to panels that work when modal.
        panel.setFloatingPanel_(True)
        panel.setWorksWhenModal_(True)
        panel.setBecomesKeyOnlyIfNeeded_(True)
        # Gone while another program is in front, back with the app: a
        # floating panel otherwise stays over every program's windows.
        panel.setHidesOnDeactivate_(True)
        panel.setCollectionBehavior_(getattr(
            ak, "NSWindowCollectionBehaviorFullScreenAuxiliary", 1 << 8))
        content = panel.contentView()
        pad = self.PAD
        video = ak.NSView.alloc().initWithFrame_(
            ((pad, self.H - pad - self.VIDEO_H), (self.VIDEO_W, self.VIDEO_H)))
        # The player's video output: AirPlay sends a player's picture while
        # a layer shows it; a player without one goes over as sound only.
        # Paused until the Apple TV has it, it shows a still at most here.
        layer = av.AVPlayerLayer.playerLayerWithPlayer_(player)
        try:
            layer.setBackgroundColor_(ak.NSColor.blackColor().CGColor())
            layer.setCornerRadius_(4.0)
            layer.setMasksToBounds_(True)
        except Exception:
            pass
        video.setLayer_(layer)          # a layer-hosting view: the layer
        video.setWantsLayer_(True)      # first, then wantsLayer
        content.addSubview_(video)
        side = self.BUTTON
        picker = kit.AVRoutePickerView.alloc().initWithFrame_(
            (((self.W - side) / 2, pad), (side, side)))
        picker.setPlayer_(player)
        if delegate is not None:
            picker.setDelegate_(delegate)
        # Apple TVs first in Apple's menu (macOS 10.15 on; older ones have
        # no such setter, and the menu is as it was).
        for setter, value in (("setRoutePickerButtonBordered_", False),
                              ("setPrioritizesVideoDevices_", True),
                              ("setToolTip_", tr("airplay_button"))):
            try:
                getattr(picker, setter)(value)
            except Exception:
                pass
        content.addSubview_(picker)
        if top_left is not None:
            panel.setFrameTopLeftPoint_(top_left)
        else:
            panel.center()
        self.panel, self.layer, self.picker = panel, layer, picker

    def show(self, focus: bool = False) -> None:
        """In front. *focus* (the first time, as a cast to AirPlay begins):
        made the key window with Apple's button as what the keyboard is on,
        so nothing else is in its way - and where AppKit will not, shown as
        it always was."""
        if focus:
            try:
                self.panel.makeKeyAndOrderFront_(None)
                took = bool(self.panel.makeFirstResponder_(self.picker))
                log.info("airplay: the AirPlay window is the key window, Apple's button %s",
                         "has the keyboard" if took else "did not take the keyboard")
                return
            except Exception as e:
                log.info("airplay: the AirPlay window did not take the focus (%s: %s) - "
                         "shown as before", type(e).__name__, e)
        self.panel.orderFront_(None)

    def veil(self, on: bool) -> None:
        """Not to be seen nor clicked (*on*), though it is there: Apple's
        menu needs a button in a window to open from. Off, it is an ordinary
        panel with a button to click."""
        self.panel.setIgnoresMouseEvents_(on)
        self.panel.setAlphaValue_(0.01 if on else 1.0)

    def open_menu(self) -> bool:
        """Apple's menu of Apple TVs opened, as VoiceOver's press on the
        button opens it (NSAccessibility, which every control answers to).
        False where the button does not take it: it is clicked by hand."""
        waiting = [self.picker]
        while waiting:
            part = waiting.pop(0)
            try:
                if part.isAccessibilityElement() and part.accessibilityPerformPress():
                    return True
                waiting.extend(part.accessibilityChildren() or ())
            except Exception as e:      # noqa: BLE001 - whatever AppKit raises
                log.debug("airplay: Apple's button could not be pressed (%s)", type(e).__name__)
        return False

    def hide(self) -> None:
        """Out of the way, not closed: the player keeps its layer, so the
        Apple TV keeps the picture."""
        self.panel.orderOut_(None)

    def close(self) -> None:
        for step in (lambda: self.picker.setDelegate_(None),
                     lambda: self.picker.setPlayer_(None),
                     lambda: self.layer.setPlayer_(None),
                     lambda: self.panel.orderOut_(None),
                     self.panel.close):
            try:
                step()
            except Exception as e:
                log.debug("airplay: closing the AirPlay window: %s", e)


class AirPlayReceiver(QObject):
    """AirPlay as CastHub sees a receiver: one entry, one cast at a time."""

    KIND = "airplay"
    #: True while the bridge readies a stream for the TV (the cast card
    #: says so): read from the window's thread, set on the worker.
    preparing = False
    #: CastHub hands this receiver the pieces of an archive or a buffer.
    TAKES_FEED = True
    #: The cast ended by itself; a string key says why (tr), "" for none.
    ended = pyqtSignal(str)
    #: Something the user should know while it plays (a string key).
    problem = pyqtSignal(str)
    #: AVRouteDetector found AirPlay routes while the cast dialog is open.
    routes_changed = pyqtSignal(bool)
    _call = pyqtSignal(str, object)
    #: From Apple's callbacks, any thread: something changed (what).
    _kick = pyqtSignal(str)

    def __init__(self, parent: QObject | None = None,
                 bridge: ab.AirPlayBridge | None = None) -> None:
        super().__init__(parent)
        self.bridge = bridge or ab.AirPlayBridge()
        #: The window's cast context (ui/mw_airplay.py): says whether a
        #: channel or a film is cast, which an address cannot always tell.
        self.context: Callable[[], dict] | None = None
        #: Where the AirPlay window goes: the cast card's rectangle on the
        #: screen (Qt's coordinates), or None.
        self.anchor: Callable[[], tuple[int, int, int, int] | None] | None = None
        self.active: str | None = None
        self.state = "IDLE/NONE"
        self.duration = 0.0
        self.plan: ab.Plan | None = None
        self._req: dict[str, Any] = {}
        #: What each stream cast this session was found to hold (its
        #: address's hash -> codecs), in memory alone and never while
        #: watching privately: a zap back to it needs no look into it.
        self._seen: dict[str, list[str]] = {}
        self._seen_tracks: dict[str, dict[str, Any]] = {}
        self._tracks: dict[str, Any] | None = None
        #: What ab.probe found in the stream on the TV, for a jump in it.
        self._found: dict[str, Any] | None = None
        #: The next item has a subtitle beside its picture; the one in the
        #: player still has to have it picked (_show_subtitle).
        self._beside = self._to_show = False
        self._offset = 0.0              # where in the title what is made begins
        self._clock_known = True
        self._clock = 0.0               # what the TV's own time is counted from
        self._pos = 0.0
        self._volume, self._muted = 1.0, False
        self._player: Any = None
        self._panel: _Panel | None = None
        self._obs: Any = None
        self._obs_failed = False
        self._kvo_player: list[tuple[Any, str]] = []
        self._kvo_item: list[tuple[Any, str]] = []
        self._item_notes: list[Any] = []
        self._panel_notes: list[Any] = []
        self._note = ""
        self._note_error = ""
        self._errors_said = 0
        # The route as last read (raw) and as believed once it has held for
        # ROUTE_SETTLE_S (_external) - only the second moves the player.
        self._raw_ext = False
        self._raw_at = 0.0
        self._external = False
        self._ever_external = False
        self._external_since = 0.0
        self._lost_at = 0.0
        self._opened_at = 0.0
        self._loading_since = 0.0       # when the item now loading was handed over
        self._loaded_again = 0
        #: What the player was last handed (the bridge's playlist or a
        #: direct address): a new bridge is the TV's to reach only once it is.
        self._opened_url = ""
        # When a new item went into a player already on the Apple TV.
        self._swapped_at = 0.0
        self._user_paused = False
        self._fell_back = False
        self._said_unreached = False
        self._closing = False
        self._row: tuple[QLabel, QPushButton] | None = None
        # AVRouteDetector, on while the cast dialog is open: None while it
        # has no answer (or there is no detector), else whether it found
        # AirPlay routes.
        self._detector: Any = None
        self._detector_notes: list[Any] = []
        self._routes: bool | None = None
        self._detecting_since = 0.0
        self._detected = threading.Event()
        self._detected.set()
        self._generation = 0
        # A stream being readied (a track change, a seek, the fallback): the
        # old one failing meanwhile is not the cast failing.
        self._busy = 0
        self._lock = threading.Lock()
        self._timer = QTimer(self)
        self._timer.setInterval(TICK_MS)
        self._timer.timeout.connect(self._sync)
        self._settle = self._one_shot(int(ROUTE_SETTLE_S * 1000) + 50,
                                      self._sync)
        self._open_timer = self._one_shot(OPEN_MENU_MS, self._open_menu)
        self._unveil_timer = self._one_shot(OPENED_MS, self._unveil)
        self._menu_timer = self._one_shot(int(MENU_HINT_S * 1000),
                                          self._menu_hint)
        self._detect_timer = self._one_shot(int(DETECT_SETTLE_S * 1000),
                                            self._detect_settled)
        self._detect_later = self._one_shot(DETECT_AFTER_MS, self._load_detection)
        self._hide_timer = self._one_shot(int(PANEL_HIDE_S * 1000),
                                          self._hide_panel)
        cast(Any, self._call).connect(self._carry_out,
                                     Qt.ConnectionType.QueuedConnection)
        cast(Any, self._kick).connect(self._on_kick,
                                     Qt.ConnectionType.QueuedConnection)

    def _one_shot(self, ms: int, slot: Callable[[], None]) -> QTimer:
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setTimerType(Qt.TimerType.PreciseTimer)
        timer.setInterval(ms)
        timer.timeout.connect(slot)
        return timer

    # -- what CastHub asks -------------------------------------------------------

    #: Offered in the short list before anything is searched for.
    OFFERED = NAME

    def knows(self, name: str | None) -> bool:
        return name == NAME

    def entries(self) -> list[str]:
        """The dialog's entry - unless AVRouteDetector, on while the dialog
        is open, has looked and found no AirPlay route. Called on the scan's
        worker thread, which waits for that first answer a moment."""
        if not supported():
            return []
        self._wait_for_routes()
        return [] if self._routes is False else [NAME]

    def scan(self) -> list[str]:
        return self.entries()

    def position(self) -> float:
        return self._clock + self._pos

    def bridged(self) -> bool:
        return (self.active is not None and self.plan is not None
                and not self.plan.direct)

    def volume(self) -> tuple[float, bool]:
        return self._volume, self._muted

    def set_volume(self, level: float) -> None:
        self._volume = max(0.0, min(1.0, float(level)))
        self._gui("volume", self._volume)

    def set_muted(self, muted: bool) -> None:
        self._muted = bool(muted)
        self._gui("muted", self._muted)

    def pause(self) -> None:
        self._user_paused = True
        self._gui("pause")

    def resume(self) -> None:
        self._user_paused = False
        self._gui("play")

    def holds(self) -> tuple[float, float]:
        """The stretch the Apple TV can move within by itself; its copy of
        the playlist is a piece or two behind what is made."""
        if not self.bridged():
            return 0.0, self.position() + 5
        return self._first(), max(self._offset + self.bridge.written() - HOLDS_EDGE_S, self.position() + 5)

    def _first(self) -> float:
        """Where in the title what is made begins: where the cast began -
        later in a private film, whose beginning goes as its room fills."""
        made = self.bridge.made
        return self._offset + (made.gone() if made is not None else 0.0)

    def seek(self, to: float) -> None:
        """*to* seconds into the title. A converted film starts where the
        cast began (_offset): before that, the bridge starts over there."""
        to = max(0.0, float(to))
        if self.bridged() and to < self._first():
            try:
                self._prepare(dict(self._req, start=to,
                                   generation=self._generation))
            except Exception as e:
                log.info("airplay: could not start over at %d s (%s)", to, e)
            return
        self._gui("seek", to - self._clock)

    def stop(self) -> None:
        self.active = None
        self._generation += 1
        self._gui("close")
        self.bridge.stop()

    def shutdown(self) -> None:
        self.stop()
        self._gui("detect", False)

    def show_window(self, *_args: Any) -> None:
        """Apple's list of Apple TVs, opened again (the cast dialog's
        button, the cast strip's AirPlay button)."""
        self._gui("show")

    def waiting_for_route(self) -> bool:
        """Apple's button not clicked yet, or the Apple TV has not taken
        the stream: what the cast strip says while it is so."""
        return self.active is not None and not self._external

    def cast(self, device_name: str, url: str, title: str,
             codecs: list[str] | None = None, audio: Any = None,
             subs: Any = None, start: float = 0.0, duration: float = 0.0,
             settle: bool = False, source: str | None = None,
             quality: str = "original", height: int = 0, fps: float = 0.0,
             dvr: bool = False, feed: Any = None) -> str:
        """Ready *url* for the Apple TV and open the AirPlay window; returns
        *device_name*. Runs on a worker thread: the probe and the bridge's
        first segments take seconds. The picture tiers are Chromecast's; a
        chosen sound track or subtitle goes through the bridge. *subs*: as
        the menu lists it, or its index alone (one remembered), which is
        then looked up in the stream; none rides along a *feed*. With a
        "choose" in it, that is asked what goes along once the stream has
        been looked into: its tracks in, a (sound, subtitle) out. *feed*:
        the archive or the rewind buffer in pieces (cast_feed.Feed), read
        by the bridge into one playlist - never handed to the TV."""
        if not supported():
            raise LocalizedError("airplay_unavailable")
        src = source or url
        ctx = self.context() if callable(self.context) else {}
        kind = (ctx or {}).get("kind")
        live = feed is not None or (
            kind == "live" if kind else
            bool(dvr) or ab.endless(src) or
            (duration <= 0 and not nerd.is_own_file(src)))
        choose = subs.get("choose") if isinstance(subs, dict) and feed is None else None
        if choose is not None:
            audio = subs = None
        track = 0
        if isinstance(audio, dict):
            try:
                track = max(0, int(audio.get("index") or 0))
            except (TypeError, ValueError):
                track = 0
        track_was, subs_was = self._req.get("track", 0), _index(self._req.get("subs"))
        subs = dict(subs) if _index(subs) is not None and feed is None else None
        # Another track of what the TV shows: its stream goes first.
        again = (self.active is not None and self._req.get("source") == src
                 and (track_was, subs_was) != (track, _index(subs)))
        self._generation += 1
        gen = self._generation
        self._fell_back = False
        log.info("airplay: cast asked (%s)", "a channel" if live else "a title")
        self._prepare({"url": url, "source": src, "codecs": list(codecs or []),
                       "track": track, "audio": audio if track else None, "live": live, "start": float(start or 0),
                       "duration": float(duration or 0), "settle": settle,
                       "generation": gen, "feed": feed, "subs": subs, "again": again, "choose": choose})
        if self._generation != gen:
            raise LocalizedError("cast_stopped")
        self.active = device_name
        return device_name

    # -- getting the stream ready (a worker thread) ------------------------------

    def _network(self, url: str) -> tuple[str, bool]:
        """The user agent the source plays with (Nerd), and whether the
        source sends anything of its own the Apple TV would not - the
        source the cast is from (nerd.cast_source). Its proxy and headers
        are the app's bridge's to add (_headers, airplay_bridge.hand_over)."""
        n, src = nerd.current(), nerd.cast_source()
        ua = n.user_agent(src)
        own = n.on and (bool(n.headers(src)) or bool(n.proxy(src, url)) or ua != nerd.DEFAULT_UA)
        return ua, own

    @staticmethod
    def _headers() -> dict[str, str]:
        """The headers of the source the cast is from (Nerd's), which the
        app's bridge adds to what the converter reads."""
        return nerd.current().headers(nerd.cast_source())

    def _prepare(self, req: dict[str, Any], force_bridge: bool = False) -> None:
        with self._lock:
            self._busy += 1
        try:
            self._ready(req, force_bridge)
        finally:
            with self._lock:
                self._busy -= 1

    def _ready(self, req: dict[str, Any], force_bridge: bool) -> None:
        url, src, feed = req["url"], req["source"], req.get("feed")
        if feed is not None:
            # The pieces are read here and the TV gets the playlist; what is
            # probed (when nothing is known) is the first piece.
            src = feed.first_url or src
        agent, own = self._network(src)
        codecs = list(req["codecs"])
        subs = req.get("subs")
        found: dict[str, Any] | None = None
        remembered = subs is not None and not subs.get("codec")
        choose = req.pop("choose", None)
        if (choose is None and feed is None and not req["live"] and not req.get("settle") and self._found is not None
                and self._player is not None and self.bridge.running()
                and self.plan is not None and not self.plan.direct and self._req.get("source") == src):
            # A jump or another track in the film on the TV: what is in it is
            # known, so nothing is asked of the provider but the film itself.
            found, req["quick"] = self._found, True
            log.info("airplay: the same film - what is in it is known")
        if choose is not None:
            # The next film or episode: its sound and subtitle in the
            # person's languages, from what is in it.
            self._tv_lets_go(req)
            found = self._asked(src, agent, req)
            sound, subs = choose(found.get("tracks") or {})
            if subs is not None:
                subs = self._kept_subtitle(found, subs)
            if _index(sound):
                req.update(track=_index(sound), audio=sound)
            codecs, remembered = codecs or _codecs_of(found), True
        elif remembered:
            # Its number alone is known: what kind it is, the stream says.
            if found is None:
                self._tv_lets_go(req)
                found = self._asked(src, agent, req)
            subs = self._kept_subtitle(found, subs)
            codecs = codecs or _codecs_of(found)
        p = ab.plan(url, src, codecs, req["live"], req["track"],
                    own or force_bridge or feed is not None, subs)
        if codecs:
            self._remember(url or src, codecs, (found or {}).get("tracks"))
        elif p.direct and found is None:
            # Nothing known of what is in it (a zap, a cast from a list):
            # HEVC in a provider's HLS plays on an Apple TV with a black
            # picture (ab.plan), so it is looked into first.
            codecs, found = self._look_into(p.url, url or src, agent, req)
            if codecs:
                p = ab.plan(url, src, codecs, req["live"], req["track"],
                            own or force_bridge or feed is not None)
        duration = req["duration"]
        if p.direct:
            if req.get("again") and self.bridge.running():
                self._tv_lets_go(req)
            self.bridge.stop()
            if req.get("quick"):
                # The TV asks for itself, once: the provider has all its moment.
                time.sleep(SETTLE_S - ZAP_SETTLE_S)
            target, offset, seek_to = p.url, 0.0, req["start"]
            log.info("airplay: the Apple TV fetches the stream itself (%s)",
                     p.why)
        else:
            if not self.bridge.available():
                raise LocalizedError("cast_err_no_player")
            if ab.firewall_blocks():
                raise LocalizedError("airplay_firewall")
            cast_picture.check(p.picture)       # before anything on the TV stops
            if req.get("settle"):
                # Another channel on this cast: the old converter goes first,
                # so the provider has let go of its connection before this
                # one asks (the old item failing meanwhile is _busy).
                if self.bridge.running():
                    self.bridge.stop()
                time.sleep(ZAP_SETTLE_S)
            elif req.get("quick") and self.bridge.running():
                self.bridge.stop()
                time.sleep(ZAP_SETTLE_S)
            elif not force_bridge and (req.get("again") or subs is not None and self._tv_fetches()):
                self._tv_lets_go(req)
            last = self.plan
            if (feed is not None and not req["codecs"] and not force_bridge
                    and self.active is not None and last is not None and not last.direct):
                # A seek in the channel already on the TV: its archive or
                # rewind buffer is that channel, so what the bridge does with
                # it is known - not asked of the provider once more (one
                # more opening of the archive, seconds before the stream).
                p = replace(p, video=last.video, audio=last.audio, codec=last.codec)
                log.info("airplay: a seek in the same channel - its stream as before")
            elif not codecs or force_bridge or remembered:
                if found is None:
                    found = ab.probe(p.url, agent, headers=self._headers())
                p = ab.refine(p, found)
                if not duration and found["duration"] > 0 \
                        and req["live"] is not True:
                    duration = found["duration"]
            if self._player is not None and not self._external and last is not None and not last.direct:
                # What waits for an Apple TV goes with its bridge: picked now,
                # the TV would be given an address nobody answers at.
                gone = threading.Event()
                self._gui("take_out", gone)
                gone.wait(OPEN_WAIT_S)
            gen = req["generation"]
            if self._generation != gen:         # stopped while it was looked into
                if feed is not None:
                    feed.close()
                raise LocalizedError("cast_stopped")
            self.preparing = True
            try:
                tries = 2 if (req.get("settle") or req.get("quick")) and feed is None else 1
                for left in range(tries - 1, -1, -1):
                    self.bridge.start(p, req["start"], agent, feed=feed, headers=self._headers(),
                                      audio=req.get("audio"), subs=subs)
                    ready = self.bridge.wait_ready(stopping=lambda: self._generation != gen)
                    if ready or not left or self._generation != gen or self.bridge.unfit:
                        break
                    log.info("airplay: the stream did not come (%s) - once more, when the provider has let go "
                             "of the last one", self.bridge.error or "?")
                    self.bridge.stop()
                    time.sleep(SETTLE_S - ZAP_SETTLE_S)
            finally:
                self.preparing = False
            if not ready:
                why, unfit, key = self.bridge.error, self.bridge.unfit, self.bridge.why()
                self.bridge.stop()
                if self._generation != gen:
                    raise LocalizedError("cast_stopped")
                if feed is not None and feed.live and not unfit:
                    # The rewind buffer is a help, never the only way.
                    log.info("airplay: nothing came of the rewind buffer (%s) - the provider's own stream", why or "?")
                    time.sleep(SETTLE_S)
                    self._ready(dict(req, feed=None), True)
                    return
                if unfit:
                    raise cast_picture.refusal(cast_picture.Picture(unfit))
                if key:
                    raise LocalizedError(key)
                raise LocalizedError("airplay_bridge_failed", msg=why or "?")
            if self.bridge.high_tier() and subs is None and self.bridge.plain():
                log.info("airplay: HEVC of the High tier - the picture's own playlist, which an Apple TV begins on")
            target, offset, seek_to = self.bridge.url, req["start"], 0.0
            log.info("airplay: the bridge has its first segments (%.0f s)", self.bridge.written())
            log.debug("airplay: the playlist says %s", self.bridge.shape())
        self._beside = subs is not None and p.burn is None and not p.direct
        self._open_blocking(target, offset, seek_to, req["generation"])
        # Only once the player has it: until then the strip asks about the
        # stream still playing.
        self._req = dict(req, codecs=codecs, settle=False, again=False, freed=False, quick=False, subs=subs)
        self._found = found if found and found.get("video") else None
        self._tracks = (found or {}).get("tracks") or self._seen_tracks.get(self._key(url or src))
        self.plan = p
        self.duration = 0.0 if p.live else duration
        self._gui("row")

    def carried(self) -> dict[str, Any]:
        """What the cast going now was found to hold, for its menu:
        "tracks" (as cast_player.look lists them, None when nobody looked)
        and "subs" and "audio", the subtitle and the chosen sound that go
        with it."""
        return {"tracks": self._tracks, "subs": self._req.get("subs"), "audio": self._req.get("audio")}

    @staticmethod
    def _kept_subtitle(found: dict[str, Any], subs: dict[str, Any] | None) -> dict[str, Any] | None:
        """The remembered subtitle *subs* as the stream lists it; None for
        one that is not there, or a picture nothing here can draw in - it
        was not asked for now, so it is no reason to refuse the film."""
        listed = (found.get("tracks") or {}).get("subtitle") or []
        got = next((t for t in listed if t.get("index") == _index(subs)), None)
        if got is not None and ab.is_picture(got) and not cast_picture.ready():
            log.info("airplay: the remembered subtitle is a picture - left out")
            return None
        return got

    def _tv_fetches(self) -> bool:
        """Whether the TV reads the provider itself now (a direct stream)."""
        return (self.active is not None and self._player is not None
                and self.plan is not None and self.plan.direct)

    def _tv_lets_go(self, req: dict[str, Any]) -> None:
        """What the TV shows lets go of the provider before the same account
        is asked for the next stream - its converter stopped, or the item in
        its player paused (a channel) or taken out (a film's file is read on
        while it is paused) -, and the provider has its moment. Once a cast."""
        if req.get("freed"):
            return
        req["freed"] = True
        if self.bridge.running():
            self.bridge.stop()
        elif self._tv_fetches():
            done = threading.Event()
            self._gui("let_go" if self.plan is not None and self.plan.live else "take_out", done)
            done.wait(OPEN_WAIT_S)
        else:
            return
        time.sleep(ZAP_SETTLE_S)
        req.update(settle=False, quick=True)

    def _asked(self, source: str, agent: str, req: dict[str, Any]) -> dict[str, Any]:
        """What the stream holds (ab.probe) - asked once more, when the
        provider still counted the connection that was just let go."""
        found = ab.probe(source, agent, timeout=8.0, headers=self._headers())
        if req.get("quick") and not _codecs_of(found):
            time.sleep(SETTLE_S - ZAP_SETTLE_S)
            found = ab.probe(source, agent, timeout=8.0, headers=self._headers())
        return found

    @staticmethod
    def _key(address: str) -> str:
        return hashlib.sha256((address or "").encode("utf-8", "replace")).hexdigest()

    def _remember(self, address: str, codecs: list[str], tracks: dict[str, Any] | None = None) -> None:
        if not address or not codecs or privacy.playing_private():
            return
        key = self._key(address)
        self._seen.pop(key, None)
        self._seen[key] = list(codecs)
        if tracks:
            self._seen_tracks[key] = tracks
        while len(self._seen) > SEEN_MAX:
            old = next(iter(self._seen))
            self._seen.pop(old)
            self._seen_tracks.pop(old, None)

    def _look_into(self, target: str, address: str, agent: str,
                   req: dict[str, Any]) -> tuple[list[str], dict[str, Any] | None]:
        """What the stream at *target* holds - remembered from this session,
        else asked of the player - as codecs ([] when it cannot be told) and
        its answer (None when remembered). A zap waits for it, so not long. On
        a zap the stream on the TV lets go first: paused - as quick as the
        TV's own swap to the next channel - or, through the bridge, the
        converter stopped and the provider given its moment, as before."""
        known = self._seen.get(self._key(address))
        if known:
            log.info("airplay: the stream is %s, as cast before", ",".join(known))
            return list(known), None
        zapped = False
        if req.get("settle"):
            if self.bridge.running():
                # It held the provider's connection: it goes first, and
                # the provider has its moment, as a zap through the bridge.
                self.bridge.stop()
                time.sleep(ZAP_SETTLE_S)
                req["settle"] = False       # let go once: not again before the bridge
                zapped = True
            done = threading.Event()
            self._gui("let_go", done)
            done.wait(OPEN_WAIT_S)
        found = ab.probe(target, agent, timeout=8.0, headers=self._headers())
        codecs = _codecs_of(found)
        if not codecs and zapped:
            # Refused: the provider still counted the last one's connection.
            time.sleep(SETTLE_S - ZAP_SETTLE_S)
            found = ab.probe(target, agent, timeout=8.0, headers=self._headers())
            codecs = _codecs_of(found)
        self._remember(address, codecs, found.get("tracks"))
        return codecs, found

    def _open_blocking(self, target: str, offset: float, seek_to: float, gen: int) -> None:
        """*target* in the player, on the GUI thread - unless the cast was
        stopped, or another begun, since *gen*: looked at here and there."""
        box: dict[str, Any] = {}
        done = threading.Event()
        if self._generation == gen:
            self._gui("open", (target, offset, seek_to, gen, box, done))
        else:
            box["stopped"] = True
            done.set()
        opened = done.wait(OPEN_WAIT_S)
        if "stopped" in box:
            log.info("airplay: the cast was stopped while its stream was made ready")
            if target.startswith(self.bridge.url or "-"):
                self.bridge.stop()
            raise LocalizedError("cast_stopped")
        if not opened:
            raise LocalizedError("airplay_failed", msg="no answer")
        if "error" in box:
            raise LocalizedError("airplay_failed", msg=box["error"])

    def _where(self, url: str) -> str:
        """An address for the log: no login, not the bridge's token, and
        nothing of what plays privately."""
        text = privacy.url_for_log(url)
        token = (self.bridge.prefix or "").strip("/")
        return text.replace(token, "***") if token else text

    # -- the GUI thread ----------------------------------------------------------

    def _gui(self, name: str, arg: Any = None) -> None:
        if QThread.currentThread() is self.thread():
            self._carry_out(name, arg)
        else:
            self._call.emit(name, arg)

    def _carry_out(self, name: str, arg: Any) -> None:
        try:
            if name == "open":
                target, offset, seek_to, gen, box, done = arg
                try:
                    if self._generation != gen:
                        box["stopped"] = True
                        return
                    self._open(target, offset, seek_to)
                except Exception as e:
                    box["error"] = f"{type(e).__name__}: {e}"
                    log.info("airplay: the player did not open (%s)", e)
                finally:
                    done.set()
                return
            if name == "close":
                self._close()
                return
            if name == "let_go":
                # The stream on the TV stops asking the provider: paused,
                # the route and the window kept for the next one.
                try:
                    if self._player is not None:
                        self._player.pause()
                finally:
                    arg.set()
                return
            if name == "take_out":
                try:
                    if self._player is not None:
                        self._player.pause()
                        self._unwatch_item()
                        self._player.replaceCurrentItemWithPlayerItem_(None)
                finally:
                    arg.set()
                return
            if name == "row":
                self._show_row()
                return
            if name == "failed":
                self._finish(str(arg or "airplay_failed_play"))
                return
            if name == "detect":
                if self._row is not None:       # else the dialog closed meanwhile
                    self._detect(True)
                return
            if name == "show":
                if self._panel is not None:
                    self._hide_timer.stop()
                    at = _Panel.place(self._anchor_rect())
                    if at is not None:
                        self._panel.panel.setFrameTopLeftPoint_(at)
                    self._panel.show(focus=True)
                    self._ask_menu()
                return
            p = self._player
            if p is None:
                return
            if name == "play":
                if self._external and self._raw_ext:
                    p.play()
            elif name == "pause":
                p.pause()
            elif name == "seek":
                p.seekToTime_(cmtime(max(0.0, float(arg))))
            elif name == "volume":
                p.setVolume_(float(arg))
            elif name == "muted":
                self._apply_mute(p)
        except Exception as e:
            log.debug("airplay: %s: %s", name, e)

    def _open(self, target: str, offset: float, seek_to: float) -> None:
        f = _frameworks()
        nsurl = f.fd.NSURL.URLWithString_(target)
        if nsurl is None:
            raise ValueError("not an address")
        item = f.av.AVPlayerItem.playerItemWithURL_(nsurl)
        log.info("airplay: opening %s", self._where(target))
        self._unwatch_item()
        now = time.monotonic()
        first = self._player is None
        if first:
            p = f.av.AVPlayer.playerWithPlayerItem_(item)
            p.setAllowsExternalPlayback_(True)
            self._player = p
            self._raw_ext = self._external = self._ever_external = False
            self._raw_at, self._lost_at, self._swapped_at = now, 0.0, 0.0
            self._errors_said = 0
            log.info("airplay: AVPlayer made, external playback allowed (%s)",
                     bool(p.allowsExternalPlayback()))
        else:
            p = self._player
            p.replaceCurrentItemWithPlayerItem_(item)
            # A route already lost stays lost from now: the grace starts
            # over, not from before the new stream was readied.
            if self._ever_external and not self._external:
                self._lost_at = now
            if self._ever_external:
                self._swapped_at = now
            # A new bridge the TV has yet to ask: its time to reach it
            # starts now, not when the route first came up (a seek in the
            # archive said "not reached" at once).
            if self._external:
                self._external_since = now
            log.info("airplay: a new stream in the same player - the route "
                     "and the AirPlay window stay")
        self._offset, self._pos, self._note, self._note_error = (
            offset, 0.0, "", "")
        # A film begun part way: the TV is told so, and its time is the film's.
        self._clock = 0.0 if self.bridge.before > 0 and target.startswith(self.bridge.url or "-") else offset
        self._clock_known = self._clock == offset
        self._pos = offset - self._clock
        self._opened_at = self._loading_since = now
        self._loaded_again = 0
        self._opened_url = target
        self._to_show = self._beside
        self._user_paused = False
        self._begun_again = 0
        self._said_unreached = False
        p.setVolume_(self._volume)
        # Never on this Mac's speakers or screen: paused and muted until the
        # Apple TV has it; a new stream on a route already chosen goes on.
        self._apply_mute(p)
        if self._external and self._raw_ext:
            p.play()
        else:
            p.pause()
        if seek_to > 0:
            p.seekToTime_(cmtime(seek_to))
        self._watch_item(item)
        if first:
            self._watch(p, _PLAYER_KEYS, self._kvo_player)
            try:
                self._make_panel(p)
            except Exception:
                self._close()
                raise
        self.state = "BUFFERING/NONE" if self._external else "WAITING/ROUTE"
        self._timer.start()
        self._show_row()

    def _anchor_rect(self) -> tuple[int, int, int, int] | None:
        try:
            return self.anchor() if callable(self.anchor) else None
        except Exception as e:
            log.debug("airplay: the window did not say where the cast card is: %s", e)
            return None

    def _make_panel(self, player: Any) -> None:
        """The AirPlay window, once per cast: Apple's button for this
        player, which the user clicks."""
        try:
            panel = _Panel(player, self._observer(), _Panel.place(self._anchor_rect()))
        except Exception as e:
            log.info("airplay: the AirPlay window could not be made (%s: %s)",
                     type(e).__name__, e)
            raise
        self._panel = panel
        try:
            f = _frameworks()
            name = getattr(f.ak, "NSWindowWillCloseNotification",
                           "NSWindowWillCloseNotification")
            self._panel_notes.append(
                f.fd.NSNotificationCenter.defaultCenter()
                .addObserverForName_object_queue_usingBlock_(
                    name, panel.panel, f.fd.NSOperationQueue.mainQueue(),
                    _note_block(self, "window_closed")))
        except Exception as e:
            log.debug("airplay: not told when the window closes (%s)", e)
        panel.veil(True)
        panel.show(focus=True)
        self._open_timer.start()
        log.info("airplay: waiting for an Apple TV to be picked in Apple's list")

    # -- what Apple tells (KVO, notifications, the picker's delegate) -------------

    def _observer(self) -> Any:
        if self._obs is None and not self._obs_failed:
            try:
                obs = _observer_class().alloc().init()
                obs.sink = weakref.ref(self)
                self._obs = obs
            except Exception as e:
                self._obs_failed = True
                log.info("airplay: no key-value observing (%s: %s) - the 1 s "
                         "check reads the player instead", type(e).__name__, e)
        return self._obs

    def _watch(self, obj: Any, keys: tuple[str, ...],
               into: list[tuple[Any, str]]) -> None:
        obs = self._observer()
        if obs is None:
            return
        for key in keys:
            try:
                obj.addObserver_forKeyPath_options_context_(
                    obs, key, _KVO_NEW, None)
                into.append((obj, key))
            except Exception as e:
                say_once(f"airplay:kvo:{key}", "airplay: cannot observe %s "
                         "(%s) - the 1 s check covers it", key, e)

    def _unwatch(self, into: list[tuple[Any, str]]) -> None:
        for obj, key in into:
            try:
                obj.removeObserver_forKeyPath_(self._obs, key)
            except Exception as e:
                log.debug("airplay: removing the %s observer: %s", key, e)
        into.clear()

    def _watch_item(self, item: Any) -> None:
        f = _frameworks()
        center = f.fd.NSNotificationCenter.defaultCenter()
        queue = f.fd.NSOperationQueue.mainQueue()
        for key, what in _ITEM_NOTES:
            name = getattr(f.av, key, key)
            try:
                self._item_notes.append(
                    center.addObserverForName_object_queue_usingBlock_(
                        name, item, queue, _note_block(self, what)))
            except Exception as e:
                log.debug("airplay: no %s (%s)", key, e)
        self._watch(item, _ITEM_KEYS, self._kvo_item)

    def _unwatch_item(self) -> None:
        self._unwatch(self._kvo_item)
        self._forget(self._item_notes)

    def _forget(self, tokens: list[Any]) -> None:
        if not tokens:
            return
        try:
            center = _frameworks().fd.NSNotificationCenter.defaultCenter()
            for token in tokens:
                center.removeObserver_(token)
        except Exception as e:
            log.debug("airplay: removing an observer: %s", e)
        tokens.clear()

    def _on_kick(self, what: str) -> None:
        try:
            if what == "routes":
                self._read_routes()
                return
            if what == "window_closed":
                self._window_closed()
                return
            self._explain(what)
            if what == "menu_closed":
                self._menu_timer.start()
        except Exception as e:
            log.debug("airplay: %s: %s", what, e)
        self._sync()

    def _explain(self, what: str) -> None:
        """What changed, in the log. The route itself is logged where it is
        read (_route), whichever way the change was seen first."""
        p = self._player
        if p is None:
            return
        if what == "timeControlStatus":
            tc = int(p.timeControlStatus())
            reason = ""
            if tc == _TC_WAITING:
                reason = str(p.reasonForWaitingToPlay() or "")
            log.debug("airplay: the player is %s%s", _TC_NAMES.get(tc, tc),
                      f" ({reason})" if reason else "")
            if tc != _TC_PLAYING and not self._user_paused and (hand := self.bridge.hand()):
                log.info("airplay: the TV stopped by itself - %s", hand)
        elif what == "status":
            item = p.currentItem()
            if item is None:
                return
            st = int(item.status())
            if st != _FAILED:           # a failure is told by _failed, with why
                log.info("airplay: the stream is %s", _ITEM_STATUS.get(st, st))
        elif what == "menu_open":
            self._unveil_timer.stop()
            log.info("airplay: Apple's AirPlay menu opened")
        elif what == "menu_closed":
            log.info("airplay: Apple's AirPlay menu closed (external playback "
                     "%s)", "on" if _external(p) else "off")
        elif what == "stalled":
            log.info("airplay: playback stalled - the stream did not come "
                     "fast enough")
        elif what == "errorlog":
            self._log_error_entry(p.currentItem())
        elif what == "end":
            log.info("airplay: the title played to its end")

    def _log_error_entry(self, item: Any) -> None:
        """The newest entry of the item's error log: an HLS playlist or
        segment the player or the Apple TV could not read, and why."""
        if item is None or self._errors_said >= ERROR_LOG_MAX:
            return
        errors = item.errorLog()
        events = errors.events() if errors is not None else None
        if not events:
            return
        e = events[len(events) - 1]
        self._errors_said += 1
        log.info("airplay: AVFoundation's error log: %s %s: %s (%s)",
                 e.errorDomain(), int(e.errorStatusCode()),
                 _clean(str(e.errorComment() or "")),
                 self._where(str(e.URI() or "")))

    def _open_menu(self) -> None:
        """The list of Apple TVs, without a click on Apple's button first."""
        if self._panel is not None and not self._external:
            self._ask_menu()

    def _ask_menu(self) -> None:
        panel = self._panel
        if panel is None:
            return
        if not panel.open_menu():
            self._unveil()
            return
        log.info("airplay: Apple's menu asked to open by itself")
        self._unveil_timer.start()

    def _unveil(self) -> None:
        """Apple's menu did not open by itself: the panel is shown, its
        button to be clicked by hand."""
        self._unveil_timer.stop()
        if self._panel is not None:
            log.info("airplay: Apple's menu did not open - the AirPlay window is shown for its button")
            self._panel.veil(False)
            self._panel.show()

    def _menu_hint(self) -> None:
        p = self._player
        if p is None or self._external or _external(p):
            return
        log.info("airplay: Apple's menu closed %d s ago and the player is not "
                 "on an AirPlay route - no Apple TV picked, or it did not take "
                 "the stream", MENU_HINT_S)

    def _hide_panel(self) -> None:
        """The Apple TV has held the stream for PANEL_HIDE_S: the panel
        steps aside - only while the route still holds; one that went
        meanwhile leaves Apple's button where the user can reach it."""
        panel = self._panel
        if panel is None or not (self._external and self._raw_ext):
            return
        try:
            panel.hide()
            log.info("airplay: on the Apple TV - the AirPlay window steps "
                     "aside (the cast strip's AirPlay button brings it back)")
        except Exception as e:
            log.debug("airplay: hiding the AirPlay window: %s", e)

    def _window_closed(self) -> None:
        if self._closing or self._player is None:
            return
        if self._ever_external or self._raw_ext:
            log.info("airplay: the AirPlay window was closed; the cast goes on "
                     "(the cast panel brings the window back)")
            return
        log.info("airplay: the AirPlay window was closed before an Apple TV "
                 "was picked")
        self._finish("airplay_no_route")

    # -- AVRouteDetector, while the cast dialog is open ---------------------------

    def _detect_soon(self) -> None:
        """Route detection once the dialog is on screen: AVFoundation and
        AVKit take a second or more to load the first time, which the
        dialog waited for before it showed. The scan waits for the answer
        from now on, as if it ran."""
        self._routes, self._detecting_since = None, time.monotonic()
        self._detected.clear()
        self._detect_later.start()

    def _load_detection(self) -> None:
        if self._detector is not None:
            self._gui("detect", True)
            return

        def load() -> None:
            began = time.monotonic()
            try:
                f = _frameworks()
                # PyObjC looks a class up the first time it is asked for.
                f.av.AVRouteDetector, f.kit.AVRoutePickerView  # noqa: B018
            except Exception as e:
                log.debug("airplay: loading Apple's parts: %s", e)   # _detect says it
            log.debug("airplay: Apple's parts loaded in %d ms",
                      (time.monotonic() - began) * 1000)
            try:
                self._gui("detect", True)
            except RuntimeError:
                pass                       # the app is closing

        threading.Thread(target=load, daemon=True, name="airplay-load").start()

    def _detect(self, on: bool) -> None:
        """Apple says route detection costs power: it runs only while the
        cast dialog is open."""
        self._detect_later.stop()
        if not on:
            self._detect_timer.stop()
            if self._detector is not None and self._detecting_since:
                try:
                    self._detector.setRouteDetectionEnabled_(False)
                except Exception as e:
                    log.debug("airplay: route detection off: %s", e)
                log.debug("airplay: route detection off")
            self._routes, self._detecting_since = None, 0.0
            self._detected.set()
            return
        began = time.monotonic()
        try:
            det = self._detector
            if det is None:
                f = _frameworks()
                det = f.av.AVRouteDetector.alloc().init()
                self._detector_notes.append(
                    f.fd.NSNotificationCenter.defaultCenter()
                    .addObserverForName_object_queue_usingBlock_(
                        getattr(f.av, _ROUTES_NOTE, _ROUTES_NOTE), det,
                        f.fd.NSOperationQueue.mainQueue(),
                        _note_block(self, "routes")))
                self._detector = det
            det.setRouteDetectionEnabled_(True)
        except Exception as e:
            say_once("airplay:detect", "airplay: no route detection (%s: %s) "
                     "- AirPlay stays listed", type(e).__name__, e)
            self._routes, self._detecting_since = None, 0.0
            self._detected.set()
            return
        self._routes, self._detecting_since = None, time.monotonic()
        self._detected.clear()
        self._detect_timer.start()
        self._read_routes()
        log.debug("airplay: looking for AirPlay routes (AVRouteDetector, on in %d ms)",
                  (time.monotonic() - began) * 1000)

    def _detect_settled(self) -> None:
        self._read_routes(settled=True)

    def _read_routes(self, settled: bool = False) -> None:
        det = self._detector
        if det is None or not self._detecting_since:
            return
        try:
            found = bool(det.multipleRoutesDetected())
        except Exception as e:
            log.debug("airplay: reading route detection: %s", e)
            self._routes = None
            self._detected.set()
            return
        if not found and not settled and \
                time.monotonic() - self._detecting_since < DETECT_SETTLE_S:
            return                  # no answer yet: it starts out as "no"
        was, self._routes = self._routes, found
        self._detected.set()
        if found != was:
            log.info("airplay: AVRouteDetector %s", "found AirPlay routes"
                     if found else "found no AirPlay route")
        if found:
            self.routes_changed.emit(True)

    def _wait_for_routes(self) -> None:
        since = self._detecting_since
        if not since or self._detected.is_set() \
                or QThread.currentThread() is self.thread():
            return
        left = since + DETECT_SETTLE_S + 1.5 - time.monotonic()
        if left > 0:
            self._detected.wait(left)

    # -- the cast's own life ------------------------------------------------------

    def _apply_mute(self, p: Any) -> None:
        """Sound only on the Apple TV: muted unless the route is on and has
        held, or as the strip says."""
        p.setMuted_(bool(self._muted or not (self._external and self._raw_ext)))

    def _close(self) -> None:
        self._timer.stop()
        self._settle.stop()
        self._menu_timer.stop()
        self._open_timer.stop()
        self._unveil_timer.stop()
        self._hide_timer.stop()
        self._closing = True
        try:
            # Observers first, while what they watch is still there.
            self._unwatch_item()
            self._unwatch(self._kvo_player)
            self._forget(self._panel_notes)
            panel, self._panel = self._panel, None
            if panel is not None:
                panel.close()
            p, self._player = self._player, None
            if p is not None:
                try:
                    p.pause()
                    p.replaceCurrentItemWithPlayerItem_(None)
                except Exception as e:
                    log.debug("airplay: closing the player: %s", e)
                log.debug("airplay: the player and the AirPlay window are "
                          "closed")
        finally:
            self._closing = False
        self._raw_ext = self._external = self._ever_external = False
        self._swapped_at = 0.0
        self.state = "IDLE/NONE"
        self._show_row()

    def _finish(self, why: str) -> None:
        """The cast is over by itself: the route gone, nothing picked, the
        stream failed. The bridge is stopped off this thread - the converter can
        take a second to go."""
        if self.active is None and self._player is None:
            return
        log.info("airplay: ended (%s)", why)
        self.active = None
        self._generation += 1
        self._close()
        threading.Thread(target=self.bridge.stop, daemon=True).start()
        self.ended.emit(why)

    def _sync(self) -> None:
        """Read the player and act on it: from a kick, the settle timer or
        the 1 s tick - the same answer whichever comes first."""
        p = self._player
        if p is None:
            self._timer.stop()
            return
        try:
            self._sync_player(p)
        except Exception as e:
            say_once("airplay:sync", "airplay: reading the player: %s", e)

    def _sync_player(self, p: Any) -> None:
        now = time.monotonic()
        item = p.currentItem()
        if not self._busy and (self._note == "failed" or (
                item is not None and int(item.status()) == _FAILED)):
            self._note = ""
            self._failed(item)
            return
        if self._to_show and item is not None and int(item.status()) == _READY:
            self._to_show = False       # once: turned off on the TV, it stays off
            self._show_subtitle(item)
        if not self._route(p, now):
            return
        if self._stuck(item, now):
            return
        t = seconds(p.currentTime())
        if t is not None and item is not None:
            self._pos = self._told(max(0.0, t), item, now)
        if item is not None and not self.duration and self.plan is not None \
                and not self.plan.live:
            d = seconds(item.duration())
            if d and d > 0:
                self.duration = self._clock + d
        if self._note == "end":
            self.state = "IDLE/FINISHED"
        elif not self._external:
            self.state = "WAITING/ROUTE"
        else:
            tc = int(p.timeControlStatus())
            self.state = ("PLAYING/NONE" if tc == _TC_PLAYING else
                          "BUFFERING/NONE" if tc == _TC_WAITING else
                          "PAUSED/NONE")
        if (self._external and self.bridged() and not self.bridge.remote_seen
                and self._opened_url == self.bridge.url
                and not self._said_unreached
                and now - self._external_since > UNREACHED_S):
            # On the TV, and the TV never asked: macOS's firewall said no,
            # or the TV cannot see this Mac's address.
            self._said_unreached = True
            log.info("airplay: the Apple TV has not reached the bridge")
            self.problem.emit("airplay_unreachable")
        self._show_row()

    def _told(self, t: float, item: Any, now: float) -> float:
        """The TV's time *t* in a film begun part way (airplay_bridge.told_from).
        Until it has come to where the film began, that is where it is; one
        that counts from there instead is taken at its word."""
        if self._clock_known:
            return t
        if t >= self._offset / 2:
            self._clock_known = True
            log.debug("airplay: the Apple TV's own clock is the film's (%d s)", t)
            return t
        if int(item.status()) == _READY and now - self._loading_since > CLOCK_S and t > 1.0:
            self._clock_known, self._clock = True, self._offset
            log.info("airplay: the Apple TV counts from where the film was begun")
            return t
        return self._offset

    def _stuck(self, item: Any, now: float) -> bool:
        """The bridge's stream on the TV and never ready to play, with no
        error from AVPlayer either: handed over anew, LOADS_AGAIN times, and
        then said - never a film standing at 0:00 without a word."""
        if item is None or int(item.status()) == _READY or self._busy or not self.bridged() \
                or not (self._external and self._raw_ext) or self._opened_url != self.bridge.url:
            return False
        since = max(self._loading_since, self._external_since)
        if now - max(since, self.bridge.asked_at) < LOADS_S and now - since < LOADS_MOST_S:
            return False                # reading: taken from it now, it would begin all over
        log.info("airplay: the stream is not ready after %d s on the Apple TV - it has asked for %s",
                 LOADS_S, self.bridge.asked_for())
        if self._loaded_again >= LOADS_AGAIN:
            self._finish("airplay_failed_play")
            return True
        again = self._loaded_again + 1
        log.info("airplay: the playlist said %s", self.bridge.shape())
        # What the TV may have stopped at goes one thing at a time, the
        # subtitle last: the time before what is made, then the playlist above.
        gap, self.bridge.before = self.bridge.before > 0, 0.0
        other = not gap and self.bridge.plain()
        log.info("airplay: handing it over anew (%d of %d)%s", again, LOADS_AGAIN,
                 ", the picture's own playlist alone" if other else ", from where it was begun" if gap else "")
        self._beside = self._beside and not other
        self._open(self.bridge.offered_anew(), self._offset, 0.0)
        self._opened_url = self.bridge.url
        self._loaded_again = again
        return True

    @staticmethod
    def _show_subtitle(item: Any) -> None:
        """The playlist's one subtitle picked in *item*. It asks to be shown
        by itself (DEFAULT=YES), but the Mac's caption settings may say
        otherwise. Nothing is lost where AVFoundation cannot be asked."""
        try:
            what = getattr(_frameworks().av, "AVMediaCharacteristicLegible", None)
            group = item.asset().mediaSelectionGroupForMediaCharacteristic_(what) if what else None
            # Captions inside the picture are offered as "clcp" beside it.
            option = next((o for o in (group.options() if group is not None else ())
                           if str(o.mediaType()) != "clcp"), None)
            if option is None:
                log.info("airplay: the player offers no subtitle to pick")
                return
            item.selectMediaOption_inMediaSelectionGroup_(option, group)
            log.info("airplay: the subtitle is picked in the player")
        except Exception as e:      # noqa: BLE001 - the playlist's own DEFAULT is left
            log.info("airplay: the subtitle could not be picked in the player (%s)", type(e).__name__)

    def _route(self, p: Any, now: float) -> bool:
        """The route, debounced: externalPlaybackActive moves the player
        only once it has held for ROUTE_SETTLE_S. Off, the sound goes at
        once; the pause, the grace and the end follow. False once the cast
        has ended here."""
        raw = _external(p)
        if raw != self._raw_ext:
            self._raw_ext, self._raw_at = raw, now
            log.info("airplay: externalPlaybackActive is %s", raw)
            self._apply_mute(p)
            self._settle.start()
        if raw != self._external and now - self._raw_at >= ROUTE_SETTLE_S:
            self._external = raw
            if raw:
                self._ever_external, self._lost_at = True, 0.0
                self._external_since, self._begun_again = now, 0
                self._apply_mute(p)
                self._hide_timer.start()
                if not self._user_paused and self._note != "end":
                    p.play()
                log.info("airplay: on the Apple TV - %s", "paused as asked"
                         if self._user_paused else "playing there")
            else:
                p.pause()
                self._apply_mute(p)
                if self._ever_external:
                    self._lost_at = now
                log.info("airplay: no longer on an AirPlay route - paused")
        if self._external and raw and self._begun_again < BEGINS_AGAIN \
                and not self._user_paused and self._note != "end" \
                and 0 < now - self._external_since < BEGINS_S \
                and int(p.timeControlStatus()) not in (_TC_PLAYING, _TC_WAITING):
            # The picture moving to the Apple TV pauses the player by itself,
            # half a second after it was told to play: it stood still there.
            self._begun_again += 1
            log.info("airplay: paused by itself as the Apple TV took it - playing again")
            p.play()
        if not raw and not self._external and float(p.rate()) != 0.0:
            p.pause()                   # nothing plays on this Mac
            log.debug("airplay: paused - not on an AirPlay route")
        if self._external or self._busy or self._swapping(p, now):
            return True
        if self._ever_external:
            if self._lost_at and now - self._lost_at > ROUTE_GRACE_S:
                self._finish("airplay_route_lost")
                return False
        elif now - self._opened_at > ROUTE_WAIT_S:
            self._finish("airplay_no_route")
            return False
        return True

    def _swapping(self, p: Any, now: float) -> bool:
        """A new item on a route the Apple TV had, not ready yet (for
        SWAP_GRACE_S at most): the route going meanwhile is the TV loading
        it, not the cast ending."""
        if not self._swapped_at or now - self._swapped_at > SWAP_GRACE_S:
            return False
        item = p.currentItem()
        try:
            ready = item is not None and int(item.status()) == 1
        except Exception:
            ready = False
        if ready:
            # Loaded: a route still gone has the ordinary grace from now.
            self._swapped_at = 0.0
            if self._lost_at:
                self._lost_at = now
        return not ready

    def _failed(self, item: Any) -> None:
        why = self._note_error
        if not why and item is not None:
            try:
                why = _error_text(item.error())
            except Exception:
                why = ""
        self._note_error = ""
        log.info("airplay: the stream did not play (%s)",
                 why or "no error given")
        if self.plan is not None and self.plan.direct and not self._fell_back \
                and self._req:
            # The address as it was did not play on the Apple TV: once
            # more through the bridge, which reads it as the player does.
            self._fell_back = True
            log.info("airplay: trying again through the bridge")
            with self._lock:
                self._busy += 1     # before the thread: no second failure
            threading.Thread(target=self._fall_back, args=(self._generation,),
                             daemon=True).start()
            return
        self._finish("airplay_failed_play")

    def _fall_back(self, generation: int) -> None:
        try:
            self._prepare(dict(self._req, start=self.position(),
                               generation=generation), force_bridge=True)
        except Exception as e:
            log.info("airplay: the bridge did not help (%s)", e)
            if self._generation == generation:
                self._call.emit("failed", "airplay_failed_play")
        finally:
            with self._lock:
                self._busy -= 1

    # -- the cast dialog's row (plain Qt) -----------------------------------------

    def dialog_row(self, parent: QWidget) -> QWidget:
        """The AirPlay row of the cast dialog: what to do next, and a button
        that brings the AirPlay window back - Apple's button is in that
        window, never in the dialog. While the dialog is open,
        AVRouteDetector looks for AirPlay routes."""
        holder = QWidget(parent)
        lay = QHBoxLayout(holder)
        lay.setContentsMargins(0, 0, 0, 0)
        label = QLabel(holder)
        label.setWordWrap(True)
        label.setObjectName("DetailMeta")
        button = QPushButton(tr("airplay_button"), holder)
        button.clicked.connect(self.show_window)
        button.hide()
        lay.addWidget(label, 1)
        lay.addWidget(button, 0, Qt.AlignmentFlag.AlignTop)
        self._row = (label, button)
        finished = getattr(parent, "finished", None)
        if finished is not None:
            finished.connect(self._dialog_finished)
        self._detect_soon()
        self._show_row()
        return holder

    def _dialog_finished(self, *_args: Any) -> None:
        self._row = None
        self._detect(False)

    def _row_alive(self) -> tuple[QLabel, QPushButton] | None:
        if self._row is None:
            return None
        from PyQt6 import sip
        if any(sip.isdeleted(w) for w in self._row):
            self._row = None
            return None
        return self._row

    def _show_row(self) -> None:
        row = self._row_alive()
        if row is None:
            return
        label, button = row
        if self._player is None:
            text = tr("airplay_note")
        elif self._external:
            text = tr("airplay_on_tv_window")
        else:
            text = tr("airplay_pick_window")
        if self.plan is not None and self.plan.picture is not None and self._player is not None:
            text += "\n" + tr("airplay_cpu")
        if label.text() != text:
            label.setText(text)
        want = self._panel is not None
        if button.isHidden() == want:
            button.setVisible(want)
