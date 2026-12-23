"""A new theme reaches everything in the window: the channel's card, its
programmes and a film's form under the video, the strip without a source, the
private viewing marker and the word over a list being read kept the colours
of the theme before - a blue Record button in a green window. The whole window
is made in one theme, given another, and no style sheet may still hold a
colour only the first one has."""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_SCRIPT = r'''
import os, re, sys
from PyQt6.QtCore import QSettings
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication
folder, before, after = sys.argv[1:]
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, folder)
app = QApplication([])
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import main_window as mw, theme

s = QSettings(os.path.join(folder, "s.ini"), QSettings.Format.IniFormat)
s.setValue("theme", before)
theme.apply_theme(s)
app.setStyleSheet(theme.build_style())
w = mw.MainWindow(DemoClient(), s, PlaylistStore(s))
w.resize(1400, 900)
w.show()
QTest.qWait(200)
for mode in ("vod", "series", "history", "local", "radio", "rec", "live"):
    w.switch_mode(mode)
    QTest.qWait(30)
w._place_dl_show()
w._ensure_busy_overlay()
w.prog_list.set_note("No guide")
w.prog_list.set_groups([("Later today", [{"when": "20:00", "title": "News"}])])


def colours():
    return {v.lower() for v in theme.P.values() if isinstance(v, str) and v.startswith("#")}


# Style sheets are read whole: a colour both themes have proves nothing.
old = colours()
s.setValue("theme", after)
w._apply_theme_now()
QTest.qWait(50)
# The same in every theme: the record buttons' red, and the light words that
# lie on a dark plate over the picture.
gone = old - colours() - {"#ff5c5c", "#ececf1"}
assert len(gone) > 5, "the two themes are too alike to tell"
for x in app.allWidgets():
    left = {c for c in re.findall(r"#[0-9a-f]{6}\b", x.styleSheet().lower()) if c in gone}
    if left:
        up, path = x, []
        while up is not None and len(path) < 4:
            path.append(type(up).__name__ + ":" + up.objectName())
            up = up.parentWidget()
        print("LEFT", " < ".join(path), sorted(left))
print("LOOKED")
sys.stdout.flush()
os._exit(0)
'''


@pytest.mark.parametrize("before, after", [("midnight", "forest"), ("graphite", "light")])
def test_nothing_in_the_window_keeps_the_old_themes_colours(tmp_path, before, after):
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", HOME=str(tmp_path),
               XDG_CONFIG_HOME=str(tmp_path / "c"), XDG_CACHE_HOME=str(tmp_path / "k"),
               XDG_DATA_HOME=str(tmp_path / "d"),
               DBUS_SESSION_BUS_ADDRESS="unix:path=/dev/null",
               PYTHONPATH=os.pathsep.join([ROOT, os.environ.get("PYTHONPATH", "")]))
    r = subprocess.run([sys.executable, "-c", _SCRIPT, str(tmp_path), before, after],
                       env=env, capture_output=True, text=True, timeout=120, cwd=ROOT)
    assert "LOOKED" in r.stdout, r.stderr[-3000:]
    assert not [x for x in r.stdout.splitlines() if x.startswith("LEFT")], r.stdout
