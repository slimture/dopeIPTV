"""Step two and three of the app-kept rewind buffer: the history of a
channel left stays (frozen, without a connection) and is there again when
it is watched again, after a gap; one space budget, the channels left
longest ago giving way first; a recording reads the buffer - from the
past on, across a gap, through a channel change - and keeps the channel
it records streaming until it ends."""
from __future__ import annotations

import time
from pathlib import Path

import pytest

from dopeiptv.core.dvr_ingest import wait_until
from dopeiptv.core.dvr_pool import DvrPool

PKT = b"\x47" + b"x" * 187


class FakeIngest:
    """A provider connection that only says whether it is open; the test
    writes the bytes itself."""
    instances: list["FakeIngest"] = []

    def __init__(self, url: str, store) -> None:
        self.url, self.store = url, store
        self.state = "streaming"
        self.connections = 1
        self.started = self.stopped = False
        FakeIngest.instances.append(self)

    def start(self) -> None:
        self.started = True

    def stop(self, wait: float = 0.0) -> None:
        self.stopped = True
        self.state = "stopped"

    @property
    def alive(self) -> bool:
        return self.started and not self.stopped


def _pool(tmp_path: Path, max_bytes: int = 10**9, keep: float = 600.0):
    FakeIngest.instances.clear()
    return DvrPool(tmp_path, keep, max_bytes, ingest_factory=FakeIngest,
                   min_free=0)


def _feed(session, n: int) -> None:
    """n packets, a segment each: the store's clock moves on 3 s a call."""
    st = session.store
    if not getattr(st, "_test_clock", False):
        now = [time.time()]

        def clock() -> float:
            now[0] += 3.0
            return now[0]
        st._clock, st._test_clock = clock, True
    for _ in range(n):
        st.append(PKT)


def _open_connections() -> int:
    return sum(1 for i in FakeIngest.instances if i.alive)


def test_stop_releases_the_active_history_and_connection(tmp_path):
    pool = _pool(tmp_path)
    try:
        a = pool.open("http://p.invalid/a.ts")
        _feed(a, 5)
        pool.release(a, stopped=True)
        assert pool.active is None and a.closed and a not in pool.sessions
        assert wait_until(lambda: _open_connections() == 0, 3)
    finally:
        pool.close_all()


def test_a_channel_left_keeps_its_history_and_lets_go_of_its_connection(
        tmp_path):
    pool = _pool(tmp_path)
    try:
        a = pool.open("http://p.invalid/a.ts")
        _feed(a, 5)
        pool.release(a)
        assert a.frozen and a.span() is not None
        assert _open_connections() == 0, "a frozen channel holds no connection"
        b = pool.open("http://p.invalid/b.ts")
        assert _open_connections() == 1
        pool.release(b)
        again = pool.open("http://p.invalid/a.ts")
        assert again is a and not a.frozen, "watched again: the same history"
        assert wait_until(lambda: a._freezing is None or not a._freezing.is_alive(), 3)
        _feed(a, 3)
        runs = a.runs()
        assert len(runs) == 2, "what follows a return is a run of its own"
        assert runs[0][2] <= runs[1][1]
        assert _open_connections() == 1
    finally:
        pool.close_all()


def test_space_goes_from_the_channels_left_longest_ago_first(tmp_path):
    pool = _pool(tmp_path, max_bytes=30 * len(PKT))
    try:
        sessions = []
        for name in ("a", "b", "c"):
            s = pool.open(f"http://p.invalid/{name}.ts")
            _feed(s, 12)
            pool.release(s)
            sessions.append(s)
            time.sleep(0.01)
        a, b, c = sessions
        pool.enforce()
        assert pool.total_bytes() <= 30 * len(PKT)
        # The channel left longest ago gives way first, from its oldest.
        assert a.store.total_bytes() == 6 * len(PKT)
        assert b.store.total_bytes() == c.store.total_bytes() == 12 * len(PKT)
        # The channel watched keeps what it holds: the others give way.
        d = pool.open("http://p.invalid/d.ts")
        _feed(d, 25)
        pool.enforce()
        assert d.store.total_bytes() == 25 * len(PKT)
        assert pool.total_bytes() <= 30 * len(PKT)
        assert a.closed and b.closed, "emptied, a channel's history goes"
        assert c.store.total_bytes() == 5 * len(PKT)
    finally:
        pool.close_all()


