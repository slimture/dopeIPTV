"""A device asking for the channel the window has just tuned to (core/
restream's ``app_coming``, APP_WAIT): a moment after a zap the window's
item is the new channel's before its player has its rewind buffer, and a
device asking then was refused 409 connection_limit on a one-connection
account - or given a second connection where there was room. It now waits
for the window's buffer and joins it; a channel the window never buffers,
or one it is not opening, is answered as before, at once."""
from __future__ import annotations

import threading
import time

import pytest

from dopeiptv.core import restream as rs
from dopeiptv.core.dvr_pool import DvrPool
from tests.test_restream_sessions import URL, FakeIngest, _open


def _restream(tmp_path, app: list, coming: list, limit: int = 1):
    FakeIngest.instances.clear()
    pool = DvrPool(tmp_path / "disk", 60.0, 10 ** 9, ingest_factory=FakeIngest, min_free=0)
    asked: list = []

    def app_coming(source, stream):
        asked.append((source, stream))
        return coming[0] and stream == "1"
    # The window's player holds its connection once its buffer is there,
    # and while it is opening it (counted as the app's own: mw_connections).
    r = rs.Restreamer(lambda: pool, lambda _s: limit, lambda: 4,
                      app_session=lambda s, i: app[0] if i == "1" else None,
                      app_coming=app_coming, others=lambda _s: 1)
    return r, pool, asked


def _close(r, pool):
    r.close()
    pool.close_all(wait=2.0)


def test_a_join_waits_for_the_window_s_buffer_and_shares_it(tmp_path):
    app: list = [None]
    coming = [True]
    r, pool, asked = _restream(tmp_path, app, coming)
    r.APP_WAIT, r.APP_POLL = 3.0, 0.02

    def player_opens():
        time.sleep(0.3)
        app[0] = pool.open(URL.format(1), "live:1", source="p1")
    threading.Thread(target=player_opens, daemon=True).start()
    try:
        started = time.monotonic()
        v = r.watch("p1", "1", URL.format(1), "phone", "One", kept=True, device_id="dP")
        assert 0.2 < time.monotonic() - started < 2.5
        assert v.channel.joined_app and v.channel.session is app[0]
        assert _open() == 1, "the window's one connection, no second"
        assert ("p1", "1") in asked
    finally:
        _close(r, pool)


def test_a_strict_host_join_never_opens_a_channel_of_its_own(tmp_path):
    app: list = [None]
    r, pool, _asked = _restream(tmp_path, app, [False], limit=4)
    try:
        with pytest.raises(rs.Busy):
            r.watch("p1", "1", URL.format(1), "Mac", follow="host")
        assert _open() == 0
        app[0] = pool.open(URL.format(1), "live:1", source="p1")
        v = r.watch("p1", "1", URL.format(1), "Mac", follow="host")
        assert v.channel.joined_app and v.channel.session is app[0] and _open() == 1
    finally:
        _close(r, pool)


def test_nothing_coming_is_answered_at_once_as_before(tmp_path):
    app: list = [None]
    coming = [False]
    r, pool, _asked = _restream(tmp_path, app, coming)
    r.APP_WAIT = 3.0
    try:
        started = time.monotonic()
        with pytest.raises(rs.Busy) as e:
            r.watch("p1", "1", URL.format(1), "phone", "One", kept=True, device_id="dP")
        assert e.value.account and time.monotonic() - started < 1.0
        assert _open() == 0
    finally:
        _close(r, pool)


def test_a_buffer_that_never_comes_is_waited_for_a_moment_only(tmp_path):
    app: list = [None]
    coming = [True]
    r, pool, _asked = _restream(tmp_path, app, coming)
    r.APP_WAIT, r.APP_POLL = 0.4, 0.02
    try:
        started = time.monotonic()
        with pytest.raises(rs.Busy) as e:
            r.watch("p1", "1", URL.format(1), "phone", "One", kept=True, device_id="dP")
        assert e.value.account and 0.35 < time.monotonic() - started < 2.0
    finally:
        _close(r, pool)


def test_the_window_turning_away_meanwhile_ends_the_wait(tmp_path):
    app: list = [None]
    coming = [True]
    r, pool, _asked = _restream(tmp_path, app, coming)
    r.APP_WAIT, r.APP_POLL = 5.0, 0.02

    def turns_away():
        time.sleep(0.2)
        coming[0] = False
    threading.Thread(target=turns_away, daemon=True).start()
    try:
        started = time.monotonic()
        with pytest.raises(rs.Busy):
            r.watch("p1", "1", URL.format(1), "phone", "One", kept=True, device_id="dP")
        assert time.monotonic() - started < 2.0, "not the whole wait"
    finally:
        _close(r, pool)


