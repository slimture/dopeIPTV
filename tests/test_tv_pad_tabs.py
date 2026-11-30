"""A game controller in TV mode as console apps have it (#49), and a page
that stays seen under gamescope (#50).

- LB/RB pick the tab before or after on the page, round from the last to
  the first and back (#58); the focus stays on the tabs when it was there,
  else goes into the screen. The triggers step a list by a page there. Over the picture
  they stay channel -/+ and rewind / fast forward (tests/test_tv_mode.py
  drives that through the window).
- The page's legend says it with the pad's own shoulders while a pad is in
  use; the info bar over the picture leaves it out (its labels have none).
- Under gamescope, Steam's menu over a still page reached the stream only
  when the app drew something new: the clock is drawn again once a second
  while the page shows there, and nowhere else.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_APP = None


def _app():
    from PyQt6.QtWidgets import QApplication
    global _APP
    _APP = QApplication.instance() or QApplication([])   # kept alive
    return _APP


class _Win:
    def _tv_has_picture(self):
        return False

    def _tv_now_title(self):
        return ""


def _page():
    from dopeiptv.ui import tv_mode
    from dopeiptv.ui.tv_widgets import TvTile
    _app()
    page = tv_mode.TvPage(_Win())

    class One(tv_mode.TvScreen):
        def __init__(self, page, key):
            super().__init__(page)
            self.key = key
            self.tile = TvTile(key, parent=self)
            self.paged: list[str] = []

        def focusables(self):
            return [self.tile]

        def page_step(self, cur, direction):
            self.paged.append(direction)
            return True

    for key, _label in page.TABS:
        scr = One(page, key)
        page.screens[key] = scr
        page.stack.addWidget(scr)
    page.show_screen("home", focus=False)
    return page


def test_the_shoulders_pick_the_tab_before_and_after():
    page = _page()
    keys = [k for k, _ in page.TABS]
    page.set_focus(page.screens["home"].tile)
    assert page.handle("tab_next")
    assert page.current == keys[1]
    assert page.focus_widget() is page.screens[keys[1]].tile     # into the screen
    page.set_focus(page.tab(keys[1]))
    assert page.handle("tab_next")
    assert page.current == keys[2] and page.focus_widget() is page.tab(keys[2])   # on the tabs
    assert page.handle("tab_prev") and page.current == keys[1]
    assert page.handle("tab_prev") and page.current == keys[0]
    assert page.handle("tab_prev") and page.current == keys[-1]  # round to the last (#58)
    assert page.handle("tab_next") and page.current == keys[0]   # and back to the first
    page.show_screen(keys[-1])
    assert page.handle("tab_next") and page.current == keys[0]


def test_a_pads_shoulder_never_repeats_so_it_never_spins_round_the_tabs():
    """#58 and #59: a held direction repeats, a held shoulder acts once."""
    from dopeiptv.core import tv_input
    assert "tab_prev" not in tv_input.PAD_REPEATS and "tab_next" not in tv_input.PAD_REPEATS
    rep = tv_input.Repeater()
    rep.press("rb", "tab_next", 0.0)
    assert rep.due(5.0) == [] and rep.wait(5.0) is None


def test_from_a_screen_that_is_no_tab():
    page = _page()
    page.current = "profiles"
    page.handle("tab_next")
    assert page.current == page.TABS[0][0]
    page.current = "profiles"
    page.handle("tab_prev")
    assert page.current == page.TABS[-1][0]


def test_the_triggers_and_the_remote_page_a_list():
    page = _page()
    scr = page.screens["home"]
    page.set_focus(scr.tile)
    for action in ("rewind", "fast_forward", "ch_up", "ch_down"):
        assert page.handle(action)
    assert scr.paged == ["up", "down", "up", "down"]
    assert page.current == "home"                               # Ch+/- never a tab


def test_the_legend_names_the_shoulders_only_with_a_pad():
    from dopeiptv.core import tv_input
    from dopeiptv.i18n import tr
    page = _page()
    assert page.legend._labels["tabs"] == tr("tv_key_tabs")
    assert "tabs" not in page.legend_labels()                   # the info bar's and the phone's
    from PyQt6.QtGui import QImage, QPainter

    from dopeiptv.ui.tv_widgets import paint_keys

    def drawn(pad):
        img = QImage(1600, 40, QImage.Format.Format_ARGB32)
        img.fill(0)
        p = QPainter(img)
        paint_keys(p, 0.0, 0.0, 40.0, page.legend._labels, pad)
        p.end()
        right = max((x for x in range(img.width()) for y in range(0, 40, 4)
                     if img.pixelColor(x, y).alpha()), default=0)
        return right

    without = drawn({})
    colours_only = drawn({k: v for k, v in tv_input.pad_labels(tv_input.XBOX).items()
                          if not k.startswith("tab_")})
    with_pad = drawn(tv_input.pad_labels(tv_input.XBOX))
    assert with_pad > colours_only                             # the tabs said after the colours
    assert without > 0


