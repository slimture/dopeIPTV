"""Nerd: the refresh rate follows the video. The rate picked is a whole
multiple of the video's frame rate among those the screen lists at its
size (the exact one first, then the nearest to the rate in use); xrandr's
list read as from outside; a switch only to a listed mode, with an argument
list, what to put back written before it and put back on leaving full
screen, at exit, and at the next start after a crash; Windows only with
CDS_FULLSCREEN, which Windows puts back itself; macOS and Wayland not at
all; a failure said once. Off unless Nerd and its setting are on.
"""
from __future__ import annotations

import ctypes
import json
import os
from types import SimpleNamespace

import pytest

from dopeiptv.core import refresh_rate as rr

XRANDR = """Screen 0: minimum 8 x 8, current 1920 x 1080, maximum 32767 x 32767
HDMI-1 connected primary 1920x1080+0+0 (normal left inverted right x axis y axis) 527mm x 296mm
   1920x1080     60.00*+  50.00    59.94    30.00    24.00    29.97    23.98
   1920x1080i    60.00    50.00    59.94
   1280x720      60.00    50.00    59.94
DP-1 disconnected (normal left inverted right x axis y axis)
   1920x1080     60.00 +
-x connected 800x600+0+0
   800x600       60.32*
eDP-1 connected 2560x1440+1920+0 (normal left inverted right x axis y axis) 310mm x 174mm
   2560x1440     165.00 + 144.00   120.00*   60.00
"""


def test_the_rate_a_frame_rate_wants():
    rates = [60.0, 50.0, 59.94, 30.0, 24.0, 29.97, 23.98]
    assert rr.pick(rates, 23.976, 60.0) == 23.98            # exact before 24
    assert rr.pick([60.0, 50.0, 24.0], 23.976, 60.0) == 24.0
    assert rr.pick(rates, 25.0, 60.0) == 50.0               # the nearest multiple to 60
    assert rr.pick(rates, 50.0, 60.0) == 50.0
    assert rr.pick(rates, 29.97, 50.0) == 59.94
    assert rr.pick(rates, 59.94, 60.0) is None              # 60 matches already
    assert rr.pick([165.0, 144.0, 120.0, 60.0], 23.976, 165.0) == 120.0  # 5 x, within 0.5 %
    assert rr.pick([165.0, 144.0, 120.0, 60.0], 24.0, 165.0) == 120.0
    assert rr.pick([165.0, 144.0], 23.976, 165.0) is None                # nothing fits
    for no in (None, "x", 0, 5, 500, float("nan")):
        assert rr.pick(rates, no, 60.0) is None


def test_xrandrs_list_is_read_as_from_outside():
    outs = rr.parse_xrandr(XRANDR)
    assert set(outs) == {"HDMI-1", "eDP-1"}                 # no disconnected, no "-x"
    hdmi = outs["HDMI-1"]
    assert hdmi.current == rr.Mode(1920, 1080, 60.0, "60.00")
    assert [m.text for m in hdmi.modes if m.height == 1080] == [
        "60.00", "50.00", "59.94", "30.00", "24.00", "29.97", "23.98"]   # interlaced left out
    assert outs["eDP-1"].current.rate == 120.0
    assert [m.text for m in outs["eDP-1"].modes][:2] == ["165.00", "144.00"]
    for junk in (None, 5, "", "x" * 10, "\x00 connected\n   99999999x1 60\n"):
        assert rr.parse_xrandr(junk) == {} or all(rr._NAME.match(n) for n in rr.parse_xrandr(junk))


class Runner:
    def __init__(self, text=XRANDR, fail=()):
        self.calls, self.text, self.fail = [], text, set(fail)

    def __call__(self, argv, timeout):
        self.calls.append(argv)
        if argv[1] == "--query":
            return 0, self.text
        return (1, "") if argv[-1] in self.fail else (0, "")


