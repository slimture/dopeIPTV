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
        assert disk_session.private, "marked: never kept once let go"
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
        pool._refused["srv:" + rs.channel_key("p1", "2")] = ("a web page", time.monotonic())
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
        pool._refused["srv:" + rs.channel_key("p1", "2")] = ("a web page", time.monotonic())
        with pytest.raises(rs.Busy) as e:
            r.watch("p1", "2", URL.format(2), "c", "Two", kept=True, replacing=old)
        assert e.value.reason == rs.NO_DATA
        assert not r.viewer_gone(old), "the session goes on"
        assert old.channel is not first and old.channel.stream == "1"
        assert first.moved is old.channel and old in old.channel.viewers
        assert old.channel.session.streaming and r.in_use() == 1 and _open() == 1
        # Sending again: the new one opens in its place, the old is off.
        pool._refused.clear()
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
        assert s.private and not s.memory_cap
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
