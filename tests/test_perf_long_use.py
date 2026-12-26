"""Long use: what the window keeps after hundreds of the same thing.

Zapping between channels, going from place to place, opening and closing
Settings (every page built), the cast window and a series' page, again and
again: after a warm-up - the first time of each fills its caches - nothing
of it may stay behind. Each is done in rounds, and what is alive is counted
after each: the window's objects, every widget, the top-level windows, the
objects Python tracks, and what Python has allocated (tracemalloc). Growth
that does not level off is a leak: a window never deleted, a connection
kept, a cache without a bound. The counts do not depend on the machine;
the budgets are about three times what the window did when they were set
(docs/PERFORMANCE.md, with the numbers and the longer run).

Nothing goes out: the update check and TMDB are off, the radio directory
answers nothing, the cast search finds nothing and ffprobe is not asked,
and a name that is not this computer's is not looked up at all.
"""
from __future__ import annotations

import os

import pytest

from tests import perf

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

#: Each thing: (done once to warm up, then this many times a round, rounds).
PLAN = {
    "zap": (30, 40, 4),         # 160 zaps measured; long: 1 000
    "places": (18, 18, 3),      # every place, 54 times; long: 450
    "settings": (1, 2, 2),      # Settings with every page built, 4 times; long: 40
    "cast": (5, 8, 3),          # the cast window, 24 times; long: 200
    "series": (6, 6, 3),        # a series' page opened and closed, 18 times; long: 150
}
if perf.LONG:
    PLAN = {"zap": (30, 100, 10), "places": (18, 45, 10), "settings": (1, 4, 10),
            "cast": (5, 20, 10), "series": (15, 15, 10)}    # (each show measured has its page kept from the warm-up)

#: What may grow from after the warm-up to after the last round, at most:
#: QObjects under the window, widgets, top-level windows, objects Python
#: tracks, and KB Python allocated. Measured: no window object, widget or
#: window at all (each cast window had stayed: 84 objects, 53 widgets and a
#: window a time), at most 10 Python objects and 28 KB - the last few
#: hundred log lines an error report shows (core/log.py), a time noted -,
#: 60 in the longer run: the notices' history, which keeps 300. One object
#: kept a zap is 160, over the budget.
GROWTH = {"children": 3, "widgets": 3, "toplevel": 0, "gc": 100, "py_kb": 128}
#: What is made once however long the window is used is no growth, and is not
#: in the count: a round in which a part of the app was first read (a timer of
#: the start's: core/review_ask 77 objects, core/window_notes 28, some 10 and
#: 20 s in - in the middle of the zaps on a busy machine) is a warm-up too,
#: and as many whole rounds are measured after it (``rounds`` in _CHILD).
#: Milliseconds each takes, at most (the quickest round, without the time the
#: thread stood in line for a processor other programs had): about three times
#: what each took - a zap 25 ms, a place 30 ms, Settings with every page
#: built 555 ms, the cast window 25 ms, a series' page 47 ms.
MS_PER = {"zap": 75, "places": 90, "settings": 1700, "cast": 75, "series": 150}
#: What a fixed piece of work (``pace``) takes on a computer the budgets are
#: meant for, in milliseconds, and how much slower a computer may be and have
#: its budgets stretched as much: CI's are at times half as fast, for a whole
#: run, and that is not the window's doing. A slower window alone never
#: changes the pace, so it still fails.
PACE_MS = 95.0
PACE_MOST = 2.0

