"""Embedded in-app video player (libmpv OpenGL render API)."""

from __future__ import annotations

import os
import re
import sys
import threading
import time
import weakref

from PyQt6.QtCore import (
    QEvent, QObject, QPoint, QRect, QSize,
    Qt, QTimer, pyqtSignal,
)
from PyQt6.QtGui import QColor, QCursor, QKeyEvent, QMouseEvent, QWheelEvent
from PyQt6.QtWidgets import (
    QApplication, QHBoxLayout, QLabel, QLineEdit, QListView, QMenu, QSizePolicy,
    QVBoxLayout, QWidget, QWidgetAction, QPushButton,
)

from ..core import (
    channel_prefs, deinterlace, hwdec, night_mode, player_info, stream_address,
    stream_extras, video_mode,
)
from ..core.log import log, note_web
from ..core.nerd import CertificateUnchecked
from ..core.privacy import for_log, url_for_log
from ..core.local_buffer import buffer_window, rewind_bytes
from ..i18n import tr
from .ab_loop import AbLoopMixin
from .account_notice import AccountNoticeMixin
from .audio_effects import AudioEffectsMixin
from .audio_only import AudioOnlyMixin
from .chapters import ChaptersMixin
from .clip import ClipMixin
from .control_icons import _control_icon
from . import transport
from .dvr_player import DvrPlayerMixin, LiveHookRefused, TunerRefused
from .gapless import GaplessMixin
from .now_playing import NowPlayingMixin
from .key_watch import KeyWatchMixin
from .start_said import StartSaidMixin, core_level
from .loading_overlay import LoadingMixin
from .player_overlays import PlayerOverlaysMixin
from .popout_mirror import PopoutMirrorMixin
from .rewind_bar import RewindBarMixin, live_button
from .seek_slider import VolumeSlider, _SeekSlider, _format_time
from .origin_pill import OriginPillMixin
from .players import begin_load, lacks
from .skip_intro import SkipIntroMixin
from .sleep_timer import SleepTimerMixin
from .snapshot import SnapshotMixin
from .sound_output import SoundOutputMixin
from .speed import SpeedMixin
# aspect_name and on_off stay importable from here, as the tests import them.
from .stats_overlay import StatsOverlayMixin, _StatsLabel, aspect_name, on_off  # noqa: F401
from .stream_info import StreamInfoMixin
from .teletext_subs import TeletextSubsMixin
from .menus import submenu
from .thumbs import ThumbsMixin
from .tracks import TracksMixin, _delay_key, _set_forced_only, _subtitle_to_load
# The window-thread surface the pop-out's mirror builds on stays importable
# from here, as the tests import it.
from .video_surface import _MpvGLWidget  # noqa: F401
from .video_thread import make_video_surface, swap_for_fallback
from ..ui.theme import P


def _mpv_api() -> tuple[int, int] | None:
    """libmpv's client API version (core/hwdec.mpv_value reads it)."""
    from .players import _libmpv
    return getattr(_libmpv, "MPV_VERSION", None)


def _is_bare_arrow(modifiers) -> bool:
    """True when no real modifier is held. macOS tags arrow keys with
    KeypadModifier, which must be ignored or no arrow ever reads as 'bare'."""
    return (modifiers & ~Qt.KeyboardModifier.KeypadModifier) == \
        Qt.KeyboardModifier.NoModifier


def _is_shift_arrow(modifiers) -> bool:
    """True when only Shift is held (again ignoring the macOS KeypadModifier).
    Shift+arrow steps the timeshift timeline; a bare arrow fine-seeks."""
    return (modifiers & ~Qt.KeyboardModifier.KeypadModifier) == \
        Qt.KeyboardModifier.ShiftModifier


def sideways_view(widget) -> bool:
    """True when the widget with the keyboard moves with Left and Right
    itself - a grid of posters or tiles, a row of cards that scrolls
    sideways, the guide, a series' seasons, a switch, a window of its own
    that reads them (teletext, a box's remote, multiview) -, so there the
    arrows move as they do with nothing playing and never seek what plays.
    A list of rows, where they would move nothing, leaves them to the
    player, as does the picture. A widget, or one it lies in, says so for
    itself with ``takes_sideways``: True, or a function asked as the key
    comes."""
    try:
        if widget is None or not widget.isVisible():
            return False
        if isinstance(widget, QListView) and getattr(widget, "takes_sideways", None) is None:
            return (widget.flow() == QListView.Flow.LeftToRight
                    or widget.viewMode() == QListView.ViewMode.IconMode)
        w = widget
        while w is not None:
            own = getattr(w, "takes_sideways", None)
            if own is not None:
                return bool(own() if callable(own) else own)
            if w.isWindow():
                break
            w = w.parentWidget()
    except RuntimeError:
        pass                # the widget is on its way out
    return False


def live_subtitles(settings) -> bool:
    """Subtitles on live channels as on films and series (the default), or
    live channels open without them (Settings > Picture and sound)."""
    return settings is None or str(settings.value("sub_live", "true")) != "false"


class _MacInputFilter(QObject):
    """macOS-only application-level input filter for the embedded player.

    On macOS a QOpenGLWidget does not reliably get keyboard focus or drive its
    own cursor rect, so two things that work through plain widget events on
    Linux don't on macOS:
      * plain Left/Right seek - the keys fall through to the channel list (mini
        player) or the window (fullscreen) and change channel instead of
        seeking ±10 s;
      * the idle cursor-hide over the video surface.
    Filtering at the application level sidesteps the focus problem. The
    seek keys are filtered on every system, the cursor on macOS alone.

    And on every system, a real move of the pointer over the picture
    (``_pointer_moved``): whatever widget is under it - the video, a control,
    the centre button, the stats - everything that comes up on a move comes
    up together (``EmbeddedPlayer._pointer_over_picture``). Only the video's
    own move events brought the full screen's controls back, and macOS hands
    a GL surface those unreliably: the timeline came up and the row of
    controls did not until a click.
    """

    def __init__(self, player: "EmbeddedPlayer") -> None:
        super().__init__(player)
        self._player = player
        self._cursor_timer = QTimer(self)
        self._cursor_timer.setSingleShot(True)
        self._cursor_timer.setInterval(2000)
        self._cursor_timer.timeout.connect(self._maybe_hide_cursor)
        self._cursor_watch = QTimer(self)       # while it is hidden: did it move?
        self._cursor_watch.setInterval(self._CURSOR_WATCH_MS)
        self._cursor_watch.timeout.connect(self._cursor_look)
        QApplication.instance().installEventFilter(self)

    def _over_video(self) -> bool:
        p = self._player
        if p.current_url is None or p.video.mpv is None or not p.video.isVisible():
            return False
        top_left = p.video.mapToGlobal(p.video.rect().topLeft())
        return QRect(top_left, p.video.size()).contains(QCursor.pos())

    def _maybe_hide_cursor(self) -> None:
        from ..core.platform_macos import set_cursor_hidden
        # Never hide while a menu or dialog is up. The subtitle/audio menus
        # and the right-click menu overlap the video, so the geometric
        # over-video test held true while the user was mid-choice - the
        # cursor vanished inside the open menu and (native menus swallow
        # the mouse-move events that un-hide it) only came back on a click.
        if (QApplication.activePopupWidget() is not None
                or QApplication.activeModalWidget() is not None):
            return
        if self._app_in_front() and self._over_video():
            set_cursor_hidden(True)
            self._cursor_watch.start()

    @staticmethod
    def _app_in_front() -> bool:
        """The pointer over another app's window on top is not ours to hide."""
        return QApplication.applicationState() == Qt.ApplicationState.ApplicationActive

    #: How often a hidden pointer is asked where it is.
    _CURSOR_WATCH_MS = 50

    def _cursor_look(self) -> None:
        """Where the pointer is, asked while it is hidden and as long as full
        screen lasts: with the window the whole screen macOS stopped sending
        moves, and it came back only with a click. A move seen here and not
        sent does what a sent one does."""
        from ..core import platform_macos as mac
        at, hidden = QCursor.pos(), mac.cursor_is_hidden()
        if not hidden and not getattr(self._player, "_fs_ui", False):
            self._cursor_watch.stop()
            return
        last = self.__dict__.get("_last_at")
        if last is None:
            self._last_at = last = at
        if (at - last).manhattanLength() <= 2:
            return
        if hidden:
            log.info("video: the hidden pointer moved without the app being told")
            mac.set_cursor_hidden(False)
        if self._app_in_front():
            self._cursor_timer.start()
            self._pointer_moved(at)
        else:
            self._last_at = at

    # Application-level filter = called for EVERY event in the app, so the
    # dispatch must be as close to free as possible. Module-level frozensets
    # beat rebuilding enum tuples per call (profiled: the enum lookups alone
    # showed up in the fullscreen-toggle trace). PyQt hands a key or mouse
    # event over as its own class, so an isinstance test lets every other
    # event through before event.type() builds its enum: building the
    # Settings window alone sends some forty thousand events through here.
    _MOUSE_EVS = frozenset({
        QEvent.Type.MouseMove, QEvent.Type.MouseButtonPress,
        QEvent.Type.MouseButtonRelease,
    })
    _KEY_EVS = frozenset({QEvent.Type.KeyPress, QEvent.Type.KeyRelease})
    _IS_MAC = sys.platform == "darwin"

    def eventFilter(self, obj, event):
        if isinstance(event, QKeyEvent):
            et = event.type()
            if et in self._KEY_EVS and self._handle_seek_key(
                    event, et == QEvent.Type.KeyPress):
                return True
        elif isinstance(event, QWheelEvent):
            return self._wheel(obj, event)
        elif isinstance(event, QMouseEvent) and self._mouse_event(event):
            return False
        elif (self._IS_MAC and isinstance(event, QMouseEvent)
              and event.type() in self._MOUSE_EVS):
            # Any mouse activity un-hides - including the click that opens
            # a context menu, so the menu never comes up with an invisible
            # pointer. Only idle time over the bare video re-hides - and a
            # move Qt sends while the pointer rests is no move.
            from ..core.platform_macos import cursor_moved, set_cursor_hidden
            if event.type() == QEvent.Type.MouseMove:
                at = event.globalPosition().toPoint()
                if not cursor_moved(at.x(), at.y()):
                    return False
            set_cursor_hidden(False)
            if self._over_video():
                self._cursor_timer.start()
                # A QOpenGLWidget on macOS delivers its own mouseMoveEvent
                # erratically, so the centre play/pause button revealed from
                # the widget's move signal came up only sometimes. Reveal it
                # from this app-level move filter too - it fires reliably
                # whenever the pointer is over the video.
                try:
                    self._player._reveal_center()
                except Exception:
                    pass
            else:
                self._cursor_timer.stop()
        return False

    #: One notch of a mouse wheel, as Qt counts it; a touchpad's smaller
    #: steps add up to one.
    _WHEEL_NOTCH = 120
    #: A quick turn of several notches gathered into one seek.
    _WHEEL_GATHER_MS = 90

    def _wheel(self, obj, event) -> bool:
        """The mouse wheel over the picture seeks what plays (#64), by the
        seek step - a notch at a time, gathered for a moment so a quick turn
        is one seek. True when the wheel was the picture's: nothing under
        the pointer turns with it (the scrubber floating on it). A live
        channel without its buffer, a modifier held, a menu open, the
        pointer off the picture: the wheel does what it did."""
        mine = self.__dict__
        p = mine.get("_player")
        if p is None or event.type() != QEvent.Type.Wheel:
            return False
        try:
            mods = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
            if mods != Qt.KeyboardModifier.NoModifier:
                return False
            if QApplication.activePopupWidget() is not None:
                return False
            surf = getattr(p, "_ov_surface", None) or p.video
            host = surf.parentWidget() if surf is not None else None
            if host is None or not surf.isVisible():
                return False
            if not isinstance(obj, QWidget) or not (obj is host or host.isAncestorOf(obj)):
                return False
            at = event.globalPosition().toPoint()
            if not QRect(surf.mapToGlobal(QPoint(0, 0)), surf.size()).contains(at):
                return False
            # The song controls sit over the picture. Leave the wheel to
            # them, including events Qt propagates at either end of the queue.
            card = p._np_card
            controls = card.controls if card is not None else None
            if controls is not None and controls.isVisible() and (
                    obj is controls or controls.isAncestorOf(obj)
                    or controls.mask().contains(controls.mapFromGlobal(at))):
                return False
            if obj is p.vol or obj is p.fs_vol:
                return False        # the volume over the picture: its own turn
            if not p.wheel_can_seek():
                return False
        except RuntimeError:
            return False            # the player is on its way out
        acc = mine.get("_wheel_acc", 0) + event.angleDelta().y()
        notches = int(acc / self._WHEEL_NOTCH)          # toward zero
        self._wheel_acc = acc - notches * self._WHEEL_NOTCH
        if notches:
            self._wheel_notches = mine.get("_wheel_notches", 0) + notches
            timer = mine.get("_wheel_timer")
            if timer is None:
                timer = QTimer(self)
                timer.setSingleShot(True)
                timer.setInterval(self._WHEEL_GATHER_MS)
                timer.timeout.connect(self._wheel_flush)
                self._wheel_timer = timer
            if not timer.isActive():
                timer.start()
        event.accept()
        return True

    def _wheel_flush(self) -> None:
        mine = self.__dict__
        notches, self._wheel_notches = mine.get("_wheel_notches", 0), 0
        p = mine.get("_player")
        if notches and p is not None:
            try:
                p.wheel_seek(notches)
            except RuntimeError:
                pass

    def _mouse_event(self, event) -> bool:
        """A move seen for every system (a real one over the picture tells
        the player); True when there is nothing more to do with *event*
        here - everywhere but macOS, whose cursor wants it too."""
        if event.type() == QEvent.Type.MouseMove:
            self._pointer_moved(event.globalPosition().toPoint())
        return not self._IS_MAC

    def _pointer_moved(self, at) -> None:
        # Its own dict, not getattr: a filter a test made without Qt's
        # __init__ raises RuntimeError for any attribute it lacks.
        mine = self.__dict__
        last = mine.get("_last_at")
        if last is not None and (at - last).manhattanLength() <= 2:
            return      # a move Qt sends while the pointer rests is no move
        self._last_at = at
        p = mine.get("_player")
        if p is None:
            return
        try:
            surf = getattr(p, "_ov_surface", None) or p.video
            if surf is None or not surf.isVisible():
                return
            if not QRect(surf.mapToGlobal(QPoint(0, 0)), surf.size()).contains(at):
                return
            p._pointer_over_picture()
        except RuntimeError:
            pass            # the player is on its way out

    def _handle_seek_key(self, event, pressed: bool) -> bool:
        if event.key() not in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            return False
        # Ctrl/Cmd+arrows stay a channel zap; claim the bare presses (fine-seek)
        # and Shift+arrow (timeline step). On macOS the arrow keys carry
        # KeypadModifier, so ignore that one bit - otherwise no arrow ever
        # counts as "bare" and every one falls through to the channel list.
        bare = _is_bare_arrow(event.modifiers())
        shift = _is_shift_arrow(event.modifiers())
        if not (bare or shift):
            return False
        p = self._player
        if p.current_url is None:
            return False
        # Never steal arrows from a text field (search box, PIN entry, ...),
        # nor a press from a view that moves with them (a grid of posters):
        # the release still stops a seek held down.
        focus = QApplication.focusWidget()
        if isinstance(focus, QLineEdit):
            return False
        if pressed and sideways_view(focus):
            return False
        back = event.key() == Qt.Key.Key_Left
        # Gate on the MODE, not the bar's visibility - the bar now auto-hides,
        # but a timeshift channel is still steppable while it's tucked away.
        timeline = p._seek_mode == "timeline"
        # Shift+arrow: step the timeline into the archive - one jump per press
        # (no auto-repeat) since each reloads a segment.
        if shift and timeline:
            if pressed and not event.isAutoRepeat():
                p.arrow_scrub(back, step=True)
            return True
        # Bare arrow on a seekable stream (movie, catch-up segment, live
        # buffer): fine-seek, with hold-to-seek while the key is down.
        if p._mpv_seekable():
            if pressed:
                p._on_seek_key_press(event)
            else:
                p._on_seek_key_release(event)
            return True
        # Non-seekable timeshift live edge: swallow the bare arrow so it doesn't
        # swap the channel (use Shift+arrow to step into the archive).
        if timeline:
            return True
        return False


# How subtitles look (Settings -> Audio & subtitles): size in percent and
# the colour of text subtitles.
SUB_SCALES = ("75", "100", "125", "150", "200")
SUB_COLORS = {"white": "#FFFFFF", "yellow": "#FFE14D", "grey": "#D0D0D0"}


def _sub_look(s, set_opt) -> None:
    """Style text subtitles (SRT, WebVTT...) from Settings. libass styling,
    applied to the playing stream at once - nothing is reinitialised.
    sub-scale sizes styled (ASS) subtitles too; their colours are theirs."""
    scale = str(s.value("sub_scale", "100") or "100")
    set_opt("sub-scale", int(scale) / 100 if scale in SUB_SCALES else 1.0)
    set_opt("sub-color",
            SUB_COLORS.get(s.value("sub_color", "white"), "#FFFFFF"))
    box = s.value("sub_background", "false") == "true"
    # mpv 0.38+ draws a box from sub-border-style; older builds from a
    # sub-back-color that is not transparent. Both are set: the one a build
    # does not have just fails (set_opt swallows it).
    set_opt("sub-border-style",
            "background-box" if box else "outline-and-shadow")
    set_opt("sub-back-color", "#B3000000" if box else "#00000000")


#: A web page through yt-dlp (YouTube, Twitch...) opens as mpv itself opens
#: it. The reconnect, short probe and buffer tuned for IPTV providers broke
#: YouTube's HLS - blocks and smears on its live streams, which played
#: cleanly in mpv on the same computer. Set for that file only: the next
#: stream has the app's own again. (probesize cannot be mpv's 0; 5 MB is
#: FFmpeg's own default.)
WEB_FILE_OPTIONS = {"demuxer-lavf-o": "", "demuxer-lavf-analyzeduration": "0",
                    "demuxer-lavf-probesize": "5000000", "cache-secs": "3600000",
                    "network-timeout": "60"}


#: A file played over and over (the demo's open films on a loop,
#: providers/demo.py): for that file alone - the next stream plays as ever.
LOOP_FILE_OPTIONS = {"loop-file": "inf"}

#: What of the headers yt-dlp names for a page's stream goes with it, as
#: mpv's own ytdl hook takes them (its set_http_headers): who asks, and
#: where it came from. A cookie never: yt-dlp keeps those out of its
#: http_headers, and the app gives it none.
WEB_HEADERS = ("user-agent", "referer", "x-forwarded-for")


def web_file_options(web_file: tuple[str, dict[str, str]] | None) -> dict[str, str]:
    """A web page's file options (WEB_FILE_OPTIONS) and, where the app asked
    yt-dlp itself (core/ytdlp.resolve; set_web_file), what it said of the
    stream - for that file alone, put back by mpv as it ends: the sound
    yt-dlp picked apart from the picture as an external track of it
    (``audio-files-append``: one item, whatever its address holds), the user
    agent, the referrer and X-Forwarded-For it names (WEB_HEADERS), each as
    a header may be sent (core/playlist_extras.clean_header), the first of
    each kind. Every value goes in whole (load_with_options)."""
    opts = dict(WEB_FILE_OPTIONS)
    if not web_file:
        return opts
    audio, headers = web_file
    if audio:
        opts["audio-files-append"] = audio
    from ..core.playlist_extras import clean_header
    for name, value in (headers or {}).items():
        got = clean_header(name, value)
        low = got[0].lower() if got is not None else ""
        if got is None or low not in WEB_HEADERS:
            continue
        key = {"user-agent": "user-agent", "referer": "referrer"}.get(
            low, "http-header-fields-append")
        opts.setdefault(key, got[1] if key != "http-header-fields-append"
                        else f"{got[0]}: {got[1]}")
    return opts


def _expect(m, address: str, web: bool, outside: bool) -> None:
    """Tell the core's open guard (media/open_guard.py) what this play
    loads, and whose stream it is: the playing source's, none for a web
    page or an address from outside its lists."""
    try:
        from ..core import nerd
        from . import open_guard
        open_guard.expect(m, address, None if web or outside else nerd.source(), web=web)
    except Exception as e:
        log.debug("play: the open guard not told: %s", e)


def _opened_for(m, address: str) -> str:
    """What *m* opens for *address*: the address itself, or the bridge's
    alias apply_stream made for a host whose certificate the source pins
    (core/nerd.opened_for)."""
    try:
        from ..core import nerd
        return nerd.opened_for(m, address)
    except Exception as e:
        log.debug("play: the address opened as it is (%s)", e)
        return address


def rtsp_file_options(url: str | None) -> dict[str, str]:
    """A SAT>IP source's RTSP transport for *url* alone (core/rtsp.py): TCP
    or UDP as the playing source says. {} for every other address, which
    opens exactly as before."""
    if not url:
        return {}
    try:
        from ..core import nerd, rtsp
        return rtsp.mpv_options(nerd.source(), url)
    except Exception as e:
        log.debug("rtsp transport not set: %s", e)
        return {}


#: An option's value loadfile's list takes as it is written.
_PLAIN_VALUE = re.compile(r"[A-Za-z0-9._:/+-]*")


