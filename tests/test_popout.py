"""Object-graph regression test for the detached ("pop out") player.

On Linux the pop-out MIRRORS the stream into the new window (raster mirror by
default - see _RasterMirror): the one real player widget is NEVER reparented,
its control bar moves into the pop-out, and docking back must restore
everything. If that graph is wrong the shared player is orphaned or destroyed
and playback breaks, so guard it:

- popping out creates the pop-out window with a mirror child; the player (and
  its mpv/GL surface) stays docked in the detail pane;
- the control bar moves into the pop-out and comes back on dock-in;
- window toggles (fullscreen, on-top, frameless, auto-hide) neither raise nor
  leak state;
- closing the pop-out window docks back rather than destroying anything.

The assertions run in a subprocess. GL/mpv teardown on the offscreen platform
can abort at Qt's interpreter-exit (the app itself sidesteps this via
os._exit); that teardown abort is not a product fault, so we assert on the
child's success marker and ignore its exit status. Runs headless: the GL
render context can't build there, so this checks the widget graph and mode
flags, not on-screen rendering.
"""

import os
import subprocess
import sys

import pytest

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_CHILD = r"""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QPushButton, QVBoxLayout, QWidget)
from dopeiptv.media.embedded import EmbeddedPlayer
from dopeiptv.ui.mw_popout import _PopoutMixin, _use_mirror_popout

app = QApplication.instance() or QApplication([])
# Linux and macOS mirror the stream into the pop-out; Windows moves the
# player itself there (test_windows_pops_out_by_reparenting).
MIRROR = _use_mirror_popout()


class Host(QMainWindow, _PopoutMixin):
    def __init__(self):
        super().__init__()
        import tempfile
        self.settings = QSettings(os.path.join(tempfile.mkdtemp(), "popout.ini"),
                                  QSettings.Format.IniFormat)
        self._pip_win = None
        self._popout_win = None
        self._popout_placeholder = None
        self._player_fs = False
        self._det = QWidget()
        lay = QVBoxLayout(self._det)
        lay.setContentsMargins(0, 0, 0, 0)
        self.player = EmbeddedPlayer()
        lay.addWidget(self.player, 1)
        self.setCentralWidget(self._det)

    def _exit_pip(self):
        pass

    def _exit_player_fullscreen(self):
        pass


def buttons(w):
    return [c for c in w._det.children() if isinstance(c, QPushButton)]


h = Host()
if h.player is None:
    print("SKIP_NO_PLAYER")
    raise SystemExit(0)
det, player = h._det, h.player
assert player.parent() is det

# Pop out: a mirror child appears in the pop-out window; the player - and with
# it the mpv instance and GL surface - is NEVER reparented out of the pane.
h._toggle_popout()
app.processEvents()
assert h._popout_win is not None
if MIRROR:
    assert player.parent() is det, "the real player must stay docked"
    assert getattr(h, "_popout_mirror", None) is not None
    assert h._popout_mirror.parent() is h._popout_win
    assert player.bar.parent() is not player, "control bar moves to the pop-out"
    assert buttons(h) == [], "no placeholder button in the pane (player stays)"
    h._reveal_popout_center()
    assert h._popout_center.isHidden()
    player._sync_pause_label(True)
    h._reveal_popout_center()
    assert not h._popout_center.isHidden()
    player._sync_pause_label(False)
    assert h._popout_center.isHidden()  # resume without moving the pointer
else:
    # Windows: the player itself, its bar with it; a placeholder holds its
    # place in the pane and brings it home when clicked.
    assert player.parent() is h._popout_win, "the player moves to the window"
    assert getattr(h, "_popout_mirror", None) is None
    assert player.bar.parent() is player
    assert buttons(h) == [h._popout_placeholder]

# Pop-out fullscreen toggles must not raise.
h._popout_fs_toggled_at = 0.0
h._toggle_popout_fullscreen()
app.processEvents()
h._popout_fs_toggled_at = 0.0
h._toggle_popout_fullscreen()
app.processEvents()

# Always-on-top toggle (the right-click menu action that replaced PiP's) must
# flip the window flag and persist the choice.
from PyQt6.QtCore import Qt
h._set_popout_on_top(True)
app.processEvents()
assert bool(h._popout_win.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
assert h.settings.value("popout_on_top") == "true"
h._set_popout_on_top(False)
app.processEvents()
assert not bool(h._popout_win.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)

# Frameless (no title bar) is the default; the toggle can restore it.
assert bool(h._popout_win.windowFlags() & Qt.WindowType.FramelessWindowHint)
h._set_popout_frameless(False)
app.processEvents()
assert not bool(h._popout_win.windowFlags() & Qt.WindowType.FramelessWindowHint)
assert h.settings.value("popout_frameless") == "false"
h._set_popout_frameless(True)
app.processEvents()
assert bool(h._popout_win.windowFlags() & Qt.WindowType.FramelessWindowHint)

# Auto-hide-controls toggle persists and drives the player flag (default on).
assert h.player._popout_autohide is True
h._set_popout_autohide(False)
assert h.settings.value("popout_autohide") == "false"
assert h.player._popout_autohide is False
h._set_popout_autohide(True)
assert h.player._popout_autohide is True

# A frameless window has no grips, so the video's own edges resize it.
from PyQt6.QtCore import QPoint, QRect
E = Qt.Edge
win = h._popout_win
win.setGeometry(QRect(100, 100, 800, 500))
app.processEvents()
g = win.frameGeometry()
assert not h._popout_resize_edges(g.center())          # middle: plain click
assert h._popout_resize_edges(
    QPoint(g.left() + 1, g.top() + 1)) == (E.LeftEdge | E.TopEdge)
assert h._popout_resize_edges(
    QPoint(g.right() - 1, g.bottom() - 1)) == (E.RightEdge | E.BottomEdge)
assert h._popout_resize_edges(
    QPoint(g.right() - 1, g.center().y())) == E.RightEdge
assert h._popout_resize_edges(
    QPoint(g.center().x(), g.top() + 1)) == E.TopEdge

# With the title bar on, the system frame owns resizing again.
h._set_popout_frameless(False)
app.processEvents()
assert not h._popout_resize_edges(QPoint(g.left() + 1, g.top() + 1))
h._set_popout_frameless(True)
app.processEvents()

# Dragging the bottom-right corner grows the window and leaves the opposite
# corner where it was. Headless there is no window manager to hand the drag
# to, so this exercises the fallback that also runs on macOS.
win.setGeometry(QRect(100, 100, 800, 500))
app.processEvents()
g = QRect(win.geometry())
h._start_popout_resize(E.RightEdge | E.BottomEdge,
                       QPoint(g.right(), g.bottom()))
assert h._popout_resize is not None, "expected the manual resize fallback"
h._drag_popout_resize(QPoint(g.right() + 120, g.bottom() + 60))
app.processEvents()
ng = win.geometry()
assert ng.topLeft() == g.topLeft(), (ng, g)
assert (ng.width(), ng.height()) == (g.width() + 120, g.height() + 60), ng
# It cannot be squeezed below the minimum size.
h._drag_popout_resize(QPoint(g.left(), g.top()))
app.processEvents()
assert win.width() >= h.POPOUT_MIN_W and win.height() >= h.POPOUT_MIN_H
h._popout_resize = None

# Escape while not fullscreen must not dock or raise; it only leaves
# fullscreen, so the window stays detached here.
h._popout_escape()
app.processEvents()
assert h._popout_win is not None

# Dock back in: mirror torn down, bar home, nothing left behind.
h._toggle_popout()
app.processEvents()
assert h._popout_win is None
assert getattr(h, "_popout_mirror", None) is None
assert player.parent() is det
assert player.bar.parent() is player, "control bar back on the player"
assert player._mirror is None
assert buttons(h) == []

# Closing the window docks back instead of destroying anything.
h._toggle_popout()
app.processEvents()
win = h._popout_win
win.close()
app.processEvents()
assert h._popout_win is None
assert player.parent() is det
assert player.bar.parent() is player

print("POPOUT_OK", flush=True)
"""


