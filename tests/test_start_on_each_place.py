"""The app opens where the person left off, whichever place that was, with a
source of their own and no error: a start on Series or Movies asked what the
smart folders stand on before any list was asked for, and raised: an
error report at the start, and the Guide or Search last open over it stayed
shut (2.0.3.584)."""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

from dopeiptv.core import places

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_SCRIPT = r'''
import os, sys, tempfile, time, traceback
from PyQt6.QtCore import QSettings
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication
place = sys.argv[1]
tmp = tempfile.mkdtemp()
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tmp)
raised = []
sys.excepthook = lambda *e: raised.append("".join(traceback.format_exception(*e)))
app = QApplication([])
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import main_window as mw, theme


class Own(DemoClient):
    """The demo's lists as a source of the person's own, with series."""
    is_demo = False

    def series_categories(self):
        return [{"category_id": "s", "category_name": "Drama"}]

    def series_list(self, cat=None):
        return [{"series_id": 70 + i, "name": f"Show {i}", "category_id": "s"} for i in range(12)]


s = QSettings(os.path.join(tmp, "s.ini"), QSettings.Format.IniFormat)
store = PlaylistStore(s)
store.add({"id": "a", "name": "Own", "kind": "xtream", "server": "http://own.invalid",
           "username": "u", "password": "p"})
store.set_active("a")
s.setValue("start_place", "last")
s.setValue("last_place", place)
s.setValue("last_list_place", place if place not in ("guide", "search") else "series")
theme.apply_theme(s)
app.setStyleSheet(theme.build_style())
w = mw.MainWindow(Own(), s, store)
w.show()
assert w._own_source_id() == "a"
end = time.time() + 20
while not getattr(w, "_items_gen", 0) and w.mode in ("live", "vod", "series") and time.time() < end:
    QTest.qWait(20)
QTest.qWait(400)
print("PLACE", w._place, w.mode)
print("RAISED", len(raised), *raised)
sys.stdout.flush()
os._exit(0)
'''


@pytest.mark.parametrize("place", [*places.PLACES])
def test_the_start_on_each_place_raises_nothing(tmp_path, place):
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", HOME=str(tmp_path),
               XDG_CONFIG_HOME=str(tmp_path / "c"), XDG_CACHE_HOME=str(tmp_path / "k"),
               XDG_DATA_HOME=str(tmp_path / "d"), DBUS_SESSION_BUS_ADDRESS="unix:path=/dev/null",
               PYTHONPATH=os.pathsep.join([ROOT, os.environ.get("PYTHONPATH", "")]))
    r = subprocess.run([sys.executable, "-c", _SCRIPT, place], env=env, capture_output=True,
                       text=True, timeout=120, cwd=ROOT)
    assert "RAISED 0" in r.stdout, r.stdout + r.stderr[-3000:]
    assert f"PLACE {place} " in r.stdout, r.stdout
