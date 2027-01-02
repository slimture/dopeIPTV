"""The rolling store of the app-kept rewind buffer: segments on TS packet
boundaries, runs, retention by time, bytes and disk, and readers that follow
it live and are never pulled out from under."""
from __future__ import annotations

import threading

import pytest

from dopeiptv.core.dvr_store import TS_PACKET, SegmentStore, sweep_abandoned


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def store(tmp_path, keep=60.0, max_bytes=10**9, **kw):
    clock = Clock()
    s = SegmentStore(tmp_path / "s", keep, max_bytes, clock=clock,
                     min_free=0, **kw)
    return s, clock


def test_segments_roll_on_time_and_on_a_packet_boundary(tmp_path):
    s, clock = store(tmp_path)
    s.append(b"x" * 1000)
    clock.t += 2.5
    s.append(b"y" * 1000)
    segs = s._segs
    assert len(segs) == 2
    assert segs[0].size % TS_PACKET == 0 and segs[0].size == 1128
    assert segs[0].closed and not segs[1].closed
    assert segs[1].size == 1000 - 128
    assert segs[1].path.read_bytes() == b"y" * 872


def test_old_segments_go_by_time(tmp_path):
    s, clock = store(tmp_path, keep=10.0)
    for _ in range(30):
        s.append(b"z" * 188)
        clock.t += 1.0
    first, last = s.span()
    assert last - first <= 10.0 + 2 * SegmentStore.SEG_SECONDS
    assert len(list(s.root.iterdir())) == len(s._segs)
    assert not s.trimmed


def test_the_byte_cap_wins_and_says_so(tmp_path):
    s, clock = store(tmp_path, keep=3600.0, max_bytes=188 * 40)
    for _ in range(60):
        s.append(b"z" * 188 * 4)
        clock.t += 1.0
    assert sum(x.size for x in s._segs) <= 188 * 40 + 188 * 8
    assert s.trimmed


def test_a_segment_being_read_is_deleted_only_when_let_go(tmp_path):
    s, clock = store(tmp_path, keep=4.0)
    s.append(b"a" * 188)
    first = s._segs[0]
    reader = s.read_from(first.seq)
    assert next(reader) == b"a" * 188          # pinned now
    for _ in range(10):
        clock.t += 1.0
        s.append(b"b" * 188)
    assert first.seq not in s._by_seq          # forgotten
    assert first.path.exists()                 # but not pulled away
    reader.close()
    assert not first.path.exists()


def test_a_reader_follows_live_and_stops_where_its_run_ends(tmp_path):
    s, clock = store(tmp_path)
    s.append(b"1" * 188)
    got: list[bytes] = []
    done = threading.Event()

    def read():
        for chunk in s.read_from(s._segs[0].seq, wait=0.05):
            got.append(chunk)
        done.set()

    threading.Thread(target=read, daemon=True).start()
    clock.t += 2.5
    s.append(b"2" * 188)                       # next segment, same run
    s.new_run()                                # a reconnect
    s.append(b"3" * 188)                       # the next run: not read
    assert done.wait(5)
    assert b"".join(got) == b"1" * 188 + b"2" * 188
    assert [r[0] for r in s.runs()] == [0, 1]


def test_a_time_in_a_gap_starts_at_the_next_run(tmp_path):
    s, clock = store(tmp_path)
    s.append(b"a" * 188)
    clock.t += 1.0
    s.append(b"a" * 188)
    s.new_run()
    clock.t += 30.0
    s.append(b"b" * 188)
    gap_start = s._segs[0].t1 + 10
    assert s.segment_at(gap_start).run == 1
    assert s.segment_at(1000.5).run == 0
    assert s.segment_after(1001.0).run == 1


def test_closing_ends_every_reader(tmp_path):
    s, _clock = store(tmp_path)
    s.append(b"a" * 188)
    done = threading.Event()

    def read():
        for _ in s.read_from(0, wait=0.05):
            pass
        done.set()

    threading.Thread(target=read, daemon=True).start()
    s.wipe()
    assert done.wait(5)
    assert not s.root.exists()