def test_popout_window_paths():
    try:
        import PyQt6  # noqa: F401
    except Exception:
        pytest.skip("PyQt6 not available")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    proc = subprocess.run(
        [sys.executable, "-c", _CHILD], capture_output=True, text=True,
        env=env, cwd=_REPO_ROOT, timeout=180)
    if "SKIP_NO_PLAYER" in proc.stdout:
        pytest.skip("embedded player unavailable (no libmpv)")
    # Exit status is ignored on purpose: offscreen GL/mpv teardown can abort
    # at interpreter exit after the checks have already run and printed.
    assert "POPOUT_OK" in proc.stdout, (
        f"pop-out checks failed\n"
        f"stdout={proc.stdout!r}\nstderr={proc.stderr[-2000:]!r}")


# The bars over the video stay above the pop-out's control bar. With
# auto-hide the bar fades, the video grows into its room, and the pointer
# coming back reveals the DVR row and the bar together: the row was placed
# against the taller video and lay over the control bar.
_BARS_CHILD = _CHILD[:_CHILD.index("h = Host()")] + r"""
import faulthandler
faulthandler.enable()
from dopeiptv.core.gcguard import GcGuard
GcGuard(app)      # as app.py does: cycles collected on the GUI thread only
h = Host()
h.show()
p = h.player
if p is None:
    print("SKIP_NO_PLAYER")
    raise SystemExit(0)
h.settings.setValue("popout_autohide", "true")
h._toggle_popout()
win = h._popout_win
win.resize(800, 450)

def spin():
    for _ in range(10):
        app.processEvents()

def clear_of_bar(bar_widget, name):
    top = p.bar.mapTo(win, p.bar.rect().topLeft()).y()
    bottom = bar_widget.geometry().bottom() + 1
    assert bottom <= top, f"{name} ends at {bottom}, the control bar starts at {top}"

spin()
# The DVR row, revealed by the pointer while the control bar is away.
p._local_buffer_enabled = True
p._local_buffer_ready = True
p.bar.hide(); spin()
p.reveal_pop_overlays(); spin()
assert p.bar.isVisible() and p.local_buffer_bar.isVisible()
clear_of_bar(p.local_buffer_bar, "the DVR row")
p.local_buffer_bar.hide()
p._local_buffer_enabled = False

# The timeshift timeline, shown (an arrow key) while the bar is away and
# still up when the bar comes back.
p._seek_mode = "timeline"
p.enter_timeshift(120); spin()
p.bar.hide(); p.ts_timeline.hide(); spin()
p._timeline_step(-5); spin()
assert p.ts_timeline.isVisible()
p._reveal_popout_bar(); spin()
clear_of_bar(p.ts_timeline, "the timeshift timeline")
print("POPOUT_BARS_OK", flush=True)
"""