def test_a_switch_and_its_way_back(tmp_path, monkeypatch):
    monkeypatch.setattr(rr.atexit, "register", lambda fn: None)
    marker = str(tmp_path / rr.MARKER)
    run = Runner()
    x = rr.Xrandr("/usr/bin/xrandr", marker, run)
    got = x.follow("HDMI-1", 23.976)
    assert got == rr.Mode(1920, 1080, 23.98, "23.98")
    assert run.calls[-1] == ["/usr/bin/xrandr", "--output", "HDMI-1", "--mode", "1920x1080",
                             "--rate", "23.98"]
    # What to put back is written before the switch: the rate it had.
    assert json.loads(open(marker).read()) == [{"output": "HDMI-1", "width": 1920,
                                                "height": 1080, "rate": "60.00"}]
    assert oct(os.stat(marker).st_mode & 0o777) == "0o600"
    # Another video while switched: the first rate is still what goes back.
    run.text = XRANDR.replace("60.00*+", "60.00 +").replace("23.98", "23.98*")
    assert x.follow("HDMI-1", 25.0).text == "50.00"
    assert x.follow("Nope-1", 25.0) is None and x.follow("HDMI-1", 7.0) is None
    x.restore()
    assert run.calls[-1][-2:] == ["--rate", "60.00"] and not os.path.exists(marker)
    assert not x.changed
    # A mode the system refuses: False, nothing else tried.
    x = rr.Xrandr("/usr/bin/xrandr", marker, Runner(fail={"50.00"}))
    assert x.follow("HDMI-1", 50.0) is False


def test_what_a_crashed_run_left_is_put_back_at_the_next_start(tmp_path):
    marker = str(tmp_path / rr.MARKER)
    with open(marker, "w") as fh:
        json.dump([{"output": "HDMI-1", "width": 1920, "height": 1080, "rate": "60.00"},
                   {"output": "HDMI-1", "width": 1920, "height": 1080, "rate": "99.99"},
                   {"output": "--help", "width": 1, "height": 1, "rate": "60"}, "junk"], fh)
    run = Runner()
    assert rr.restore_left(marker, "/usr/bin/xrandr", run) == 1   # only a mode it lists
    assert run.calls[-1] == ["/usr/bin/xrandr", "--output", "HDMI-1", "--mode", "1920x1080",
                             "--rate", "60.00"]
    assert not os.path.exists(marker)
    assert rr.restore_left(marker, "/usr/bin/xrandr", run) == 0   # nothing left
    with open(marker, "w") as fh:
        fh.write("{not json")
    assert rr.restore_left(marker, "/usr/bin/xrandr", run) == 0 and not os.path.exists(marker)


def test_where_it_is_done():
    assert rr.why_not("darwin", "cocoa", {}, None) == rr.NOT_MAC
    assert rr.why_not("linux", "wayland", {"WAYLAND_DISPLAY": "wayland-0"}, "/x") == rr.NOT_WAYLAND
    assert rr.why_not("linux", "xcb", {"WAYLAND_DISPLAY": "wayland-0"}, "/x") == rr.NOT_WAYLAND
    assert rr.why_not("linux", "xcb", {}, None) == rr.NOT_TOOL
    assert rr.why_not("linux", "xcb", {}, "/usr/bin/xrandr") == ""
    assert rr.why_not("win32", "windows", {}, None) == ""


def test_windows_only_for_this_run_and_only_a_listed_mode():
    dm_type = rr.devmode_type()
    assert ctypes.sizeof(dm_type) == 220                    # Windows' own DEVMODEW
    modes = [(1920, 1080, 32, 60), (1920, 1080, 32, 50), (1920, 1080, 32, 23), (1280, 720, 32, 24)]
    changes = []

    class Api:
        def EnumDisplaySettingsW(self, device, n, ref):     # noqa: N802 - Windows' name
            dm = ctypes.cast(ref, ctypes.POINTER(dm_type)).contents
            pick = modes[0] if n == rr.WinDisplay.ENUM_CURRENT else (
                modes[n] if n < len(modes) else None)
            if pick is None:
                return 0
            dm.dmPelsWidth, dm.dmPelsHeight, dm.dmBitsPerPel, dm.dmDisplayFrequency = pick
            return 1

        def ChangeDisplaySettingsExW(self, device, ref, hwnd, flags, param):  # noqa: N802
            freq = None if ref is None else ctypes.cast(ref, ctypes.POINTER(dm_type)).contents.dmDisplayFrequency
            changes.append((device, freq, flags))
            return 0
    w = rr.WinDisplay(Api())
    got = w.follow("\\\\.\\DISPLAY1", 23.976)
    assert got.rate == pytest.approx(23.976, abs=0.001)
    assert changes == [("\\\\.\\DISPLAY1", 23, rr.WinDisplay.CDS_FULLSCREEN)]
    assert w.follow("\\\\.\\DISPLAY1", 59.94) is None      # 60 matches already
    w.restore()
    assert changes[-1] == ("\\\\.\\DISPLAY1", None, 0) and not w.changed
    assert rr.windows_rate(59) == pytest.approx(59.94, abs=0.01) and rr.windows_rate(50) == 50.0


