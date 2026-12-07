"""Conflict priority (core/rec_priority.py): of two scheduled recordings the
account's connections cannot hold both of, the higher priority records - the
first asked at once, or in place of a lower one already recording over a
connection of its own, whose part is kept and whose rest waits, held, for
room. Equal priorities change nothing at all."""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

pytest.importorskip("PyQt6.QtWidgets")

from PyQt6.QtCore import QSettings  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from dopeiptv.core import rec_priority as rp  # noqa: E402
from dopeiptv.core import series_rules  # noqa: E402
from dopeiptv.core.recording import RecordingManager  # noqa: E402

H = 3600.0


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


# -- the pure rules ---------------------------------------------------------------------


def test_a_priority_is_read_as_from_outside():
    assert rp.of({}) == rp.NORMAL and rp.of(None) == rp.NORMAL
    assert rp.of({"priority": 1}) == rp.HIGH and rp.of({"priority": -1}) == rp.LOW
    for odd in (True, 2, "1", 1.0, float("inf"), None, [1]):
        assert rp.of({"priority": odd}) == rp.NORMAL, odd
    assert rp.stored(rp.NORMAL) == {} and rp.stored(7) == {}
    assert rp.stored(rp.HIGH) == {"priority": 1}


def test_equal_priorities_keep_the_order_and_a_higher_one_goes_first():
    a, b, c, d = ({"id": n, "due": True} for n in "abcd")
    d["due"] = False
    jobs = [a, d, b, c]
    assert rp.in_turn(jobs, lambda j: j["due"]) == jobs, "all equal: exactly as listed"
    c["priority"] = 1
    a["priority"] = -1
    got = rp.in_turn(jobs, lambda j: j["due"])
    assert [j["id"] for j in got] == ["c", "d", "b", "a"], "the one not due keeps its place"


def _rec(**kw):
    j = {"status": "recording", "_own": True, "source": "a", "start": 1.0}
    j.update(kw)
    return j


def test_only_a_lower_recording_of_its_source_with_its_own_connection_gives_way():
    due = {"source": "a", "priority": 1, "status": "scheduled"}
    low = _rec(priority=-1, id="low")
    normal = _rec(id="normal", start=2.0)
    assert rp.victim([normal, low, due], due) is low, "the lowest first"
    assert rp.victim([normal, _rec(id="later", start=5.0), due], due)["id"] == "later"
    for k in (_rec(by_hand=True), _rec(inplayer=True), _rec(_own=False),
              _rec(_elsewhere={"who": "server"}), _rec(source="b"), _rec(priority=1),
              _rec(status="scheduled")):
        assert rp.victim([k, due], due) is None, k
    assert rp.victim([low], {"priority": 1, "source": ""}) is None, "its account not known"
    assert rp.victim([low], {"priority": -1, "source": "a"}) is None


def test_planning_leaves_a_higher_airing_in_beside_a_lower_recording():
    now = 1000.0
    job = {"status": "scheduled", "start": now + H, "stop": now + 2 * H, "stream_key": "1",
           "url": "u1", "title": "low show", "source": "a", "rule": "r1"}

    def airing(rule):
        return series_rules.Airing(rule, {"stream_id": "2"}, "2", "Other", now + H, now + 2 * H,
                                   url="u2", source="a")

    left: list = []
    assert series_rules.plan([airing("r2")], [job], [], now, connections=1, left_out=left) == []
    assert left and left[0][1] == series_rules.CONNECTIONS, "equal: as before"
    plans = series_rules.plan([airing("r2")], [job], [], now, connections=1,
                              priorities={"r2": rp.HIGH})
    assert len(plans) == 1, "a higher one is planned, decided as it comes due"
    job["priority"] = rp.HIGH
    assert series_rules.plan([airing("r2")], [job], [], now, connections=1,
                             priorities={"r2": rp.HIGH}) == []


# -- the recorder ---------------------------------------------------------------------


class Proc:
    def __init__(self):
        self.stopped = False

    def poll(self):
        return 0 if self.stopped else None

    def terminate(self):
        self.stopped = True

    def wait(self, _t=None):
        return 0

    def kill(self):
        self.stopped = True


