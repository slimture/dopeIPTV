"""The multiview grid's own window (``_MultiviewWindow``): 2, 4, 6 or 9
cells, or one big cell with three or five small ones (core/mv_layout.py),
(ui/multiview_cell.py) in a top-level window of its own, frameless and on
top as Settings say, dragged and resized by its cells - a small cell
dragged onto the big one takes its place instead (``cell_drag_move``,
``cell_drop``) -, a cell's menu - its saved sets among it (the owner's,
ui/mw_multiview.py) -, the focused cell's keys; closing it hands control
back to the main window so every cell's player is let go cleanly. Whether it
is the window in front (``in_front``: the active one, kept on top, or the
one the person came from with the click that opened the main window's
menu - ``left_at``, ``JUST_LEFT_S``) decides what the Multiview entry does.
"""
from __future__ import annotations

import time

from PyQt6.QtCore import QEvent, QSize, Qt, QTimer
from PyQt6.QtWidgets import QApplication, QGridLayout, QMenu, QPushButton, QWidget

from ..core import mv_layout
from ..core.log import log
from ..i18n import tr
from ..media.control_icons import _control_icon
from ..media.seek_slider import VolumeSlider
from ..media.video_thread import WindowChanges
from .widgets import (
    submenu,
    drag_frameless_resize, frameless_resize_edges, popup_menu_over_video,
    resize_edge_cursor, start_frameless_resize)
from .multiview_cell import _CloseButton, _MultiviewCell


#: The grid still counts as the window in front this long after it lost the
#: activation (s): the click on the main window's menu bar takes it.
JUST_LEFT_S = 1.5