def _window(monkeypatch, on=True):
    from dopeiptv.ui import mw_refresh
    flags = {"nerd_enabled": on, rr.SETTING: on}
    monkeypatch.setattr(mw_refresh.nerd, "current",
                        lambda: SimpleNamespace(on=flags["nerd_enabled"],
                                                flag=lambda k, d=False: flags.get(k, d)))
    asked, said = [], []
    display = SimpleNamespace(follow=lambda screen, fps: asked.append(("follow", screen, fps)) or None,
                              restore=lambda: asked.append(("restore",)), changed=True)
    core = SimpleNamespace(container_fps=25.0, estimated_vf_fps=None)
    player = SimpleNamespace(_fs_ui=True, current_url="http://x/1.ts", audio_only=lambda: False,
                             video=SimpleNamespace(mpv=core))
    w = SimpleNamespace(player=player, _rr_display=display, _rr_done=None, _rr_told=False,
                        _rr_failed=set(), _flash_status=lambda t: said.append(t),
                        _rr_jobs=SimpleNamespace(submit=lambda fn: fn()))
    for name in ("_refresh_look", "_refresh_wanted", "_refresh_display", "_refresh_fps",
                 "_refresh_job", "_refresh_failed", "_refresh_shutdown"):
        setattr(w, name, getattr(mw_refresh._RefreshMixin, name).__get__(w))
    w._refresh_screen = lambda: "HDMI-1"
    return w, flags, asked, said, player, core, display


def test_the_window_follows_a_video_that_fills_the_screen(monkeypatch):
    w, flags, asked, said, player, core, display = _window(monkeypatch)
    w._refresh_look()
    w._refresh_look()                                       # the same stream: once
    assert asked == [("follow", "HDMI-1", 25.0)]
    player.current_url = "http://x/2.ts"                    # another stream
    core.container_fps = None
    core.estimated_vf_fps = 23.976
    w._refresh_look()
    w._refresh_look()
    assert len(asked) == 1                                  # an estimate: not at once
    w._refresh_look()
    assert asked[-1] == ("follow", "HDMI-1", 23.976)
    player._fs_ui = False                                   # out of full screen: put back
    w._refresh_look()
    assert asked[-1] == ("restore",)
    n = len(asked)
    w._refresh_look()
    assert len(asked) == n                                  # put back once
    # Nerd's setting off: nothing switched at all.
    player._fs_ui = True
    flags[rr.SETTING] = False
    w._refresh_look()
    assert len(asked) == n
    # A switch that fails: said once, not tried again for that screen and rate.
    flags[rr.SETTING] = True
    core.container_fps = 23.976
    display.follow = lambda screen, fps: asked.append("fail") or False
    w._refresh_look()
    player.current_url = "http://x/3.ts"
    w._refresh_look()
    assert asked.count("fail") == 1 and len(said) == 1


def test_where_it_is_not_done_it_is_said_once(monkeypatch):
    from dopeiptv.i18n import tr
    from dopeiptv.ui import mw_refresh
    w, flags, asked, said, *_ = _window(monkeypatch)
    w._rr_display = None
    monkeypatch.setattr(mw_refresh.sys, "platform", "darwin")
    w._refresh_look()
    w._refresh_look()
    assert said == [tr("refresh_not_mac")] and asked == []


