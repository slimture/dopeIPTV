"""A window nobody can see never holds up the rest of the app.

A Wayland compositor sends a covered window no frame callbacks, and Qt then
waits 100 ms in every swap. PyQt held Python's lock through that wait: the
window's thread and the home server's got one turn per frame, and a channel
changed from a phone took tens of seconds or was refused. A compositor
without a screen (mutter or weston) stands in for the desktop; a swap that
gets no answer is one from a compositor that is stopped for a moment."""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
MUTTER = bool(shutil.which("mutter") and shutil.which("dbus-run-session"))
pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux") or not (MUTTER or shutil.which("weston")),
    reason="neither weston nor mutter is installed")

_CHILD = r"""
import locale, os, sys, threading, time
from PyQt6.QtWidgets import QApplication, QVBoxLayout, QWidget
app = QApplication([])
locale.setlocale(locale.LC_NUMERIC, "C")
from dopeiptv.media import video_thread as vt
if "held" in sys.argv:              # as it was: PyQt's own call
    vt._SWAP = False
swaps, present = [], vt._QtGL.present

def timed(self, window):
    t = time.monotonic()
    present(self, window)
    swaps.append(time.monotonic() - t)

vt._QtGL.present = timed

def spin(secs):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.005)

host = QWidget()
host.resize(800, 600)
box = QVBoxLayout(host)
s = vt.ThreadedVideoSurface(host)
box.addWidget(s)
host.show()
spin(1)
s.mpv.play("av://lavfi:testsrc=size=640x360:rate=25")
end = time.monotonic() + 20
while len(swaps) < 10 and time.monotonic() < end:
    spin(0.1)
seen = len(swaps)
waits = []                          # another thread, as the home server's

def server():
    while True:
        t = time.monotonic()
        time.sleep(0.002)
        waits.append(time.monotonic() - t)

threading.Thread(target=server, daemon=True).start()
print("READY", app.platformName(), seen, flush=True)
sys.stdin.readline()                # the compositor is stopped now
swaps.clear()
waits.clear()
time.sleep(0.6)                     # the window's thread leaves it alone
slow = sum(w > 0.05 for w in waits)
print("RESULT", len(waits), slow, max(swaps, default=0.0), flush=True)
os._exit(0)
"""


@pytest.fixture
def compositor(tmp_path):
    run = tmp_path / "wl"
    run.mkdir(mode=0o700)
    env = {k: v for k, v in os.environ.items()
           if k not in ("DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS")}
    env.update(XDG_RUNTIME_DIR=str(run), HOME=str(run))
    if shutil.which("weston"):
        args = ["weston", "--backend=headless", "--renderer=gl", "--width=1280",
                "--height=720", "--socket=wl-test", "--idle-time=0"]
    else:
        args = ["dbus-run-session", "--", "mutter", "--headless", "--wayland", "--no-x11",
                "--virtual-monitor", "1280x720", "--wayland-display", "wl-test"]
    log = open(run / "log", "wb")
    # A group of its own: all of it is stopped, let go and ended together.
    proc = subprocess.Popen(args, env=env, stdout=log, stderr=log, start_new_session=True)
    try:
        until = time.monotonic() + 20
        while not (run / "wl-test").exists():
            assert proc.poll() is None and time.monotonic() < until, \
                (run / "log").read_text(errors="replace")[-2000:]
            time.sleep(0.1)
        yield proc, {**env, "WAYLAND_DISPLAY": "wl-test", "QT_QPA_PLATFORM": "wayland",
                     "PYTHONPATH": str(ROOT)}
    finally:
        for sig in (signal.SIGCONT, signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(proc.pid, sig)
            except ProcessLookupError:
                break
            time.sleep(0.2)
        proc.wait(10)
        log.close()


def _measure(compositor, how: str) -> tuple[int, int]:
    proc, env = compositor
    child = subprocess.Popen([sys.executable, "-c", _CHILD, how], env=env, cwd=ROOT, text=True,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE)
    try:
        assert child.stdout is not None and child.stdin is not None and child.stderr is not None
        ready = ""
        for ready in child.stdout:
            if ready.startswith("READY"):
                break
        assert ready.startswith("READY"), child.stderr.read()[-3000:]
        _r, platform, seen = ready.split()
        assert platform == "wayland" and int(seen) >= 10
        os.killpg(proc.pid, signal.SIGSTOP)
        child.stdin.write("\n")
        child.stdin.flush()
        time.sleep(1.2)
        os.killpg(proc.pid, signal.SIGCONT)
        out, err = child.communicate(timeout=20)
        line = [x for x in out.splitlines() if x.startswith("RESULT")]
        assert line, err[-3000:]
        _r, turns, slow, _longest = line[0].split()
        return int(turns), int(slow)
    finally:
        child.kill()


def test_a_swap_that_waits_for_the_desktop_holds_nobody_else_up(compositor):
    turns, slow = _measure(compositor, "free")
    assert slow == 0 and turns > 100, (turns, slow)


def test_the_measurement_tells_the_old_way_apart(compositor):
    """PyQt's own call, as it was: the test above would see it."""
    turns, slow = _measure(compositor, "held")
    assert slow or turns <= 100, (turns, slow)
