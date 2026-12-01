"""The player's options menu in groups by what they are about, a line
between them (media/embedded.py populate_options_menu): the sound, subtitles
and text, the picture, watching elsewhere, the sleep timer, the technical,
Settings last - and the video's right click the same menu, with Pause, Stop
and full screen above it, so the two never differ."""
from __future__ import annotations

import os
import subprocess
import sys

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_CHILD = r"""
import os, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication, QMenu
app = QApplication.instance() or QApplication([])
tmp = tempfile.mkdtemp()
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tmp)
s = QSettings(os.path.join(tmp, "s.ini"), QSettings.Format.IniFormat)
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.i18n import tr
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import mw_multiview
from dopeiptv.ui.main_window import MainWindow

w = MainWindow(DemoClient(), s, PlaylistStore(s))
p = w.player
assert p is not None
p.current_url = "http://example.invalid/live/1.ts"
p.extra_options.append((lambda: "Watch together…", lambda: None))

def groups(menu):
    out, cur = [], []
    for a in menu.actions():
        if a.isSeparator():
            if cur:
                out.append(cur)
            cur = []
        elif a.isVisible():
            cur.append(a.text().split("\t")[0])
    if cur:
        out.append(cur)
    return out

m = QMenu()
p.populate_options_menu(m)
got = groups(m)
want = [
    [tr("opt_audio_track"), tr("opt_audio_delay"), tr("night_mode"), tr("eq_title"), tr("vis_title")],
    [tr("opt_subtitles")],
    [tr("opt_aspect_ratio"), tr("opt_video")],
    [tr("ctx_cast_to_chromecast"), tr("mv_add"), "Watch together…"],
    [tr("opt_sleep_timer")],
    [tr("opt_network_buffer"), tr("opt_stats_for_nerds")],
    [w.settings_link_text("audio")],
]
assert got == want, got

# The right click: Pause, Stop and full screen, then the very same menu.
shown = []
mw_multiview.popup_menu_over_video = lambda menu, pos: shown.append(groups(menu))
w._docked_context_menu(None)
assert shown, "no menu"
right = shown[-1]
assert right[0] == [tr("btn_pause"), tr("btn_stop"), tr("tooltip_fullscreen")], right[0]
assert right[1:] == want, right[1:]
flat = [t for g in right for t in g]
assert flat.count(tr("mv_add")) == 1 and flat.count(tr("ctx_cast_to_chromecast")) == 1
print("MENU_ORDER_OK", flush=True)
os._exit(0)
"""


def test_the_options_menu_in_groups_and_the_right_click_the_same():
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen",
               PYTHONPATH=_REPO_ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""))
    out = subprocess.run([sys.executable, "-c", _CHILD], cwd=_REPO_ROOT, env=env,
                         capture_output=True, text=True, timeout=180)
    assert "MENU_ORDER_OK" in out.stdout, out.stdout[-3000:] + out.stderr[-4000:]
