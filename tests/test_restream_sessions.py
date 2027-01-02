"""The restream's side of watching through the home server (core/restream.py,
docs/design/server-api.md section 9): a session's viewer kept between its
reads, a private viewer's channel private to its end and in memory, a
channel change that never stops the old channel when the new one is
refused, and what a device plays without the server counted but never let
go."""
from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

import pytest

from dopeiptv.core import dvr_pool as dp
from dopeiptv.core import dvr_store
from dopeiptv.core import restream as rs
from dopeiptv.core.dvr_pool import DvrPool

PKT = b"\x47" + b"x" * 187
URL = "http://provider.example/live/user/pass/{}.ts"


class FakeIngest:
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


def _open() -> int:
    return sum(1 for i in FakeIngest.instances if i.alive)


@pytest.fixture
def memory(tmp_path, monkeypatch):
    mem = tmp_path / "memory"
    monkeypatch.setattr(dp, "memory_budget", lambda base, cap: 300 << 20)
    monkeypatch.setattr(dvr_store, "memory_folder",
                        lambda p, mounts=None, swaps=None: str(p).startswith(str(mem)))
    return mem


def _restream(tmp_path: Path, memory: Path | None, limit: int = 2, total: int = 4):
    FakeIngest.instances.clear()
    pool = DvrPool(tmp_path / "disk", 60.0, 10 ** 9, ingest_factory=FakeIngest, min_free=0,
                   memory=memory)
    told: list[tuple[str, dict]] = []
    r = rs.Restreamer(lambda: pool, lambda _s: limit, lambda: total)
    r.on_event = lambda kind, what: told.append((kind, dict(what)))
    return r, pool, told


def _close(r, pool) -> None:
    r.close()
    pool.close_all(wait=2.0)


def test_on_watch_hears_who_comes_and_goes(tmp_path):
    """The window's line (ui/mw_serving.py) is told without the API's hook,
    and one that fails is never in a stream's way."""
    r, pool, _told = _restream(tmp_path, None)
    heard: list[int] = []
    r.on_event = None
    r.on_watch = lambda: heard.append(len(heard))
    try:
        v = r.watch("p1", "7", URL.format(7), "192.168.1.30", "News", device="Phone",
                    device_id="d_1")
        assert heard, "a device came"
        assert r.status()["channels"][0]["viewers"][0]["device"] == "Phone"
        n = len(heard)
        r.leave(v)
        assert len(heard) > n, "it went"

        def broken() -> None:
            raise RuntimeError("no window")
        r.on_watch = broken
        assert r.watch("p1", "8", URL.format(8), "192.168.1.30", "Sport", device="Phone",
                       device_id="d_1")
    finally:
        _close(r, pool)


def test_what_is_only_shown_never_waits_for_a_channel_being_opened(tmp_path):
    """The window counts once a second: a disk that holds up a device's tune-in
    never holds the window too - and what it is told is who is there now."""
    r, pool, _told = _restream(tmp_path, None)
    busy, go = threading.Event(), threading.Event()
    try:
        v = r.watch("p1", "7", URL.format(7), "192.168.1.30", "News", device="Phone",
                    device_id="d_1")
        acquire = pool.acquire

        def slow(*a, **k):
            busy.set()
            assert go.wait(30)
            return acquire(*a, **k)

        pool.acquire = slow
        tunes = threading.Thread(target=r.watch, args=("p1", "8", URL.format(8), "192.168.1.31"))
        tunes.start()
        assert busy.wait(30)
        seen: list = []
        asks = threading.Thread(target=lambda: seen.extend(
            (r.in_use(wait=False), r.in_use("p1", wait=False), r.in_use("p2", wait=False),
             r.status(wait=False))), daemon=True)
        asks.start()
        asks.join(10)
        assert not asks.is_alive(), "it waited for the disk"
        assert seen[:3] == [1, 1, 0] and seen[3]["in_use"] == 1
        assert [c["name"] for c in seen[3]["channels"]] == ["News"]
        v.channel.private = True            # private viewing is never an old picture
        assert r.status(wait=False)["channels"][0]["name"] == ""
        go.set()
        tunes.join(30)
        assert r.in_use(wait=False) == r.in_use() == 2
        r.leave(v, at_once=True)
        assert r.in_use(wait=False) == r.in_use() == 1
        assert r.status(wait=False) == r.status()
    finally:
        go.set()
        _close(r, pool)


def test_a_private_session_is_named_nowhere_and_never_on_the_disk(tmp_path, memory, caplog):
    r, pool, told = _restream(tmp_path, memory)
    caplog.set_level(logging.INFO)
    try:
        v = r.watch("p1", "7", URL.format(7), "192.168.1.30", "Secret Channel", private=True,
                    kept=True, device="MacBook", device_id="d_1")
        ch = v.channel
        assert ch.private and ch.session.memory_cap and ch.session.private
        assert ch.session.store.root.parent == memory, "its buffer in memory"
        assert not (tmp_path / "disk").exists() or not any((tmp_path / "disk").iterdir())
        started = [w for k, w in told if k == "channel.started"]
        assert started and started[0]["private"] is True
        assert "stream" not in started[0] and "name" not in started[0], \
            "a private channel's stream and name are not even handed on"
        st = r.status()["channels"][0]
        assert st["private"] and st["stream"] == "" and st["name"] == ""
        # Its session ends (DELETE): during the grace it is named nowhere still.
        r.leave(v)
        st = r.status()["channels"][0]
        assert st["private"] and st["stream"] == "" and st["name"] == ""
        r.housekeep()
        r.grace = 0.0
        r.housekeep()
        stopped = [w for k, w in told if k == "channel.stopped"]
        assert stopped and stopped[0]["private"] is True and "name" not in stopped[0]
        text = caplog.text
        assert "Secret Channel" not in text and "provider.example" not in text
        assert "pass" not in text and "<private>" in text
    finally:
        _close(r, pool)


def test_a_private_session_without_memory_is_refused_without_a_connection(tmp_path):
    r, pool, _told = _restream(tmp_path, None)
    try:
        with pytest.raises(rs.PrivateUnavailable):
            r.watch("p1", "7", URL.format(7), "c", "Seven", private=True, kept=True)
        assert _open() == 0 and r.in_use() == 0
    finally:
        _close(r, pool)


def test_a_private_viewer_on_a_shared_channel_moves_it_into_memory_once_alone(tmp_path, memory):
    r, pool, told = _restream(tmp_path, memory)
    try:
        tv = r.watch("p1", "3", URL.format(3), "192.168.1.40", "Three")
        disk_session = tv.channel.session
        assert not disk_session.memory_cap
        told.clear()
        mac = r.watch("p1", "3", URL.format(3), "192.168.1.30", "Three", private=True,
                      kept=True, device="MacBook", device_id="d_1")
        assert mac.channel is tv.channel, "one connection, shared"
        joined = [w for k, w in told if k == "viewer.joined"]
        assert joined and joined[0]["private"] is True and "name" not in joined[0], \
            "private before anything more is told of it"
        assert disk_session.device_private and not disk_session.private, \
            "marked a device's: never kept once let go, the player told nothing"
        r.leave(tv)
        moved = mac.channel
        assert moved is not tv.channel and moved.private
        assert moved.session.memory_cap and moved.session.store.root.parent == memory
        assert tv.channel.moved is moved and not mac.gone
        assert r.in_use() == 1 and _open() == 1, "still one connection"
    finally:
        _close(r, pool)


