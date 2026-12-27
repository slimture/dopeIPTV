"""Multiview's layouts - the grids, one big cell with three or five small
ones - and its saved sets: the setting read (an older app's number too),
where each cell sits, a small cell dragged onto the big place swapping with
it; a set kept with its layout and each cell's channel by source and
stream id (never what plays privately, never an address), read as from
outside, a profile's own and synced as the other multiview settings;
opened again in its layout, its channels of the source in use looked up
among what the lists show, another source's said.
"""
from __future__ import annotations

import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from dopeiptv.core import mv_layout as ml

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_the_setting_and_where_each_cell_sits():
    assert ml.parse(4) == "4" and ml.parse("9") == "9" and ml.parse("1+3") == "1+3"
    for bad in (None, 3, "x", True, 1.5, "1+4", ""):
        assert ml.parse(bad) == ml.DEFAULT
    assert [ml.count(x) for x in ml.LAYOUTS] == [2, 4, 6, 9, 4, 6]
    assert ml.big("1+3") == 0 and ml.big("1+5") == 0 and ml.big("4") is None
    for layout in ml.LAYOUTS:
        spots = ml.places(layout)
        rows = max(r + h for r, _c, h, _w in spots)
        cols = max(c + w for _r, c, _h, w in spots)
        covered = [(r + i, c + j) for r, c, h, w in spots for i in range(h) for j in range(w)]
        assert len(covered) == len(set(covered)) == rows * cols, layout   # no gap, no overlap
    big3 = ml.places("1+3")[0]
    assert big3[2] * big3[3] == 9 and ml.places("1+5")[0][2:] == (2, 2)


def test_sets_are_read_as_from_outside():
    cells = [{"source": "s1", "stream": 12, "name": "One"}, None,
             {"source": "s1", "stream": "13", "name": "Two\x1b\nlines"}, {"stream": True}]
    sets = ml.with_set([], "Evening", "1+3", cells)
    assert sets == [{"name": "Evening", "layout": "1+3",
                     "cells": [{"source": "s1", "stream": "12", "name": "One"}, None,
                               {"source": "s1", "stream": "13", "name": "Two lines"}, None]}]
    # The same name again replaces it, the newest first; empty keeps nothing.
    sets = ml.with_set(sets, "Morning", "2", [{"source": "", "stream": "1"}])
    sets = ml.with_set(sets, "evening", "4", [{"source": "s2", "stream": "9"}])
    assert [s["name"] for s in sets] == ["evening", "Morning"] and sets[0]["layout"] == "4"
    assert ml.with_set(sets, "Nothing", "4", [None, None]) == sets
    assert ml.with_set(sets, "", "4", cells) == sets
    assert ml.parse_sets(ml.dump_sets(sets)) == sets
    assert [s["name"] for s in ml.without(sets, "MORNING")] == ["evening"]
    # Bounded, and what is no set left out.
    many = [{"name": f"s{i}", "layout": "9", "cells": [{"stream": str(i)}] * 30} for i in range(50)]
    got = ml.parse_sets(many)
    assert len(got) == ml.SETS_MAX and all(len(s["cells"]) == 9 for s in got)
    assert len(ml.parse_sets([{"name": "n" * 500, "cells": [{"stream": 1}]}])[0]["name"]) == ml.NAME_MAX
    for junk in ("", "x", "[1, 2]", None, 5, "[" * 5000 + "]" * 5000, "a" * (ml.RAW_MAX + 1)):
        assert ml.parse_sets(junk) == []


def test_a_profiles_own_and_synced_as_multiviews_settings():
    from dopeiptv.core import profiles, sync
    assert profiles.is_own(ml.SETS_KEY) and sync.syncable(ml.SETS_KEY)
    assert sync.syncable("mv_cells")


class _Settings(dict):
    def value(self, key, default=None):
        return self.get(key, default)

    def setValue(self, key, value):          # noqa: N802 - Qt's name
        self[key] = value


def _owner(monkeypatch, win=None, rows=()):
    from dopeiptv.ui import mw_multiview as mm
    toasts, opened, added = [], [], []
    o = SimpleNamespace(settings=_Settings(), _multiview_win=win, client=object(), _profile_gen=0,
                        pool=None, _show_toast=lambda text, ms: toasts.append(text),
                        _item_key=lambda it: str(it.get("stream_id")),
                        _mv_source=lambda docked=False: "s1",
                        _multiview_available=lambda: True,
                        _chno_rows=lambda rs: list(rs),
                        _close_multiview=lambda hand_back=False: opened.append("closed"))

    def ensure(layout=None):
        opened.append(layout)
        o._multiview_win = SimpleNamespace(layout_name=layout, cells=[])
        return o._multiview_win
    o._ensure_multiview_window = ensure
    o._add_channel_to_multiview = lambda it, cell=None: added.append((it["name"], cell))
    o._mv_recording_may_end = lambda *_a: True
    for name in ("_mv_sets", "_mv_sets_menu", "_mv_save_set", "_mv_remove_set", "_mv_open_set"):
        setattr(o, name, getattr(mm._MultiviewMixin, name).__get__(o))
    monkeypatch.setattr(mm, "run_async", lambda pool, fn, done, fail=None: done(fn()))
    from dopeiptv.ui import mw_commands
    monkeypatch.setattr(mw_commands, "_rows_job", lambda win, client: lambda: list(rows))
    return o, toasts, opened, added


