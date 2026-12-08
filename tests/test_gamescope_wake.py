"""Under gamescope the window draws while Steam's menu is up (#53,
dopeiptv/ui/gamescope_wake.py): from the pointer leaving the window to its
coming back, one pixel about thirty times a second and a paused picture
with it, at most a few minutes - and nothing outside gamescope."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_APP = None


def _app():
    from PyQt6.QtWidgets import QApplication
    global _APP
    _APP = QApplication.instance() or QApplication([])   # kept alive
    return _APP


def _window():
    from PyQt6.QtWidgets import QWidget

    class Win(QWidget):
        def __init__(self):
            super().__init__()
            self.drawn: list = []

        def update(self, *a):
            self.drawn.append(a)
    w = Win()
    w.resize(200, 120)
    w.show()
    return w


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _send(obj, kind):
    from PyQt6.QtCore import QEvent
    from PyQt6.QtWidgets import QApplication
    QApplication.sendEvent(obj, QEvent(kind))


def test_from_leave_to_enter_the_window_draws_about_thirty_times_a_second():
    from PyQt6.QtCore import QEvent, QRect

    from dopeiptv.ui import gamescope_wake as gw
    _app()
    w = _window()
    wake = gw.OverlayWake(clock=_Clock())
    wake.watch(w)
    assert not wake.drawing                       # nothing while no menu is up
    _send(w, QEvent.Type.Leave)                   # Steam's menu takes the pointer
    assert wake.drawing and wake._timer.interval() == gw.FRAME_MS
    assert 25 <= 1000 / gw.FRAME_MS <= 40
    wake._tick()
    wake._tick()
    assert w.drawn == [(QRect(0, 0, 1, 1),)] * 2 and wake.frames == 2
    _send(w, QEvent.Type.Enter)                   # the menu closed
    assert not wake.drawing
    wake._tick()                                  # a frame already on its way
    assert len(w.drawn) == 2
    w.close()


def test_a_paused_picture_is_drawn_with_each_frame_a_playing_one_draws_itself():
    from PyQt6.QtCore import QEvent

    from dopeiptv.ui import gamescope_wake as gw
    _app()
    w = _window()

    class Video:
        drawn = 0

        def update(self, *a):
            Video.drawn += 1
    paused = {"video": Video()}
    wake = gw.OverlayWake(paused_video=lambda: paused["video"], clock=_Clock())
    wake.watch(w)
    _send(w, QEvent.Type.Leave)
    wake._tick()
    assert Video.drawn == 1
    paused["video"] = None                        # playing again
    wake._tick()
    assert Video.drawn == 1 and len(w.drawn) == 2
    wake.stop()
    w.close()


def test_it_stops_at_its_most_should_enter_never_come_and_with_the_window():
    from PyQt6.QtCore import QEvent

    from dopeiptv.ui import gamescope_wake as gw
    _app()
    w = _window()
    clock = _Clock()
    wake = gw.OverlayWake(clock=clock)
    wake.watch(w)
    _send(w, QEvent.Type.Leave)
    clock.now += gw.MOST_S - 1
    wake._tick()
    assert wake.drawing and len(w.drawn) == 1
    clock.now += 2                                # past its most: stopped
    wake._tick()
    assert not wake.drawing and len(w.drawn) == 1
    assert 60 <= gw.MOST_S <= 600                 # a few minutes

    _send(w, QEvent.Type.Leave)                   # a Leave again: a new span
    assert wake.drawing
    w.hide()                                      # the window gone
    assert not wake.drawing
    _send(w, QEvent.Type.Leave)
    w.close()
    wake._tick()
    assert not wake.drawing


def test_a_leave_inside_the_window_starts_nothing():
    """Leave reaches a widget the pointer leaves for another inside the same
    window; only the window itself left is Steam's menu."""
    from PyQt6.QtCore import QEvent
    from PyQt6.QtWidgets import QPushButton

    from dopeiptv.ui import gamescope_wake as gw
    _app()
    w = _window()
    child = QPushButton("x", w)
    wake = gw.OverlayWake(clock=_Clock())
    wake.watch(w)
    child.installEventFilter(wake)                # even if it heard a child
    _send(child, QEvent.Type.Leave)
    assert not wake.drawing
    w.close()


def test_a_window_that_takes_the_focus_is_watched_too():
    from PyQt6.QtCore import QEvent

    from dopeiptv.ui import gamescope_wake as gw
    _app()
    main = _window()
    wake = gw.OverlayWake(clock=_Clock())
    wake.watch(main)
    dialog = _window()                            # a dialog in front
    wake._focus_moved(None)
    _send(dialog, QEvent.Type.Leave)
    assert wake.drawing and wake._left is dialog
    _send(main, QEvent.Type.Enter)                # back anywhere: stopped
    assert not wake.drawing
    dialog.close()
    main.close()


def test_the_window_arms_it_only_under_gamescope(monkeypatch):
    from PyQt6.QtWidgets import QWidget

    from dopeiptv.ui import gamescope_wake as gw
    from dopeiptv.ui import mw_tv
    _app()

    class Player:
        _paused, current_url, video = True, "http://x/1.ts", object()

    class Host(QWidget, mw_tv._TvMixin):
        player = Player()

    monkeypatch.delenv("GAMESCOPE_WAYLAND_DISPLAY", raising=False)
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "GNOME")
    host = Host()
    host._gamescope_arm()
    assert host._overlay_wake is None                            # nowhere else

    monkeypatch.setenv("GAMESCOPE_WAYLAND_DISPLAY", "gamescope-0")
    host._gamescope_arm()
    wake = host._overlay_wake
    assert isinstance(wake, gw.OverlayWake)
    host._gamescope_arm()
    assert host._overlay_wake is wake                            # armed once
    assert wake._paused_video() is Player.video                  # paused: drawn
    Player._paused = False
    assert wake._paused_video() is None                          # playing: itself
    Player._paused, Player.current_url = True, None
    assert wake._paused_video() is None                          # stopped: nothing
    host.close()
    # The keeper it armed with it filters the whole application: taken away
    # now, not whenever the window happens to be collected - a later test's
    # top-level view was moved and resized by it (test_home_channel_tiles).
    from PyQt6.QtWidgets import QApplication
    keeper = getattr(host, "_origin_keeper", None)
    if keeper is not None:
        QApplication.instance().removeEventFilter(keeper)
        keeper.deleteLater()
        host._origin_keeper = None


def test_the_window_arms_it_as_it_starts():
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "dopeiptv" / "ui"
           / "main_window.py").read_text(encoding="utf-8")
    assert "self._gamescope_arm()" in src
