"""The household's optional guide filter, on the page, popped out and on TV."""
from __future__ import annotations

import os
import subprocess
import sys
from array import array
from pathlib import Path

from dopeiptv.core.guide_rows import with_programmes
from dopeiptv.providers.epg import XmltvGuide


def test_overlap_matches_the_board_without_building_programme_dicts(monkeypatch):
    x = XmltvGuide(None)
    ch = {"epg_channel_id": "test"}
    x._by_id["test"] = (array("q", [100, 110]), array("q", [200, 125]),
                        ("First", "Second"), ("", ""))
    assert not x.has_programmes_in(ch, 100, 120)  # still loading
    x._loaded = True
    assert not x.has_programmes_in({}, 90, 250)
    for offset in (0, 3600, -1800):
        item = dict(ch, tvg_shift=offset)
        for start, stop in ((0, 100), (90, 101), (125, 155), (199, 222), (200, 350)):
            a, b = start + offset, stop + offset
            assert x.has_programmes_in(item, a, b) == bool(x.programmes_in(item, a, b))
    monkeypatch.setattr(x, "_entry", lambda *args: 1 / 0)
    assert x.has_programmes_in(ch, 120, 130)


def test_large_guide_with_delayed_channels_keeps_order_and_filters_before_lookup():
    guide = XmltvGuide(None)
    guide._by_id["test"] = (array("q", [100, 110]), array("q", [200, 125]),
                            ("First", "Second"), ("", ""))
    guide._loaded = True
    rows = [{"name": f"{'North' if i % 2 else 'South'} {i}", "epg_channel_id": "test",
             "tvg_shift": 3600 if i % 4 == 1 else 0} for i in range(20_000)]
    checked = 0

    def has_programmes(ch):
        nonlocal checked
        checked += 1
        return guide.has_programmes_in(ch, 3710, 3720)

    assert with_programmes(rows, has_programmes, None, "north") == rows[1::4]
    assert checked == 10_000


def test_empty_headings_and_text_filter():
    rows = [{"name": name} for name in (
        "--- SE ---", "SE One", "### UK ###", "SE Two", "### End ###")]
    assert with_programmes(rows, lambda c: c is rows[3], None) == rows[2:4]
    assert with_programmes(rows, lambda c: c is rows[3], rows[1]) == rows[:4]
    # The hidden UK heading still ends the SE section.
    assert with_programmes(rows, lambda c: c is rows[3], None, "se") == [rows[3]]
    # Even a decorated name can be a real station.
    assert with_programmes(rows, lambda c: c is rows[4], None) == [rows[2], rows[4]]
    assert with_programmes(rows, lambda c: False, None) == []