def test_old_history_and_too_many_channels_go(tmp_path):
    pool = _pool(tmp_path, keep=0.2)
    pool.MAX_FROZEN = 2
    try:
        old = pool.open("http://p.invalid/old.ts")
        _feed(old, 3)
        pool.release(old)
        time.sleep(0.3)
        pool.enforce()
        assert old.closed, "history older than the rewind setting goes"
        pool.keep_seconds = 600
        kept = []
        for name in ("a", "b", "c"):
            s = pool.open(f"http://p.invalid/{name}.ts")
            s.store.keep_seconds = 600
            _feed(s, 2)
            pool.release(s)
            kept.append(s)
            time.sleep(0.01)
        assert kept[0].closed and not kept[1].closed and not kept[2].closed
    finally:
        pool.close_all()


@pytest.mark.parametrize("stopped", [False, True])
def test_a_recording_reads_the_buffer_and_keeps_its_channel_streaming(
        tmp_path, stopped):
    pool = _pool(tmp_path)
    out = tmp_path / "rec.ts"
    try:
        a = pool.open("http://p.invalid/a.ts")
        _feed(a, 4)
        first = a.store.segment_at(a.span()[0])
        rec = a.record(out, from_time=first.t0)     # from the past on
        assert a.recording
        pool.release(a, stopped=stopped)
        assert a.streaming and not a.frozen, "the recording keeps it open"
        assert _open_connections() == 1
        b = pool.open("http://p.invalid/b.ts")
        assert _open_connections() == 2
        _feed(a, 3)
        a.store.new_run()               # a reconnect gap
        _feed(a, 2)
        rec.stop(wait=5.0)
        assert not rec.alive
        assert out.stat().st_size == 9 * len(PKT), "past, live, past the gap"
        assert wait_until(lambda: a.frozen, 3), \
            "the recording over, the channel left lets go of its connection"
        assert _open_connections() == 1
        pool.release(b)
    finally:
        pool.close_all()


def test_a_stopped_recording_writes_what_is_there_and_ends(tmp_path):
    pool = _pool(tmp_path)
    out = tmp_path / "rec.ts"
    try:
        a = pool.open("http://p.invalid/a.ts")
        _feed(a, 2)
        rec = a.record(out)             # from live
        time.sleep(0.1)
        _feed(a, 2)
        rec.stop(wait=5.0)
        assert not rec.alive and out.stat().st_size > 0
        assert not a.recording
        assert not a.frozen, "watched: a recording ending changes nothing"
    finally:
        pool.close_all()


def test_close_all_ends_recordings_and_wipes_the_buffers(tmp_path):
    pool = _pool(tmp_path)
    out = tmp_path / "rec.ts"
    a = pool.open("http://p.invalid/a.ts")
    _feed(a, 3)
    rec = a.record(out, from_time=a.span()[0])
    root = a.store.root
    pool.close_all(wait=5.0)
    assert not rec.alive and out.stat().st_size == 3 * len(PKT)
    assert wait_until(lambda: not root.exists(), 5)
    assert pool.sessions == []


def test_a_cast_reading_the_buffer_keeps_the_channel_streaming(tmp_path):
    """A cast fed from the buffer (providers/cast_feed.py) holds it as a
    recording does: the player leaving it does not freeze it, and it goes
    frozen once the cast lets go."""
    pool = _pool(tmp_path)
    s = pool.open("http://p/live/1.ts", key="live:1")
    _feed(s, 3)
    s.hold("cast")
    pool.release(s)
    assert s.streaming and not s.frozen and s.held
    s.let_go("cast")
    s.let_go("cast")                        # twice changes nothing more
    assert s.frozen and not s.held
    pool.close_all()


