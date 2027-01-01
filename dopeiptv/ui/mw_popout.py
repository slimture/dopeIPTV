"""Detached-player ("pop out") mixin for MainWindow.

Moves the *existing* embedded player widget into its own top-level window and
back, so the video can live on a second screen while the main window stays
fully usable for browsing. Because it reparents the one real player (rather
than spawning a second one), every signal, control and playback-state stays
connected - the playback path is untouched. It reuses the same OpenGL
render-API surface the docked player uses, so it behaves the same on Linux,
macOS and Windows.

Right-clicking the detached video offers: keep it above other windows
(replaces the old PiP always-on-top), hide the title bar (then drag the video
itself to move it), or dock it back. Escape leaves the pop-out's fullscreen.

Kept out of main_window.py to keep that file lean.
"""
from __future__ import annotations

import sys
import time

from PyQt6.QtCore import QEvent, QRect, QSize, Qt, QTimer
from PyQt6.QtGui import QGuiApplication
from PyQt6.QtWidgets import (
    QApplication, QMenu, QPushButton, QVBoxLayout, QWidget)

from ..core.log import log
from ..i18n import tr
from ..media.video_thread import WindowChanges
from .widgets import (
    submenu,
    drag_frameless_resize, frameless_resize_edges, popup_menu_over_video,
    resize_edge_cursor, start_frameless_resize)


def _use_mirror_popout() -> bool:
    """Whether to render the pop-out via a MIRROR surface instead of
    reparenting the real GL widget.

    macOS shares GL contexts across top-levels and cannot reparent a
    QOpenGLWidget between windows without the picture freezing on a stale
    layer, so it takes the (GL cross-context) mirror path. On Linux, modern
    Qt/Mesa never presents GL content in a second top-level window AT ALL - a
    reparented QOpenGLWidget (X11 and Wayland), a second QOpenGLWidget and a
    native QOpenGLWindow subsurface all rendered "successfully" and showed
    black on real hardware - so Linux mirrors too, by default via the RASTER
    mirror (offscreen render in the docked context + CPU blit; see
    _RasterMirror).

    Windows is deliberately NOT here, and reparents instead. It has neither
    defect: moving a QOpenGLWidget between windows is ordinary there, and that
    was the only path Windows used until 1.2.0 put it on the macOS mirror - a
    release that shipped saying Windows pop-out was experimental and not
    sufficiently tested. It was not: the GL mirror drew the picture upside down
    and then black, and the raster mirror managed one frame and froze. Both are
    workarounds for problems Windows does not have.
    """
    return sys.platform == "darwin" or sys.platform.startswith("linux")


class CoversScreen(WindowChanges):
    """A window that can be the whole screen in one step, on macOS: the main
    window with the picture full screen, and the pop-out. None of macOS's own
    full screen, whose animation draws the picture out of shape on its way to
    a space of its own. The Dock and the menu bar step aside while it is up;
    a notch stays outside the picture."""

    _covers = False
    _cover_told: tuple = ()             # the screen's signals, while it covers one
    _level: int | None = None           # what it was on, above the others
    _frame: int | None = None           # its title bar and edges, while they are away
    _shadow: bool | None = None         # whether it had one, while it is away

    def cover_screen(self, screen) -> bool:
        """The whole of *screen*, before the window is shown or as it is.
        False, and nothing changed, where its title bar cannot be taken away."""
        from ..core import platform_macos as mac
        from ..media.video_thread import window_change
        view = int(self.winId())
        with window_change():
            if not self.windowFlags() & Qt.WindowType.FramelessWindowHint:
                self._frame = mac.frame_away(view)
                if self._frame is None:
                    return False
            self._covers = True
            self._shadow = mac.window_shadow(view, False)
            mac.screen_to_itself(True)
            self.setGeometry(screen.geometry())
        mac.follow_pointer(view)
        if self.windowFlags() & Qt.WindowType.WindowStaysOnTopHint:
            # Above the others and the whole screen, no other app could be
            # brought up over it.
            self._level = mac.set_window_level(view)
        self._fit_screen()
        self._cover_told = (self.windowHandle().screenChanged, screen.geometryChanged,
                            screen.availableGeometryChanged)
        for changed in self._cover_told:
            changed.connect(self._fit_screen)
        return True

    def _fit_screen(self, *_what) -> None:
        """On its screen whole, also when the screen changed its size or was
        unplugged."""
        screen = self.screen()
        if not self._covers or screen is None:
            return
        from ..core.platform_macos import notch_height
        self._cover_inset(notch_height(screen.name()))
        if self.geometry() != screen.geometry():
            self.setGeometry(screen.geometry())

    def _cover_inset(self, top: int) -> None:
        """The notch's height left out at the top, 0 for none."""
        self.layout().setContentsMargins(0, top, 0, 0)

    def uncover(self, geometry: QRect | None = None) -> None:
        """No longer the whole screen: a window at *geometry*, or on its way
        out."""
        if not self._covers:
            return
        from ..core import platform_macos as mac
        from ..media.video_thread import window_change
        self._covers = False
        for changed in self._cover_told:
            try:
                changed.disconnect(self._fit_screen)
            except (TypeError, RuntimeError):
                pass                        # a screen unplugged since
        self._cover_told = ()
        if geometry is not None:
            self._cover_inset(0)
            with window_change():
                if self._frame is not None:
                    mac.frame_back(int(self.winId()), self._frame)
                if self._shadow:
                    mac.window_shadow(int(self.winId()), True)
                self.setGeometry(geometry)
            mac.follow_pointer(int(self.winId()))
            if self._level is not None:
                mac.set_window_level(int(self.winId()), self._level)
        self._level = self._frame = self._shadow = None
        mac.screen_to_itself(False)

    def isFullScreen(self) -> bool:         # noqa: N802 - Qt's
        return self._covers or super().isFullScreen()  # type: ignore[misc]