def test_popout_bars_stay_above_the_control_bar():
    try:
        import PyQt6  # noqa: F401
    except Exception:
        pytest.skip("PyQt6 not available")
    proc = subprocess.run(
        [sys.executable, "-c", _BARS_CHILD], capture_output=True, text=True,
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
        cwd=_REPO_ROOT, timeout=180)
    if "SKIP_NO_PLAYER" in proc.stdout:
        pytest.skip("embedded player unavailable (no libmpv)")
    assert "POPOUT_BARS_OK" in proc.stdout, (
        f"pop-out bar checks failed\nstdout={proc.stdout!r}\n"
        f"stderr={proc.stderr[-2000:]!r}")


_WIN32_CHILD = r"""
import os, sys
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication, QMainWindow, QVBoxLayout, QWidget
from dopeiptv.media.embedded import EmbeddedPlayer
from dopeiptv.ui.mw_popout import _PopoutMixin, _use_mirror_popout

# Fake the platform only AFTER every import. Setting it first makes the
# stdlib take its Windows branches on a Linux host - shutil reaches for
# _winapi and the whole child dies before reaching the assertions.
sys.platform = "win32"

app = QApplication.instance() or QApplication([])
assert _use_mirror_popout() is False, "win32 must take the reparent path"


class Host(QMainWindow, _PopoutMixin):
    def __init__(self):
        super().__init__()
        self.settings = QSettings("dopeiptv-test", "popout-win32")
        self.settings.clear()
        self._popout_win = None
        self._popout_placeholder = None
        self._player_fs = False
        self._det = QWidget()
        QVBoxLayout(self._det).setContentsMargins(0, 0, 0, 0)
        self.player = EmbeddedPlayer()
        self._det.layout().addWidget(self.player, 1)
        self.setCentralWidget(self._det)

    def _exit_player_fullscreen(self):
        pass


h = Host()
det, player = h._det, h.player
h._toggle_popout(); app.processEvents()
assert h._popout_win is not None
assert player.parent() is h._popout_win, "the player itself moves to the window"
assert getattr(h, "_popout_mirror", None) is None, "no mirror is built on win32"
assert player._popout_mode is True
h._toggle_popout(); app.processEvents()
assert h._popout_win is None
assert player.parent() is det, "and comes back on dock-in"
assert player._popout_mode is False
print("WIN32_POPOUT_OK")
"""