_CHILD = r"""
import os, tempfile, time
from types import SimpleNamespace
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication, QMenu, QWidget
from dopeiptv.i18n import tr
from dopeiptv.providers.epg import XmltvGuide
from dopeiptv.ui.epg_grid import EpgGridDialog
from dopeiptv.ui.tv_screens import GuideScreen, TvGuide

app = QApplication([])
w = QWidget()
w.settings = QSettings(os.path.join(tempfile.mkdtemp(), "s.ini"), QSettings.Format.IniFormat)
w._open_reminders = w._show_scheduled_manager = lambda: None
w._timeshift_days = lambda ch: 0
w._item_key = lambda ch: ch["stream_id"]
w.player = SimpleNamespace(isVisible=lambda: True)
w._active_source = lambda: {"id": "B"}
w.xmltv = x = XmltvGuide(None)
x._loaded = True
now = int(time.time())
x._by_id = {"test": ([now], [now+600], ("Show",), ("",)),
            "past": ([now-86400], [now-86000], ("Past",), ("",))}
channels = [{"name": name, "stream_id": n, "epg_channel_id": guide}
            for n, (name, guide) in enumerate((
                ("--- SE ---", ""), ("One", "test"), ("Two", ""),
                ("--- UK ---", ""), ("Three", "past")), 1)]
def ids(grid):
    return [ch["stream_id"] for ch, _blocks in grid._rows]

d = EpgGridDialog(w, channels, "Sweden")
d.resize(950, 510)
d.show()
app.processEvents()
g = d.grid
assert ids(g) == [1, 2, 3, 4, 5]
assert w.settings.value("guide_only_with_epg") is None
menu = QMenu()
g._board_menu(menu)
assert not any(a.text() == tr("virtual_channels") for a in menu.actions())
opened = []
w._virtual_rows = lambda: [object()]
w._virtual_manage = lambda: opened.append(True)
local_menu = QMenu()
g._board_menu(local_menu)
own = next(a for a in local_menu.actions() if a.text() == tr("virtual_channels"))
own.trigger()
assert opened == [True]
w._profile_gen = 1
own.trigger()
w._profile_gen = 0
w._virtual_rows = lambda: []
own.trigger()
assert opened == [True]
action = next(a for a in menu.actions() if a.text() == tr("guide_only_with_epg"))
assert action.isCheckable() and not action.isChecked()
action.trigger()
assert w.settings.value("guide_only_with_epg") == "true"
assert ids(g) == [1, 2] and g.channels == channels
assert g.show_all_btn.isHidden()
w._playing_group, w._playing_key = "live", 5
g.refresh_playing()
assert ids(g) == [1, 2, 4, 5] and g._playing_row == 3
w._playing_key = 3
g.refresh_playing()
assert ids(g) == [1, 2, 3] and g._playing_row == 2
# Another source may use exactly the same stream number.
w._playing_src = ("A", "A")
g.refresh_playing()
assert ids(g) == [1, 2] and g._playing_row is None
w._playing_src, w._playing_key = ("B", "B"), "3"
g.refresh_playing()
assert ids(g) == [1, 2, 3] and g._playing_row == 2
w._playing_group = None
g.refresh_playing()
assert ids(g) == [1, 2] and g._playing_row is None
g.filter.setText("two")
app.processEvents()
assert ids(g) == [] and g.show_all_btn.isVisible()
assert g.filtered_note.isVisible() and g.filtered_note.text() == tr("epg_filtered_empty")
assert g.show_all_btn.accessibleName() == tr("epg_show_all_channels")
g.show_all_btn.click()
assert ids(g) == [3] and g.filter.text() == "two"
assert g.show_all_btn.isHidden() and w.settings.value("guide_only_with_epg") == "false"
g.filter.clear()
assert ids(g) == [1, 2, 3, 4, 5]
menu = QMenu()
g._board_menu(menu)
next(a for a in menu.actions() if a.text() == tr("guide_only_with_epg")).trigger()
assert ids(g) == [1, 2]
tv = TvGuide(w, channels[3:], "UK", lambda *args: None)
tv.setParent(w)
assert ids(tv) == [] and not tv.show_all_btn.isHidden()
w._playing_group, w._playing_key, w._playing_src = "live", "5", ("B", "B")
tv.refresh_playing()
assert ids(tv) == [4, 5]
w._playing_src = ("A", "A")
tv.refresh_playing()
assert ids(tv) == [] and not tv.show_all_btn.isHidden()
w._playing_group = None
screen = SimpleNamespace(grid=tv)
assert not GuideScreen.move(screen, tv.view, "up")
GuideScreen.activate(screen, tv.view)
assert ids(tv) == [4, 5] and ids(g) == [1, 2, 3, 4, 5]
# A board opened mid-load waits before deciding its rows are empty.
x._loaded = False
g.set_only_with_epg(True)
assert not g.show_all_btn.isVisible() and ids(g) == [1, 2, 3, 4, 5]
x._loaded = True
g._maybe_reload_epg()
assert ids(g) == [1, 2]
d.close()
"""


def test_guide_menu_playing_row_tv_mode_and_empty_board():
    out = subprocess.run([sys.executable, "-c", _CHILD], cwd=Path(__file__).parents[1],
                         env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stdout + out.stderr[-4000:]
