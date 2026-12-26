"""The paired home server's recordings in Recordings, in a real window
(offscreen; the server stood in for at the link's calls - ui/mw_rec_server.py):
LIBRARY only while paired and the server answered, never for a kids
profile; this computer's and the server's libraries apart, each with its
categories and count, the one shown last shown again; the server's pill
and "plays through the home server" in the header, as Music has it; what
the server records now and next over its All recordings, its jobs in
Active & scheduled and Upcoming; stopped, cancelled, given new times and
taken off the list by a device paired to record - one paired to watch
alone only sees them; a server that does not answer keeps what it said;
the pane following what plays to the server's library."""
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_CHILD = r"""
import json, os, sys, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
tmp = tempfile.mkdtemp()
os.environ["XDG_CACHE_HOME"] = os.path.join(tmp, "cache")
from PyQt6.QtCore import QSettings, Qt
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tmp)
from PyQt6.QtWidgets import QApplication, QMenu
app = QApplication.instance() or QApplication([])

from dopeiptv.core import server_link as sl
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.i18n import set_language, tr
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import main_window as mw
from dopeiptv.ui import message_box
from dopeiptv.ui import mw_rec_server as rs
from dopeiptv.ui.media_cards import is_heading
from dopeiptv.ui.mw_home_server import error_words
from dopeiptv.ui.mw_music_server import COUNT_ROLE

set_language("en")
now = int(time.time())
recdir = os.path.join(tmp, "Recordings")
os.makedirs(recdir)
for i, (title, ago) in enumerate([("Mine A", 3600), ("Mine B", 7200)]):
    path = os.path.join(recdir, f"own{i}.ts")
    with open(path, "wb") as f:
        f.write(b"\0" * 1000)
    os.utime(path, (now - ago, now - ago))
    with open(path + ".info.json", "w") as f:
        json.dump({"title": title, "channel": "One", "start": now - ago}, f)

SID = "f" * 32
RECS = [sl.Recording("r_" + "1" * 20, "Agenda", "Two", now - 5000, 3000, 900, "mp4", ""),
        sl.Recording("r_" + "2" * 20, "Drama", "One", now - 90000, 2700, 800, "mp4", "Series"),
        sl.Recording("r_" + "3" * 20, "Drama", "One", now - 190000, 2700, 700, "mp4", "Series")]


def job(n, title, state, start, stop, private=False, error=""):
    return sl.Job("j" + str(n) * 9, title, "One", start, stop, state, private, error)


class Home:
    def __init__(self):
        self.recs = list(RECS)
        self.jobs = [job(1, "Late", "scheduled", now + 7200, now + 9000),
                     job(2, "Live", "recording", now - 600, now + 1800),
                     job(3, "Waits", "held", now + 600, now + 2400),
                     job(4, "Old", "done", now - 9000, now - 7000),
                     job(5, "", "failed", now - 5000, now - 4000, private=True)]
        self.calls = []
        self.fail = ""
        self.jobs_fail = ""

    def recordings(self, p):
        self.calls.append("recordings")
        if self.fail:
            raise sl.LinkError(self.fail)
        return list(self.recs)

    def list_jobs(self, p):
        self.calls.append("jobs")
        if self.jobs_fail:
            raise sl.LinkError(self.jobs_fail)
        return list(self.jobs)

    def cancel(self, p, jid):
        self.calls.append(("cancel", jid))
        if self.fail:
            raise sl.LinkError(self.fail)
        self.jobs = [j for j in self.jobs if j.id != jid]

    def change(self, p, jid, start, stop):
        self.calls.append(("change", jid, start, stop))
        return next(j for j in self.jobs if j.id == jid)


home = Home()
sl.recordings = home.recordings
sl.jobs = home.list_jobs
sl.cancel_job = home.cancel
sl.change_job = home.change
sl.watching = lambda p: sl.Status(total=2, in_use=1)
sl.sources = lambda p: []
sl.learn = lambda p, **k: p
warned, menus = [], []
message_box.warning = lambda parent, title, text: warned.append(text)


def menu_exec(self, *a, **k):
    menus.append([x.text() for x in self.actions() if not x.isSeparator()])
QMenu.exec = menu_exec

s = QSettings(os.path.join(tmp, "s.ini"), QSettings.Format.IniFormat)
s.setValue("recordings_dir", recdir)
w = mw.MainWindow(DemoClient(), s, PlaylistStore(s))
w.resize(1300, 860)
w.show()
w.wake.acquire = lambda *a, **k: None


def pump(n=10):
    for _ in range(n):
        app.processEvents()
        time.sleep(0.01)


def until(cond, secs=15.0):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if cond():
            return True
        pump(3)
    return bool(cond())


def cats():
    return [[w.cat_list.item(i).text(), w.cat_list.item(i).data(Qt.ItemDataRole.UserRole)]
            for i in range(w.cat_list.count())]


def libs():
    side = w._rec_side_libs
    return [[side.item(i).text(), side.item(i).data(COUNT_ROLE),
             side.item(i).data(Qt.ItemDataRole.AccessibleTextRole)]
            for i in range(side.count())]


def head():
    h = w._rp_page.header
    return [h._title_full, h._count_full, h.badge_shown(),
            w._rp_page.origin.name() if h.badge_shown() else ""]


def cards():
    return [c.title for c in w._rp_page.view.items() if not is_heading(c)]


def now_cards():
    return [[c.title, list(c.pills[0]) if c.pills else None, c.line]
            for c in w._rp_page.now.cards()]


def pick_cat(data):
    row = next(i for i in range(w.cat_list.count())
               if w.cat_list.item(i).data(Qt.ItemDataRole.UserRole) == data)
    w.cat_list.setCurrentRow(row)
    pump(10)


out = {}
pump(20)
paired = None
w._hs_paired = lambda: paired

# Nothing paired: Recordings as ever, nothing asked.
w._show_place("rec")
pump(20)
out["alone"] = [w._rec_side_libs.isVisible(), cats(), home.calls[:], head()[2]]

# Paired: asked as Recordings shows; LIBRARY once the server answered.
paired = sl.Paired(SID, "NAS", "192.168.1.20", 8788, b"\x11" * 32, "d_" + "1" * 20,
                   ("watch", "record"), False, token="t" * 40)
w._place_rec_sync()
until(lambda: w._rec_side_libs.isVisible())
pump(10)
out["offered"] = [libs(), w._rec_side_libs.currentRow(), cats(), head(), cards(),
                  w._rec_side_lib_title.text(), home.calls[:]]

# The server's library picked: its categories, header, cards and what it records.
w._rec_side_lib_pick(w._rec_side_libs.item(1))
until(lambda: len(cards()) == 3)
pump(10)
out["server"] = [w._rec_side_libs.currentRow(), cats(), head(), cards(), now_cards(),
                 s.value(rs.LIB_KEY), w._rp_tick_timer.isActive(),
                 w._rec_srv_timer is not None and w._rec_srv_timer.isActive()]

pick_cat((rs.FOLDER, "Series"))
out["folder"] = [head()[0], cards()]
pick_cat(rs.JOBS)
until(lambda: len(cards()) == 5)
out["jobs"] = [cards(), head()[1]]
pick_cat(rs.UPCOMING)
until(lambda: len(cards()) == 2)
out["upcoming"] = cards()

# The menus, as a device paired to record has them.
rows = {it["_srvjob"]["title"]: it for it in w._rec_srv_pending()}
menus.clear()
for title in ("Live", "Waits"):
    w._rec_context_menu(None, rows[title], at=w.mapToGlobal(w.rect().center()))
w._rec_context_menu(None, w._rec_srv_job_item(home.jobs[3]), at=w.mapToGlobal(w.rect().center()))
out["menus"] = menus[:]
asked_times = []
w._ask_job_times = lambda title, a, b: asked_times.append([title, a, b]) or (a + 60, b + 60)
w._rec_srv_times(rows["Waits"])
until(lambda: any(c[0] == "change" for c in home.calls if isinstance(c, tuple)))
w._rec_srv_cancel(rows["Late"] if "Late" in rows else rows["Waits"])
until(lambda: not any(j.title == "Late" for j in w._rec_srv[2]))
pump(10)
out["changed"] = [asked_times, [c for c in home.calls if isinstance(c, tuple)],
                  [j.title for j in w._rec_srv[2]]]

# The Delete key: a job to come cancelled, one that records left alone.
pick_cat(rs.JOBS)
until(lambda: len(cards()) == 4)
live = next(it for it in w.all_items if it.get("_srvjob", {}).get("title") == "Live")
before = len([c for c in home.calls if isinstance(c, tuple)])
w._delete_recordings_selected(live)
pump(5)
out["delete_live"] = len([c for c in home.calls if isinstance(c, tuple)]) - before

# A device paired to watch alone: it sees them, no menu.
paired = sl.Paired(SID, "NAS", "192.168.1.20", 8788, b"\x11" * 32, "d_" + "1" * 20,
                   ("watch",), False, token="t" * 40)
menus.clear()
w._rec_context_menu(None, live, at=w.mapToGlobal(w.rect().center()))
out["watch_only"] = [menus[:], w._rec_server_shown()]

# Not answering: what it said stays; an empty server says why.
pick_cat(None)
home.fail = "unreachable"
w._rec_srv_look(force=True)
until(lambda: w._rec_srv_error == "unreachable")
pump(5)
kept = cards()
home.fail, home.recs = "", []
w._rec_srv_look(force=True)
until(lambda: not cards())
pump(5)
home.fail = "unreachable"
w._rec_srv_look(force=True)
until(lambda: w._rec_srv_error == "unreachable")
pump(5)
out["down"] = [kept, w._rp_page.note.text(), error_words("unreachable")]
home.fail, home.recs = "", list(RECS)

# An older server without the jobs list: its recordings still shown.
home.jobs_fail = "not_found"
w._rec_srv_look(force=True)
until(lambda: len(cards()) == 3)
out["no_jobs"] = [cards(), [j.title for j in w._rec_srv[2]]]
home.jobs_fail = ""

# The pane follows a server recording that plays to its library.
w._rec_library_pick(rs.OWN)
pump(10)
key = "srv:" + SID + ":" + RECS[0].id
out["reveal"] = [w._rec_srv_reveal(key), w._rec_server_shown(), w.mode,
                 w._pending_jump_key == key or w.list_model.rowCount() > 0,
                 w._rec_srv_reveal("job:x")]

# A kids profile: none of it, this computer's shown.
w._profile_kids = lambda: True
w._rec_srv_look()
pump(10)
out["kids"] = [w._rec_side_libs.isVisible(), w._rec_server_shown(), w._rec_srv]
del w._profile_kids

# The library shown last is shown again once the server answers.
s.setValue(rs.LIB_KEY, rs.SERVER)
w2 = mw.MainWindow(DemoClient(), s, PlaylistStore(s))
w2._hs_paired = lambda: paired
w2.show()
w2._show_place("rec")
until(lambda: w2._rec_server_shown())
out["again"] = [w2._rec_server_shown(), w2._rec_side_libs.currentRow()]
print("RESULT " + json.dumps(out, default=str))
"""