def test_windows_pops_out_by_reparenting():
    """Windows moves the real player into the pop-out window.

    It was put on the macOS mirror path in 1.2.0 and shipped as "experimental,
    not sufficiently tested" - it wasn't: the GL mirror drew upside down and
    then black, the raster mirror managed one frame and froze. Both work around
    defects Windows does not have. Platform is faked, so this runs anywhere.
    """
    try:
        import PyQt6  # noqa: F401
    except Exception:
        pytest.skip("PyQt6 not available")
    proc = subprocess.run(
        [sys.executable, "-c", _WIN32_CHILD], capture_output=True, text=True,
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
        cwd=_REPO_ROOT, timeout=180)
    assert "WIN32_POPOUT_OK" in proc.stdout, (
        f"win32 pop-out checks failed\nstdout={proc.stdout!r}\n"
        f"stderr={proc.stderr[-1500:]!r}")


def test_a_popout_saved_on_an_unplugged_monitor_opens_on_this_one():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from types import SimpleNamespace

    from PyQt6.QtWidgets import QApplication
    from dopeiptv.ui.mw_popout import _PopoutMixin

    app = QApplication.instance() or QApplication([])   # noqa: F841
    screen = QApplication.primaryScreen()
    avail = screen.availableGeometry()
    store = {}
    w = SimpleNamespace(settings=SimpleNamespace(
        value=lambda k, d="": store.get(k, d)), screen=lambda: screen)

    # On a screen that is there: used as saved.
    store["popout_geometry"] = f"{avail.x() + 10},{avail.y() + 10},400,300"
    g = _PopoutMixin._saved_popout_geometry(w)
    assert (g.x(), g.y(), g.width(), g.height()) == (
        avail.x() + 10, avail.y() + 10, 400, 300)

    # Saved on a second monitor far to the right that is gone now.
    store["popout_geometry"] = f"{avail.right() + 2000},100,640,360"
    g = _PopoutMixin._saved_popout_geometry(w)
    assert avail.contains(g.center())
    assert (g.width(), g.height()) == (min(640, avail.width()),
                                       min(360, avail.height()))


