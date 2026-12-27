"""Object-graph regression for the multiview grid.

Guards the grid/fill/focus logic: adding a channel lands it in the first free
cell and gives it audio focus; the per-channel helper builds the live URL; and
closing tears the window down. Runs the assertions in a subprocess because
four offscreen QOpenGLWidgets abort at Qt's interpreter-exit teardown (the app
sidesteps this via os._exit) - not a product fault, so we assert on the
child's success marker and ignore its exit status. Headless: the GL contexts
can't build, so this checks the widget graph, not on-screen video.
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
from PyQt6.QtWidgets import QApplication, QMainWindow
from dopeiptv.ui.mw_multiview import _MultiviewMixin

app = QApplication.instance() or QApplication([])


class Client:
    def live_url(self, sid, fmt):
        return "http://x/live/%s.%s" % (sid, fmt)

    def timeshift_urls(self, sid, start_dt, dur):
        base = "http://x/ts/%s/%s" % (sid, int(start_dt.timestamp()))
        return [base + ".ts", base + ".m3u8"]


class Wake:
    held = False

    def acquire(self, reason=""):
        self.held = True

    def release(self):
        self.held = False


class Host(QMainWindow, _MultiviewMixin):
    def __init__(self):
        super().__init__()
        self.settings = QSettings("dopeiptv-test", "mv")
        self.settings.clear()
        self.client = Client()
        self.wake = Wake()
        self._multiview_win = None
        self._item_key, self._lock_may = (lambda it: it.get("stream_id")), (lambda *a: True)


h = Host()
# Skip the one-time "multiview needs N connections" info dialog (it's modal
# and would block this headless run).
h.settings.setValue("mv_info_seen", "true")
assert h._multiview_win is None

# The sidebar button is a toggle for an EMPTY grid: open, press again ->
# closed. (With streams running it must NOT toggle - checked further down.)
h._show_multiview()
app.processEvents()
assert h._multiview_win is not None and h._multiview_win.isVisible()
h._show_multiview()
app.processEvents()
assert h._multiview_win is None

# First add opens the window and fills cell 0, which takes focus.
h.add_to_multiview("http://x/live/1.ts", "One")
app.processEvents()
w = h._multiview_win
# Watching multiview keeps the screensaver away.
assert h.wake.held
assert w is not None and len(w.cells) == 4
assert w.cells[0].url == "http://x/live/1.ts"
assert w._focused is w.cells[0]

# Second add -> next free cell, focus follows.
h.add_to_multiview("http://x/live/2.ts", "Two")
app.processEvents()
assert w.cells[1].url == "http://x/live/2.ts"
assert w._focused is w.cells[1]

# Focusing a cell unmutes it and mutes the rest (one audio at a time).
w._focus_cell(w.cells[0])
app.processEvents()
assert w.cells[0]._focused and not w.cells[1]._focused
assert not w.cells[0].is_muted() and w.cells[1].is_muted()

# Single-click only focuses now (no accidental mute while grabbing to drag);
# mute is a right-click action driven through set_muted.
w.cells[0].set_muted(True)
app.processEvents()
assert w.cells[0].is_muted()
w.cells[0].set_muted(False)
app.processEvents()
assert not w.cells[0].is_muted()

# Swapping two cells exchanges their streams (right-click "Move / swap with").
w._focus_cell(w.cells[0])
u0, u1 = w.cells[0].url, w.cells[1].url
w._swap_cells(w.cells[0], w.cells[1])
app.processEvents()
assert w.cells[0].url == u1 and w.cells[1].url == u0

# The window is title-bar-less (frameless) by default.
from PyQt6.QtCore import Qt as _Qt
assert bool(w.windowFlags() & _Qt.WindowType.FramelessWindowHint)

# The channel-item helper builds the live URL (stream_format default 'ts').
h._add_channel_to_multiview({"stream_id": 5, "name": "Five"})
app.processEvents()
assert any(c.url and c.url.endswith("5.ts") for c in w.cells)
# A plain channel is not timeshift-capable (no tv_archive).
five = next(c for c in w.cells if c.url and c.url.endswith("5.ts"))
assert not five._ts_capable

# A catch-up channel (tv_archive + depth) gets the archive timeline: seeking
# back re-requests the provider archive via client.timeshift_urls, and the
# error-walk steps through candidate URL schemes before falling back to live.
h._add_channel_to_multiview(
    {"stream_id": 8, "name": "Arch", "tv_archive": 1,
     "tv_archive_duration": 2}, cell=3)
app.processEvents()
ts = w.cells[3]
assert ts._ts_capable and ts._ts_days == 2
assert ts._live_url.endswith("8.ts")
ts._go_timeshift(45)
assert ts._ts_seg_start is not None
assert ts._ts_candidates and ts._ts_candidates[0].startswith("http://x/ts/8/")
i0 = ts._ts_cand_idx
ts._on_error("boom")          # walk to the next candidate scheme
assert ts._ts_cand_idx == i0 + 1
ts._go_live()
assert ts._ts_seg_start is None and ts._ts_candidates == []

# Targeting a specific cell (0..3) sends the stream there and focuses it.
h.add_to_multiview("http://x/live/7.ts", "Seven", cell=2)
app.processEvents()
assert w.cells[2].url == "http://x/live/7.ts"
assert w._focused is w.cells[2]
assert w.cells[2].number == 3   # cell index 2 is position "3"

# Cells are numbered 1..4 in reading order.
assert [c.number for c in w.cells] == [1, 2, 3, 4]

# Overlay reveal + fade, and the cell context menu builders, must not raise.
w._reveal_overlays()
app.processEvents()
w._hide_overlays()
app.processEvents()

# Filling the 4th cell, then a 5th add replaces the focused cell (no crash).
h.add_to_multiview("http://x/live/9.ts", "Nine")
app.processEvents()
h.add_to_multiview("http://x/live/10.ts", "Ten")
app.processEvents()
assert all(c.url is not None for c in w.cells)

# Sending the DOCKED player's film/episode to a cell hands the playhead over,
# so it continues where you were instead of restarting from zero. Live has no
# duration and belongs at the live edge, so it hands over nothing.
h.settings.setValue("mv_stop_docked", "false")
seen = []
_orig_add = w.add_stream
w.add_stream = lambda *a, **k: (seen.append(k), _orig_add(*a, **k))[1]

class _Film:
    current_url = "http://x/movie/1.mkv"
    def playback_duration(self): return 5400.0
    def playback_position(self): return 1234.5

h.player = _Film()
h._playing_item = {"name": "A Film"}
h._send_docked_to_multiview()
app.processEvents()
assert seen and abs(seen[-1]["start"] - 1234.5) < 0.01, seen

class _Live:
    current_url = "http://x/live/99.ts"
    def playback_duration(self): return 0.0
    def playback_position(self): return 812.0

h.player = _Live()
h._playing_item = {"name": "A Channel"}
h._send_docked_to_multiview()
app.processEvents()
assert seen[-1]["start"] == 0.0, seen
w.add_stream = _orig_add

# A web page's picture sent from the window goes with its sound apart and
# its headers (the player's own: media/embedded.web_file_options), kept with
# the title for the hand back, through a swap and the cell's own replay,
# and dropped as the cell is cleared; a page with neither hands none.
WEB = "https://v.example/pic"
WEB_FILE = ("https://v.example/sound", {"Referer": "https://www.youtube.com/"})

class _Web:
    current_url = WEB
    _web_file = WEB_FILE
    def playback_duration(self): return 0.0
    def playback_position(self): return 0.0

h.player = _Web()
h._playing_item = None
h._last_playback = {"url": WEB, "key": "https://www.youtube.com/watch?v=x", "kind": "web",
                    "title": "T"}
h._send_docked_to_multiview()
app.processEvents()
web_cell = next(c for c in w.cells if c.url == WEB)
assert web_cell._web_file == WEB_FILE, web_cell._web_file
assert h._mv_docked[WEB]["web_file"] == WEB_FILE
other = next(c for c in w.cells if c.url and c is not web_cell)
other_url = other.url
w._swap_cells(web_cell, other)
app.processEvents()
assert other.url == WEB and other._web_file == WEB_FILE
assert web_cell.url == other_url and web_cell._web_file is None
other._replay(WEB)
assert other.url == WEB and other._web_file == WEB_FILE
other.clear()
assert other._web_file is None
_Web._web_file = ("", {})
h._send_docked_to_multiview()
app.processEvents()
assert next(c for c in w.cells if c.url == WEB)._web_file is None
# Held by what the playlist said (mw_stream_extras' gate) and let through
# later: still with its sound and headers.
held = []
h._extras_gate = lambda url, title, again, look=True: held.append(again) or True
h.add_to_multiview(WEB, "T", cell=0, web_file=WEB_FILE)
del h._extras_gate
assert held and w.cells[0]._web_file is None
held[0]()
app.processEvents()
assert w.cells[0].url == WEB and w.cells[0]._web_file == WEB_FILE

# A web page, or an address opened from outside the source's lists, is no
# source's in a cell either: Nerd's stream options get no source - never its
# headers, proxy or route -, a web page never the bridge's guard (the docked
# player's own rule), kept through a swap and a replay, gone as it clears.
from dopeiptv.core import nerd as _nerd
_applied = []
_real_apply, _real_source = _nerd.apply_stream, _nerd.source
def _apply(m, source, applied, url="", opened=None, guard=True):
    _applied.append((url, source, guard))
    return applied
class _FakeMpv(dict):
    def __getitem__(self, k): return self.get(k)
    def command(self, *a, **k): pass
    def observe_property(self, *a, **k): pass
    def unobserve_property(self, *a, **k): pass
_nerd.apply_stream = _apply
_nerd.source = lambda: {"name": "P", "kind": "xtream", "server": "http://iptv.example.com"}
_Web._web_file = WEB_FILE
_Web._play_web = True
h._send_docked_to_multiview()
app.processEvents()
web_cell = next(c for c in w.cells if c.url == WEB)
assert web_cell._alone == "web"
other = next(c for c in w.cells if c.url and c is not web_cell)
w._swap_cells(web_cell, other)
app.processEvents()
assert other._alone == "web" and web_cell._alone == ""
other.video.mpv = _FakeMpv()
_applied.clear()
other._replay(WEB)
assert other._alone == "web" and (WEB, None, False) in _applied, _applied
_applied.clear()
other.play(WEB, "T", alone="outside")
assert (WEB, None, True) in _applied, _applied
_applied.clear()
other.play(WEB, "T")
assert any(a[1] is not None and a[2] is True for a in _applied), _applied
other.video.mpv = None
other.clear()
assert other._alone == ""
_Web._play_web = False
_Web._play_outside = True
_Web._web_file = None
h._send_docked_to_multiview()
app.processEvents()
assert next(c for c in w.cells if c.url == WEB)._alone == "outside"
_Web._play_outside = False
h._send_docked_to_multiview()
app.processEvents()
assert next(c for c in w.cells if c.url == WEB)._alone == ""
_nerd.apply_stream, _nerd.source = _real_apply, _real_source

# A live cell never reports a resume position (its mpv has no duration).
assert w.cells[0].resume_pos() == 0.0

# Frameless: the cells' own edges resize the grid, so it can be sized without
# turning the title bar on.
from PyQt6.QtCore import QPoint, QRect
E = _Qt.Edge
w.setGeometry(QRect(120, 120, 900, 600))
app.processEvents()
g = w.frameGeometry()
assert not w.resize_edges_at(g.center())            # middle of a cell: no grab
assert w.resize_edges_at(
    QPoint(g.left() + 1, g.top() + 1)) == (E.LeftEdge | E.TopEdge)
assert w.resize_edges_at(
    QPoint(g.right() - 1, g.bottom() - 1)) == (E.RightEdge | E.BottomEdge)
assert w.resize_edges_at(QPoint(g.center().x(), g.bottom() - 1)) == E.BottomEdge

# A press on an edge resizes instead of moving audio focus to that cell.
w._focus_cell(w.cells[0])
cell = w.cells[len(w.cells) - 1]        # bottom-right cell
class _Pos:                              # the handlers call .toPoint() on both
    def __init__(self, p): self._p = p
    def toPoint(self): return self._p

class _Ev:
    def __init__(self, gp): self._g = gp
    def button(self): return _Qt.MouseButton.LeftButton
    def buttons(self): return _Qt.MouseButton.LeftButton
    def globalPosition(self): return _Pos(self._g)
    def position(self): return _Pos(QPoint(0, 0))
cell._on_press(_Ev(QPoint(g.right() - 1, g.bottom() - 1)))
assert w._focused is w.cells[0], "an edge grab must not steal audio focus"
assert w.resizing is not None, "expected the manual resize fallback"

# Dragging that corner grows the grid; the opposite corner stays put. The
# press landed 1 px inside the corner, so the drag target is measured from
# there - the delta is what moves the edge.
geo = QRect(w.geometry())
w.drag_resize(QPoint(g.right() - 1 + 140, g.bottom() - 1 + 90))
app.processEvents()
ng = w.geometry()
assert ng.topLeft() == geo.topLeft(), (ng, geo)
assert (ng.width(), ng.height()) == (geo.width() + 140, geo.height() + 90), ng
w.drag_resize(QPoint(g.left(), g.top()))            # cannot go below the floor
app.processEvents()
assert w.width() >= w.MIN_W and w.height() >= w.MIN_H
cell._on_release(_Ev(QPoint(0, 0)))
assert w.resizing is None

# The grid behind the main window (the person went back to the app and
# round its menus): the entry brings it forward - raised and activated,
# nothing asked or closed; there was no other way back to it.
asked = []
h._confirm_close_multiview = lambda: asked.append(1) or False
h.show()
h.activateWindow()
app.processEvents()
assert QApplication.activeWindow() is h and w.left_at is not None
w.left_at -= 60                          # left a while ago: behind the app
assert not w.in_front()
h._show_multiview()
app.processEvents()
assert not asked and h._multiview_win is w and w.isVisible()
assert QApplication.activeWindow() is w and w.in_front()
# Minimised: brought back, not closed.
w.showMinimized()
app.processEvents()
h._show_multiview()
app.processEvents()
assert not asked and h._multiview_win is w and not w.isMinimized()
# The View menu opened with the click that took the activation from the
# grid: it was the window in front, so the entry chosen there closes it
# (asking first) - however long the menu stayed open.
h.activateWindow()
app.processEvents()
h._mv_menu_shown()
w.left_at -= 60
h._mv_menu_hidden()
h._show_multiview()
app.processEvents()
assert asked == [1] and h._multiview_win is w
# A menu that closed a while before (the palette's entry later): read as
# it is now - behind, so brought forward.
asked.clear()
h.activateWindow()
app.processEvents()
h._mv_menu_shown()
h._mv_menu_hidden()
w.left_at -= 60
h._mv_menu_closed_at -= 60
h._show_multiview()
app.processEvents()
assert not asked and QApplication.activeWindow() is w

# A desktop that ignores raise and activate (GNOME on Wayland can): the
# first press raises, one again within RETRY_S shows it anew, a third takes
# the old way - asked first, then closed - so the grid can always be closed.
import dopeiptv.ui.mw_multiview as mwm
asked.clear()
remapped = []
real_front, real_remap = w.in_front, w.remap
w.in_front = lambda: False
w.remap = lambda: remapped.append(1)
h._mv_tries = None
h._show_multiview()
assert not remapped and not asked
h._show_multiview()
assert remapped == [1] and not asked
h._show_multiview()
assert asked == [1] and h._multiview_win is w           # asked; "keep" keeps it
# Pressed again later: only raised again, never closed at once.
asked.clear()
h._show_multiview()
h._mv_tries = (1, h._mv_tries[1] - mwm.RETRY_S - 1)
h._show_multiview()
assert remapped == [1] and not asked
# A grid that came forward since and was left: no refusal, raised again.
w.left_at = h._mv_tries[1] + 0.5
h._show_multiview()
assert remapped == [1] and not asked
w.in_front, w.remap = real_front, real_remap
# Shown anew for real: hidden and shown, its place kept.
geo = w.geometry()
w.remap()
app.processEvents()
assert w.isVisible() and w.geometry() == geo
h._mv_tries = None

# What the View menu saw of the grid goes stale: a global menu that never
# says it closed is honoured MENU_OPEN_S at most; another View entry clears it.
h._mv_front_at_menu = (True, mwm.time.monotonic() - mwm.MENU_OPEN_S - 1)
h._mv_menu_closed_at = None
w.left_at = mwm.time.monotonic() - 60
h.activateWindow()
app.processEvents()
w.left_at = mwm.time.monotonic() - 60
assert not h._mv_in_front(w)
h._mv_front_at_menu = (True, mwm.time.monotonic())
assert h._mv_in_front(w)                        # still up, opened a moment ago
h._mv_front_at_menu = (True, mwm.time.monotonic())
from PyQt6.QtGui import QAction
h._menu_actions = {"multiview": QAction("mv")}
h._mv_view_triggered(QAction("teletext"))
assert h._mv_front_at_menu is None and not h._mv_in_front(w)
h._mv_front_at_menu = (True, mwm.time.monotonic())
h._mv_view_triggered(h._menu_actions["multiview"])
assert h._mv_front_at_menu is not None
h._mv_front_at_menu = None

# With streams running the button asks first: "keep" brings the grid to
# the front, "close" closes it - it no longer only re-raised a grid the
# window manager could leave behind the app.
asked.clear()
w.activateWindow()
app.processEvents()
h._show_multiview()
app.processEvents()
assert asked and h._multiview_win is w and w.isVisible()
h._confirm_close_multiview = lambda: True
h._show_multiview()
app.processEvents()
assert h._multiview_win is None
assert h.wake.held                      # the docked player still plays

# With nothing docked, closing multiview lets the screen sleep again.
h.player = None
h.add_to_multiview("http://x/live/1.ts", "One")
app.processEvents()
assert h.wake.held
h._close_multiview()
app.processEvents()
assert not h.wake.held

print("MULTIVIEW_OK")
"""


