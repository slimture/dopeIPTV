"""MainWindow mixin: TV mode - the window as a 10-foot interface, run from
a remote.

On and off from the View menu, its key (Ctrl+Shift+T), ``--tv`` and
"Start in TV mode" (Settings > TV mode and remotes). On, the window fills the screen
with its own page (ui/tv_mode.py) in the central stack; a title plays
through the window's own path (play_live_channel, _start_playback - the
VPN guard, the connection count and the rest apply as everywhere), and
whatever starts a stream meanwhile - a screen here, the phone remote, a
command - brings the picture up full screen (the docked player's
fullscreen), with a big info bar on any key and channel up/down zapping.
Back over the picture goes back to the screen it came from (a number being
typed and the info bar go first), the stream going on behind the page with
Now playing above its tabs; Play, or OK on Now playing, returns to it. The
guide, search and options keys over the picture are a look at theirs: Back
there returns to the picture. Back goes on towards Home, and on Home asks
to leave TV mode - pressed again, it leaves. Stop stops the stream.

Keys come to one event filter while TV mode is on: every key without
Ctrl, Alt or Meta is TV mode's (a remote that acts as a keyboard, a CEC
remote the system turns into keys), mapped to the actions of
core/tv_input.py; a game controller and LIRC send the same actions from
their threads. A dialog or menu that opens keeps its keys: the actions of
a pad or LIRC become keys for it.

The phone remote, the remote API and Home Assistant turn it on and off and
press its keys through one method, tv_command - the pad's way in; while TV
mode is off only the player's own controls among those keys do anything.

A question the app asks while TV mode is on (_choice_dialog, a recording
that cannot start) is TV mode's own (_tv_ask): large, in a window of its
own over the full screen - never under it - answered with the arrows, OK
and Back from any of those inputs. Options' Record records what plays
through the player's record button's own path (_record_now: no connection
of its own), and asks before it stops it; while a recording runs a REC mark
sits over the picture.

TV mode is on exactly while ``_tv_on`` is: enter_tv_mode sets it, and
exit_tv_mode - the one way out - clears it and puts the window back as it
was (_Before: full screen or maximized, its geometry, the central page, the
panes' widths, the sidebar, the docked player's height, a pop-out). Every
way out goes there: Back on Home (asked once, then again), Options' Leave
TV mode, its key, the View menu, tv_command, the picture's own way out of
full screen (its button, a double click: TV mode is that full screen), and
the window manager taking full screen away. While it is on it holds the
central stack: what moves the window's own pages meanwhile (switch_mode,
a place) only changes where leaving lands (_tv_land_on).

Its page is drawn complete or not at all: from the moment TV mode is asked
until the window manager has made the window full screen, a plain curtain
in the theme's background stands in its place, and the page comes in laid
out at that size (_tv_hold_paint).
"""

from __future__ import annotations

import time
from typing import Any, NamedTuple

from PyQt6 import sip
from PyQt6.QtCore import QEvent, QObject, QRect, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QKeyEvent, QKeySequence, QWindow
from PyQt6.QtWidgets import QApplication, QWidget

from .mw_account_use import tell
from ..core import tv_input
from ..core.log import log
from ..core.stores import FAV_DEFAULT_GROUP
from ..i18n import tr
from . import playing_source

_K = Qt.Key
#: The keys TV mode takes, and what each does (digits: digit_<n>).
QT_KEYS: dict[Qt.Key, str] = {
    _K.Key_Up: "up", _K.Key_Down: "down", _K.Key_Left: "left", _K.Key_Right: "right",
    _K.Key_Return: "ok", _K.Key_Enter: "ok", _K.Key_Select: "ok",
    _K.Key_Escape: "back", _K.Key_Back: "back", _K.Key_Backspace: "back",
    _K.Key_Exit: "back",
    _K.Key_Menu: "menu", _K.Key_Option: "menu", _K.Key_Settings: "menu",
    _K.Key_TopMenu: "menu", _K.Key_C: "menu",
    _K.Key_Info: "info", _K.Key_I: "info",
    _K.Key_Guide: "guide", _K.Key_G: "guide",
    _K.Key_Home: "home", _K.Key_HomePage: "home", _K.Key_H: "home",
    _K.Key_Search: "search", _K.Key_Slash: "search",
    _K.Key_MediaTogglePlayPause: "play_pause", _K.Key_Space: "play_pause",
    _K.Key_P: "play_pause", _K.Key_MediaPlay: "play", _K.Key_Play: "play",
    _K.Key_MediaPause: "pause", _K.Key_Pause: "pause",
    _K.Key_MediaStop: "stop", _K.Key_Stop: "stop", _K.Key_X: "stop",
    _K.Key_ChannelUp: "ch_up", _K.Key_PageUp: "ch_up", _K.Key_MediaNext: "ch_up",
    _K.Key_ChannelDown: "ch_down", _K.Key_PageDown: "ch_down",
    _K.Key_MediaPrevious: "ch_down",
    _K.Key_VolumeUp: "vol_up", _K.Key_Plus: "vol_up", _K.Key_Equal: "vol_up",
    _K.Key_VolumeDown: "vol_down", _K.Key_Minus: "vol_down",
    _K.Key_VolumeMute: "mute", _K.Key_M: "mute", _K.Key_F8: "mute",
    _K.Key_Red: "red", _K.Key_F1: "red", _K.Key_Green: "green", _K.Key_F2: "green",
    _K.Key_Yellow: "yellow", _K.Key_F3: "yellow", _K.Key_Blue: "blue",
    _K.Key_F4: "blue",
    _K.Key_Favorites: "fav", _K.Key_AddFavorite: "fav",
    _K.Key_Subtitle: "subtitles", _K.Key_T: "subtitles",
    _K.Key_AudioCycleTrack: "audio", _K.Key_A: "audio",
    _K.Key_AudioForward: "fast_forward", _K.Key_Forward: "fast_forward",
    _K.Key_Period: "fast_forward", _K.Key_AudioRewind: "rewind",
    _K.Key_Comma: "rewind", _K.Key_L: "last",
}
#: An action as a key, for a dialog that opens while TV mode is on.
ACTION_KEYS: dict[str, Qt.Key] = {
    "up": _K.Key_Up, "down": _K.Key_Down, "left": _K.Key_Left,
    "right": _K.Key_Right, "ok": _K.Key_Return, "back": _K.Key_Escape,
    "menu": _K.Key_Menu, "play_pause": _K.Key_Space,
}
_HELD = (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier
         | Qt.KeyboardModifier.MetaModifier)
#: The media keys by the names the system's media controls use (mw_mpris).
_MEDIA_NAMES = {
    _K.Key_MediaTogglePlayPause: "playpause", _K.Key_MediaPlay: "play",
    _K.Key_MediaPause: "pause", _K.Key_MediaStop: "stop",
    _K.Key_MediaNext: "next", _K.Key_MediaPrevious: "previous"}
_SAME_PRESS_S = 0.35
#: How often it is looked whether something followed a title that ended, and
#: how many looks a next episode that is due gets (15 s).
FINISH_MS, FINISH_LOOKS = 2500, 5
#: How long a typed channel number waits for its next digit.
DIGITS_MS = 1500
#: The info bar's time on screen.
INFO_MS = 6000
_SLEEP_STEPS = (0, 15, 30, 45, 60, 90, 120)
#: How long a second Back on Home leaves TV mode after the first asked.
LEAVE_MS = 4000
#: The longest the page waits for the window to be full screen before it
#: is drawn anyway (a window manager that does not make it so).
REVEAL_MS = 900


def _sizes(sizes) -> list | None:
    """The panes' widths worth putting back: none from a splitter that was
    never laid out."""
    out = [int(x) for x in (sizes or [])]
    return out if sum(out) > 0 else None


class _Before(NamedTuple):
    """The window as it was before TV mode: what leaving it puts back."""
    fullscreen: bool
    maximized: bool
    geometry: QRect | None
    page: QWidget | None
    sizes: list | None          # the panes' widths (the splitter)
    collapsed: bool             # the sidebar as a rail
    auto_collapsed: bool
    player_height: int | None   # the docked player's height (its handle's)
    popped_out: bool            # the player in a window of its own


def key_action(key, modifiers) -> str | None:
    """The TV action of a key, or None (one held with Ctrl, Alt or Meta is
    the app's own shortcut)."""
    if modifiers & _HELD:
        return None
    try:
        k = Qt.Key(key)
    except ValueError:
        return None
    if _K.Key_0 <= k <= _K.Key_9:
        return f"digit_{int(k) - int(_K.Key_0)}"
    return QT_KEYS.get(k)