def _setup(tmp_path, limit=1):
    s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    s.setValue("recordings_dir", str(tmp_path / "rec"))
    rec = RecordingManager(s)
    rec._timer.stop()
    rec.recorder = lambda: ("ffmpeg", "/bin/true")
    opened: list[str] = []
    asked: list[dict] = []
    others = [0]                # connections something else of the app's holds

    def spawn(j):
        opened.append(j["title"])
        path = str(tmp_path / f"{j['title']}.ts")
        j.update(status="recording", proc=Proc(), _own=True, path=path, _since=time.time())

    def may_open(j):
        asked.append(dict(j))
        mine = [k for k in rec.jobs if k.get("status") == "recording" and k.get("_own")
                and k.get("source") == j.get("source") and not k.get("_giving")]
        return rec.OPEN if len(mine) + others[0] < limit else rec.HOLD

    rec.asked, rec.others = asked, others

    rec._spawn = spawn
    rec.may_open = may_open
    return rec, opened


def _job(rec, title, priority=0, **extra):
    now = time.time()
    return rec.add_job(f"http://a.example.com/{title}.ts", title, now + H, now + 2 * H,
                       extra={"source": "a", **rp.stored(priority), **extra})


def _due(*jobs):
    for j in jobs:
        j["start"] = time.time() - 1


def test_due_at_once_the_higher_priority_records(app, tmp_path):
    rec, opened = _setup(tmp_path)
    low = _job(rec, "low")
    high = _job(rec, "high", rp.HIGH)
    _due(low, high)
    rec.tick()
    assert opened == ["high"] and high["status"] == "recording"
    assert low["status"] == "scheduled" and low["_held"]
    assert low.get("_held_why") == rp.HELD


def test_due_at_once_with_equal_priorities_the_first_listed_records_as_before(app, tmp_path):
    rec, opened = _setup(tmp_path)
    first = _job(rec, "first")
    second = _job(rec, "second")
    _due(first, second)
    rec.tick()
    assert opened == ["first"] and first["status"] == "recording"
    assert second["_held"] and "_held_why" not in second


def test_a_higher_one_takes_the_place_of_a_lower_one_whose_part_is_kept(app, tmp_path):
    rec, opened = _setup(tmp_path)
    low = _job(rec, "low", rp.LOW)
    _due(low)
    rec.tick()
    assert opened == ["low"]
    proc, path = low["proc"], low["path"]
    stopped: list = []
    rec.recording_stopped.connect(lambda t, why: stopped.append((t, why)))
    high = _job(rec, "high")
    _due(high)
    rec.tick()
    assert proc.stopped, "its connection ended"
    part = next(j for j in rec.jobs if j.get("path") == path)
    assert part is not low and part["status"] == "done", "what it recorded is a recording"
    assert stopped == [("low", RecordingManager.YIELDED)]
    assert low["status"] == "scheduled" and low["_held"] and low["path"] == ""
    assert low[RecordingManager.CARRY]["priority"] is True
    assert "proc" in low and low["proc"] is None
    rec.tick()                              # its connection let go: the higher one asks again
    assert opened == ["low", "high"] and high["status"] == "recording"
    assert low["status"] == "scheduled" and low["_held_why"] == rp.HELD
    rec.cancel(high["id"])
    rec.tick()                              # room again: the rest of it records
    assert opened[-1] == "low" and low["status"] == "recording"


def test_a_lower_one_is_not_stopped_when_its_going_makes_no_room(app, tmp_path):
    """Two connections: the player holds one, a low recording the other.
    Then the source's limit drops to what the player holds alone (or the
    box's own recording, a device's channel: anything but the low one fills
    it): stopping the low one would lose its rest and start nothing."""
    rec, opened = _setup(tmp_path, limit=1)
    low = _job(rec, "low", rp.LOW)
    _due(low)
    rec.tick()
    assert opened == ["low"]
    rec.others[0] = 1           # the player holds the account's one connection too
    stopped: list = []
    rec.recording_stopped.connect(lambda t, why: stopped.append((t, why)))
    high = _job(rec, "high", rp.HIGH)
    _due(high)
    del rec.asked[:]
    rec.tick()
    assert low["status"] == "recording" and not low["proc"].stopped and not stopped
    assert high["status"] == "scheduled" and high["_held"] and opened == ["low"]
    assert "_giving" not in low and "_yielding" not in high
    # Asked last as any held recording is - said, and offered Record anyway.
    assert not rec.asked[-1].get("_yielding") and not rec.asked[-1].get("_held")
    assert [bool(a.get("_yielding")) for a in rec.asked] == [True, True, False]
    rec.others[0] = 0           # the player stopped: now its going makes the room
    rec.tick()
    assert low["proc"] is None and stopped == [("low", RecordingManager.YIELDED)]