def _option_value(value: str) -> str:
    """*value* as loadfile's list of options takes it whole: as it is when
    it holds nothing that list reads as its own, else in mpv's quoting by
    length, ``%<bytes>%<value>`` - a comma in a user agent, an equals sign
    or a colon in an address stay the value's."""
    text = str(value)
    if _PLAIN_VALUE.fullmatch(text):
        return text
    return f"%{len(text.encode('utf-8', 'surrogatepass'))}%{text}"


def without_reconnect(m) -> str:
    """demuxer-lavf-o as it is set for this stream, less FFmpeg's own
    reconnects: a stream's ClearKey keys and Nerd's low latency stay in it."""
    try:
        now = m["demuxer-lavf-o"]
    except Exception:
        now = None
    return ",".join(f"{k}={_option_value(v)}" for k, v in (now or {}).items()
                    if not str(k).startswith("reconnect")) if isinstance(now, dict) else ""


def no_reconnect(m) -> dict[str, str]:
    """The file options that keep *m* from connecting again by itself."""
    if getattr(type(m), "own_reconnect", False):
        return {"reconnect": "no"}
    return {"demuxer-lavf-o": without_reconnect(m)}


def buffer_options(url: str) -> dict[str, str]:
    """Keep the player's own keyed loopback reads off FFmpeg's environment
    proxy. Never change the proxy of the upstream or a web playlist."""
    if os.environ.get("http_proxy") and re.fullmatch(
            r"http://127\.0\.0\.1:\d+/(?:[A-Za-z0-9_-]{24}/(?:live|s/\d+)\.ts"
            r"|[A-Za-z0-9_-]{32}/(?:w_[0-9a-f]{20}\.ts|[rl]_[0-9a-f]{20}\.[a-z0-9]{2,4}"
            r"|s_[0-9a-f]{20}\.(?:mp4|mkv)|m_[0-9a-f]{24}\.(?:mp4|mkv)(?:\?indexed=1)?))", url):
        return {"stream-lavf-o": "http_proxy="}
    return {}


def load_with_options(m, url: str, options: dict[str, str], plain: bool = True) -> bool:
    """loadfile with options for this file alone. mpv 0.38 put an index
    before the options, and python-mpv's loadfile follows the libmpv only in
    its newer releases - so both forms are tried, then a plain play (none
    with *plain* False: what plays wrong without them). Whether the options
    were taken."""
    opts = ",".join(f"{k}={_option_value(v)}" for k, v in options.items())
    for args in ((url, "replace", "-1", opts), (url, "replace", opts)):
        try:
            m.command("loadfile", *args)
            return True
        except Exception as e:
            log.debug("loadfile with options (%d args): %s", len(args), e)
    if plain:
        m.play(url)
    return False


#: mpv's output that plays nothing and keeps the time: what a muted player
#: opens instead of a stream to the system's sound server.
QUIET_AO = "null"


def ao_text(value) -> str:
    """mpv's ``ao`` option as text to set it back: "" for its own choice,
    else the outputs' names in order (what a user's mpv options asked)."""
    if isinstance(value, str):
        return "" if value == QUIET_AO else value
    try:
        names = [str(e.get("name")) for e in value or () if e.get("name")]
    except Exception:
        return ""
    names = [n for n in names if n != QUIET_AO]
    return ",".join(names)


#: How long play() waits for a web page's file to be gone (some milliseconds).
FILE_END_WAIT = 2.0


def end_file_options(m, wait: float = FILE_END_WAIT) -> bool:
    """End the file load_with_options loaded, and wait until its options
    are back, before the next stream's are set. mpv puts back what such a
    file replaced when it ends - with loadfile replace that is after the
    next stream had written its own, which were lost: the first stream
    after a web page played without Nerd's low latency, or with the buffer
    from before a change. A stop alone is not enough either: a write right
    after it can still come before the core ends the file. The file's path
    is gone once the options are back. Whether that was within *wait*
    seconds (if not, the next stream plays as it did before this)."""
    deadline = time.monotonic() + wait
    try:
        if m.path is None:
            return True
        m.command("stop")
        while m.path is not None:
            if time.monotonic() > deadline:
                log.info("web page: its file was not ended within %.1f s", wait)
                return False
            time.sleep(0.005)
    except Exception as e:
        log.debug("web page: its file not ended first: %s", e)
        return False
    return True


def _weak(m):
    """A core by its weakref - nothing of the player's holds one past its
    shutdown; None for what takes none (not remembered then)."""
    try:
        return weakref.ref(m)
    except TypeError:
        return None


#: How long a place a joined film's seek asked of the server counts as on
#: its way: a step meanwhile starts from it, and the seek that answers it
#: is followed as the person's own.
JOINED_ASK_S = 8.0
#: The archive's steps are opened as one this long after the last, and the next
#: ones go on from there for this long, while it opens.
PROGRAM_STEPS_MS, PROGRAM_ASK_S = 600, 5.0


