"""An Apple TV's channel read from the app's rewind buffer, a little behind
live: the reserve it has when the provider sends in lumps, one connection to
the provider all the way, and the provider's own stream when it cannot be."""
from __future__ import annotations

import threading
import time
import types

import pytest

from dopeiptv.providers import airplay_bridge as ab
from dopeiptv.providers import cast_feed, cast_player
from dopeiptv.ui.mw_cast_moment import _CastMomentMixin
from tests.stand_in_player import hls, stand_in

player = pytest.fixture(stand_in)


@pytest.fixture(scope="module")
def qapp():
    from PyQt6.QtWidgets import QApplication
    yield QApplication.instance() or QApplication([])


class _Session:
    """A rewind buffer of *held* seconds, a segment each second."""

    def __init__(self, held: float) -> None:
        self.t1 = time.time()
        self.t0, self.holds = self.t1 - held, set()
        self.closed, self.streaming, self.state, self.source = False, True, "streaming", "a"
        self.url = "http://p.example.com/live/u/p/7.ts"

    def span(self):
        return self.t0, self.t1

    def segment_at(self, t):
        n = int(max(self.t0, min(t, self.t1)) - self.t0)
        return types.SimpleNamespace(seq=n, t0=self.t0 + n)

    def next_run_after(self, _t, _seq=None):
        return None

    def url_for(self, seg):
        return f"http://127.0.0.1:4321/tok/s/{seg.seq}.ts"

    def hold(self, who):
        self.holds.add(who)

    def let_go(self, who):
        self.holds.discard(who)


class _Window(_CastMomentMixin):
    def __init__(self, session) -> None:
        self.player = types.SimpleNamespace(_dvr=session)
        self._playing_key, self._cast_ctx = 7, {}

    def _item_key(self, it):
        return it.get("stream_id")


CTX = {"sid": 7, "item": {"stream_id": 7}}


def test_a_channel_begins_a_reserve_behind_live():
    session = _Session(300.0)
    feed = _Window(session)._cast_reserve_feed(dict(CTX))
    assert feed.live and feed.source is session and len(session.holds) == 1
    assert session.t1 - feed.first_wall == pytest.approx(_CastMomentMixin.CAST_RESERVE_S, abs=1.5)
    feed.close()
    assert not session.holds
    young = _Session(12.0)                          # all there is of a younger one
    feed = _Window(young)._cast_reserve_feed(dict(CTX))
    assert feed.first_wall == young.t0
    feed.close()


def test_what_the_buffer_cannot_give_is_the_providers():
    session = _Session(300.0)
    w = _Window(session)
    assert w._cast_reserve_feed(dict(CTX), {"index": 0}) is None        # a subtitle does not go along
    assert w._cast_reserve_feed({"sid": 8, "item": {"stream_id": 8}}) is None   # not what plays here
    assert w._cast_reserve_feed({"sid": None, "item": {"stream_id": 7}}) is None
    assert _Window(_Session(3.0))._cast_reserve_feed(dict(CTX)) is None
    session.streaming = False
    assert w._cast_reserve_feed(dict(CTX)) is None and not session.holds


def test_attached_again_it_begins_near_live_not_where_it_once_did(player):
    session = _Session(300.0)
    feed = _Window(session)._cast_reserve_feed(dict(CTX))
    was = feed.first_wall
    try:
        feed.attach()
        assert feed.first_wall == was
        session.t1 += 100
        real, time_now = time.time, time.time() + 100
        time.time = lambda: time_now
        try:
            feed.attach()
        finally:
            time.time = real
        assert feed.first_wall - was == pytest.approx(100, abs=2)
    finally:
        feed.close()


def test_the_apple_tv_gets_a_rolling_channel_told_to_begin_behind(player):
    player.make = [hls()]
    feed = _Window(_Session(60.0))._cast_reserve_feed(dict(CTX))
    b = ab.AirPlayBridge()
    try:
        b.start(ab.plan("", feed.first_url, ["h264", "aac"], live=True), feed=feed)
        run = next(r for r in player.runs if r.options["record-format"] == "hls")
        assert run.options["record-window"] == ab.LIVE_WINDOW_S // ab.LIVE_SEGMENT_S
        assert callable(run.source) and not b.made.from_start
    finally:
        b.stop()
    assert feed.closed
    said = cast_player.start_behind(b"#EXTM3U\n#EXT-X-VERSION:7\n", 18.0)
    assert said == b"#EXTM3U\n#EXT-X-START:TIME-OFFSET=-18.0\n#EXT-X-VERSION:7\n"
    assert cast_player.start_behind(said, 5.0) == said


def _made(folder, count, stop=threading.Event()):
    for n in range(folder.newest + 1, count):
        folder.put(f"main-{n:05d}.m4s", b"x", stop)
    folder.put("main.m3u8", b"#EXTM3U\n#EXT-X-TARGETDURATION:2\n" + b"".join(
        b"#EXTINF:2.0,\nmain-%05d.m4s\n" % n for n in range(count)), stop)


def _folder(tmp_path):
    folder = ab._Folder(str(tmp_path))
    folder.live, folder._lists, folder._leading = True, {"main.m3u8"}, "main"
    (tmp_path / ab.PLAYLIST).write_text("#EXTM3U\n")
    return folder


def test_a_channel_waits_a_moment_for_what_a_provider_gives_at_once(tmp_path, monkeypatch):
    folder = _folder(tmp_path)
    _made(folder, 2)
    assert not folder.reserved()
    _made(folder, 4)
    assert folder.begins() and not folder.reserved()
    monkeypatch.setattr(ab, "RESERVE_WAIT_S", 0.0)
    assert folder.reserved()                        # no more came: never held up for it
    monkeypatch.setattr(ab, "RESERVE_WAIT_S", 60.0)
    _made(folder, 9)
    assert folder.reserved()
    assert b"TIME-OFFSET=-18.0" in (tmp_path / "main.m3u8").read_bytes()