def test_wiping_waits_for_a_reader_where_an_open_file_cannot_go(tmp_path, monkeypatch):
    """Windows refuses to delete a file that is open: the segment a reader
    still had open stayed behind with its folder. As Windows has it here -
    every open file counted, and an rmtree that leaves those."""
    import builtins
    import os

    from dopeiptv.core import dvr_store
    held: list[str] = []
    real_open = builtins.open

    class Held:
        def __init__(self, path, mode="r"):
            self.f, self.p = real_open(path, mode), os.path.abspath(path)
            held.append(self.p)

        def __getattr__(self, name):
            return getattr(self.f, name)

        def close(self):
            if self.p in held:
                held.remove(self.p)
            self.f.close()

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.close()

    def windows_rmtree(path, ignore_errors=False):
        if not os.path.isdir(path):
            return
        for name in os.listdir(path):
            p = os.path.abspath(os.path.join(path, name))
            if p not in held:
                os.unlink(p)
        if not os.listdir(path):
            os.rmdir(path)
    monkeypatch.setattr(dvr_store, "open", Held, raising=False)
    monkeypatch.setattr(dvr_store, "open_private", Held)        # the writer's
    monkeypatch.setattr(dvr_store.shutil, "rmtree", windows_rmtree)
    s, _clock = store(tmp_path)
    s.append(b"a" * 188)
    reading, done = threading.Event(), threading.Event()

    def read():
        for _ in s.read_from(0, wait=0.05):
            reading.set()
        done.set()
    threading.Thread(target=read, daemon=True).start()
    assert reading.wait(5) and len(held) == 2           # the writer's and the reader's
    s.wipe()
    assert done.wait(5) and held == []
    assert not s.root.exists()


def test_low_disk_plays_on_with_little_kept(tmp_path, monkeypatch):
    """Under a gigabyte free nothing at all was written: the channel froze, or
    never began. It plays on what playing takes, and no rewind."""
    import shutil
    from types import SimpleNamespace
    free = [500 << 20]
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: SimpleNamespace(free=free[0]))
    clock = Clock()
    s = SegmentStore(tmp_path / "s", 3600.0, 10**9, clock=clock)
    for _ in range(60):
        s.append(b"z" * 188)
        clock.t += 2.5
    assert s.newest().path.read_bytes() == b"z" * 188
    span = s.span()
    assert span and 20 <= span[1] - span[0] <= s.LOW_SECONDS + 3
    free[0] = 5 << 30                   # room again: it is kept as ever
    for _ in range(40):
        s.append(b"z" * 188)
        clock.t += 2.5
    span = s.span()
    assert span[1] - span[0] > 90


def test_a_full_disk_is_written_no_further_and_the_channel_plays_without(tmp_path, monkeypatch):
    import shutil
    from types import SimpleNamespace

    from dopeiptv.core.dvr_pool import DvrPool
    from dopeiptv.core.dvr_store import LowDisk
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: SimpleNamespace(free=20 << 20))
    s = SegmentStore(tmp_path / "s", 3600.0, 10**9)
    with pytest.raises(LowDisk):
        s.append(b"z" * 188)
    asked = []
    pool = DvrPool(tmp_path / "p", 600, 10**9, ingest_factory=lambda *a, **k: asked.append(a))
    try:
        with pytest.raises(LowDisk):        # the player then plays the address itself
            pool.open("http://h.test/1.ts", "live:1")
        assert not asked                    # and no connection was opened for a try
    finally:
        pool.close_all()


def test_abandoned_session_folders_are_swept(tmp_path):
    import os
    import time
    old, new = tmp_path / "4230001-old", tmp_path / "222-new"
    old.mkdir()
    new.mkdir()
    t = time.time() - 3600
    os.utime(old, (t, t))
    frozen = SegmentStore(tmp_path / f"{os.getpid()}-frozen", 3600, 10**9, min_free=0)
    frozen.append(b"first")
    frozen.new_run()
    os.utime(frozen.root, (t, t))
    assert sweep_abandoned(tmp_path) == 1
    frozen.append(b"resumed")
    assert frozen.newest().path.read_bytes() == b"resumed"
    frozen.close()
    assert not old.exists() and new.exists()