def test_another_channel_is_not_waited_for(tmp_path):
    app: list = [None]
    coming = [True]
    r, pool, _asked = _restream(tmp_path, app, coming)
    r.APP_WAIT = 3.0
    try:
        started = time.monotonic()
        with pytest.raises(rs.Busy):
            r.watch("p1", "2", URL.format(2), "phone", "Two", kept=True, device_id="dP")
        assert time.monotonic() - started < 1.0
    finally:
        _close(r, pool)


def test_with_room_the_join_still_shares_rather_than_opening_a_second(tmp_path):
    app: list = [None]
    coming = [True]
    r, pool, _asked = _restream(tmp_path, app, coming, limit=2)
    r.APP_WAIT, r.APP_POLL = 3.0, 0.02

    def player_opens():
        time.sleep(0.2)
        app[0] = pool.open(URL.format(1), "live:1", source="p1")
    threading.Thread(target=player_opens, daemon=True).start()
    try:
        v = r.watch("p1", "1", URL.format(1), "phone", "One", kept=True, device_id="dP")
        assert v.channel.joined_app and _open() == 1
    finally:
        _close(r, pool)


def test_a_question_that_fails_is_asked_as_before(tmp_path):
    FakeIngest.instances.clear()
    pool = DvrPool(tmp_path / "disk", 60.0, 10 ** 9, ingest_factory=FakeIngest, min_free=0)

    def boom(_s, _i):
        raise RuntimeError("the window did not answer")
    r = rs.Restreamer(lambda: pool, lambda _s: 1, lambda: 4, app_coming=boom)
    try:
        v = r.watch("p1", "1", URL.format(1), "phone", "One", kept=True, device_id="dP")
        assert not v.channel.joined_app and _open() == 1
    finally:
        _close(r, pool)


# -- the window's side (ui/mw_server.py) -----------------------------------------------------

def _window(buffered=True):
    pytest.importorskip("PyQt6.QtWidgets")
    from dopeiptv.ui.mw_server import _WindowHost

    class Player:
        current_url = "http://provider.example/live/u/p/1.ts"
        _dvr = None

        def buffer_expected(self, url):
            return buffered

    class Win:
        def __init__(self):
            self.player = Player()
            self._playing_item = {"stream_id": 1}
            self._last_playback = {"kind": "live", "url": Player.current_url,
                                   "item": {"stream_id": 1}, "own_buffer": True}

        def _conn_player_source(self):
            return "p1"

        @staticmethod
        def _item_key(it):
            return it.get("stream_id")
    w = Win()
    return w, _WindowHost(w, None)


def test_the_window_says_a_buffer_is_coming_for_the_channel_it_tunes_to():
    w, host = _window()
    assert host.app_coming("p1", "1") is True
    assert host.own_session("p1", "1") is None, "not there yet: what the join waits for"
    assert host.app_coming("p1", "2") is False and host.app_coming("p2", "1") is False
    w._playing_item = None                       # stopped
    assert host.app_coming("p1", "1") is False
    w._playing_item = {"stream_id": 1}
    w._last_playback["own_buffer"] = False        # an address opened by hand
    assert host.app_coming("p1", "1") is False
    w._last_playback["own_buffer"] = True
    w._conn_dead = (w.player.current_url, 3)      # the player gave up on it
    assert host.app_coming("p1", "1") is False
    w._conn_dead = None
    w._last_playback["kind"] = "movie"
    assert host.app_coming("p1", "1") is False
    _w, never = _window(buffered=False)           # rewind off, DASH, encrypted
    assert never.app_coming("p1", "1") is False


def test_the_host_answer_says_shared_while_the_buffer_is_coming():
    pytest.importorskip("PyQt6.QtWidgets")
    from dopeiptv.ui.mw_server import _ServerMixin

    class Player:
        current_url = "http://x/1.ts"
        _paused = False

    coming = [True]

    class W(_ServerMixin):
        def __init__(self):
            self.player = Player()
            self._last_playback = {"kind": "live", "item": {"stream_id": 7}}
            self._home = type("Srv", (), {"host": type("H", (), {
                "own_session": staticmethod(lambda pid, sid: None),
                "app_coming": staticmethod(lambda pid, sid: coming[0])})()})()

        def _conn_player_source(self):
            return "p1"
    w = W()
    assert w._server_do("host_now", {})["playing"]["shared"] is True
    coming[0] = False
    assert w._server_do("host_now", {})["playing"]["shared"] is False