class _TvBridge(QObject):
    """Actions from the readers' threads, onto the window's."""
    action = pyqtSignal(str)


class _TvKeys(QObject):
    """The application's event filter while TV mode is on."""

    def __init__(self, window) -> None:
        super().__init__(window)
        self._w = window

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Qt's name
        t = event.type()
        if t in (QEvent.Type.WindowStateChange, QEvent.Type.Resize):
            w = self._w
            if obj is w and not sip.isdeleted(w) and w._tv_on:
                if t == QEvent.Type.Resize:
                    if w._tv_curtain_up():
                        QTimer.singleShot(0, w._tv_reveal_tick)   # full screen: the page now
                else:
                    w._tv_state_changed()
            return False
        if t not in (QEvent.Type.KeyPress, QEvent.Type.ShortcutOverride):
            return False
        w = self._w
        if sip.isdeleted(w) or not w._tv_on or not w._tv_takes(obj):
            return False
        return w._tv_key(event, t == QEvent.Type.ShortcutOverride)


class _TvMixin:
    """MainWindow mixin: TV mode on and off, its keys, inputs and picture."""

    _tv_on = False
    _tv_watching = False
    _tv_page = None
    _tv_info = None
    _tv_rec_mark = None
    _tv_filter: _TvKeys | None = None
    _tv_hub = None
    _tv_bridge: _TvBridge | None = None
    _tv_saved: _Before | None = None
    _tv_lineup: list | None = None
    _tv_gen = 0
    _tv_finished_gen = -1
    _tv_finish_looks = 0
    _tv_digits = ""
    _tv_wired = False
    _tv_leave_until = 0.0
    _tv_pad = ""                    # the pad TV mode was last run from ("" none)
    _tv_reveal_timer: QTimer | None = None
    _tv_reveal_by = 0.0
    _tv_shown = False               # its page drawn at least once since it was asked
    _pause_wake: QTimer | None = None   # gamescope: a paused picture drawn again (#51)
    _overlay_wake = None                # gamescope: drawn while Steam's menu is up (#53)
    _origin_keeper = None               # gamescope: every window at the corner (#60)
    _tv_restoring: _Before | None = None    # left, the window still on its way back
    _tv_sizes_later: list | None = None

    # -- on and off --------------------------------------------------------------------

    def toggle_tv_mode(self) -> None:
        if self._tv_on:
            self.exit_tv_mode()
        else:
            self.enter_tv_mode()

    def _maybe_start_tv_mode(self) -> None:
        """"Start in TV mode": once the window is up - not at a start the
        first-run guide comes to (no source yet: mw_onboarding's
        _welcome_due), even before it is shown or while it waits behind
        "Who's watching?", nor over it: the guide is used with the keys
        TV mode's filter would take."""
        if self.settings.value("tv_mode_start", "false") != "true":
            return
        due = getattr(self, "_welcome_due", None)
        if self._tv_guide_up() or (callable(due) and due()):
            log.info("tv mode: not at start - the first-run guide comes first")
            return
        self.enter_tv_mode()

    def _tv_before(self) -> _Before:
        """The window now, as leaving TV mode is to put it back."""
        pending = self._tv_restoring
        if pending is not None:
            # Left a moment ago, the window not back yet: as it was then.
            return pending
        handle = getattr(self, "_player_resize", None)
        height = getattr(handle, "_preferred", None) if handle is not None else None
        popped = getattr(self, "_popout_win", None) is not None
        collapsed = bool(getattr(self, "_sidebar_collapsed", False))
        auto = bool(getattr(self, "_auto_collapsed", False))
        if self._player_fs:
            # Watching full screen already: the window as it was before that,
            # its lists and the docked player beside them.
            return _Before(bool(getattr(self, "_was_fullscreen", False)),
                           bool(getattr(self, "_was_maximized", False)),
                           getattr(self, "_pre_fs_geo", None) or self.normalGeometry(),
                           None, _sizes(getattr(self, "_fs_splitter_sizes", None)),
                           collapsed, auto, height, popped)
        geo = self.normalGeometry() if (self.isMaximized() or self.isFullScreen()) \
            else self.geometry()
        return _Before(self.isFullScreen(), self.isMaximized(), QRect(geo),
                       self._center_stack.currentWidget(), _sizes(self._root.sizes()),
                       collapsed, auto, height, popped)

    def enter_tv_mode(self) -> None:
        if self._tv_on:
            return
        if self._tv_guide_up():
            # The first-run guide keeps the window: TV mode's key filter
            # would take its keys (ui/welcome.py).
            log.info("tv mode: not while the first-run guide is up")
            return
        from .tv_mode import TvPage
        log.info("tv mode: on")
        before = self._tv_before()
        self._tv_restoring = None
        self._settle_cancel()
        self._exit_popout_if_active()
        self._tv_saved = before
        if self._player_fs:
            self._was_fullscreen = True
            self.uncover(getattr(self, "_pre_fs_geo", None))    # macOS: its own, below
        self._tv_wire()
        page = self._tv_page
        if page is None or sip.isdeleted(page):
            page = self._tv_page = TvPage(self)
            self._center_stack.addWidget(page)
        # TV mode plays one thing at a time: the music beside a video ends.
        getattr(self, "_sm_end", lambda: None)()
        self._tv_on = True
        self._tv_watching = False
        self._tv_leave_until = 0.0
        self._tv_sync_action()
        if hasattr(self, "_donate_show"):
            self._donate_show()          # no asking in TV mode (mw_donate)
        self._hide_busy()
        picture = self._tv_has_picture()
        self._tv_shown = picture
        page.picture_back = False
        page.prepare(self._tv_screen_rect().size())
        if picture:
            # Straight to what plays: its page shown in between hid the
            # picture for a tenth of a second or two. Back shows Home.
            page.current = "home"
            self._tv_picture()
        else:
            # Its page is drawn once, complete, at the size of the screen.
            self._tv_hold_paint()
        self.menuBar().hide()
        if not self.isFullScreen():
            self.showFullScreen()
        app = QApplication.instance()
        if self._tv_filter is None:
            self._tv_filter = _TvKeys(self)
        app.installEventFilter(self._tv_filter)
        self._tv_inputs_start()
        if not picture:
            page.show_screen("home")
        self._tv_reveal_tick()
        self._events_tv_mode()
        if getattr(self, "_profile_picker", None) is not None \
                or getattr(self, "_profile_must_pick", False):
            # "Who's watching?" in TV mode's own style (mw_profiles).
            self._profile_close_picker()
            page.show_screen("profiles")

    def exit_tv_mode(self) -> None:
        """The one way out of TV mode: the window as it was before it."""
        if not self._tv_on:
            return
        log.info("tv mode: off")
        self._tv_on = False
        self._tv_release_paint()
        app = QApplication.instance()
        if self._tv_filter is not None:
            app.removeEventFilter(self._tv_filter)
        self._tv_inputs_stop()
        self._tv_hide_info()
        self._tv_rec_mark_sync()
        if self.player is not None:
            self.player.tv_over(None)
        if getattr(self, "_tv_digit_timer", None) is not None:
            self._tv_digit_timer.stop()
        self._tv_digits = ""
        self._tv_leave_until = 0.0
        self._tv_watching = False
        flash = getattr(self._tv_page, "flash_lbl", None)
        if isinstance(flash, QWidget) and not sip.isdeleted(flash):
            flash.hide()                # "Press Back again…" not there the next time
        before = self._tv_saved or _Before(False, False, None, None, None, False, False,
                                           None, False)
        self._tv_saved = None
        # The panes and the sidebar are put back once the window is: until
        # then its resizes are none of theirs.
        self._tv_restoring = before
        if self._player_fs:
            # The window's state is put back below, as it was before.
            self._was_fullscreen = True
            if before.sizes:
                self._fs_splitter_sizes = list(before.sizes)
            self._exit_player_fullscreen()
        page = before.page
        idx = self._center_stack.indexOf(page) if page is not None and not sip.isdeleted(page) \
            else -1
        self._center_stack.setCurrentIndex(idx if idx >= 0 and page is not self._tv_page else 0)
        self.menuBar().show()
        self._tv_sync_action()
        self._tv_window_back(before)
        self._events_tv_mode()
        if hasattr(self, "_donate_show"):
            self._donate_show()          # the heart back, if its week runs
        if getattr(self, "_profile_must_pick", False):
            # TV mode's "Who's watching?" was up for a profile's PIN: the
            # window's own picker again, never the profile without it.
            self.show_profile_picker()

    def _tv_window_back(self, before: _Before) -> None:
        """The window's own state as it was before TV mode, then - once the
        window manager has it there - the panes, the sidebar, the docked
        player and a pop-out."""
        if before.fullscreen:
            if not self.isFullScreen():
                self.showFullScreen()
            QTimer.singleShot(0, self._tv_restored)
            return
        if not self.isFullScreen() and self._tv_full_sized():
            # Qt let go of its full screen (a resize meanwhile) while the
            # window manager kept it: asked again, so that leaving it is
            # asked of the window manager at all.
            self.setWindowState(self.windowState() | Qt.WindowState.WindowFullScreen)
        if before.maximized:
            self.showMaximized()
            self._after_fullscreen_left(self._tv_restored)
        else:
            self.showNormal()
            self._restore_normal_geometry(before.geometry, then=self._tv_restored)

    def _tv_restored(self) -> None:
        """The window is back: what TV mode changed inside it, put back."""
        before, self._tv_restoring = self._tv_restoring, None
        if before is None or self._tv_on:
            return
        if before.collapsed != bool(getattr(self, "_sidebar_collapsed", False)):
            self._set_sidebar_collapsed(before.collapsed)
        self._auto_collapsed = before.auto_collapsed
        if before.sizes:
            if self._center_stack.currentIndex() == 0:
                self._root.setSizes(list(before.sizes))
            else:
                # Back on Home: the lists' panes get their widths when they
                # are shown again (hidden, the splitter has no width of its own).
                self._tv_sizes_later = list(before.sizes)
        if getattr(self, "_playing_group", None) == "live":
            # The list and the column at the channel zapped to in TV mode.
            self._pane_shows("live", str(self._playing_key), self._last_playback or {})
        handle = getattr(self, "_player_resize", None)
        if handle is not None and before.player_height:
            handle._preferred = before.player_height
            handle.apply_height()
        self._end_fs_exit()
        self._update_mid_compact()
        if before.popped_out and self._tv_has_picture() and self._popout_win is None:
            self._toggle_popout()

    def _tv_state_changed(self) -> None:
        """The window's state changed while TV mode is on: the window
        manager taking its full screen away (a key of its own, its menu)
        leaves TV mode - TV mode is that full screen - once it is sure."""
        if self._tv_shown and not self.isFullScreen() and not self.isMinimized():
            QTimer.singleShot(250, self._tv_check_state)

    def _tv_check_state(self) -> None:
        if self._tv_on and self._tv_shown and not self.isFullScreen() \
                and not self.isMinimized() and not self._tv_full_sized():
            log.info("tv mode: the window left full screen - TV mode ends")
            self.exit_tv_mode()

    def _tv_sync_action(self) -> None:
        """The View menu's entry checked while TV mode is on."""
        act = (getattr(self, "_menu_actions", None) or {}).get("tv_mode")
        if act is not None and act.isCheckable() and act.isChecked() != self._tv_on:
            act.setChecked(self._tv_on)

    def _tv_leave_key_text(self) -> str:
        """TV mode's key as this system writes it ("" when it has none)."""
        get = getattr(self, "shortcut_sequence", None)
        seq = get("tv_mode") if callable(get) else ""
        return QKeySequence(seq).toString(QKeySequence.SequenceFormat.NativeText) if seq else ""

    # -- the page drawn once, complete ---------------------------------------------------

    def _tv_screen_rect(self) -> QRect:
        scr = self.screen() or QApplication.primaryScreen()
        return scr.geometry() if scr is not None else QRect(0, 0, 1920, 1080)

    def _tv_full_sized(self) -> bool:
        return self.size() == self._tv_screen_rect().size()

    def _tv_hold_paint(self) -> None:
        """A plain curtain in the theme's background in the page's place
        until the window is full screen: the window manager makes it so a
        moment after it is asked (X11, Wayland), and the page shown meanwhile
        at the window's old size visibly folded into place. The window goes
        on drawing (the curtain) - nothing waits on a frame that never comes."""
        curtain = getattr(self, "_tv_curtain", None)
        if curtain is None or sip.isdeleted(curtain):
            curtain = self._tv_curtain = QWidget()
            curtain.setObjectName("TvCurtain")
            curtain.setAutoFillBackground(True)
            self._center_stack.addWidget(curtain)
        from .theme import P
        curtain.setStyleSheet(f"#TvCurtain {{ background: {P['bg']}; }}")
        if self._tv_reveal_timer is None:
            self._tv_reveal_timer = QTimer(self)
            self._tv_reveal_timer.setInterval(15)
            self._tv_reveal_timer.timeout.connect(self._tv_reveal_tick)
        self._tv_reveal_by = time.monotonic() + REVEAL_MS / 1000.0
        self._center_stack.setCurrentWidget(curtain)
        self._tv_reveal_timer.start()

    def _tv_curtain_up(self) -> bool:
        curtain = getattr(self, "_tv_curtain", None)
        return curtain is not None and self._center_stack.currentWidget() is curtain

    def _tv_reveal_tick(self) -> None:
        if not self._tv_curtain_up():
            if self._tv_reveal_timer is not None:
                self._tv_reveal_timer.stop()
            return
        if self._tv_full_sized() or time.monotonic() >= self._tv_reveal_by:
            self._tv_release_paint()

    def _tv_release_paint(self) -> None:
        """The page in place of the curtain - laid out first at the size the
        window has, so that it is drawn complete."""
        t = self._tv_reveal_timer
        if t is not None:
            t.stop()
        if not self._tv_curtain_up():
            return
        stack = self._center_stack
        page = self._tv_page
        if self._tv_on and page is not None and not sip.isdeleted(page):
            # The window's own layout first: the stack at the size it has now.
            QApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            page.prepare(stack.size())
            stack.setCurrentWidget(page)
            if not self._tv_watching:
                page.focus_into()
        else:
            stack.setCurrentIndex(0)
        self._tv_shown = True

    def _tv_land_on(self, target) -> bool:
        """While TV mode is on it holds the central stack: *target* (a page,
        or its index) becomes where leaving TV mode lands instead of being
        shown now. False when TV mode is off - the caller shows it."""
        if not self._tv_on:
            return False
        stack = self._center_stack
        page = stack.widget(target) if isinstance(target, int) else target
        before = self._tv_saved
        if before is not None and page is not None and page is not self._tv_page:
            self._tv_saved = before._replace(page=page)
        return True

    def _tv_player_left_fullscreen(self) -> None:
        """The picture's own way out of full screen - its button, a double
        click - in TV mode: TV mode is that full screen, so it ends."""
        log.info("tv mode: the picture left full screen")
        self.exit_tv_mode()

    def _tv_wire(self) -> None:
        if self._tv_wired:
            return
        self._tv_wired = True
        if self.player is not None:
            # finished is wired where the player is made (mw_build_detail),
            # ahead of what starts the next episode.
            self.player.stopped.connect(self._tv_player_stopped)
        self._center_stack.currentChanged.connect(self._tv_stack_changed)
        self._tv_digit_timer = QTimer(self)
        self._tv_digit_timer.setSingleShot(True)
        self._tv_digit_timer.timeout.connect(self._tv_digits_done)
        self._tv_info_timer = QTimer(self)
        self._tv_info_timer.setSingleShot(True)
        self._tv_info_timer.timeout.connect(self._tv_hide_info)
        self._tv_info_tick = QTimer(self)
        self._tv_info_tick.setInterval(1000)
        self._tv_info_tick.timeout.connect(self._tv_fill_info)

    def _tv_stack_changed(self, index: int) -> None:
        """The lists shown again after TV mode left them hidden (Home was
        in front): their panes' widths as before, before they are drawn -
        laid out first, so the splitter has its own width to divide."""
        sizes = self._tv_sizes_later
        if index == 0 and sizes and not self._tv_on:
            self._tv_sizes_later = None
            QApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self._root.setSizes(sizes)

    # -- the inputs ---------------------------------------------------------------------

    def _tv_inputs_start(self) -> None:
        if self.settings.value("tv_inputs", "true") != "true":
            return
        if self._tv_bridge is None:
            self._tv_bridge = _TvBridge(self)
            self._tv_bridge.action.connect(self._tv_from_reader)
        if self._tv_hub is None:
            self._tv_hub = tv_input.InputHub(self._tv_bridge.action.emit)
        try:
            running = self._tv_hub.start()
            if running:
                log.info("tv mode: reading %s", ", ".join(running))
        except Exception as e:
            log.warning("tv mode: inputs did not start: %s", e)

    def _tv_inputs_stop(self) -> None:
        if self._tv_hub is not None:
            self._tv_hub.stop()

    #: The action being handled is a pad's held direction repeated (#59).
    _tv_held = False

    def _tv_from_reader(self, action: str) -> None:
        """An action from a reader's thread: the pad it came from noted - the
        legend names that pad's buttons (#44) - and whether it is a held
        direction's repeat (#59), then as any other."""
        hub = self._tv_hub
        self._tv_pad_seen(str(getattr(hub, "last", "") or "") if hub is not None else "")
        self._tv_held = bool(getattr(hub, "repeat", False)) if hub is not None else False
        try:
            self._tv_input(action)
        finally:
            self._tv_held = False

    def _tv_pad_seen(self, family: str) -> None:
        """What TV mode was run from last: a pad of *family* names its own
        buttons for the colour keys on the page's legend and the info bar;
        a remote, the keyboard or the phone ("") the colour dots again."""
        if family not in tv_input.PADS:
            family = ""
        if family == self._tv_pad:
            return
        self._tv_pad = family
        page = self._tv_page
        legend = getattr(page, "legend", None) if page is not None else None
        if legend is not None and not sip.isdeleted(legend):
            legend.set_pad(tv_input.pad_labels(family))
        bar = self._tv_info
        if bar is not None and not sip.isdeleted(bar) and bar.isVisible():
            self._tv_fill_info()

    def _tv_input(self, action: str) -> None:
        """An action from a game controller or LIRC: TV mode's - or, while
        a dialog or menu is open, a key for it."""
        if not self._tv_on or action not in tv_input.ALL:
            return
        other = (QApplication.activeModalWidget() or QApplication.activePopupWidget())
        active = QApplication.activeWindow()
        if other is None and active is not None and active is not self:
            other = active
        if other is not None:
            take = getattr(other, "tv_action", None)
            if callable(take):
                # TV mode's own question (TvAsk): the action itself, wherever
                # the focus is.
                take(action)
                return
            key = ACTION_KEYS.get(action)
            target = QApplication.focusWidget() or other
            if key is not None and target is not None:
                for t in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
                    QApplication.postEvent(target, QKeyEvent(t, key, Qt.KeyboardModifier.NoModifier))
            return
        self._tv_action(action)

    # -- the phone remote, the remote API, Home Assistant ----------------------------------

    def _tv_guide_up(self) -> bool:
        """The first-run guide covers the window - or waits behind "Who's
        watching?" to come back (mw_onboarding's _welcome_waits): TV mode is
        not turned on under it either, or the guide would come up over TV
        mode, where no key reaches it."""
        if getattr(self, "_welcome_waits", None) is not None:
            return True
        guide = getattr(self, "_welcome", None)
        try:
            return guide is not None and guide.isVisible()
        except RuntimeError:            # deleted under us
            return False

    def tv_command(self, what: str, value: Any = None) -> dict[str, Any]:
        """TV mode asked from elsewhere - the phone remote, the remote API,
        Home Assistant: one way in for all of them. *what* "tv": on, off or
        toggle; "tv_key": one of TV mode's actions, as a pad's or LIRC's
        (_tv_input). ValueError for what it cannot take."""
        if what == "tv":
            mode = tv_input.switch_mode(value)
            if mode is None:
                raise ValueError('"mode" is on, off or toggle')
            if self._tv_guide_up() and mode != "off":
                raise ValueError("the first-run guide is open on the computer")
            on = not self._tv_on if mode == "toggle" else mode == "on"
            if on and not self._tv_on:
                self._come_forward()
                self.enter_tv_mode()
            elif not on and self._tv_on:
                self.exit_tv_mode()
            return {"ok": True, "tv_mode": self._tv_on}
        if what == "text":
            # Typed on the phone's own keyboard into the text entry TV mode
            # shows (its search), instead of its keyboard on screen.
            text = tv_input.entry_text(value)
            entry = self._tv_text_entry()
            if entry is None:
                return {"ok": False, "tv_mode": bool(self._tv_on)}
            entry.set_text(text)
            return {"ok": True, "tv_mode": True, "text": entry.query}
        if what != "tv_key":
            raise ValueError(f"unknown action: {what}")
        action = tv_input.remote_action(value)
        if action is None:
            raise ValueError('"action" is one of TV mode\'s keys: up, down, left, right, ok, '
                             'back, menu, red, green, yellow, blue, digit_0 to digit_9, ...')
        if self._tv_on:
            self._tv_pad_seen("")       # the phone's remote: the colour keys
            self._tv_input(action)
            return {"ok": True, "tv_mode": True}
        return {"ok": self._tv_off_key(action), "tv_mode": False}

    def _tv_text_entry(self):
        """The text entry TV mode shows now - its search screen, not under
        the picture - else None (the phone offers its keyboard while there
        is one)."""
        if not self._tv_on or self._tv_watching or self._tv_page is None:
            return None
        return self._tv_page.search_screen()

    def _tv_off_key(self, action: str) -> bool:
        """A TV key while TV mode is off: the player's own control where
        there is one (the media keys', channel up and down, the volume);
        the arrows, OK, the colours and the rest are ignored."""
        media = {"play_pause": "playpause", "play": "play", "pause": "pause", "stop": "stop"}
        if action in media:
            self._remote_media(media[action])
            return True
        if action in ("ch_up", "ch_down"):
            return bool(self._play_channel_step(1 if action == "ch_up" else -1))
        p = self.player
        if action not in ("vol_up", "vol_down", "mute") or p is None:
            return False
        if action == "mute":
            p.toggle_mute()
        else:
            p._nudge_volume(5 if action == "vol_up" else -5)
        return True

    def _tv_takes(self, obj) -> bool:
        """Whether a key sent to *obj* is TV mode's: one for this window,
        no dialog or menu open over it."""
        if (QApplication.activeModalWidget() is not None
                or QApplication.activePopupWidget() is not None):
            return False
        if isinstance(obj, QWidget):
            # Qt's own window(): TV mode's page and Home keep the main window
            # in an attribute of that name, and a key going up the parents
            # (any with Ctrl, Ctrl+Shift+T to leave) reached them and raised.
            return QWidget.window(obj) is self
        if isinstance(obj, QWindow):
            return obj is self.windowHandle()
        return False

    def _tv_key(self, event, override: bool) -> bool:
        """A key in TV mode: True when it is taken (all but those with
        Ctrl, Alt or Meta - the app's own one-key shortcuts would undo the
        layout)."""
        if event.modifiers() & _HELD:
            return False
        if override:
            event.accept()
            return True
        self._tv_pad_seen("")           # a keyboard, or a remote that is one
        search = (self._tv_page.search_screen()
                  if not self._tv_watching and self._tv_page is not None else None)
        if search is not None:
            # A real keyboard types into the search; its letters are not
            # the remote's shortcuts there.
            text = event.text()
            if event.key() == _K.Key_Backspace and search.delete():
                return True
            if len(text) == 1 and (text == " " or (text.isprintable() and not text.isspace())):
                search.type(text)
                return True
        action = key_action(event.key(), event.modifiers())
        if action is None:
            if self._tv_watching:
                self._tv_show_info()
            return True
        if event.isAutoRepeat() and action not in tv_input.REPEATABLE:
            return True
        if not self._tv_media_once(event.key()):
            return True
        self._tv_action(action)
        return True

    def _tv_media_once(self, key) -> bool:
        """A media key acts once: False when the system's media controls
        (mw_mpris) just did the same press - a desktop may send it both
        ways - and the press counted for them too."""
        name = _MEDIA_NAMES.get(key)
        if name is None:
            return True
        pressed = self.__dict__.setdefault("_media_pressed", {})
        k, now = self._media_press_key(name), time.monotonic()
        if now - pressed.get(k, 0.0) < _SAME_PRESS_S:
            return False
        pressed[k] = now
        return True

    # -- actions --------------------------------------------------------------------------

    def _tv_action(self, action: str) -> None:
        if not self._tv_on:
            return
        if action != "back" and getattr(self, "_tv_leave_until", 0.0):
            self._tv_leave_disarm()
        page = self._tv_page
        if page is not None and getattr(self, "_profile_locked", lambda: False)():
            # Who is watching first: a number, the volume or Play would
            # reach the profile behind the PIN; the page takes only the
            # profiles' tiles.
            page.handle(action)
            return
        if self._tv_watching:
            self._tv_watch_action(action)
            return
        n = tv_input.digit(action)
        if n is not None:
            self._tv_digit(n)
            return
        if action == "ok" and self._tv_digits:
            self._tv_digit_timer.stop()         # OK after a number: at once
            self._tv_digits_done()
            return
        if action in ("vol_up", "vol_down", "mute"):
            self._tv_volume(action)
            return
        if action in ("play", "play_pause") and self._tv_has_picture():
            self._tv_picture()
            return
        if action == "picture":
            # The phone's Now playing: the picture again, when there is one.
            if self._tv_has_picture():
                self._tv_picture()
            return
        if action in ("stop", "play", "play_pause", "pause") \
                and not self._stoppable() and self._media_cast() is not None:
            # Nothing plays here and a cast runs: its Stop and Pause are the
            # TV's, as the media keys' are while TV mode is off.
            self._remote_media({"play_pause": "playpause"}.get(action, action))
            return
        if action == "stop" and self._stoppable():
            # Also a channel waiting for the app's reconnect: it would come
            # back over the page by itself.
            self.player.stop_btn.click()
            return
        page = self._tv_page
        if page is not None:
            page.handle(action)

    def _tv_watch_action(self, action: str) -> None:
        p = self.player
        if p is None:
            return
        action = tv_input.OVER_PICTURE.get(action, action)     # a pad's shoulders (#49)
        said = getattr(p, "account_notice_key", None)
        if said is not None and not self._chan_buffer and said(action):
            return                  # the account's message is up: its buttons
        live = (getattr(self, "_last_playback", None) or {}).get("kind") == "live"
        n = tv_input.digit(action)
        if n is not None:
            if live:
                self._channel_digit(str(n), from_player=True)
            return
        if action in ("up", "ch_up", "down", "ch_down"):
            episode = getattr(self, "_playing_group", None) == "episode"
            if (live or episode) and self._tv_held:
                # A pad's held direction (#59) goes on through a list; over
                # the picture it changes the channel once - each channel a
                # stream opened, never one after another by itself.
                return
            if live:
                self._tv_zap(1 if action in ("up", "ch_up") else -1)
                return
            if episode and action in ("ch_up", "ch_down"):
                # An episode's channel keys: the one after and before it, as
                # the player's ◀ ▶ and the phone's keys (main_window._zap).
                self._advance_episode(1 if action == "ch_up" else -1)
                return
        elif action in ("left", "rewind", "right", "fast_forward"):
            p.arrow_scrub(action in ("left", "rewind"))
        elif action in ("ok", "info"):
            if action == "ok" and self._chan_buffer:
                self._channel_jump()            # OK after a number: at once
                return
            if action == "ok" and p.skip_offered() and p.skip_take():
                return                          # "Skip intro" (media/skip_intro.py)
            if action == "ok":
                # Its pill faded: back for the rest of the stretch, and OK
                # does what it always did - the next OK skips.
                p.skip_reveal()
            if self._tv_info is not None and self._tv_info.isVisible() and action == "ok":
                self._tv_hide_info()
                return
        elif action == "back":
            # Back is back, one step at a time: a number being typed, the
            # info bar, then the screen the picture came from - the stream
            # goes on behind it (Stop stops it).
            if self._chan_buffer:
                self._chan_timer.stop()
                self._chan_buffer = ""
                self._chan_entry_show("", 0)
            elif self._tv_info is not None and not sip.isdeleted(self._tv_info) \
                    and self._tv_info.isVisible():
                self._tv_hide_info()
            else:
                self._tv_browse()
            return
        elif action == "stop":
            self._tv_stop()
            return
        elif action in ("menu", "blue"):
            self._tv_browse("settings")
            return
        elif action in ("green", "guide"):
            self._tv_browse("guide")
            return
        elif action in ("yellow", "search"):
            self._tv_browse("search")
            return
        elif action == "home":
            self._tv_browse("home")
            return
        elif action in ("red", "fav"):
            it = self._playing_item if live else None
            if it is not None:
                self._tv_toggle_favorite(it)
        elif action == "play_pause":
            p.toggle_pause()
        elif action in ("play", "pause"):
            if bool(getattr(p, "_paused", False)) == (action == "play"):
                p.toggle_pause()
        elif action in ("subtitles", "audio"):
            self._tv_cycle_track(action)
            p.show_number_entry(self._tv_track_label(action), 2500)
        elif action in ("vol_up", "vol_down", "mute"):
            self._tv_volume(action)
        elif action == "last":
            self._last_channel()
            return
        self._tv_show_info()

    # -- the picture ------------------------------------------------------------------------

    def _tv_has_picture(self) -> bool:
        p = self.player
        return p is not None and p.current_url is not None

    def _tv_now_title(self) -> str:
        """What plays, for the Now playing tab: the channel and what is on
        it, or the title."""
        lp = getattr(self, "_last_playback", None) or {}
        p = self.player
        name = str(lp.get("title") or (p.title_lbl.text() if p is not None else "")
                   or "").strip()
        if lp.get("kind") == "live" and lp.get("item"):
            try:
                prog = self.xmltv.current_programme(lp["item"])
            except Exception:
                prog = None
            if prog and prog.get("title"):
                return f"{name} \u00b7 {prog['title']}" if name else str(prog["title"])
        return name

    def _tv_before_play(self) -> None:
        """TV mode, before a stream opens: the player's page shown first.
        Its video surface makes the player's core when it is first shown - behind
        TV mode's page it never was, play() was refused and the first stream
        from TV mode fell back to a window of its own behind the app.
        Shown in the picture's own layout (the docked full screen): the
        window's lists never come up behind TV mode for that moment."""
        if not self._tv_on:
            return
        p = self.player
        if p is None or getattr(p.video, "mpv", None) is not None:
            return
        self._tv_release_paint()
        # The player's page first, then its full screen, as _tv_picture
        # does: behind TV mode's page nothing on it is visible, so the full
        # screen hid none of what sits under the picture, and the first
        # stream played in a strip at the top. Nothing is drawn between the
        # two (no event loop turn before processEvents below).
        p.tv_over(self._tv_pointer, self._tv_info_top)
        if self._center_stack.currentIndex() != 0:
            self._center_stack.setCurrentIndex(0)
        if not self._player_fs:
            self._enter_docked_fullscreen()
        p.show()
        p.video.show()
        QApplication.processEvents()

    def _tv_refused(self) -> None:
        """The player could not start a stream in TV mode (_start_playback):
        said on TV mode's page, where it is seen - never the window's lists
        left behind it."""
        if not self._tv_on:
            return
        self._tv_browse()
        page = self._tv_page
        if page is not None:
            page.flash(tr("tv_play_refused"), 6000)

    def _tv_started(self, kind: str) -> None:
        """A stream started (_start_playback): in TV mode, the picture."""
        self._tv_gen += 1
        if self._tv_on:
            QTimer.singleShot(0, self._tv_picture)

    def _tv_picture(self) -> None:
        """What plays, full screen."""
        if not self._tv_on or not self._tv_has_picture():
            return
        self._tv_release_paint()
        self._tv_watching = True
        page = self._tv_page
        if page is not None:
            page.picture_back = False
        self.player.tv_over(self._tv_pointer, self._tv_info_top)
        if self._center_stack.currentIndex() != 0:
            self._center_stack.setCurrentIndex(0)
        if not self._player_fs:
            self._enter_docked_fullscreen()
        self.menuBar().hide()
        p = self.player
        p._hide_fs_ui()
        p.video.setFocus(Qt.FocusReason.OtherFocusReason)
        self._tv_show_info()
        self._tv_rec_mark_sync()
        self._tv_ended_behind()

    def _tv_ended_behind(self) -> None:
        """The channel ended while TV mode's page was in front of it: with no
        player on screen nothing opened it again (_reconnect_live - nobody
        was looking), and the player says its end only once, so the picture
        come back to stood still for good. Opened again now, as it would
        have been on the picture: once, and only what the player still shows
        (_conn_gave_up's mark), never with the reconnect off."""
        p = self.player
        try:
            if (p is None or not self._conn_player_dead(p) or not p.isVisible()
                    or not self._auto_reconnect_live()):
                return
            self._conn_dead = None
            log.info("tv mode: the channel ended behind its page - opened again")
            self._reconnect_live("eof")
        except Exception:
            log.debug("tv mode: the channel that ended not opened again", exc_info=True)

    def _tv_browse(self, screen: str | None = None) -> None:
        """TV mode's page again - what plays goes on behind it. With
        *screen* (the guide, search, options or Home key over the picture) a
        look at it: Back there returns to the picture. Without, Back from
        the picture: the screen it came from, and Back goes on from there
        towards Home and out."""
        if not self._tv_on:
            return
        was_watching = self._tv_watching
        self._tv_watching = False
        self._tv_hide_info()
        self._tv_rec_mark_sync()
        if self.player is not None:
            self.player.tv_over(None)
        if self._player_fs:
            self._was_fullscreen = True
            self._exit_player_fullscreen()
        self.menuBar().hide()
        page = self._tv_page
        if page is None:
            return
        page.picture_back = bool(screen) and was_watching
        self._center_stack.setCurrentWidget(page)
        if screen:
            page.show_screen(screen)
        else:
            page.show_screen(page.current or "home")
        page.refresh_now()

    def _tv_stop(self) -> None:
        """Stop over the picture (or a film's end): the stream stops - or,
        waiting for the app's reconnect, does not start again by itself -
        and the page comes back."""
        if self._stoppable():
            # The Stop button's own way: recordings in the player, the wake
            # lock, the scrobbles, the reconnect put off - all as a click does.
            self.player.stop_btn.click()
        self._tv_browse()

    def _tv_player_stopped(self) -> None:
        if self._tv_on and self._tv_watching:
            QTimer.singleShot(0, self._tv_after_stop)

    def _tv_after_stop(self) -> None:
        if self._tv_on and self._tv_watching and not self._tv_has_picture():
            self._tv_browse()

    def _tv_player_finished(self) -> None:
        """A film's or an episode's end: the next episode may follow (the
        window's own autoplay); if nothing does, back to the page."""
        last = getattr(self, "_last_playback", None) or {}
        if not self._tv_on or last.get("kind") == "live":
            return
        self._tv_finished_gen = self._tv_gen
        # The next episode may be slow to come - the home server asked for
        # it, its resume question on the screen - and Stop would call it off.
        due = (last.get("kind") == "episode" and self._autoplay_next_episode()
               and self._has_next_episode())
        self._tv_finish_looks = FINISH_LOOKS if due else 0
        QTimer.singleShot(FINISH_MS, self._tv_after_finish)

    def _tv_after_finish(self) -> None:
        if not (self._tv_on and self._tv_gen == self._tv_finished_gen and self._tv_watching):
            return
        asking = QApplication.activeModalWidget() is not None
        if asking or self._tv_finish_looks > 0:
            if not asking:
                self._tv_finish_looks -= 1
            QTimer.singleShot(FINISH_MS, self._tv_after_finish)
            return
        self._tv_stop()

    # -- the info bar --------------------------------------------------------------------------

    def _tv_show_info(self) -> None:
        p = self.player
        if p is None or not self._tv_watching:
            return
        if self._tv_info is None or sip.isdeleted(self._tv_info):
            from .tv_widgets import TvInfoBar
            self._tv_info = TvInfoBar(p)
        self._tv_fill_info()
        self._tv_info.place(p.rect())
        self._tv_info.show()
        self._tv_info.raise_()
        tell(self, "refresh")           # the account's message above it
        self._tv_info_timer.start(INFO_MS)
        self._tv_info_tick.start()

    def _tv_pointer(self) -> None:
        """The mouse moved over the picture: the info bar, as for a key."""
        bar = self._tv_info
        if bar is not None and not sip.isdeleted(bar) and bar.isVisible():
            self._tv_info_timer.start(INFO_MS)
        else:
            self._tv_show_info()

    def _tv_info_top(self) -> int:
        """Where the info bar begins, shown or not."""
        from .tv_widgets import TvInfoBar
        return TvInfoBar.rect_in(self.player.rect()).top()

    def _tv_hide_info(self) -> None:
        if getattr(self, "_tv_info_tick", None) is not None:
            self._tv_info_tick.stop()
        if self._tv_info is not None and not sip.isdeleted(self._tv_info):
            self._tv_info.hide()
            tell(self, "refresh")

    def tv_info(self) -> dict:
        """What the info bar says about what plays."""
        last = getattr(self, "_last_playback", None) or {}
        kind = last.get("kind")
        info: dict = {"name": last.get("title") or ""}
        p = self.player
        if kind == "live":
            it = self._playing_item or last.get("item") or {}
            info["name"] = it.get("name") or info["name"]
            info["num"] = it.get("num") or ""
            icon = it.get("stream_icon")
            if icon:
                pm = self.logos.cache.get(icon)
                if pm is None:
                    self.logos.get(icon, self._tv_logo_in)
                info["logo"] = pm
            try:
                # A guide in memory only - never loaded on this thread.
                if self.xmltv.is_loaded():
                    progs = self.xmltv.listings_for(it, 2) or []
                else:
                    progs = []
                    self._ensure_xmltv_loaded()
            except Exception:
                progs = []
            now = time.time()
            if getattr(self, "_playing_catchup", False) and getattr(self, "_ts_program_title", None):
                info["title"] = self._ts_program_title
            elif progs:
                from .tv_mode import programme_line
                cur = progs[0]
                start = float(cur.get("start_timestamp") or 0)
                stop = float(cur.get("stop_timestamp") or 0)
                info["title"] = programme_line(cur)
                info["when"] = (f"{time.strftime('%H:%M', time.localtime(start))}–"
                                f"{time.strftime('%H:%M', time.localtime(stop))}")
                if stop > start:
                    info["progress"] = max(0.0, min(1.0, (now - start) / (stop - start)))
                if len(progs) > 1:
                    nxt = progs[1]
                    info["next"] = tr("tv_next", time=time.strftime(
                        "%H:%M", time.localtime(float(nxt.get("start_timestamp") or 0))),
                        title=programme_line(nxt))
            else:
                info["title"] = tr("epg_no_guide_available")
        elif p is not None:
            pos, dur = p.playback_position(), p.playback_duration()
            if dur and dur > 0:
                info["when"] = f"{self._fmt_hms(pos)} / {self._fmt_hms(dur)}"
                info["progress"] = max(0.0, min(1.0, pos / dur))
            if getattr(p, "_paused", False):
                info["title"] = tr("tv_paused")
        return info

    def _tv_fill_info(self) -> None:
        bar = self._tv_info
        if bar is None or sip.isdeleted(bar):
            return
        page = self._tv_page
        legend = page.legend_labels() if page is not None else {}
        bar.set_info(self.tv_info(), legend, tv_input.pad_labels(self._tv_pad))
        if self.player is not None:
            bar.place(self.player.rect())

    def _tv_logo_in(self, _pm) -> None:
        if self._tv_watching:
            self._tv_fill_info()

    def _tv_guide_in(self) -> None:
        """The programme guide came in (main_window._load_guide): TV mode's
        screens and info bar say what is on."""
        page = getattr(self, "_tv_page", None)
        if page is not None and not sip.isdeleted(page):
            page.guide_in()
        if getattr(self, "_tv_watching", False):
            self._tv_fill_info()

    # -- what the keys do ------------------------------------------------------------------------

    def _tv_play_channel(self, it: dict, lineup: list | None = None) -> None:
        if lineup:
            self._tv_lineup = [c for c in lineup if c and c.get("stream_id") is not None]
        self.play_live_channel(it)

    def _tv_zap(self, step: int) -> None:
        """Channel up/down: the next in the list it was played from, else
        in the whole source."""
        cur = self._playing_item or (getattr(self, "_last_playback", None) or {}).get("item") or {}
        # The home server's channel that gave no picture, while the window
        # waits for it: the zapping goes on from there (mw_home_activity).
        anchor = self._hs_zap_anchor()
        sid = anchor if anchor is not None else str(cur.get("stream_id"))
        lineup = self._tv_lineup or []
        at = next((i for i, c in enumerate(lineup) if str(c.get("stream_id")) == sid), None)
        if at is not None and len(lineup) > 1:
            row = lineup[(at + step) % len(lineup)]
            if anchor is not None:
                self._hs_down_moved(row)
            self.play_live_channel(row)
            return
        self._play_channel_step(step)

    def _tv_play_movie(self, it: dict) -> None:
        sid = it.get("stream_id")
        ext = it.get("container_extension")
        if sid is not None and self._links_later(
                lambda: self.client.vod_url(sid, ext), lambda: self._tv_play_movie(it)):
            return
        url = self.client.vod_url(sid, ext) if sid is not None else it.get("_url")
        if not url:
            return
        self._current_key = self._item_key(it)
        # A downloaded film plays its file, as this film (mw_downloads).
        start = getattr(self, "_dl_start", self._start_playback)
        start(url, it.get("name") or it.get("title") or "dopeIPTV",
              it.get("stream_icon") or it.get("cover"), self._item_key(it), "movie", item=it)

    def _tv_play_continue(self, it: dict) -> None:
        if it.get("_kind") == "episode" and it.get("_series_ctx") is not None:
            self._play_continue_episode(it)
        else:
            self._tv_play_movie(it)

    def _tv_play_episode(self, ep: dict, series: dict, queue: list) -> None:
        """An episode, with the season after it queued for autoplay."""
        eid, ext = ep.get("id"), ep.get("container_extension")
        if eid is None:
            return
        if self._links_later(lambda: self.client.episode_url(eid, ext),
                             lambda: self._tv_play_episode(ep, series, queue)):
            return
        url = self.client.episode_url(eid, ext)
        if not url:
            return
        saved = self.series_ctx
        self.series_ctx = series
        try:
            self._ep_queue_override = list(queue)
            self._ep_index_override = next((i for i, e in enumerate(queue) if e is ep), -1)
            start = getattr(self, "_dl_start", self._start_playback)
            start(url, ep.get("name") or ep.get("title") or "dopeIPTV",
                  ep.get("stream_icon"), self._item_key(ep), "episode", item=ep)
        finally:
            self.series_ctx = saved
            # Taken by _start_playback, unless it turned back: never left
            # for the next episode played from elsewhere.
            self._ep_queue_override, self._ep_index_override = None, -1

    def _tv_toggle_favorite(self, it: dict) -> None:
        """The red key: a channel in or out of the favorites."""
        sid = it.get("stream_id")
        if sid is None or it.get("_kind") not in (None, "live"):
            return
        # A channel still playing from a source switched away from goes among
        # that source's own.
        origin = playing_source.source_for(self, it)
        favs = self._xs_fav_store(origin) if origin else self.favs
        if favs.is_favorite(sid):
            favs.remove(sid)
            text = tr("tv_fav_removed", name=it.get("name") or "")
        else:
            row = {k: it.get(k) for k in ("stream_id", "name", "stream_icon", "num",
                                          "epg_channel_id", "category_id", "tv_archive",
                                          "tv_archive_duration") if it.get(k) is not None}
            favs.add(FAV_DEFAULT_GROUP, row)
            text = tr("tv_fav_added", name=it.get("name") or "")
        self._tv_say(text)

    def _tv_say(self, text: str, ms: int = 2000) -> None:
        if self._tv_watching and self.player is not None:
            self.player.show_number_entry(text, ms)
        elif self._tv_page is not None:
            self._tv_page.flash(text, ms)

    def _tv_back_at_home(self) -> None:
        """Back on Home, with nothing further back: the first asks, a second
        within a few seconds leaves TV mode - so Back always leads out, and
        never by one press too many. Started in TV mode, TV mode is the app
        (a TV box run from a controller, #45): Back never leaves it, it only
        says where the way out is (_tv_stays)."""
        if self._tv_stays():
            page = self._tv_page
            if page is not None:
                page.flash(self._tv_way_out(), LEAVE_MS)
            return
        now = time.monotonic()
        if self._tv_leave_until and now < self._tv_leave_until:
            self.exit_tv_mode()
            return
        self._tv_leave_until = now + LEAVE_MS / 1000.0
        page = self._tv_page
        if page is not None:
            page.flash(tr("tv_leave_again"), LEAVE_MS)

    def _tv_stays(self) -> bool:
        """Whether Back leaves TV mode alone: with Start in TV mode on, it is
        left only on purpose - Options' Leave TV mode, its key, the View
        menu."""
        s = getattr(self, "settings", None)
        try:
            return s is not None and str(s.value("tv_mode_start", "false")) == "true"
        except Exception:
            return False

    @staticmethod
    def _tv_way_out() -> str:
        """"Options → Leave TV mode", in the page's own words and direction."""
        from ..i18n import is_rtl
        return f" {'←' if is_rtl() else '→'} ".join((tr("tv_options"), tr("tv_exit")))

    def _tv_leave_disarm(self) -> None:
        self._tv_leave_until = 0.0
        flash = getattr(self._tv_page, "flash_lbl", None)
        if isinstance(flash, QWidget) and not sip.isdeleted(flash) \
                and flash.text() == tr("tv_leave_again"):
            flash.hide()

    def _tv_digit(self, n: int) -> None:
        """A number typed on the page: the channel with it, after a pause."""
        self._tv_digits = (self._tv_digits + str(n))[:5]
        self._tv_say(self._tv_digits, DIGITS_MS + 800)
        self._tv_digit_timer.start(DIGITS_MS)

    def _tv_digits_done(self) -> None:
        buf, self._tv_digits = self._tv_digits, ""
        if buf and self._tv_on:
            self._tv_lineup = None
            self._play_channel_number(int(buf))

    def _tv_volume(self, action: str) -> None:
        p = self.player
        if p is None or p.current_url is None:
            return
        if action == "mute":
            p.toggle_mute()
            self._tv_say(tr("tv_muted") if getattr(p, "_muted", False)
                         else tr("tv_volume", n=p.vol.value()))
            return
        p._nudge_volume(5 if action == "vol_up" else -5)
        self._tv_say(tr("tv_volume", n=p.vol.value()), 1200)

    # -- sound, subtitles, sleep ------------------------------------------------------------------------

    def _tv_tracks(self, kind: str) -> list[dict]:
        p = self.player
        m = p.video.mpv if p is not None else None
        want = "audio" if kind == "audio" else "sub"
        try:
            tracks = [t for t in (m.track_list or []) if t.get("type") == want] if m else []
            if want == "sub":
                from ..media.second_subtitles import primary_only
                return primary_only(m, tracks)
            return tracks
        except Exception:
            return []

    @staticmethod
    def _tv_track_name(t: dict) -> str:
        from ..core import teletext_subs
        choice = teletext_subs.choice(t)
        if choice is not None:
            # Teletext and DVB subtitles by language, as the player's menu.
            from ..media.teletext_subs import choice_label
            return choice_label(choice)
        from ..media.tracks import shown_title
        label = " ".join(x for x in (t.get("lang") or "", shown_title(t)) if x).strip()
        return label or tr("player_track_n", n=t.get("id"))

    def _tv_subs_shown(self) -> bool:
        p = self.player
        m = p.video.mpv if p is not None else None
        try:
            return bool(m["sub-visibility"]) if m else False
        except Exception:
            return True

    def _tv_track_label(self, kind: str) -> str:
        tracks = self._tv_tracks(kind)
        sel = next((t for t in tracks if t.get("selected")), None)
        if kind != "audio" and (sel is None or not self._tv_subs_shown()):
            return tr("opt_off")
        if sel is None:
            return tr("opt_no_audio_tracks") if not tracks else self._tv_track_name(tracks[0])
        return self._tv_track_name(sel)

    def _tv_cycle_track(self, kind: str) -> None:
        """The next audio track, or subtitles: off, each track, off."""
        p = self.player
        tracks = self._tv_tracks(kind)
        if p is None or not tracks:
            return
        ids = [t.get("id") for t in tracks]
        sel = next((t.get("id") for t in tracks if t.get("selected")), None)
        if kind == "audio":
            at = ids.index(sel) if sel in ids else -1
            p._pick_track("aid", ids[(at + 1) % len(ids)])
            return
        if sel is None or not self._tv_subs_shown():
            p._pick_track("sid", ids[0])
            return
        at = ids.index(sel)
        p._pick_track("sid", ids[at + 1] if at + 1 < len(ids) else "no")

    def _tv_sleep_minutes(self) -> int:
        p = self.player
        if p is None or not p._sleep_timer.isActive():
            return 0
        return max(1, int(round((p._sleep_deadline - time.monotonic()) / 60)))

    def _tv_set_sleep(self, minutes: int) -> None:
        if self.player is not None:
            self.player._start_sleep_timer(int(minutes))

    # -- recording ------------------------------------------------------------------------------

    def _tv_holds_picture(self) -> bool:
        """TV mode's page in front of what plays (Back from the picture, a
        look at a screen): the docked player hidden behind it, its stream
        going on - still what the player shows, so recording it takes that
        stream (mw_recording's _record_now, mw_phone_rec's Record)."""
        return bool(self._tv_on and not self._tv_watching and self._tv_has_picture())

    def _tv_rec_item(self) -> dict | None:
        """The live channel Options' Record records: what the docked player
        plays now, by the player's record button's own test (the phone's
        Record's, _phone_rec_item) - None while nothing live plays."""
        find = getattr(self, "_phone_rec_item", None)
        return find() if callable(find) else None

    def _tv_rec_job(self) -> dict | None:
        """The recording of what plays running now - the player's own
        (Record's, the record menu's, a scheduled one riding it) - or None."""
        jobs = list(getattr(getattr(self, "rec", None), "jobs", None) or [])
        # One this window records of it on the server (mw_rec_now_server).
        live = getattr(self, "_rnow_live", None)
        jobs += live() if callable(live) else []
        return next((j for j in jobs if j.get("status") == "recording" and j.get("inplayer")),
                    None)

    def _tv_rec_tile(self) -> tuple[str, str, bool]:
        """Options' Record tile: its words, what it records, and whether it
        can be pressed."""
        job = self._tv_rec_job()
        if job is not None:
            began = float(job.get("start") or 0) or time.time()
            mins = max(0, int((time.time() - began) // 60))
            return (f"{tr('rec_stop_recording')} · {tr('opt_minutes', n=mins)}",
                    str(job.get("title") or ""), True)
        it = self._tv_rec_item()
        if it is not None:
            return tr("rec_record"), str(self.channel_display_name(it) or ""), True
        return tr("rec_record"), tr("tv_rec_live_only"), False

    def _tv_record(self) -> None:
        """Options' Record: what plays recorded through the player's record
        button's own path (_record_now, until stopped: from its rewind
        buffer or its stream, no connection of its own) - its questions
        asked as TV mode asks them (_choice_dialog, _rec_warn: _tv_ask).
        While that recording runs: asked first, then stopped as the record
        menu stops it."""
        if not self._tv_on:
            return
        job = self._tv_rec_job()
        if job is not None:
            title = str(job.get("title") or "")
            # As the phone asks it: "Stop recording SVT1?", Stop recording or Cancel.
            idx = self._tv_ask(tr("phone_rec_stop_ask", title=title), "",
                               [(tr("rec_stop_recording"), "danger"), (tr("common_cancel"), "normal")])
            if idx == 0 and job.get("status") == "recording":
                log.info("tv mode: the recording of what plays stopped from Options")
                if job.get("server"):
                    self._rnow_stop(str(job["id"]))
                else:
                    self.rec.cancel(job["id"])
        else:
            it = self._tv_rec_item()
            if it is not None:
                self._record_now(it, None)
        self._tv_rec_changed()

    def _tv_rec_changed(self) -> None:
        """The recordings changed (_recordings_changed), or Record was
        pressed: Options' Record and the REC mark over the picture say so."""
        if not self._tv_on:
            return
        self._tv_rec_mark_sync()
        page = self._tv_page
        if page is None or sip.isdeleted(page):
            return
        scr = page.screens.get("settings")
        if scr is not None and not sip.isdeleted(scr) and hasattr(scr, "refresh_rec"):
            scr.refresh_rec()

    def _tv_whisper_changed(self) -> None:
        """Subtitles from the sound began, moved on or ended
        (ui/mw_whisper.py): Options' tile says so while it shows."""
        if not self._tv_on:
            return
        page = self._tv_page
        if page is None or sip.isdeleted(page):
            return
        scr = page.screens.get("settings")
        if scr is not None and not sip.isdeleted(scr) and hasattr(scr, "refresh_whisper"):
            scr.refresh_whisper()

    def _tv_rec_mark_sync(self) -> None:
        """The REC mark over the picture while TV mode shows it and a
        recording runs; hidden otherwise."""
        p = self.player
        rec = getattr(self, "rec", None)
        live = getattr(self, "_rnow_live", None)
        there = bool(callable(live) and live())
        on = bool(self._tv_on and self._tv_watching and p is not None and rec is not None
                  and (rec.active_count() > 0 or there))
        mark = self._tv_rec_mark
        if mark is not None and sip.isdeleted(mark):
            mark = self._tv_rec_mark = None
        if mark is None:
            if not on:
                return
            from .tv_widgets import TvRecMark
            mark = self._tv_rec_mark = TvRecMark(p)
        if on:
            mark.place()
            mark.show()
            mark.raise_()
        else:
            mark.hide()

    # -- the app's questions, as TV mode asks them ----------------------------------------------

    def _tv_ask(self, title: str, message: str, options: list,
                dont_ask_setting: str | None = None,
                until: float | None = None, stay=None, *, session_check=None) -> int | None:
        """A question while TV mode is on (_choice_dialog's, Record's), as
        TV mode shows it (tv_widgets.TvAsk): large, over its full screen in
        a window of its own, answered with the arrows, OK and Back - the
        keyboard's, a pad's, LIRC's and the phone's alike (_tv_input). The
        same words and choices; Back is no answer, as closing the window
        is; a "Don't show this again" turned on stores its key; *until* and
        *stay* as _choice_dialog's."""
        from .tv_widgets import TvAsk
        d = TvAsk(self, title, message, list(options),
                  dont=session_check[0] if session_check else bool(dont_ask_setting))
        # A question that waits for nobody closes by itself (_rec_win_ask).
        from .mw_recording import close_unanswered
        close_unanswered(d, until, stay)
        idx: int | None = None
        try:
            d.exec()
            idx = d.chosen
            if idx is not None and d.dont_on:
                if session_check:
                    session_check[1]()
                elif dont_ask_setting:
                    self.settings.setValue(dont_ask_setting, "true")
        finally:
            d.deleteLater()
        return idx

    def _tv_tell(self, title: str, text: str) -> None:
        """What the app would say in a box (_rec_warn), as TV mode asks:
        the words, and OK."""
        self._tv_ask(title, text, [(tr("common_ok"), "primary")])

    # -- Settings > TV mode and remotes ------------------------------------------------------------

    @staticmethod
    def tv_inputs_text() -> str:
        """The remotes and controllers TV mode finds here, in words."""
        found = tv_input.detect()
        parts = [tr("tv_input_keys")]
        if found.get("lirc"):
            parts.append(tr("tv_input_lirc", path=found["lirc"]))
        pads = found.get("pads") or []
        for name, _path, readable in pads:
            parts.append(tr("tv_input_pad", name=name) if readable
                         else tr("tv_input_pad_locked", name=name))
        if found.get("sdl"):
            parts.append(tr("tv_input_sdl"))
        elif not pads:
            parts.append(tr("tv_input_no_pad"))
        return " · ".join(parts)

    def _gamescope_paused(self, paused: bool) -> None:
        """Under gamescope a paused picture is drawn again once a second (#51),
        as TV mode's page draws its clock (#50): gamescope hands Steam's menu
        to the screen only with a frame the app draws, and a paused picture
        draws none - the Xbox button's menu waited until something changed.
        Nowhere else, and only while it is paused. It stays beside #53's
        drawing from Leave to Enter (ui/gamescope_wake.py): with Steam's
        input focus stuck on its own window no Leave comes, and this alone
        brings the menu up."""
        timer = self._pause_wake
        if not paused:
            if timer is not None:
                timer.stop()
            return
        from .tv_mode import WAKE_MS, under_gamescope
        if not under_gamescope():
            return
        if timer is None:
            timer = QTimer(self)
            timer.setInterval(WAKE_MS)
            timer.timeout.connect(self._gamescope_wake)
            self._pause_wake = timer
        timer.start()

    def _gamescope_wake(self) -> None:
        """The paused picture drawn again - its last frame, by the surface that
        draws it (its own thread or the window's); the wake stops once nothing
        is paused any more."""
        video = self._gamescope_paused_video()
        if video is None:
            if self._pause_wake is not None:
                self._pause_wake.stop()
            return
        video.update()

    def _gamescope_paused_video(self):
        """The player's picture while it is paused on a stream, else None."""
        p = getattr(self, "player", None)
        if p is None or not getattr(p, "_paused", False) or getattr(p, "current_url", None) is None:
            return None
        return getattr(p, "video", None)

    def _gamescope_arm(self) -> None:
        """Under gamescope the window draws while Steam's menu is up - from
        the pointer leaving the window to its coming back (#53,
        ui/gamescope_wake.py) - and every window is kept at the screen's
        corner, where gamescope composites it, so the pointer lines up with
        what is under it (#60, ui/gamescope_origin.py). Nowhere else."""
        from .tv_mode import under_gamescope
        if not under_gamescope() or self._overlay_wake is not None:
            return
        from .gamescope_origin import OriginKeeper
        from .gamescope_wake import OverlayWake
        self._origin_keeper = OriginKeeper(self)
        self._origin_keeper.install()
        self._overlay_wake = OverlayWake(self, paused_video=self._gamescope_paused_video)
        self._overlay_wake.watch(self)