class _PopoutWindow(CoversScreen, QWidget):
    """Top-level host for the detached player.

    Closing it (window X) doesn't destroy the shared player - it hands control
    back to the owner so the widget is reparented into the main window first.
    Escape leaves fullscreen (the exit shortcut lives on the main window, which
    isn't focused while this window is up)."""

    def __init__(self, owner) -> None:
        super().__init__()
        self._owner = owner
        self.setObjectName("PopoutWindow")
        self.setStyleSheet("#PopoutWindow { background:#000000; }")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self._resize_state = None
        self._edge_drag_active = False
        self._edge_cursor_widget = None
        self._resize_grabber = None
        # Windows reparents the player, bypassing the mirror's edge handlers.
        if not _use_mirror_popout():
            QApplication.instance().installEventFilter(self)

    def _clear_edge_cursor(self) -> None:
        widget = self._edge_cursor_widget
        if widget is not None:
            try:
                widget.unsetCursor()
            except RuntimeError:
                pass
        self._edge_cursor_widget = None
        self._owner._popout_edge_cursor = False

    def _finish_edge_drag(self) -> None:
        if self._resize_grabber is not None:
            self._resize_grabber.releaseMouse()
            self._resize_grabber = None
        self._edge_drag_active = False
        self._resize_state = None
        player = getattr(self._owner, "player", None)
        if player is not None:
            player._reveal_popout_bar()
            player._reveal_local_buffer()

    def eventFilter(self, obj, event) -> bool:
        # Qt's own window(): TV mode's page and Home keep the main window in
        # an attribute of that name - called, it raised for every event they got.
        if not isinstance(obj, QWidget) or QWidget.window(obj) is not self:
            return False
        kind = event.type()
        if kind == QEvent.Type.MouseButtonRelease and self._edge_drag_active:
            self._finish_edge_drag()
            event.accept()
            return True
        if kind not in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseMove):
            if kind == QEvent.Type.Leave and not self._edge_drag_active:
                self._clear_edge_cursor()
            return False
        gpos = event.globalPosition().toPoint()
        if kind == QEvent.Type.MouseMove and self._edge_drag_active:
            if event.buttons() & Qt.MouseButton.LeftButton:
                drag_frameless_resize(self, self._resize_state, gpos)
                event.accept()
                return True
            self._finish_edge_drag()
        edges = frameless_resize_edges(self, gpos)
        if not edges:
            self._clear_edge_cursor()
            return False
        self._owner._popout_cursor_activity()
        if self._edge_cursor_widget is not obj:
            self._clear_edge_cursor()
        self._edge_cursor_widget = obj
        obj.setCursor(resize_edge_cursor(edges))
        self._owner._popout_edge_cursor = True
        if (kind == QEvent.Type.MouseButtonPress
                and event.button() == Qt.MouseButton.LeftButton):
            self._edge_drag_active = True
            # Drive the frameless Windows host directly, including drags that
            # leave its old bounds, rather than depending on native borders.
            self._resize_state = start_frameless_resize(self, edges, gpos, native=False)
            self._resize_grabber = obj
            obj.grabMouse()
            player = getattr(self._owner, "player", None)
            if player is not None:
                player._popout_bar_timer.stop()
                player._local_buffer_hide_timer.stop()
        elif kind == QEvent.Type.MouseButtonPress:
            return False
        event.accept()
        return True

    def closeEvent(self, event) -> None:
        event.ignore()
        self._owner._exit_popout()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self._owner._popout_escape()
            event.accept()
            return
        # A channel number typed over the picture here zaps as it does in
        # the window.
        if self._owner._number_key(event):
            event.accept()
            return
        super().keyPressEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        # Keep the centre disc centred and the floating overlays anchored to
        # the mirror as the window is resized or maximised, and let the
        # control bar (living here in mirror mode) re-run its responsive
        # rules against this window's width.
        self._owner._reposition_popout_center()
        self._owner._reposition_popout_overlays()
        if getattr(self._owner, "player", None) is not None:
            self._owner.player._relayout_controls()