def test_an_estimate_that_moves_switches_nothing_and_a_still_one_once(monkeypatch):
    w, flags, asked, said, player, core, display = _window(monkeypatch)
    core.container_fps = None
    for fps in (24.1, 25.3, 23.2, 29.9, 25.0, 31.0, 24.0, 26.0):   # never still
        core.estimated_vf_fps = fps
        w._refresh_look()
    assert asked == []
    for fps in (25.0, 25.01, 24.99, 25.02, 24.98, 25.0):
        core.estimated_vf_fps = fps
        w._refresh_look()
    assert asked == [("follow", "HDMI-1", 25.0)]            # once for the stream
    core.estimated_vf_fps = 50.0                            # it moves later: nothing more
    for _ in range(5):
        w._refresh_look()
    assert len(asked) == 1
    s = rr.Steady()
    assert [s.feed(f) for f in (25.0, 25.0, 30.0, 30.0, 30.01)] == [None, None, None, None, 30.0]


def test_another_screen_puts_the_one_it_left_back(monkeypatch):
    w, flags, asked, said, player, core, display = _window(monkeypatch)
    w._refresh_look()
    w._refresh_screen = lambda: "DP-2"
    w._refresh_look()
    assert asked == [("follow", "HDMI-1", 25.0), ("restore",), ("follow", "DP-2", 25.0)]


def test_the_windows_close_puts_the_screen_back(monkeypatch):
    # The app leaves through os._exit: nothing registered at exit runs, so
    # the window's close itself puts back a screen still switched.
    from concurrent.futures import ThreadPoolExecutor
    w, flags, asked, said, player, core, display = _window(monkeypatch)
    w._rr_jobs = ThreadPoolExecutor(max_workers=1)
    w._refresh_look()
    w._refresh_shutdown()
    assert asked[-1] == ("restore",) and w._rr_jobs is None
    w._refresh_look()                                       # after it: nothing asked
    assert asked[-1] == ("restore",) and len(asked) == 2
    import inspect
    from dopeiptv.ui import main_window
    assert "_refresh_shutdown" in inspect.getsource(main_window.MainWindow.closeEvent)


def test_xrandr_is_asked_without_a_probe_and_never_under_a_wayland_session():
    run = Runner()
    rr.Xrandr("/usr/bin/xrandr", "", run).outputs()
    assert run.calls == [["/usr/bin/xrandr", "--query", "--current"]]
    assert rr.why_not("linux", "xcb", {"XDG_SESSION_TYPE": "wayland"}, "/x") == rr.NOT_WAYLAND
    assert rr.why_not("linux", "xcb", {"XDG_SESSION_TYPE": "x11"}, "/x") == ""


def test_the_pop_outs_full_screen_is_the_screen_switched():
    from dopeiptv.ui import mw_refresh

    def window(name, full=False):
        screen = SimpleNamespace(name=lambda: name)
        return SimpleNamespace(isFullScreen=lambda: full,
                               windowHandle=lambda: SimpleNamespace(screen=lambda: screen))
    w = SimpleNamespace(player=SimpleNamespace(window=lambda: window("HDMI-1")),
                        _popout_win=window("DP-2", full=True))
    screen_of = mw_refresh._RefreshMixin._refresh_screen
    assert screen_of(w) == "DP-2"
    w._popout_win = window("DP-2")                  # popped out, not full screen
    assert screen_of(w) == "HDMI-1"
    w._popout_win = None
    assert screen_of(w) == "HDMI-1"


def test_looked_at_only_while_a_video_fills_a_screen_with_the_setting_on(monkeypatch):
    """No timer while idle (tests/test_perf_idle.py): full screen's start
    starts it, only with the setting on; the look stops it once the video
    no longer fills the screen."""
    from dopeiptv.ui import mw_refresh

    class Timer:
        def __init__(self):
            self.on = False

        def isActive(self):
            return self.on

        def start(self):
            self.on = True

        def stop(self):
            self.on = False
    w, flags, asked, said, player, core, display = _window(monkeypatch)
    w._rr_timer = Timer()
    w._refresh_soon = mw_refresh._RefreshMixin._refresh_soon.__get__(w)
    flags[rr.SETTING] = False
    w._refresh_soon()
    assert not w._rr_timer.on                    # the setting off: no timer
    flags[rr.SETTING] = True
    w._refresh_soon()
    assert w._rr_timer.on
    w._refresh_look()
    assert w._rr_timer.on                        # filling: it goes on
    player._fs_ui = False
    w._refresh_look()
    assert not w._rr_timer.on                    # out of full screen: it stops