def test_a_kept_viewer_stays_between_its_reads(tmp_path):
    r, pool, _told = _restream(tmp_path, None)
    try:
        v = r.watch("p1", "1", URL.format(1), "c", "One", kept=True)
        st = v.channel.session.store
        for _ in range(40):
            st.append(PKT * 100)
        got = []
        stop = [False]
        for data in r.stream(v, stop=lambda: stop[0]):
            got.append(data)
            stop[0] = True
        assert got and not v.gone and v in v.channel.viewers, "the read ended, not the viewer"
        r.leave(v)
        assert v.gone
    finally:
        _close(r, pool)


def test_a_refused_change_never_stops_the_old_channel_where_there_was_room(tmp_path):
    r, pool, _told = _restream(tmp_path, None, limit=2)
    try:
        old = r.watch("p1", "1", URL.format(1), "c", "One", kept=True, device_id="d_1")
        pool._refused["srv:" + rs.channel_key("p1", "2")] = dp.Refusal("a web page", time.monotonic())
        with pytest.raises(rs.Busy) as e:
            r.watch("p1", "2", URL.format(2), "c", "Two", kept=True, replacing=old)
        assert e.value.reason == rs.NO_DATA
        assert not old.gone and old in old.channel.viewers and not old.channel.closed
        assert old.channel.session.streaming and r.in_use() == 1
    finally:
        _close(r, pool)


def test_a_refused_change_opens_the_old_channel_again_when_it_had_to_go_first(tmp_path):
    r, pool, told = _restream(tmp_path, None, limit=1)
    try:
        old = r.watch("p1", "1", URL.format(1), "c", "One", kept=True, device_id="d_1")
        first = old.channel
        pool._refused["srv:" + rs.channel_key("p1", "2")] = dp.Refusal("a web page", time.monotonic())
        with pytest.raises(rs.Busy) as e:
            r.watch("p1", "2", URL.format(2), "c", "Two", kept=True, replacing=old)
        assert e.value.reason == rs.NO_DATA
        assert not r.viewer_gone(old), "the session goes on"
        assert old.channel is first and first.moved is None, \
            "a refusal known before: nothing let go for it"
        # One the pool cannot open after the old had to go (a disk's error):
        # the old opened again in its place.
        pool._refused.clear()
        real = pool.acquire

        def acquire(url, key, *a, **k):
            if key.endswith("\x1f2"):
                raise OSError("no room on the disk")
            return real(url, key, *a, **k)
        pool.acquire = acquire
        with pytest.raises(rs.Busy) as e:
            r.watch("p1", "2", URL.format(2), "c", "Two", kept=True, replacing=old)
        assert e.value.reason == rs.NO_DATA
        assert not r.viewer_gone(old), "the session goes on"
        assert old.channel is not first and old.channel.stream == "1"
        assert first.moved is old.channel and old in old.channel.viewers
        assert old.channel.session.streaming and r.in_use() == 1 and _open() == 1
        # Sending again: the new one opens in its place, the old is off.
        pool.acquire = real
        new = r.watch("p1", "2", URL.format(2), "c", "Two", kept=True, replacing=old)
        assert new.channel.stream == "2" and old not in old.channel.viewers
        r.leave(old, at_once=True)
        assert r.in_use() == 1 and _open() == 1, "never two connections"
    finally:
        _close(r, pool)


def test_with_room_the_new_channel_opens_before_the_old_is_let_go(tmp_path):
    r, pool, _told = _restream(tmp_path, None, limit=2)
    try:
        old = r.watch("p1", "1", URL.format(1), "c", "One", kept=True)
        new = r.watch("p1", "2", URL.format(2), "c", "Two", kept=True, replacing=old)
        assert not old.gone and r.in_use() == 2
        r.leave(old, at_once=True)
        assert r.in_use() == 1 and new.channel.session.streaming
    finally:
        _close(r, pool)


def test_what_a_device_plays_without_the_server_is_counted_and_never_let_go(tmp_path):
    r, pool, told = _restream(tmp_path, None, limit=1)
    try:
        idle = r.watch("p1", "1", URL.format(1), "c", "One")
        r.leave(idle)
        assert r.in_use() == 1, "in its grace"
        h = r.hold_direct("p1", "192.168.1.30", "MacBook", "d_1")
        assert idle.channel.closed, "a channel nobody watches gives way at once"
        assert r.in_use() == 1 and h.direct
        assert r.make_room("p1", 1) == 0, "the device holds it - never let go here"
        assert not h.gone and r.in_use() == 1
        with pytest.raises(rs.Busy) as e:
            r.watch("p1", "2", URL.format(2), "c", "Two", kept=True)
        assert e.value.account
        held = r.holders("p1")
        assert held == [{"kind": "direct", "source": "p1", "private": False, "stream": "",
                         "name": "",
                         "id": h.id, "viewers": [("MacBook", "d_1", False)]}]
        r.let_go_of(h)
        assert r.in_use() == 0
    finally:
        _close(r, pool)


def test_holders_name_a_private_channel_s_viewers_but_never_what(tmp_path, memory):
    r, pool, _told = _restream(tmp_path, memory)
    try:
        r.watch("p1", "1", URL.format(1), "c", "One", kept=True, device="TV", device_id="d_2")
        r.watch("p1", "2", URL.format(2), "c", "Two", private=True, kept=True,
                device="MacBook", device_id="d_1")
        held = sorted(r.holders("p1"), key=lambda h: h["private"])
        assert held[0]["name"] == "One" and held[0]["viewers"] == [("TV", "d_2", False)]
        assert held[1] == {"kind": "channel", "source": "p1", "private": True, "stream": "",
                           "name": "",
                           "viewers": [("MacBook", "d_1", True)]}
    finally:
        _close(r, pool)


def test_the_pool_logs_a_private_session_s_refusal_without_its_address(tmp_path, memory,
                                                                         caplog):
    caplog.set_level(logging.INFO)
    FakeIngest.instances.clear()
    pool = DvrPool(tmp_path / "disk", 60.0, 10 ** 9, ingest_factory=FakeIngest, min_free=0,
                   memory=memory)
    try:
        s = pool.acquire(URL.format(9), "srv:9", "server", private=True)
        s.ingest.refused = "a web page"
        pool._note_refused(s)
        assert "provider.example" not in caplog.text and "<private>" in caplog.text
    finally:
        pool.close_all(wait=2.0)


# -- a refused change never ends in two connections (the review's S1) -------------------------

def test_the_old_channel_is_not_opened_again_beside_a_device_that_joined_the_new_one(tmp_path):
    r, pool, _told = _restream(tmp_path, None, limit=1)
    try:
        a = r.watch("p1", "1", URL.format(1), "a", "One", kept=True, device_id="dA")
        a2 = r.watch("p1", "2", URL.format(2), "a", "Two", kept=True, device_id="dA",
                     replacing=a)
        assert _open() == 1, "the old one's connection went first"
        # While the API waited for Two's first bytes, another device joined it.
        b = r.watch("p1", "2", URL.format(2), "b", "Two", kept=True, device_id="dB")
        r.leave(a2, at_once=True)       # Two sent nothing to the first device
        assert r.take_back(a) is False and a.gone and "room" in a.why
        assert _open() == 1 and r.in_use("p1") == 1 and not b.gone, \
            "never two connections on an account of one"
    finally:
        _close(r, pool)


def test_the_old_channel_is_not_opened_again_once_the_app_took_its_connection(tmp_path):
    FakeIngest.instances.clear()
    pool = DvrPool(tmp_path / "disk", 60.0, 10 ** 9, ingest_factory=FakeIngest, min_free=0)
    app = [0]
    r = rs.Restreamer(lambda: pool, lambda _s: 1, lambda: 4, others=lambda _s: app[0])
    try:
        a = r.watch("p1", "1", URL.format(1), "a", "One", kept=True, device_id="dA")
        a2 = r.watch("p1", "2", URL.format(2), "a", "Two", kept=True, device_id="dA",
                     replacing=a)
        # The hosting window's player starts meanwhile: room made, then its own.
        r.make_room("p1", 1)
        app[0] = 1
        assert _open() == 0
        r.leave(a2, at_once=True)
        assert r.take_back(a) is False and a.gone
        assert _open() + app[0] == 1
    finally:
        _close(r, pool)


