"""Full screen on a real Wayland compositor: the picture never stops.

In full screen the picture lies over its whole window, so the compositor may
say that window is covered and send it no more frames. A renderer that held
its frames back for that froze the picture for everyone in full screen
(2.0.1, 2.0.2). weston, without a screen, stands in for the desktop."""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

#: A compositor with no screen: weston, else GNOME's mutter on a session bus
#: of its own (what a computer with GNOME has).
WESTON = ["weston", "--backend=headless", "--renderer=gl", "--width=1280", "--height=720",
          "--socket=wl-test", "--idle-time=0"]
MUTTER = ["dbus-run-session", "--", "mutter", "--headless", "--wayland", "--no-x11",
          "--virtual-monitor", "1280x720", "--wayland-display", "wl-test"]


def compositor() -> list[str] | None:
    if shutil.which("weston"):
        return WESTON
    if shutil.which("mutter") and shutil.which("dbus-run-session"):
        return MUTTER
    return None


pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux") or not compositor(),
                                reason="neither weston nor mutter is installed")

_CHILD = r"""
import locale, os, sys, time
from PyQt6.QtWidgets import QApplication, QVBoxLayout, QWidget
app = QApplication([])
locale.setlocale(locale.LC_NUMERIC, "C")
from dopeiptv.media import video_thread as vt
covered = "covered" in sys.argv
state = {"covered": False, "slow": False}
exposed, present = vt._VideoWindow.isExposed, vt._QtGL.present
vt._VideoWindow.isExposed = lambda s: not state["covered"] and exposed(s)

def slowly(self, window):
    if state["slow"]:
        time.sleep(0.1)         # as a swap waits for a frame callback that never comes
    present(self, window)

vt._QtGL.present = slowly

def spin(secs):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.005)

def frames(secs):
    before = s._renderer.frames
    spin(secs)
    return s._renderer.frames - before

host = QWidget()
host.resize(800, 600)
box = QVBoxLayout(host)
box.setContentsMargins(0, 0, 0, 0)
s = vt.ThreadedVideoSurface(host)
box.addWidget(s)
host.show()
spin(1)
s.mpv.play("av://lavfi:testsrc=size=640x360:rate=25")
end = time.monotonic() + 20
while not s._renderer.frames and time.monotonic() < end:
    spin(0.1)
host.showFullScreen()
spin(1.5)
if covered:
    state["covered"] = True
    s._window_changed()
steady = frames(2)
state["slow"] = True
spin(0.6)
state["slow"] = False
print("RESULT", app.platformName(), steady, frames(2.5), flush=True)
os._exit(0)
"""


@pytest.fixture(scope="module")
def desktop(tmp_path_factory):
    """A Wayland desktop of the test's own, used from other files too. Its socket's path must fit a socket's name (108
    bytes), so it is in a short folder of the system's temporary one."""
    if not sys.platform.startswith("linux") or not compositor():
        pytest.skip("neither weston nor mutter is installed")
    run = Path(tempfile.mkdtemp(prefix="wl-"))
    run.chmod(0o700)
    env = {**os.environ, "XDG_RUNTIME_DIR": str(run), "HOME": str(run)}
    for name in ("DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS"):
        env.pop(name, None)
    log = open(run / "compositor.log", "wb")
    # A session of its own: mutter's bus and what it starts end with it.
    proc = subprocess.Popen(compositor(), env=env, stdout=log, stderr=log, start_new_session=True)
    try:
        until = time.monotonic() + 30
        while not (run / "wl-test").exists():
            if proc.poll() is not None or time.monotonic() > until:
                pytest.skip("no headless compositor here: "
                            + (run / "compositor.log").read_text(errors="replace")[-300:])
            time.sleep(0.1)
        yield {**env, "WAYLAND_DISPLAY": "wl-test", "QT_QPA_PLATFORM": "wayland",
               "PYTHONPATH": str(ROOT)}
    finally:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            pass
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(5)
        log.close()
        shutil.rmtree(run, ignore_errors=True)


@pytest.mark.parametrize("how", ["shown", "covered"])
def test_the_picture_goes_on_in_full_screen_after_a_slow_moment(desktop, how):
    got = subprocess.run([sys.executable, "-c", _CHILD, how], env=desktop, cwd=ROOT,
                         capture_output=True, text=True, timeout=90)
    line = [x for x in got.stdout.splitlines() if x.startswith("RESULT")]
    assert line, got.stdout[-1500:] + got.stderr[-3000:]
    _r, platform, steady, after = line[0].split()
    assert platform == "wayland"
    assert int(steady) >= 15, "the picture plays in full screen"
    assert int(after) >= 15, "and goes on after a slow moment"


_DIES = """
import locale, sys, time
from PyQt6.QtWidgets import QApplication
app = QApplication([])
locale.setlocale(locale.LC_NUMERIC, "C")
if sys.argv[1] == "thread":
    from dopeiptv.media.video_thread import ThreadedVideoSurface as Surface
else:
    from dopeiptv.media.video_surface import _MpvGLWidget as Surface
s = Surface()
s.resize(640, 360)
s.show()
end = time.monotonic() + 20
asked = False
while time.monotonic() < end and not (s.mpv and (s.mpv.time_pos or 0) > 0.5):
    app.processEvents()
    time.sleep(0.003)
    if s.mpv is None and hasattr(s, "ensure_started"):
        s.ensure_started()
    if s.mpv is not None and not asked:
        asked = True
        s.mpv["ao"] = "null"
        s.mpv.play("av://lavfi:testsrc2=s=1280x720:r=60")
print("RESULT", s.mpv.time_pos, flush=True)
raise RuntimeError("the reason it ended")
"""


@pytest.mark.parametrize("how", ["thread", "window"])
def test_an_error_out_of_the_app_is_said_not_a_crash(desktop, how):
    """PyQt deletes every Qt object as Python exits; mpv was still drawing
    with them then (a crash in five of six on a thread of its own)."""
    runs = [subprocess.Popen([sys.executable, "-c", _DIES, how], env=desktop, cwd=ROOT, text=True,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(4)]
    for run in runs:
        out, err = run.communicate(timeout=60)
        assert "RESULT" in out, err[-2000:]
        assert run.returncode == 1 and "the reason it ended" in err, (run.returncode, err[-2000:])
