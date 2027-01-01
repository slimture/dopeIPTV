"""Full screen on a Mac is the window itself: it grows over the screen with the
picture in it, and goes back to what it was. It used to be a second window the
picture was moved to and from, black meanwhile.

The real window (offscreen), mpv and AppKit faked.
"""
from __future__ import annotations

import os
import subprocess
import sys
from types import SimpleNamespace

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_CHILD = r"""
import sys, time
import os, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QPoint, QRect, QSettings
from PyQt6.QtWidgets import QApplication
app = QApplication.instance() or QApplication([])
tmp = tempfile.mkdtemp()
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tmp)
s = QSettings(os.path.join(tmp, "s.ini"), QSettings.Format.IniFormat)
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui.main_window import MainWindow


class FakeMpv:
    track_list = [{"type": "video", "selected": True, "codec": "h264",
                   "demux-w": 1920, "demux-h": 1080}]

    def __getattr__(self, name):
        return 1.0


w = MainWindow(DemoClient(), s, PlaylistStore(s))
p = w.player
if p is None:
    print("SKIP_NO_PLAYER", flush=True)
    os._exit(0)
w.resize(1280, 800)
w.show()
p.show()
p.video.mpv = FakeMpv()


def spin():
    for _ in range(20):
        app.processEvents()


from dopeiptv.core import platform_macos as mac
asked, notch, frames = [], [32], [15]
setattr(mac, "screen_to_itself", asked.append)
setattr(mac, "notch_height", lambda name: notch[0])
setattr(mac, "frame_away", lambda view: asked.append("frame away") or frames[0])
setattr(mac, "frame_back", lambda view, mask: asked.append(mask))
shadow = [True]


def window_shadow(view, on):
    shadow.append(on)
    return shadow[-2]


setattr(mac, "window_shadow", window_shadow)
own = []
setattr(w, "showFullScreen", lambda: own.append(1))


def like(a, b):
    # The offscreen system adds a frame of two pixels of its own.
    return a.size() == b.size() and (a.topLeft() - b.topLeft()).manhattanLength() <= 8


def toggle():
    w._fs_toggled_at = 0.0
    w._toggle_player_fullscreen()
    spin()


spin()
whole = w.screen().geometry()
sys.platform = "darwin"
w.setGeometry(40, 50, 700, 500); spin()
at, surface = w.geometry(), p.video
for leave in (toggle, w._on_escape):
    del asked[:]
    toggle()
    assert w._popout_win is None and p.video is surface and p.window() is w, "another window"
    assert w._player_fs and w.isFullScreen() and like(w.geometry(), whole) and not own
    assert asked == ["frame away", True] and shadow[-1] is False, "a line round the picture"
    assert p.mapTo(w, QPoint(0, 0)) == QPoint(0, 32), p.mapTo(w, QPoint(0, 0))
    assert p.height() == whole.height() - 32 and p.width() == whole.width()
    assert not w._side.isVisible() and p.fs_controls.isVisible()
    w.resize(600, 400)                      # the screen changed under it
    w._fit_screen(); spin()
    assert like(w.geometry(), whole)
    leave(); spin()
    assert not w._player_fs and not w.isFullScreen() and like(w.geometry(), at)
    assert asked[2:] == [15, False] and shadow[-1] is True, asked
    assert w.contentsMargins().top() == 0 and w._side.isVisible() and not own

# A double click is told as its second press comes: the window's frame is left
# alone until the button is up, both ways, or macOS sends no moves afterwards.
down = [False]
setattr(mac, "button_held", lambda: down[0])
for now_full in (True, False):
    del asked[:]
    down[0] = True
    toggle()
    time.sleep(0.05); spin()
    assert not asked and w._player_fs is not now_full, "its frame changed in the middle of a click"
    down[0] = False
    until = time.time() + 5
    while w._player_fs is not now_full and time.time() < until:
        app.processEvents()
    spin()
    assert w._player_fs is now_full and w.isFullScreen() is now_full and asked

# TV mode from there: macOS's own full screen, of a window with its frame back.
del asked[:]
toggle()
w.enter_tv_mode(); spin()
assert not w._covers and asked == ["frame away", True, 15, False] and own, asked
w.exit_tv_mode(); spin()
assert like(w.geometry(), at) and not w._player_fs
del own[:]

# TV mode begun with something playing: the system's full screen too, which
# stays as Back leaves the picture for the menu - TV mode with it.
del w.showFullScreen, asked[:]
w._tv_has_picture = lambda: True
for begun_in_fullscreen in (False, True):
    if begun_in_fullscreen:
        toggle()
        assert w._covers
    w.enter_tv_mode(); spin()
    assert w._tv_watching and w._player_fs and not w._covers and w.isFullScreen()
    w._tv_browse()
    end = time.monotonic() + 0.5
    while time.monotonic() < end:
        spin()
    assert w._tv_on and w.isFullScreen(), "Back from the picture ended TV mode"
    assert w._center_stack.currentWidget() is w._tv_page
    w._tv_picture(); spin()                 # and to the picture again
    assert w._tv_watching and w.isFullScreen() and not w._covers
    w.exit_tv_mode(); spin()
    assert not w._tv_on and not w._player_fs and not w.isFullScreen(), begun_in_fullscreen
del w._tv_has_picture
setattr(w, "showFullScreen", lambda: own.append(1))
del own[:]

# No AppKit to ask: the system's own full screen.
frames[0] = None
toggle()
assert own and not w._covers and w._player_fs
toggle()
print("COVER_OK", flush=True)
os._exit(0)
"""