def test_one_made_of_what_plays_meanwhile_stops_nothing(app, tmp_path):
    rec, opened = _setup(tmp_path)
    low = _job(rec, "low", rp.LOW)
    _due(low)
    rec.tick()
    high = _job(rec, "high", rp.HIGH)
    _due(high)
    calls = []

    def may_open(j):
        calls.append(1)
        if len(calls) == 2:     # asked again: its channel plays by now
            j.update(status="recording", inplayer=True, path="x", recorder=None)
            return rec.RIDE
        return rec.HOLD

    rec.may_open = may_open
    rec.tick()
    assert low["status"] == "recording" and not low["proc"].stopped
    assert high["status"] == "recording" and len(calls) == 2


def test_who_cannot_say_stops_nothing(app, tmp_path):
    rec, opened = _setup(tmp_path)
    low = _job(rec, "low", rp.LOW)
    _due(low)
    rec.tick()
    high = _job(rec, "high", rp.HIGH)
    _due(high)
    inner = rec.may_open

    def may_open(j):
        if any(k.get("_giving") for k in rec.jobs):
            raise RuntimeError("the box did not answer")
        return inner(j)

    rec.may_open = may_open
    rec.tick()
    assert low["status"] == "recording" and not low["proc"].stopped and high["_held"]


def test_equal_priorities_never_stop_a_recording(app, tmp_path):
    rec, opened = _setup(tmp_path)
    first = _job(rec, "first")
    _due(first)
    rec.tick()
    second = _job(rec, "second")
    _due(second)
    rec.tick()
    assert first["status"] == "recording" and not first["proc"].stopped
    assert second["_held"] and opened == ["first"]


def test_one_started_by_hand_is_never_stopped(app, tmp_path):
    rec, opened = _setup(tmp_path)
    mine = _job(rec, "mine", rp.LOW, by_hand=True)
    _due(mine)
    rec.tick()
    _due(_job(rec, "high", rp.HIGH))
    rec.tick()
    assert mine["status"] == "recording" and not mine["proc"].stopped
    assert opened == ["mine"]


def test_a_priority_is_kept_in_the_list_and_edited(app, tmp_path):
    rec, _opened = _setup(tmp_path)
    job = _job(rec, "show")
    assert rec.set_priority(job["id"], rp.HIGH)
    assert '"priority": 1' in rec.settings.value("recording_jobs")
    assert not rec.set_priority(job["id"], rp.HIGH)
    assert rec.set_priority(job["id"], rp.NORMAL) and rp.of(job) == rp.NORMAL
    assert "_held_why" not in rec.settings.value("recording_jobs")


def test_a_rule_keeps_its_priority_and_hands_it_to_what_it_schedules(app, tmp_path):
    s = QSettings(str(tmp_path / "r.ini"), QSettings.Format.IniFormat)
    store = series_rules.SeriesRuleStore(s, "a")
    rule = store.add(series_rules.make_rule("News"))
    assert rp.of(rule) == rp.NORMAL
    assert store.set_priority(rule["id"], rp.HIGH) and not store.set_priority(rule["id"], rp.HIGH)
    assert rp.of(series_rules.SeriesRuleStore(s, "a").get(rule["id"])) == rp.HIGH
    from dopeiptv.core import series_plan
    now = time.time()
    a = series_rules.Airing(rule["id"], {"stream_id": "1", "name": "One"}, "1", "News",
                            now + H, now + 2 * H, url="http://a.example.com/1.ts", source="a")
    rec = SimpleNamespace(jobs=[], added=[])
    rec.cancel = rec.remove_job = lambda _i: None
    rec.update_job_times = lambda *_a, **_k: None
    rec.recorder = lambda: ("ffmpeg", "/bin/true")
    rec.total_cap_exceeded = lambda: False
    rec.add_job = lambda *a, **k: rec.added.append(k["extra"])
    series_plan.schedule([a], rec, store, s, later=False, max_connections=None,
                         name_of=lambda ch: "One", extra_of=lambda ch: {"source": "a"})
    assert rec.added and rec.added[0]["priority"] == rp.HIGH