def test_a_refused_change_goes_back_onto_its_channel_live_again_meanwhile(tmp_path):
    """Another device tuned to the old channel while the new one was asked
    for: the viewer goes back onto that channel - no connection more, no
    room needed - and that device's channel is never taken over."""
    r, pool, _told = _restream(tmp_path, None, limit=2, total=4)
    others = [1]
    r._others = lambda _s: others[0]
    try:
        a = r.watch("p1", "1", URL.format(1), "a", "One", kept=True, device="A", device_id="a")
        a2 = r.watch("p1", "2", URL.format(2), "a", "Two", kept=True, device="A",
                     device_id="a", replacing=a)
        assert a.channel.closed, "its connection went first"
        others[0] = 0                   # the app let go of its own meanwhile
        b = r.watch("p1", "1", URL.format(1), "b", "One", kept=True, device="B",
                    device_id="b")
        chb = b.channel
        r.leave(a2, at_once=True)       # Two sent nothing
        assert r.take_back(a) is True
        assert a.channel is chb and r._channels[rs.channel_key("p1", "1")] is chb
        assert _open() == 1, "the one connection B's channel has"
        r.leave(a)
        r.grace = 0.0
        r.housekeep()
        assert not b.gone and not chb.closed and chb.session.streaming
        assert _open() == 1
    finally:
        _close(r, pool)


def test_a_refused_change_goes_back_onto_the_app_s_own_session(tmp_path):
    FakeIngest.instances.clear()
    pool = DvrPool(tmp_path / "disk", 60.0, 10 ** 9, ingest_factory=FakeIngest, min_free=0)
    app: list = [None]
    r = rs.Restreamer(lambda: pool, lambda _s: 1, lambda: 4,
                      app_session=lambda s, i: app[0] if i == "1" else None,
                      others=lambda _s: 1 if app[0] is not None else 0)
    try:
        a = r.watch("p1", "1", URL.format(1), "a", "One", kept=True, device_id="dA")
        a2 = r.watch("p1", "2", URL.format(2), "a", "Two", kept=True, device_id="dA",
                     replacing=a)
        # The host's player tunes to One meanwhile, on a connection of its own.
        app[0] = pool.open(URL.format(1), "player:1", source="p1")
        r.leave(a2, at_once=True)
        assert r.take_back(a) is True and a.channel.session is app[0]
        assert a.channel.joined_app and _open() == 1
    finally:
        r.close()
        pool.close_all(wait=2.0)


def test_take_back_that_cannot_count_is_no_room(tmp_path):
    r, pool, _told = _restream(tmp_path, None, limit=1)
    try:
        a = r.watch("p1", "1", URL.format(1), "a", "One", kept=True, device_id="dA")
        a2 = r.watch("p1", "2", URL.format(2), "a", "Two", kept=True, device_id="dA",
                     replacing=a)
        r.leave(a2, at_once=True)

        def boom(_s):
            raise TimeoutError("the window did not answer")
        r._others = boom
        assert r.take_back(a) is False and a.gone and "counted" in a.why
        assert _open() == 0
    finally:
        _close(r, pool)


def test_take_back_asks_the_box_s_tuners_again(tmp_path):
    FakeIngest.instances.clear()
    pool = DvrPool(tmp_path / "disk", 60.0, 10 ** 9, ingest_factory=FakeIngest, min_free=0)
    asked: list = []
    busy = [False]

    def check(source, stream, url, urls):
        asked.append(stream)
        return rs.Busy(rs.BOX, "the box's tuner is taken") if busy[0] else None
    r = rs.Restreamer(lambda: pool, lambda _s: 1, lambda: 4, check=check)
    try:
        a = r.watch("p1", "1", URL.format(1), "a", "One", kept=True, device_id="dA")
        a2 = r.watch("p1", "2", URL.format(2), "a", "Two", kept=True, device_id="dA",
                     replacing=a)
        r.leave(a2, at_once=True)
        busy[0] = True                  # the box started a recording meanwhile
        asked.clear()
        assert r.take_back(a) is False and a.gone and "tuner" in a.why
        assert asked == ["1"] and _open() == 0
    finally:
        r.close()
        pool.close_all(wait=2.0)


def test_a_disk_error_opening_a_channel_strands_no_viewer(tmp_path, monkeypatch):
    r, pool, _told = _restream(tmp_path, None, limit=1)
    try:
        a = r.watch("p1", "1", URL.format(1), "a", "One", kept=True, device_id="dA")
        real = pool.acquire

        def broken(url, key, *args, **kw):
            if key.endswith(":2") or "/2." in url:
                raise OSError("no space left")
            return real(url, key, *args, **kw)
        monkeypatch.setattr(pool, "acquire", broken)
        with pytest.raises(rs.Busy) as e:
            r.watch("p1", "2", URL.format(2), "a", "Two", kept=True, device_id="dA",
                    replacing=a)
        assert e.value.reason == rs.NO_DATA
        assert not a.gone and not a.channel.closed, "the old one opened again"
        # One that cannot be opened again either: its viewer ends, said.
        monkeypatch.setattr(pool, "acquire", lambda *a_, **k: (_ for _ in ()).throw(
            OSError("no space left")))
        with pytest.raises(rs.Busy):
            r.watch("p1", "3", URL.format(3), "a", "Three", kept=True, device_id="dA",
                    replacing=a)
        assert a.gone and a.why
    finally:
        _close(r, pool)


def test_a_disk_error_moving_a_private_channel_ends_its_viewers(tmp_path, memory, monkeypatch):
    r, pool, _told = _restream(tmp_path, memory)
    try:
        tv = r.watch("p1", "1", URL.format(1), "tv", "One", kept=True)
        ph = r.watch("p1", "1", URL.format(1), "ph", "One", private=True, kept=True)
        monkeypatch.setattr(pool, "acquire", lambda *a_, **k: (_ for _ in ()).throw(
            OSError("no space left")))
        r.leave(tv)                     # only the private viewer left: moved - or ended
        assert ph.gone and ph.why
    finally:
        _close(r, pool)


def test_a_read_waiting_for_its_channel_ends_once_the_server_closes(tmp_path):
    r, pool, _told = _restream(tmp_path, None, limit=1)
    r.FIRST_DATA, r.RUN_WAIT = 1.5, 1.5
    try:
        a = r.watch("p1", "1", URL.format(1), "a", "One", kept=True, device_id="dA")
        ch = a.channel
        with r._lock:
            ch.viewers.clear()      # off its channel without having left it
            r._drop(ch, "its device changed channel")
        r.close()
        t0 = time.monotonic()
        r._await_back(a, ch, None)
        assert time.monotonic() - t0 < 1.0, "no spin until its deadline once closed"
    finally:
        _close(r, pool)


