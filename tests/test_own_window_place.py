"""A window of its own beside the app (ui/mw_own_window.py): its rewind
buffer handed over and gone with it, the space shared, and where it got to
back in the app - whichever of the two ends first."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from dopeiptv.core import dvr_store, privacy, window_notes
from dopeiptv.core.dvr_pool import DvrPool
from dopeiptv.core.dvr_store import WINDOW_MARK, SegmentStore, clear_of, held_by_others
from dopeiptv.services.resume import ResumeStore

PKT = b"\x47" + b"x" * 187


class Settings(dict):
    def value(self, key, default=None, type=None):  # noqa: A002
        return self.get(key, default)

    def setValue(self, key, value):  # noqa: N802
        self[key] = value

    def remove(self, key):
        self.pop(key, None)

    def sync(self):
        pass


@pytest.fixture
def gone():
    """The number of a process that has ended."""
    p = subprocess.Popen([sys.executable, "-c", ""])
    p.wait()
    return p.pid


@pytest.fixture
def other():
    """One that has not."""
    p = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
    yield p.pid
    p.communicate()


class Ingest:
    def __init__(self, url, store):
        self.url, self.store, self.state, self.connections, self.alive = url, store, "streaming", 1, True

    def start(self):
        pass

    def stop(self, wait=0.0):
        self.alive, self.state = False, "stopped"


def _pool(base, most=10**9):
    return DvrPool(base, 600.0, most, ingest_factory=Ingest, min_free=0)


def _store(root, n=4):
    """A store with *n* closed segments and one being written."""
    root.mkdir(parents=True, exist_ok=True)
    now = [1000.0]
    store = SegmentStore(root, 600.0, 10**9, min_free=0)
    store._clock = lambda: now[0]
    for _ in range(n + 1):
        store.append(PKT * 4)
        now[0] += 30.0
    return store


def test_the_history_handed_over_is_the_same_bytes_and_outlives_the_one_who_gave_it(tmp_path):
    a = _store(tmp_path / "1-aa")
    kept = a.hand_out(tmp_path / "2-bb", 990.0)
    assert len(kept.segments) >= 3 and (kept.root / WINDOW_MARK).exists()
    first = f"{kept.segments[0][0]:08d}.ts"
    want = (tmp_path / "1-aa" / first).read_bytes()
    a.close()
    clear_of(1, tmp_path)
    b = SegmentStore(kept.root, 600.0, 10**9, min_free=0)
    b.take_in(kept.segments)
    assert (kept.root / first).read_bytes() == want
    assert [s.seq for s in b._segs][:len(kept.segments)] == [s[0] for s in kept.segments]
    assert b._run > kept.segments[-1][1], "what follows is a run of its own"
    # A segment that is not whole is none.
    c = SegmentStore(tmp_path / "3-cc", 600.0, 10**9, min_free=0)
    c.take_in([(0, 0, 1.0, 2.0, 999)])
    assert not [s for s in c._segs if s.closed]


def test_a_windows_buffer_goes_with_its_process_and_no_others_does(tmp_path, gone, other):
    for name, mark in ((f"{gone}-aa", True), (f"{gone}-bb", False), (f"{other}-cc", True),
                       (f"{os.getpid()}-dd", False)):
        (tmp_path / name).mkdir()
        (tmp_path / name / "00000001.ts").write_bytes(PKT)
        if mark:
            dvr_store.mark_window(tmp_path / name)
    dvr_store.sweep_abandoned(tmp_path)
    left = {p.name for p in tmp_path.iterdir()}
    assert left == {f"{gone}-bb", f"{other}-cc", f"{os.getpid()}-dd"}, "a crashed app's own may be for later"
    clear_of(gone, tmp_path, None)
    assert {p.name for p in tmp_path.iterdir()} == {f"{other}-cc", f"{os.getpid()}-dd"}


def test_the_space_is_for_the_app_and_its_windows_together(tmp_path, other):
    pool = _pool(tmp_path, most=1000)
    assert pool._cap() == 1000
    folder = tmp_path / f"{other}-aa"
    folder.mkdir()
    (folder / "00000001.ts").write_bytes(b"x" * 300)
    pool._others = held_by_others(tmp_path)
    assert pool._others == (1, 300) and pool._cap() == 700
    (folder / "00000002.ts").write_bytes(b"x" * 600)
    pool._others = held_by_others(tmp_path)
    assert pool._cap() == 500, "never less than an even share"
    pool.close_all()


def test_a_segment_held_under_two_names_takes_its_space_once(tmp_path, other):
    (tmp_path / "mine").mkdir()
    (tmp_path / "mine" / "00000001.ts").write_bytes(b"x" * 300)
    (tmp_path / f"{other}-aa").mkdir()
    os.link(tmp_path / "mine" / "00000001.ts", tmp_path / f"{other}-aa" / "00000001.ts")
    assert held_by_others(tmp_path) == (0, 0)


def test_a_recording_goes_on_when_its_channel_moves_to_a_window(tmp_path):
    """Over the one connection there is, which the window reads too; one that
    cannot go on without the player ends as before."""
    pytest.importorskip("PyQt6.QtWidgets")
    from dopeiptv.core.recording import RecordingManager
    from dopeiptv.media.dvr_player import DvrPlayerMixin
    from dopeiptv.ui.mw_recording import _RecordingMixin
    from dopeiptv.ui.window_takeover import TakeOver
    opened = []

    class Counted(Ingest):
        def __init__(self, url, store):
            super().__init__(url, store)
            opened.append(self)
            for _ in range(6):
                store.append(PKT * 4)

    class Rec:
        may_keep = staticmethod(RecordingManager.may_keep)
        keep_inplayer = RecordingManager.keep_inplayer
        keep_in_background = RecordingManager.keep_in_background
        jobs_changed = SimpleNamespace(emit=lambda: None)

        def finish_all_inplayer(self, _reason=""):
            for j in self.jobs:
                if j["inplayer"] and j["status"] == "recording":
                    j["status"] = "done"
                    if j["recorder"] is not None:
                        j["recorder"].stop()

    class Player(DvrPlayerMixin):
        _dvr_open_wall = _dvr_open_seq = None
        current_url, video = "http://tv.invalid/1.ts", SimpleNamespace(mpv=None)
        speed = staticmethod(lambda: 1.0)
        position_or_start = staticmethod(lambda: 0.0)

        def dvr_place(self):
            return None

    class Window(_RecordingMixin):
        _playing_catchup, _last_playback = False, {}

        def _show_toast(self, text, *_a):
            said.append(text)

    said, sent = [], []
    pool = _pool(tmp_path)
    pool._factory = Counted
    p = Player()
    p._dvr_pool, p._dvr = pool, pool.open("http://tv.invalid/1.ts", "live:1")
    session = p._dvr
    w = Window()
    w.player, w.rec = p, Rec()
    p.stop_btn = SimpleNamespace(click=lambda: (w._rec_let_go(), p._end_dvr(stopped=True)))
    recorder = session.record(tmp_path / "news.ts")
    job = {"id": "a", "title": "News", "inplayer": True, "status": "recording", "stop": None, "recorder": recorder}
    other = {"id": "b", "title": "Old way", "inplayer": True, "status": "recording", "stop": None, "recorder": None}
    w.rec.jobs = [job, other]
    move = SimpleNamespace(_w=w, _kind="live", _key="1", _url=p.current_url, _session=None, _who="",
                           _proc=SimpleNamespace(pid=os.getpid()), _gone=SimpleNamespace(set=lambda: None),
                           _tracks=lambda _m: {}, _send=lambda go, _until: sent.append(go))
    move._buffer = lambda go: TakeOver._buffer(move, go)
    try:
        TakeOver._let_go(move)
        assert job["status"] == "recording" and job["background"] and not job["inplayer"]
        assert recorder.alive and not recorder.stopping and session.recording
        assert other["status"] == "done" and len(said) == 1 and "News" in said[0]
        # The window reads the app's buffer: nobody asks the provider again.
        assert sent[0]["feed"].startswith("http://127.0.0.1:")
        assert session.streaming and len(opened) == 1 and opened[0].alive
        # And on when the window closes; let go once the recording is done too.
        pool.let_go(session, move._who)
        assert session.streaming and recorder.alive
        recorder.stop(5.0)
        assert not session.streaming and len(opened) == 1
    finally:
        pool.close_all(wait=3.0)


# -- where it got to --------------------------------------------------------------------

@pytest.fixture
def app(tmp_path, monkeypatch):
    """The app's side, with only what the notes are kept by."""
    from dopeiptv.core import profiles
    from dopeiptv.ui import mw_own_window
    monkeypatch.setattr(window_notes, "folder", lambda: tmp_path / "windows")
    monkeypatch.setattr(profiles, "active_id", lambda: "me")

    class App(mw_own_window._OwnWindowMixin):
        _AUTO_WATCHED_PCT = 90
        _TRACK_PREFS_MAX = 10

        def __init__(self):
            self.settings = self._resume_settings = Settings()
            self.resume = ResumeStore(self.settings, None)
            self.series_ctx, self.watched, self.listed, self.source = None, [], [], "src"
            self.prefs = {}
            self.client = SimpleNamespace(episode_url=lambda i, ext: f"http://h.invalid/{i}.{ext}")
            self._dl_address_now = lambda kind, ep: self.client.episode_url(ep.get("id"), ep.get("container_extension"))
            self.history = SimpleNamespace(add=lambda *a, **k: self.listed.append(a[3]))

        def _conn_source(self):
            return self.source

        def _server_resume_store(self, _profile, _source):
            return self.resume

        def _track_prefs(self):
            return self.prefs

        def _history_extra(self, *_a):
            return None

        def _mark_movie_watched(self, item, push_to_trakt):
            self.watched.append(item["stream_id"])

        def _mark_episode_watched(self, item, push_to_trakt):
            self.watched.append((self.series_ctx["series_id"], item["id"]))

        def waits(self, pid, kind="movie", key="7", ctx=None, **more):
            item = {"id": key, "stream_id": key, "name": "A Film"}
            ident = self._ow_wait_for_all([{**self._ow_about(kind, key, item, ctx, "src", ["vod:7"]), **more}])[0]
            self._ow_started({"note": ident}, pid)
            return ident
    yield App()
    privacy.set_private(False)