def test_live_waits_for_the_run_that_is_coming_not_the_one_before(tmp_path):
    """A channel come back to, or a reconnect: the end of the run before
    is history - joining live must wait for the new run's first bytes."""
    import threading
    from dopeiptv.core.dvr_store import SegmentStore
    st = SegmentStore(tmp_path / "s", 600, 10**9, min_free=0)
    st.append(b"\x47" + b"x" * 187)
    assert st.wait_for_data(0.1)
    st.new_run()
    assert not st.wait_for_data(0.2), "the old run's bytes are not live"
    threading.Timer(0.2, lambda: st.append(b"\x47" + b"y" * 187)).start()
    assert st.wait_for_data(3.0)
    assert st.live_segment(4.0).run == 1


def test_after_a_run_playback_goes_on_from_the_next_run_not_the_same(tmp_path):
    # A run of one short segment: "the first segment beginning after where
    # playback is, less half a second" was that very segment, and playback
    # opened it again and again ("on from segment 37" over and over).
    t = [1000.0]
    s = SegmentStore(tmp_path / "s", 600, 10**9, min_free=0, clock=lambda: t[0])
    s.append(b"\x47" + b"a" * 187)
    first = s.newest()
    s.new_run()
    t[0] += 0.3
    s.append(b"\x47" + b"b" * 187)
    short = s.newest()
    t[0] += 0.2
    s.new_run()
    assert s.next_run_after(short.t0 + 0.1, short.seq) is None   # none yet
    t[0] += 5
    s.append(b"\x47" + b"c" * 187)
    nxt = s.newest()
    assert s.next_run_after(short.t0 + 0.1, short.seq) is nxt
    # Without the segment's number, by time alone, the same answer.
    assert s.next_run_after(short.t0 + 0.1) is nxt
    assert s.next_run_after(first.t0, first.seq) is short


def test_what_was_watched_is_this_user_s_alone(tmp_path):
    """The buffer holds the channel watched: its folder 0700 - narrowed
    when it was there before - and every segment 0600, whatever the
    umask."""
    import os
    import stat

    import pytest
    if os.name != "posix":
        pytest.skip("modes are POSIX")
    (tmp_path / "s").mkdir(mode=0o755)
    os.chmod(tmp_path / "s", 0o755)
    old = os.umask(0o022)
    try:
        s, clock = store(tmp_path)
        s.append(b"x" * 1000)
        clock.t += 2.5
        s.append(b"y" * 1000)
    finally:
        os.umask(old)
    assert stat.S_IMODE(os.stat(tmp_path / "s").st_mode) == 0o700
    assert [stat.S_IMODE(os.stat(g.path).st_mode) for g in s._segs] == [0o600, 0o600]
    assert s._segs[1].path.read_bytes() == b"y" * 872
    s.close()


# -- the computer's clock set back or forward --------------------------------

def _two_clocks(tmp_path, keep, max_bytes, **kw):
    wall, age = Clock(), Clock()
    age.t = 5.0

    def on(seconds):
        wall.t += seconds
        age.t += seconds
    return SegmentStore(tmp_path / "s", keep, max_bytes, clock=wall, age=age, min_free=0, **kw), wall, on


def test_the_segments_of_an_ordinary_channel_begin_where_they_always_have(tmp_path):
    """Two seconds or more since its first byte, on the next packet: each
    size and time worked out here on its own, for uneven pieces."""
    import random
    rnd = random.Random(7)
    s, _wall, on = _two_clocks(tmp_path, 10**6, 10**12)
    want: list[list[float]] = []
    total, began = 0, 0.0
    for _ in range(3000):
        n = rnd.choice((188, 1000, 1316, 4096, 65536))
        now = s._clock()
        if not want:
            want.append([now, 0])
            began = now
        elif now - began >= 2.0:
            cut = -total % TS_PACKET
            want[-1][1] += cut
            total += cut
            n -= cut
            s.append(b"x" * cut)
            want.append([now, 0])
            began = now
        s.append(b"x" * n)
        want[-1][1] += n
        total += n
        on(rnd.choice((0.0, 0.01, 0.04, 0.3, 1.9, 2.0)))
    assert [[x.t0, x.size] for x in s._segs] == want and len(want) > 500