def test_a_kept_read_waits_through_a_refused_change_and_plays_on(tmp_path):
    r, pool, _told = _restream(tmp_path, None, limit=1)
    r.FIRST_DATA = 2.0
    try:
        a = r.watch("p1", "1", URL.format(1), "a", "One", kept=True, device_id="dA")
        for _ in range(20):
            a.channel.session.store.append(PKT * 50)
        got: list[tuple[str, bytes]] = []
        done = threading.Event()
        stop = [False]

        def read() -> None:
            for data in r.stream(a, stop=lambda: stop[0]):
                got.append((a.channel.stream, data))
            done.set()
        t = threading.Thread(target=read, daemon=True)
        t.start()
        deadline = time.monotonic() + 5
        while not got and time.monotonic() < deadline:
            time.sleep(0.02)
        assert got
        a2 = r.watch("p1", "2", URL.format(2), "a", "Two", kept=True, device_id="dA",
                     replacing=a)
        time.sleep(0.5)
        assert not done.is_set(), "its read waits while the new channel is tried"
        r.leave(a2, at_once=True)
        assert r.take_back(a) and a.channel.stream == "1" and not a.channel.closed
        n = len(got)
        for _ in range(40):
            a.channel.session.store.append(PKT * 50)
        deadline = time.monotonic() + 5
        while len(got) == n and time.monotonic() < deadline:
            time.sleep(0.02)
        assert len(got) > n and not done.is_set(), "the same read plays the channel taken back"
        stop[0] = True
        done.wait(5)
    finally:
        _close(r, pool)


# -- a private viewer and the app's own session (S3, S4, S7) -------------------------------------

def test_a_private_viewer_never_marks_the_app_s_own_session(tmp_path, memory):
    FakeIngest.instances.clear()
    pool = DvrPool(tmp_path / "disk", 60.0, 10 ** 9, ingest_factory=FakeIngest, min_free=0,
                   memory=memory)
    told = []
    pool.on_private_disk = lambda s: told.append(s)
    mine = pool.open(URL.format(1), "srv:" + rs.channel_key("p1", "1"), source="p1")
    r = rs.Restreamer(lambda: pool, lambda _s: 1, lambda: 4, others=lambda _s: 1,
                      app_session=lambda s, i: mine if i == "1" else None)
    try:
        p = r.watch("p1", "1", URL.format(1), "b", "One", private=True, kept=True)
        assert p.channel.joined_app and p.channel.private, "unnamed all the same"
        assert not mine.private, "the host's player's history is its own"
        assert r.status()["channels"][0]["name"] == ""
        r.leave(p)
        r.grace = 0.0
        r.housekeep()
        assert not told and not mine.private, "the host's playback never started again"
    finally:
        r.close()
        pool.close_all(wait=2.0)


def test_a_private_viewer_left_on_the_app_s_session_moves_into_memory_once_the_app_goes(
        tmp_path, memory):
    FakeIngest.instances.clear()
    pool = DvrPool(tmp_path / "disk", 60.0, 10 ** 9, ingest_factory=FakeIngest, min_free=0,
                   memory=memory)
    mine = pool.open(URL.format(1), "srv:" + rs.channel_key("p1", "1"), source="p1")
    r = rs.Restreamer(lambda: pool, lambda _s: 1, lambda: 4,
                      app_session=lambda s, i: mine if i == "1" else None)
    try:
        p = r.watch("p1", "1", URL.format(1), "b", "One", private=True, kept=True)
        r.housekeep()
        assert p.channel.session is mine, "the app reads it: shared, left as it is"
        pool.release(mine)              # the host's player went to another channel
        r.housekeep()
        assert p.channel.session is not mine and p.channel.session.memory_cap
        assert mine.closed, "the disk part a private viewer shared never kept"
        assert _open() == 1 and not p.gone
    finally:
        r.close()
        pool.close_all(wait=2.0)


def test_a_private_viewer_alone_on_a_channel_in_its_grace_moves_it_into_memory(tmp_path, memory):
    r, pool, _told = _restream(tmp_path, memory)
    try:
        a = r.watch("p1", "1", URL.format(1), "a", "One", kept=True)
        disk = a.channel.session
        r.leave(a)                      # nobody watches it - in its grace
        p = r.watch("p1", "1", URL.format(1), "b", "One", private=True, kept=True)
        assert p.channel.session.memory_cap and p.channel.session.store.root.parent == memory
        assert disk.closed and _open() == 1
    finally:
        _close(r, pool)


def test_a_private_viewer_alone_on_a_disk_channel_without_memory_is_refused(tmp_path):
    r, pool, _told = _restream(tmp_path, None)
    try:
        a = r.watch("p1", "1", URL.format(1), "a", "One", kept=True)
        r.leave(a)
        with pytest.raises(rs.PrivateUnavailable):
            r.watch("p1", "1", URL.format(1), "b", "One", private=True, kept=True)
        assert _open() == 0
    finally:
        _close(r, pool)


def test_a_disk_session_a_private_viewer_shared_is_never_kept_once_let_go(tmp_path, memory):
    r, pool, _told = _restream(tmp_path, memory)
    try:
        a = r.watch("p1", "1", URL.format(1), "a", "One", kept=True)
        p = r.watch("p1", "1", URL.format(1), "b", "One", private=True, kept=True)
        s = a.channel.session
        assert s.device_private and not s.private and not s.memory_cap
        for _ in range(20):
            s.store.append(PKT * 50)    # something it would keep frozen
        r.leave(p)                      # the private viewer first, then the other
        r.leave(a)
        r.grace = 0.0
        r.housekeep()
        assert s.closed and s not in pool._sessions.values(), "dropped, never frozen"
        deadline = time.monotonic() + 5
        while s.store.root.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not s.store.root.exists(), "its folder wiped (the session closes on a thread)"
    finally:
        _close(r, pool)


def test_the_host_tuning_to_a_channel_a_device_marked_private_is_never_told_to_reopen(
        tmp_path, memory):
    """A device's private mark first, then the host's player adopts the
    session: as both leave, the host's playback is not opened again and its
    history is its own - and once the host leaves first, the device alone
    moves into memory, the disk part dropped."""
    r, pool, _told = _restream(tmp_path, memory)
    hook: list = []
    pool.on_private_disk = lambda _s: hook.append(1)
    try:
        tv = r.watch("p1", "1", URL.format(1), "tv", "One", kept=True)
        ph = r.watch("p1", "1", URL.format(1), "ph", "One", private=True, kept=True)
        s = tv.channel.session
        assert s.device_private and not s.private
        pool.adopt(s)                   # the host's person tunes to it
        assert not s.device_private, "the app's own history from now"
        assert not pool.on_disk_private() and pool.kept_on_disk_private() is None
        r.leave(tv)
        r.leave(ph)
        r.grace = 0.0
        r.housekeep()
        assert hook == [], "the host's picture never started again"
        assert not s.closed and pool.active is s, "kept: the host still watches it"
    finally:
        _close(r, pool)


def test_a_device_marking_the_host_s_session_private_leaves_the_player_alone(tmp_path, memory):
    """The host's player first, a device's private join after: the session
    the player has is never marked - nor told to reopen as they leave."""
    r, pool, _told = _restream(tmp_path, memory)
    hook: list = []
    pool.on_private_disk = lambda _s: hook.append(1)
    try:
        tv = r.watch("p1", "1", URL.format(1), "tv", "One", kept=True)
        s = tv.channel.session
        pool.adopt(s)
        ph = r.watch("p1", "1", URL.format(1), "ph", "One", private=True, kept=True)
        assert ph.channel.session is s and not s.private and not s.device_private
        r.leave(tv)
        r.leave(ph)
        r.grace = 0.0
        r.housekeep()
        assert hook == [] and not s.closed
    finally:
        _close(r, pool)


