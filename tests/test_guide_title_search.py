"""The Guide's own field can find a programme on the board by title."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys


_CHILD = r"""
import os, time
from array import array
from datetime import datetime
from types import SimpleNamespace

from PyQt6.QtCore import QSettings, Qt, QThreadPool
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QMenu, QWidget

from dopeiptv.core import search_all as sa
from dopeiptv.i18n import set_language, tr
from dopeiptv.providers.epg import XmltvGuide
from dopeiptv.ui.epg_grid import EpgGridDialog

app = QApplication([])
set_language("sv")
w = QWidget()
w.pool = QThreadPool(w)
w.settings = QSettings(os.path.join(os.environ["HOME"], "s.ini"), QSettings.Format.IniFormat)
w._open_reminders = w._show_scheduled_manager = lambda: None
w._timeshift_days = lambda ch: 0
w._item_key = lambda ch: ch["stream_id"]
w.player = SimpleNamespace(isVisible=lambda: True)
w._active_source = lambda: {"id": "test"}
played = []
w.tune_from_guide = played.append
w.xmltv = x = XmltvGuide(None)
now = int(time.time() // 60) * 60
title = "En julberättelse"
query = "En Julberättelse"
hour = 3600
later = now + 48*hour
def airing(start, stop, text=title):
    return ([now+start], [now+stop], (text,), ("",))

x._by_id = {"svt1": airing(-300, 2400),
            "svt2": ([now-300, later], [now+2400, later+hour],
                     ("Nyheter", "Trettondagsmatiné"), ("", "")),
            "past": airing(-1200, -120),
            "later": airing(9*hour, 10*hour),
            "next": airing(8*hour, 9*hour, title + " – kvällsreprisen")}
x._loaded = True
# Deliberately different from time order.
channels = [{"name": "Film A", "stream_id": 3, "epg_channel_id": "past"},
            {"name": "Film B", "stream_id": 4, "epg_channel_id": "later"},
            {"name": "SVT1 HD SE", "stream_id": 1, "epg_channel_id": "svt1"},
            {"name": "Film C", "stream_id": 5, "epg_channel_id": "next"},
            {"name": "SVT2", "stream_id": 2, "epg_channel_id": "svt2"}]

# The very same data reaches the separate all-sources Search page.
table = sa.GuideTable(sa.Source("test", "SE"), channels, x.schedule, now)
hits = sa.search(query, [], [table], now).hits["programmes"]
assert [h.row for h in hits if h.on_air(now)] == [channels[2]]

d = EpgGridDialog(w, channels, "Sverige")
d.resize(960, 520)
d.show()
app.processEvents()
g = d.grid
g.played.connect(lambda: played.append("played"))
timeline = (g._start, g._stop)
assert later > timeline[1]

def ids():
    return [ch["stream_id"] for ch, _blocks in g._rows]

def wait_for(check):
    for _ in range(100):
        app.processEvents()
        assert not played and d.isVisible(), played
        if check():
            return
        QTest.qWait(25)
    raise AssertionError((g.filter.text(), ids(), g._selected, g._only_with_epg))

def expect(text, wanted):
    g.filter.setText(text)
    wait_for(lambda: ids() == wanted)

def enter(channel, start, key=Qt.Key.Key_Return):
    g.filter.setFocus()
    QTest.keyClick(g.filter, key)
    wait_for(lambda: g._selected and g._selected["channel"]["stream_id"] == channel
             and (g._selected["prog"] or {}).get("start_timestamp") == start)

for only in (False, True):
    g.set_only_with_epg(only)
    expect("", [3, 4, 1, 5, 2])
    assert any(block["data"]["prog"]["title"] == title for block in g._rows[2][1])
    expect("svt2", [2])
    expect(query, [1, 5, 4, 3])
    assert g._selected is None
    # Enter selects the next match even when a playable block is selected.
    enter(1, now-300)
    enter(5, now+8*hour, Qt.Key.Key_Enter)
    enter(4, now+9*hour)
    enter(3, now-1200)
    enter(1, now-300)
    expect("kvallsreprisen", [5])
    expect("julberattelse", [1, 5, 4, 3])
    expect("ej i tablan", [])
    # Only this channel's second airing matches, two days beyond now.
    expect("trettondagsmatine", [2])
    assert g._selected is None
    enter(2, later)
    assert ids() == [2] and g._start <= later < g._stop
    assert "Trettondagsmatiné" in g.info.text()
    expect("", [3, 4, 1, 5, 2])
    assert (g._start, g._stop) == timeline and g._selected is None
    # Replace a query and press Return before the new results arrive.
    # A stale hit must not win or consume the pending jump.
    g.filter.setText("trettondagsmatine")
    g.filter.setText(query)
    enter(1, now-300)
    assert ids() == [1, 5, 4, 3]
    expect("", [3, 4, 1, 5, 2])

# A merged guide can contain a short programme inside a longer one,
# or one too short to get its own block at the current zoom.
original = x._by_id
x._by_id = dict(original, svt1=([now-300, now+60, now+3000],
                                 [now+2400, now+660, now+3001],
                                 ("Nyheter", "Sportextra", "Sportextra kort"), ("", "", "")))
expect("sportextra", [1])
enter(1, now+60)
assert g._selected["prog"]["title"] == "Sportextra"
enter(1, now+3000)
assert g._selected["prog"]["stop_timestamp"] == now+3001
enter(1, now+60)
expect("", [3, 4, 1, 5, 2])
assert g._rows[2][1][0]["data"]["prog"]["title"] == "Nyheter"
x._by_id = original

# A name match is ready straight away. Even when the worker later finds
# a title two days away, keep the card picked in the meantime, now row 2.
x._by_id = dict(x._by_id, next=airing(48*hour, 49*hour, "SVT special"))
g.filter.setText("SVT")
assert ids() == [1, 2] and g.filter._pending
g._select_block(1, 0)
chosen_info = g.info.text()
wait_for(lambda: ids() == [5, 1, 2])
assert (g._start, g._stop) == timeline and g._focus == (2, 0)
assert g._selected["prog"]["title"] == "Nyheter" and g.play_btn.isEnabled()
assert "Nyheter" in chosen_info == g.info.text() == g.view.accessibleName()
enter(5, later)

# An automatic background load can swap schedules on the same guide.
# The clock catches that even if no key is pressed and the search stays open.
x._by_id = dict(x._by_id, next=airing(8*hour, 9*hour, "Other"),
                later=airing(-300, 2400, "SVT special"))
g._tick()
wait_for(lambda: ids() == [4, 1, 2])
assert (g._start, g._stop) == timeline and g._selected is None
enter(4, now-300)

# A guide can be replaced between accepting worker results and building
# their rows, or during a subsequent jump beyond the ordinary time window.
build = g._build
def swap_then_build():
    x._by_id = dict(x._by_id, svt2=airing(-300, 2400, "Other"))
    build()

svt2 = x._by_id["svt2"]
g.filter.setText("trettondagsmatine")
g._build = swap_then_build
g.filter._results((g.filter._pending, [(4, later, "Trettondagsmatiné")]))
g._build = build
wait_for(lambda: g.filter._pending is None)
assert ids() == [] and g._selected is None
x._by_id = dict(x._by_id, svt2=svt2)
g._tick()
wait_for(lambda: ids() == [2])
g._scroll_to_now()
g._build = swap_then_build
g.filter._show_hit(select=True)
g._build = build
wait_for(lambda: g.filter._pending is None)
assert ids() == [] and g._selected is None

# While the guide is loading, do not claim there are no results.
x._loaded = False
g.filter.setText(query)
assert g.info.text() == tr("status_loading_programme_guide")
x._loaded = True
g._maybe_reload_epg()
wait_for(lambda: ids() == [1, 3])

# Manual delay moves the whole board, on top of a channel's tvg-shift.
# Check the two edges with "only channels with programmes" and no query.
g.filter.clear()
g.set_only_with_epg(True)
now = int(time.time())
channels[0]["tvg_shift"] = 1200
x._by_id = {
    "past": (array("q", [now-6000]), array("q", [now-4860]), (title,), ("",)),
    "svt1": airing(-hour-300, -hour+600),
    "later": airing(hour-300, hour+600),
    "svt2": airing(g._stop-now+300, g._stop-now+1500, "Outside"),
}
g._build()
assert 3 not in ids() and 2 not in ids()
x.delay_minutes = 60
g._tick()
assert ids() == [3, 4, 1]
assert x.current_programme(channels[2])["title"] == title
assert g._rows[0][1][0]["data"]["prog"]["start_timestamp"] == now-1200
expect(query, [1, 4, 3])
enter(1, now-300)
enter(4, now+2*hour-300)
p = g._selected["prog"]
assert p["stop_timestamp"] == now+2*hour+600
assert datetime.fromtimestamp(p["start_timestamp"]).strftime("%H:%M") in g.info.text()

# The time shown is also the time passed to recording and reminder actions.
actions = []
w._record_programme = lambda ch, post, a, b: actions.append(("record", a, b))
w.reminders = SimpleNamespace(has=lambda *args: False)
w._add_reminder = lambda ch, p: actions.append(("remind", p["start_timestamp"], p["stop_timestamp"]))
menu = QMenu(g)
g._programme_actions(menu, g._selected["channel"], p)
for key in ("rec_record_programme", "reminder_add"):
    next(a for a in menu.actions() if a.text() == tr(key)).trigger()
assert actions == [(kind, now+2*hour-300, now+2*hour+600) for kind in ("record", "remind")]
enter(3, now-1200)
assert g._selected["prog"]["stop_timestamp"] == now-60

# With the same query and data a changed delay must invalidate all hits.
x.delay_minutes = -60
g._tick()
wait_for(lambda: ids() == [4])
enter(4, now-300)
# A refreshed schedule may reuse the same channel dictionary.
x._by_id["later"] = airing(hour-300, hour+600, "Annat")
x.revision = object()
g._tick()
wait_for(lambda: not ids() and g.filter._pending is None)
assert g._selected is None
expect("", [4, 2])
assert g._rows[1][1][0]["data"]["prog"]["start_timestamp"] == g._stop-hour+300
assert x.schedule(channels[0])[0][0] == now-4800
assert not played
d.close()
print("GUIDE_TITLES_OK")
"""


def test_visible_title_in_the_guide_with_and_without_programme_filter(tmp_path):
    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ, HOME=str(tmp_path), QT_QPA_PLATFORM="offscreen", PYTHONPATH=str(root) + os.pathsep + os.environ.get("PYTHONPATH", ""))
    result = subprocess.run([sys.executable, "-c", _CHILD], cwd=root, env=env,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0 and "GUIDE_TITLES_OK" in result.stdout, result.stderr[-2500:]