def test_a_session_whose_connection_gave_up_is_never_handed_on_so(tmp_path):
    # A recording of the server's holds it still; another reader asks for
    # the channel: its connection opened again, its history kept.
    pool = _pool(tmp_path)
    try:
        s = pool.acquire("http://x/1.ts", "srv:1", "recording")
        _feed(s, 3)
        dead = s.ingest
        dead.state = "failed"
        again = pool.acquire("http://x/1.ts", "srv:1", "server")
        assert again is s, "the same channel - its history kept"
        assert again.ingest is not dead and again.ingest.started
        assert again.state not in ("failed", "stopped") and again.streaming
        assert again.held_by("recording") and again.held_by("server")
        assert len(FakeIngest.instances) == 2
    finally:
        pool.close_all(wait=2.0)


def test_the_channel_on_screen_that_gave_up_stays_and_a_device_gets_its_own(tmp_path):
    # The player adopted the server's channel; its connection gave up and
    # the player gave up too (auto-reconnect off): a device asking again gets
    # a session of its own - never a connection opened under the player,
    # whose dead one stays untouched until it is left.
    pool = _pool(tmp_path)
    try:
        s = pool.acquire("http://x/1.ts", "srv:p1:1", "server")
        _feed(s, 3)
        pool.adopt(s)
        s.ingest.state, s.ingest.stopped = "failed", True
        pool.let_go(s, "server")
        dead = s.ingest
        mine = pool.acquire("http://x/1.ts", "srv:p1:1", "server")
        assert mine is not s and mine.held_by("server") and not s.held_by("server")
        assert pool.active is s and s.state == "failed" and s.ingest is dead
        assert not s.closed and s.span() is not None, "its history as the player left it"
        assert len(FakeIngest.instances) == 2 and _open_connections() == 1
        assert set(pool.sessions) == {s, mine}
        assert pool.acquire("http://x/1.ts", "srv:p1:1", "other") is mine, "the channel's now"
        pool.release(s)                     # the player plays again, or leaves
        assert s.closed and pool.sessions == [mine]
        assert pool.open("http://x/1.ts", "srv:p1:1") is mine, "and the player joins it"
    finally:
        pool.close_all(wait=2.0)


def test_the_channel_on_screen_is_the_channel_s_again_once_the_device_s_session_goes(tmp_path):
    # L2: the device's session got no stream and went: the dead one on
    # screen is back under its key at once - its history kept when the
    # player leaves -, a reader that keeps it (a cast) holding it so too, and
    # a device asking again sets it apart again: one connection always.
    pool = _pool(tmp_path)
    try:
        s = pool.acquire("http://x/1.ts", "srv:p1:1", "server")
        _feed(s, 3)
        pool.adopt(s)
        pool.let_go(s, "server")
        s.ingest.stop()
        s.ingest.state = "failed"
        mine = pool.acquire("http://x/1.ts", "srv:p1:1", "server")
        assert s in pool._apart and pool._sessions["srv:p1:1"] is mine
        pool.let_go(mine, "server")         # no first bytes: the device leaves
        assert mine.closed and not pool._apart and pool._sessions["srv:p1:1"] is s
        assert pool.sessions == [s] and _open_connections() == 0
        again = pool.acquire("http://x/1.ts", "srv:p1:1", "server")
        assert again is not s and s in pool._apart and _open_connections() == 1
        s.hold("cast")
        pool.let_go(again, "server")
        assert pool._sessions["srv:p1:1"] is s and not pool._apart
        pool.release(s)                     # the player zaps away
        assert not s.closed, "the cast holds it"
        pool.let_go(s, "cast")
        assert not s.closed and s.frozen and s.span() is not None, "its history kept"
        assert pool.open("http://x/1.ts", "srv:p1:1") is s
    finally:
        pool.close_all(wait=2.0)


def test_the_channel_set_apart_waits_for_its_readers_and_goes_with_the_pool(tmp_path):
    pool = _pool(tmp_path)
    try:
        s = pool.acquire("http://x/1.ts", "srv:p1:1", "cast")
        pool.adopt(s)
        s.ingest.state = "failed"
        mine = pool.acquire("http://x/1.ts", "srv:p1:1", "server")
        pool.release(s)
        assert not s.closed, "a reader of its own holds it"
        pool.let_go(s, "cast")
        assert s.closed and pool.sessions == [mine]
        t = pool.acquire("http://x/2.ts", "srv:p1:2", "server")
        pool.adopt(t)
        t.ingest.state = "failed"
        pool.acquire("http://x/2.ts", "srv:p1:2", "server")
    finally:
        pool.close_all(wait=2.0)
    assert t.closed, "closed with the pool, though set apart"