def _write(tmp_path, pid, ident, ts, **what):
    folder = tmp_path / "windows"
    folder.mkdir(exist_ok=True)
    (folder / f"{pid}-{ident}.json").write_text(json.dumps({**what, "ts": ts}))


def test_a_note_says_nothing_of_what_plays_and_is_the_persons_alone(tmp_path, monkeypatch):
    monkeypatch.setattr(window_notes, "folder", lambda: tmp_path / "windows")
    ident = "0123456789abcdef"
    assert window_notes.write(ident, pos=120.0, dur=600.0)
    [path] = (tmp_path / "windows").iterdir()
    if sys.platform != "win32":
        assert path.stat().st_mode & 0o077 == 0 and path.parent.stat().st_mode & 0o077 == 0
    assert window_notes.read()[ident][0] == os.getpid()
    assert set(json.loads(path.read_text())) == {"pos", "dur", "ts"}


def test_where_a_window_is_is_kept_while_it_plays_and_after(app, tmp_path, other):
    ident = app.waits(other)
    ts = 2_000_000_000
    _write(tmp_path, other, ident, ts, pos=300.0, dur=1000.0, far=30.0, tracks={"aid": 2, "sid": "no", "x": 1})
    app._ow_collect()
    assert app.resume.saved_position("7", "movie") == 300
    assert app.prefs["vod:7"] == {"aid": 2, "sid": "no"}
    assert window_notes.read(), "the window's own while it plays"
    _write(tmp_path, other, ident, ts + 5, pos=400.0, dur=1000.0, far=40.0)
    app._ow_collect()
    assert app.resume.saved_position("7", "movie") == 400 and app.watched == []