def test_under_gamescope():
    from dopeiptv.ui.tv_mode import under_gamescope
    assert under_gamescope({"GAMESCOPE_WAYLAND_DISPLAY": "gamescope-0"})
    assert under_gamescope({"XDG_CURRENT_DESKTOP": "gamescope"})
    assert under_gamescope({"XDG_CURRENT_DESKTOP": "KDE:Gamescope"})
    assert not under_gamescope({"XDG_CURRENT_DESKTOP": "GNOME"})
    assert not under_gamescope({"XDG_CURRENT_DESKTOP": "notgamescope"})
    assert not under_gamescope({"GAMESCOPE_WAYLAND_DISPLAY": ""})
    assert not under_gamescope({})


def test_the_clock_is_drawn_again_each_second_under_gamescope(monkeypatch):
    from PyQt6.QtCore import QCoreApplication, QEvent

    from dopeiptv.ui import tv_mode
    monkeypatch.delenv("GAMESCOPE_WAYLAND_DISPLAY", raising=False)
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "GNOME")
    assert _page()._wake_timer is None                          # nowhere else

    monkeypatch.setenv("GAMESCOPE_WAYLAND_DISPLAY", "gamescope-0")
    page = _page()
    timer = page._wake_timer
    assert timer is not None and timer.interval() == tv_mode.WAKE_MS == 1000
    assert not timer.isActive()                                 # only while the page shows
    painted: list[int] = []
    from PyQt6.QtCore import QObject

    class Paints(QObject):
        def eventFilter(self, obj, ev):  # noqa: N802 - Qt's name
            if ev.type() == QEvent.Type.Paint:
                painted.append(1)
            return False

    spy = Paints()
    page.clock.installEventFilter(spy)
    page.resize(1280, 720)
    page.show()
    QCoreApplication.processEvents()
    assert timer.isActive()
    painted.clear()
    timer.timeout.emit()                                        # a second on: drawn again, unchanged
    for _ in range(5):
        QCoreApplication.processEvents()
    assert painted
    page.hide()
    assert not timer.isActive()


def test_a_paused_picture_is_drawn_again_each_second_under_gamescope(monkeypatch):
    """Over a paused picture nothing was drawn, so Steam's menu never reached
    the screen (#51): under gamescope the picture's last frame is drawn
    again once a second while it is paused - nowhere else, never while it
    plays, and the wake stops with the pause or the stream."""
    from pathlib import Path

    from PyQt6.QtCore import QObject

    from dopeiptv.ui import mw_tv, tv_mode
    _app()

    class Video:
        drawn = 0

        def update(self, *a):
            Video.drawn += 1

    class Player:
        _paused, current_url, video = True, "http://x/1.ts", Video()

    class Host(QObject, mw_tv._TvMixin):
        player = Player()

    monkeypatch.delenv("GAMESCOPE_WAYLAND_DISPLAY", raising=False)
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "GNOME")
    host = Host()
    host._gamescope_paused(True)
    assert host._pause_wake is None                              # nowhere else

    monkeypatch.setenv("GAMESCOPE_WAYLAND_DISPLAY", "gamescope-0")
    host._gamescope_paused(True)
    timer = host._pause_wake
    assert timer is not None and timer.isActive() and timer.interval() == tv_mode.WAKE_MS
    timer.timeout.emit()                                         # a second on: drawn again
    assert Video.drawn == 1
    host._gamescope_paused(False)                                # playing: it draws itself
    assert not timer.isActive()

    host._gamescope_paused(True)
    Player._paused = False                                       # the pause ended unsaid
    timer.timeout.emit()
    assert Video.drawn == 1 and not timer.isActive()
    Player._paused, Player.current_url = True, None              # stopped
    host._gamescope_paused(True)
    timer.timeout.emit()
    assert Video.drawn == 1 and not timer.isActive()
    src = (Path(mw_tv.__file__).parent / "mw_build_detail.py").read_text(encoding="utf-8")
    assert "self.player.paused_changed.connect(self._gamescope_paused)" in src