def test_a_refusal_is_known_before_anything_is_let_go_for_it(tmp_path):
    pool = _pool(tmp_path)
    try:
        s = pool.acquire("http://x/1.ts", "srv:p1:1", "rec:1")
        assert pool.refusing("srv:p1:1") is None
        s.ingest.refused = "a web page"
        assert pool.refusing("srv:p1:1") == "a web page"
        assert pool.refusing("srv:p1:2") is None
    finally:
        pool.close_all(wait=2.0)


def test_the_channel_on_screen_stays_the_channel_s_when_nothing_takes_its_place(
        tmp_path, monkeypatch):
    # A device asks for the channel on screen whose connection gave up, but
    # its own session cannot be had - private with no memory out of a
    # disk's reach, or a disk that fails: the player's dead one is not set
    # apart for nothing, and its history stays when the player leaves.
    import pytest

    from dopeiptv.core import dvr_pool as dp
    pool = _pool(tmp_path)
    try:
        s = pool.acquire("http://x/1.ts", "srv:p1:1", "server")
        _feed(s, 3)
        pool.adopt(s)
        pool.let_go(s, "server")
        s.ingest.state = "failed"
        with pytest.raises(dp.NoPrivateBuffer):
            pool.acquire("http://x/1.ts", "srv:p1:1", "server", private=True)

        def broken(*_a, **_k):
            raise OSError("the disk")
        monkeypatch.setattr(dp, "DvrSession", broken)
        with pytest.raises(OSError):
            pool.acquire("http://x/1.ts", "srv:p1:1", "server")
        monkeypatch.undo()
        assert pool.sessions == [s] and not pool._apart
        pool.release(s)                     # the player zaps away
        assert not s.closed and s.frozen and s.span() is not None, "its history kept"
        assert pool.open("http://x/1.ts", "srv:p1:1") is s
    finally:
        pool.close_all(wait=2.0)


def test_a_held_session_its_provider_refused_is_not_asked_again(tmp_path):
    # A recording still holds a session whose provider sent a page: the
    # next device is refused as one asked a moment ago is - nothing opened.
    import pytest

    from dopeiptv.core.dvr_ingest import NotAStream
    pool = _pool(tmp_path)
    try:
        s = pool.acquire("http://x/1.ts", "srv:p1:1", "rec:1")
        s.ingest.state = "failed"
        s.ingest.refused = "a web page"
        with pytest.raises(NotAStream, match="a web page"):
            pool.acquire("http://x/1.ts", "srv:p1:1", "server")
        assert len(FakeIngest.instances) == 1 and not s.held_by("server")
        with pytest.raises(NotAStream):
            pool.acquire("http://x/1.ts", "srv:p1:1", "server")
        assert len(FakeIngest.instances) == 1
    finally:
        pool.close_all(wait=2.0)


@pytest.mark.parametrize("held", [False, True])
def test_same_live_id_in_two_sources_never_shares_a_buffer(tmp_path, held):
    pool = _pool(tmp_path)
    try:
        first = pool.open("http://a.invalid/42", "live:42", source="A")
        _feed(first, 4)
        if held:
            first.hold("cast")
        pool.release(first)
        second = pool.open("http://b.invalid/42", "live:42", source="B")
        assert second is not first and second.store.total_bytes() == 0
        assert first.source == "A" and second.source == "B"
        assert second.ingest.url == "http://b.invalid/42"
        assert first.ingest.url == "http://a.invalid/42"
        pool.release(second)
        again = pool.open("http://a.invalid/renewed", "live:42", source="A")
        assert again is first and first.store.total_bytes() > 0
        if not held:
            assert again.ingest.url == "http://a.invalid/renewed"
    finally:
        pool.close_all()
