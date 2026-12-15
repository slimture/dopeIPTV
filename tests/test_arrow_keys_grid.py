"""Left and Right while something plays: the arrows seek what plays from
the picture and from a list of rows (where they would move nothing), but
a view that moves with them keeps them - the Movies place's posters, a
grid of channels, a row of cards that scrolls sideways, the guide, a
series' seasons, a switch, a window that reads them itself. Up and Down
moved in the posters; Left and Right sought the film instead."""
from __future__ import annotations

import os
import types

import pytest

pytest.importorskip("PyQt6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QEvent, QObject, Qt  # noqa: E402
from PyQt6.QtGui import QKeyEvent  # noqa: E402
from PyQt6.QtWidgets import (  # noqa: E402
    QApplication, QHBoxLayout, QListView, QPushButton, QWidget,
)

app = QApplication.instance() or QApplication([])


def _shown(w):
    w.resize(400, 300)
    w.show()
    app.processEvents()
    return w


def _key(kind, key=Qt.Key.Key_Right, mods=Qt.KeyboardModifier.NoModifier, repeat=False):
    return QKeyEvent(kind, key, mods, "", repeat)


def test_a_grid_or_a_sideways_row_keeps_the_arrows_a_list_of_rows_does_not():
    from dopeiptv.media.embedded import sideways_view
    from dopeiptv.ui import media_cards as mc
    grid = _shown(mc.CardView(None, "poster"))
    rows = _shown(mc.CardView(None, "list"))
    strip = _shown(mc.CardStrip(None))
    icons = QListView()
    icons.setViewMode(QListView.ViewMode.IconMode)
    _shown(icons)
    plain = _shown(QListView())
    try:
        assert sideways_view(grid) and sideways_view(strip) and sideways_view(icons)
        assert not sideways_view(rows) and not sideways_view(plain)
        grid.set_layout("list")
        assert not sideways_view(grid)
        grid.set_layout("poster")
        assert sideways_view(grid)
        assert not sideways_view(None)
        grid.hide()
        assert not sideways_view(grid)          # nothing hidden has the keys
    finally:
        for w in (grid, rows, strip, icons, plain):
            w.close()


def test_a_view_says_so_itself_and_its_buttons_with_it():
    from dopeiptv.media.embedded import sideways_view

    class Switch(QWidget):
        takes_sideways = True

    class Folder(QListView):
        on_star = False

        def takes_sideways(self):
            return self.on_star

    box = QWidget()
    lay = QHBoxLayout(box)
    sw = Switch()
    QHBoxLayout(sw).addWidget(btn := QPushButton("Grid"))
    lone = QPushButton("Play")
    folder = Folder()
    for w in (sw, lone, folder):
        lay.addWidget(w)
    _shown(box)
    try:
        assert sideways_view(sw) and sideways_view(btn)
        assert not sideways_view(lone)
        assert not sideways_view(folder)        # its own word over the list's
        folder.on_star = True
        assert sideways_view(folder)
    finally:
        box.close()


def test_the_app_views_that_read_left_and_right_say_so():
    from dopeiptv.ui import (
        box_tools, channel_list, epg_grid, fav_folder_dialog, media_cards, mitt_page,
        multiview_window, profiles_ui, series_cards, server_viewer_dialog, teletext_view,
    )
    for cls in (series_cards.EpisodeView, epg_grid._GridView, epg_grid.EpgGrid,
                media_cards.Segmented, mitt_page.ChipBar, fav_folder_dialog.ChoiceGrid,
                profiles_ui.ProfilePicker, server_viewer_dialog.ViewerDialog,
                teletext_view.TeletextDialog, box_tools.BoxRemoteDialog,
                multiview_window._MultiviewWindow):
        assert cls.takes_sideways is True, cls
    assert callable(channel_list.FolderDropList.takes_sideways)


class _Player:
    """What the filter asks of the player: a film that can be sought."""

    def __init__(self):
        self.current_url = "http://film"
        self._seek_mode = "film"
        self.pressed, self.released = [], []

    def _mpv_seekable(self):
        return True

    def _on_seek_key_press(self, e):
        self.pressed.append(e.key())

    def _on_seek_key_release(self, e):
        self.released.append(e.key())


def _filter(monkeypatch, focus):
    from dopeiptv.media import embedded
    filt = embedded._MacInputFilter(QObject())
    app.removeEventFilter(filt)
    filt._player = _Player()
    monkeypatch.setattr(embedded.QApplication, "focusWidget", staticmethod(lambda: focus))
    return filt


def test_the_posters_take_left_and_right_while_a_film_plays(monkeypatch):
    from dopeiptv.ui import media_cards as mc
    grid = _shown(mc.CardView(None, "poster"))
    try:
        filt = _filter(monkeypatch, grid)
        p = filt._player
        assert filt._handle_seek_key(_key(QEvent.Type.KeyPress), True) is False
        assert filt._handle_seek_key(_key(QEvent.Type.KeyPress, Qt.Key.Key_Left), True) is False
        assert p.pressed == []                  # no seek: the grid moves
        # A release still stops a seek held down before the focus came.
        assert filt._handle_seek_key(_key(QEvent.Type.KeyRelease), False) is True
        assert p.released == [Qt.Key.Key_Right]
        grid.set_layout("list")                 # rows: the arrows seek as ever
        assert filt._handle_seek_key(_key(QEvent.Type.KeyPress), True) is True
        assert p.pressed == [Qt.Key.Key_Right]
    finally:
        grid.close()


def test_the_picture_and_a_plain_button_still_seek(monkeypatch):
    lone = _shown(QPushButton("Play"))
    try:
        filt = _filter(monkeypatch, lone)
        assert filt._handle_seek_key(_key(QEvent.Type.KeyPress), True) is True
        assert filt._player.pressed == [Qt.Key.Key_Right]
        filt = _filter(monkeypatch, None)        # nothing has the keys
        assert filt._handle_seek_key(_key(QEvent.Type.KeyPress), True) is True
    finally:
        lone.close()


def test_the_window_leaves_a_grids_arrow_at_its_edge_alone(monkeypatch):
    from dopeiptv.ui import media_cards as mc, mw_shortcuts
    grid = _shown(mc.CardView(None, "poster"))
    scrubbed = []
    player = types.SimpleNamespace(isVisible=lambda: True,
                                   arrow_scrub=lambda back, step=False: scrubbed.append(back) or True)
    win = types.SimpleNamespace(player=player)
    try:
        monkeypatch.setattr(mw_shortcuts.QApplication, "focusWidget", staticmethod(lambda: grid))
        handle = mw_shortcuts._ShortcutsMixin._handle_player_arrow
        assert handle(win, Qt.Key.Key_Right) is False and scrubbed == []
        grid.set_layout("list")
        assert handle(win, Qt.Key.Key_Left) is True and scrubbed == [True]
    finally:
        grid.close()
