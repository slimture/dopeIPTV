"""A series rule keeps its latest N recordings, or those of N days
(core/rec_retention.py): once one of its recordings is done the older ones
past the limit are deleted - watched ones first, an unwatched one only when
the limit cannot otherwise be met, one marked Keep never, nothing but the
rule's own recordings inside the recordings folder - by one recorder at a
time, through the delete path the window's Delete takes."""
from __future__ import annotations

import json
import os
import time

import pytest

pytest.importorskip("PyQt6.QtWidgets")

from PyQt6.QtCore import QSettings  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from dopeiptv.core import rec_claims, rec_mp4, rec_view, series_rules  # noqa: E402
from dopeiptv.core import rec_retention as rr  # noqa: E402
from dopeiptv.core.recording import RecordingManager, rule_recordings  # noqa: E402

DAY = 86400.0


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


# -- the plan ---------------------------------------------------------------------------


def R(name, age_days, watched=False, kept=False, now=10 * 365 * DAY):
    return rr.Rec(name, now - age_days * DAY, watched, kept)


def test_latest_n_deletes_the_watched_ones_first_then_the_oldest_unwatched():
    now = 10 * 365 * DAY
    recs = [R("new", 0), R("w1", 1, watched=True), R("u2", 2), R("u3", 3), R("w4", 4, True)]
    assert rr.plan(recs, (rr.LATEST, 5), now, "new") == []
    assert rr.plan(recs, (rr.LATEST, 3), now, "new") == ["w4", "w1"], "watched ones first, oldest first"
    assert rr.plan(recs, (rr.LATEST, 2), now, "new") == ["w4", "w1", "u3"]
    assert rr.plan(recs, (rr.LATEST, 1), now, "new") == ["w4", "w1", "u3", "u2"], "never the newest"


def test_one_marked_keep_is_neither_counted_nor_deleted():
    now = 10 * 365 * DAY
    recs = [R("new", 0), R("k", 9, watched=True, kept=True), R("u", 5)]
    assert rr.plan(recs, (rr.LATEST, 2), now, "new") == []
    assert rr.plan(recs, (rr.LATEST, 1), now, "new") == ["u"]
    assert rr.plan(recs, (rr.DAYS, 1), now, "new") == ["u"]


def test_n_days_deletes_what_began_before_watched_first():
    now = 10 * 365 * DAY
    recs = [R("new", 0), R("u10", 10), R("w8", 8, True), R("w2", 2, True), R("u3", 3)]
    assert rr.plan(recs, (rr.DAYS, 7), now, "new") == ["w8", "u10"]
    assert rr.plan(recs, (rr.DAYS, 30), now, "new") == []
    assert rr.plan(recs, None, now, "new") == [], "no limit: everything kept"


def test_the_parts_of_one_airing_are_one_recording():
    """A recording carried on, cut by a crash or stopped for a higher
    priority is in parts: counted once, never one part without the other,
    and the parts of the one just done never."""
    now = 10 * 365 * DAY
    first = rr.Rec("new-1", now - 3600, airing=now - 3700)
    rest = rr.Rec("new-2", now - 1800, airing=now - 3700)
    old = [rr.Rec("old-1", now - 3 * DAY, airing=now - 3 * DAY),
           rr.Rec("old-2", now - 3 * DAY + 900, True, airing=now - 3 * DAY)]
    lone = R("lone", 5)
    assert rr.plan([first, rest], (rr.LATEST, 1), now, "new-2") == []
    assert rr.plan([first, rest, lone], (rr.LATEST, 1), now, "new-2") == ["lone"]
    assert rr.plan([first, rest, *old], (rr.LATEST, 2), now, "new-2") == []
    assert rr.plan([first, rest, *old, lone], (rr.LATEST, 2), now, "new-2") == ["lone"]
    assert rr.plan([first, rest, *old, lone], (rr.LATEST, 1), now, "new-2") == [
        "lone", "old-1", "old-2"], "half watched is not watched; both parts go together"
    assert rr.plan([first, rest, *old], (rr.DAYS, 1), now, "new-2") == ["old-1", "old-2"]
    # A part marked Keep, or in use, keeps the whole recording.
    kept = rr.Rec("old-1", now - 3 * DAY, kept=True, airing=now - 3 * DAY)
    assert rr.plan([first, rest, kept, old[1], lone], (rr.LATEST, 1), now, "new-2") == ["lone"]
    busy = rr.Rec("old-1", now - 3 * DAY, airing=now - 3 * DAY, busy=True)
    assert rr.plan([first, rest, busy, old[1], lone], (rr.LATEST, 1), now, "new-2") == ["lone"]
    assert rr.plan([first, rest, busy, old[1]], (rr.DAYS, 1), now, "new-2") == []