# -- the window --------------------------------------------------------------------------


def test_a_held_rows_words_say_a_higher_priority_holds_the_connection():
    from dopeiptv.i18n import tr
    from dopeiptv.ui.mw_recording import _RecordingMixin, rec_reason
    words = _RecordingMixin._rec_wait_words(SimpleNamespace(), {"_held_why": rp.HELD})
    assert words == tr("rec_held_priority")
    assert _RecordingMixin._rec_wait_words(SimpleNamespace(), {}) == tr("rec_waiting_room")
    assert rec_reason(RecordingManager.YIELDED) == tr("rec_reason_yielded")


def test_the_window_counts_one_about_to_give_way_as_gone():
    """Asked whether a lower one's going makes the room, the window leaves
    its connection out of the count (RecordingManager._way_without)."""
    from dopeiptv.ui.mw_connections import _ConnectionsMixin

    class W(_ConnectionsMixin):
        player = None
        _multiview_win = None
        _failover_source = None
        _playing_src = None
        playlist_store = SimpleNamespace(active_id="a", playlists=lambda: [])
        cast = SimpleNamespace(active=None)

        def __init__(self, jobs):
            self.rec = SimpleNamespace(jobs=jobs)

    low = {"id": "l", "status": "recording", "source": "a", "_own": True,
           "url": "http://a.example.com/1.ts", "proc": object()}
    other = dict(low, id="o", url="http://a.example.com/2.ts")
    w = W([low, other])
    assert len(w._conn_uses()) == 2
    low["_giving"] = True
    assert [u.url for u in w._conn_uses()] == ["http://a.example.com/2.ts"]


def test_the_rule_editor_sets_the_priority_of_a_rule_and_what_it_scheduled(app, tmp_path,
                                                                            monkeypatch):
    from PyQt6.QtWidgets import QComboBox, QDialog, QWidget
    from dopeiptv.ui import a11y
    from dopeiptv.ui.mw_series import _SeriesMixin
    s = QSettings(str(tmp_path / "w.ini"), QSettings.Format.IniFormat)
    s.setValue("recordings_dir", str(tmp_path / "rec"))
    rec = RecordingManager(s)
    rec._timer.stop()
    store = series_rules.SeriesRuleStore(s, "a")
    rule = store.add(series_rules.make_rule("News"))
    now = time.time()
    job = rec.add_job("http://a.example.com/1.ts", "News", now + H, now + 2 * H,
                      extra={"source": "a", "rule": rule["id"]})

    class Win(_SeriesMixin):
        def __init__(self):
            self.series_rules, self.rec = store, rec

        def _series_channel_name(self, ch):
            return "One"

    seen: list = []

    def run(d):
        seen.append(a11y.unnamed(d))
        box = next(c for c in d.findChildren(QComboBox) if c.accessibleName() == tr("rec_priority"))
        box.setCurrentIndex(box.findData(rp.HIGH))
        return 1

    from dopeiptv.i18n import tr
    monkeypatch.setattr(QDialog, "exec", run)
    parent = QWidget()
    assert Win()._edit_series_rule(rule["id"], parent=parent)
    assert seen == [[]], "every control named for a screen reader"
    assert rp.of(store.get(rule["id"])) == rp.HIGH and rp.of(job) == rp.HIGH


def test_while_a_lower_one_gives_way_the_window_asks_and_stops_nothing():
    from dopeiptv.ui.mw_recording import _RecordingMixin

    class W(_RecordingMixin):
        def __init__(self):
            self.asked = []

        def _rec_plays(self, j):
            return False

        def _rec_held_why(self, j, give_way=False, wait=False):
            return (object(), None, False, False)

        def _rec_win(self, j, why):
            self.asked.append("win")
            return None

        def _rec_note_held(self, j):
            self.asked.append("note")

    w = W()
    assert w._rec_may_open({"_yielding": True}) == RecordingManager.HOLD and w.asked == []
    assert w._rec_may_open({}) == RecordingManager.HOLD and w.asked == ["win", "note"]
