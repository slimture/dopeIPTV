"""Settings leaves alone what plays: closed after a change, it drew the
column under the video again for the list's row picked - and with "play as
you select" on, that row's channel then played in place of the film. So did
a refresh of the source, picking the row again. A row the person picks
still plays."""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_CHILD = r"""
import os, sys, tempfile, time
from PyQt6.QtCore import QSettings
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tempfile.mkdtemp())
from PyQt6.QtWidgets import QApplication, QDialog
app = QApplication.instance() or QApplication([])
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.i18n import tr
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import main_window as mw
from dopeiptv.ui.settings_ui import SettingsShell, ToggleSwitch

s = QSettings(os.path.join(tempfile.mkdtemp(), "s.ini"), QSettings.Format.IniFormat)
s.setValue("autoplay_preview", "true")
s.setValue("check_updates", "false")
w = mw.MainWindow(DemoClient(), s, PlaylistStore(s))
if w.player is None:
    print("SKIP: no embedded player here")
    sys.exit(0)
w.show()
w.playback_mode = lambda: "embedded"
w._pane_follow_soon = lambda *a, **k: None      # the TV list stays, as for a play from the pane


def spin(secs, until=lambda: False):
    end = time.monotonic() + secs
    while time.monotonic() < end and not until():
        app.processEvents()
        time.sleep(0.01)
    return until()


w._show_place("tv")
rows = lambda: [i for i in range(w.list_model.rowCount())
                if (w.list_model.item_at(i) or {}).get("stream_id") is not None]
assert spin(20, lambda: len(rows()) > 1), rows()
plays = []


def play(url, title, *a, **k):
    plays.append(title)
    w.player.current_url = url
    return True


w.player.play = play
w.listw.setCurrentIndex(w.list_model.index(rows()[1]))
assert spin(5, lambda: plays), "a row the person picks plays"
w._start_playback("http://192.0.2.1/movie/u/p/9001.mp4", "Film", None, 9001, "movie",
                  item={"name": "Film", "stream_id": 9001})
assert plays[-1] == "Film"
spin(0.6)
w.listw.blockSignals(True)
if not w.listw.currentIndex().isValid():
    w.listw.setCurrentIndex(w.list_model.index(rows()[1]))
w.listw.blockSignals(False)
w._preview_timer.stop()
plays.clear()


def close_after(change):
    def run(dialog):
        dialog.findChild(SettingsShell).build_all()
        change(dialog)
        spin(0.7)                       # stored a moment after the change
        return 1
    QDialog.exec = run
    w.open_settings()
    spin(0.8)


def flip(*labels):
    def change(dialog):
        hit = [b for b in dialog.findChildren(ToggleSwitch) if b.accessibleName() in labels]
        assert len(hit) == len(labels), labels
        for b in hit:
            b.setChecked(not b.isChecked())
    return change


# The list filtered again on the pool, as a long one's channels grouped are:
# the row stays picked until it is in.
w._apply_filter = lambda: None
assert w.listw.currentIndex().isValid()
key, url = w._playing_key, w.player.current_url
# Nothing to do with a stream, then the list's own, then closed untouched.
for change in (flip(tr("setting_autoplay_next")), flip(tr("set_follow_notify")),
               flip(tr("setting_stream_info")), lambda d: None):
    if not w.listw.currentIndex().isValid():
        w.listw.blockSignals(True)
        w.listw.setCurrentIndex(w.list_model.index(rows()[1]))
        w._preview_timer.stop()
        w.listw.blockSignals(False)
    close_after(change)
    assert not plays and (w._playing_key, w.player.current_url) == (key, url), plays

# Refresh now, on a source's page - or the app's own by the clock: the row is
# picked again in the list read anew, and does not play for it.
del w._apply_filter
w.refresh_playlist()
assert spin(20, lambda: w.listw.currentIndex().isValid() and len(rows()) > 1)
spin(0.8)
assert not plays and (w._playing_key, w.player.current_url) == (key, url), plays
w.listw.setCurrentIndex(w.list_model.index(rows()[0]))
assert spin(5, lambda: plays), "and still does after Settings"
print("KEEP_OK", flush=True)
os._exit(0)
"""


def test_closing_settings_never_replaces_what_plays(tmp_path):
    pytest.importorskip("PyQt6.QtWidgets")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    for var in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
        env[var] = str(tmp_path / var.lower())
    out = subprocess.run([sys.executable, "-c", _CHILD], cwd=ROOT, env=env,
                         capture_output=True, text=True, timeout=110)
    if out.stdout.startswith("SKIP"):
        pytest.skip(out.stdout.strip())
    assert "KEEP_OK" in out.stdout, out.stdout[-2000:] + out.stderr[-4000:]