@pytest.fixture(scope="module")
def seen():
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONPATH=ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""))
    r = subprocess.run([sys.executable, "-c", _CHILD], env=env, capture_output=True,
                       text=True, timeout=240, cwd=ROOT)
    line = next((x for x in r.stdout.splitlines() if x.startswith("RESULT ")), None)
    assert line, r.stdout[-3000:] + r.stderr[-6000:]
    return json.loads(line[len("RESULT "):])


def test_nothing_of_it_before_pairing(seen):
    shown, cats, calls, pill = seen["alone"]
    assert not shown and not pill and calls == []
    assert [c[1] for c in cats] == [None, "__jobs__", "__upcoming__"]


def test_library_shows_both_with_their_counts_this_computer_first(seen):
    libs, current, cats, head, cards, title, calls = seen["offered"]
    assert [r[:2] for r in libs] == [["This computer", 2], ["Home server · NAS", 3]]
    assert libs[0][2] == "This computer, 2 recordings"
    assert current == 0 and title == "LIBRARY"
    assert [c[1] for c in cats] == [None, "__jobs__", "__upcoming__"]
    assert head[1].startswith("This computer · 2 recordings") and not head[2]
    assert sorted(cards) == ["Mine A", "Mine B"]
    assert calls[:2] == ["recordings", "jobs"]


