"""The window-thread surface really turns black (media/video_surface.py):
QOpenGLContext.functions(), which PyQt6 does not have, left the last picture."""
from __future__ import annotations

import ctypes
import logging
import re
import subprocess
import sys
from pathlib import Path

import pytest

from dopeiptv.media import video_surface as vs
from tests.test_fullscreen_wayland import desktop  # noqa: F401 (the compositor)

ROOT = Path(__file__).resolve().parent.parent

_CHILD = r"""
import locale, os, time
from PyQt6.QtCore import QCoreApplication, Qt, QTimer
QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
from PyQt6.QtWidgets import QApplication, QVBoxLayout, QWidget
app = QApplication([])
locale.setlocale(locale.LC_NUMERIC, "C")
from dopeiptv.media.video_surface import _MpvGLWidget
_MpvGLWidget.EASES = False      # as on macOS, whose pop-out this mirror is

def spin(secs):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.004)

def lit(w):
    im = w.grabFramebuffer()
    at = [im.pixelColor(x, y) for x in range(0, im.width(), 9) for y in range(0, im.height(), 9)]
    return any(c.red() + c.green() + c.blue() for c in at)

def until(w, want):
    end = time.monotonic() + 20
    while lit(w) != want and time.monotonic() < end:
        spin(0.1)
    return lit(w)

def window(surface_of=None, size=(640, 400)):
    host = QWidget()
    host.resize(*size)
    # The docked picture unscaled: on Linux a second GL surface shows none of
    # mpv's scaled ones (why the pop-out there is _RasterMirror).
    box = QVBoxLayout(host)
    box.setContentsMargins(0, 0, 0, 0)
    s = _MpvGLWidget(host, mirror_of=surface_of)
    box.addWidget(s)
    host.show()
    spin(0.5)
    return host, s

host, s = window()
s.mpv.play("av://lavfi:testsrc=size=640x360:rate=25")
print("RESULT playing", until(s, True))
s.set_blank(True)
spin(0.5)
print("RESULT blank", lit(s))
s.set_blank(False)
print("RESULT playing-again", until(s, True))
s._render_suspended = True      # first, as start_mirror() does
s.update()
spin(0.5)
print("RESULT suspended", lit(s))
other, m = window(s, (500, 300))
tick = QTimer()
tick.timeout.connect(m.update)
tick.start(16)
print("RESULT mirror", until(m, True))
m.set_blank(True)
spin(0.5)
print("RESULT mirror-blank", lit(m))
m.set_blank(False)
print("RESULT mirror-again", until(m, True))
ctx, s._ctx = s._ctx, None
spin(0.5)
print("RESULT mirror-no-context", lit(m))
s._ctx = ctx
print("RESULT mirror-back", until(m, True), flush=True)
os._exit(0)
"""


def test_the_last_picture_goes_and_the_video_comes_back(desktop):  # noqa: F811
    got = subprocess.run([sys.executable, "-c", _CHILD], env=desktop, cwd=ROOT,
                         capture_output=True, text=True, timeout=150)
    lit = dict(x.split()[1:] for x in got.stdout.splitlines() if x.startswith("RESULT"))
    assert lit == {"playing": "True", "blank": "False", "playing-again": "True",
                   "suspended": "False", "mirror": "True", "mirror-blank": "False",
                   "mirror-again": "True", "mirror-no-context": "False",
                   "mirror-back": "True"}, got.stdout[-1500:] + got.stderr[-3000:]


class _Surface:
    _clear_failed = False
    clear = vs._MpvGLWidget._clear_black

    def __init__(self, found: dict) -> None:
        self.found = found

    def _get_proc_address(self, _ctx, name: bytes) -> int:
        return self.found.get(name, 0)


@pytest.fixture
def current(monkeypatch):
    monkeypatch.setattr(vs.QOpenGLContext, "currentContext", staticmethod(lambda: object()))


def test_black_is_asked_for_by_the_calls_addresses(current):
    said: list = []
    color = ctypes.CFUNCTYPE(None, *[ctypes.c_float] * 4)(lambda *a: said.append(a))
    clear = ctypes.CFUNCTYPE(None, ctypes.c_uint)(lambda bits: said.append(bits))
    at = {b"glClearColor": ctypes.cast(color, ctypes.c_void_p).value,
          b"glClear": ctypes.cast(clear, ctypes.c_void_p).value}
    _Surface(at).clear()
    assert said == [(0.0, 0.0, 0.0, 1.0), 0x4000]


def test_a_system_that_will_not_is_logged_once(current, caplog):
    s = _Surface({})
    with caplog.at_level(logging.WARNING, logger=vs.log.name):
        vs.log.addHandler(caplog.handler)
        try:
            s.clear()
            s.clear()
        finally:
            vs.log.removeHandler(caplog.handler)
    assert len({id(r) for r in caplog.records if "painted black" in r.getMessage()}) == 1


def test_nothing_asks_the_gl_context_for_functions():
    for path in (ROOT / "dopeiptv" / "media").glob("*.py"):
        assert not re.search(r"\w\.functions\(\)\s*$", path.read_text(encoding="utf-8"), re.M), path