class _MultiviewWindow(WindowChanges, QWidget):
    """Top-level 2x2 grid. Flags (frameless / always-on-top) come from the
    owner's settings; closing hands control back so every cell's player is torn
    down cleanly."""

    #: Left and Right are the focused cell's seek, never the docked player's
    #: (media/embedded.sideways_view).
    takes_sideways = True

    MIN_W = 480      # a grid of cells needs more room than a single video
    MIN_H = 300
    VOL_W = 84
    VOL_STEP = 5     # per cent an arrow key goes

    def __init__(self, owner, layout: str | None = None) -> None:
        super().__init__()
        self._owner = owner
        self.setWindowTitle(tr("mv_title"))
        self.setObjectName("MvWin")
        self.setStyleSheet("#MvWin { background:#000000; }")
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(2)
        # The layout from Settings - 2 (1x2), 4 (2x2), 6 (2x3) or 9 (3x3)
        # windows, or one big and three or five small - unless a saved set
        # asks for its own. Applied when the window is (re)created.
        self.layout_name = mv_layout.parse(
            layout if layout is not None else owner.settings.value("mv_cells", 4))
        places = mv_layout.places(self.layout_name)
        for r in range(max(p[0] + p[2] for p in places)):
            grid.setRowStretch(r, 1)
        for c in range(max(p[1] + p[3] for p in places)):
            grid.setColumnStretch(c, 1)
        self.cells: list[_MultiviewCell] = []
        for i, (row, col, rows, cols_) in enumerate(places):
            c = _MultiviewCell(i + 1, self)
            c.focus_requested.connect(self._focus_cell)
            c.context_requested.connect(self._cell_context_menu)
            c.hovered.connect(lambda _c: self._reveal_overlays())
            c.maximize_requested.connect(self._toggle_max)
            c.video.video_key_press.connect(
                lambda ev, cell=c: self._cell_key(cell, ev))
            grid.addWidget(c, row, col, rows, cols_)
            self.cells.append(c)
        self._cell_drag: _MultiviewCell | None = None
        self._focused: _MultiviewCell | None = None
        # When the grid last stopped being the active window (None: it is,
        # or never was).
        self.left_at: float | None = None
        self._cursor_hidden = False
        # Frameless windows have no grips: the cells' edges are the handles
        # (see resize_edges_at). `resizing` is only set where the window
        # manager won't take the drag (macOS).
        self.resizing: dict | None = None
        self._edge_cursor_on = False
        # Floating close button (frameless has no title-bar X). Auto-hides with
        # the other overlays. Parented to the TOP-RIGHT cell's video surface,
        # not the window: a plain child of the window renders *behind* the
        # sibling QOpenGLWidgets (so it was invisible); a child of the GL widget
        # composites on top, the same trick the cell's title/border use.
        right = max(range(len(places)), key=lambda i: (places[i][0] == 0,
                                                       places[i][1] + places[i][3]))
        self._close_host = self.cells[right].video   # top-right cell
        self._close_btn = _CloseButton(self._close_host)
        self._close_btn.setToolTip(tr("mv_close"))
        self._close_btn.setAccessibleName(tr("mv_close"))      # a drawn ✕
        self._close_btn.clicked.connect(self.close)
        self._close_btn.hide()
        self._build_volume()
        self._overlay_timer = QTimer(self)
        self._overlay_timer.setSingleShot(True)
        self._overlay_timer.timeout.connect(self._hide_overlays)
        # Poll cell state (position / pause) for the seek bars.
        self._state_timer = QTimer(self)
        self._state_timer.setInterval(500)
        self._state_timer.timeout.connect(self._refresh_states)
        self._automatic_sync = None
        self._state_timer.timeout.connect(self._maintain_sync)
        self._awake: bool | None = None
        self._state_timer.timeout.connect(self._keep_awake)
        self._state_timer.start()
        self.apply_settings()
        self.setWindowFlags(self._flags())
        self._focus_cell(self.cells[0])

    # -- the volume ----------------------------------------------------------

    def _build_volume(self) -> None:
        """The grid's volume, to the left of the close button: the app's own
        level, so the slider here and the player's are always one (set_level).
        The speaker mutes the channel that is heard. Children of the video
        surface for the close button's reason."""
        self._mute_btn = QPushButton("", self._close_host)
        self._mute_btn.setFixedSize(30, 30)
        self._mute_btn.setIconSize(QSize(18, 18))
        self._mute_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._mute_btn.setStyleSheet(
            "QPushButton { background:rgba(20,20,24,200); border:none; border-radius:15px; }"
            "QPushButton:hover, QPushButton:focus { background:rgba(255,92,92,110); }")
        self._mute_btn.clicked.connect(self._mute_heard)
        self._vol = VolumeSlider(lambda n: tr("tv_volume", n=n), self._close_host)
        self._vol.setAccessibleName(tr("tooltip_volume"))
        self._vol.setFixedSize(self.VOL_W, 16)
        self._vol.set_tip_host(self._vol.parentWidget)
        self._vol.valueChanged.connect(self._volume_moved)
        self._mute_btn.hide()
        self._vol.hide()
        self._muted_shown: bool | None = None
        self.set_level(self._app_level())
        for name in ("vol", "fs_vol"):
            slider = getattr(getattr(self._owner, "player", None), name, None)
            if slider is not None:
                slider.valueChanged.connect(self.set_level)

    def _app_level(self) -> int:
        """The app's volume now, 0 while it is muted, as its slider shows."""
        slider = getattr(getattr(self._owner, "player", None), "vol", None)
        try:
            level = slider.value() if slider is not None else self._owner.settings.value("volume", 100)
            return max(0, min(100, int(level)))
        except (TypeError, ValueError):
            return 100

    def set_level(self, level: int) -> None:
        for c in self.cells:
            c.set_level(level)
        self._vol.blockSignals(True)
        self._vol.setValue(level)
        self._vol.blockSignals(False)

    def _volume_moved(self, level: int) -> None:
        """Set here: the app's volume with it - which tells every cell."""
        self.set_level(level)
        cell = self._heard()
        if level and cell is not None and cell.is_muted():
            cell.set_muted(False)       # raised, it is heard - as in the player
        self._show_muted()
        slider = getattr(getattr(self._owner, "player", None), "vol", None)
        if slider is not None:
            slider.setValue(level)
        else:
            self._owner.settings.setValue("volume", level)

    def _heard(self) -> "_MultiviewCell | None":
        cell = self._focused
        return cell if cell is not None and cell.url is not None else None

    def _mute_heard(self) -> None:
        cell = self._heard()
        if cell is not None:
            cell.set_muted(not cell.is_muted())
            self._show_muted()

    def _show_muted(self) -> None:
        cell = self._heard()
        muted = cell is not None and cell.is_muted()
        if muted == self._muted_shown:
            return
        self._muted_shown = muted
        self._mute_btn.setIcon(_control_icon("mute" if muted else "volume", "#F5F5FA", 18))
        words = tr("mv_unmute") if muted else tr("mv_mute")
        self._mute_btn.setToolTip(words)
        self._mute_btn.setAccessibleName(words)

    def _keep_awake(self) -> None:
        """Every cell paused: the screen may sleep, until one goes on."""
        moving = any(c.moving() for c in self.cells)
        if moving == self._awake:
            return
        self._awake = moving
        wake = getattr(self._owner, "wake", None)
        if wake is None:
            return
        try:
            if moving:
                wake.acquire(f"Multiview: {self.windowTitle()}")
            elif not getattr(getattr(self._owner, "player", None), "current_url", None) \
                    and not self._owner.rec.active_count():
                wake.release()
        except Exception as e:
            log.debug("multiview: the screen's wake lock not settled: %s", e)

    # -- resizing a frameless grid ------------------------------------------

    def resize_edges_at(self, gpos) -> "Qt.Edge":
        """Which window edges the pointer can grab. The grid is title-bar-less
        by default, so - exactly like the pop-out - the video's own edges are
        the resize handles. Cells sit flush against the window edges, so
        whichever cell the pointer is over answers for the edge it touches."""
        return frameless_resize_edges(self, gpos)

    def start_resize(self, edges, gpos) -> None:
        self.resizing = start_frameless_resize(self, edges, gpos)

    def drag_resize(self, gpos) -> None:
        drag_frameless_resize(self, self.resizing, gpos,
                              self.MIN_W, self.MIN_H)

    def apply_edge_cursor(self, cell, edges) -> None:
        """Resize cursor while hovering an edge, so the grab band can be found
        without a visible frame."""
        if edges:
            cell.video.setCursor(resize_edge_cursor(edges))
            self._edge_cursor_on = True
        elif self._edge_cursor_on:
            for c in self.cells:
                c.video.unsetCursor()
            self._edge_cursor_on = False

    def apply_settings(self) -> None:
        """Pull the tunable knobs (Settings → Multiview) into the live window:
        overlay/cursor auto-hide delay and the arrow-key timeshift step."""
        s = self._owner.settings
        try:
            secs = float(s.value("mv_autohide_secs", 2))
        except (TypeError, ValueError):
            secs = 2.0
        self._overlay_timer.setInterval(max(500, int(secs * 1000)))
        try:
            step_min = float(s.value("mv_seek_step_min", 5))
        except (TypeError, ValueError):
            step_min = 5.0
        for c in self.cells:
            c._ts_step_sec = max(60, int(step_min * 60))

    # -- the big place -----------------------------------------------------------

    def big_cell(self) -> "_MultiviewCell | None":
        """The big place's cell, or None in a grid."""
        n = mv_layout.big(self.layout_name)
        return self.cells[n] if n is not None else None

    def drags_to_big(self, cell: "_MultiviewCell") -> bool:
        """Whether a drag of *cell* moves it to the big place (a small cell
        of a layout that has one) rather than the window."""
        big = self.big_cell()
        return big is not None and cell is not big and cell.url is not None

    def cell_drag_move(self, cell: "_MultiviewCell", gpos) -> None:
        """A small cell dragged: the big place lit while the pointer is over it."""
        self._cell_drag = cell
        big = self.big_cell()
        if big is not None:
            big.set_drop_hint(self._cell_at(gpos) is big)

    def cell_drop(self, cell: "_MultiviewCell", gpos) -> bool:
        """The drag let go: onto the big place, the two swap. True when it
        was a cell's drag at all."""
        if self._cell_drag is not cell:
            self._cell_drag = None
            return False
        self._cell_drag = None
        big = self.big_cell()
        if big is not None:
            big.set_drop_hint(False)
            if self._cell_at(gpos) is big:
                self._swap_cells(cell, big)
        return True

    def _cell_at(self, gpos) -> "_MultiviewCell | None":
        for c in self.cells:
            if c.rect().contains(c.mapFromGlobal(gpos)):
                return c
        return None

    # -- window flags --------------------------------------------------------

    def _flags(self) -> "Qt.WindowType":
        flags = Qt.WindowType.Window
        s = self._owner.settings
        wayland = "wayland" in QApplication.platformName().lower()
        if s.value("mv_on_top", "false") == "true" and not wayland:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        if s.value("mv_frameless", "true") == "true":
            flags |= Qt.WindowType.FramelessWindowHint
        return flags

    def _apply_flags(self) -> None:
        geo = self.geometry()
        self.setWindowFlags(self._flags())
        self.setGeometry(geo)
        self.show()
        self.raise_()

    def _set_on_top(self, on: bool) -> None:
        self._owner.settings.setValue("mv_on_top", "true" if on else "false")
        self._apply_flags()

    def _set_frameless(self, hidden: bool) -> None:
        self._owner.settings.setValue(
            "mv_frameless", "true" if hidden else "false")
        self._apply_flags()

    # -- streams / focus -----------------------------------------------------

    def add_stream(self, url: str, title: str, cell: int | None = None,
                   item: dict | None = None, client=None, guide=None,
                   playlist: str = "", start: float = 0.0, source: str = "",
                   web_file: tuple[str, dict[str, str]] | None = None,
                   alone: str = "", live: bool = False, relink: bool = False) -> None:
        if cell is not None and 0 <= cell < len(self.cells):
            target = self.cells[cell]
        else:
            target = next((c for c in self.cells if c.url is None),
                          self._focused or self.cells[0])
        target.play(url, title, item, client, guide, playlist, start, web_file=web_file,
                    alone=alone, live=live)
        target.source_id = source
        target.relink = relink
        # Settings: a newly added channel can either take audio focus (the
        # default) or start muted, leaving the current audio alone.
        unmute = (self._owner.settings.value("mv_new_unmuted", "true")
                  == "true")
        if (unmute or self._focused is None or self._focused.url is None
                or self._focused is target):
            self._focus_cell(target)
        else:
            target.set_muted(True)
        self._reveal_overlays()

    def _focus_cell(self, cell: "_MultiviewCell") -> None:
        for c in self.cells:
            c.set_focused(c is cell)
            c.set_muted(c is not cell)
        self._focused = cell

    def _swap_cells(self, a: "_MultiviewCell", b: "_MultiviewCell") -> None:
        """Exchange the two cells' videos (swap places / move into an empty
        cell), then re-apply audio focus. Each stream is reloaded, so a film
        carries its position across (live keeps starting at the live edge)."""
        sa = (a._live_url, a.title, a._item, a._client, a._guide,
              a.playlist_name, a.resume_pos())
        sb = (b._live_url, b.title, b._item, b._client, b._guide,
              b.playlist_name, b.resume_pos())
        src_a, src_b = a.source_id, b.source_id
        web_a, web_b = a._web_file, b._web_file
        alone_a, alone_b = a._alone, b._alone
        # A live channel stays one, and one that waits to be opened again
        # goes on waiting in its new place.
        live_a, live_b = ({"live": c._again.live, "wait": c._again.waiting or c._again.held}
                          for c in (a, b))
        link_a, link_b = a.relink, b.relink
        a.play(*sb, web_file=web_b, alone=alone_b, **live_b) if sb[0] else a.clear()
        b.play(*sa, web_file=web_a, alone=alone_a, **live_a) if sa[0] else b.clear()
        a.relink, b.relink = link_b, link_a
        a.source_id = src_b if sb[0] else ""
        b.source_id = src_a if sa[0] else ""
        self._focus_cell(self._focused if self._focused in self.cells else a)

    def _cell_context_menu(self, cell: "_MultiviewCell", pos) -> None:
        from .multiview_sync import add_menu
        m = QMenu(self)
        m.aboutToHide.connect(m.deleteLater)
        if cell.url is not None:
            m.addAction(tr("mv_unmute") if cell.is_muted() else tr("mv_mute"),
                        lambda: cell.set_muted(not cell.is_muted()))
            big = self.big_cell()
            if big is not None and cell is not big:
                m.addAction(tr("mv_to_big"), lambda: self._swap_cells(cell, big))
            move = submenu(m, tr("mv_move"))
            for other in self.cells:
                if other is cell:
                    continue
                move.addAction(
                    tr("mv_big_place") if other is big else tr("mv_cell", n=other.number),
                    lambda _c=False, o=other: self._swap_cells(cell, o))
            # Audio / subtitle track choice, only when the stream actually
            # offers alternatives (single-track streams keep the menu clean).
            auds, subs = cell.tracks()
            if len(auds) > 1:
                am = submenu(m, tr("opt_audio_track"))
                for t in auds:
                    act = am.addAction(cell.track_label(t))
                    act.setCheckable(True)
                    act.setChecked(bool(t.get("selected")))
                    act.triggered.connect(
                        lambda _c=False, tid=t.get("id"), c=cell:
                        c.set_audio(tid))
            if subs:
                sm = submenu(m, tr("opt_subtitles"))
                any_sel = any(t.get("selected") for t in subs)
                off = sm.addAction(tr("opt_off"))
                off.setCheckable(True)
                off.setChecked(not any_sel)
                off.triggered.connect(
                    lambda _c=False, c=cell: c.set_sub(None))
                for t in subs:
                    act = sm.addAction(cell.track_label(t))
                    act.setCheckable(True)
                    act.setChecked(bool(t.get("selected")))
                    act.triggered.connect(
                        lambda _c=False, tid=t.get("id"), c=cell:
                        c.set_sub(tid))
            m.addAction(tr("mv_remove_cell"), cell.clear)
            m.addSeparator()
        add_menu(m, self)
        if "wayland" not in QApplication.platformName().lower():
            act = m.addAction(tr("popout_always_on_top"))
            act.setCheckable(True)
            act.setChecked(bool(self.windowFlags()
                                & Qt.WindowType.WindowStaysOnTopHint))
            act.toggled.connect(self._set_on_top)
        frameless = bool(self.windowFlags()
                         & Qt.WindowType.FramelessWindowHint)
        bar = m.addAction(tr("popout_show_titlebar") if frameless
                          else tr("popout_hide_titlebar"))
        bar.triggered.connect(lambda: self._set_frameless(not frameless))
        # Saved sets: this one kept, or one of them opened (the owner's).
        sets_menu = getattr(self._owner, "_mv_sets_menu", None)
        if callable(sets_menu):
            m.addSeparator()
            sets_menu(m)
        m.addSeparator()
        link = getattr(self._owner, "add_settings_link", None)
        if callable(link):
            link(m, "multiview")      # its size, frame, sound and controls
        m.addAction(tr("mv_close"), self.close)
        popup_menu_over_video(m, pos)

    # -- overlays + polling + keyboard --------------------------------------

    def _toggle_max(self) -> None:
        """Double-click a cell to maximize the whole multiview window (and
        double-click again to restore it)."""
        if self.isMaximized() or self.isFullScreen():
            self._show_cursor()
            self.showNormal()
        else:
            self.showMaximized()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._place_close_btn()

    def enterEvent(self, event) -> None:
        # Pointer entering the window reveals the overlays (incl. the close
        # button) right away, before any move over a cell fires.
        self._reveal_overlays()
        super().enterEvent(event)

    def _place_close_btn(self) -> None:
        # Top-right corner of the top-right cell = top-right of the window.
        v = self._close_btn.parentWidget()     # a surface that was swapped takes them along
        x = v.width() - self._close_btn.width() - 10
        self._close_btn.move(x, 10)
        self._close_btn.raise_()
        x -= self._vol.width() + 12
        self._vol.move(x, 10 + (self._close_btn.height() - self._vol.height()) // 2)
        self._vol.raise_()
        self._mute_btn.move(x - self._mute_btn.width() - 6, 10)
        self._mute_btn.raise_()

    def _show_cursor(self) -> None:
        if self._cursor_hidden:
            self._cursor_hidden = False
            self.unsetCursor()
            for c in self.cells:
                c.video.unsetCursor()

    def _reveal_overlays(self) -> None:
        self._show_cursor()
        for c in self.cells:
            c.show_overlays(True)
        self._place_close_btn()
        self._close_btn.show()
        heard = self._heard() is not None
        self._vol.setVisible(heard)
        self._mute_btn.setVisible(heard)
        self._refresh_states()   # so a hovered cell's seek bar appears at once
        self._overlay_timer.start()

    def _hide_overlays(self) -> None:
        # Don't yank the controls away mid-interaction: while a scrub is in
        # progress or the pointer is resting on a control (the controls are
        # siblings, so hovering them doesn't re-arm the cell-hover timer),
        # postpone and check again.
        for c in self.cells:
            if (c._seek.dragging or c._seek.underMouse()
                    or c._pause_btn.underMouse() or c._live_btn.underMouse()):
                self._overlay_timer.start()
                return
        if (self._close_btn.underMouse() or self._mute_btn.underMouse()
                or self._vol.underMouse() or self._vol.dragging):
            self._overlay_timer.start()
            return
        for c in self.cells:
            c.show_overlays(False)
        for w in (self._close_btn, self._vol, self._mute_btn):
            w.hide()
        # The pointer rests over the video whatever the window state - hide it
        # along with the overlays (any movement brings both back). Cursor
        # shapes are per-widget, so this only blanks it over multiview. A
        # pointer resting on a resize edge keeps its handle shape instead.
        if self._edge_cursor_on:
            return
        if not self._cursor_hidden:
            self._cursor_hidden = True
            self.setCursor(Qt.CursorShape.BlankCursor)
            for c in self.cells:
                c.video.setCursor(Qt.CursorShape.BlankCursor)

    def _refresh_states(self) -> None:
        for c in self.cells:
            c.refresh_state()
        self._show_muted()
        # Changed without a word (muted, a remote): followed here.
        level = self._app_level()
        if level != self._vol.value() and not self._vol.dragging:
            self.set_level(level)

    def _maintain_sync(self) -> None:
        if self._automatic_sync is not None:
            from .multiview_sync import tick
            tick(self)

    def _cell_key(self, cell: "_MultiviewCell", event) -> None:
        if event.key() == Qt.Key.Key_Left:
            cell.seek(-10)
        elif event.key() == Qt.Key.Key_Right:
            cell.seek(10)
        elif event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            step = self.VOL_STEP if event.key() == Qt.Key.Key_Up else -self.VOL_STEP
            self._reveal_overlays()
            self._vol.setValue(self._vol.value() + step)

    def keyPressEvent(self, event) -> None:
        if self._focused and (event.key() == Qt.Key.Key_Menu or (
                event.key() == Qt.Key.Key_F10 and event.modifiers() == Qt.KeyboardModifier.ShiftModifier)):
            cell = self._focused
            self._cell_context_menu(cell, cell.mapToGlobal(cell.rect().center()))
            event.accept()
            return
        if event.key() == Qt.Key.Key_Space and self._focused is not None:
            self._focused.toggle_pause()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape:
            if self.isMaximized() or self.isFullScreen():
                self._show_cursor()
                self.showNormal()   # step out of maximize first
            else:
                self.close()        # no title-bar X when frameless
            event.accept()
            return
        super().keyPressEvent(event)

    def remap(self) -> None:
        """Shown anew - hidden and shown again, its place kept, as a change
        of its flags does (``_apply_flags``): where the desktop ignored a
        request to raise it, a newly mapped window comes on top."""
        geo = self.geometry()
        self.hide()
        self.setGeometry(geo)
        self.show()
        self.raise_()
        self.activateWindow()

    def changeEvent(self, event) -> None:
        if event.type() == QEvent.Type.ActivationChange:
            self.left_at = None if self.isActiveWindow() else time.monotonic()
        super().changeEvent(event)

    def in_front(self) -> bool:
        """Whether the grid is the window in front: shown and not
        minimised, and the active window, kept on top, or the one the
        activation just left (``JUST_LEFT_S``) - a click on the main
        window's menu bar takes it from the grid as the menu opens."""
        if not self.isVisible() or self.isMinimized():
            return False
        if self.isActiveWindow() or self.windowFlags() & Qt.WindowType.WindowStaysOnTopHint:
            return True
        left = self.left_at
        return left is not None and time.monotonic() - left <= JUST_LEFT_S

    def closeEvent(self, event) -> None:
        event.ignore()
        self._owner._close_multiview(hand_back=True)