_COVER_CHILD = _CHILD[:_CHILD.index("h = Host()")] + r"""
from PyQt6.QtCore import Qt

def spin():
    for _ in range(10):
        app.processEvents()

from dopeiptv.core import platform_macos as mac
from dopeiptv.ui import mw_popout
w = Host()
if w.player is None:
    print("SKIP_NO_PLAYER")
    raise SystemExit(0)
w.resize(500, 400)
w.show()
spin()
asked, seen = [], []
setattr(mac, "screen_to_itself", lambda on: asked.append(on))
setattr(mac, "appears_at_once", lambda view: asked.append("at once"))
setattr(mac, "notch_height", lambda name: 32)
setattr(mw_popout._PopoutWindow, "showEvent", lambda win, e: seen.append((win.geometry(), list(asked))))
setattr(mw_popout._PopoutWindow, "showFullScreen", lambda win: asked.append("macOS's own"))
w.settings.setValue("popout_on_top", "true")
w.settings.setValue("popout_geometry", "10,20,400,300")
w._fs_via_popout = True
w._popout_macos(cover=True)
spin()
win, whole = w._popout_win, w.screen().geometry()
assert seen[0] == (whole, [True, "at once"]), "it showed before it was the whole screen"
assert win.isFullScreen() and win.geometry() == whole
# Another app's window may still come over it, and it has no frame.
assert not win.windowFlags() & Qt.WindowType.WindowStaysOnTopHint
assert win.windowFlags() & Qt.WindowType.FramelessWindowHint
# The notch is outside the picture, and the edges are no resize handles.
assert w._popout_mirror.geometry().top() == 32
assert not w._popout_resize_edges(whole.topLeft())
# Its menu's choices are for the pop-out, not for this.
w._set_popout_frameless(False)
assert win.windowFlags() & Qt.WindowType.FramelessWindowHint and win.isVisible()
win.resize(300, 200)                        # the screen changed under it
win._fit_screen()
assert win.geometry() == whole
w._exit_popout()
spin()
assert asked == [True, "at once", False], "the Dock and the menu bar did not come back"
assert w.settings.value("popout_geometry") == "10,20,400,300"

# A pop-out of its own there and back: the same way, and where it was.
import sys
sys.platform = "darwin"
levels = []
setattr(mac, "set_window_level", lambda view, level=0: levels.append(level) or 3)
w.settings.setValue("popout_frameless", "true")
for _ in range(2):
    del asked[:], levels[:]
    w._fs_via_popout = False
    if w._popout_win is None:
        w._popout_macos()
    spin()
    win = w._popout_win
    win.setGeometry(30, 40, 420, 260); spin()
    at = win.geometry()
    w._popout_fs_toggled_at = 0
    w._toggle_popout_fullscreen(); spin()
    assert win.isFullScreen() and win.geometry() == whole and asked == [True, "at once"]
    assert levels == [0], "above every other app over the whole screen"
    assert w._popout_mirror.geometry().top() == 32
    w._popout_fs_toggled_at = 0
    w._toggle_popout_fullscreen(); spin()
    assert not win.isFullScreen() and win.geometry() == at and asked[-1] is False
    assert levels == [0, 3] and w._popout_mirror.geometry().top() == 0
# Docked from full screen: the window's own place is kept.
w._popout_fs_toggled_at = 0
w._toggle_popout_fullscreen(); spin()
w._set_popout_on_top(False)
w._exit_popout(); spin()
assert w.settings.value("popout_geometry") == "30,40,420,260" and asked[-1] is False
# With a title bar it is macOS's own.
w.settings.setValue("popout_frameless", "false")
w._popout_macos(); spin()
del asked[:]
w._popout_fs_toggled_at = 0
w._toggle_popout_fullscreen()
assert asked == ["macOS's own"]
print("COVER_OK", flush=True)
"""


@pytest.mark.skipif(sys.platform == "win32", reason="Windows moves the player itself")
def test_the_mini_player_s_maximize_on_a_mac_is_the_whole_screen_at_once():
    """No window of its own first, and none of macOS's full screen, whose
    animation drew the picture out of shape."""
    proc = subprocess.run(
        [sys.executable, "-c", _COVER_CHILD], capture_output=True, text=True,
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen"), cwd=_REPO_ROOT, timeout=180)
    if "SKIP_NO_PLAYER" in proc.stdout:
        pytest.skip("embedded player unavailable")
    assert "COVER_OK" in proc.stdout, f"{proc.stdout!r}\n{proc.stderr[-2000:]}"


def test_the_dock_and_the_menu_bar_come_back_as_they_were(monkeypatch):
    from types import SimpleNamespace

    from dopeiptv.core import platform_macos as mac
    monkeypatch.setattr(mac, "_shown_before", None)
    now = [2]
    app = SimpleNamespace(presentationOptions=lambda: now[-1], setPresentationOptions_=now.append)
    notched = SimpleNamespace(localizedName=lambda: "Built-in",
                              safeAreaInsets=lambda: SimpleNamespace(top=32.0))
    kit = SimpleNamespace(NSApplication=SimpleNamespace(sharedApplication=lambda: app),
                          NSScreen=SimpleNamespace(screens=lambda: [notched]))
    assert mac.screen_to_itself(True, kit) and mac.screen_to_itself(True, kit)
    assert mac.screen_to_itself(False, kit) and mac.screen_to_itself(False, kit)
    assert now == [2, 1 | 4, 2]
    assert mac.notch_height("Built-in", kit) == 32 and mac.notch_height("Other", kit) == 0