def test_a_limit_is_read_as_from_outside():
    assert rr.limit_of({"keep": {"latest": 5}}) == (rr.LATEST, 5)
    assert rr.limit_of({"keep": {"days": 30}}) == (rr.DAYS, 30)
    for odd in ({"latest": 0}, {"latest": -1}, {"latest": 1000}, {"days": 4000},
                {"latest": True}, {"latest": 5.0}, {"latest": "5"}, {"weeks": 2},
                {"latest": 5, "days": 3}, [], "5", None, {"latest": 10 ** 400}):
        assert rr.limit_of({"keep": odd}) is None, odd
    assert rr.stored(None) == {} and rr.stored((rr.LATEST, 0)) == {}
    assert rr.stored((rr.DAYS, 7)) == {"keep": {"days": 7}}


def test_a_rule_keeps_its_limit(tmp_path):
    s = QSettings(str(tmp_path / "r.ini"), QSettings.Format.IniFormat)
    store = series_rules.SeriesRuleStore(s, "a")
    rule = store.add(series_rules.make_rule("News"))
    assert store.set_keep(rule["id"], (rr.LATEST, 3)) and not store.set_keep(rule["id"], (rr.LATEST, 3))
    assert rr.limit_of(series_rules.SeriesRuleStore(s, "a").get(rule["id"])) == (rr.LATEST, 3)
    assert store.set_keep(rule["id"], None) and rr.limit_of(store.get(rule["id"])) is None


# -- the recorder ---------------------------------------------------------------------


def _setup(tmp_path, limit=(rr.LATEST, 2), claims=None):
    s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    root = tmp_path / "rec"
    root.mkdir()
    s.setValue("recordings_dir", str(root))
    store = series_rules.SeriesRuleStore(s, "a")
    rule = store.add(series_rules.make_rule("News"))
    store.set_keep(rule["id"], limit)
    rec = RecordingManager(s, claims=claims)
    rec._timer.stop()
    return s, rec, rule["id"], root


def _recording(rec, folder, name, rule, age_days, keep=None, fresh=False):
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(str(folder), name)
    with open(path, "wb") as f:
        f.write(b"\x47" * 188)
    start = time.time() - age_days * DAY
    rec.write_info(path, "", "", channel="One", start=start, rule=rule, keep=keep)
    if not fresh:
        # Done a while ago: one written to just now is left alone.
        os.utime(path, (start + 3600, start + 3600) if age_days else (start - 3600,) * 2)
    return path


def _wait(app, cond, secs=5.0):
    end = time.monotonic() + secs
    while not cond() and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)
    return cond()