def _cell(url, sid, title, source="s1"):
    return SimpleNamespace(url=url, _item={"stream_id": sid, "name": title} if sid else None,
                           source_id=source, title=title)


def test_a_set_is_kept_and_opened_again(monkeypatch):
    from dopeiptv.core import privacy
    from dopeiptv.ui import message_box
    win = SimpleNamespace(layout_name="1+3", cells=[
        _cell("http://x/1.ts", 1, "One"), _cell(None, None, ""),
        _cell("http://y/7.ts", 7, "Seven", source="s2"), _cell("http://x/3.ts", 3, "Three")])
    rows = [{"stream_id": 1, "name": "One"}, {"stream_id": 3, "name": "Three"}]
    o, toasts, opened, added = _owner(monkeypatch, win, rows)
    monkeypatch.setattr(message_box, "get_text", lambda *a, **k: ("Evening", True))
    o._mv_save_set()
    kept = ml.parse_sets(o.settings[ml.SETS_KEY])
    assert kept[0]["name"] == "Evening" and kept[0]["layout"] == "1+3"
    assert [c and c["stream"] for c in kept[0]["cells"]] == ["1", None, "7", "3"]
    assert "http" not in o.settings[ml.SETS_KEY]                # never an address
    # Opened again: its layout, the source in use's channels in their cells,
    # another source's said.
    o._mv_open_set("Evening")
    assert opened == ["closed", "1+3"] and added == [("One", 0), ("Three", 3)]
    assert any("1" in t for t in toasts)
    # Private viewing: nothing kept.
    o.settings.clear()
    monkeypatch.setattr(privacy, "private", lambda: True)
    o._mv_save_set()
    assert ml.SETS_KEY not in o.settings


def test_a_cell_played_privately_is_left_out(monkeypatch):
    from dopeiptv.core import privacy
    from dopeiptv.ui import message_box
    win = SimpleNamespace(layout_name="2", cells=[_cell("http://x/1.ts", 1, "One"),
                                                  _cell("http://x/2.ts", 2, "Two")])
    o, *_ = _owner(monkeypatch, win)
    monkeypatch.setattr(message_box, "get_text", lambda *a, **k: ("S", True))
    monkeypatch.setattr(privacy, "playback_private", lambda kind, key: key == "2")
    o._mv_save_set()
    cells = ml.parse_sets(o.settings[ml.SETS_KEY])[0]["cells"]
    assert [c and c["name"] for c in cells] == ["One", None]


