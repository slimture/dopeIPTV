"""Desktop Sport: event search, precise simulcast actions and profile protection."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import time

from dopeiptv.core import genres, sport, sport_watch
from dopeiptv.providers.epg import XmltvGuide, parse_xmltv_full
from tests.test_sport import _xmltv


def test_search_before_limit_and_on_subtitles():
    guide = XmltvGuide(None)
    now = time.time()
    data = _xmltv(now).replace(b"<title>Tennis</title>",
                               b"<title>Tennis</title><sub-title>Malm&#246; Cup</sub-title>")
    guide._by_id, guide._by_name, guide._meta = parse_xmltv_full(data, 7)
    guide._loaded = True
    many = [{"epg_channel_id": "one.se", "stream_id": i} for i in range(5001)]
    last = {"epg_channel_id": "two.se", "stream_id": 5001}
    watch = sport_watch.Watch("Malmo", kind="league")
    rows = guide.airings_where([*many, last], now, now + 86400, genres.SPORT,
                               limit=1, keep=lambda p: bool(sport_watch.matching(p, (watch,))))
    event, = sport.events(rows, now)
    assert event.label == "Tennis · Malmö Cup"
    assert event.channel is last


def test_different_games_do_not_merge_and_each_channel_keeps_its_own_clock():
    a, b = {"stream_id": 1}, {"stream_id": 2}
    match = {"title": "Cup", "subtitle": "A - B", "start_timestamp": 100, "stop_timestamp": 300}
    second = dict(match, stop_timestamp=350)
    other = dict(match, subtitle="C - D")
    ev, ev2 = sport.events([(a, match), (b, second), (b, other)], now=25, delay_s=30)
    assert ev.channels == (a, b) and ev2.channels == (b,)
    copy = ev.for_channel(1)
    assert copy.channel is b and copy.entry == dict(second, start_timestamp=130, stop_timestamp=380)
    assert copy.start == 130 and copy.stop == 380 and ev.stop == 330
    assert sport.changed([ev], sport.events([(a, match), (b, match)], now=25, delay_s=30))


_CHILD = r"""
import os, time
from types import SimpleNamespace
from PyQt6.QtCore import QSettings, Qt
from PyQt6.QtWidgets import QApplication
from dopeiptv.core import privacy, sport_watch as watch
from dopeiptv.i18n import tr
from dopeiptv.providers.epg import XmltvGuide
from dopeiptv.ui import epg_grid as eg, a11y, message_box
from dopeiptv.ui.sport_controls import WatchEditor

app = QApplication([])
s = QSettings(os.path.join(os.environ["HOME"], "sport.ini"), QSettings.Format.IniFormat)
start = int(time.time()) + 600
channels = [dict(stream_id=i, name=f"SVT {i}") for i in (1, 2, 3)]
guide = XmltvGuide(None)
guide._loaded = True
seen = []
def scan(chans, a, b, genre, limit, keep, *, fallback):
    assert fallback("Malmö FF – AIK", "")
    seen.append([ch["stream_id"] for ch in chans])
    out = []
    for ch in chans:
        p = dict(title="Cup 3-2", subtitle="Malmö - City", description="Result",
                 start_timestamp=start, stop_timestamp=start + ch["stream_id"] * 60)
        if keep is None or keep(p):
            out.append((ch, p))
    return out
guide.airings_where = scan
booked, reminders, edits, series = [], [], [], []
def add_reminder(c, p, *, sport=False):
    assert sport
    reminders.append((c,p))
w = SimpleNamespace(settings=s, xmltv=guide, _profile_gen=1,
    _active_source=lambda: {"id":"source"}, _epg_delay_minutes=lambda: 5,
    _timeshift_days=lambda ch: 0, _open_reminders=lambda: None,
    _catalog_filter=lambda mode: lambda ch: ch["stream_id"] != 3,
    _show_scheduled_manager=lambda: None, _sport_watch_changed=lambda: edits.append(1),
    reminders=SimpleNamespace(has=lambda *args: False),
    _add_reminder=add_reminder,
    _record_series=lambda *args, **kw: series.append((args,kw)),
    _record_programme=lambda *args, **kw: booked.append((args,kw)))