def test_a_rules_older_recordings_past_its_limit_go_with_what_goes_with_them(app, tmp_path):
    s, rec, rid, root = _setup(tmp_path)
    old = _recording(rec, root, "News 1.ts", rid, 3)
    watched = _recording(rec, root / "sub", "News 2.ts", rid, 2)
    mid = _recording(rec, root, "News 3.ts", rid, 1)
    other = _recording(rec, root, "Other.ts", "zz99", 9)
    plain = _recording(rec, root, "By hand.ts", "", 9)
    kept = _recording(rec, root, "News kept.ts", rid, 9, keep=True)
    new = _recording(rec, root, "News 4.ts", rid, 0)
    # Watched in one profile, and in the marks from before profiles.
    s.setValue("profiles/p1/rec_watched", json.dumps({watched: 1, other: 2}))
    s.setValue("rec_watched", json.dumps({old: 3}))
    done_job = {"id": "x", "status": "done", "path": old, "title": "News"}
    rec.jobs.append(done_job)
    removed: list = []
    rec.files_removed.connect(removed.extend)
    rec._after({"id": "n", "status": "done", "path": new, "rule": rid, "source": "a",
                "title": "News"})
    assert _wait(app, lambda: removed)
    # 4 of the rule's (the kept one not counted), 2 past its 2: the two
    # watched ones, the oldest first; the unwatched one and the new stay.
    assert removed == [old, watched]
    for path in removed:
        assert not os.path.exists(path) and not os.path.exists(path + ".info.json")
    assert os.path.exists(new) and os.path.exists(new + ".info.json"), "never the one just done"
    for path in (other, plain, kept):
        assert os.path.exists(path), path
    assert old not in rec_view.watched_anywhere(s) and watched not in rec_view.watched_anywhere(s)
    assert other in rec_view.watched_anywhere(s), "another's mark stays"
    assert done_job not in rec.jobs, "its job off the list"
    assert os.path.exists(mid)


def test_unwatched_ones_go_only_when_the_limit_needs_them(app, tmp_path):
    s, rec, rid, root = _setup(tmp_path, (rr.LATEST, 3))
    a = _recording(rec, root, "a.ts", rid, 4)
    b = _recording(rec, root, "b.ts", rid, 3)
    w = _recording(rec, root, "w.ts", rid, 1)
    new = _recording(rec, root, "new.ts", rid, 0)
    s.setValue("profiles/p2/rec_watched", json.dumps({w: 1}))
    removed: list = []
    rec.files_removed.connect(removed.extend)
    rec._after({"id": "n", "status": "done", "path": new, "rule": rid, "source": "a"})
    assert _wait(app, lambda: removed)
    assert removed == [w], "the watched one, though newer than the unwatched"
    assert os.path.exists(a) and os.path.exists(b)


def test_nothing_outside_the_folder_nor_a_link_nor_what_is_busy(app, tmp_path):
    s, rec, rid, root = _setup(tmp_path, (rr.LATEST, 1))
    outside = tmp_path / "elsewhere"
    far = _recording(rec, outside, "far.ts", rid, 9)
    os.symlink(far, str(root / "link.ts"))
    with open(str(root / "link.ts.info.json"), "w") as f:
        json.dump({"title": "", "description": "", "icon": "", "rule": rid}, f)
    saving = _recording(rec, root, "saving.ts", rid, 8)
    rec_mp4.Journal(s).add(saving, "News", "One")
    recording = _recording(rec, root, "now.ts", rid, 7)
    rec.jobs.append({"id": "r", "status": "recording", "path": recording})
    gone = _recording(rec, root, "gone.ts", rid, 6)
    new = _recording(rec, root, "new.ts", rid, 0)
    removed: list = []
    rec.files_removed.connect(removed.extend)
    rec._after({"id": "n", "status": "done", "path": new, "rule": rid, "source": "a"})
    assert _wait(app, lambda: removed)
    assert removed == [gone]
    for path in (far, str(root / "link.ts"), saving, recording, new):
        assert os.path.lexists(path), path


def test_one_that_began_after_the_look_at_the_jobs_is_never_deleted(app, tmp_path):
    """Two episodes back to back, the rule keeping its latest one: the
    second began as the first ended - after the look at the jobs - and is
    being written. It is the rule's newest, and nobody's to delete."""
    s, rec, rid, root = _setup(tmp_path, (rr.LATEST, 1))
    old = _recording(rec, root, "old.ts", rid, 3)
    new = _recording(rec, root, "new.ts", rid, 0)
    began = _recording(rec, root, "began.ts", rid, 0, fresh=True)
    removed: list = []
    rec.files_removed.connect(removed.extend)
    rec._after({"id": "n", "status": "done", "path": new, "rule": rid, "source": "a"})
    assert _wait(app, lambda: removed)
    assert removed == [old]
    assert os.path.exists(began) and os.path.exists(new)