def test_the_server_s_library_looks_like_music_s(seen):
    current, cats, head, cards, now, kept, ticking, asking = seen["server"]
    assert current == 1 and kept == "server"
    assert cats[3:] == [["Series", ["srvfolder", "Series"]]]
    assert head[2] and head[3] == "NAS"
    assert head[1] == "3 recordings · 2 KB · plays through the home server"
    assert sorted(cards) == ["Agenda", "Drama", "Drama"]
    assert [c[0] for c in now] == ["Live", "Waits", "Late"], "recording first, then soonest"
    assert now[0][1][0] == "live" and now[0][1][1].startswith("REC ")
    assert "waiting for a free connection" in now[1][2]
    assert ticking and asking


def test_its_folders_and_jobs(seen):
    title, cards = seen["folder"]
    assert title == "Series" and cards == ["Drama", "Drama"]
    jobs, count = seen["jobs"]
    assert jobs == ["Live", "Waits", "Late", "(private)", "Old"], "the rest newest first"
    assert seen["upcoming"] == ["Waits", "Late"]


def test_a_device_that_may_record_stops_cancels_and_moves_them(seen):
    assert seen["menus"] == [["Stop recording"],
                             ["Edit start/stop time…", "Cancel scheduled recording"],
                             ["Remove selected from list"]]
    times, calls, left = seen["changed"]
    assert times and times[0][0] == "Waits"
    assert calls[0][0] == "change" and calls[0][1] == "j333333333"
    assert calls[0][3] - calls[0][2] == times[0][2] - times[0][1]
    assert calls[1] == ["cancel", "j111111111"] and "Late" not in left
    assert seen["delete_live"] == 0, "the Delete key leaves a recording that records"