def test_the_log_says_how_the_reserve_stood(tmp_path):
    b = ab.AirPlayBridge()
    b.made = folder = _folder(tmp_path)
    _made(folder, 9)
    assert b.hand() == ""                           # the TV has not begun
    folder.asked("main-00005.m4s")
    assert b.hand().startswith("3 piece(s) made and not asked for")
    folder.from_start = True
    assert b.hand() == ""                           # a film


def test_the_buffer_the_cast_reads_is_one_connection(monkeypatch):
    from tests.test_conn_count import _window
    w = _window(limit=1)
    session = _Session(60.0)
    session.held_only_by = lambda _who: False
    w.player._dvr_pool = types.SimpleNamespace(sessions=[session])
    w._conn_casting = lambda: True
    feed = types.SimpleNamespace(live=True, source=session)
    w._cast_ctx = {"feed": feed, "source_id": "a", "row_source": session.url}
    assert [u.kind for u in w._conn_uses()] == ["cast"]
    feed.live = False
    assert sorted(u.kind for u in w._conn_uses()) == ["buffer", "cast"]


def _dialog(monkeypatch, airplay, feed):
    import dopeiptv.ui.cast_dialog as cc
    from PyQt6.QtWidgets import QListWidgetItem
    from tests.test_cast_dialog import _window
    order, sent = [], []
    win = _window()
    win.cast = types.SimpleNamespace(
        scan=lambda: [], is_airplay=lambda _n: airplay, touched=0,
        cast=lambda *a, **k: sent.append((a, k)) or a[0])
    win._cast_reserve_feed = lambda ctx, subs: order.append("reserve") or feed
    win._cast_drop_feed = lambda ending=False, ctx=None: order.append("drop") or ctx.pop("feed", None)
    win.stop_local_playback_for_cast = lambda: order.append("stop") or True
    ctx = {"sid": 7, "feed": None, "archive_from": None}
    dlg = cc.CastDialog(win, "http://p/live/u/pw/7.m3u8", "SVT1", probe=False, live=True, ctx=ctx)
    monkeypatch.setattr(dlg, "_send", lambda work, back: work())
    item = QListWidgetItem("TV")
    dlg.list.addItem(item)
    dlg.list.setCurrentItem(item)
    return dlg, ctx, order, sent


def test_only_an_apple_tv_reads_it_and_it_is_held_before_the_player_stops(qapp, monkeypatch):
    feed = object()
    dlg, ctx, order, sent = _dialog(monkeypatch, True, feed)
    dlg._cast()
    assert order == ["reserve", "stop"] and ctx["feed"] is feed
    assert sent[0][1]["feed"] is feed and sent[0][0][1] == "http://p/live/u/pw/7.m3u8"
    dlg, ctx, order, sent = _dialog(monkeypatch, False, feed)
    dlg._cast()
    assert order == ["stop"] and "feed" not in sent[0][1]


def test_a_moment_gone_back_to_is_live_on_an_apple_tv(qapp, monkeypatch):
    feed = object()
    dlg, ctx, order, sent = _dialog(monkeypatch, True, feed)
    ctx.update(feed=object(), archive_from="then")
    dlg._cast()
    assert order == ["reserve", "stop", "drop"]
    assert ctx["feed"] is feed and ctx["archive_from"] is None and sent[0][1]["feed"] is feed


def test_nothing_from_the_buffer_is_the_providers_own_stream(monkeypatch):
    from dopeiptv.services import airplay_macos as am
    rx = am.AirPlayReceiver.__new__(am.AirPlayReceiver)
    began, closed = [], []
    feed = cast_feed.Feed(lambda m: ("http://127.0.0.1:9/t/s/1.ts", 0.0, m), 100.0, kind="rewind buffer",
                          on_close=lambda: closed.append(1), again=lambda: None)

    class Bridge:
        error, unfit, url = "nothing", "", "http://h/x/master.m3u8"
        available, running = staticmethod(lambda: True), staticmethod(lambda: False)
        why, high_tier = staticmethod(lambda: ""), staticmethod(lambda: False)
        written, shape = staticmethod(lambda: 7.0), staticmethod(lambda: "")

        def start(self, p, *_a, feed=None, **_k):
            began.append((p.url, feed))

        def wait_ready(self, **_k):
            return began[-1][1] is None

        def stop(self):
            if began and began[-1][1] is not None:
                began[-1][1].close()

    opened = []
    rx.__dict__.update(bridge=Bridge(), _found=None, _player=None, plan=None, active=None, _req={},
                       _generation=1, _seen={}, _seen_tracks={}, _external=False, preparing=False)
    for name, value in (("_open_blocking", lambda *a: opened.append(a[0])), ("_gui", lambda *_a: None),
                        ("_network", lambda _u: ("X", False)), ("_remember", lambda *_a: None)):
        rx.__dict__[name] = value
    monkeypatch.setattr(am, "SETTLE_S", 0.0)
    monkeypatch.setattr(am, "ZAP_SETTLE_S", 0.0)
    monkeypatch.setattr(am.ab, "firewall_blocks", lambda: False)
    url = "http://p/live/u/pw/7.ts"
    rx._ready({"url": url, "source": url, "codecs": ["h264", "aac"], "track": 0, "audio": None, "live": True,
               "start": 0.0, "duration": 0.0, "settle": False, "generation": 1, "feed": feed, "subs": None}, False)
    assert [f for _u, f in began] == [feed, None] and began[1][0] == url
    assert closed == [1] and opened == [Bridge.url] and rx._req["feed"] is None