def test_a_clock_set_back_does_not_end_the_segments(tmp_path, monkeypatch):
    """Nothing was rolled until the clock had caught up: one file grew for
    an hour, past the buffer's size and with no look at the disk."""
    looks: list = []
    s, wall, on = _two_clocks(tmp_path, 60.0, 188 * 1000)
    monkeypatch.setattr(s, "_check_disk", lambda: looks.append(1))
    for _ in range(20):
        s.append(b"z" * 188 * 4)
        on(1.0)
    wall.t -= 3600
    before = len(looks)
    for _ in range(30):
        s.append(b"z" * 188 * 4)
        on(1.0)
    assert len(looks) - before == 15 and all(x.size <= 188 * 8 for x in s._segs)
    assert s.total_bytes() == 50 * 188 * 4, "and the history before it is there"
    for _ in range(60):                 # by time
        s.append(b"z" * 188 * 4)
        on(1.0)
    assert 60 <= s.total_bytes() / (188 * 4) <= 64 and not s.trimmed
    for _ in range(40):                 # by size
        s.append(b"z" * 188 * 40)
        on(1.0)
    assert s.total_bytes() <= 188 * 1000 + 188 * 80


def test_a_clock_set_forward_throws_no_history_away(tmp_path):
    s, wall, on = _two_clocks(tmp_path, 60.0, 10**9)
    for _ in range(40):
        s.append(b"z" * 188)
        on(1.0)
    wall.t += 3600
    s.append(b"z" * 188)
    s.expire()
    assert s.total_bytes() == 41 * 188
    on(59.0)
    s.expire()
    assert 0 < s.total_bytes() <= 4 * 188
    on(10.0)
    s.expire()
    assert s.total_bytes() == 0


def test_a_low_disk_keeps_its_half_minute_over_a_clock_set_either_way(tmp_path):
    s, wall, on = _two_clocks(tmp_path, 600.0, 10**9)
    s._check_disk = lambda: setattr(s, "_low_disk", True)
    for step in (0, -3600, 7200):
        wall.t += step
        for _ in range(60):
            s.append(b"z" * 188)
            on(1.0)
        assert 30 <= s.total_bytes() / 188 <= 34


def test_history_taken_in_is_as_old_as_it_was(tmp_path):
    a, wall, on = _two_clocks(tmp_path / "a", 60.0, 10**9)
    for _ in range(40):
        a.append(b"z" * 188)
        on(1.0)
    kept = a.hand_out(tmp_path / "b" / "s", 0.0)
    (tmp_path / "b").mkdir(exist_ok=True)
    age = Clock()
    age.t = 1.0                         # another process's clock
    b = SegmentStore(kept.root, 60.0, 10**9, clock=wall, age=age, min_free=0)
    b.take_in(kept.segments)
    b.expire()
    assert len(b._segs) == len(kept.segments) == 19
    age.t += 41.0
    b.expire()
    assert 9 <= len(b._segs) <= 11


def test_no_segment_is_larger_than_its_bound_and_it_ends_on_a_packet(tmp_path, monkeypatch):
    monkeypatch.setattr(SegmentStore, "SEG_BYTES", 10_000)
    s, _clock = store(tmp_path)
    for _ in range(50):
        s.append(b"z" * 1000)
    assert len(s._segs) == 5 and s.total_bytes() == 50_000
    assert all(x.size % TS_PACKET == 0 and x.size < 10_000 + 1000 + TS_PACKET for x in s._segs[:-1])


def test_the_age_clock_goes_forward_here():
    from dopeiptv.core import dvr_store
    a = dvr_store._elapsed()
    assert dvr_store._elapsed() >= a > 0