def test_acquire_never_marks_the_session_on_screen_or_a_recording_s(tmp_path, memory):
    FakeIngest.instances.clear()
    pool = DvrPool(tmp_path / "disk", 60.0, 10 ** 9, ingest_factory=FakeIngest, min_free=0,
                   memory=memory)
    try:
        mine = pool.open(URL.format(1), "srv:k1", source="p1")
        got = pool.acquire(URL.format(1), "srv:k1", "server", source="p1", private=True)
        assert got is mine and not mine.private and not mine.device_private
        other = pool.acquire(URL.format(2), "srv:k2", "server", source="p1")
        rec = type("Rec", (), {"alive": True, "stopping": False, "stop": lambda self: None,
                               "join": lambda self, t=None: None})()
        other.recorders.append(rec)
        assert other.recording
        again = pool.acquire(URL.format(2), "srv:k2", "cast", source="p1", private=True)
        assert again is other and not other.device_private
        other.recorders.clear()
    finally:
        pool.close_all(wait=2.0)


def test_a_stopping_server_and_the_server_s_tuners_full_are_told_apart(tmp_path):
    r, pool, _told = _restream(tmp_path, None, limit=4, total=1)
    try:
        r.watch("p1", "1", URL.format(1), "a", "One", kept=True)
        with pytest.raises(rs.Busy) as e:
            r.watch("p2", "1", URL.format(1), "b", "One", kept=True)
        assert e.value.account and e.value.whole, "the server's tuners, not the source"
    finally:
        _close(r, pool)
    r, pool, _told = _restream(tmp_path, None, limit=1, total=4)
    try:
        r.watch("p1", "1", URL.format(1), "a", "One", kept=True)
        with pytest.raises(rs.Busy) as e:
            r.watch("p1", "2", URL.format(2), "b", "Two", kept=True)
        assert e.value.account and not e.value.whole
        r.close()
        with pytest.raises(rs.Busy) as e:
            r.watch("p1", "2", URL.format(2), "b", "Two", kept=True)
        assert e.value.reason == rs.STOPPING and not e.value.account
    finally:
        _close(r, pool)


# -- the third review's round: take_back counts before it opens, and private to its end --------

def test_take_back_counts_afresh_once_the_channel_it_was_to_join_is_gone(tmp_path):
    """Live again under take_back's first lock - nothing counted, none to
    open - and gone by its second (its device changed channel meanwhile):
    counted afresh before a connection is opened, never one over the
    account's limit."""
    r, pool, _told = _restream(tmp_path, None, limit=2, total=4)
    r._others = lambda _s: 1            # the app holds one connection throughout
    try:
        a = r.watch("p1", "1", URL.format(1), "a", "One", kept=True, device="A", device_id="a")
        a2 = r.watch("p1", "2", URL.format(2), "a", "Two", kept=True, device="A",
                     device_id="a", replacing=a)
        r.leave(a2, at_once=True)       # Two sent nothing
        b = r.watch("p1", "1", URL.format(1), "b", "One", kept=True, device="B", device_id="b")
        real, n = r._live_channel, [0]

        def live(ch):
            out = real(ch)
            n[0] += 1
            if n[0] == 1:               # between take_back's two locks: B changes channel
                b3 = r.watch("p1", "3", URL.format(3), "b", "Three", kept=True, device="B",
                             device_id="b", replacing=b)
                r.leave(b, at_once=True)
                assert not b3.gone
            return out
        r._live_channel = live
        assert r.take_back(a) is False and a.gone and a.why
        assert r.in_use("p1") + 1 <= 2 and _open() == 1, "never three on a limit of two"
    finally:
        _close(r, pool)


def test_take_back_onto_the_app_s_session_needs_no_count(tmp_path):
    """The app's own session found: taken back onto it whether or not the
    rest of the account could be counted - no connection more is opened."""
    FakeIngest.instances.clear()
    pool = DvrPool(tmp_path / "disk", 60.0, 10 ** 9, ingest_factory=FakeIngest, min_free=0)
    app: list = [None]

    def others(_s):
        if app[0] is not None:
            raise TimeoutError("the window did not answer")
        return 0
    r = rs.Restreamer(lambda: pool, lambda _s: 1, lambda: 4,
                      app_session=lambda s, i: app[0] if i == "1" else None, others=others)
    try:
        a = r.watch("p1", "1", URL.format(1), "a", "One", kept=True, device_id="dA")
        a2 = r.watch("p1", "2", URL.format(2), "a", "Two", kept=True, device_id="dA",
                     replacing=a)
        app[0] = pool.open(URL.format(1), "player:1", source="p1")
        r.leave(a2, at_once=True)
        assert r.take_back(a) is True and a.channel.session is app[0]
        assert a.channel.joined_app and _open() == 1
    finally:
        r.close()
        pool.close_all(wait=2.0)


def test_a_channel_whose_connection_failed_is_neither_joined_nor_overwritten(tmp_path):
    """One of the key registered still with its provider's connection given
    up: take_back opens the channel again in its place - the failed one let
    go first, never left holding its connection behind a new one."""
    r, pool, _told = _restream(tmp_path, None, limit=2, total=4)
    others = [1]
    r._others = lambda _s: others[0]
    try:
        a = r.watch("p1", "1", URL.format(1), "a", "One", kept=True, device="A", device_id="a")
        a2 = r.watch("p1", "2", URL.format(2), "a", "Two", kept=True, device="A",
                     device_id="a", replacing=a)
        others[0] = 0
        b = r.watch("p1", "1", URL.format(1), "b", "One", kept=True, device="B", device_id="b")
        failed = b.channel
        failed.session.ingest.state = "failed"      # its provider gave up on it
        r.leave(a2, at_once=True)
        assert r.take_back(a) is True
        assert a.channel is not failed and not a.channel.closed
        assert a.channel.session.state != "failed", "never put back on a dead connection"
        assert failed.closed and b.gone, "the failed one let go, its viewer told"
        assert r._channels[rs.channel_key("p1", "1")] is a.channel
        assert r.in_use("p1") == 1
    finally:
        _close(r, pool)


def test_a_private_viewer_put_back_on_its_channel_is_never_named(tmp_path, memory, caplog):
    r, pool, _told = _restream(tmp_path, memory, limit=2, total=4)
    others = [1]
    r._others = lambda _s: others[0]
    caplog.set_level(logging.INFO)
    try:
        a = r.watch("p1", "1", URL.format(1), "a", "Secret One", kept=True, device="A",
                    device_id="a", private=True)
        a2 = r.watch("p1", "2", URL.format(2), "a", "Two", kept=True, device="A",
                     device_id="a", replacing=a, private=True)
        others[0] = 0
        b = r.watch("p1", "1", URL.format(1), "b", "Secret One", kept=True, device="B",
                    device_id="b")
        r.leave(a2, at_once=True)
        caplog.clear()
        assert r.take_back(a) is True and a.channel is b.channel and a.channel.private
        assert "Secret One" not in caplog.text and "<private>" in caplog.text
    finally:
        _close(r, pool)


def test_a_device_s_private_mark_comes_back_as_its_channel_goes_after_the_host_left(
        tmp_path, memory):
    """A device watches privately, the host's player adopts the session (its
    mark goes: the app's own history), then lets go; the device changes
    channel before any tick: the session is never kept once let go."""
    r, pool, _told = _restream(tmp_path, memory)
    try:
        tv = r.watch("p1", "1", URL.format(1), "tv", "One", kept=True)
        ph = r.watch("p1", "1", URL.format(1), "ph", "One", private=True, kept=True)
        s = tv.channel.session
        pool.adopt(s)
        assert not s.device_private
        r.leave(tv)
        pool.release(s)                 # the host's person tunes away
        assert not s.closed, "the server still reads it"
        r.leave(ph, at_once=True)       # its device changed channel: let go at once
        assert s.device_private and s.closed, "dropped, never kept on the disk"
    finally:
        _close(r, pool)