def test_a_device_that_may_only_watch_sees_them_alone(seen):
    menus, shown = seen["watch_only"]
    assert menus == [] and shown


def test_a_server_that_does_not_answer_keeps_what_it_said(seen):
    kept, note, words = seen["down"]
    assert sorted(kept) == ["Agenda", "Drama", "Drama"]
    assert note == words
    cards, jobs = seen["no_jobs"]
    assert sorted(cards) == ["Agenda", "Drama", "Drama"] and jobs


def test_the_pane_follows_a_server_recording_to_its_library(seen):
    found, shown, mode, picked, other = seen["reveal"]
    assert found and shown and mode == "rec" and picked and not other


def test_a_kids_profile_has_none_of_it(seen):
    shown, server, kept = seen["kids"]
    assert not shown and not server and kept is None


def test_the_library_shown_last_is_shown_again(seen):
    assert seen["again"] == [True, 1]


def test_the_link_asks_lists_cancels_and_moves_jobs_as_the_api_says(monkeypatch):
    from dopeiptv.core import server_link as sl
    sent = []

    def request(paired, method, path, body=None, expected=(200,), **_k):
        sent.append((method, path, body, expected))
        if method == "GET":
            return {"items": [{"id": "a1b2c3d4e5", "title": "News", "channel": "One",
                               "start": 10, "stop": 20, "state": "held", "error": "NO_ROOM"},
                              {"id": "../x", "title": "bad"},
                              {"id": "b1b2c3d4e5", "title": "Hidden", "channel": "Two",
                               "start": 5, "stop": None, "state": "odd", "private": True,
                               "error": "SECRET"},
                              "not a row"]}
        if method == "PATCH":
            return {"id": "a1b2c3d4e5", "title": "News", "start": body["start"],
                    "stop": body["stop"], "state": "scheduled"}
        return None
    monkeypatch.setattr(sl, "request", request)
    jobs = sl.jobs(object())
    assert [(j.id, j.state, j.error) for j in jobs] == [
        ("a1b2c3d4e5", "held", "NO_ROOM"), ("b1b2c3d4e5", "scheduled", "")]
    assert (jobs[1].title, jobs[1].channel, jobs[1].private) == ("", "", True)
    sl.cancel_job(object(), "a1b2c3d4e5")
    moved = sl.change_job(object(), "a1b2c3d4e5", 100, 200)
    assert moved.start == 100 and moved.stop == 200
    assert sent[1:] == [("DELETE", "/api/v1/jobs/a1b2c3d4e5", None, (204,)),
                        ("PATCH", "/api/v1/jobs/a1b2c3d4e5", {"start": 100, "stop": 200},
                         (200,))]
    for bad in ("", "../x", "a/b", "x" * 65):
        with pytest.raises(sl.LinkError):
            sl.cancel_job(object(), bad)
        with pytest.raises(sl.LinkError):
            sl.change_job(object(), bad, 1, 2)
    assert len(sent) == 3, "an id that is no id is never sent"
    with pytest.raises(sl.LinkError):
        sl.read_jobs([])