_CHILD = r"""
import collections, gc, tracemalloc
PLAN = %(plan)r

from PyQt6.QtCore import QCoreApplication, QEvent, QObject
from PyQt6.QtWidgets import QDialog
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import cast_dialog
from dopeiptv.ui import main_window as mw
from dopeiptv.ui.settings_ui import SettingsShell


class Client(DemoClient):
    # The demo source with films and series, all made up.
    def vod_categories(self):
        return [{"category_id": "m", "category_name": "Films"}]

    def vod_streams(self, category_id=None):
        return [{"stream_id": 9000 + i, "name": "Film %%d (2020)" %% i, "category_id": "m",
                 "container_extension": "mp4", "stream_icon": "", "added": str(1700000000 + i)}
                for i in range(40)]

    def series_categories(self):
        return [{"category_id": "s", "category_name": "Shows"}]

    def series_list(self, category_id=None):
        return [{"series_id": 700 + i, "name": "Show %%d" %% i, "category_id": "s", "cover": "",
                 "last_modified": str(1700000000 + i)} for i in range(20)]

    def series_info(self, series_id):
        return {"info": {"name": "Show %%s" %% series_id, "plot": "A plot."},
                "episodes": {str(n): [{"id": "%%s%%d%%02d" %% (series_id, n, e),
                                       "title": "S%%d E%%d" %% (n, e), "episode_num": e,
                                       "season": n, "container_extension": "mkv",
                                       "info": {"duration_secs": 1500}}
                                      for e in range(1, 9)] for n in (1, 2)}}


s = settings()
w = mw.MainWindow(Client(), s, PlaylistStore(s))
w.show()
pump()
wait(1.0)
if w.player is not None:
    w.player.play = lambda url, title, *a, **k: True
mw.launch_window = lambda *a, **k: None
w.wake.acquire = lambda *a, **k: None
w.wake.release = lambda *a, **k: None
type(w).SETTINGS_KEEP_MS = 0
QDialog.exec = lambda self: (self.findChild(SettingsShell).build_all()
                             if self.findChild(SettingsShell) is not None else None, 0)[1]
cast_dialog.probe_tracks = lambda *a, **k: {}
w.cast.scan = lambda *a, **k: []
channels = w.client.live_streams()
series = w.client.series_list()
PLACES = ["mitt", "tv", "films", "series", "guide", "search", "local", "radio", "rec"]


def zap(i):
    w.play_live_channel(channels[i %% len(channels)])
    pump(2)


def place(i):
    w._show_place(PLACES[i %% len(PLACES)])
    pump(3)


def settings(i):
    w.open_settings()
    pump(3)


def cast(i):
    w._open_cast_dialog(dict(channels[i %% len(channels)]))
    pump(3)


def series_page(i):
    w._open_series_page(dict(series[i %% len(series)]))
    wait(0.03)
    pump(3)
    w._close_series_page()
    pump(2)


def pace():
    # Fixed work the window has no part in: how fast this computer is now.
    t0, line0 = time.perf_counter(), in_line()
    kept = {}
    for i in range(60_000):
        kept[str(i)] = [i, i + 1]
    sum(len(k) + v[1] for k, v in kept.items())
    return (time.perf_counter() - t0 - (in_line() - line0)) * 1000


def in_line():
    # Seconds this thread was ready to run but waited for a processor (Linux).
    try:
        with open("/proc/thread-self/schedstat") as f:
            return int(f.read().split()[1]) / 1e9
    except (OSError, ValueError, IndexError):
        return 0.0


DO = {"zap": zap, "places": place, "settings": settings, "cast": cast, "series": series_page}


def alive(types=False):
    # Past mw_detail's EPG_REST_MS: the channel stopped on is asked about, and
    # its programmes' rows, made once, are there in every count.
    wait(0.3)
    # A collection deletes a finished worker's signals later (deleteLater),
    # and PyQt lets go of their connected slots only then: those slots stay
    # in gc.get_objects() torn down - empty name, no module - until the next
    # pass. More of them on Python 3.14, whose collector runs in steps. So
    # each collection's deletes are carried out before the count.
    for _ in range(3):
        gc.collect()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
        pump(2)
    gc.collect()
    # Read before this count makes anything of its own.
    py_kb = tracemalloc.get_traced_memory()[0] // 1024
    objs = gc.get_objects()
    out = {"children": len(w.findChildren(QObject)), "widgets": len(QApplication.allWidgets()),
           "toplevel": len(QApplication.topLevelWidgets()), "gc": len(objs), "py_kb": py_kb}
    if types:
        out["types"] = collections.Counter(type(o).__name__ for o in objs)
    del objs
    return out


# The table of interned names grown before anything is counted: it grows in
# one block (about 2 MB at 2**17 slots) as the count of names crosses a step,
# and a change that only added names (strings, a module) moved that step into
# a round - growth once, never a leak. Kept, so the table stays this size.
import sys
_names = [sys.intern("perf-name-%%d" %% i) for i in range(150_000)]
# Two modules a timer loads once, each about a hundred objects: on a busy
# computer both came in the middle of a round.
import dopeiptv.core.review_ask, dopeiptv.core.settings_files
tracemalloc.start()
result = {}
for kind, (warm, per, rounds) in PLAN.items():
    fn = DO[kind]
    w._show_place("tv")             # a channel's row is what is cast
    pump(3)
    made = []
    if kind == "cast":
        real_init = cast_dialog.CastDialog.__init__
        cast_dialog.CastDialog.__init__ = (
            lambda self, *a, _real=real_init, **k: (made.append(1), _real(self, *a, **k))[1])
    for i in range(warm):
        fn(i)
    alive()     # the first look makes PyQt fill in the classes it meets: 113 objects, once
    base, seen, took, paces, done_rounds = None, [], [], [], 0
    while len(seen) < rounds:
        if base is None:
            read = set(sys.modules)
            base = alive(types=True)
            base_types = base.pop("types")
            # What this count of types takes is there in every round too.
            base["py_kb"] = tracemalloc.get_traced_memory()[0] // 1024
        paces += [pace(), pace()]
        t0, line0 = time.perf_counter(), in_line()
        for i in range(per):
            fn(i)
        took.append((time.perf_counter() - t0 - (in_line() - line0)) / per * 1000)
        done_rounds += 1
        seen.append(alive(types=len(seen) == rounds - 1))
        if set(sys.modules) - read and done_rounds < 3 * rounds:
            base, seen = None, []       # something was read for the first time: from here again
    grew = seen[-1].pop("types") - base_types
    # The quickest round: a busy moment of the machine's is not the window's.
    result[kind] = {"base": base, "rounds": seen, "ms": min(took), "ms_rounds": took, "pace": sum(paces) / len(paces),
                    "grew": grew.most_common(8), "made": len(made),
                    "done": warm + per * done_rounds}
result["tried"] = sorted(set(tried))
done(result)
"""


@pytest.fixture(scope="module")
def seen():
    pytest.importorskip("PyQt6.QtWidgets")
    return perf.run_child(_CHILD % {"plan": PLAN}, timeout=900)


def test_each_thing_was_done_and_nothing_went_out(seen):
    warm, per, rounds = PLAN["cast"]
    # A cast window each time.
    assert seen["cast"]["made"] == seen["cast"]["done"] >= warm + per * rounds
    assert seen["tried"] == []


@pytest.mark.parametrize("kind", sorted(PLAN))
def test_nothing_stays_behind(seen, kind):
    got = seen[kind]
    base, last = got["base"], got["rounds"][-1]
    for what, most in GROWTH.items():
        assert last[what] - base[what] <= most, (kind, what, base[what],
                                                 [r[what] for r in got["rounds"]], got["grew"])


@pytest.mark.parametrize("kind", sorted(PLAN))
def test_each_within_its_time(seen, kind):
    slower = min(PACE_MOST, max(1.0, seen[kind]["pace"] / PACE_MS))
    assert seen[kind]["ms"] <= MS_PER[kind] * slower, (kind, round(seen[kind]["ms"], 1), slower)