def test_a_fault_opening_a_channel_is_logged_with_where_it_happened(tmp_path, memory,
                                                                     monkeypatch, caplog):
    """A disk's error said by its kind; anything else a fault with its
    traceback - a private channel's frames alone, never the exception's
    words (they may name its address). A disk's error moving a private
    channel into memory is not said to be a want of memory."""
    r, pool, _told = _restream(tmp_path, memory, limit=4)
    caplog.set_level(logging.INFO)
    try:
        def fault(*_a, **_k):
            raise TypeError("bad argument for " + URL.format(9))
        monkeypatch.setattr(pool, "acquire", fault)
        with pytest.raises(rs.Busy):
            r.watch("p1", "9", URL.format(9), "a", "Nine", kept=True)
        rec = [x for x in caplog.records if "not opened" in x.getMessage()][-1]
        assert rec.exc_info and rec.exc_info[0] is TypeError, "its traceback, to be fixed"
        caplog.clear()
        with pytest.raises(rs.Busy):
            r.watch("p1", "8", URL.format(8), "a", "Eight", kept=True, private=True)
        rec = [x for x in caplog.records if "not opened" in x.getMessage()][-1]
        assert not rec.exc_info and "TypeError" in rec.getMessage()
        assert "fault" in rec.getMessage(), "where it happened"
        assert "provider.example" not in caplog.text, "never the exception's words"
        caplog.clear()
        monkeypatch.setattr(pool, "acquire", lambda *a_, **k: (_ for _ in ()).throw(
            OSError("no space left")))
        with pytest.raises(rs.Busy):
            r.watch("p1", "7", URL.format(7), "a", "Seven", kept=True)
        rec = [x for x in caplog.records if "not opened" in x.getMessage()][-1]
        assert not rec.exc_info and "OSError" in rec.getMessage()
        monkeypatch.undo()
        monkeypatch.setattr(dp, "memory_budget", lambda base, cap: 300 << 20)
        monkeypatch.setattr(dvr_store, "memory_folder",
                            lambda p, mounts=None, swaps=None: str(p).startswith(str(memory)))
        tv = r.watch("p1", "1", URL.format(1), "tv", "One", kept=True)
        ph = r.watch("p1", "1", URL.format(1), "ph", "One", private=True, kept=True)
        monkeypatch.setattr(pool, "acquire", lambda *a_, **k: (_ for _ in ()).throw(
            OSError("no space left")))
        r.leave(tv)
        assert ph.gone and "memory for a private" not in ph.why
    finally:
        _close(r, pool)


# -- the fourth review's round (W1-W4, W6) --------------------------------------------------

def test_w1_a_channel_whose_connection_gave_up_is_replaced_as_a_new_one(tmp_path):
    r, pool, _told = _restream(tmp_path, None, limit=2, total=4)
    asked: list = []
    apps: list = []
    r._check = lambda s, i, u, urls: asked.append(i) or None
    r._app_session = lambda s, i: apps.append(i) or None
    try:
        a = r.watch("p1", "1", URL.format(1), "a", "One", kept=True, device_id="dA")
        assert asked == ["1"] and apps == ["1"]
        dead = a.channel.session
        dead.ingest.state = "failed"     # its provider's connection gave up
        assert r.session_of("p1", "1") is None, "never handed to the player"
        n = len(FakeIngest.instances)
        b = r.watch("p1", "1", URL.format(1), "b", "One", kept=True, device_id="dB")
        assert asked == ["1", "1"] and apps == ["1", "1"], \
            "the box's tuners and the app's own session asked, as for a new channel"
        assert b.channel.session is not dead and len(FakeIngest.instances) == n + 1
        assert a.gone and r.session_of("p1", "1") is b.channel.session
    finally:
        _close(r, pool)


def test_w4_a_viewer_never_joins_a_registered_channel_whose_connection_failed(tmp_path):
    r, pool, _told = _restream(tmp_path, None, limit=2, total=4)
    try:
        a = r.watch("p1", "1", URL.format(1), "a", "One", kept=True, device_id="dA")
        dead = a.channel
        dead.session.ingest.state = "failed"
        b = r.watch("p1", "1", URL.format(1), "b", "One", kept=True, device_id="dB")
        assert b.channel is not dead and dead.closed and not b.channel.session.state == "failed"
    finally:
        _close(r, pool)


def _gap(r):
    """Limit 1: A on One changes to Two - One let go to make room -, and
    the change is refused: A is to go back to One."""
    a = r.watch("p1", "1", URL.format(1), "a", "One", kept=True, device_id="dA")
    a2 = r.watch("p1", "2", URL.format(2), "a", "Two", kept=True, device_id="dA", replacing=a)
    r.leave(a2, at_once=True)
    return a


def test_w2_take_back_never_counts_a_failed_channel_of_its_own_key(tmp_path):
    r, pool, _told = _restream(tmp_path, None, limit=1, total=4)
    try:
        a = _gap(r)
        # Another device opened One in the gap, and its connection failed.
        b = r.watch("p1", "1", URL.format(1), "b", "One", kept=True, device_id="dB")
        b.channel.session.ingest.state = "failed"
        assert r.take_back(a) is True, a.why
        assert not a.gone and a.channel.session.state != "failed"
        assert b.gone, "the failed channel let go, its viewer told"
        assert r.in_use("p1") == 1
    finally:
        _close(r, pool)


def test_w4_take_back_onto_the_app_s_session_lets_a_failed_channel_of_its_key_go(tmp_path):
    r, pool, _told = _restream(tmp_path, None, limit=1, total=4)
    app: list = [None]
    r._app_session = lambda s, i: app[0] if i == "1" else None
    try:
        a = _gap(r)
        b = r.watch("p1", "1", URL.format(1), "b", "One", kept=True, device_id="dB")
        failed = b.channel
        failed.session.ingest.state = "failed"
        app[0] = pool.open(URL.format(1), "player:1", source="p1")    # the window tunes to One
        assert r.take_back(a) is True and a.channel.session is app[0]
        assert failed.closed and b.gone, "let go - never overwritten while registered"
        assert not failed.session.held_by(rs.SERVER)
    finally:
        _close(r, pool)


def test_w3_the_app_s_session_is_joined_only_while_its_connection_lives(tmp_path):
    r, pool, _told = _restream(tmp_path, None, limit=2, total=4)
    app = pool.open(URL.format(1), "player:1", source="p1")
    app.ingest.state = "failed"
    r._app_session = lambda s, i: app if i == "1" else None
    try:
        v = r.watch("p1", "1", URL.format(1), "b", "One", kept=True, device_id="dB")
        assert v.channel.session is not app and not v.channel.joined_app
    finally:
        _close(r, pool)


def test_w3_take_back_joins_the_app_s_session_only_while_its_connection_lives(tmp_path):
    r, pool, _told = _restream(tmp_path, None, limit=1, total=4)
    app: list = [None]
    r._app_session = lambda s, i: app[0] if i == "1" else None
    try:
        a = _gap(r)
        app[0] = pool.open(URL.format(1), "player:1", source="p1")
        app[0].ingest.state = "failed"
        assert r.take_back(a) is True
        assert a.channel.session is not app[0] and not a.channel.joined_app
    finally:
        _close(r, pool)


def test_w3_a_private_join_refused_by_the_provider_is_said_as_such(tmp_path, memory):
    from dopeiptv.core.dvr_ingest import NotAStream
    r, pool, _told = _restream(tmp_path, memory, limit=2, total=4)
    try:
        a = r.watch("p1", "1", URL.format(1), "a", "One")
        r.leave(a)                      # in its grace, on the disk
        real = pool.acquire

        def acquire(url, key, who, *a_, **k):
            if k.get("private"):
                raise NotAStream("a web page")
            return real(url, key, who, *a_, **k)
        pool.acquire = acquire
        with pytest.raises(rs.Busy) as e:
            r.watch("p1", "1", URL.format(1), "b", "One", private=True, kept=True)
        assert not isinstance(e.value, rs.PrivateUnavailable)
        assert e.value.reason == rs.NO_DATA and "web page" in e.value.detail
    finally:
        _close(r, pool)