_CHILD = r"""
import os, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication, QMenu
app = QApplication.instance() or QApplication([])
from types import SimpleNamespace
s = QSettings(os.path.join(tempfile.mkdtemp(), "s.ini"), QSettings.Format.IniFormat)
s.setValue("mv_cells", "1+5")
from dopeiptv.i18n import tr
from dopeiptv.ui.multiview_window import _MultiviewWindow

menus = []
owner = SimpleNamespace(settings=s, _close_multiview=lambda hand_back=False: None,
                        _mv_sets_menu=lambda m: menus.append(m))
win = _MultiviewWindow(owner)
win.resize(900, 600)
win.show()
for _ in range(10):
    app.processEvents()
assert win.layout_name == "1+5" and len(win.cells) == 6
big = win.big_cell()
assert big is win.cells[0]
assert big.width() > 1.5 * win.cells[1].width() and big.height() > 1.5 * win.cells[1].height()
# A small cell that plays drags to the big place; the big one, an empty one, never.
small = win.cells[3]
small.url = "http://x/3.ts"
assert win.drags_to_big(small) and not win.drags_to_big(big) and not win.drags_to_big(win.cells[1])
swapped = []
win._swap_cells = lambda a, b: swapped.append((a.number, b.number))
center = big.mapToGlobal(big.rect().center())
win.cell_drag_move(small, center)
assert "dashed" in big._border.styleSheet()
assert win.cell_drop(small, center) and swapped == [(4, 1)]
assert "dashed" not in big._border.styleSheet()
# Let go elsewhere: nothing.
win.cell_drag_move(small, center)
assert win.cell_drop(small, win.cells[2].mapToGlobal(win.cells[2].rect().center()))
assert swapped == [(4, 1)]
assert not win.cell_drop(small, center)            # no drag on: not the cell's
# A saved set asks for its own layout, whatever Settings say.
other = _MultiviewWindow(owner, layout="2")
assert other.layout_name == "2" and len(other.cells) == 2 and other.big_cell() is None
# The volume: the app's, in every cell, and one control for it here.
class Core(dict):
    pause = False
    time_pos = 1.0
    core_idle = False
from dopeiptv.media.seek_slider import VolumeSlider
app_vol = VolumeSlider(str)
app_vol.setValue(40)
owner.player = SimpleNamespace(vol=app_vol, fs_vol=None, current_url=None)
held = []
owner.wake = SimpleNamespace(acquire=lambda _why: held.append(True), release=lambda: held.append(False))
owner.rec = SimpleNamespace(active_count=lambda: 0)
loud = _MultiviewWindow(owner, layout="2")
one, two = loud.cells
loud.show()
loud._reveal_overlays()
assert loud._vol.isHidden() and loud._mute_btn.isHidden()      # nothing is heard yet
for c in (one, two):
    c.url, c.video.mpv = "http://x/1.ts", Core()
    c.refresh_state = lambda: None
loud._focus_cell(one)
loud._reveal_overlays()
assert not loud._vol.isHidden() and loud._vol.value() == 40 == one.level
assert loud._vol.accessibleName() and loud._mute_btn.accessibleName() == tr("mv_mute")
loud._vol.setValue(70)
assert app_vol.value() == 70 and one.video.mpv["volume"] == two.video.mpv["volume"] == 70.0
app_vol.setValue(20)
assert loud._vol.value() == 20 and two.level == 20
app_vol.blockSignals(True); app_vol.setValue(55); app_vol.blockSignals(False)
loud._refresh_states()                                         # a remote's, said by nothing
assert loud._vol.value() == 55 == one.level
loud._mute_btn.click()
assert one.is_muted() and two.is_muted() and loud._mute_btn.accessibleName() == tr("mv_unmute")
from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtGui import QKeyEvent
loud._cell_key(one, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Up, Qt.KeyboardModifier.NoModifier))
assert app_vol.value() == 60 and not one.is_muted() and two.is_muted()
# Every cell paused, the screen may sleep; one goes on and it may not.
del held[:]
loud._awake = None
loud._keep_awake()
one.video.mpv.pause = two.video.mpv.pause = True
loud._keep_awake()
loud._keep_awake()
two.video.mpv.pause = False
loud._keep_awake()
assert held == [True, False, True], held
for c in (one, two):
    c.url = c.video.mpv = None
for w in (win, other, loud):
    for c in w.cells:
        c.shutdown()
print("LAYOUT_OK", flush=True)
"""


def test_the_window_lays_out_a_big_place_and_takes_a_cell_to_it():
    pytest.importorskip("PyQt6.QtWidgets")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    out = subprocess.run([sys.executable, "-c", _CHILD], cwd=_REPO_ROOT, env=env,
                         capture_output=True, text=True, timeout=180)
    assert "LAYOUT_OK" in out.stdout, out.stdout + out.stderr[-3000:]


def test_a_set_over_the_limit_asks_once_for_the_whole_set(monkeypatch):
    # One question for the set, naming how many it opens - not one per cell;
    # Cancel opens nothing and leaves the grid there is.
    from dopeiptv.core import connections
    from dopeiptv.i18n import tr
    from dopeiptv.ui import mw_connections as mc
    rows = [{"stream_id": n, "name": f"Ch{n}"} for n in (1, 2, 3)]
    o, toasts, opened, added = _owner(monkeypatch, None, rows)
    o.settings[ml.SETS_KEY] = ml.dump_sets([{"name": "Trio", "layout": "4", "cells": [
        {"source": "s1", "stream": str(n), "name": f"Ch{n}"} for n in (1, 2, 3)]}])
    asked, answer, verdicts = [], [False], []
    over = connections.Verdict(limit=1, own=1, after=4, kinds=("recording",))
    state = {"over": True}

    def verdict(uses, adding=1, source=""):
        verdicts.append((len(uses), adding))
        return over if state["over"] else None

    def ask(v, what, tuner=None, **values):
        asked.append(tr(what, **values))
        return answer[0]
    o._conn_uses = lambda free_player=False, free_cell=None: [
        connections.Use("multiview", "s1"), connections.Use("recording", "s1")]
    o._conn_verdict, o._conn_ask = verdict, ask
    o._conn_ok_set = mc._ConnectionsMixin._conn_ok_set.__get__(o)
    o._mv_open_set("Trio")
    assert asked == [tr("conn_what_mv_set", n=3)] and "3" in asked[0]
    assert verdicts == [(1, 3)]                 # the grid there is gives way: not counted
    assert opened == [] and added == []         # Cancel: nothing opened, nothing closed
    answer[0] = True
    o._mv_open_set("Trio")
    assert len(asked) == 2 and opened == ["4"] and len(added) == 3
    assert o._multiview_win.set_agreed == {0, 1, 2}
    # Within the limit: no question, and no cell excused from its own.
    state["over"] = False
    o._mv_open_set("Trio")
    assert len(asked) == 2 and o._multiview_win.set_agreed == set()
    # One cell: its own question, as ever.
    assert o._conn_ok_set([0]) == set()
