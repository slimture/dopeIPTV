"""Replay must never record the live programme or use an account twice."""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

pytest.importorskip("PyQt6.QtWidgets")

from dopeiptv.core import rec_target  # noqa: E402
from dopeiptv.core.recording import RecordingManager  # noqa: E402
from dopeiptv.services.server_recorder import ServerRecorder  # noqa: E402
from tests.test_recording_due import A7, _setup, app  # noqa: E402, F401

pytestmark = pytest.mark.usefixtures("app")


def _source(pid="a"):
    return {"id": pid, "kind": "xtream", "server": "http://a.example.com", "username": "u",
            "password": "p", "options": {"rec_more": "true"}}


def _replay(win=None):
    if win:
        win.playlist_store.items["a"] = _source()
    pl = win.playlist_store.get("a") if win else _source()
    now = time.time()
    end = int(now // 60) * 60 - 600
    return {"id": "test", "title": "Replay", "source": "a", "source_kind": "xtream",
            "auto_target": rec_target.stamp(pl), "stream_key": "7", "status": "scheduled", "url": "",
            "start": now - 1, "stop": now + 719, "prog_start": end - 600, "prog_stop": end,
            "url_later": {"source": "a", "archive": {"start": end - 600, "stop": end, "depth": 1440}}}


@pytest.mark.parametrize("source", ["a", "b"])  # same account, second label
@pytest.mark.parametrize("limit", [None, 1, 3])
def test_replay_waits_for_the_player_even_when_more_are_allowed(tmp_path, source, limit):
    w, rec, spawned = _setup(tmp_path)
    w.client.max_connections = limit
    w.playlist_store.active_id = source
    w.plays(A7, 7)
    j = _replay(w)
    rec.jobs.append(j)
    assert w._rec_may_open(j) == RecordingManager.HOLD
    assert not w.player.recorded and not spawned
    assert "_wins_at" not in j
    w.player.current_url = None
    assert w._rec_may_open(j) == RecordingManager.OPEN


def test_replay_waits_for_pending_alias_and_remote_recordings(tmp_path):
    w, rec, _ = _setup(tmp_path)
    w.client.max_connections = 3
    w.playlist_store.items["b"] = {
        "id": "b", "kind": "m3u", "server": "https://A.example.com:8443/get.php?username=U"}
    j = _replay(w)
    busy = {"id": "else", "source": "b", "status": "scheduled", "_asking": 0.0}
    rec.jobs.extend([j, busy])
    assert w._rec_may_open(j) == RecordingManager.HOLD
    busy.update(status="recording", _elsewhere={"who": "server", "own": True})
    assert w._rec_may_open(j) == RecordingManager.HOLD
    busy["source"] = "c"           # different login on the same host
    assert w._rec_may_open(j) == RecordingManager.OPEN


def test_replay_never_uses_the_servers_live_buffer(tmp_path):
    w, rec, _ = _setup(tmp_path)
    j = _replay(w)
    rec.jobs.append(j)
    w._rec_ride_server = lambda _j: pytest.fail("tried to record a live broadcast")
    assert w._rec_may_open(j) == RecordingManager.OPEN


class _Server:
    _may_open = ServerRecorder._may_open
    _open_shared = ServerRecorder._open_shared
    _stream_of = staticmethod(ServerRecorder._stream_of)
    _held_alone = ServerRecorder._held_alone
    connections = ServerRecorder.connections

    def __init__(self, j):
        self.rec = SimpleNamespace(jobs=[j])
        self.server = SimpleNamespace(
            host=SimpleNamespace(sources=self._sources),
            account_sources=lambda _pid: {"a", "b"}, limit=lambda _pid: 3, known_limit=lambda _pid: 3,
            restream=SimpleNamespace(make_room=lambda *_args, **_kw: None, account_in_use=lambda _pid: 0))

        self.server.restream.recording_turn = lambda ids: (
            ids == {"a", "b"} and not self.server.restream.account_in_use("a"))

    def _window_runs(self):
        return False

    def _source(self, pid):
        return _source(pid)

    def _sources(self):
        return [_source("a"), _source("b")]

    def _pool(self):
        return None

    def _box_busy(self, *_):
        return False

    def _ride(self, *_):
        pytest.fail("tried to use a live session for an archive recording")


def test_headless_replay_counts_aliases_and_other_devices():
    j = _replay()
    s = _Server(j)
    s.rec.jobs.append({"id": "b", "status": "scheduled", "source": "b", "_asking": 0.0})
    assert s._may_open(j) == RecordingManager.HOLD
    assert not j.get("_opening")
    s.rec.jobs.pop()
    s.server.restream.account_in_use = lambda _pid: 1
    assert s._may_open(j) == RecordingManager.HOLD
    s.server.restream.account_in_use = lambda _pid: 0
    assert s._may_open(j) == RecordingManager.OPEN


def test_headless_replay_never_publishes_an_archive_as_live():
    j = _replay()
    j["url"] = "https://cdn.example.com/archive/7.ts"
    assert _Server(j)._open_shared(j) is None


def test_headless_replay_stays_held_if_a_window_opens_during_resolution():
    j = _replay()
    s = _Server(j)
    assert s._may_open(j) == RecordingManager.OPEN
    s._window_runs = lambda: True
    assert s._may_open(j) == RecordingManager.HOLD
    assert not j.get("_opening")


def test_a_moved_job_counts_for_later_requests_on_another_port(tmp_path):
    w, rec, _ = _setup(tmp_path)
    j = _replay(w)
    w.playlist_store.items["b"].update(server="https://a.example.com:8443", username="U")
    rec.jobs.append(j)
    assert w._conn_account("b") != w._conn_account("a")
    server = _Server(j)
    server.server.account_sources = lambda pid: {pid}
    server.server.host.sources = w.playlist_store.playlists
    j.update(_opening=True)
    assert server.connections("b")[0] == 1
    j.pop("_opening")
    j.update(status="recording", proc=object(), url="https://a.example.com/archive/7.ts")
    assert server.connections("b")[0] == 1
    assert w._conn_own(w._conn_uses(), "b") == 1
    assert server.connections("c")[0] == w._conn_own(w._conn_uses(), "c") == 0
    j.update(status="done")
    assert server.connections("b")[0] == 0
    assert w._conn_account("b") != w._conn_account("a")


def test_direct_external_player_and_moved_booking_never_overlap(tmp_path):
    from dopeiptv.ui.mw_home_watch import _HomeWatchMixin
    from tests.test_recording_due import Window

    _, rec, _ = _setup(tmp_path)

    class Client(Window, _HomeWatchMixin):
        def _hsw_viewer_direct(self, source):
            return False

        def _hs_paired(self):
            return None

        def _hsw_say(self, message, *_):
            self.warning = message

    w = Client(rec)
    rec.may_open = w._rec_may_open
    j = _replay(w)
    rec.jobs.append(j)
    w.playlist_store.active_id = "b"
    args = (A7, "TV", "live", 7)
    assert w._hsw_external(*args)
    assert w._rec_may_open(j) == RecordingManager.HOLD
    w._external_launched(None)
    assert w._rec_may_open(j) == RecordingManager.OPEN
    assert w._hsw_external(*args)
    proc = SimpleNamespace(poll=lambda: None)
    w._external_launched(proc)
    w.playlist_store.active_id = "c"
    assert w._rec_may_open(j) == RecordingManager.HOLD
    proc.poll = lambda: 0
    assert w._rec_may_open(j) == RecordingManager.OPEN
    j.update(status="recording", url=A7)
    assert w._hsw_external(*args)  # another login
    w._external_launched(None)
    w.playlist_store.active_id = "b"
    assert not w._hsw_external(*args) and w.warning
    assert w._hsw_external("/tmp/film.mp4", "Film", "local", 1)
    w._external_launched(SimpleNamespace(poll=lambda: None))
    j.update(status="scheduled", url="")
    assert w._rec_may_open(j) == RecordingManager.OPEN