def test_a_busy_file_is_left_alone_however_its_path_is_spelt(app, tmp_path):
    s, rec, rid, root = _setup(tmp_path, (rr.LATEST, 1))
    old = _recording(rec, root, "old.ts", rid, 3)
    recording = _recording(rec, root / "sub", "now.ts", rid, 2)
    odd = os.path.join(str(root), ".", "sub", "..", "sub", "now.ts")
    got = rule_recordings(str(root), rid, leave={odd})
    assert {r.path: r.busy for r in got} == {old: False, recording: True}
    assert rr.plan(got, (rr.LATEST, 1), time.time(), "") == []
    assert rr.plan([*got, rr.Rec("x", 1.0)], (rr.LATEST, 1), time.time(), "") == ["x"]


def test_the_first_part_of_the_recording_just_done_stays(app, tmp_path):
    """Keep the latest one; the newest episode gave way to a higher
    priority and went on in a file of its own: both parts are the latest."""
    s, rec, rid, root = _setup(tmp_path, (rr.LATEST, 1))
    old = _recording(rec, root, "old.ts", rid, 3)
    job = {"id": "n", "status": "done", "rule": rid, "source": "a", "title": "News",
           "channel": "One", "prog_start": time.time() - 7200, "start": time.time() - 7500}
    first, rest = str(root / "first.ts"), str(root / "rest.ts")
    for path, began in ((first, time.time() - 7200), (rest, time.time() - 3600)):
        with open(path, "wb") as f:
            f.write(b"\x47" * 188)
        rec._info_at_start(path, job, began)
        os.utime(path, (began + 1800,) * 2)
    assert rec.read_info(first)["airing"] == rec.read_info(rest)["airing"] == int(job["prog_start"])
    rec.write_info(first, "A title", "")            # an edit keeps it
    assert rec.read_info(first)["airing"] == int(job["prog_start"])
    removed: list = []
    rec.files_removed.connect(removed.extend)
    rec._after({**job, "path": rest})
    assert _wait(app, lambda: removed)
    assert removed == [old] and os.path.exists(first) and os.path.exists(rest)


def _part(rec, root, name, rid, airing, age_days):
    path = str(root / name)
    with open(path, "wb") as f:
        f.write(b"\x47" * 188)
    began = time.time() - age_days * DAY
    rec._info_at_start(path, {"rule": rid, "channel": "One", "prog_start": airing}, began)
    os.utime(path, (began + 1800,) * 2)
    return path


def test_what_plays_now_is_never_deleted_nor_its_other_part(app, tmp_path):
    """The window says which files play (RecordingManager.playing): the
    watched recording on screen stays, and the other part of it."""
    s, rec, rid, root = _setup(tmp_path, (rr.LATEST, 1))
    airing = time.time() - 3 * DAY
    playing = _part(rec, root, "playing.ts", rid, airing, 3)
    other = _part(rec, root, "its rest.ts", rid, airing, 2.98)
    old = _recording(rec, root, "old.ts", rid, 5)
    new = _recording(rec, root, "new.ts", rid, 0)
    s.setValue("rec_watched", json.dumps({playing: 1, other: 1}))
    rec.playing = lambda: [os.path.join(str(root), ".", "playing.ts")]
    removed: list = []
    rec.files_removed.connect(removed.extend)
    rec._after({"id": "n", "status": "done", "path": new, "rule": rid, "source": "a"})
    assert _wait(app, lambda: removed)
    assert removed == [old] and os.path.exists(playing) and os.path.exists(other)
    # Nothing plays any more: the next recording done takes them both.
    rec.playing = lambda: []
    del removed[:]
    rec._after({"id": "m", "status": "done", "path": new, "rule": rid, "source": "a"})
    assert _wait(app, lambda: len(removed) == 2) and sorted(removed) == sorted([playing, other])