def test_multiview_grid_and_focus():
    try:
        import PyQt6  # noqa: F401
    except Exception:
        pytest.skip("PyQt6 not available")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    proc = subprocess.run(
        [sys.executable, "-c", _CHILD], capture_output=True, text=True,
        env=env, cwd=_REPO_ROOT, timeout=180)
    assert "MULTIVIEW_OK" in proc.stdout, (
        f"multiview checks failed\n"
        f"stdout={proc.stdout!r}\nstderr={proc.stderr[-2000:]!r}")


def test_archive_flags_are_read_defensively():
    from dopeiptv.ui.mw_multiview import _as_int
    assert _as_int(7) == 7
    assert _as_int("7") == 7
    assert _as_int("7.0") == 7
    assert _as_int(None) == 0
    assert _as_int("") == 0
    assert _as_int("yes") == 0


def test_add_to_multiview_offers_every_cell_of_the_grid():
    # The Local files menu offered a fixed four cells whatever the grid size.
    from types import SimpleNamespace

    from dopeiptv.ui.mw_multiview import _MultiviewMixin

    def host(cells_setting, win=None):
        return SimpleNamespace(
            _multiview_win=win,
            settings=SimpleNamespace(
                value=lambda k, d=None: cells_setting))

    count = _MultiviewMixin._multiview_cell_count
    assert count(host("9")) == 9
    assert count(host("2")) == 2
    assert count(host("5")) == 4
    assert count(host("x")) == 4
    assert count(host("9", SimpleNamespace(cells=[1] * 6))) == 6