class _PopoutMixin:
    """MainWindow mixin: detaching the player into a separate always-on-top window."""

    # How close to an edge the pointer has to be to grab it for a resize, and
    # how small the window may get by dragging.
    RESIZE_MARGIN = 8
    POPOUT_MIN_W = 320
    POPOUT_MIN_H = 180

    def _toggle_popout(self) -> None:
        """Move the embedded player into its own window, or back if it's already
        detached."""
        if not self.player:
            return
        # Nerd's display sync: the rate of the screen the picture is on once
        # it is in its window (mw_display_fps).
        soon = getattr(self, "_dfps_soon", None)
        if soon is not None:
            soon()
        if getattr(self, "_tv_on", False):
            # The picture's pop-out button in TV mode: a window of its own is
            # no full screen, so TV mode ends first (mw_tv) and the player
            # pops out of the window it leaves behind.
            self.exit_tv_mode()
        # WINDOWS ONLY. Popping out reparents the control bar into the new
        # window mid-click, and on Windows the button release is then delivered
        # to whatever widget ends up under the pointer instead - the poster's
        # play/stop button, which for a plain live channel means STOP. The
        # stream was killed a second after popping out and the pop-out sat on a
        # frozen frame. _play_overlay_clicked ignores a click this close to the
        # transition. Not armed on macOS or Linux, where the release lands
        # where it should and nothing needs guarding.
        if sys.platform == "win32":
            self._popout_toggled_at = time.monotonic()
        if self._popout_win is not None:
            self._exit_popout()
            return
        # Pop-out and fullscreen are mutually exclusive takes on the same
        # widget - leave fullscreen first so only one owns the player.
        if self._player_fs:
            self._exit_player_fullscreen()

        if _use_mirror_popout() or getattr(self.player.video, "threaded", False) is True:
            # macOS cannot reparent a QOpenGLWidget between windows without the
            # picture freezing on a stale shared-context layer, and Linux/Mesa
            # never presents GL in a second window at all - both mirror the
            # stream instead of moving the player. Windows reparents (below),
            # unless the picture has a thread of its own: then the pop-out gets
            # a native window of its own on every system, which that thread
            # draws into (media/video_thread.py) - nothing moves at all.
            self._popout_macos()
            return

        win = _PopoutWindow(self)
        win.setWindowTitle(tr("popout_title"))
        self._popout_win = win
        win.setWindowFlags(self._popout_flags())   # restore on-top / frameless

        # Where the video used to sit in the detail pane, drop a clickable
        # placeholder the same height so the pane doesn't jump, and clicking it
        # brings the player home.
        ph = QPushButton(tr("popout_placeholder"), self._det)
        ph.setCursor(Qt.CursorShape.PointingHandCursor)
        box_h = getattr(self.player, "_docked_video_height", self.player.VIDEO_BOX_HEIGHT)
        ph.setFixedHeight(box_h + 44)
        ph.setStyleSheet(
            "QPushButton { background:#000000; color:#B8B8C0; border:none;"
            " font-size:13px; font-weight:600; }"
            "QPushButton:hover { color:#FFFFFF; }")
        ph.clicked.connect(self._exit_popout)
        self._popout_placeholder = ph
        self._popout_dock_index = self._det.layout().indexOf(self.player)
        self._det.layout().insertWidget(self._popout_dock_index, ph)

        # Reparent the real player into the pop-out window (this removes it from
        # the detail-pane layout). set_popout_mode releases the docked fixed
        # height so the video fills the window.
        win.layout().addWidget(self.player)
        self.player.set_popout_mode(True)
        self.player.set_popout_autohide(
            self.settings.value("popout_autohide", "true") == "true")
        self.player.show()

        # Blank the pointer after a short idle over the video, like a real
        # player. The mirror path sets this up in _popout_macos; the reparent
        # path had nothing, so on Windows the cursor just sat there. The
        # player's own pointer-move signal re-arms it - the video widget is
        # the thing in this window, so its moves are the activity that counts.
        self._popout_cursor_hidden = False
        if getattr(self, "_popout_cursor_timer", None) is None:
            self._popout_cursor_timer = QTimer(self)
            self._popout_cursor_timer.setSingleShot(True)
            self._popout_cursor_timer.setInterval(2000)
            self._popout_cursor_timer.timeout.connect(self._hide_popout_cursor)
        if not getattr(self, "_popout_cursor_wired", False):
            self._popout_cursor_wired = True
            self.player.video.video_mouse_move.connect(
                lambda _e: self._popout_cursor_activity())
        self.player.video.setMouseTracking(True)
        self._popout_cursor_timer.start()

        win.setGeometry(self._saved_popout_geometry())
        win.show()
        win.raise_()

    def _popout_macos(self) -> None:
        """macOS pop-out via a mirror surface (no reparent). The pop-out window
        hosts a second GL surface that renders the same live stream; the
        real player stays docked, its video covered by a placeholder. Controls
        come from the video itself: click = pause, double-click = fullscreen,
        drag = move the window, right-click = the full options menu."""
        win = _PopoutWindow(self)
        win.setWindowTitle(tr("popout_title"))
        self._popout_win = win
        win.setWindowFlags(self._popout_flags())
        mirror = self.player.start_mirror(win)
        self._popout_mirror = mirror
        win.layout().addWidget(mirror, 1)
        # Bring the player's real control bar into the pop-out below the video
        # (it's a plain widget row - safe to reparent, unlike the GL surface).
        # Its buttons act on the shared stream; pop-out ⧉ docks back and ⛶
        # already routes to the pop-out's own fullscreen when _popout_win is
        # set, so nothing needs rewiring.
        win.layout().addWidget(self.player.bar)
        self.player.bar.show()
        # Auto-hide the bar after a few idle seconds (revealed again on pointer
        # movement over the mirror), per the same setting the docked pop-out
        # uses. The mirror path now counts as a pop-out context, so the timer
        # actually runs.
        self.player.set_popout_autohide(
            self.settings.value("popout_autohide", "true") == "true")
        # The bar just left the docked player: re-pin its height without the
        # bar (or a dead strip lingers under the placeholder) and re-run the
        # bar's responsive rules against the pop-out's width, not the pane's.
        self.player._lock_video_box()
        self.player._relayout_controls()
        mirror.video_dbl_click.connect(self._on_mirror_dbl_click)
        mirror.video_mouse_press.connect(self._on_mirror_press)
        mirror.video_mouse_move.connect(self._on_mirror_move)
        mirror.video_mouse_release.connect(self._on_mirror_release)
        # A click toggles pause, but only after the double-click interval so a
        # double-click (fullscreen) can cancel it - otherwise a double-click
        # both paused AND maximised.
        self._mirror_click_timer = QTimer(self)
        self._mirror_click_timer.setSingleShot(True)
        self._mirror_click_timer.setInterval(QApplication.doubleClickInterval())
        self._mirror_click_timer.timeout.connect(self._popout_toggle_pause)
        # Show a Play disc only while paused. Keep the mirror surface in
        # place and make the button a child of the window, like the bar.
        from ..media.control_icons import _control_icon
        btn = QPushButton(win)
        btn.setObjectName("CenterPlay")
        btn.setFixedSize(72, 72)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setStyleSheet(
            "#CenterPlay { background: rgba(16,16,20,140); border:none;"
            " border-radius:36px; }"
            "#CenterPlay:hover { background: rgba(16,16,20,200); }")
        btn.clicked.connect(self._popout_toggle_pause)
        btn.hide()
        self._popout_center = btn
        btn.setIcon(_control_icon("play", "#FFFFFF", 30))
        btn.setIconSize(QSize(30, 30))
        # A keyboard or remote resume can happen without a mouse move.
        # Qt disconnects this slot when the window deletes its button.
        self.player.paused_changed.connect(btn.hide)
        # Frameless windows have no grips, so the video's own edges are the
        # resize handles (see _popout_resize_edges).
        self._popout_resize = None
        self._popout_edge_cursor = False
        # Blank the mouse cursor after a short idle over the video (windowed or
        # fullscreen), like a real player. Re-armed on every mirror move.
        self._popout_cursor_hidden = False
        self._popout_cursor_timer = QTimer(self)
        self._popout_cursor_timer.setSingleShot(True)
        self._popout_cursor_timer.setInterval(2000)
        self._popout_cursor_timer.timeout.connect(self._hide_popout_cursor)
        win.setGeometry(self._saved_popout_geometry())
        win.show()
        win.raise_()
        mirror.show()
        self._reveal_popout_center()
        self._popout_cursor_timer.start()

    def _popout_toggle_pause(self) -> None:
        self.player.toggle_pause()
        self._reveal_popout_center()

    def _reveal_popout_center(self) -> None:
        """Leave the picture clear while the controls show on a move."""
        btn = getattr(self, "_popout_center", None)
        win = self._popout_win
        if btn is None or win is None:
            return
        card = getattr(self.player, "_np_card", None)
        paused = bool(getattr(self.player, "_paused", False))
        if not paused or (card and card.showing and card.showing.music):
            btn.hide()
            return
        if not btn.isVisible():
            btn.move((win.width() - btn.width()) // 2,
                     (win.height() - btn.height()) // 2)
            btn.show()
            btn.raise_()

    def _popout_cursor_activity(self) -> None:
        """A mirror move: restore the cursor and re-arm the idle-hide."""
        self._show_popout_cursor()
        t = getattr(self, "_popout_cursor_timer", None)
        if t is not None:
            t.start()

    def _hide_popout_cursor(self) -> None:
        """Blank the cursor after the idle timeout - but only while it rests
        over the video, so it never vanishes over the control bar."""
        # The surface the pointer rests on: the mirror where there is one
        # (macOS, Linux), otherwise the real video widget - Windows reparents
        # the player itself into the window, so there is no mirror to ask and
        # the cursor simply never hid there.
        m = getattr(self, "_popout_mirror", None)
        if m is None and self.player is not None:
            m = self.player.video
        win = self._popout_win
        if m is None or win is None or not m.underMouse():
            return
        if getattr(self, "_popout_edge_cursor", False):
            return      # resting on a resize edge: keep that cursor visible
        if sys.platform == "darwin":
            from ..core.platform_macos import set_cursor_hidden
            set_cursor_hidden(True)
        else:
            win.setCursor(Qt.CursorShape.BlankCursor)
            m.setCursor(Qt.CursorShape.BlankCursor)
        self._popout_cursor_hidden = True

    def _show_popout_cursor(self) -> None:
        if not getattr(self, "_popout_cursor_hidden", False):
            return
        if sys.platform == "darwin":
            from ..core.platform_macos import set_cursor_hidden
            set_cursor_hidden(False)
        else:
            win = self._popout_win
            m = getattr(self, "_popout_mirror", None)
            if m is None and self.player is not None:
                m = self.player.video      # reparent path (Windows)
            if win is not None:
                win.unsetCursor()
            if m is not None:
                m.unsetCursor()
        self._popout_cursor_hidden = False

    def _reposition_popout_center(self) -> None:
        btn = getattr(self, "_popout_center", None)
        win = self._popout_win
        if btn is None or win is None or btn.isHidden():
            return
        btn.move((win.width() - btn.width()) // 2,
                 (win.height() - btn.height()) // 2)
        btn.raise_()

    def _reposition_popout_overlays(self) -> None:
        """Re-anchor the floating overlays to the mirror after a pop-out window
        resize (they're reparented into this window while popped out)."""
        if getattr(self, "_popout_mirror", None) is None:
            return
        p = self.player
        if p.ts_timeline.isVisible():
            p._place_ts_timeline()
        if p._stats_overlay.isVisible():
            p._stats_resized()

    # -- resizing a frameless pop-out ---------------------------------------

    def _popout_resize_edges(self, gpos) -> "Qt.Edge":
        return frameless_resize_edges(self._popout_win, gpos,
                                      self.RESIZE_MARGIN)

    def _apply_popout_edge_cursor(self, edges) -> None:
        """Show the matching resize cursor while the pointer hovers an edge, so
        the grab area is discoverable without a visible frame."""
        m = getattr(self, "_popout_mirror", None)
        if m is None:
            return
        if edges:
            m.setCursor(resize_edge_cursor(edges))
            self._popout_edge_cursor = True
        elif getattr(self, "_popout_edge_cursor", False):
            m.unsetCursor()
            self._popout_edge_cursor = False

    def _start_popout_resize(self, edges, gpos) -> None:
        self._popout_resize = start_frameless_resize(
            self._popout_win, edges, gpos)

    def _drag_popout_resize(self, gpos) -> None:
        drag_frameless_resize(self._popout_win,
                              getattr(self, "_popout_resize", None), gpos,
                              self.POPOUT_MIN_W, self.POPOUT_MIN_H)

    def _on_mirror_press(self, event) -> None:
        # Accept the event so a right-click can't leak through the frameless
        # window to whatever sits behind it (the "bleed-through").
        event.accept()
        if event.button() == Qt.MouseButton.RightButton:
            self._popout_context_menu(event.globalPosition().toPoint())
            return
        if event.button() == Qt.MouseButton.LeftButton:
            # An edge press resizes; anywhere else the press means pause (on
            # release) or move (once it turns into a drag).
            gpos = event.globalPosition().toPoint()
            edges = self._popout_resize_edges(gpos)
            if edges:
                self._start_popout_resize(edges, gpos)
                return
            self._mirror_press_pos = event.position().toPoint()
            # A click while the auto-hidden bar is away is a "wake the
            # controls" gesture, not a pause: without this, revealing the bar
            # also queued a deferred pause that landed ~when the user pressed
            # dock-back - "docks back paused".
            self._mirror_press_was_reveal = (
                self.player is not None and self.player.bar.isHidden())

    def _on_mirror_move(self, event) -> None:
        gpos = event.globalPosition().toPoint()
        # A resize we drive ourselves (only where the window manager wouldn't
        # take it) runs until the button comes back up.
        if getattr(self, "_popout_resize", None) is not None:
            if event.buttons() & Qt.MouseButton.LeftButton:
                self._drag_popout_resize(gpos)
                return
            self._popout_resize = None
        frm = getattr(self, "_mirror_press_pos", None)
        if frm is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            if (event.position().toPoint() - frm).manhattanLength() > 6:
                self._mirror_press_pos = None   # became a drag, not a click
                win = self._popout_win
                if getattr(win, "_covers", False):
                    return              # the whole screen: nowhere to go
                handle = win.windowHandle() if win is not None else None
                if handle is not None:
                    handle.startSystemMove()
            return
        # Idle pointer over the video reveals the timeline and brings the
        # cursor back. The edge cursor is applied after that restore, which
        # unsets whatever shape the mirror was carrying.
        self._popout_cursor_activity()
        self._apply_popout_edge_cursor(self._popout_resize_edges(gpos))
        self._reveal_popout_center()
        self.player.reveal_pop_overlays()

    def _on_mirror_release(self, event) -> None:
        if getattr(self, "_popout_resize", None) is not None:
            self._popout_resize = None
            return                    # the drag resized the window, not a click
        # A plain click (no drag) toggles pause - but deferred by the
        # double-click interval so a double-click (fullscreen) cancels it.
        if (event.button() == Qt.MouseButton.LeftButton
                and getattr(self, "_mirror_press_pos", None) is not None):
            self._mirror_press_pos = None
            if getattr(self, "_mirror_press_was_reveal", False):
                self._mirror_press_was_reveal = False
                return          # the click only woke the controls - no pause
            self._mirror_click_timer.start()

    def _on_mirror_dbl_click(self) -> None:
        # Cancel the pending single-click pause, then toggle fullscreen.
        t = getattr(self, "_mirror_click_timer", None)
        if t is not None:
            t.stop()
        from ..core.platform_macos import after_release
        if not after_release(self._popout_dbl_click_done):
            self._toggle_popout_fullscreen()

    def _popout_dbl_click_done(self) -> None:
        """The double click's button is up (a Mac): full screen, or out of it."""
        if self._popout_win is not None:
            self._toggle_popout_fullscreen()

    def _popout_flags(self) -> "Qt.WindowType":
        """Window flags from the saved right-click choices. Wayland can't pin a
        client's stacking, so always-on-top is dropped there."""
        flags = Qt.WindowType.Window
        wayland = "wayland" in QApplication.platformName().lower()
        if (self.settings.value("popout_on_top", "false") == "true"
                and not wayland):
            flags |= Qt.WindowType.WindowStaysOnTopHint
        # Frameless (no title bar) by default - a clean video window. Drag the
        # video to move it, right-click to show the title bar or dock it back.
        if self.settings.value("popout_frameless", "true") == "true":
            flags |= Qt.WindowType.FramelessWindowHint
        return flags

    def _apply_popout_flags(self) -> None:
        win = self._popout_win
        if win is None:
            return
        if getattr(win, "_covers", False):
            return                      # once it is a window again
        geo = win.geometry()
        win.setWindowFlags(self._popout_flags())
        win.setGeometry(geo)       # setWindowFlags can drop the geometry
        win.show()
        win.raise_()

    def _popout_keep_geometry(self, g) -> None:
        """The pop-out's place and size kept for the next time - not under
        gamescope, where every window is given the screen's (#60)."""
        from .gamescope_origin import keeps_sizes
        if keeps_sizes():
            self.settings.setValue(
                "popout_geometry", f"{g.x()},{g.y()},{g.width()},{g.height()}")

    def _saved_popout_geometry(self) -> "QRect":
        screen_geo = self.screen().availableGeometry()
        w, h = 720, 420
        raw = self.settings.value("popout_geometry", "")
        try:
            sx, sy, sw, sh = (int(v) for v in str(raw).split(","))
        except (ValueError, TypeError):
            sw = sh = 0
        if sw >= 320 and sh >= 200:
            saved = QRect(sx, sy, sw, sh)
            for scr in QGuiApplication.screens():
                seen = scr.availableGeometry().intersected(saved)
                if seen.width() >= 120 and seen.height() >= 80:
                    return saved
            # Saved on a monitor that has been unplugged since: the window
            # would open out of sight, and without a title bar there is no
            # dragging it back. Same size, on this screen.
            w, h = min(sw, screen_geo.width()), min(sh, screen_geo.height())
        return QRect(screen_geo.center().x() - w // 2,
                     screen_geo.center().y() - h // 2, w, h)

    def _exit_popout(self) -> None:
        """Bring the detached player back into the main window's detail pane."""
        win = self._popout_win
        if win is None:
            return
        self._popout_win = None
        soon = getattr(self, "_dfps_soon", None)    # Nerd: the docked screen's rate (mw_display_fps)
        if soon is not None:
            soon()
        if getattr(self, "_popout_mirror", None) is not None:
            # macOS mirror path: no reparent to undo - just tear down the
            # mirror surface and hand the picture back to the docked player.
            g = (getattr(self, "_popout_fs_geo", None) or win.geometry()) \
                if win.isFullScreen() else win.geometry()
            self._popout_keep_geometry(g)
            for tname in ("_mirror_click_timer", "_popout_cursor_timer"):
                t = getattr(self, tname, None)
                if t is not None:
                    t.stop()
            self._show_popout_cursor()   # never leave the cursor hidden
            self._popout_center = None       # deleted with the window below
            # Return the control bar to the docked player (bottom of its vbox,
            # after the video) before the pop-out window is destroyed.
            self.player.layout().addWidget(self.player.bar)
            self.player.set_popout_autohide(False)   # docked: always visible
            self.player.bar.show()
            self.player.stop_mirror()
            self._popout_mirror = None
            win.uncover()
            t0 = time.monotonic()
            win.destroyed.connect(lambda: log.debug(
                "pop-out: its window went %.0f ms after the picture", (time.monotonic() - t0) * 1000))
            win.deleteLater()
            return

        if win.isFullScreen():
            # Leave the pop-out's own fullscreen first, then measure geometry.
            self.player.set_fullscreen_ui(False)
            g = getattr(self, "_popout_fs_geo", None) or win.geometry()
        else:
            g = win.geometry()
        self._popout_keep_geometry(g)

        # Reparent path (Windows): stop the cursor timer and make sure the
        # pointer is visible again before the window goes away - a blanked
        # cursor left behind here would follow the widget back into the main
        # window.
        t = getattr(self, "_popout_cursor_timer", None)
        if t is not None:
            t.stop()
        self._show_popout_cursor()
        ph = getattr(self, "_popout_placeholder", None)
        if ph is not None:
            self._det.layout().removeWidget(ph)
            # Detach from the detail pane *synchronously* (not just deleteLater):
            # fullscreen entry scans self._det.children() and would otherwise
            # grab this not-yet-deleted placeholder, hide it, then crash on
            # w.show() once deleteLater finally removes it.
            ph.hide()
            ph.setParent(None)
            ph.deleteLater()
            self._popout_placeholder = None
        # Restore the original layout slot and sizing policy before reapplying
        # docked constraints; the pop-out's geometry must not become its hint.
        self._det.layout().insertWidget(
            getattr(self, "_popout_dock_index", 0), self.player, 0)
        self.player.set_popout_mode(False)
        self.player.show()
        resize_handle = getattr(self, "_player_resize", None)
        if resize_handle is not None:
            QTimer.singleShot(0, resize_handle.restore_after_dock)
        win._finish_edge_drag()
        win._clear_edge_cursor()
        win.deleteLater()

    def _toggle_popout_fullscreen(self) -> None:
        """Fullscreen the pop-out window itself (it holds only the player, so
        this is simpler than the main-window fullscreen - no panes to hide)."""
        win = self._popout_win
        if win is None:
            return
        now = time.time()
        if now - getattr(self, "_popout_fs_toggled_at", 0.0) < 0.4:
            return
        self._popout_fs_toggled_at = now
        # macOS mirror pop-out: the mirror just fills the window, so fullscreen
        # is only a window-state change - don't touch the DOCKED player's
        # fullscreen UI (that hides its bar and would fight the docked view).
        mac_mirror = getattr(self, "_popout_mirror", None) is not None
        if getattr(win, "_covers", False):
            win.uncover(self._popout_fs_geo)
            hints = Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.FramelessWindowHint
            if win.windowFlags() & hints != self._popout_flags() & hints:
                self._apply_popout_flags()  # chosen while it was the whole screen
        elif sys.platform == "darwin" and mac_mirror and not win.isFullScreen() \
                and win.windowFlags() & Qt.WindowType.FramelessWindowHint:
            # One with a title bar goes into macOS's own full screen.
            self._popout_fs_geo = win.geometry()
            from ..core import platform_macos as mac
            mac.appears_at_once(int(win.winId()))
            win.cover_screen(win.screen())
        elif win.isFullScreen():
            if not mac_mirror:
                self.player.set_fullscreen_ui(False)
            win.showNormal()
            geo = getattr(self, "_popout_fs_geo", None)
            if geo:
                win.setGeometry(geo)
        else:
            self._popout_fs_geo = win.geometry()
            if not mac_mirror:
                self.player.set_fullscreen_ui(True)
            win.showFullScreen()
        soon = getattr(self, "_refresh_soon", None)    # Nerd: the screen's rate (mw_refresh)
        if soon is not None and win.isFullScreen():
            soon()
        # Reset the cursor visible and re-arm the idle-hide across the
        # transition, so it neither sticks hidden nor stays up forever.
        if mac_mirror:
            self._popout_cursor_activity()

    def _popout_escape(self) -> None:
        """Escape in the pop-out window leaves its fullscreen; it stays a
        window of its own."""
        if self._popout_win is not None and self._popout_win.isFullScreen():
            self._toggle_popout_fullscreen()

    def _exit_popout_if_active(self) -> None:
        if self._popout_win is not None:
            self._exit_popout()

    def _popout_context_menu(self, global_pos) -> None:
        """Right-click menu on the detached video: keep it above other windows,
        hide the title bar (then drag the video to move it), or dock it back.
        Parented to the pop-out window, not the main window, so opening it never
        raises or leaks clicks to the window behind."""
        if self._popout_win is None:
            return
        m = QMenu(self._popout_win)
        flags = (self._popout_flags() if getattr(self._popout_win, "_covers", False)
                 else self._popout_win.windowFlags())
        # "Always on top" only where the client can actually set its stacking
        # (X11/XWayland/Windows/macOS). Native Wayland ignores the hint, so
        # point the user at the compositor's own title-bar menu instead.
        if "wayland" not in QApplication.platformName().lower():
            act = m.addAction(tr("popout_always_on_top"))
            act.setCheckable(True)
            act.setChecked(bool(flags
                                & Qt.WindowType.WindowStaysOnTopHint))
            act.toggled.connect(self._set_popout_on_top)
        else:
            hint = m.addAction(tr("popout_wayland_hint"))
            hint.setEnabled(False)
        frameless = bool(flags
                         & Qt.WindowType.FramelessWindowHint)
        bar = m.addAction(tr("popout_show_titlebar") if frameless
                          else tr("popout_hide_titlebar"))
        bar.triggered.connect(lambda: self._set_popout_frameless(not frameless))
        auto = m.addAction(tr("popout_autohide_controls"))
        auto.setCheckable(True)
        auto.setChecked(
            self.settings.value("popout_autohide", "true") == "true")
        auto.toggled.connect(self._set_popout_autohide)
        # Full playback options (pause/stop + audio/subtitles/aspect/…), same
        # as the docked right-click and the options button.
        p = getattr(self, "player", None)
        if p is not None and getattr(p, "current_url", None):
            m.addSeparator()
            paused = getattr(p, "_paused", False)
            m.addAction(tr("btn_play") if paused else tr("btn_pause"),
                        p.toggle_pause)
            # The Stop button, as the pop-out's own bar has it: it also ends
            # the recording, the scrobbles and the wake lock.
            m.addAction(tr("btn_stop"), p.stop_btn.click)
            opts = submenu(m, tr("tooltip_audio_subs_aspect"))
            # The window's own entries (casting, Watch together) at this
            # menu's top level, not a second time in the submenu.
            p.populate_options_menu(opts, extras=False)
            groups = p.extras_by_group() if hasattr(p, "extras_by_group") else {}
            for group in ("elsewhere", "technical"):
                for text, action in groups.get(group, []):
                    m.addAction(text, action)
            link = getattr(p, "add_settings_link", None)
            if callable(link):
                link(m)             # Settings › Picture & sound…, after a line
        m.addSeparator()
        m.addAction(tr("tooltip_popout_exit"), self._exit_popout)
        popup_menu_over_video(m, global_pos)

    def _set_popout_on_top(self, on: bool) -> None:
        self.settings.setValue("popout_on_top", "true" if on else "false")
        self._apply_popout_flags()

    def _set_popout_frameless(self, hidden: bool) -> None:
        self.settings.setValue("popout_frameless", "true" if hidden else "false")
        self._apply_popout_flags()

    def _set_popout_autohide(self, on: bool) -> None:
        self.settings.setValue("popout_autohide", "true" if on else "false")
        if self.player:
            self.player.set_popout_autohide(on)