grid = eg.EpgGrid(w, channels)
grid.resize(410, 500)
grid.show()
grid.sport_btn.click()
app.processEvents()
lst = grid.sport_list
bar = grid.sport_controls
assert seen[-1] == [1,2]
assert not grid.sport_btn.isHidden() and grid.view.isHidden()
assert not a11y.unnamed(grid, visible_only=True)
build = grid._build_gen
bar.search.setText("Malmo")
bar._submit()
assert grid._build_gen == build
ev, = grid._sport_events
assert ev.label == "Cup 3-2 · Malmö - City"
menus = []
eg.popup_menu_over_video = lambda m, pos: menus.append(m)
grid._sport_options()
def action(menu, key):
    return next(act for act in menu.actions() if act.text() == tr(key))
sub = menus[-1].actions()[0].menu().actions()[1].menu()
action(sub, "reminder_add").trigger()
assert reminders[0][0] is channels[1] and reminders[0][1]["stop_timestamp"] == start + 420
message_box.get_int = lambda *a: (25, True)
action(sub, "sport_later_end").trigger()
args, kw = booked[0]
assert args[0] is channels[1] and args[2:] == (start+300,start+420) and kw == {"extra":25}
# A series reminder opens the full recording rule editor. It must not
# be available to a child, even from a menu opened before the change.
w._profile_kids = lambda: True
action(sub, "series_remind_menu").trigger()
action(sub, "series_record_menu").trigger()
action(sub, "rec_record_programme").trigger()
assert not series and len(booked) == 1
grid._sport_options()
words = [a.text() for a in menus[-1].actions()]
assert tr("series_remind_menu") not in words and tr("series_record_menu") not in words
assert tr("reminder_add") in words
w._profile_kids = lambda: False
privacy.set_private(True)
action(sub, "reminder_add").trigger()
assert len(reminders) == 1
bar._spoilers(True)
assert not edits and not watch.load(s).spoilers
privacy.set_private(False)
bar._spoilers(True)
assert edits and watch.load(s).spoilers
text = lst.model_.index(1).data(Qt.ItemDataRole.AccessibleTextRole)
assert "Cup" not in text and "Malmö" not in text and "%" not in text
grid._sport_options()
action(menus[-1], "sport_reveal").trigger()
assert "Malmö" in lst.model_.index(1).data()
action(menus[-1], "reminder_add").trigger()
assert reminders[-1][1]["title"] == tr("sport_hidden") and "description" not in reminders[-1][1]
d = WatchEditor(grid, bar.prefs, "Malmö", -1, False)
d.kind.setCurrentIndex(1)
d.record.setChecked(True)
d.remind.setChecked(True)
d.extend.setChecked(True)
d.extra.setValue(20)
d.accept()
bar._save(d.result_prefs)
assert watch.load(s).watches == (watch.Watch("Malmö","league",True,True,20,True),)
bar.filters.setCurrentIndex(1)
assert len(grid._sport_events) == 1
bar.search.setText("unrelated")
bar._submit()
assert not grid._sport_events and grid.sport_btn.isVisible()
bar.search.clear()
bar._submit()
grid._sport_options()
w._profile_kids = lambda: True
grid._sport_options()
assert tr("rec_record_programme") not in [a.text() for a in menus[-1].actions()]
w._profile_kids = lambda: False
grid._sport_options()
w._profile_gen += 1
action(menus[-1], "rec_record_programme").trigger()
assert len(booked) == 1
grid._sport_refresh()
assert not grid._sport_events
grid.sport_btn.click()
assert not grid.view.isHidden()
print("OK", flush=True)
os._exit(0)
"""


def test_sport_desktop_actions_and_spoilers(tmp_path):
    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ, HOME=str(tmp_path), PYTHONPATH=str(root) + os.pathsep + os.environ.get("PYTHONPATH", ""), QT_QPA_PLATFORM="offscreen")
    result = subprocess.run([sys.executable, "-c", _CHILD], cwd=root, env=env,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0 and "OK" in result.stdout, result.stderr[-2500:]