def test_w6_take_back_that_never_counted_says_so(tmp_path):
    r, pool, _told = _restream(tmp_path, None, limit=1, total=4)

    class Flaky:
        """The app's session: there as it is asked for, gone by the time
        it would be joined - every time."""
        state = "streaming"

        def __init__(self):
            self.n = 0

        @property
        def streaming(self):
            self.n += 1
            return self.n % 2 == 1
    flaky = Flaky()
    r._app_session = lambda s, i: flaky
    try:
        a = _gap(r)
        flaky.n = 0
        assert r.take_back(a) is False and a.gone
        assert a.why == "its connections could not be counted", a.why
        assert flaky.n == 6, "three tries"
    finally:
        _close(r, pool)


def test_x1_a_device_never_opens_again_the_channel_the_player_gave_up_on(tmp_path):
    # The player adopted the server's channel; its provider's connection
    # gave up and the player gave up too: a device asking again gets a
    # channel of its own - nothing opened under the player.
    r, pool, _told = _restream(tmp_path, None, limit=2, total=4)
    try:
        a = r.watch("p1", "1", URL.format(1), "a", "One")
        session = a.channel.session
        pool.adopt(session)
        session.ingest.state = "failed"
        r.leave(a)
        b = r.watch("p1", "1", URL.format(1), "b", "One")
        assert b.channel.session is not session and pool.active is session
        assert session.state == "failed" and len(FakeIngest.instances) == 2
    finally:
        _close(r, pool)


def test_a_device_s_session_that_got_no_stream_leaves_the_channel_s_history_alone(tmp_path):
    # L2: the dead channel on screen set apart for a device whose own
    # session never got a byte - the device leaves: the player's history is
    # the channel's again and kept when the player leaves; one connection.
    r, pool, _told = _restream(tmp_path, None, limit=1)
    try:
        a = r.watch("p1", "1", URL.format(1), "a", "One")
        s = a.channel.session
        s.store.append(PKT * 50)
        pool.adopt(s)
        r.leave(a, at_once=True)
        s.ingest.stop()
        s.ingest.state = "failed"
        r.housekeep()
        b = r.watch("p1", "1", URL.format(1), "b", "One", kept=True)
        d = b.channel.session
        assert d is not s and s in pool._apart and _open() == 1
        assert not r.first_data(b, timeout=0.3)         # a silent provider
        r.leave(b, at_once=True)
        key = "srv:" + rs.channel_key("p1", "1")
        assert pool._sessions.get(key) is s and not pool._apart and _open() == 0
        pool.release(s)                                 # the player zaps away
        assert not s.closed and s.frozen and s.span() is not None, "its history kept"
    finally:
        _close(r, pool)


def test_a_channel_its_provider_refused_lets_nothing_go_for_it(tmp_path):
    # Limit 1, a device on channel 2 asks for channel 1, whose provider sent
    # a page a moment ago: refused at once - its own channel never let go
    # only to be opened again (a blip on its picture each try).
    r, pool, _told = _restream(tmp_path, None, limit=1, total=4)
    try:
        held = pool.acquire(URL.format(1), "srv:" + rs.channel_key("p1", "1"), "rec:1")
        held.ingest.refused = "a web page"
        a = r.watch("p1", "2", URL.format(2), "a", "Two")
        ch, n = a.channel, len(FakeIngest.instances)
        with pytest.raises(rs.Busy) as e:
            r.watch("p1", "1", URL.format(1), "a", "One", replacing=a)
        assert e.value.reason == rs.NO_DATA and "a web page" in e.value.detail
        assert a.channel is ch and not ch.closed and len(FakeIngest.instances) == n
    finally:
        _close(r, pool)




def _checked_restream(tmp_path: Path):
    """A restream whose box and guards (``check``) are told apart: what it
    asked, refused once ``vpn_down``; ``between`` runs once between a
    watch's two locks (where *others* is asked)."""
    FakeIngest.instances.clear()
    pool = DvrPool(tmp_path / "disk", 60.0, 10 ** 9, ingest_factory=FakeIngest, min_free=0)
    asked: list[str] = []
    hook: dict = {}

    def others(_source: str) -> int:
        f = hook.pop("between", None)
        if f is not None:
            f()
        return 0

    def check(_source: str, stream: str, _url: str, _urls: list[str]):
        asked.append(stream)
        return rs.Busy(rs.VPN, "no VPN up") if hook.get("vpn_down") else None
    r = rs.Restreamer(lambda: pool, lambda _s: 1, lambda: 4, others=others, check=check)
    return r, pool, asked, hook


@pytest.mark.parametrize("gone", ["at_once", "failed", "grace"])
def test_a_channel_gone_between_the_locks_is_checked_before_it_is_opened_anew(tmp_path, gone):
    # A device joins a channel that streams - nothing asked of the box or
    # the guards (VPN, tuners, scheme) - but it goes before the second lock:
    # its device ends at once, its connection fails, its grace runs out. The
    # connection opened in its place is checked first: refused here.
    r, pool, asked, hook = _checked_restream(tmp_path)
    try:
        a = r.watch("p1", "1", URL.format(1), "a", "One", kept=True)
        assert asked == ["1"]
        hook["vpn_down"] = True
        n = len(FakeIngest.instances)
        if gone == "at_once":
            hook["between"] = lambda: r.leave(a, at_once=True)
        elif gone == "failed":
            hook["between"] = lambda: setattr(a.channel.session.ingest, "state", "failed")
        else:
            r.leave(a)                      # in its grace: still there to join

            def ran_out() -> None:
                r.grace = 0.0
                r.housekeep()
            hook["between"] = ran_out
        with pytest.raises(rs.Busy) as e:
            r.watch("p1", "1", URL.format(1), "b", "One", kept=True)
        assert e.value.reason == rs.VPN and asked == ["1", "1"]
        assert len(FakeIngest.instances) == n, "no connection opened unchecked"
        hook["vpn_down"] = False
        b = r.watch("p1", "1", URL.format(1), "b", "One", kept=True)
        assert not b.gone and asked == ["1", "1", "1"]
    finally:
        _close(r, pool)


def test_a_channel_that_stays_is_joined_without_asking_the_box(tmp_path):
    r, pool, asked, hook = _checked_restream(tmp_path)
    try:
        a = r.watch("p1", "1", URL.format(1), "a", "One", kept=True)
        hook["vpn_down"] = True
        b = r.watch("p1", "1", URL.format(1), "b", "One", kept=True)
        assert b.channel is a.channel and asked == ["1"] and _open() == 1
    finally:
        _close(r, pool)


def test_a_device_letting_go_at_once_never_drops_what_the_app_reads(tmp_path):
    # ?at_once=1 lets a channel go now only when nothing else reads it: the
    # player watching it, or a recording, keeps it the restream's - in its
    # grace, joined again by the next device without a new connection.
    r, pool, _told = _restream(tmp_path, None, limit=1)
    try:
        a = r.watch("p1", "1", URL.format(1), "a", "One", kept=True)
        s = a.channel.session
        pool.adopt(s)                       # the window plays it
        r.leave(a, at_once=True)
        assert not a.channel.closed and not s.frozen and _open() == 1
        b = r.watch("p1", "1", URL.format(1), "b", "One", kept=True)
        assert b.channel is a.channel and _open() == 1
        r.leave(b)
        pool.release(s)
        c = r.watch("p1", "2", URL.format(2), "c", "Two", kept=True)
        t = c.channel.session
        for _ in range(3):
            t.store.append(PKT)
        rec = t.record(str(tmp_path / "x.ts"))
        r.leave(c, at_once=True)            # a recording reads it
        assert not c.channel.closed and not t.frozen
        d = r.watch("p1", "2", URL.format(2), "d", "Two", kept=True)
        assert d.channel is c.channel
        rec.stop()
    finally:
        _close(r, pool)