def test_the_window_itself_is_the_whole_screen_on_a_mac_and_back():
    out = subprocess.run([sys.executable, "-c", _CHILD], cwd=_REPO_ROOT,
                         env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
                         capture_output=True, text=True, timeout=180)
    if "SKIP_NO_PLAYER" in out.stdout:
        import pytest
        pytest.skip("embedded player unavailable")
    assert "COVER_OK" in out.stdout, out.stdout[-2000:] + out.stderr[-3000:]


def test_the_title_bar_goes_and_comes_back_with_title_keys_and_focus():
    from dopeiptv.core import platform_macos as mac
    now, said = [15], []
    window = SimpleNamespace(
        styleMask=lambda: now[-1], setStyleMask_=now.append, title=lambda: "dopeIPTV",
        setTitle_=said.append, firstResponder=lambda: "view",
        makeFirstResponder_=said.append, isKeyWindow=lambda: True,
        makeKeyWindow=lambda: said.append("key"),
        setAcceptsMouseMovedEvents_=lambda on: None,
        contentView=lambda: SimpleNamespace(updateTrackingAreas=lambda: None))
    bridge = SimpleNamespace(objc_object=lambda c_void_p: SimpleNamespace(window=lambda: window))
    was = mac.frame_away(7, bridge)
    assert was == 15 and now == [15, 14]
    mac.frame_back(7, was, bridge)
    assert now == [15, 14, 15] and said == ["dopeIPTV", "view", "key"] * 2
    assert mac.frame_away(7, SimpleNamespace()) is None


def test_the_pointer_is_asked_for_anew_once_the_frame_changed():
    from dopeiptv.core import platform_macos as mac

    did = []
    inside = SimpleNamespace(trackingAreas=lambda: ("a", "b"),
                             removeTrackingArea_=lambda a: did.append("-" + a),
                             addTrackingArea_=lambda a: did.append("+" + a))
    window = SimpleNamespace(setAcceptsMouseMovedEvents_=lambda on: did.append(on),
                             contentView=lambda: inside,
                             enableCursorRects=lambda: did.append("rects"),
                             invalidateCursorRectsForView_=lambda v: did.append(v is inside))
    bridge = SimpleNamespace(objc_object=lambda c_void_p: SimpleNamespace(window=lambda: window))
    mac.follow_pointer(7, bridge)
    assert did == [True, "-a", "+a", "-b", "+b", "rects", True]
    mac.follow_pointer(7, SimpleNamespace())            # never in the way


def test_the_windows_shadow_is_taken_away_and_what_it_was_is_told():
    from dopeiptv.core import platform_macos as mac
    has = [True]
    window = SimpleNamespace(hasShadow=lambda: has[-1], setHasShadow_=has.append)
    bridge = SimpleNamespace(objc_object=lambda c_void_p: SimpleNamespace(window=lambda: window))
    assert mac.window_shadow(7, False, bridge) is True and has[-1] is False
    assert mac.window_shadow(7, True, bridge) is False and has[-1] is True
    assert mac.window_shadow(7, False, SimpleNamespace()) is None