def test_when_what_plays_cannot_be_said_nothing_is_deleted(app, tmp_path, caplog):
    s, rec, rid, root = _setup(tmp_path, (rr.LATEST, 1))
    old = _recording(rec, root, "old.ts", rid, 5)
    new = _recording(rec, root, "new.ts", rid, 0)

    def broken():
        raise RuntimeError("the player is half torn down")

    rec.playing = broken
    rec._after({"id": "n", "status": "done", "path": new, "rule": rid, "source": "a"})
    _wait(app, lambda: False, 0.4)
    assert os.path.exists(old)


def test_the_window_says_the_files_that_play():
    from types import SimpleNamespace as NS
    from dopeiptv.ui.mw_recording import _RecordingMixin
    film = os.path.abspath(os.path.join(os.sep, "rec", "Film.ts"))
    w = NS(player=NS(current_url=film),
           _multiview_win=NS(cells=[NS(url="http://a.example.com/1.ts"), NS(url=film + "2")]),
           _cast_ctx={"row_url": "http://192.168.1.5:8000/x.m3u8", "row_source": film + "3"},
           cast=NS(active=object()))
    assert _RecordingMixin._rec_playing_files(w) == [film, film + "2", film + "3"]
    w = NS(player=NS(current_url="http://127.0.0.1:5000/live"), _multiview_win=None,
           _cast_ctx={"row_source": film}, cast=NS(active=None))
    assert _RecordingMixin._rec_playing_files(w) == []


@pytest.mark.parametrize("download", [False, True])
def test_a_ts_beside_an_mp4_is_not_proof_of_a_recording(app, tmp_path, download):
    """The download or unlabelled TS may have nothing to do with the MP4."""
    s, rec, rid, root = _setup(tmp_path, (rr.LATEST, 1))
    old = _recording(rec, root, "old.mp4", rid, 5)
    left = str(root / "old.ts")
    if download:
        (root / "old.ts.dl.json").write_text("{}")
    original = _recording(rec, root, "original.ts", rid, 4)
    converted = _recording(rec, root, "original.mp4", rid, 4)
    mine = _recording(rec, root, "second.mp4", "zz99", 5)       # another rule's MP4
    others_ts = str(root / "second.ts")
    own = _recording(rec, root, "third.mp4", rid, 4, keep=True)  # kept: its .ts stays
    kept_ts = str(root / "third.ts")
    for path in (left, others_ts, kept_ts):
        with open(path, "wb") as f:
            f.write(b"\x47" * 188)
        os.utime(path, (time.time() - 5 * DAY,) * 2)
    with_info = _recording(rec, root, "fourth.ts", "", 5)        # a recording of its own
    _recording(rec, root, "fourth.mp4", rid, 5.5)
    new = _recording(rec, root, "new.mp4", rid, 0)
    removed: list = []
    rec.files_removed.connect(removed.extend)
    rec._after({"id": "n", "status": "done", "path": new, "rule": rid, "source": "a"})
    assert _wait(app, lambda: len(removed) == 4)
    assert sorted(removed) == sorted([old, str(root / "fourth.mp4"), original, converted])
    assert os.path.exists(left), "the file name alone does not establish ownership"
    for path in (others_ts, kept_ts, with_info, mine, own):
        assert os.path.exists(path), path
    assert rule_recordings(str(root), rid) and all(
        not r.path.endswith(".ts") for r in rule_recordings(str(root), rid)), "never by itself"