def test_a_dead_windows_last_note_counts_and_goes(app, tmp_path, gone):
    ident = app.waits(gone)
    _write(tmp_path, gone, ident, 2_000_000_000, pos=300.0, dur=1000.0, far=95.0)
    app._ow_collect()
    assert app.resume.saved_position("7", "movie") == 300 and app.watched == ["7"]
    assert not window_notes.read() and not window_notes.Waiting(app.settings).all()


def test_what_was_watched_later_in_the_app_stands(app, tmp_path, gone):
    app.resume.record("vod", "7", 500.0, 1000.0)
    ident = app.waits(gone)
    _write(tmp_path, gone, ident, 1_000_000, pos=300.0, dur=1000.0, far=30.0)
    app._ow_collect()
    assert app.resume.saved_position("7", "movie") == 500


def test_a_media_servers_title_is_told_where_it_stopped(app, tmp_path, gone, other):
    told = []
    app._ms_client = lambda: SimpleNamespace(
        report_target=lambda key, kind, *_a: {"id": key, "kind": kind}, report=lambda *a: told.append(a))
    for pid in (other, gone):
        _write(tmp_path, pid, app.waits(pid), 2_000_000_000, pos=300.0, dur=1000.0, far=30.0)
    app._ow_collect()
    assert told == [("stop", {"id": "7", "kind": "movie"}, 300.0, 1000.0)], "once, as it ends"