def test_no_opengl_means_no_multiview_window(monkeypatch):
    # On X11 without GLX, creating the grid's GL surfaces aborts the whole
    # process. With the display probed as GL-less, multiview says so and
    # builds nothing.
    from types import SimpleNamespace

    from dopeiptv.media import players
    from dopeiptv.ui.mw_multiview import _MultiviewMixin

    toasts = []
    host = SimpleNamespace(_show_toast=lambda t, ms=0: toasts.append(t))
    monkeypatch.setattr(players, "_gl_error", "no GLX")
    assert _MultiviewMixin._multiview_available(host) is False
    assert toasts
    monkeypatch.setattr(players, "_gl_error", None)
    assert _MultiviewMixin._multiview_available(host) is True


def test_player_keys_act_on_the_multiview_cell_while_it_is_in_use(
        monkeypatch):
    """The shortcuts are application-wide: in the grid, Space reached the
    docked player multiview had stopped - and restarted its old channel -
    while the cell on screen never paused."""
    from types import SimpleNamespace

    from dopeiptv.ui import mw_shortcuts
    from dopeiptv.ui.mw_shortcuts import _ShortcutsMixin

    calls = []
    cell = SimpleNamespace(
        toggle_pause=lambda: calls.append("cell pause"),
        is_muted=lambda: False,
        set_muted=lambda m: calls.append(f"cell mute {m}"))
    grid = SimpleNamespace(_focused=cell,
                           _toggle_max=lambda: calls.append("grid max"))

    class _Win(_ShortcutsMixin):
        _multiview_win = grid
        player = SimpleNamespace(
            isVisible=lambda: True,
            toggle_pause=lambda: calls.append("docked pause"),
            toggle_mute=lambda: calls.append("docked mute"))

        def focusWidget(self):
            return None

        def _zap(self, step):
            calls.append(f"zap {step}")

        def _last_channel(self):
            calls.append("last channel")

        def _toggle_player_fullscreen(self):
            calls.append("docked fullscreen")

        def _toggle_popout(self):
            calls.append("popout")

    w = _Win()
    active = {"win": grid}
    monkeypatch.setattr(mw_shortcuts.QApplication, "activeWindow",
                        staticmethod(lambda: active["win"]))

    def press_all():
        w._toggle_pause_shortcut()
        w._shortcut_mute()
        w._toggle_fullscreen_shortcut()
        w._shortcut_zap(1)
        w._shortcut_last_channel()
        w._shortcut_popout()

    press_all()
    assert calls == ["cell pause", "cell mute True", "grid max"]

    calls.clear()
    active["win"] = w                   # back in the main window
    press_all()
    assert calls == ["docked pause", "docked mute", "docked fullscreen",
                     "zap 1", "last channel", "popout"]