def test_only_one_recorder_deletes_at_a_time(app, tmp_path):
    folder = str(tmp_path / "claims")
    window = rec_claims.Claims(folder, rec_claims.WINDOW)
    server = rec_claims.Claims(folder, rec_claims.SERVER)
    s, rec, rid, root = _setup(tmp_path, (rr.LATEST, 1), claims=window)
    old = _recording(rec, root, "old.ts", rid, 3)
    new = _recording(rec, root, "new.ts", rid, 0)
    with server.tidy_lock() as got:
        assert got
        with window.tidy_lock() as again:
            assert not again, "held by the other"
        rec._after({"id": "n", "status": "done", "path": new, "rule": rid, "source": "a"})
        _wait(app, lambda: False, 0.5)
        assert os.path.exists(old), "the other deletes now: left to it"
    rec.jobs.clear()
    removed: list = []
    rec.files_removed.connect(removed.extend)
    rec._after({"id": "m", "status": "done", "path": new, "rule": rid, "source": "a"})
    assert _wait(app, lambda: removed) and removed == [old]
    rec.shutdown()


def test_no_limit_or_no_rule_deletes_nothing(app, tmp_path):
    s, rec, rid, root = _setup(tmp_path, None)
    old = _recording(rec, root, "old.ts", rid, 300)
    new = _recording(rec, root, "new.ts", rid, 0)
    rec._after({"id": "n", "status": "done", "path": new, "rule": rid, "source": "a"})
    rec._after({"id": "m", "status": "done", "path": new, "source": "a"})
    _wait(app, lambda: False, 0.3)
    assert os.path.exists(old)
    assert rule_recordings(str(root), rid) and rule_recordings(str(root), "") == []


def test_a_sidecar_keeps_its_rule_and_keep_through_edits(app, tmp_path):
    s, rec, rid, root = _setup(tmp_path)
    path = _recording(rec, root, "x.ts", rid, 1)
    rec.set_keep(path, True)
    rec.write_info(path, "A new title", "Words")
    info = rec.read_info(path)
    assert info["rule"] == rid and info["keep"] is True and info["title"] == "A new title"
    assert rec.is_kept(path) and next(f for f in rec.files() if f["_path"] == path)["_keep"]
    rec.set_keep(path, False)
    assert not rec.is_kept(path) and rec.read_info(path)["rule"] == rid


def test_the_windows_delete_takes_the_same_path(app, tmp_path):
    s, rec, rid, root = _setup(tmp_path)
    path = _recording(rec, root, "x.ts", rid, 1)
    halves = (rec_mp4.part_path(path), os.path.join(root, ".dope-x.mp4"))
    for half in halves:
        with open(half, "wb") as f:
            f.write(b"half")
    rec_mp4.Journal(s).add(path, "x", "One")
    rec.jobs.append({"id": "d", "status": "done", "path": path})
    rec.delete_recording(path)
    assert not any(os.path.exists(p) for p in (path, path + ".info.json", *halves))
    assert not rec_mp4.Journal(s).get(path) and not rec.jobs
    with pytest.raises(OSError):
        rec.delete_recording(path)


def test_hidden_stays_through_an_edit_and_a_move_and_is_never_missing_on_the_way(tmp_path):
    from dopeiptv.core.recording import RecordingManager, is_hidden, read_info
    m = RecordingManager.__new__(RecordingManager)
    a, b = tmp_path / "a.ts", tmp_path / "sub" / "a.ts"
    b.parent.mkdir()
    a.write_bytes(b"x")
    m.write_info(str(a), "News", "", icon="", channel="One", start=100.0)
    assert not is_hidden(str(a)) and m.set_hidden(str(a), True) and is_hidden(str(a))
    m.write_info(str(a), "Late news", "Words")
    assert is_hidden(str(a)) and read_info(str(a))["title"] == "Late news"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.ts", "a.ts.info.json", "sub"]
    m.info_ahead(str(a), str(b))
    assert is_hidden(str(a)) and is_hidden(str(b)), "said in both places until it is moved"
    assert m.set_hidden(str(a), False) and not is_hidden(str(a))
    assert read_info(str(a)) == {"title": "Late news", "description": "Words", "channel": "One",
                                 "start": 100}
    # Hidden with nothing else said of it: kept; shown again: no sidecar left.
    c = tmp_path / "c.ts"
    c.write_bytes(b"x")
    assert m.set_hidden(str(c), True) and is_hidden(str(c))
    assert m.set_hidden(str(c), False) and not (tmp_path / "c.ts.info.json").exists()