class EmbeddedPlayer(TeletextSubsMixin, StreamInfoMixin, LoadingMixin,
                     AudioOnlyMixin, GaplessMixin, NowPlayingMixin, KeyWatchMixin, StartSaidMixin,
                     RewindBarMixin, DvrPlayerMixin,
                     PopoutMirrorMixin, PlayerOverlaysMixin, AudioEffectsMixin,
                     SleepTimerMixin, SpeedMixin, OriginPillMixin, SnapshotMixin, ClipMixin, SoundOutputMixin,
                     AbLoopMixin, ChaptersMixin, SkipIntroMixin, ThumbsMixin, StatsOverlayMixin, TracksMixin,
                     AccountNoticeMixin, QWidget):
    """Video pane with libmpv OpenGL rendering, control bar, and fullscreen overlay."""

    _info_loaded = pyqtSignal(str)
    _info_reconfig = pyqtSignal()
    # (a thread) the PMT's teletext pages of stream number n: teletext_subs.
    _ttx_streams_ready = pyqtSignal(int, object)
    # (mpv's event thread) what the loading indicator follows, and its value:
    # media/loading_overlay.py.
    _ld_event = pyqtSignal(str, object)
    # (mpv's event thread) file-loaded with its path, or the track list
    # changed: media/audio_only.py.
    _ao_event = pyqtSignal(str, str)
    # (mpv's event thread) the decoders' verdict on a ClearKey key, or its
    # window past (negative): media/key_watch.py.
    _kw_wrong = pyqtSignal(int)
    # The stream's ClearKey key does not fit: its decoders said so.
    keys_wrong = pyqtSignal()
    # (mpv's event thread) a file of a start failed, or (negative) the start
    # came to its picture: media/start_said.py.
    _said_event = pyqtSignal(int)
    # The stream play() opened turned out to be sound with no picture
    # (True), or to have one after all (False): once per change.
    audio_only_changed = pyqtSignal(bool)
    # A song of one's own music mpv moved on to by itself, its path
    # (media/gapless.py): the window starts it as the next song.
    gapless_moved = pyqtSignal(str)
    stream_info_changed = pyqtSignal(str, object)
    double_clicked = pyqtSignal()
    playback_error = pyqtSignal(str)
    zap = pyqtSignal(int)
    exit_fullscreen = pyqtSignal()
    timeshift_menu = pyqtSignal(object)
    record_menu = pyqtSignal(object)
    popout_requested = pyqtSignal()
    #: The bar's cast button: what plays, to a TV (the window opens its cast
    #: window).
    cast_requested = pyqtSignal()
    music_requested = pyqtSignal(str, int)
    popout_context_menu = pyqtSignal(object)
    docked_context_menu = pyqtSignal(object)   # right-click on the docked video
    stopped = pyqtSignal()
    resume_requested = pyqtSignal()
    dropped = pyqtSignal(float)     # a title's stream ended there, far from its end
    stalled = pyqtSignal()
    # The app's own buffer keeps losing its provider connection: another
    # device or app on the account, most likely. Once per stream.
    contested = pyqtSignal()
    # What began plays without its picture, in a format the player has not.
    picture_refused = pyqtSignal()
    #: "Continue here" (True) or "Stop here" pressed on the message that the
    #: account seems to play elsewhere (media/account_notice.py).
    account_answered = pyqtSignal(bool)
    # LIVE in the DVR row with the buffer far behind the channel: open it again.
    reopen_live = pyqtSignal()
    # The channel watched privately has its buffer on the disk and the
    # recording or cast that kept it there is done (core/dvr_pool's
    # on_private_disk, from any thread): the window opens it again.
    private_on_disk = pyqtSignal()
    # The stream play() opened is playing, once per play(): how many seconds
    # it had already played when the poll saw it (stream health, Nerd).
    first_frame = pyqtSignal(float)
    #: Why the last play() left its stream unopened on purpose, in the
    #: person's words ("" for none): its certificate cannot be checked, or
    #: the home server's channel could not be played here.
    refusal = ""
    #: The last play() was handed its one way to the channel by the live
    #: hook (the home server's session, ui/mw_home_watch.py).
    _hook_one_way = False
    #: A seek in a film or episode joined from the home server's window
    #: (ui/mw_home_activity.py), asked before this player moves: the place
    #: wanted, and the stretch its own read-only copy holds (None: none).
    #: True - the server's player is asked to move, and this one follows its
    #: seek; False - it moves within what it holds, as before. None while
    #: nobody listens: as before.
    joined_seek_hook = None     # (seconds: float, held: BufferWindow | None) -> bool
    #: The place the server was last asked for, and when (monotonic): a
    #: step taken before the server got there starts from it.
    _joined_asked: tuple[float, float] | None = None
    # The stream stats (I) came up or went: what the window polls for them
    # (a box's signal) runs only while they show.
    stats_shown = pyqtSignal(bool)
    finished = pyqtSignal()
    next_episode = pyqtSignal()
    paused_changed = pyqtSignal(bool)
    timeshift_seek = pyqtSignal(int)   # minutes back from live (0 = go live)
    program_seek = pyqtSignal(int)     # seconds from the picked programme start
    track_selected = pyqtSignal(str, object)  # "aid"/"sid", track id or "no"
    subtitle_added = pyqtSignal(str)          # a subtitle file now showing
    # Night mode switched on or off - the options menu, the window's key or
    # Settings: the window says so (night_mode_failed: the core refused it).
    night_mode_changed = pyqtSignal(bool)
    # A stream's sound did not start through the night filter: it plays
    # without it now, and the window says so.
    night_mode_refused = pyqtSignal()
    # (mpv's thread, or this one) A picture of what plays: its path, and
    # whether it was saved (media/snapshot.py).
    picture_taken = pyqtSignal(str, bool)
    # The sound output chosen is not here: the system's default plays, and
    # the window says so - once per device and run (media/sound_output.py).
    sound_device_gone = pyqtSignal()
    # (the player's thread) No sound output could be opened: the picture plays
    # without its sound.
    sound_missing = pyqtSignal()
    # (the player's thread) The stream's sound is of a format that cannot be
    # played, by its name: the picture plays without it.
    sound_unplayable = pyqtSignal(str)

    OVERLAY_HIDE_MS = 3000
    VIDEO_BOX_HEIGHT = 260
    # How long mpv may sit idle (buffer-starved) while not paused before we
    # treat the stream as frozen and ask for a reconnect.
    STALL_SECS = 12
    # Minutes a Left/Right arrow press moves the timeshift live timeline (at the
    # live edge); once inside a seekable archive segment, arrows fine-seek by
    # these seconds instead - matching the on-screen ◀ 10s / 30s ▶ buttons.
    TIMELINE_STEP_MIN = 5
    # The ◀ 10s / 30s ▶ buttons' steps (and the phone remote's); the arrow
    # keys and the wheel over the picture go by the seek step (seek_step).
    SEEK_BACK = 10
    SEEK_FWD = 30
    # Settings > Playback's seek step (#64): what one arrow press or one
    # notch of the mouse wheel over the picture moves, in seconds.
    SEEK_STEPS = (5, 10, 15, 30)
    SEEK_STEP_DEFAULT = 10
    MINIBTN = 28
    # Sleep-timer countdown pill: pinned on (never fades) once this little time
    # is left, so the imminent stop is unmissable.
    SLEEP_PIN_SECS = 30
    ICON_PX = 15  # drawn control-icon size inside the 28px buttons

    def __init__(self, parent: QWidget | None = None,
                 settings=None) -> None:
        super().__init__(parent)
        # Initialised up front because eventFilter() reads them, and events
        # can be delivered to the filtered widgets (e.g. font/style changes
        # on the control bar) while the rest of __init__ is still running.
        self._fs_ui = False
        self._popout_mode = False
        self._mirror = None          # macOS pop-out mirror surface (if any)
        self._dock_ph = None         # 'playing in pop-out' cover, docked side
        # The surface the floating overlays (seek bar, timeshift timeline,
        # stats) anchor to: the docked video normally, the pop-out mirror while
        # popped out on macOS. Its .geometry() is in its parent's coords, and
        # the overlays are reparented alongside, so placement is identical in
        # either window.
        self._ov_surface = None      # set to self.video once it's built
        self._popout_drag_from = None
        self._popout_autohide = False
        # Menu entries the app adds to the options menu (see
        # populate_options_menu). Kept as (label_callable, action) so a
        # language change is picked up when the menu is next opened.
        self.extra_options: list = []
        # The window's way to where these choices are kept for good
        # ("Settings › Picture & sound…"): (label_callable, action), last in
        # the menu after a line - None: not offered.
        self.settings_link = None
        # The window's "Find subtitles online…" (None: not offered), the
        # same way: the player shows the entry, the window knows the site.
        self.find_subtitles = None
        # The window's "Make subtitles from the sound…" (whisper.cpp, on
        # this computer): (offered, make) - shown while offered() says the
        # file playing may have them; None: not offered.
        self.make_subtitles = None
        # A picture of what plays, saved where the window says (snapshot),
        # and the last 30 seconds of a live channel as a clip (clip).
        self._snapshot_init()
        self._clip_init()
        # Nerd's A-B loop (ab_loop), and a title's chapters (chapters).
        self._ab_init()
        self._chapters_init()
        self._popout_bar_timer = QTimer(self)
        self._popout_bar_timer.setSingleShot(True)
        self._popout_bar_timer.setInterval(2500)
        self._popout_bar_timer.timeout.connect(self._hide_popout_bar)
        self.seek_overlay = None
        self._settings = settings
        # Deinterlacing in force (core/deinterlace.py), and whether the core
        # it was last set on takes "auto" - (the core's weakref, True/False),
        # found out once per core (_apply_deinterlace). Never the core
        # itself: nothing holds one past its shutdown.
        self._deint_choice = deinterlace.DEFAULT
        self._deint_core: tuple = (None, None)
        # The deinterlacing filter's errors heard from the core, while a
        # stream is deinterlaced at all (_deint_ear): at most this many said.
        self._deint_said = 0
        # One-shot audio/subtitle track ids for the NEXT play() - set via
        # set_track_prefs() to restore a title's remembered track choices.
        self._pref_aid = None
        self._pref_sid = None
        # (mode, languages) until the tracks are known: _apply_sub_rule.
        self._sub_rule: tuple | None = None
        # One-shot subtitle files for the NEXT play() (set_sub_files).
        self._pref_sub_files: list[str] = []
        # A web page yt-dlp resolved for the NEXT play() (set_web_file,
        # one-shot): its sound's own address and the headers its server
        # wants - and what the play now going on took of it.
        self._web_armed: tuple[str, dict[str, str]] | None = None
        self._web_file: tuple[str, dict[str, str]] | None = None
        # Nerd: the channel the NEXT play() is (set_channel, one-shot), the
        # one playing and the settings of its own it plays with ({}: none).
        self._chan_armed: str | None = None
        self._chan_key: str | None = None
        self._chan_own: dict = {}
        self._chan_store = None
        # Teletext and DVB subtitle tracks (media/teletext_subs.py).
        self._ttx_streams_ready.connect(self._ttx_streams_got)
        # Sound with no picture (media/audio_only.py).
        self._ao_init()
        # The next song handed to mpv before this one ends (media/gapless.py).
        self._gl_init()
        # Where the playing stream's audio delay is kept, if it is: its
        # channel's settings or (anything else) a key of its own.
        self._delay_chan: str | None = None
        self._delay_key: str | None = None
        self._delay_set = False
        self._delay_now = self._delay_of = ""   # what plays, and what it was set for by hand
        # The file on the core was loaded with options of its own (a web
        # page): play() ends it before it sets the next stream's.
        self._own_file_options = False
        # loop_next(): the next play() a file played over and over.
        self._loop_armed = False
        self._ytdl_armed = False
        self._ytdl_retry = ""
        self._loop_this = False
        # Night mode for the sound (core/night_mode.py): whether it is
        # wanted, and what the core was last given (its weakref, on/off) -
        # so a play() that changes nothing writes nothing to mpv, and a core
        # never given the filter is never touched while it is off.
        self._night_on = night_mode.enabled(settings)
        self._night_core = None
        self._night_now = False
        # That core refused the filter: not asked again until night mode
        # is switched (a new core is asked afresh).
        self._night_refused = False
        # The window's key for it, shown in the options menu ("" for none).
        self.night_key = None
        # Docked video-box height scales with the display so the mini player
        # is usefully large on a 27"/4K screen and modest on a laptop -
        # computed once here, then constant (nothing resizes on its own).
        from PyQt6.QtWidgets import QApplication
        scr = QApplication.primaryScreen()
        if scr is not None:
            # Scale the docked box with the screen WIDTH, not its height: the
            # right column's width is what a 16:9 video has to fit into, so a
            # width-based height stays roughly 16:9 for the typical column and
            # avoids tall letterbox bars on narrow laptop screens - while
            # still growing on a wide 27"/4K display. Computed once, so it
            # never drifts when the splitter is dragged.
            self.VIDEO_BOX_HEIGHT = min(
                max(230, int(scr.availableGeometry().width() * 0.17)), 620)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)

        # Drawn on a thread of its own unless switched off or impossible
        # here (media/video_thread.py); else the window-thread surface.
        if settings is not None:            # macOS: Metal or OpenGL, before the first picture
            video_mode.choose_mac_way(settings.value(video_mode.MAC_KEY, ""))
        self.video = make_video_surface(self)
        # This player switches adaptive streams to the variant Nerd's cap
        # allows (_watch_variants): its core may open them on the smallest.
        # The app's own player lists none: it chooses by bitrate alone.
        from .players import _libmpv
        self.video.variant_picker = getattr(getattr(_libmpv, "MPV", None), "lists_variants", True)
        # Hardware-decode preference from Settings, staged on the widget before
        # its lazy GL init builds the mpv core (env DOPEIPTV_HWDEC still wins).
        if settings is not None:
            self.video.hwdec_pref = str(
                settings.value("hwdec_mode", "") or "") or None
        # Route mpv errors through a filter so a user-initiated stop doesn't
        # surface the "aborted / loading failed" mpv fires while it winds
        # the stream down as a "Stream error" toast.
        self._stopping = False
        self._play_args: tuple | None = None
        self._video_swapped = False
        self._wire_video(self.video)
        self._ov_surface = self.video   # overlays anchor here (see __init__)
        # Nerd > Diagnostics and the error report read this player's core
        # as they are asked (core/player_info: what plays and how; display
        # only, nothing set).
        player_info.watch(self)
        # Continuous seek while an arrow key is held down.
        self._seek_hold_dir = 0
        self._seek_hold_timer = QTimer(self)
        self._seek_hold_timer.setInterval(400)
        self._seek_hold_timer.timeout.connect(
            lambda: self._relative_seek(self._seek_hold_dir))
        lay.addWidget(self.video, 1)

        self.bar = QWidget()
        bar_layout = QVBoxLayout(self.bar)
        bar_layout.setContentsMargins(0, 0, 0, 0)
        bar_layout.setSpacing(2)
        self._build_dvr_row()
        controls = QWidget(self.bar)
        bar_layout.addWidget(controls)
        self.prev_btn = QPushButton("◀", objectName="MiniBtn")
        self.prev_btn.setToolTip(tr("tooltip_previous_channel") + " (Ctrl+Left)")
        self.prev_btn.clicked.connect(lambda: self.zap.emit(-1))
        self.next_btn = QPushButton("▶", objectName="MiniBtn")
        self.next_btn.setToolTip(tr("tooltip_next_channel") + " (Ctrl+Right)")
        self.next_btn.clicked.connect(lambda: self.zap.emit(1))
        self.pause_btn = QPushButton("‖", objectName="MiniBtn")
        self.pause_btn.setToolTip(tr("tooltip_pause_resume"))
        self.pause_btn.clicked.connect(self.toggle_pause)
        self.back_btn = QPushButton("−10", objectName="MiniBtn")
        self.back_btn.setToolTip(tr("tooltip_back_10s"))
        self.back_btn.clicked.connect(lambda: self._relative_seek(-10))
        self.back_btn.hide()
        self.fwd_btn = QPushButton("+30", objectName="MiniBtn")
        self.fwd_btn.setToolTip(tr("tooltip_forward_30s"))
        self.fwd_btn.clicked.connect(lambda: self._relative_seek(30))
        self.fwd_btn.hide()
        self.title_lbl = QLabel("", objectName="DetailMeta")
        self.title_lbl.setSizePolicy(QSizePolicy.Policy.Ignored,
                                     QSizePolicy.Policy.Preferred)
        self.seek = _SeekSlider()
        self.seek.seek_requested.connect(self._do_seek)
        self.seek.hide()
        self.time_lbl = QLabel("", objectName="DetailMeta")
        self.time_lbl.hide()
        self.mute_btn = QPushButton("🔊", objectName="MiniBtn")
        self.mute_btn.setToolTip(tr("tooltip_mute_unmute"))
        self.mute_btn.clicked.connect(self.toggle_mute)
        self.vol = VolumeSlider(lambda n: tr("tv_volume", n=n))
        self.vol.setFixedWidth(transport.VOL_MIN)
        self.vol.setToolTip(tr("tooltip_volume"))
        self.vol.valueChanged.connect(self._set_volume)
        # '◀◀' (geometric triangles) rather than the '⏪' emoji, which ignores
        # the colour and rendered grey; amber flags a timeshift channel.
        self.ts_btn = QPushButton("◀◀", objectName="MiniBtn")
        self.ts_btn.setToolTip(tr("tooltip_timeshift"))
        self.ts_btn.setStyleSheet("color:#F2B01E; font-size:11px;")
        self.ts_btn.clicked.connect(
            lambda: self.timeshift_menu.emit(self.ts_btn))
        self.ts_btn.hide()
        self.rec_btn = QPushButton("●", objectName="MiniBtn")
        self.rec_btn.setToolTip(tr("tooltip_record"))
        self.rec_btn.setStyleSheet("color:#FF5C5C;")
        self.rec_btn.clicked.connect(
            lambda: self.record_menu.emit(self.rec_btn))
        self.rec_btn.hide()
        self.opts_btn = QPushButton("⚙", objectName="MiniBtn")
        self.opts_btn.setToolTip(tr("tooltip_audio_subs_aspect"))
        self.opts_btn.clicked.connect(
            lambda: self._show_options_menu(self.opts_btn))
        self.stop_btn = QPushButton("■", objectName="MiniBtn")
        self.stop_btn.setToolTip(tr("tooltip_stop_playback"))
        self.stop_btn.clicked.connect(self.stop)
        self.pop_btn = QPushButton("⧉", objectName="MiniBtn")
        self.pop_btn.setToolTip(tr("tooltip_popout"))
        self.pop_btn.clicked.connect(self.popout_requested)
        # What plays, to a TV: the cast window, the TV used last ready in it
        # (no right click needed - the options menu keeps its entry too).
        self.cast_btn = QPushButton("", objectName="MiniBtn")
        self.cast_btn.setToolTip(tr("tooltip_cast"))
        self.cast_btn.setAccessibleName(tr("tooltip_cast"))
        self.cast_btn.clicked.connect(self.cast_requested)
        self.fs_btn = QPushButton("⛶", objectName="MiniBtn")
        self.fs_btn.setToolTip(tr("tooltip_fullscreen"))
        transport.row(self, controls)
        lay.addWidget(self.bar)
        self.bar.setMouseTracking(True)
        self.bar.installEventFilter(self)

        # The timeline belongs to the bar. It travels with it to the mirror.
        self._seekable = False
        # What seek UI this stream uses:
        #  'vod'      - normal seek bar (movies/series/recordings)
        #  'program'  - a catch-up segment: normal seek bar spanning it
        #  'timeline' - a timeshift channel at the live edge: the live timeline
        #  'live'     - a plain live channel: no seek bar at all
        self._seek_mode = "vod"
        self._program_window = 0.0        # 'program' mode: clamp bar to N secs
        self._program_base = 0.0          # secs of the programme before this segment
        # Where the steps with the keys and the wheel lead, and since when.
        self._program_to: tuple[float, float] | None = None
        self._program_steps = QTimer(self)
        self._program_steps.setSingleShot(True)
        self._program_steps.setInterval(PROGRAM_STEPS_MS)
        self._program_steps.timeout.connect(self._program_stepped)
        self.seek_overlay = QWidget(self.bar)
        so = QHBoxLayout(self.seek_overlay)
        so.setContentsMargins(10, 4, 10, 0)
        so.setSpacing(8)
        so.addWidget(self.time_lbl)
        so.addWidget(self.seek, 1)
        self.end_lbl = QLabel("", objectName="DetailMeta")
        so.addWidget(self.end_lbl)
        bar_layout.insertWidget(0, self.seek_overlay)
        # A programme played from the archive: back to the channel as it
        # airs, in plain sight (_sync_program_live) - it was only in the
        # timeshift menu.
        self.prog_live_btn = live_button()
        self.prog_live_btn.clicked.connect(lambda: self.timeshift_seek.emit(0))
        self.prog_live_btn.hide()
        so.addWidget(self.prog_live_btn)
        self.seek_overlay.hide()
        self.seek_overlay.setMouseTracking(True)
        self.seek_overlay.installEventFilter(self)
        self.seek.installEventFilter(self)
        chain = (self.seek, self.prog_live_btn, self.ts_btn, self.rec_btn, self.mute_btn,
                 self.vol, self.prev_btn, self.back_btn, self.pause_btn, self.fwd_btn,
                 self.next_btn, self.stop_btn, self.cast_btn, self.opts_btn, self.fs_btn)
        for first, second in zip(chain, chain[1:], strict=False):
            QWidget.setTabOrder(first, second)
        # The timeshift live timeline auto-hides like the scrubber: it reappears
        # on mouse-move over the video (and on a keyboard step) and fades after
        # a few idle seconds, so it doesn't sit over the picture forever.
        self._ts_hide_timer = QTimer(self)
        self._ts_hide_timer.setSingleShot(True)
        self._ts_hide_timer.setInterval(self.TS_BAR_HIDE_MS)
        self._ts_hide_timer.timeout.connect(self._hide_ts_timeline)

        self.overlay = QLabel("", self)
        # A station's ICY title, a programme's or a channel's name: words,
        # never markup (AutoText read a tag in them as rich text).
        self.overlay.setTextFormat(Qt.TextFormat.PlainText)
        self.overlay.setStyleSheet(
            "background: rgba(16,16,20,210); color:#ECECF1;"
            "border-radius:10px; padding:10px 14px; font-size:13px;")
        self.overlay.setWordWrap(True)
        self.overlay.hide()

        # A big white play/pause disc in the centre of the video. Shared by the
        # docked, fullscreen and pop-out views (all one widget). It stays up
        # while paused and appears briefly on mouse activity while playing; a
        # click toggles pause. Clicking the video itself does the same (see
        # _on_video_release), with a double-click still reserved for fullscreen.
        self.center_btn = QPushButton(self)
        self.center_btn.setObjectName("CenterPlay")
        self.center_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.center_btn.setFixedSize(72, 72)
        self.center_btn.setStyleSheet(
            "#CenterPlay { background: rgba(16,16,20,140); border:none;"
            " border-radius:36px; }"
            "#CenterPlay:hover { background: rgba(16,16,20,200); }")
        self.center_btn.clicked.connect(self.toggle_pause)
        self.center_btn.hide()
        self._center_hide_timer = QTimer(self)
        self._center_hide_timer.setSingleShot(True)
        self._center_hide_timer.setInterval(2000)
        self._center_hide_timer.timeout.connect(self._maybe_hide_center)
        # Single-click vs double-click: a click waits one double-click interval
        # before toggling pause, so a double-click (fullscreen) can cancel it.
        self._click_timer = QTimer(self)
        self._click_timer.setSingleShot(True)
        self._click_timer.setInterval(QApplication.doubleClickInterval())
        self._click_timer.timeout.connect(self._video_single_click)
        self._ignore_next_release = False

        self.fs_controls = QWidget(self, objectName="FsControls")
        # Scope the pill background to the container: a selectorless rule
        # cascades onto every child, pinning the buttons' background so their
        # hover state never showed. The buttons keep the flat look but get a
        # clear hover highlight.
        self.fs_controls.setStyleSheet(
            "#FsControls { background: rgba(16,16,20,210);"
            " border-radius: 10px; }"
            "#FsControls QPushButton { background: transparent;"
            " border: none; border-radius: 6px; }"
            "#FsControls QPushButton:hover {"
            " background: rgba(255,255,255,0.16); }")
        fc = QVBoxLayout(self.fs_controls)
        fc.setContentsMargins(8, 6, 8, 6)
        fc.setSpacing(8)
        self.fs_prev_btn = QPushButton("◀", objectName="MiniBtn")
        self.fs_prev_btn.setToolTip(tr("tooltip_previous_channel"))
        self.fs_prev_btn.clicked.connect(lambda: self.zap.emit(-1))
        self.fs_next_btn = QPushButton("▶", objectName="MiniBtn")
        self.fs_next_btn.setToolTip(tr("tooltip_next_channel"))
        self.fs_next_btn.clicked.connect(lambda: self.zap.emit(1))
        self.fs_pause_btn = QPushButton("‖", objectName="MiniBtn")
        self.fs_pause_btn.setToolTip(tr("tooltip_pause_resume"))
        self.fs_pause_btn.clicked.connect(self.toggle_pause)
        # Stop in full screen: the bar's own Stop - what also ends the
        # recording, the scrobble and the wake lock - then out of full screen
        # the bar's Exit way, nothing being left to show (_fs_stop).
        self.fs_stop_btn = QPushButton("■", objectName="MiniBtn")
        self.fs_stop_btn.setToolTip(tr("tooltip_stop_playback"))
        self.fs_stop_btn.clicked.connect(self._fs_stop)
        self.fs_back_btn = QPushButton("-10", objectName="MiniBtn")
        self.fs_back_btn.clicked.connect(lambda: self._relative_seek(-10))
        self.fs_back_btn.hide()
        self.fs_fwd_btn = QPushButton("+30", objectName="MiniBtn")
        self.fs_fwd_btn.clicked.connect(lambda: self._relative_seek(30))
        self.fs_fwd_btn.hide()
        self.fs_seek = _SeekSlider()
        self.fs_seek.seek_requested.connect(self._do_seek)
        self.fs_seek.hide()
        self.fs_time_lbl = QLabel("", objectName="DetailMeta")
        self.fs_time_lbl.hide()
        self.fs_mute_btn = QPushButton("\U0001f50a", objectName="MiniBtn")
        self.fs_mute_btn.setToolTip(tr("tooltip_mute_unmute"))
        self.fs_mute_btn.clicked.connect(self.toggle_mute)
        self.fs_vol = VolumeSlider(lambda n: tr("tv_volume", n=n), above=True)
        self.fs_vol.setFixedWidth(transport.VOL_MAX)
        self.fs_vol.setToolTip(tr("tooltip_volume"))
        self.fs_vol.valueChanged.connect(self._set_volume)
        self.fs_ts_btn = QPushButton("◀◀", objectName="MiniBtn")
        self.fs_ts_btn.setToolTip(tr("tooltip_timeshift"))
        self.fs_ts_btn.setStyleSheet("color:#F2B01E; font-size:11px;")
        self.fs_ts_btn.clicked.connect(
            lambda: self.timeshift_menu.emit(self.fs_ts_btn))
        self.fs_ts_btn.hide()
        self.fs_rec_btn = QPushButton("●", objectName="MiniBtn")
        self.fs_rec_btn.setToolTip(tr("tooltip_record"))
        self.fs_rec_btn.setStyleSheet("color:#FF5C5C;")
        self.fs_rec_btn.clicked.connect(
            lambda: self.record_menu.emit(self.fs_rec_btn))
        self.fs_rec_btn.hide()
        self.fs_opts_btn = QPushButton("⚙", objectName="MiniBtn")
        self.fs_opts_btn.setToolTip(tr("tooltip_audio_subs_aspect"))
        self.fs_opts_btn.clicked.connect(
            lambda: self._show_options_menu(self.fs_opts_btn))
        self.fs_exit_btn = QPushButton("✕", objectName="MiniBtn")
        self.fs_exit_btn.setToolTip(tr("tooltip_exit_fullscreen"))
        self.fs_exit_btn.clicked.connect(self.exit_fullscreen.emit)
        self.fs_live_btn = live_button()
        self.fs_live_btn.clicked.connect(lambda: self.timeshift_seek.emit(0))
        self.fs_live_btn.hide()
        seek_line = QHBoxLayout()
        self.fs_end_lbl = QLabel("", objectName="DetailMeta")
        for label in (self.fs_time_lbl, self.fs_end_lbl):
            label.setStyleSheet("color:#e8e8ed; background:transparent;")
        self.fs_end_lbl.hide()
        seek_line.addWidget(self.fs_time_lbl)
        seek_line.addWidget(self.fs_seek, 1)
        seek_line.addWidget(self.fs_end_lbl)
        seek_line.addWidget(self.fs_live_btn)
        fc.addLayout(seek_line)
        transport.row(self, self.fs_controls, full=True)
        self.fs_controls.hide()
        for wdg in (self.fs_controls, self.fs_prev_btn, self.fs_next_btn,
                    self.fs_pause_btn, self.fs_stop_btn, self.fs_live_btn,
                    self.fs_back_btn, self.fs_fwd_btn,
                    self.fs_seek, self.fs_time_lbl, self.fs_mute_btn,
                    self.fs_vol, self.fs_ts_btn,
                    self.fs_rec_btn, self.fs_opts_btn,
                    self.fs_exit_btn):
            wdg.setMouseTracking(True)
            wdg.installEventFilter(self)

        # Give every control-bar button the exact same square size, then
        # replace its Unicode glyph with a hand-drawn, perfectly centred icon
        # (see _control_icon) so the symbols line up at identical size and
        # height. The volume sliders match the height too.
        m = self.MINIBTN
        all_icon_btns = (
            self.prev_btn, self.next_btn, self.pause_btn, self.back_btn,
            self.fwd_btn, self.ts_btn, self.rec_btn, self.opts_btn,
            self.stop_btn, self.fs_btn, self.mute_btn,
            self.fs_prev_btn, self.fs_next_btn, self.fs_pause_btn, self.fs_stop_btn,
            self.fs_back_btn, self.fs_fwd_btn,
            self.fs_ts_btn, self.fs_rec_btn, self.fs_opts_btn,
            self.fs_exit_btn, self.fs_mute_btn,
        )
        for b in all_icon_btns:
            b.setFixedSize(m, m)
        self.pop_btn.setFixedSize(m, m)
        self.cast_btn.setFixedSize(m, m)
        for s in (self.vol, self.fs_vol):
            s.setFixedHeight(m)

        # Map each symbol button to a drawn icon. The pause/mute icons are
        # swapped live in _sync_pause_label / toggle_mute.
        self._icon_names = {
            self.prev_btn: "prev", self.next_btn: "next",
            self.back_btn: "back10", self.fwd_btn: "forward30",
            self.fs_back_btn: "back10", self.fs_fwd_btn: "forward30",
            self.pause_btn: "pause", self.ts_btn: "rewind",
            self.rec_btn: "record", self.opts_btn: "more",
            self.stop_btn: "stop", self.fs_btn: "fullscreen",
            self.mute_btn: "volume",
            self.pop_btn: "popout", self.cast_btn: "cast",
            self.fs_prev_btn: "prev", self.fs_next_btn: "next",
            self.fs_pause_btn: "pause", self.fs_stop_btn: "stop", self.fs_ts_btn: "rewind",
            self.fs_rec_btn: "record", self.fs_opts_btn: "more",
            self.fs_exit_btn: "exit", self.fs_mute_btn: "volume",
        }
        for btn in (self.pause_btn, self.fs_pause_btn):
            btn.setFixedSize(40, 40)
        self._icon_color = P.get("text2", "#ECECF1")
        self.refresh_icons()

        self._pos_timer = QTimer(self)
        self._pos_timer.setInterval(500)
        self._pos_timer.timeout.connect(self._poll_position)

        self._fs_ui = False
        self.current_url: str | None = None
        self._muted = False
        self._stall_since = 0.0
        self._eof_seen = False
        try:
            vol = int(self._settings.value("volume", 100)) \
                if self._settings else 100
        except (TypeError, ValueError):
            vol = 100
        for s in (self.vol, self.fs_vol):
            s.blockSignals(True)
            s.setValue(vol)
            s.blockSignals(False)
        # The general level, and the sound output (media/sound_output.py).
        self._sound_init(vol)
        self._overlay_text = ""
        self.tv_pointer = self.tv_floor = None      # TV mode (player_overlays.tv_over)
        self._overlay_timer = QTimer(self)
        self._overlay_timer.setSingleShot(True)
        self._overlay_timer.setInterval(self.OVERLAY_HIDE_MS)
        self._overlay_timer.timeout.connect(self._hide_fs_ui)

        # Sleep timer: stop playback after a chosen number of minutes. A
        # second timer ticks once a second to count the badge down.
        self._sleep_timer = QTimer(self)
        self._sleep_timer.setSingleShot(True)
        self._sleep_timer.timeout.connect(self._on_sleep_elapsed)
        self._sleep_deadline = 0.0
        self._sleep_tick = QTimer(self)
        self._sleep_tick.setInterval(1000)
        self._sleep_tick.timeout.connect(self._update_sleep_badge)
        # The countdown pill fades like the controls, but is pinned on for the
        # final SLEEP_PIN_SECS as a "about to stop" warning.
        self._sleep_badge_timer = QTimer(self)
        self._sleep_badge_timer.setSingleShot(True)
        self._sleep_badge_timer.setInterval(2500)
        self._sleep_badge_timer.timeout.connect(self._maybe_hide_sleep_badge)

        # Black cover widget that sits over the mpv render surface when we
        # want the pane to be visibly black. Painted with a plain QPalette
        # background so it works even if GL cleaning is unreliable on the
        # user's compositor (Wayland's KDE/Hyprland stack sometimes still
        # shows the last mpv frame or tearing artefacts through paintGL's
        # glClear). setAutoFillBackground guarantees Qt fills it every paint.
        #
        # Parented to the PLAYER, not the video widget: a child widget on top
        # of the QOpenGLWidget forces Qt/macOS onto the render-to-texture
        # composition path instead of presenting the GL layer directly, and
        # THAT composited path is what goes stale (frozen frame) when the
        # player is reparented into the pop-out window. Keeping the GL widget
        # child-free lets it present directly and survive the reparent. The
        # overlay sits over the video as a sibling (like the centre button and
        # seek bar already do), positioned to the video's geometry.
        self._blackout = QWidget(self)
        self._blackout.setAutoFillBackground(True)
        pal = self._blackout.palette()
        pal.setColor(self._blackout.backgroundRole(), QColor(0, 0, 0))
        self._blackout.setPalette(pal)
        self._blackout.hide()
        self._blackout.installEventFilter(self)  # forward mouse to controls

        # Also a sibling of the video (see _blackout): "stats for nerds" was
        # THE reproducible pop-out freeze trigger - a translucent QLabel child
        # over the GL widget kept the composited path alive, so a reparent
        # froze the picture every time. As the player's child it no longer
        # touches the GL widget's child list.
        self._stats_overlay = _StatsLabel(self)
        # Lines the window adds under the stats (a box's signal), as
        # (name, value); kept up to date by it while stats_shown says so.
        self.stats_extra: list[tuple[str, str]] = []
        self._stats_overlay.toggled.connect(lambda: self._update_stats_text())
        self._stats_overlay.hide()
        self._stats_timer = QTimer(self)
        self._stats_timer.setInterval(1000)
        self._stats_timer.timeout.connect(self._update_stats_text)
        self._init_stream_info(P)
        # The loading indicator over the picture (media/loading_overlay.py):
        # a sibling of the video like the overlays above, never its child.
        self._init_loading()
        # Night mode: did a stream's sound start through its filter?
        self._ld_event.connect(self._night_on_event)
        self._ld_event.connect(self._movie_seek_event)
        # A ClearKey key that does not fit, told by the decoders.
        self._kw_init()
        # What mpv said while a stream that never played started.
        self._said_init()

        # Top-left "am I live?" badge: red LIVE at the live edge, a neutral
        # TIMESHIFT pill when watching the catch-up archive. A sibling of the
        # video (the player's child), NOT its child - see _blackout: any child
        # on top of the QOpenGLWidget forces the composited path that freezes
        # on a pop-out reparent. Anchored to the video's top-left corner.
        self.live_badge = QLabel("", self)
        self.live_badge.hide()
        # Beside it, the speed while it is not normal (media/speed.py).
        self._speed_init()
        # Before both, whose stream this is when it is another computer's
        # (media/origin_pill.py).
        self._origin_init()

        # Sleep-timer badge: a top-right pill counting down the time left until
        # playback stops, so an armed sleep timer is always visible. Like the
        # live badge it's the player's child (never a child of the GL surface),
        # anchored to the video's top-right corner.
        self.sleep_badge = QLabel("", self)
        self.sleep_badge.hide()

        # The channel number being typed (the window's number zapping), in
        # the picture's top-right corner like a television's. A sibling of
        # the video like the badges above; it only shows text.
        self.number_badge = QLabel("", self)
        self.number_badge.setObjectName("NumberEntry")
        # TV mode shows a track's own name here: words, never markup.
        self.number_badge.setTextFormat(Qt.TextFormat.PlainText)
        self.number_badge.hide()
        self._number_badge_timer = QTimer(self)
        self._number_badge_timer.setSingleShot(True)
        self._number_badge_timer.timeout.connect(self.number_badge.hide)

        # "Next episode" card, over the picture for the last stretch of an
        # episode, so the credits can be skipped with one click instead of
        # being sat through. Deliberately NOT automatic: where the credits
        # start varies per show, and cutting away from a scene nobody asked
        # to leave is worse than a button.
        #
        # A sibling of the video, like the other overlays (see _blackout):
        # a child of the GL widget is what froze the picture on reparent.
        self.nextup_btn = QPushButton("⏭  " + tr("tooltip_next_episode"),
                                      self, objectName="NextUp")
        self.nextup_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.nextup_btn.setStyleSheet(
            "QPushButton#NextUp { background: rgba(20,20,26,220);"
            " color: #FFFFFF; border: 1px solid rgba(255,255,255,60);"
            " border-radius: 8px; padding: 10px 16px; font-size: 13px;"
            " font-weight: 600; }"
            "QPushButton#NextUp:hover { background: rgba(40,40,50,235); }")
        self.nextup_btn.clicked.connect(self._on_nextup_clicked)
        self.nextup_btn.hide()
        self._next_available = False
        # "Skip intro" (and a recap, the credits) where they are marked, in
        # the card's look (media/skip_intro.py).
        self._skip_init()
        # What ◀ ▶ step through: "channel", or "episode" while one plays
        # (set_zap_kind) - and whether there is one before it.
        self._zap_kind = "channel"
        self._prev_available = False

        self._build_ts_timeline()
        self.ts_timeline.installEventFilter(self)
        # The bars that float on the picture name the time under the pointer
        # beside it, where the picture draws them (seek_slider.set_tip_host).
        for bar in (self.seek, self.fs_seek, self.local_buffer_seek, self.ts_slider, self.fs_vol):
            bar.set_tip_host(self._seek_tip_host)
        # A film's, an episode's or a programme's bar says how far in the
        # spot under the pointer is ("52:10") - it said nothing at all.
        for bar in (self.seek, self.fs_seek):
            bar.set_time_provider(lambda f, b=bar: self._bar_hover_time(b, f))
        # And the picture there, where the title's source gives one
        # (media/thumbs.py).
        self._thumbs_init()

        # App-level filter for bare Left/Right seeking of a seekable video, so
        # it works even in the docked mini-player where focus is on the list
        # (a QOpenGLWidget can't reliably drive it itself). Live/non-seekable
        # streams and text fields are left alone, so channel zapping and typing
        # still work. On macOS it also handles cursor-hide over the video.
        self._mac_input_filter = _MacInputFilter(self)

        self.retranslate_ui()
        self._relayout_controls()

    def retranslate_ui(self) -> None:
        """(Re)apply every control tooltip from the active language. Called
        once at construction and again live when the language changes."""
        self.pause_btn.setToolTip(tr("tooltip_pause_resume"))
        self.back_btn.setToolTip(tr("tooltip_back_10s"))
        self.fwd_btn.setToolTip(tr("tooltip_forward_30s"))
        self.mute_btn.setToolTip(tr("tooltip_mute_unmute"))
        self.vol.setToolTip(tr("tooltip_volume"))
        self.ts_btn.setToolTip(tr("tooltip_timeshift"))
        self.rec_btn.setToolTip(tr("tooltip_record"))
        self.opts_btn.setToolTip(tr("tooltip_audio_subs_aspect"))
        self.stop_btn.setToolTip(tr("tooltip_stop_playback"))
        self.pop_btn.setToolTip(
            tr("tooltip_popout_exit") if self._popout_mode
            else tr("tooltip_popout"))
        self.fs_btn.setToolTip(tr("tooltip_fullscreen"))
        self.fs_pause_btn.setToolTip(tr("tooltip_pause_resume"))
        self.fs_stop_btn.setToolTip(tr("tooltip_stop_playback"))
        self.fs_back_btn.setToolTip(tr("tooltip_back_10s"))
        self.fs_fwd_btn.setToolTip(tr("tooltip_forward_30s"))
        self.fs_mute_btn.setToolTip(tr("tooltip_mute_unmute"))
        self.fs_vol.setToolTip(tr("tooltip_volume"))
        self.fs_ts_btn.setToolTip(tr("tooltip_timeshift"))
        self.fs_rec_btn.setToolTip(tr("tooltip_record"))
        self.fs_opts_btn.setToolTip(tr("tooltip_audio_subs_aspect"))
        self.fs_exit_btn.setToolTip(tr("tooltip_exit_fullscreen") + " (Esc)")
        self._name_controls()
        self._label_live_button(force=True)
        self.local_buffer_seek.setToolTip(tr("tooltip_timeshift"))
        self._dvr_switch.retranslate()
        self._ts_switch.retranslate()
        self._ld_refresh()

    def _name_controls(self) -> None:
        """What a screen reader calls each control - the bar's and the full
        screen's are glyphs on screen, their words only in the tooltips,
        which stay their description (with the key). Play / Pause and
        Mute / Unmute follow the state (_name_pause, _apply_mute_icon)."""
        self._zap_words()
        for words, buttons in (
                ("tooltip_back_10s", (self.back_btn, self.fs_back_btn)),
                ("tooltip_forward_30s", (self.fwd_btn, self.fs_fwd_btn)),
                ("tooltip_volume", (self.vol, self.fs_vol)),
                ("tooltip_timeshift", (self.ts_btn, self.fs_ts_btn, self.local_buffer_seek,
                                        self.ts_slider)),
                ("tooltip_record", (self.rec_btn, self.fs_rec_btn)),
                ("tooltip_audio_subs_aspect", (self.opts_btn, self.fs_opts_btn)),
                ("tooltip_stop_playback", (self.stop_btn, self.fs_stop_btn)),
                ("tooltip_fullscreen", (self.fs_btn,)),
                ("tooltip_exit_fullscreen", (self.fs_exit_btn,)),
                ("tooltip_cast", (self.cast_btn,)),
                ("phone_page_seek", (self.seek, self.fs_seek))):
            for b in buttons:
                b.setAccessibleName(tr(words))
        self.pop_btn.setAccessibleName(
            tr("tooltip_popout_exit") if self._popout_mode else tr("tooltip_popout"))
        self.video.setAccessibleName(tr("opt_video"))
        self._name_pause()
        self._apply_mute_icon()

    def _bar_hover_time(self, bar, frac: float) -> str | None:
        """The time under the pointer on the player's own bar: how far into
        the film, episode or programme that spot is. Full screen on a live
        channel's rewind buffer: the buffer's own clock, as its row says.
        Nothing where the bar seeks nothing."""
        if bar is self.fs_seek and self._seek_mode == "live":
            fn = getattr(self.local_buffer_seek, "_time_for_frac", None)
            return fn(frac) if fn is not None else None
        if not getattr(self, "_seekable", False) or self._seek_mode in ("live", "timeline"):
            return None
        span = bar.maximum() - bar.minimum()
        if span <= 0:
            return None
        return _format_time(bar.minimum() + max(0.0, min(1.0, frac)) * span)

    def _seek_tip_host(self) -> QWidget | None:
        """Where a floating bar's hover tip lives: beside the picture, among
        the overlays it draws - the pop-out's mirror's while popped out."""
        surf = getattr(self, "_ov_surface", None) or self.video
        return surf.parentWidget() if surf is not None else None

    def _name_pause(self) -> None:
        words = tr("btn_play") if getattr(self, "_paused", False) else tr("btn_pause")
        for b in (self.pause_btn, self.fs_pause_btn, self.center_btn):
            b.setAccessibleName(words)

    # -- event filter (fullscreen overlay reveal on hover) --------------------

    def eventFilter(self, obj, event):
        if (self._fs_ui and event.type() in (QEvent.Type.Show, QEvent.Type.Hide,
                                             QEvent.Type.Move, QEvent.Type.Resize)
                and (obj is self.local_buffer_bar or obj is self.ts_timeline)):
            # A rewind row can appear after the info, change height or
            # disappear on its own timer. Only move the caption here.
            self._position_overlay_info()
        if (event.type() == QEvent.Type.Resize
                and obj is getattr(self, "_ov_surface", None)):
            # The video the floating bars sit on changed size while the
            # player did not: in the pop-out, the control bar coming back
            # shrinks it, and a bar placed against the taller video lay over
            # the control bar until it was next shown.
            self._place_floating_bars()
        if (event.type() == QEvent.Type.KeyPress
                and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
                and (obj is self.video or obj is getattr(self, "_mirror", None))):
            # Enter on the picture takes "Skip intro" while its pill is on
            # screen (media/skip_intro.py); faded, the pill comes back and
            # Enter goes on as before, as at any other time.
            if self.skip_offered():
                if not event.isAutoRepeat():
                    self.skip_take()
                return True
            if not event.isAutoRepeat():
                self.skip_reveal()
        if obj is not self.video and obj is getattr(self, "_mirror", None):
            return super().eventFilter(obj, event)
        if obj in getattr(self, "_local_buffer_controls", ()):
            if event.type() in (QEvent.Type.Enter, QEvent.Type.MouseMove,
                                 QEvent.Type.MouseButtonPress,
                                 QEvent.Type.MouseButtonRelease):
                self._reveal_local_buffer()
                if self._popout_autohide:
                    self._popout_bar_timer.start()
            return super().eventFilter(obj, event)
        if obj is self.video:
            pass            # its moves: _pointer_over_picture
        elif obj is self.bar and self._popout_autohide:
            # Keep the auto-hiding pop-out bar up while the pointer is on it,
            # so it never fades out from under a button you're reaching for.
            if event.type() in (event.Type.Enter, event.Type.MouseMove):
                self._popout_bar_timer.start()
        elif self._fs_ui and event.type() in (event.Type.Enter,
                                              event.Type.MouseMove):
            self._overlay_timer.start()
        return super().eventFilter(obj, event)

    # -- video mouse handlers (signals from _MpvGLWidget) ------------------

    def _on_video_dbl_click(self) -> None:
        # A double-click toggles fullscreen - cancel the pending single-click
        # pause it started, and swallow the trailing release so it doesn't
        # schedule a fresh one.
        self._click_timer.stop()
        self._ignore_next_release = True
        self.double_clicked.emit()

    def _video_single_click(self) -> None:
        """A confirmed single click on the video (no double-click followed):
        the controls come up - it pauses nothing. Pausing is the centre
        button's, the play/pause button's and the keys' (Space, K, the
        media keys): a click meant to bring the controls back, or to give
        the window focus, stopped the picture."""
        if self.current_url is None:
            return
        self._reveal_center()

    def _on_playback_error(self, msg: str) -> None:
        # Suppress the aborted-playback / "loading failed" mpv fires while a
        # user-initiated stop unwinds the current stream. Any error after
        # play() has cleared the flag is a real one and gets forwarded.
        if self._stopping:
            return
        # The person's own address that did not load: once more through
        # yt-dlp (ytdl_next) - the window hears of it only if that fails.
        if getattr(self, "_ytdl_retry", "") and self._ytdl_fallback():
            return
        # The window says what went wrong; nothing is loading any more.
        self._ld_clear()
        self.playback_error.emit(msg)

    def _on_video_press(self, event) -> None:
        # Remember where a left-press started so the release can tell a click
        # (toggle pause) from a drag (move the pop-out window) - in every mode.
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_pos = event.position().toPoint()
        if not self._popout_mode or self._fs_ui:
            # Docked or fullscreen: right-click opens the full context menu
            # (pause/stop, fullscreen toggle, audio/subtitle/aspect options,
            # send to multiview). No drag in these modes.
            if event.button() == Qt.MouseButton.RightButton:
                self.docked_context_menu.emit(event.globalPosition().toPoint())
            return
        if event.button() == Qt.MouseButton.RightButton:
            # Detached window: right-click opens its context menu.
            self.popout_context_menu.emit(event.globalPosition().toPoint())
            return
        if event.button() == Qt.MouseButton.LeftButton:
            # Drag the video to move the pop-out window - works with or without
            # a title bar. The move only starts once the pointer has actually
            # moved (see _on_video_move), so a plain click / double-click still
            # toggles fullscreen instead of dragging.
            self._popout_drag_from = event.position().toPoint()

    def _on_video_move(self, event) -> None:
        # What a move over the picture brings up is _pointer_over_picture's,
        # told by the app-wide filter (_MacInputFilter) whatever widget the
        # pointer is over; here only the pop-out's drag.
        drag_from = getattr(self, "_popout_drag_from", None)
        if (drag_from is not None
                and event.buttons() & Qt.MouseButton.LeftButton):
            if (event.position().toPoint() - drag_from).manhattanLength() > 6:
                self._popout_drag_from = None
                handle = self.window().windowHandle()
                if handle is not None:
                    handle.startSystemMove()

    def _on_video_release(self, event) -> None:
        self._popout_drag_from = None
        if event.button() != Qt.MouseButton.LeftButton:
            return
        press = getattr(self, "_press_pos", None)
        self._press_pos = None
        # Swallow the release that trails a double-click (it already toggled
        # fullscreen).
        if self._ignore_next_release:
            self._ignore_next_release = False
            return
        # A real click (pointer didn't travel) toggles pause - after a short
        # wait so a double-click can cancel it (that's fullscreen). A press that
        # moved the pointer (a pop-out drag, a scrub) is not a click.
        moved = (press is None
                 or (event.position().toPoint() - press).manhattanLength() > 6)
        if moved:
            return
        self._click_timer.start()

    def _mpv_seekable(self) -> bool:
        """Whether the underlying mpv stream can seek (has a real duration),
        independent of _seek_mode - a catch-up archive segment is seekable even
        in 'timeline' mode, so arrows can fine-seek inside it."""
        if self.local_buffer_window() is not None:
            return True
        if self._seek_mode == "program" and self._program_window > 1:
            return True             # by opening the archive at the new place
        m = self.video.mpv
        try:
            return bool(m is not None and m.duration and m.duration > 1)
        except Exception:
            return False

    def arrow_scrub(self, back: bool, step: bool = False) -> bool:
        """Single arrow action. A bare arrow fine-seeks by SEEK_BACK/SEEK_FWD
        (within a movie, a catch-up segment, or the live buffer); Shift+arrow
        (*step*) jumps the live timeline TIMELINE_STEP_MIN into the archive.
        Returns True when it consumed the key."""
        if self.current_url is None:
            return False
        # Mode, not bar visibility - the timeline auto-hides but stays steppable.
        timeline = self._seek_mode == "timeline"
        if step and timeline:
            # Shift+arrow: explicit timeline step into the archive.
            self._timeline_step(-self.TIMELINE_STEP_MIN if back
                                else self.TIMELINE_STEP_MIN)
            return True
        if self._mpv_seekable():
            # Bare arrow (or Shift on a non-timeline stream): fine-seek within a
            # movie, a catch-up segment, or a seekable live buffer.
            step = self.seek_step()
            self._relative_seek(-step if back else step)
            return True
        if timeline:
            # Timeshift live edge mpv won't fine-seek: swallow the bare arrow so
            # it doesn't swap the channel, but don't do a jarring multi-minute
            # jump - Shift+arrow steps into the archive when you want that.
            return True
        return False

    def seek_step(self) -> int:
        """Settings > Playback's seek step in seconds (#64): one of
        SEEK_STEPS, SEEK_STEP_DEFAULT for anything else."""
        s = self._settings
        try:
            n = int(str(s.value("seek_step", self.SEEK_STEP_DEFAULT)
                        if s is not None else self.SEEK_STEP_DEFAULT))
        except (TypeError, ValueError):
            return self.SEEK_STEP_DEFAULT
        return n if n in self.SEEK_STEPS else self.SEEK_STEP_DEFAULT

    def wheel_can_seek(self) -> bool:
        """Whether the wheel over the picture seeks what plays: a film, an
        episode, a programme from the archive, a live channel in its rewind
        buffer - never a live channel without one (#64)."""
        if self.current_url is None:
            return False
        return self._mpv_seekable() or self.local_buffer_window() is not None

    def wheel_seek(self, notches: int) -> bool:
        """*notches* of the mouse wheel over the picture (#64): that many
        seek steps, forward for the wheel turned up - as mpv's own wheel
        does. True when it sought."""
        if not notches or not self.wheel_can_seek():
            return False
        self._relative_seek(notches * self.seek_step())
        self._pointer_over_picture()        # the bar shows where it went
        return True

    def _mac_hide_cursor(self) -> None:
        """Full screen on macOS: hidden with the controls, while it is over
        the picture, the one way that reaches the picture's native view
        (platform_macos.set_cursor_hidden)."""
        self._mac_input_filter._maybe_hide_cursor()

    def _mac_show_cursor(self) -> None:
        """Un-hide the macOS override cursor (safety for when playback ends
        while it was hidden and no mouse move follows). No-op off macOS."""
        if sys.platform == "darwin":
            from ..core.platform_macos import set_cursor_hidden
            set_cursor_hidden(False)

    def _on_seek_key_press(self, event) -> None:
        # Up/Down = volume, and it works on live too (no seeking needed).
        # Auto-repeat is fine here - holding the key ramps the volume.
        if event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            self._nudge_volume(5 if event.key() == Qt.Key.Key_Up else -5)
            return
        if not self._mpv_seekable():
            return
        step = self.seek_step()
        if event.key() == Qt.Key.Key_Left:
            step = -step
        if event.isAutoRepeat():
            return  # the hold timer drives the continuous seek
        self._relative_seek(step)
        self._seek_hold_dir = step
        self._seek_hold_timer.start()

    def _on_seek_key_release(self, event) -> None:
        if not event.isAutoRepeat():
            self._seek_hold_timer.stop()

    def _nudge_volume(self, delta: int) -> None:
        """Bump the volume by *delta* (the slider's valueChanged applies it to
        mpv and unmutes if needed)."""
        self.vol.setValue(max(0, min(100, self.vol.value() + delta)))

    def _on_mpv_eof(self) -> None:
        """mpv says the file ended normally. Raise finished() once, sharing
        the guard with the eof-reached poll so whichever notices first wins
        and the other is a no-op."""
        try:
            if self._stopping or self.current_url is None:
                return      # a user-initiated stop is not an end of file
            if self._eof_seen:
                return
            if self._gl_eof_ignored():
                return      # mpv goes on to the next song by itself (gapless)
            if self._dvr is not None and self._dvr_on_eof():
                return      # the app's own buffer goes on from the store
            self._eof_seen = True
            log.info("eof event: %s", url_for_log(self.current_url))
            self._tell_end()
        except RuntimeError:
            # This arrives from mpv's event thread via a queued connection,
            # so it can land after the player's C++ object is gone (quit
            # while a file happens to end). Nothing left to tell.
            pass

    def _tell_end(self) -> None:
        """What played ended: finished() - or, a film or an episode from the
        network that broke off far from its end, dropped(): its connection
        went, and mpv says the same of both."""
        at = self._broke_off()
        if at is None:
            self.finished.emit()
            return
        log.info("eof: at %.0f s of %.0f s - its stream broke off", at, self.playback_duration())
        self._at_drop = True
        self.dropped.emit(at)

    def _broke_off(self) -> float | None:
        """Where a title's stream broke off, None for its end - and for
        whatever has no end to compare with."""
        args = getattr(self, "_play_args", None)
        key = (args[3].get("buffer_key") or "") if args else ""
        if (not str(key).startswith(("movie:", "episode:", "vod:")) or self._loop_this
                or getattr(self, "_joined_movie", False)
                or not str(self.current_url or "").lower().startswith(("http://", "https://"))):
            return None
        whole, at = self.playback_duration(), self.playback_position()
        # A header says a little more than there is: 30 s or 5 % is its end.
        if whole <= 0 or at <= 0 or whole - at <= max(30.0, 0.05 * whole):
            return None
        return at

    def at_drop(self) -> bool:
        """The picture stands where a title's stream broke off."""
        return bool(self._at_drop and self._eof_seen)

    def _wire_video(self, w) -> None:
        """Connect a video widget's signals/filters to the player."""
        w.installEventFilter(self)
        w.setMouseTracking(True)
        w.setAccessibleName(tr("opt_video"))
        fallback = getattr(w, "fallback", None)
        if fallback is not None:
            fallback.connect(self._video_fallback)
        w.playback_error.connect(self._on_playback_error)
        w.eof_event.connect(self._on_mpv_eof)
        w.video_dbl_click.connect(self._on_video_dbl_click)
        w.video_mouse_press.connect(self._on_video_press)
        w.video_mouse_move.connect(self._on_video_move)
        w.video_mouse_release.connect(self._on_video_release)
        w.video_key_press.connect(self._on_seek_key_press)
        w.video_key_release.connect(self._on_seek_key_release)

    def _video_fallback(self, reason: str) -> None:
        """The picture's own thread could not draw (media/video_thread.py):
        the window-thread surface takes its place, and a stream that was
        starting starts again on it."""
        old = self.video
        if getattr(old, "threaded", False) is not True:
            return
        if self._mirror is not None:
            self.popout_requested.emit()     # back to docked first
        again = self._play_args if self.current_url is not None else None
        self._speed_key = None          # a core of its own: normal speed again
        self.video = swap_for_fallback(old, self._wire_video)
        self._video_swapped = True
        self._ov_surface = self.video
        self._lock_video_box()
        for ov in (self.ts_timeline, self._stats_overlay, self.nextup_btn,
                   self.skip_btn, self.local_buffer_bar, self.stream_info_badge, self._ld_overlay,
                   self.live_badge, self.speed_badge, self.sleep_badge, self.number_badge,
                   self.origin_btn, self.origin_wait, self._blackout):
            if ov is not None and ov.parentWidget() is self:
                ov.raise_()
        log.warning("video: the window's thread draws the picture from now on (%s)", reason)
        if again is not None:
            url, title, start, kw = again
            web_file = self._web_file

            def again_here() -> None:
                if self.current_url != url or self._play_args is not again or self._stopping:
                    return
                # A web page's sound and headers go with it again (one-shot).
                self._web_armed = web_file
                self.play(url, title, start, **kw)
            QTimer.singleShot(0, again_here)

    def _lock_video_box(self) -> None:
        # The video surface always fills whatever the *player* is given;
        # only its minimum differs. What varies is who sizes the player.
        self.video.setMinimumHeight(190 if self._fs_ui else 0)
        self.video.setMaximumHeight(16777215)
        if self._fs_ui or self._popout_mode:
            # Fullscreen and the detached pop-out window both let the host
            # window drive the size, so release every constraint on the player
            # and let its layout stretch to fill the available space. (Forcing
            # a docked floor in a free-resizing window is what used to wedge
            # black bars after a fullscreen round trip.)
            self.setMinimumHeight(0)
            self.setMaximumHeight(16777215)
        else:
            # Docked mini player: pin the *player itself* to one constant
            # height and let the video fill it through the normal layout.
            #
            # The old code sized the video from self.height() instead. That
            # is a feedback loop - a fixed-height video inflates the
            # player's own height, so self.height() reads back the value we
            # just wrote. A wrong height computed during the fullscreen ->
            # normal transition (when self.height() still reported the
            # fullscreen size) therefore reinforced itself on every later
            # resize and showed as unclearable letterbox bars until the app
            # was restarted. A constant player height has no such feedback,
            # so the bars can't get stuck.
            # Count the bar only while it actually lives IN this player: in
            # the mirror pop-out the bar is reparented into the pop-out
            # window, and still reserving its height here left a dead strip
            # under the docked placeholder (the "broken control panel" in the
            # main window while popped out).
            bar_here = self.bar.isVisible() and self.bar.parent() is self
            bar_h = self.bar.sizeHint().height() if bar_here else 0
            spacing = self.layout().spacing() if bar_h else 0
            box_h = getattr(self, "_docked_video_height", self.VIDEO_BOX_HEIGHT)
            if hasattr(self, "_docked_video_height"):
                self.setMinimumHeight(120 + bar_h + spacing)
                self.setMaximumHeight(box_h + bar_h + spacing)
            else:
                self.setFixedHeight(box_h + bar_h + spacing)

    def sizeHint(self) -> QSize:
        size = super().sizeHint()
        if (hasattr(self, "_docked_video_height")
                and not self._fs_ui and not self._popout_mode):
            bar_here = self.bar.isVisible() and self.bar.parent() is self
            bar_h = self.bar.sizeHint().height() if bar_here else 0
            spacing = self.layout().spacing() if bar_h else 0
            size.setHeight(self._docked_video_height + bar_h + spacing)
        return size

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._lock_video_box()
        self._relayout_controls()
        if self._blackout.isVisible():
            self._blackout.setGeometry(self.video.geometry())
        self._np_place()
        if self._dock_ph is not None and not self._dock_ph.isHidden():
            self._dock_ph.setGeometry(self.rect())   # see _show_dock_placeholder
            self._dock_ph.raise_()
        if self._stats_overlay.isVisible():
            self._stats_resized()
        # The origin's pill first: the two beside it are placed against it.
        if not self.origin_btn.isHidden() or not self.origin_wait.isHidden():
            self._origin_sync()
        if self.live_badge.isVisible():
            self._place_live_badge()
        if self.speed_badge.isVisible():
            self._place_speed_badge()
        if self.sleep_badge.isVisible():
            self._place_sleep_badge()
        if self.number_badge.isVisible():
            self._place_number_badge()
        if self.center_btn.isVisible():
            self._position_center_btn()
        if self.overlay.isVisible() or self.fs_controls.isVisible():
            self._place_overlay()
        self._place_floating_bars()

    def _place_floating_bars(self) -> None:
        """Re-place the bars that float over the bottom of the video - the
        seek bar, the timeshift timeline and the DVR row - that are showing.
        The timeline first: the DVR row goes above it when both show."""
        if self.stream_info_badge.isVisible():
            self._place_stream_info()
        # Not isVisible(): the loading indicator is shown before the pop-out
        # window is, and the picture's resize there (the mirror laid out, or
        # on Windows the player moved in) comes before the indicator is
        # visible - it stayed where the picture had been.
        if self._ld_overlay is not None and not self._ld_overlay.isHidden():
            self._place_loading()
        self.sync_account_notice()
        if self.ts_timeline.isVisible():
            self._place_ts_timeline()
        if self.local_buffer_bar.isVisible():
            self._place_local_buffer()
        self._np_place()

    def _relayout_controls(self) -> None:
        host = self.bar.parentWidget()
        width = host.width() if host is not None else self.width()
        transport.arrange(self, width)

    # -- playback defaults -----------------------------------------------------

    # -- hardware decoding -----------------------------------------------------

    def _hwdec_base(self) -> str:
        """The decode mode to use (env > setting > software default).

        Default is 'no' (software), like standalone mpv: modern CPUs decode
        even 4K 10-bit HEVC/HDR fine, and it sidesteps the driver hazards of the
        libmpv OpenGL render API entirely. Users opt into hardware decoding from
        Settings > Playback (or the DOPEIPTV_HWDEC env override)."""
        return (os.environ.get("DOPEIPTV_HWDEC")
                or (str(self._settings.value("hwdec_mode", "") or "")
                    if self._settings else "")
                or "no")

    def apply_default_options(self, load: bool = False,
                              live: bool = True) -> None:
        """Apply persistent playback defaults from Settings to the mpv core.
        *load*: a stream is about to open (play()), and which subtitle track
        it opens with is decided too - *live* says whether it is a channel.
        Otherwise (a Settings save) the track playing is left as it is."""
        m = self.video.mpv
        if m is None or self._settings is None:
            return
        s = self._settings

        def set_opt(prop, value):
            try:
                m[prop] = value
            except Exception:
                pass

        # Nerd: the settings of its own the channel playing has win over
        # these ({} - none, anything but a channel, Nerd off - changes no
        # value). Every start sets them all again, so a channel's own are
        # never left behind for the next stream.
        own = getattr(self, "_chan_own", None) or {}
        set_opt("alang", channel_prefs.audio_langs(own, s.value("audio_lang", "") or ""))
        sub_mode = s.value("sub_mode", "auto")
        if load:
            # Subtitles for films and series alone, if so chosen: a live
            # channel opens without them - its DVB or teletext subtitles
            # can still be turned on in the player.
            self._sub_defaults("off" if live and not live_subtitles(s) else sub_mode,
                               live, set_opt)
            if channel_prefs.own_subtitles(own):
                self._own_subtitles(own, live, set_opt)
            self._ttx_before_load(set_opt)
        elif channel_prefs.own_subtitles(own):
            pass            # the channel's own choice stays while it plays
        elif sub_mode == "off":
            # Hidden, not deselected: choosing a track mid-stream is what
            # freezes a film (see _sub_defaults).
            from . import second_subtitles
            second_subtitles.clear(self)
            set_opt("sub-visibility", False)
        else:
            _set_forced_only(m, sub_mode == "forced")
        _sub_look(s, set_opt)
        aspect = channel_prefs.aspect_mode(own, s.value("aspect_mode", "auto"))
        for prop, value in channel_prefs.aspect_props(aspect):
            set_opt(prop, value)

        # Video filters. These are plain mpv properties, applied live on the
        # running core.
        #  - deinterlace: Off by default; Automatic deinterlaces only the
        #    frames flagged interlaced (1080i/576i live TV), Always every
        #    one (core/deinterlace.py); a channel's own Nerd setting wins.
        #  - sharpen: unsharp mask strength (0 = off).
        #  - tone-mapping: HDR->SDR curve; harmless on SDR content.
        self._apply_deinterlace(m, channel_prefs.deinterlace(
            own, deinterlace.mode(s.value(deinterlace.KEY))))
        try:
            sharpen = float(s.value("video_sharpen", 0.0) or 0.0)
        except (TypeError, ValueError):
            sharpen = 0.0
        set_opt("sharpen", max(0.0, min(sharpen, 3.0)))
        set_opt("tone-mapping", s.value("video_tonemapping", "auto") or "auto")
        # The network buffer is deliberately NOT touched here.
        #
        # 1.2.2 started pushing cache-secs (and a scaled demuxer-max-bytes)
        # onto the stream already playing, so a changed setting took effect at
        # once. It read as harmless - "just a readahead target, no decoder
        # reinit" - and it was wrong. cache-secs is a FLOOR, not a ceiling:
        # mpv's docs say it overrides demuxer-readahead-secs when larger, i.e.
        # "prefetch at least this much". Nothing bounded the readahead, so the
        # demuxer pulled as hard as the server would serve. A debug log with
        # the buffer set to 10 s showed the cache 52 s deep and still climbing,
        # on an account with a single connection - and live streams started
        # dropping constantly.
        #
        # The buffer is applied where it always was: once per stream, in
        # play(). Changing it in Settings takes effect on the next stream.
        # That is the behaviour that was stable for months, and playback
        # stability outranks the convenience of a live-applied setting.

    def _apply_deinterlace(self, m, choice: str) -> None:
        """mpv's ``deinterlace`` for *choice* (core/deinterlace.py). Whether
        this core takes "auto" is found out once per core - a libmpv older
        than the one that added it refuses it, and then gets "no" (said in
        the log once, never on screen; never a play that fails for it)."""
        self._deint_choice = choice
        self._deint_ear(m, choice != deinterlace.OFF)
        takes = self._deint_takes(m)
        if choice == deinterlace.AUTO and takes is None:
            try:
                m["deinterlace"] = "auto"
                self._deint_core = (_weak(m), True)
                return
            except Exception as e:
                self._deint_core = (_weak(m), False)
                takes = False
                log.info("deinterlace: this player does not take automatic deinterlacing - "
                         "off unless Always is chosen (%s)", type(e).__name__)
        try:
            m["deinterlace"] = deinterlace.mpv_value(choice, takes is not False)
        except Exception as e:
            log.debug("deinterlace not set: %s", e)

    def _deint_takes(self, m) -> bool | None:
        """Whether core *m* takes "auto" - None while not found out."""
        ref, takes = self._deint_core
        return takes if ref is not None and ref() is m else None

    def _deint_hears(self, m) -> bool:
        ref = getattr(self, "_deint_heard", None)
        return ref is not None and ref() is m

    #: The deinterlacing filter's messages said in the log, at most, a core.
    DEINT_SAID_MAX = 5

    def _deint_ear(self, m, on: bool) -> None:
        """While a stream is deinterlaced at all, the core's errors are heard
        and the filter's - bwdif, VA-API's vavpp with zero-copy decoding -
        said in the log, so a failure has its reason there; the filter's
        trouble never stops what plays (mpv plays on without it). Off: the
        core is quiet again, unless a ClearKey stream (media/key_watch.py)
        or a start (media/start_said.py) is being listened to."""
        self._deint_loud = on
        if on and not self._deint_hears(m):
            me = weakref.ref(self)

            def heard(event) -> None:               # mpv's event thread
                player = me()
                if player is None or not getattr(player, "_deint_loud", False):
                    return
                try:
                    data = event.data
                    level, prefix = str(data.level), str(data.prefix)
                    text = str(data.text).strip()[:200]
                except Exception:
                    return
                if level not in ("error", "fatal", "warn") or \
                        not deinterlace.about_filter(prefix, text):
                    return
                if player._deint_said >= player.DEINT_SAID_MAX:
                    return
                player._deint_said += 1
                log.warning("deinterlace: the player's %s says (%s): %s - the picture plays on",
                            prefix, level, text)
            try:
                m.event_callback("log-message")(heard)
                self._deint_heard = _weak(m)
                self._deint_said = 0
            except Exception as e:
                log.debug("deinterlace: the core's errors not listened to: %s", e)
        try:
            # One level for every ear of the core (media/start_said.py):
            # "error" while on, unless a start listened to asks for more.
            if on or self._deint_hears(m):
                m.set_loglevel(core_level(self))
        except Exception as e:
            log.debug("deinterlace: the core's log level not set: %s", e)

    def deint_words(self) -> str:
        """The deinterlacing in force, for the stats."""
        m = self.video.mpv
        active = None
        try:
            active = m.deinterlace_active if m is not None else None
        except Exception:
            active = None
        takes = self._deint_takes(m)
        return deinterlace.words(self._deint_choice, active, takes is not False)

    def playback_position(self) -> float:
        m = self.video.mpv
        try:
            return float(m.playback_time or 0.0)
        except Exception:
            return 0.0

    def position_or_start(self) -> float:
        """Where what plays is, for those who follow it from elsewhere (the
        home server's paired devices, ui/mw_server.py): mpv's time once the
        stream has played, before that the start it was asked for - mpv
        says 0 while it opens a film at its resume point, and a device that
        joined then read the film from its beginning, which the server never
        fetched."""
        if getattr(self, "_frame_told", True):
            return self.playback_position()
        return float(getattr(self, "_asked_start", 0.0) or 0.0)

    def playback_duration(self) -> float:
        m = self.video.mpv
        try:
            return float(m.duration or 0.0)
        except Exception:
            return 0.0

    # -- web pages through yt-dlp (YouTube, Twitch: ui/mw_webstreams.py) ------

    def _core(self):
        """The mpv core, made now if the surface has not made it yet (as
        play() does)."""
        if self.video.mpv is None:
            self.video.show()
            QApplication.instance().processEvents()
        return self.video.mpv

    def has_ytdl_hook(self) -> bool:
        """Whether this libmpv runs yt-dlp by itself for a web page - its
        ytdl hook, a Lua script: a build without Lua (the Flatpak's) has
        none, and the window then asks yt-dlp itself (core/ytdlp.resolve)."""
        if getattr(self, "_ytdl_hook", False):
            return True
        m = self._core()
        if m is None:
            return False
        try:
            m.command("script-message-to", "ytdl_hook", "dopeiptv-probe")
        except Exception:
            return False
        self._ytdl_hook = True
        return True

    def set_ytdl_path(self, path: str) -> None:
        """The yt-dlp the hook runs (the app's own copy, or the system's).
        mpv looks for it again when this changes, so a copy downloaded
        while the app runs is used by the next page opened."""
        m = self.video.mpv
        if m is None or not path or getattr(self, "_ytdl_path", None) == path:
            return
        try:
            m.command("change-list", "script-opts", "append",
                      f"ytdl_hook-ytdl_path={path}")
            self._ytdl_path = path
        except Exception as e:
            log.debug("ytdl_path not set: %s", e)

    def icy_title(self) -> str:
        """What an internet radio station says is on now (its ICY title),
        or ""."""
        m = self.video.mpv
        if m is None:
            return ""
        try:
            # A property, not an option: m["..."] reads options/<name>.
            meta = m.metadata or {}
        except Exception:
            return ""
        if not isinstance(meta, dict):
            return ""
        title = meta.get("icy-title") or meta.get("title") or ""
        return " ".join(str(title).split())[:200]

    def ytdl_next(self) -> None:
        """Arm the next play() as the person's own address (an address
        opened by hand): should that stream not load, it is tried once more
        as a web page through yt-dlp - mpv's ytdl hook (ytdl://<address>),
        or where the player has none the window's own way (``ytdl_ask``,
        mw_webstreams._web_try_address) - never a source's. One-shot,
        consumed by play()."""
        self._ytdl_armed = True

    def _ytdl_fallback(self) -> bool:
        """The armed address did not load (_on_playback_error): tried once
        more through yt-dlp, as a web page plays. Whether it was."""
        url, self._ytdl_retry = getattr(self, "_ytdl_retry", ""), ""
        m = self.video.mpv
        if not url or m is None or getattr(self, "_ao_loaded", False):
            return False
        try:
            from ..core import offline, ytdlp
            if offline.refusal(url):
                return False
            if not self.has_ytdl_hook():
                # No hook in this player: the window asks yt-dlp itself.
                ask = getattr(self, "ytdl_ask", None)
                return bool(callable(ask) and ask(url))
            page = ytdlp.mpv_address(url)
            _expect(m, page, True, True)
            try:
                self._arm_stream_info(m, page)
                self._ao_arm(m, page)
            except Exception as e:
                log.debug("play: the page's watches not armed: %s", e)
            begin_load(self.video)
            self._own_file_options = load_with_options(m, page, WEB_FILE_OPTIONS)
        except Exception as e:
            log.debug("play: not tried through yt-dlp: %s", e)
            return False
        log.info("play: an address opened by hand did not load - tried once more through yt-dlp")
        return True

    def loop_next(self) -> None:
        """Arm the next play() as a file played over and over - a channel
        that is a film on a loop (the demo's, providers/demo.py): no rewind
        buffer, mpv's loop-file for that file alone, so it starts again at
        its end with no reconnect. Consumed by play(), whatever it opens."""
        self._loop_armed = True

    def play(self, url: str, title: str, start: float = 0.0,
             *, local_buffer: bool = False,
             buffer_key: str | None = None, web: bool = False,
             own_buffer: bool = True, outside: bool = False,
             clock_start: bool = False) -> bool:
        # local_buffer: a live channel, which gets the rewind buffer unless
        # Settings turned it off. own_buffer False: never dopeIPTV's own
        # (an address opened by hand, which need not be a stream at all) -
        # mpv opens it, with mpv's own rewind. outside: an address from
        # outside the source's lists, not on its server - none of its Nerd
        # headers, user agent, proxy or route (core/nerd.same_server).
        # An address that is no stream, whoever asks for it - a filter graph
        # or an edit list in the address itself (core/stream_address.py) -
        # is never handed to mpv. A source's addresses are looked at where
        # they are handed out; this is the last look.
        why = stream_address.refusal(url, remote=False)
        if why:
            log.warning("play: an address that is no stream (%s) is not opened", why)
            return False
        # The core, started now if it was not - before anything of this
        # stream is touched: starting it lets the event loop run, and a play
        # that arrived there (a second key press, a remote's command) ran
        # whole inside this one, which then went on with a rewind buffer the
        # other had left. Whatever came meanwhile is the newer: this one
        # gives way to it, nothing of it set or opened.
        self._play_seq = seq = getattr(self, "_play_seq", 0) + 1
        self.gave_way = False
        self._core_start()
        if self._play_seq != seq:
            self.gave_way = True
            log.info("play: another play began while the core started - this one gives way")
            return True
        # A web page yt-dlp resolved (set_web_file, one-shot, taken whatever
        # this opens): its sound's own address, for a web page alone, looked
        # at as the picture's is - neither is opened when it is no stream.
        web_file, self._web_armed = self._web_armed, None
        self._web_file = web_file if web else None
        sound = self._web_file[0] if self._web_file else ""
        why = stream_address.refusal(sound, remote=False) if sound else ""
        if why:
            log.warning("play: a web page's sound that is no stream (%s): neither opened", why)
            self._web_file = None
            return False
        if web:
            # Its addresses' hosts alone in every log line from now on (the
            # end of file, a certificate refused): core/log.web_site.
            note_web(url, sound)
        # Why this play() did not open its stream on purpose, in the
        # person's words: the window says it on the video, and never hands
        # such a stream to another player (main_window._start_playback,
        # which empties it before each play()).
        self.refusal = ""
        self._at_drop = False
        # A file played over and over (loop_next, one-shot): never through
        # the rewind buffer - mpv loops the file itself.
        self._loop_this, self._loop_armed = self._loop_armed, False
        if self._loop_this:
            local_buffer = False
        # The person's own address, tried through yt-dlp should it not load
        # (ytdl_next, one-shot): only an http(s) address, never a web page
        # already on its way there.
        armed, self._ytdl_armed = getattr(self, "_ytdl_armed", False), False
        self._ytdl_retry = (url if armed and not web
                            and url.lower().startswith(("http://", "https://")) else "")
        # What a fallback of the video surface plays again (_video_fallback).
        self._play_args = (url, title, start, {"local_buffer": local_buffer,
                                               "buffer_key": buffer_key, "web": web,
                                               "own_buffer": own_buffer,
                                               "outside": outside})
        # The song of one's own music mpv moved on to by itself (the queue's
        # next, media/gapless.py) plays already: nothing is loaded again.
        # Anything else lets a next song go - the load below replaces it.
        if self._gl_take(url):
            return True
        # Its steps, in the order mpv must hear them (tests/test_play_ops.py
        # holds every word): this stream's state, where it is read from, a
        # fresh start, the core, its base options, normal speed, the app's
        # defaults and night mode, Nerd's and the way out, the tracks kept,
        # the sound, then the load.
        live = local_buffer
        self._play_outside = outside
        self._play_web = web
        chan, loading_art, local_buffer = self._play_arm(url, buffer_key, local_buffer)
        try:
            source = self._play_source(url, buffer_key, live, local_buffer, web, own_buffer)
        except LiveHookRefused as e:
            # The home server's channel was the one way to it and could not
            # be played: said on the video, the stream before stopped - and
            # never the provider's address in its place (a second
            # connection beside the server's).
            log.warning("play: the home server's channel not played here (%s)", e)
            self.refusal = getattr(e, "words", "") or tr("hsw_not_played")
            try:
                if self.video.mpv is not None:
                    self.video.mpv.command("stop")
            except Exception as stop_err:
                log.debug("play: the stream before not stopped: %s", stop_err)
            self._play_failed()
            return False
        try:
            self._play_fresh(title)
            m = self._play_core()
            if source and self._dvr is not None:
                self._dvr_named(self._dvr, source)      # to a core made just now too
            self._play_base_options(m, title, local_buffer)
            # Normal speed again - but for the same title opened again (a
            # reconnect, a programme's archive sought): media/speed.py.
            self._speed_fresh(m, buffer_key)
            # No A-B loop of the last stream's (written only after one).
            self._ab_fresh(m)
            self.apply_default_options(load=True, live=live)
            # Night mode: on a core that has not had it yet (nothing at all
            # is written while it is off and always was).
            self._sync_night()
            self._play_nerd(m, url, source, chan, buffer_key, live, web, outside)
            self._play_tracks(m, live)
            self._play_sound(m)
            self._play_load(m, url, title, start, source, web, loading_art,
                            live=live, clock_start=clock_start, buffer_key=buffer_key)
            return True
        except CertificateUnchecked as e:
            # The stream's certificate is to be checked and this core will
            # not: not opened, and the stream before it ends too - never a
            # stream played unchecked in its place.
            log.warning("play: %s - its certificate cannot be checked here, not opened (%s)",
                        url_for_log(url), e)
            self.refusal = tr("player_tls_unverifiable")
            try:
                if self.video.mpv is not None:
                    self.video.mpv.command("stop")
            except Exception as stop_err:
                log.debug("play: the stream before not stopped: %s", stop_err)
            self._play_failed()
            return False
        except Exception as e:
            log.error("Embedded playback failed: %s: %s", type(e).__name__, e)
            # The home server's channel as its one way and a core that could
            # not start: the window's external player takes it as it takes
            # any other, its session ended there and the external play told
            # as a direct hold - asked first where the account may be full
            # (ui/main_window._play_open, mw_home_watch._hsw_core_failed).
            self._play_failed()
            return False

    def _play_failed(self) -> None:
        """Not opened: nothing of it kept, its rewind buffer let go."""
        from . import second_subtitles
        second_subtitles.reset(self)
        self.current_url = None
        self._reset_stream_info()
        self._ao_reset()
        self._ld_clear()
        self._end_dvr()

    def _play_arm(self, url: str, buffer_key: str | None,
                  local_buffer: bool) -> tuple:
        """This stream's own state: Nerd's channel and its settings, the
        loading indicator's picture, the stream information and teletext
        reset. Returns (the channel, the picture, whether the app's rewind
        buffer is on for it)."""
        live = local_buffer
        # Nerd: the channel this is (set_channel, one-shot) and the settings
        # of its own it plays with - none for anything else.
        chan, self._chan_armed = self._chan_armed, None
        # The loading indicator's logo or poster, for this stream alone.
        loading_art = self._ld_take_armed()
        self._reset_stream_info()
        self._chan_key = chan
        from . import second_subtitles
        second_subtitles.reset(self)
        self._ttx_reset(live)
        self._chan_own = self._channel_own(chan, buffer_key or url)
        # A DASH stream, which the rewind buffer cannot read, and an
        # encrypted one play without it (core/stream_extras.py).
        local_buffer = (local_buffer and self._live_rewind_minutes() > 0
                        and not stream_extras.skips_buffer(url))
        return chan, loading_art, local_buffer

    def _play_source(self, url: str, buffer_key: str | None, live: bool,
                     local_buffer: bool, web: bool, own_buffer: bool) -> str | None:
        """Where mpv reads it from: server mode's session of this channel,
        else the app's own rewind buffer, else (None) the address itself;
        the rewind row made ready for it."""
        # A session of the app's own buffer ends here: its provider
        # connection goes before the next stream opens one. Then, where
        # Settings asks for it, a live channel gets one: mpv plays its local
        # server, and the session reads the provider.
        self._end_dvr()
        # Server mode streams this channel to other devices already: its
        # connection is shared, not opened twice (and for anything else
        # the server lets go of what the player needs first).
        source = None
        self._hook_one_way = False
        self._dvr_hls_hint = False
        hook = self.live_hook if not web else None
        if hook is not None:
            try:
                shared = hook(url, buffer_key if live else None)
                if isinstance(shared, str):
                    # The home server's channel (ui/mw_home_watch.py): its
                    # buffer adopted already, or its relay - the one way.
                    source = shared
                    self._hook_one_way = True
                elif live and shared is not None:
                    source = self._dvr_adopt(shared)
            except LiveHookRefused:
                raise
            except Exception as e:
                log.debug("server mode's hook: %s", e)
        # A DVB tuner's channel only the buffer reads (core/dvb_tuner.py):
        # one that cannot be tuned now is said, nothing opened for it.
        from ..core import dvb_tuner
        tuner = source is None and dvb_tuner.is_tuner(url)
        why = dvb_tuner.refusal(url) if tuner and live else ""
        if why:
            raise TunerRefused(why)
        # buffer_key: the channel, whatever its address - a portal hands
        # out a new one each time - so its history is found again.
        leaving = self._file_leaving() if source is None and live and own_buffer else None
        if source is None and local_buffer and own_buffer:
            source = self._dvr_start(url, buffer_key)
        elif source is None and live and (own_buffer and self.server_shares(url) or tuner):
            # Rewind off, server mode on: the channel goes through the
            # server's buffer all the same - a device asking for it joins
            # this connection - with no rewind row (local_buffer stays off).
            source = self._dvr_start(url, buffer_key)
        if leaving is not None and source is None:
            leaving()               # mpv opens it itself, the one before closed
        if tuner and source is None:
            raise TunerRefused(dvb_tuner.words(url))
        self._local_buffer_enabled = local_buffer
        self._local_buffer_ready = False
        self._bar_view = self._chosen_bar()
        self._local_buffer_hide_timer.stop()
        self._local_slider_window = self._local_fs_window = None
        self._live_lag.reset()
        self._dvr_live, self._live_ahead, self._dvr_span = True, 0.0, 0.0
        self._label_live_button()
        self.local_buffer_bar.hide()
        return source

    def _play_fresh(self, title: str) -> None:
        """A fresh play cycle: the stop and stall flags down, the last
        title's card, chapters, blackout and seek row gone, this title
        shown."""
        # Fresh play cycle - drop the stop-in-progress flag so any real
        # error from this new stream (auth failed, 404, ...) is surfaced.
        begin_load(self.video)
        self._stopping = False
        self._stall_since = 0.0
        self._eof_seen = False
        self._frame_told = False
        self._contest_told = False
        self._hide_nextup()     # new title: no stale card
        self._chapters_fresh()  # nor the last title's chapters
        self._skip_fresh()      # nor its marks to skip
        self._thumbs_fresh()    # nor its pictures on the timeline
        self._blackout.hide()
        self.video.set_blank(False)
        self.title_lbl.setText(title or "")
        self._hide_seek_ui()

    def _play_core(self):
        """The mpv core (play() started it first of all, _core_start)."""
        if self.video.mpv is None:
            raise RuntimeError("OpenGL context not ready")
        return self.video.mpv

    def _core_start(self) -> None:
        """The mpv core started if it was not - the window-thread surface in
        the place of one that could not start. The event loop runs here."""
        if self.video.mpv is None:
            self.video.show()
            QApplication.instance().processEvents()
            ensure = getattr(self.video, "ensure_started", None)
            if ensure is not None:
                ensure()
            if self.video.mpv is None and self._video_swapped:
                # The threaded surface could not start: the window-thread
                # one took its place (_video_fallback) and starts now.
                self._video_swapped = False
                self.video.show()
                QApplication.instance().processEvents()

    def _play_base_options(self, m, title: str, local_buffer: bool) -> None:
        """What every stream starts with: the last web page's options ended,
        picture and sound tracks on auto, its title, mpv's cache and rewind
        (never on a disk for a private playback), the decoder."""
        # A web page's file had options of its own: it ends first, so
        # that mpv does not put them back over what is set below.
        if self._own_file_options:
            self._own_file_options = False
            end_file_options(m)
        # Re-enable mpv's video output in case a previous stop() set it
        # to "no" - without this the stream would play with audio only.
        # Also reset the audio track to auto: picking a specific track
        # earlier pins aid to that track *index*, and that index leaks into
        # the next stream. Switching e.g. a movie -> a TV channel that has
        # fewer/other audio tracks then selects a non-existent track and
        # plays silent until a manual reload. Auto lets each new stream pick
        # its own default (apply_default_options re-applies any language
        # preference right after).
        try:
            m["vid"] = "auto"
            m["aid"] = "auto"
        except Exception:
            pass
        try:
            m["force-media-title"] = title or "dopeIPTV"
        except Exception:
            pass
        try:
            m["cache"] = "yes"
            m["cache-secs"] = float(self._cache_secs())
        except Exception:
            pass
        try:
            # What the player rewinds itself stays in its memory: a long
            # rewind is dopeIPTV's own buffer on disk (media/dvr_player.py),
            # and nothing of a private playback reaches a disk (core/privacy).
            mpv_rewind = local_buffer and self._dvr is None
            m["cache-on-disk"] = "no"
            m["demuxer-max-back-bytes"] = self._back_buffer(mpv_rewind)
        except Exception as e:
            log.warning("live rewind buffer unavailable: %s", e)
        # Decode mode, set per stream (not in apply_default_options - that
        # also runs on every Settings save, and re-assigning hwdec
        # mid-playback reinitialises the decoder and glitches the video). A
        # changed setting takes effect on the next opened stream. The
        # default is software ('no'); hardware is opt-in for those who want
        # it, and DOPEIPTV_HWDEC still wins over the setting.
        try:
            m["hwdec"] = hwdec.mpv_value(self._hwdec_base(), _mpv_api())
        except Exception:
            pass

    def _file_leaving(self):
        """The film mpv reads from a provider now, as a connection on its way
        out: the rewind buffer's to the same provider opens once it is closed
        (core/dvr_ingest.Leaving) - it opened some milliseconds before, two
        on an account with one. What ends the waiting, or None for none."""
        m = self.video.mpv
        relay = getattr(self.video, "_end_files", None)
        try:
            path = m.path if m is not None and relay is not None else None
        except Exception:
            path = None
        if not isinstance(path, str) or not path.lower().startswith(("http://", "https://")):
            return None
        from ..core.dvr_ingest import Leaving

        leaving = Leaving(path)
        # The bridge closes its end to the provider a moment after the player's.
        relay.let_go = [*relay.let_go, lambda: threading.Timer(0.02, leaving.gone).start()]
        # Never for good, whatever becomes of the load.
        QTimer.singleShot(3000, leaving.gone)
        return leaving.gone

    def _play_nerd(self, m, url: str, source: str | None, chan, buffer_key: str | None,
                   live: bool, web: bool, outside: bool) -> None:
        """Nerd's and the way out: user agent, headers and proxy for this
        source, an internet stream through the app's bridge with its
        certificate checked (CertificateUnchecked goes up), low latency,
        an adaptive stream's cap, the channel's own audio delay."""
        # Nerd: user agent, headers and proxy for this source (nothing
        # while Nerd is off and never was; the defaults back once it was).
        # For everyone: an internet source's stream through the app's
        # bridge, and its certificate checked - or not opened at all
        # (CertificateUnchecked, below).
        try:
            from ..core import live_latency, nerd
            # A web page is no source's: not its proxy or headers; nor
            # an address from outside its lists. Nor the bridge: a page
            # of the person's own, which yt-dlp opens and resolves
            # itself - played as it always was.
            self._nerd_applied = nerd.apply_stream(
                m, None if web or outside else nerd.source(),
                getattr(self, "_nerd_applied", False),
                url=url, opened=source or url, guard=not web)
            # Nerd: low latency for a live channel the player takes
            # from the provider - not from the rewind buffer; anything
            # else gets back what the last one changed.
            live_latency.apply(m, live and source is None)
            # A ClearKey stream's keys, for this stream alone - after the
            # low latency, which writes the same option; the last stream's
            # taken out (core/stream_extras.py). None from the rewind
            # buffer: the app's own ffmpeg decrypted what it holds (core/
            # decrypt_here.py).
            keys = () if web or outside or source is not None else stream_extras.keys_for(url)
            stream_extras.apply_keys(m, keys, url)
            # Nerd: adaptive streams up to a picture size - the variant
            # is chosen once mpv has opened the stream (core/hls_cap.py).
            self._hls_cap = nerd.current().hls_cap()
            if self._hls_cap.picks and getattr(self.video, "variant_picker", True):
                self._watch_variants(m)
            elif self._hls_cap.picks:
                log.info("nerd: this player takes no picture size as a cap, only a bitrate")
            # Nerd: each channel's own audio delay (lip sync), as set
            # for it last - in its settings, or for anything that is no
            # channel under a key of its own; untouched while Nerd is
            # off, but for the last stream's own delay, which is not
            # this one's.
            self._delay_key = self._delay_chan = None
            if channel_prefs.delay_enabled():
                if chan:
                    self._delay_chan = chan
                    value = channel_prefs.delay(self._chan_own.get("adelay"))
                else:
                    self._delay_key = _delay_key(buffer_key or url)
                    value = float(self._settings.value(self._delay_key, 0)
                                  or 0) if self._settings else 0.0
                m["audio-delay"] = value
                self._delay_set = bool(value)
                self._delay_of = ""
            elif self._delay_set and self._delay_of != (chan or buffer_key or url):
                m["audio-delay"] = 0.0
                self._delay_set = False
            self._delay_now = chan or buffer_key or url
        except CertificateUnchecked:
            raise
        except Exception as e:
            log.debug("nerd stream options: %s", e)

    def _play_tracks(self, m, live: bool) -> None:
        """The tracks and subtitles kept for this title (one-shot)."""
        # Remembered per-title track choices (resume): set before load,
        # exactly like the multiview cells do - mpv keeps a sid/aid set
        # while loading and selects that track once the file's tracks are
        # known. One-shot: consumed here so the next stream starts clean.
        pref_aid, pref_sid = self._pref_aid, self._pref_sid
        self._pref_aid = self._pref_sid = None
        try:
            if pref_aid is not None:
                m["aid"] = int(pref_aid)
            if pref_sid == "no":
                # Off for this title: on a film the track chosen at
                # the start stays, hidden (_sub_defaults).
                self._sub_rule = None
                if live:
                    m["sid"] = "no"
                else:
                    m["sub-visibility"] = False
            elif pref_sid is not None:
                self._sub_rule = None
                m["sid"] = int(pref_sid)
                m["sub-visibility"] = True
        except Exception as e:
            log.debug("track prefs (aid=%r sid=%r) failed: %s",
                      pref_aid, pref_sid, e)
        # A subtitle fetched or picked for this title before. Through
        # change-list: a path is one item whatever characters it holds,
        # where the option's own string form splits on the separator.
        sub_files, self._pref_sub_files = self._pref_sub_files, []
        try:
            m.command("change-list", "sub-files", "clr", "")
            for path in sub_files:
                m.command("change-list", "sub-files", "append",
                          _subtitle_to_load(path))
            if sub_files and pref_sid is None:
                # Chosen for this title on purpose: shown, whatever the
                # default subtitle mode says (mpv prefers an external
                # track when it picks one).
                self._sub_rule = None
                m["sid"] = "auto"
                _set_forced_only(m, False)
                m["sub-visibility"] = True
        except Exception as e:
            log.debug("sub-files %r failed: %s", for_log(sub_files), e)

    def _play_sound(self, m) -> None:
        """The volume - a channel's own level where it has one, the real
        level while muted - mute, the sound output, and not paused."""
        self._volume_for_stream()
        try:
            # While muted the slider reads 0. Sending that as the volume
            # would leave the stream silent even after unmuting, since mute
            # is a separate flag and clearing it can't restore a zero
            # volume - so start from the real, pre-mute level.
            level = (getattr(self, "_vol_before_mute", None)
                     if self._muted else None)
            m["volume"] = float(self.vol.value() if level is None
                                else level)
            m["mute"] = self._muted
            self._apply_boost()
        except Exception:
            pass
        self._sync_device(m)
        self._quiet_output(m, reload=False)
        self._sync_pause_label(False)
        try:
            m.pause = False
        except Exception:
            pass

    def _play_load(self, m, url: str, title: str, start: float, source: str | None,
                   web: bool, loading_art, *, live: bool = False,
                   clock_start: bool = False, buffer_key: str | None = None) -> None:
        """Where it starts, what watches it (stream information, sound
        alone, the loading indicator), the load itself - a web page's and
        an RTSP stream's with their own options - and unpaused again."""
        # Resume playback at a saved offset (in seconds) via mpv's start
        # option; reset it otherwise so it doesn't leak to the next file.
        # A local channel joins by its clock, even in the first second.
        # Its schedule is in milliseconds. Ordinary resume keeps its floor.
        if clock_start:
            self._asked_start = round(float(start), 3) if start and start > 0 else 0.0
        else:
            self._asked_start = float(start) if start and start > 1 else 0.0
        try:
            m["start"] = str(self._asked_start) if self._asked_start else "none"
        except Exception:
            pass
        # What mpv opens: the address, or the bridge's alias for a host
        # whose certificate the source pins (core/nerd.opened_for) - said to
        # the hook that judges what a playlist it answers with names
        # (media/open_guard.py).
        opened = _opened_for(m, source or url)
        _expect(m, opened, web, getattr(self, "_play_outside", False))
        try:
            self._arm_stream_info(m, opened)
        except Exception as e:
            log.debug("Stream info unavailable: %s", e)
        # Whether it is sound alone - known once mpv lists its tracks.
        # Only read here: the window draws the visualiser for it.
        try:
            self._ao_arm(m, opened)
        except Exception as e:
            log.debug("audio-only check unavailable: %s", e)
        # The loading indicator: from this load's start-file to its
        # playback-restart (media/loading_overlay.py). Never raises.
        self._ld_hook(m)
        self._ld_begin(title, loading_art)
        # Its warnings and errors heard until the first picture, said in
        # the log if it never comes (media/start_said.py). Before the load:
        # its start-file is the first thing heard.
        self._said_arm(m)
        rtsp_opts = {} if web or source else rtsp_file_options(url)
        local_movie = not web and bool(re.fullmatch(
            r"http://127\.0\.0\.1:\d+/[A-Za-z0-9_-]{32}/m_[0-9a-f]{24}\.(mp4|mkv)(?:\?indexed=1)?",
            opened))
        self._joined_movie = not source and local_movie
        self._own_movie_position = False
        self._joined_asked = None
        self.movie_seek = 0
        self._movie_seek_requested = self._movie_seek_seen = 0
        local_opts = {} if web else buffer_options(opened)
        if self._joined_movie and url.endswith(".mkv"):
            # The file's final cues may be outside the host's read window.
            # Build the index as clusters arrive, for this file alone.
            local_opts["index"] = "recreate"
        if local_opts:
            private = "stream-lavf-o" in local_opts
            self._own_file_options = load_with_options(m, opened, local_opts, plain=not private)
            if private and not self._own_file_options:
                raise RuntimeError("this libmpv could not open the local buffer privately")
        elif web:
            # A picture with its sound apart is never played alone: a libmpv
            # that takes no options for a file opens neither, and the window
            # hands the page to an external mpv (main_window._play_open).
            sound = bool(self._web_file and self._web_file[0])
            self._own_file_options = load_with_options(
                m, url, web_file_options(self._web_file), plain=not sound)
            if sound and not self._own_file_options:
                m.command("stop")
                raise RuntimeError("this libmpv takes no options for a file: a web page's "
                                   "picture is not played without its sound")
        elif (live and not source and url.lower().startswith(("http://", "https://"))
              and self._settings is not None
              and self._settings.value("auto_reconnect_live", "true") != "true"):
            # Override the core's HTTP reconnect flags for this file only.
            options = no_reconnect(m)
            if self._dvr_hls_hint:
                options["demuxer-lavf-format"] = "hls"
            self._own_file_options = load_with_options(m, opened, options)
        elif self._dvr_hls_hint and not source:
            self._own_file_options = load_with_options(m, opened, {"demuxer-lavf-format": "hls"})
        elif rtsp_opts:
            self._own_file_options = load_with_options(m, url, rtsp_opts)
        elif self._loop_this and not source:
            self._own_file_options = load_with_options(m, opened, LOOP_FILE_OPTIONS)
        else:
            m.play(opened)
        self.current_url = url
        # Unpause AGAIN, after the load. keep-open=yes pauses mpv when a
        # file ends, and that pause is PLAYER state, not file state: it
        # survives loading the next one. Clearing it before the load (as
        # above) is not enough, because mpv is still sitting at the old
        # file's end and re-asserts it - which is why autoplay put the
        # next episode on screen and left it standing still.
        self._user_paused = False
        try:
            m.pause = False
        except Exception:
            pass
        self._play_gen = getattr(self, "_play_gen", 0) + 1
        gen = self._play_gen
        # A ClearKey stream: its decoders listened to for a key that does
        # not fit (media/key_watch.py); any other, nothing listened to.
        self._kw_arm(m, url)
        for delay in (250, 900):
            QTimer.singleShot(
                delay, lambda g=gen: self._ensure_unpaused(g))
        self._pos_timer.start()
        # Safety net for the "silent until you replay it" case: switching
        # streams while the previous one tears down can land with no audio
        # track selected even though aid=auto. Re-check shortly after load
        # and force the first audio track if none is active.
        for delay in (500, 1500):
            QTimer.singleShot(delay, self._ensure_audio_selected)

    def nerd_reapply(self) -> dict[str, list[str]] | None:
        """Nerd's settings changed while this player's core plays: onto the
        core at once (nerd.reapply_core), and the quality cap's variant
        switch armed for the new cap - a reconnect that reopens the stream
        before the next play() would otherwise open it on the smallest
        variant the new cap puts on the core, with no switch to leave it.
        None without a core."""
        from ..core import nerd
        m = getattr(self.video, "mpv", None)
        if m is None:
            return None
        picker = getattr(self.video, "variant_picker", True)
        done = nerd.reapply_core(m, picker=picker)
        self._hls_cap = nerd.current().hls_cap()
        if self._hls_cap.picks and picker:
            self._watch_variants(m)
        return done

    def _watch_variants(self, m) -> None:
        """Nerd's quality cap: each stream core *m* opens goes to the
        variant the cap allows. Hooked once per core, and only once a cap
        has asked for it; it does nothing while none does."""
        watched = getattr(self, "_variants_watched", None)
        if watched is not None and watched() is m:
            return
        import weakref

        from ..core import hls_cap
        try:
            me, core = weakref.ref(self), weakref.ref(m)
        except TypeError:
            return

        def loaded(_evt) -> None:        # mpv's event thread
            try:
                player, mpv_core = me(), core()
                cap = getattr(player, "_hls_cap", None) if player is not None else None
                if mpv_core is not None and cap is not None and cap.picks:
                    hls_cap.apply_pick(mpv_core, cap)
            except Exception as e:
                log.debug("nerd: adaptive stream variant: %s", e)
        try:
            m.event_callback("file-loaded")(loaded)
        except Exception as e:
            log.info("nerd: adaptive streams not capped by size: %s", e)
            return
        self._variants_watched = core

    def _ensure_unpaused(self, gen: int) -> None:
        """Clear a pause the user never asked for, shortly after a load.

        The one that matters is keep-open's end-of-file pause carried into
        the next file. *gen* pins this to the play() call that armed it, so
        a later stream is never touched, and a pause the user pressed in
        the meantime is left alone."""
        try:
            if gen != getattr(self, "_play_gen", 0):
                return
            m = self.video.mpv
            if m is None or self.current_url is None:
                return
            if getattr(self, "_user_paused", False):
                return
            if m.pause:
                log.info("clearing a pause nobody asked for (keep-open eof)")
                m.pause = False
                self._sync_pause_label(False)
        except Exception:
            # Fires up to 900 ms after the load, so it can outlive the
            # player on a quick quit. A missed unpause is not worth a crash.
            pass

    def _ensure_audio_selected(self) -> None:
        """If playback has audio tracks but none is active (a stream-switch
        race that otherwise plays silent until you replay it), select the
        first one. A no-op when audio is already playing."""
        m = self.video.mpv
        if m is None or self.current_url is None:
            return
        try:
            if m.aid:               # already on a track (truthy id)
                return
            tracks = [t for t in (m.track_list or [])
                      if t.get("type") == "audio"]
        except Exception:
            return
        if tracks:
            try:
                m.aid = tracks[0].get("id")
            except Exception:
                pass

    # -- seeking ---------------------------------------------------------------

    def _seek_widgets(self):
        return self.fs_seek, self.fs_time_lbl, self.fs_end_lbl

    def _hide_seek_ui(self) -> None:
        for wdg in self._seek_widgets():
            wdg.hide()
        self._hide_seek_overlay(force=True)

    def _do_seek(self, seconds: int) -> None:
        if self._local_buffer_enabled and self._seek_mode == "live":
            self._seek_local_buffer(seconds, self._local_fs_window)
            return
        # In 'program' mode the seek bar is virtual: the archive stream can't be
        # seeked in place (it snaps to live), so ask the app to re-load the
        # archive at the chosen programme offset instead.
        if self._seek_mode == "program" and self._program_window > 1:
            self._program_steps.stop()
            self._program_to = None
            self.program_seek.emit(int(max(0, seconds)))
            return
        m = self.video.mpv
        if m is None:
            return
        try:
            if getattr(self, "_joined_movie", False):
                held = buffer_window(m.demuxer_cache_state, self.playback_position())
                hook = getattr(self, "joined_seek_hook", None)
                if hook is not None and hook(float(seconds), held):
                    # The server's player moves; this one follows its seek -
                    # paused too, and whatever place it had taken itself.
                    self._joined_asked = (float(seconds), time.monotonic())
                    self._own_movie_position = False
                    return
                self.seek_joined_here(seconds)
                return
            m.command("seek", seconds, "absolute")
            self._movie_seek_requested = getattr(self, "_movie_seek_requested", 0) + 1
        except Exception:
            pass

    def _relative_seek(self, seconds: int) -> None:
        window = self.local_buffer_window()
        if window is not None:
            self._bar_view = "dvr"      # the seek is in the buffer: show it
            self._reveal_local_buffer()
            self._seek_local_target(self._local_position() + seconds, window)
            return
        if getattr(self, "_local_buffer_enabled", False):
            return
        # 'program' mode: a relative nudge is a re-load at the new offset (see
        # _do_seek) - the loaded archive segment isn't seekable in place.
        if self._seek_mode == "program" and self._program_window > 1:
            now = time.monotonic()
            if self._program_to is None or now - self._program_to[1] > PROGRAM_ASK_S:
                self._program_to = (self._program_base + self.playback_position(), now)
            target = max(0.0, min(self._program_window, self._program_to[0] + seconds))
            self._program_to = (target, now)
            # Each opening is one more at the provider: a held key's steps,
            # or several presses, are one.
            self._program_steps.start()
            return
        m = self.video.mpv
        if m is None:
            return
        try:
            if getattr(self, "_joined_movie", False):
                self._do_seek(int(max(0.0, self._joined_from() + seconds)))
                return
            m.command("seek", seconds)
            self._movie_seek_requested = getattr(self, "_movie_seek_requested", 0) + 1
        except Exception:
            pass

    def _program_stepped(self) -> None:
        if self._program_to is not None and self._seek_mode == "program" and self.current_url:
            self.program_seek.emit(int(self._program_to[0]))

    def _movie_seek_event(self, name: str, _value: object) -> None:
        """Publish a deliberate jump only once mpv has started at its target.

        Immediately after the command both the old position and seeking=false
        can still be observed. A follower would consume the new counter too
        soon. Reuse mpv's ordered events, delivered on the window thread.
        """
        if name == "seek":
            self._movie_seek_seen = getattr(self, "_movie_seek_requested", 0)
        elif name == "playback-restart":
            seen = getattr(self, "_movie_seek_seen", 0)
            if seen and seen == self._movie_seek_requested:
                self.movie_seek = seen

    def seek_joined_here(self, seconds: float) -> float | None:
        """A joined film moved within what this player's own read-only copy
        holds, never further: where it went, None for nowhere. From here on
        its place is its own (``follow_movie_seek``)."""
        self._joined_asked = None
        m = self.video.mpv
        if m is None or not getattr(self, "_joined_movie", False):
            return None
        try:
            held = buffer_window(m.demuxer_cache_state, self.playback_position())
            if held is None:
                return None
            target = held.clamp(seconds)
            m.command("seek", target, "absolute+exact")
            self._own_movie_position = True
            return target
        except Exception:
            return None

    def _joined_from(self) -> float:
        """Where a step in a joined film starts: the place the server was
        just asked for while that seek is on its way - three presses are
        three steps -, else where it plays."""
        asked = getattr(self, "_joined_asked", None)
        if asked is not None and 0 <= time.monotonic() - asked[1] < JOINED_ASK_S:
            return asked[0]
        return self.playback_position()

    def follow_movie_seek(self, seconds: float) -> None:
        """Only the joined, read-only relay. A viewer who has taken control
        of their own position stays there until the next join - or until
        they move the server's player themselves (``joined_seek_hook``):
        the seek that answers their own asking is followed paused too."""
        if not getattr(self, "_joined_movie", False):
            return
        asked, self._joined_asked = getattr(self, "_joined_asked", None), None
        own = asked is not None and 0 <= time.monotonic() - asked[1] < JOINED_ASK_S
        if self.seek.dragging or self.fs_seek.dragging or (
                not own and (self._own_movie_position or self._user_paused)):
            return
        m = self.video.mpv
        if m is None:
            return
        try:
            if (own or not m.pause) and abs(self.playback_position() - seconds) > 1:
                m.command("seek", seconds, "absolute+exact")
        except Exception as exc:
            log.debug("Home movie seek unavailable: %s", type(exc).__name__)

    def toggle_pause(self) -> None:
        # Pressing play after a Stop replays the last item (the main window
        # remembers what it was and resumes where it left off) rather than
        # doing nothing on an empty player.
        if self.current_url is None or self.at_drop():
            # (at_drop: nothing more to play here - it is opened again)
            self.resume_requested.emit()
            return
        m = self.video.mpv
        if m is None:
            return
        try:
            if m.pause and m.eof_reached:
                # Play where it ended: from its beginning - what cannot be
                # wound back is opened again.
                if (not self._seekable or self._seek_mode == "live"
                        or getattr(m, "seekable", None) is False):
                    self.resume_requested.emit()
                    return
                m.command("seek", 0, "absolute")
            m.pause = not m.pause
            # Remember a DELIBERATE pause, so the post-load unpause watchdog
            # never yanks playback back out of it.
            self._user_paused = bool(m.pause)
            if self._user_paused and getattr(self, "_joined_movie", False):
                self._own_movie_position = True
            self._sync_pause_label(m.pause)
        except Exception:
            pass

    def _sync_pause_label(self, paused: bool) -> None:
        # Called every position poll - only act on an actual pause<->play
        # transition. Re-emitting paused_changed each poll reset the app's
        # pause-start timestamp, so a long pause measured as ~0 s (the DVR
        # timeshift offset never kicked in).
        if paused == getattr(self, "_paused", None):
            return
        self._paused = paused
        card = self._np_card
        if card and card.controls and card.showing and card.showing.music:
            card.controls.paused(paused)
        name = "play" if paused else "pause"
        transport.pause_icon(self, name, P)
        self._name_pause()
        # Paused, the loading indicator gives way to the play button; going
        # on, it comes back while the stream is still on its way.
        self._ld_refresh()
        if paused:
            self._reveal_center()
        else:
            self.center_btn.hide()
        # Drawn into the picture now: in full screen the window's own paint
        # never comes on some desktops (GNOME), and the bar kept its Pause.
        changed = getattr(self.video, "overlays_changed", None)
        if changed is not None:
            changed()
        self.paused_changed.emit(paused)

    # -- options menu ----------------------------------------------------------

    def _show_options_menu(self, anchor: QWidget) -> None:
        # Parent the menu to the ANCHOR's window, not the player: in the
        # mirror pop-out the bar lives in another top-level window, and on
        # Wayland a popup can't be placed over a window it doesn't belong to
        # (the subtitles/options menu simply never appeared there).
        menu = QMenu(anchor.window())
        if anchor is self.fs_opts_btn:
            self._fs_actions(menu)
        else:
            transport.actions(self, menu)
        menu.addSeparator()
        self.populate_options_menu(menu)
        # On macOS a menu shown over the layer-backed GL video bleeds through
        # (the video keeps repainting behind the non-native popup); force it to
        # its own native window so it composites above the GL surface - alone,
        # never its siblings with it (video_thread.native_menu).
        from .video_thread import native_menu
        native_menu(menu)
        menu.exec(anchor.mapToGlobal(anchor.rect().bottomLeft()))

    def _fs_stop(self) -> None:
        """Full screen's Stop: the bar's own Stop button, so what it sets
        off is the same (the recording, the scrobble, the wake lock), then
        out of full screen as its Exit does - nothing left to show."""
        self.stop_btn.click()
        self.exit_fullscreen.emit()

    def _fs_actions(self, menu) -> None:
        """At the top of full screen's one menu, what its bar no longer
        shows: the channel before and after (live), the next episode, the
        sound and its level, recording and going back where the stream has
        them, and leaving full screen (Pause and Stop are on the bar)."""
        def act(name: str, words: str, fn) -> None:
            a = menu.addAction(_control_icon(name, self._icon_color, self.ICON_PX), words)
            a.triggered.connect(fn)
        live =(self._seek_mode in ("live", "timeline")
                or bool(getattr(self, "_local_buffer_enabled", False)))
        if live and self._zap_kind != "episode":
            act("prev", tr("tooltip_previous_channel"), lambda: self.zap.emit(-1))
            act("next", tr("tooltip_next_channel"), lambda: self.zap.emit(1))
        if self._zap_kind == "episode" and self._prev_available:
            act("prev", tr("tooltip_previous_episode"), lambda: self.zap.emit(-1))
        if self._next_available:
            # Music's next is a song (its queue), never an episode.
            act("next", tr("tooltip_next_song" if self.audio_only() else "tooltip_next_episode"),
                self.next_episode.emit)
        muted = bool(getattr(self, "_muted", False))
        act("mute" if not muted else "volume", tr("mv_unmute") if muted else tr("mv_mute"),
            self.toggle_mute)
        # The level, on its own row of the menu.
        row = QWidget(menu)
        lay = QHBoxLayout(row)
        lay.setContentsMargins(12, 4, 12, 4)
        label = QLabel(tr("tooltip_volume"))
        slider = VolumeSlider(lambda n: tr("tv_volume", n=n), above=True)
        slider.setValue(self.vol.value())
        slider.setMinimumWidth(140)
        slider.setAccessibleName(tr("tooltip_volume"))
        slider.valueChanged.connect(self._set_volume)
        lay.addWidget(label)
        lay.addWidget(slider, 1)
        level = QWidgetAction(menu)
        level.setDefaultWidget(row)
        menu.addAction(level)
        # Their own menus once this one has closed (they open at the button).
        if not self.fs_rec_btn.isHidden():
            act("record", tr("tooltip_record"),
                lambda: QTimer.singleShot(0, lambda: self.record_menu.emit(self.fs_opts_btn)))
        if not self.fs_ts_btn.isHidden():
            act("rewind", tr("tooltip_timeshift"),
                lambda: QTimer.singleShot(0, lambda: self.timeshift_menu.emit(self.fs_opts_btn)))
        act("exit", tr("tooltip_exit_fullscreen"), self.exit_fullscreen.emit)

    def populate_options_menu(self, menu, extras: bool = True) -> None:
        """Fill *menu* with the full playback options, in groups by what they
        are about with a line between them: the sound (its track, delay,
        output, night mode, equaliser, visualiser), subtitles and text
        (teletext), the picture (aspect, video, a picture of it saved),
        watching it elsewhere (the window's: cast, multiview, Watch
        together), how it plays on (its speed where one is offered, its
        chapters where it has some, Nerd's A-B loop, the sleep timer), the
        technical (network buffer, stats, Nerd's stream analysis) - and
        Settings last.
        Shared by the options button and the video right-click menu, which
        puts Pause, Stop and full screen above it. *extras*: the window's
        own entries and Settings - left out by a menu that puts them at its
        own top level (the pop-out's)."""
        m = self.video.mpv
        extra = self.extras_by_group() if extras else {}

        # -- the sound -----------------------------------------------------
        audio = submenu(menu, tr("opt_audio_track"))
        self.fill_audio_tracks(audio)
        if audio.isEmpty():
            audio.addAction(tr("opt_no_audio_tracks")).setEnabled(False)
        delay = submenu(menu, tr("opt_audio_delay"))
        current_delay = 0.0
        try:
            current_delay = float(m["audio-delay"]) if m else 0.0
        except Exception:
            pass
        for val in (-1.0, -0.5, -0.25, 0.0, 0.25, 0.5, 1.0):
            act = delay.addAction(
                f"{val:+.2f} s" if val else tr("opt_delay_default"))
            act.setCheckable(True)
            act.setChecked(abs(current_delay - val) < 0.01)
            act.triggered.connect(
                lambda _c, v=val: (self._by_hand("audio-delay"), self._set_mpv("audio-delay", v),
                                   self._remember_delay(v)))
        # Where it goes: the system's default or a device of its own.
        self.fill_sound_outputs(menu)

        # Night mode: loud and quiet evened out, on the fly. The key the
        # window gives it, after a tab, is only shown.
        key = self.night_key() if callable(self.night_key) else ""
        night = menu.addAction(tr("night_mode") + (f"\t{key}" if key else ""))
        night.setCheckable(True)
        night.setChecked(self._night_on and not lacks("af"))
        night.setEnabled(not lacks("af"))
        night.setToolTip(tr("night_mode_hint"))
        night.triggered.connect(self._night_from_menu)
        # The equaliser, and (for music, where the video pane is otherwise
        # a black rectangle) which visualiser to draw.
        eq_act = menu.addAction(tr("eq_title"))
        eq_act.setEnabled(not lacks("af"))
        eq_act.triggered.connect(
            lambda: self.open_equaliser and self.open_equaliser())
        if m is not None and night_mode.shapes_sound(m):
            boost = submenu(menu, tr("opt_boost"))
            for times in self.BOOSTS:
                a = boost.addAction(tr("option_off") if times == 1 else f"{times * 100:.0f} %")
                a.setCheckable(True)
                a.setChecked(self.boost() == times)
                a.triggered.connect(lambda _c=False, t=times: self.set_boost(t))
        if self.sound_untouched():
            menu.addAction(tr("sound_untouched_now")).setEnabled(False)
        vis = submenu(menu, tr("vis_title"))
        cur_style = self._vis_style_get()
        # Now playing - the cover, the song and its words - in the picture's
        # place (the window's choice, media/now_playing.py), or a visualiser.
        song = self.now_playing()
        music = bool(song and song.music)
        # Older settings can have both choices off. Music always has a
        # player, with the cover as the fallback.
        cover_on = self._cover_on_get() or (music and not self._vis_on_get())
        if callable(self.cover_choose):
            cover = vis.addAction(tr("np_cover_words"))
            cover.setCheckable(True)
            cover.setChecked(cover_on)
            cover.triggered.connect(lambda: self.cover_choose(True))
        if not music:
            off = vis.addAction(tr("vis_off"))
            off.setCheckable(True)
            off.setChecked(not cover_on and not self._vis_on_get())
            off.triggered.connect(lambda: self._vis_pick(None))
        vis.addSeparator()
        for style in () if lacks("lavfi-complex") else self.VIS_STYLES:
            a = vis.addAction(tr(f"vis_style_{style}"))
            a.setCheckable(True)
            a.setChecked(not cover_on and self._vis_on_get() and cur_style == style)
            a.triggered.connect(lambda _c=False, st=style: self._vis_pick(st))


        # -- subtitles and text ----------------------------------------------
        menu.addSeparator()
        subs = submenu(menu, tr("opt_subtitles"))
        sub_tracks = self.fill_sub_tracks(subs)
        if m and sub_tracks:
            self._ttx_menu_tail(subs)
            from . import second_subtitles
            second_subtitles.add_menu(self, subs, sub_tracks)
        if m and self.current_url:
            subs.addSeparator()
            subs.addAction(tr("opt_sub_load_file"), self._load_subtitle_file)
            # Films, episodes and files - a live channel has nothing to find.
            if (self.find_subtitles is not None
                    and getattr(self, "_seek_mode", "vod") == "vod"):
                subs.addAction(tr("opt_sub_find_online"), self.find_subtitles)
            made = self.make_subtitles
            if made is not None and made[0]():
                subs.addAction(tr("whisper_menu"), made[1])
        if self._settings is not None:
            # How they look - the same keys as Settings -> Audio & subtitles,
            # applied live and kept as the default.
            subs.addSeparator()
            look = submenu(subs, tr("set_card_sub_look"))
            st = self._settings

            def look_choice(title, key, default, items) -> None:
                sm = submenu(look, title)
                cur = str(st.value(key, default))
                for label, val in items:
                    a = sm.addAction(label)
                    a.setCheckable(True)
                    a.setChecked(val == cur)
                    a.triggered.connect(
                        lambda _c, k=key, v=val: self._set_sub_look(k, v))

            look_choice(tr("setting_sub_size"), "sub_scale", "100",
                        [(tr("opt_percent", n=v), v) for v in SUB_SCALES])
            look_choice(tr("setting_sub_color"), "sub_color", "white",
                        [(tr(f"option_sub_color_{k}"), k) for k in SUB_COLORS])
            box = look.addAction(tr("setting_sub_box"))
            box.setCheckable(True)
            box.setChecked(st.value("sub_background", "false") == "true")
            box.toggled.connect(lambda on: self._set_sub_look(
                "sub_background", "true" if on else "false"))

        if self.open_teletext is not None and self._ttx_live and self.current_url:
            key = self.teletext_key() if callable(self.teletext_key) else ""
            ttx_act = menu.addAction(tr("ttx_menu") + (f"\t{key}" if key else ""))
            ttx_act.triggered.connect(self.open_teletext)


        # -- the picture -------------------------------------------------------
        menu.addSeparator()
        aspect = submenu(menu, tr("opt_aspect_ratio"))
        for label, val in ((tr("opt_aspect_auto"), "auto"), ("16:9", "16:9"), ("4:3", "4:3"),
                           ("2.35:1", "2.35:1"), (tr("opt_aspect_stretch"), "stretch")):
            act = aspect.addAction(label)
            act.triggered.connect(lambda _c, v=val: self._pick_aspect(v))

        # Video filters - same options as Settings > Playback > Video, kept in
        # one place. Each choice is applied live and saved as the default.
        s = self._settings
        video = submenu(menu, tr("opt_video"))

        def _sub(parent, title, key, default, choices):
            sm = submenu(parent, title)
            cur = str(s.value(key, default)) if s else default
            for label, val in choices:
                a = sm.addAction(label)
                a.setCheckable(True)
                a.setChecked(val == cur)
                a.triggered.connect(
                    lambda _c, k=key, v=val: self._set_video_opt(k, v))
            return sm

        # Deinterlacing: Automatic, Always, Off - the mode in force checked.
        deint = submenu(video, tr("setting_deinterlace"))
        now = deinterlace.mode(s.value(deinterlace.KEY)) if s else deinterlace.DEFAULT
        for label, choice in ((tr("option_deint_auto"), deinterlace.AUTO),
                              (tr("option_deint_always"), deinterlace.ALWAYS),
                              (tr("option_off"), deinterlace.OFF)):
            a = deint.addAction(label)
            a.setCheckable(True)
            a.setChecked(choice == now)
            a.triggered.connect(lambda _c, v=deinterlace.stored(choice):
                                self._set_video_opt(deinterlace.KEY, v))
        _sub(video, tr("setting_sharpen"), "video_sharpen", "0.0",
             ((tr("option_off"), "0.0"), (tr("option_low"), "0.5"),
              (tr("option_medium"), "1.0"), (tr("option_high"), "2.0"))).setEnabled(not lacks("sharpen"))
        _sub(video, tr("setting_tonemapping"), "video_tonemapping", "auto",
             ((tr("option_tonemap_auto"), "auto"), ("Hable", "hable"),
              ("Mobius", "mobius"), ("Reinhard", "reinhard"),
              ("BT.2390", "bt.2390"), (tr("option_tonemap_clip"), "clip"))).setEnabled(not lacks("tone-mapping"))
        # A picture of what plays, saved (never for sound alone), and the
        # last 30 seconds of a live channel from its rewind buffer.
        self._picture_entry(menu)
        self._clip_entry(menu)


        # -- elsewhere: the window's (casting, multiview, Watch together) ------
        if extra.get("elsewhere"):
            menu.addSeparator()
            for text, action in extra["elsewhere"]:
                menu.addAction(text, action)

        # -- how it plays on: speed, chapters, Nerd's loop, the sleep timer --
        menu.addSeparator()
        self.fill_speed_menu(menu)
        # A title's chapters, where it has some.
        self.fill_chapters(menu)
        # Nerd: an A-B loop, for what can be sought.
        self.fill_ab_loop(menu)
        sleep = submenu(menu, tr("opt_sleep_timer"))
        off_s = sleep.addAction(tr("opt_off"))
        off_s.setCheckable(True)
        off_s.setChecked(not self._sleep_timer.isActive())
        off_s.triggered.connect(lambda _c: self._start_sleep_timer(0))
        for mins in (15, 30, 45, 60, 90):
            act = sleep.addAction(tr("opt_minutes", n=mins))
            act.triggered.connect(
                lambda _c, mn=mins: self._start_sleep_timer(mn))
        sleep.addSeparator()
        custom = sleep.addAction(tr("opt_sleep_custom"))
        custom.triggered.connect(self._ask_sleep_minutes)


        # -- the technical -----------------------------------------------------
        menu.addSeparator()
        stats_act = menu.addAction(tr("opt_stats_for_nerds"))
        stats_act.triggered.connect(self._show_stats)

        for text, action in extra.get("technical", []):
            menu.addAction(text, action)
        if extras:
            self.add_settings_link(menu)

    def extras_by_group(self) -> dict[str, list]:
        """The window's entries for this menu (``extra_options``: label,
        action and their group - "elsewhere" when none is given, else
        "technical"), as {group: [(text, action)]}; an entry whose label is
        "" now (a Nerd entry, Nerd off) left out. The player knows nothing of
        what they do - casting, multiview, Watch together."""
        out: dict[str, list] = {}
        for label, action, *group in self.extra_options or []:
            text = label()
            if text:
                out.setdefault(group[0] if group else "elsewhere", []).append((text, action))
        return out

    def add_settings_link(self, menu) -> None:
        """The window's way to Settings (``settings_link``) at the end of
        *menu*, after a line."""
        if self.settings_link is None:
            return
        label, action = self.settings_link
        menu.addSeparator()
        menu.addAction(label(), action)

    def _pick_aspect(self, mode: str) -> None:
        """The menu's pick: both options, as "stretch" leaves the shape behind."""
        self._by_hand("aspect")
        for prop, value in channel_prefs.aspect_props(mode):
            self._set_mpv(prop, value)

    def _by_hand(self, name: str) -> None:
        """The person changes *name* (the player's word) while it plays: that
        counts until the next stream, over their own player settings."""
        let_go = getattr(self.video.mpv, "by_hand", None)
        if callable(let_go):
            let_go(name)

    def _set_mpv(self, prop: str, value) -> None:
        m = self.video.mpv
        if m is None:
            return
        try:
            m[prop] = value
        except Exception as e:
            log.debug("set %s=%s failed: %s", prop, value, e)

    def _cache_secs(self) -> int:
        try:
            return int(self._settings.value("cache_secs", 10)) \
                if self._settings else 10
        except (TypeError, ValueError):
            return 10

    def _live_rewind_minutes(self) -> int:
        try:
            return max(0, int(self._settings.value("live_rewind_minutes", 2))) \
                if self._settings else 2
        except (TypeError, ValueError):
            return 2

    def _back_buffer(self, local_buffer: bool) -> int | str:
        """demuxer-max-back-bytes for the stream about to play: a live
        channel the player rewinds itself, in its memory, or what every
        other stream had before it."""
        if local_buffer:
            return rewind_bytes(self._live_rewind_minutes())
        return os.environ.get("DOPEIPTV_DEMUX_MAX_BACK") or "50MiB"

    def _set_sub_look(self, key: str, value: str) -> None:
        """Keep a subtitle-look choice and apply just the look, live. Not
        apply_default_options: its sid=auto would drop a track picked by
        hand, right while the user is looking at it."""
        if self._settings is None:
            return
        self._settings.setValue(key, value)
        m = self.video.mpv
        if m is None:
            return

        def set_opt(prop, v) -> None:
            try:
                m[prop] = v
            except Exception:
                pass

        _sub_look(self._settings, set_opt)

    def _set_video_opt(self, key: str, value: str) -> None:
        """Persist a video-filter choice and apply it live. Re-uses
        apply_default_options so the running core and the saved default stay in
        one place (the in-player Video menu and Settings write the same keys)."""
        if self._settings:
            self._settings.setValue(key, value)
        own = {"video_sharpen": "sharpen", "video_tonemapping": "tone-mapping", deinterlace.KEY: "deinterlace"}
        if key in own:
            self._by_hand(own[key])
        self.apply_default_options()

    # -- position polling ------------------------------------------------------

    def _poll_position(self) -> None:
        m = self.video.mpv
        if m is None:
            return
        try:
            dur = m.duration
            pos = m.playback_time
            paused = bool(m.pause)
        except Exception:
            return
        self._sync_pause_label(paused)
        # One's own music: the next song handed to mpv, or on to it; the
        # words sung now, where Now playing shows them (media/now_playing.py).
        self._gl_poll(m)
        self._np_tick(pos, dur)
        if getattr(self, "_sub_rule", None) is not None:
            self._apply_sub_rule(m)
        if self._ttx_pending:
            self._ttx_poll(m)
        played = pos
        if self._dvr is not None:
            pos = self._dvr_pos(pos)    # the app's own buffer keeps its time
        local_window = self._update_local_buffer(pos)
        self._update_nextup(float(pos or 0.0), float(dur or 0.0))
        self._chapters_poll(dur)           # once per stream (media/chapters.py)
        self._update_skip(float(pos or 0.0), float(dur or 0.0))
        # Freeze watchdog: mpv reports core-idle while it has nothing to render
        # (buffer starved / stream stalled). If that persists while we're not
        # paused, the stream has frozen - ask for a reconnect. Covers live too,
        # which returns below as non-seekable.
        try:
            idle = bool(m.core_idle) and self.current_url is not None
        except Exception:
            idle = False
        # Playing: whatever mpv event did not come, nothing is loading.
        if self._ld_phase is not None or self._ld_buffering:
            self._ld_poll(played is not None and self.current_url is not None
                          and not paused and not idle)
        if paused or not idle:
            self._stall_since = 0.0
        else:
            if not self._stall_since:
                self._stall_since = time.time()
            elif time.time() - self._stall_since > self.STALL_SECS:
                self._stall_since = 0.0
                if not (self._dvr is not None and self._dvr_on_stall()):
                    self.stalled.emit()
        if (not getattr(self, "_frame_told", True) and played is not None
                and self.current_url is not None and not paused and not idle):
            self._frame_told = True
            # A stream starts at 0: what it played before this poll is
            # taken off; a time far from 0 says nothing about that.
            try:
                ahead = float(played)
            except (TypeError, ValueError):
                ahead = 0.0
            self.first_frame.emit(ahead if 0.0 <= ahead <= 1.0 else 0.0)
            if getattr(m, "picture_refused", None) is True:
                self.picture_refused.emit()
        if self._dvr is not None and not getattr(self, "_contest_told", False):
            try:
                hit = bool(self._dvr.contested)
            except Exception:
                hit = False
            if hit:
                self._contest_told = True
                self.contested.emit()
        # Natural end-of-file: with keep-open=yes mpv pauses on the last frame
        # and flags eof-reached. Emit finished() once so the app can autoplay
        # the next episode. (Live streams never end, so this never fires there.)
        try:
            eof = bool(m.eof_reached) and self.current_url is not None
        except Exception:
            eof = False
        if eof and self._dvr is not None and self._dvr_on_eof():
            eof = False     # the app's own buffer goes on from the store
        if eof:
            if not self._eof_seen:
                self._eof_seen = True
                # The decisive line for "the queue stopped after one track":
                # if this never appears, mpv never reported end-of-file and
                # nothing downstream was ever asked to play the next one.
                log.info("eof reached: %s", url_for_log(self.current_url))
                self._tell_end()
        else:
            self._eof_seen = False
        if local_window is not None and self._seek_mode == "live":
            self._seekable = False
            self._hide_seek_overlay(force=True)
            if not self.fs_seek.dragging:
                self._local_fs_window = local_window
                self.fs_seek.setRange(0, max(1, int(self._dvr_span)))
                self.fs_seek.setValue(int(min(
                    self._dvr_span, max(0, (pos or 0) - local_window.start))))
            self.fs_time_lbl.setText(self.local_buffer_time.text())
            self.fs_end_lbl.clear()
            for widget in self._seek_widgets():
                widget.show()
            self._sync_fs_controls_width(True)
            return
        seekable = (bool(dur) and dur > 1
                    and self._seek_mode not in ("live", "timeline"))
        # In 'program' mode the bar is virtual and always present: scrubbing it
        # re-loads the archive, which briefly zeroes mpv's duration. Keep the
        # bar shown (with its known window) across that blip so it doesn't
        # collapse and re-stretch on every seek.
        program_bar = self._seek_mode == "program" and self._program_window > 1
        self._seekable = seekable or program_bar
        if not self._seekable:
            self._hide_seek_ui()
            self._sync_fs_controls_width(False)
            return
        # A picked catch-up programme: present the bar as the whole programme,
        # with the playhead at (base into the programme + position in the loaded
        # segment), even though the underlying archive stream keeps running to
        # live. Scrubbing this bar re-loads the archive (program_seek).
        if self._seek_mode == "program" and self._program_window > 1:
            dur = self._program_window
            pos = max(0.0, min(self._program_base + (pos or 0.0), dur))
            if self._program_to is not None and self._program_steps.isActive():
                pos = self._program_to[0]       # where the steps lead so far
        for slider, label, end in ((self.seek, self.time_lbl, self.end_lbl),
                                   (self.fs_seek, self.fs_time_lbl, self.fs_end_lbl)):
            label.setText(_format_time(pos))
            end.setText(_format_time(dur))
            if not slider.dragging:
                slider.setMaximum(int(dur))
                slider.setValue(int(pos or 0))
        for w in self._seek_widgets():
            w.show()
        if not self._fs_ui and not getattr(self, "_song_transport", False):
            self._show_seek_overlay()
        self._sync_fs_controls_width(True)

    def _sync_fs_controls_width(self, seek_shown: bool) -> None:
        """Keep the fullscreen control-bar width matched to whether the seek bar
        is showing. Without this the bar can stay full-width after the scrubber
        is hidden (a picked catch-up programme re-loads on each scrub, blanking
        the bar for a moment) - leaving a big empty stretch gap with the buttons
        flung to the edges."""
        if getattr(self, "_fs_seek_shown", None) == seek_shown:
            return
        self._fs_seek_shown = seek_shown
        if self._fs_ui and self.fs_controls.isVisible():
            self._place_overlay()

    def progress_percent(self) -> float:
        m = self.video.mpv
        if m is None:
            return 0.0
        try:
            dur = m.duration
            pos = m.playback_time
        except Exception:
            return 0.0
        if not dur:
            return 0.0
        return max(0.0, min(100.0, 100.0 * (pos or 0) / dur))

    # -- volume ----------------------------------------------------------------

    def _set_volume(self, value: int) -> None:
        # The level a stream starts at, shown (media/sound_output.py): not
        # the person's change.
        if getattr(self, "_vol_applying", False):
            return
        # Dragging the slider up while muted implicitly unmutes, so the slider
        # never lies about what you'll hear.
        if value > 0 and getattr(self, "_muted", False):
            self._muted = False
            self._apply_mute_icon()
        m = self.video.mpv
        if m is not None:
            try:
                m["volume"] = float(value)
                m["mute"] = getattr(self, "_muted", False)
            except Exception:
                pass
            self._quiet_output(m, reload=True)
        for s in (self.vol, self.fs_vol):
            if s.value() != value:
                s.blockSignals(True)
                s.setValue(value)
                s.blockSignals(False)
        # The general level, or the channel's own offset from it.
        self._volume_kept(int(value))

    def refresh_icons(self) -> None:
        """(Re)draw every control-button icon in the current theme's text
        colour. Called at construction and again when the theme changes so
        the icons stay legible in light and dark themes."""
        self._icon_color = P.get("text2", "#ECECF1")
        transport.style(self, P)
        for btn, name in self._icon_names.items():
            px = 25 if name in ("prev", "next", "back10", "forward30") else 20
            size = QSize(px, px)
            colour = ("#FF5C5C" if name == "record"
                      else "#F2B01E" if name == "rewind"   # amber timeshift
                      else "#F5F5FA" if self.fs_controls.isAncestorOf(btn) else self._icon_color)
            btn.setText("")
            btn.setIcon(_control_icon(name, colour, px))
            btn.setIconSize(size)
        # Reassert the pause/mute icons to match current state.
        transport.pause_icon(self, "play" if getattr(self, "_paused", False) else "pause", P)
        self._apply_mute_icon()
        if self._ld_overlay is not None:
            self._ld_overlay.update()  # it reads the palette as it draws
        self.sync_account_notice()

    def _apply_mute_icon(self) -> None:
        name = "mute" if getattr(self, "_muted", False) else "volume"
        self.mute_btn.setIcon(_control_icon(name, self._icon_color, 20))
        self.fs_mute_btn.setIcon(_control_icon(name, "#F5F5FA", 20))
        words = tr("mv_unmute") if getattr(self, "_muted", False) else tr("mv_mute")
        self.mute_btn.setAccessibleName(words)
        self.fs_mute_btn.setAccessibleName(words)

    def toggle_mute(self) -> None:
        self._muted = not self._muted
        # Make the volume sliders follow the mute state: drop to 0 while muted,
        # spring back to the previous level when unmuted. We move them without
        # emitting valueChanged so the real (pre-mute) volume isn't overwritten
        # in settings.
        if self._muted:
            self._vol_before_mute = self.vol.value()
            shown = 0
        else:
            shown = getattr(self, "_vol_before_mute", self.vol.value()) or 0
        for s in (self.vol, self.fs_vol):
            s.blockSignals(True)
            s.setValue(shown)
            s.blockSignals(False)
        m = self.video.mpv
        if m is not None:
            try:
                m["mute"] = self._muted
                # The sliders moved with their signals blocked, so _set_volume
                # never ran and mpv was never told the new level. Push it here:
                # a stream that STARTED while muted was handed the muted
                # slider's 0 as its volume, and clearing the mute flag does not
                # undo a zero volume - it stayed silent until the film was
                # restarted.
                m["volume"] = float(shown)
            except Exception:
                pass
            self._quiet_output(m, reload=True)
        self._apply_mute_icon()

    def _quiet_output(self, m, reload: bool) -> None:
        """While muted the player opens no sound output of its own for the
        next stream (mpv's null output keeps the time): a stream to the
        system's sound server for every channel, even muted, made it
        renegotiate, and another program's sound (Spotify) crackled at each
        change. Muting what plays now only mutes it - the output it has
        stays open: swapping it there (an ao-reload) restarted the sound,
        and the picture, kept in time by the sound, stalled for a moment.
        Unmuted, the system's own output again - *reload*: for the stream
        playing now, which a stream that started muted needs.

        What it set is its own (`_quiet_ao`, for the core it set it on):
        sharing the audio-only check's flag, every play read "not the
        output it set" and wrote the person's back as mpv's own choice -
        undoing macOS's (platform_macos.MAC_AO) on each stream."""
        want = QUIET_AO if getattr(self, "_muted", False) else ""
        now = getattr(self, "_quiet_ao", ("", None))
        if (now[0] if now[1] == id(m) else "") == want:
            return
        if want == QUIET_AO and reload and getattr(m, "path", None) is not None:
            return                       # muted now: mute alone, no reload
        try:
            if want == QUIET_AO:
                self._ao_user = ao_text(m["ao"])
            else:
                want = getattr(self, "_ao_user", "")
            aid = m.aid if reload else None
            m["ao"] = want
            self._quiet_ao = (QUIET_AO if want == QUIET_AO else "", id(m))
            if reload and m.path is not None:
                m.command("ao-reload")
                # A device that could not be opened drops the sound track;
                # the one picked comes back with the next output.
                if aid not in (None, False) and m.aid is False:
                    m.aid = aid
        except Exception as e:
            log.debug("sound output not switched: %s", e)

    # -- stream recording ------------------------------------------------------

    def start_stream_record(self, path: str) -> bool:
        # With the app's own buffer the recording reads the buffer: no
        # connection of its own, and a pause or a rewind leaves it whole.
        if self._dvr is not None and self._dvr_record(path):
            return True
        m = self.video.mpv
        if m is None:
            return False
        try:
            m["stream-record"] = path
            return True
        except Exception as e:
            log.error("stream-record failed: %s", e)
            return False

    def stop_stream_record(self) -> None:
        self._stop_buffer_record()
        m = self.video.mpv
        if m is None:
            return
        try:
            m["stream-record"] = ""
        except Exception:
            pass

    def stop(self) -> None:
        self._gl_forget()
        self.set_now_playing(None)
        self.ab_loop_stop()
        self._chapters_fresh()
        self._skip_fresh()
        self._thumbs_fresh()
        self._reset_stream_info()
        self._ao_reset()
        self._kw_stop()
        self._said_stop()
        self._ld_clear()
        self._ld_armed = (None, False)
        from . import second_subtitles
        second_subtitles.reset(self)
        self._ttx_reset()
        self._ttx_pending = False
        self._end_dvr(stopped=True)
        self._local_buffer_enabled = False
        self._local_buffer_ready = False
        self._local_buffer_hide_timer.stop()
        self._local_slider_window = self._local_fs_window = None
        self._live_lag.reset()
        self._dvr_live, self._live_ahead, self._dvr_span = True, 0.0, 0.0
        self._label_live_button()
        self.local_buffer_bar.hide()
        # Tell the main window first (while position/duration are still valid)
        # so it can remember this item as last-active and save its resume point.
        self.stopped.emit()
        # Flip the video pane to blank BEFORE telling mpv to stop. On Wayland
        # mpv's update_cb can fire once more after command("stop") is issued;
        # if we hadn't blanked yet, that callback would repaint with an mpv
        # context that libmpv has already begun tearing down and segfault the
        # whole app. Blanking first makes any late repaint a harmless clear.
        self.video.set_blank(True)
        # Flag "we are stopping" so the playback-error handler ignores the
        # aborted-playback messages libmpv fires while it winds the current
        # stream down - without this, a user-initiated stop shows a scary
        # "Stream error: loading failed" toast.
        self._stopping = True
        m = self.video.mpv
        if m is not None:
            # Disable mpv's video output too, so nothing at all renders back
            # through the render context - defeats the "stale last frame" and
            # "torn artefacts" the pane shows when only Qt clears the FBO.
            try:
                m["vid"] = "no"
            except Exception:
                pass
            # Clear the playlist and issue stop. (Feeding mpv a null: source
            # to force a black frame turned out to be wrong: mpv rejects it
            # and fires a "loading failed" error that the UI showed to the
            # user on every manual stop.)
            for cmd in (("playlist-clear",), ("stop",)):
                try:
                    m.command(*cmd)
                except Exception:
                    pass
        self.stop_stream_record()
        self.current_url = None
        self.title_lbl.setText("")
        self._center_hide_timer.stop()
        self.center_btn.hide()
        self._pos_timer.stop()
        self._hide_seek_ui()
        self._stats_overlay.hide()
        if self._stats_timer.isActive():
            self._stats_timer.stop()
            self.stats_shown.emit(False)
        self.live_badge.hide()
        self.speed_badge.hide()
        self._origin_sync()             # no stream: no pill (the window's to clear)
        self._speed_key = None          # the next play() starts at normal speed
        self._vol_chan = None           # a change now is the general level's
        self.ts_timeline.hide()
        self._sync_pause_label(True)
        self._mac_show_cursor()
        # Force several deferred repaints - the compositor sometimes ignores a
        # single update() while it's still animating the last mpv frame, and
        # any late mpv update_cb also just re-hits the blank branch.
        QTimer.singleShot(0, self.video.update)
        QTimer.singleShot(80, self.video.update)
        QTimer.singleShot(240, self.video.update)
        # Show the raster-painted black cover on top of the GL surface. This
        # is what actually makes the pane genuinely black on compositors
        # where paintGL's glClear alone isn't enough.
        self._blackout.setGeometry(self.video.geometry())
        self._blackout.show()
        self._blackout.raise_()

    def shutdown(self) -> None:
        self._stopping = True
        self._ld_clear()
        self.stop_stream_record()
        self.dvr_shutdown()
        self._pos_timer.stop()
        self._stats_timer.stop()
        self.video.shutdown()
