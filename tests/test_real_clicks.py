"""A click as a hand makes it - down, a moment, up - on every button of the
real window, with the app's own focus ring listening: each is pressed, and
none keeps the focus's ring. A test build let go of a button's press while it
was held, and Settings, the bell and the rest did nothing; a click that goes
down and up at once did not show it."""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

pytest.importorskip("PyQt6.QtWidgets")

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_CHILD = r"""
import os, sys, tempfile, time
from PyQt6 import sip
from PyQt6.QtCore import QSettings, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QAbstractButton, QApplication, QDialog, QPushButton
app = QApplication([])
from dopeiptv import i18n
from dopeiptv.core import places, profiles
from dopeiptv.core.profiles import ProfileSettings
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import a11y, main_window as mw, theme

i18n.set_language("en")
mw.launch_player = lambda *a, **k: None
s = ProfileSettings(os.path.join(tempfile.mkdtemp(), "s.ini"), QSettings.Format.IniFormat)
profiles.activate("")
s.setValue("check_updates", "false")
theme.apply_theme(s)
app.setStyleSheet(theme.build_style())
a11y.FocusRing(app)
w = mw.MainWindow(DemoClient(), s, PlaylistStore(s))
w.resize(1300, 820)
w.show()


def pump(n=10):
    for _ in range(n):
        app.processEvents()
        w.pool.waitForDone(5)
        time.sleep(0.003)


def click(b, held=12):
    at = b.mapTo(w, b.rect().center())
    QTest.mousePress(w.windowHandle(), Qt.MouseButton.LeftButton, pos=at)
    QTest.qWait(held)
    QTest.mouseRelease(w.windowHandle(), Qt.MouseButton.LeftButton, pos=at)
    QTest.qWait(3)


pump(40)
w.activateWindow()
pump(3)

# -- Settings and the bell, all the way ----------------------------------------------------
opened = []
QDialog.exec = lambda d: opened.append(d) or 0
for button in (w._settings_btn, w._settings_btn):
    before = len(opened)
    click(button, held=80)
    pump(5)
    assert len(opened) == before + 1, "Settings did not open"
    assert not button.hasFocus(), "the ring stayed on Settings"

# -- every other button of every place: its press arrives ------------------------------------
done, dead, ringed = set(), [], []
for place in places.PLACES:
    w._show_place(place)
    pump(15)
    for b in w.findChildren(QAbstractButton):
        if sip.isdeleted(b):          # a list made again meanwhile
            continue
        if (b in done or not b.isVisible() or not b.isEnabled() or b.window() is not w
                or w.childAt(b.mapTo(w, b.rect().center())) is not b
                or (hasattr(b, "menu") and b.menu() is not None)):
            continue
        done.add(b)
        # Its own work is not wanted here, only that the press comes through.
        got = []
        for sig in (b.clicked, b.toggled, b.pressed):
            try:
                sig.disconnect()
            except TypeError:
                pass
        b.clicked.connect(lambda *_a: got.append(1))
        click(b)
        if sip.isdeleted(b):
            continue
        if not got:
            dead.append((place, a11y.describe(b)))
        if isinstance(b, QPushButton) and b.hasFocus():
            ringed.append((place, a11y.describe(b)))
assert len(done) > 25, len(done)
assert not dead, ("a click did nothing", dead)
assert not ringed, ("a ring stayed", ringed)
print("CLICKS_OK", len(done), flush=True)
os._exit(0)
"""


def test_every_button_of_the_window_answers_a_click_held_a_moment(tmp_path):
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    for var in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        env.pop(var, None)
    for var in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
        env[var] = str(tmp_path / var.lower())
    out = subprocess.run([sys.executable, "-c", _CHILD], cwd=_REPO_ROOT, env=env,
                         capture_output=True, text=True, timeout=120)
    assert "CLICKS_OK" in out.stdout, (f"exit {out.returncode}\n" + out.stdout[-3000:]
                                       + out.stderr[-5000:])