def test_a_watched_mark_waits_for_its_source(app, tmp_path, gone):
    ident = app.waits(gone, "episode", "11", {"series_id": 5, "name": "S"}, listed=True)
    _write(tmp_path, gone, ident, 2_000_000_000, pos=1000.0, dur=1000.0, far=100.0)
    app.source = "another"
    app._ow_collect()
    assert app.watched == [] and window_notes.read()
    app.source = "src"
    app._ow_collect()
    assert app.watched == [(5, "11")] and app.series_ctx is None and not window_notes.read()


def test_an_episode_stepped_to_in_the_window_is_in_history_once(app, tmp_path, other):
    ident = app.waits(other, "episode", "12", {"series_id": 5}, listed=True)
    for n in range(3):
        _write(tmp_path, other, ident, 2_000_000_000 + n, pos=100.0 + n, dur=1000.0, far=10.0)
        app._ow_collect()
    assert app.listed == ["12"]


def test_nothing_is_taken_in_while_viewing_is_private_and_strays_go(app, tmp_path, gone):
    ident = app.waits(gone)
    _write(tmp_path, gone, ident, 2_000_000_000, pos=300.0, dur=1000.0, far=30.0)
    _write(tmp_path, gone, "f" * 16, 2_000_000_000, pos=1.0, dur=2.0)
    privacy.set_private(True)
    app._ow_collect()
    assert app.resume.saved_position("7", "movie") == 0 and len(window_notes.read()) == 2
    privacy.set_private(False)
    app._ow_collect()
    assert app.resume.saved_position("7", "movie") == 300 and not window_notes.read()


def test_channels_stepped_to_reach_history_though_the_list_comes_late(monkeypatch):
    from dopeiptv.ui import mw_commands, mw_own_window_list as mod
    later, added, answers = [], [], [None, [], [{"id": "3", "name": "Two"}, {"id": "4", "name": "Three"}]]
    monkeypatch.setattr(mod, "run_async", lambda _pool, job, done, _failed: done(job()))
    monkeypatch.setattr(mod, "QTimer", SimpleNamespace(singleShot=lambda _ms, again: later.append(again)))
    monkeypatch.setattr(mw_commands, "_rows_job", lambda _win, _client: lambda: answers.pop(0))

    class App(mod._OwnWindowListMixin):
        client, pool, source = object(), None, "one"
        history = SimpleNamespace(add=lambda *a, **_k: added.append(a[1]))

        def _conn_source(self):
            return self.source

        def _item_key(self, r):
            return r["id"]

        def _ow_channel_url(self, r):
            return r["id"]

        def _history_extra(self, *_a):
            return {}
    app, what = App(), {"keys": ["1", "3", "4"]}
    app._ow_zapped(what, {"been": [1, 2]})
    while later:
        later.pop()()
    assert added == ["Two", "Three"]
    # Told once each, and never into another source's History.
    app._ow_zapped(what, {"been": [1, 2]})
    answers.append(None)
    app._ow_zapped(what, {"been": [1, 2, 0]})
    app.source = "two"
    later.pop()()
    assert added == ["Two", "Three"] and not later