def test_a_channel_that_fails_as_it_is_joined_is_checked_before_it_is_opened_anew(tmp_path):
    # L3: whether a connection of its own is opened is decided once, under
    # the lock where it is opened: a channel whose connection gives up on
    # the ingest's thread just as the second lock is taken is asked of the
    # box and the guards first - never dropped and opened unchecked.
    r, pool, asked, hook = _checked_restream(tmp_path)
    try:
        a = r.watch("p1", "1", URL.format(1), "a", "One", kept=True)
        hook["vpn_down"] = True
        n = len(FakeIngest.instances)
        real = r._join

        def join(*args, **kw):
            a.channel.session.ingest.state = "failed"   # the ingest thread, now
            return real(*args, **kw)
        r._join = join
        with pytest.raises(rs.Busy) as e:
            r.watch("p1", "1", URL.format(1), "b", "One", kept=True)
        assert e.value.reason == rs.VPN and asked == ["1", "1"]
        assert len(FakeIngest.instances) == n, "no connection opened unchecked"
        r._join = real
        hook["vpn_down"] = False
        b = r.watch("p1", "1", URL.format(1), "b", "One", kept=True)
        assert not b.gone and asked == ["1", "1", "1"] and len(FakeIngest.instances) == n + 1
    finally:
        _close(r, pool)


def test_the_app_s_session_is_joined_unasked_and_checked_once_it_ended(tmp_path):
    # T1: the app's own session to join (its player, a recording) needs no
    # box nor guard - nothing more is opened; one that gives up just as it
    # is joined is no session to join: the box and the guards asked first.
    r, pool, asked, hook = _checked_restream(tmp_path)
    try:
        app = pool.open(URL.format(1), "srv:" + rs.channel_key("p1", "1"), source="p1")
        r._app_session = lambda s, i: app if i == "1" else None
        hook["vpn_down"] = True
        n = len(FakeIngest.instances)
        a = r.watch("p1", "1", URL.format(1), "a", "One", kept=True)
        assert a.channel.session is app and asked == [] and len(FakeIngest.instances) == n
        r.leave(a, at_once=True)
        real = r._join

        def join(*args, **kw):
            app.ingest.state = "failed"     # its connection gave up, now
            return real(*args, **kw)
        r._join = join
        with pytest.raises(rs.Busy) as e:
            r.watch("p1", "1", URL.format(1), "b", "One", kept=True)
        assert e.value.reason == rs.VPN and asked == ["1"]
        assert len(FakeIngest.instances) == n, "no connection opened unchecked"
    finally:
        _close(r, pool)


def test_three_tries_that_could_not_be_counted_are_never_a_full_account(tmp_path):
    # N2: a watch whose every try met a change between its two looks counted
    # nothing - said as such, never as every connection of the account in
    # use; a full account is still said as one.
    FakeIngest.instances.clear()
    pool = DvrPool(tmp_path / "disk", 60.0, 10 ** 9, ingest_factory=FakeIngest, min_free=0)
    bump = [True]

    def others(_s: str) -> int:
        if bump[0]:
            with r._lock:
                r._epoch += 1           # the app took or let go a connection meanwhile
        return 0
    r = rs.Restreamer(lambda: pool, lambda _s: 1, lambda: 4, others=others)
    try:
        with pytest.raises(rs.Busy) as e:
            r.watch("p1", "1", URL.format(1), "a", "One", kept=True)
        assert e.value.reason == rs.TUNERS and not e.value.account
        assert e.value.detail == "its connections could not be counted"
        assert len(FakeIngest.instances) == 0
        bump[0] = False
        a = r.watch("p1", "1", URL.format(1), "a", "One", kept=True)
        with pytest.raises(rs.Busy) as e:
            r.watch("p1", "2", URL.format(2), "b", "Two", kept=True)
        assert e.value.account and e.value.detail == "all tuners in use"
        r.leave(a)
    finally:
        _close(r, pool)


def test_stopping_while_a_viewer_waits_for_the_window_opens_nothing(tmp_path):
    r, pool, _ = _restream(tmp_path, None)

    def counting(source):
        r.close()
        return 0
    r._others = counting
    try:
        with pytest.raises(rs.Busy) as error:
            r.watch("p1", "1", URL.format(1), "TV")
        assert error.value.reason == rs.STOPPING
        assert not FakeIngest.instances and r.in_use() == 0
    finally:
        _close(r, pool)


def test_two_box_queries_cannot_both_claim_the_last_free_tuner(tmp_path):
    r, pool, _ = _restream(tmp_path, None)
    asked = []

    def check(source, stream, url, urls):
        asked.append((stream, urls))
        if len(asked) == 1:
            r.watch("p1", "2", URL.format(2), "TV")
        return rs.Busy(rs.BOX) if urls else None
    r._check = check
    try:
        with pytest.raises(rs.Busy) as error:
            r.watch("p1", "1", URL.format(1), "Phone")
        assert error.value.reason == rs.BOX
        assert asked[-1] == ("1", [URL.format(2)])
        assert _open() == 1 and r.urls("p1") == [URL.format(2)]
    finally:
        _close(r, pool)


@pytest.mark.parametrize("joined", [False, True])
def test_box_switch_can_release_its_tuner_unless_a_viewer_joins(tmp_path, joined):
    r, pool, _ = _restream(tmp_path, None)
    old = r.watch("p1", "1", URL.format(1), "TV")

    def check(source, stream, url, urls):
        if urls:
            return rs.Busy(rs.BOX)
        if joined:
            r.watch("p1", "1", URL.format(1), "Phone")
        return None
    r._check = check
    try:
        if joined:
            with pytest.raises(rs.Busy) as error:
                r.watch("p1", "2", URL.format(2), "TV", replacing=old)
            assert error.value.reason == rs.BOX
            assert len(old.channel.viewers) == 2 and r.urls("p1") == [URL.format(1)]
        else:
            r.watch("p1", "2", URL.format(2), "TV", replacing=old)
            assert r.urls("p1") == [URL.format(2)] and old.channel.closed
        assert _open() == 1
    finally:
        _close(r, pool)


def test_the_host_is_told_before_the_server_opens_a_connection_of_its_own(tmp_path):
    """before_open: a channel nobody streams yet and a file a device reads -
    never a channel joined (no connection more), never in the stream's way
    when the host fails."""
    r, pool, _told = _restream(tmp_path, None)
    told: list[str] = []
    r._before_open = told.append
    try:
        a = r.watch("p1", "1", URL.format(1), "192.168.1.30")
        assert told == ["p1"] and _open() == 1, "told before the connection"
        b = r.watch("p1", "1", URL.format(1), "192.168.1.31")
        assert told == ["p1"], "joined: nothing opens"
        h = r.hold("p1", "A film", "192.168.1.32", lambda: None)
        assert told == ["p1", "p1"]
        r.let_go_of(h)

        def broken(_source):
            raise TimeoutError("the window is busy")
        r._before_open = broken
        c = r.watch("p1", "2", URL.format(2), "192.168.1.33")
        assert not c.gone and _open() == 2
        for v in (a, b, c):
            r.leave(v)
    finally:
        _close(r, pool)
