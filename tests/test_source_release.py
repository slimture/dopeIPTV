"""Releasing a dead stream must never count a request to stop as a closed connection."""
from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from dopeiptv.core import dvr_session, net_bridge, net_route
from dopeiptv.core.dvr_ingest import Ingest, wait_until
from dopeiptv.core.dvr_pool import DvrPool
from dopeiptv.media.dvr_player import DvrPlayerMixin
from dopeiptv.ui.source_release import capture


class Core(dict):
    def __init__(self):
        super().__init__({"http-proxy": "", "stream-record": ""})
        self.idle_active = True
        self.path = None
        self.eof_reached = None
        self.calls = []

    def command(self, what):
        self.calls.append(what)    # Completion arrives later.


class Player(DvrPlayerMixin):
    def __init__(self):
        self._play_gen = 7
        self._stopping = False
        self.current_url = None
        core = Core()
        self.video = SimpleNamespace(mpv=core, set_blank=core.calls.append)

    def stop(self):
        pytest.fail("the user's Stop would also cancel the pending switch")


def test_direct_file_and_its_bridge_both_have_to_finish(monkeypatch):
    p = Player()
    m = p.video.mpv
    bridge = SimpleNamespace(_up=None, busy=1)
    m["http-proxy"] = "local"
    monkeypatch.setattr(net_bridge, "bridge_at", lambda addr: bridge if addr == "local" else None)
    m.idle_active, m.path, m.eof_reached = False, "old", True
    guard = capture(p)
    assert guard and not guard.ready() and not m.calls
    assert guard.begin() and not guard.begin()
    assert m.calls == [True, "stop"]
    assert not guard.ready()
    m.idle_active = True
    assert not guard.ready()
    m.path = None
    assert not guard.ready()
    bridge.busy = 0
    assert guard.ready()
    m["http-proxy"] = ""
    assert not guard.ready()


def test_direct_idle_no_stop_and_recheck_generation():
    p = Player()
    guard = capture(p)
    assert guard and guard.begin() and guard.ready() and not p.video.mpv.calls
    p._play_gen += 1
    assert not guard.ready()


def test_an_old_buffer_is_still_draining_after_a_fast_channel_change():
    p = Player()
    reader = SimpleNamespace(alive=True)
    old = SimpleNamespace(ingest=SimpleNamespace(alive=False), _draining=reader)
    p._dvr_pool = SimpleNamespace(shared=False, sessions=[old])
    guard = capture(p)
    assert guard and guard.begin() and not guard.ready()
    reader.alive = None
    assert not guard.ready()
    reader.alive = False
    assert guard.ready()
    p._dvr_pool = None
    assert not guard.ready()


@pytest.mark.parametrize("reason", ["core", "stop", "stream", "record", "relay", "shared", "proxy", "unknown"])
def test_unsafe_or_changed_player_never_stopped(reason):
    p = Player()
    m = p.video.mpv
    guard = capture(p)
    assert guard
    if reason == "core":
        p.video.mpv = Core()
    elif reason == "stop":
        p._stopping = True
    elif reason == "stream":
        m.idle_active, m.path, m.eof_reached = False, "still playing", False
    elif reason == "record":
        m["stream-record"] = "recording.ts"
    elif reason == "relay":
        p._hook_one_way = True
    elif reason == "shared":
        p._dvr_pool = SimpleNamespace(shared=True)
    elif reason == "proxy":
        m["http-proxy"] = "http://unverified.invalid"
    else:
        del m["stream-record"]
    assert not guard.begin() and not guard.ready()
    assert not m.calls and not p.video.mpv.calls
    if reason != "core":
        assert capture(p) is None


def test_external_proxy_cannot_confirm_release(monkeypatch):
    p = Player()
    monkeypatch.setenv("http_proxy", "http://unverified.invalid")
    assert capture(p) is None
    p.video.mpv["http-proxy"] = "local"
    monkeypatch.setattr(net_bridge, "bridge_at", lambda address: SimpleNamespace(_up=object(), busy=0))
    assert capture(p) is None


def test_dvr_waits_for_the_actual_reader_even_after_freeze(tmp_path, monkeypatch):
    # Real pool and session, no sockets. Hold the old ingest open across
    # several polls and count both providers' connections together.
    monkeypatch.setattr(dvr_session, "LocalServer", lambda *_: SimpleNamespace(close=lambda: None))
    closed = threading.Event()
    counts = []

    class Reader:
        state = "failed"
        connections = 1
        alive = False
        _extras = None

        def __init__(self, url, store):
            self.url = url

        def start(self):
            self.alive = True
            counts.append((counts[-1] if counts else 0) + 1)

        def stop(self, wait=0):
            if self.alive and closed.wait(wait):
                counts.append(counts[-1] - 1)
                self.alive = False

        def join(self, wait):
            self.stop(wait)

    p = Player()
    pool = p._dvr_pool = DvrPool(tmp_path, 120, 10**8, ingest_factory=Reader, min_free=0)
    try:
        s = p._dvr = pool.open("http://a.invalid/live.ts", "live:7", source="a")
        for state in ("connecting", "streaming", "reconnecting"):
            s.ingest.state = state
            assert capture(p) is None
        s.ingest.state = "failed"
        guard = capture(p)
        s.hold("cast")
        assert guard and not guard.begin() and capture(p) is None
        s.let_go("cast")
        guard = capture(p)
        assert guard and guard.begin() and p._dvr is None and s.frozen
        assert not guard.ready() and counts == [1]
        closed.set()
        assert wait_until(guard.ready, 2)
        assert counts == [1, 0]
        pool.open("http://b.invalid/live.ts", "live:7", source="b")
        assert counts == [1, 0, 1] and not guard.ready()
    finally:
        closed.set()
        pool.close_all(wait=3)


@pytest.mark.parametrize("route", ["dvr", "direct", "bridge"])
def test_real_mpv_finishes_the_first_provider_before_opening_the_second(route, tmp_path, monkeypatch):
    """Keep A open until a frame is available, then fail all its retries."""
    for key in ("no_proxy", "NO_PROXY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(net_bridge, "_bridges", type(net_bridge._bridges)())
    monkeypatch.setattr(Ingest, "BACKOFF", 0.01)
    # Pad the test clip with null packets to exceed Ingest.GOOD_BYTES.
    clip = (Path(__file__).parent / "data" / "tiny.ts").read_bytes()
    clip += (b"\x47\x1f\xff\x10" + b"\xff" * 184) * 1800
    gate = threading.Event()
    lock = threading.Lock()
    requests, counts = [], [0]

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):  # noqa: N802 - http.server's method
            with lock:
                counts.append(counts[-1] + 1)
                requests.append(self.path)
                first = len(requests) == 1
            try:
                if self.path == "/a.ts" and not first:
                    self.send_error(503)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "video/mp2t")
                self.end_headers()
                self.wfile.write(clip)
                self.wfile.flush()
                if first:
                    gate.wait(10)
            finally:
                with lock:
                    counts.append(counts[-1] - 1)

    p = Player()
    try:
        import mpv
        m = p.video.mpv = mpv.MPV(config=False, vo="null", ao="null", ytdl=False,
                                  terminal=False, idle=True, keep_open="yes", speed=6)
    except Exception as e:
        pytest.skip(f"libmpv unavailable: {e}")
    server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    pool = bridge = None
    try:
        url = base + "/a.ts"
        if route == "dvr":
            pool = p._dvr_pool = DvrPool(tmp_path, 120, 10**8, min_free=0)
            s = p._dvr = pool.open(url, "live:7", source="a", reconnects=True)
            url = s.live_url()
        if route == "bridge":
            bridge = net_bridge.bridge_for(net_route.INACTIVE)
            m["http-proxy"] = bridge.address
        m.play(url)
        assert wait_until(lambda: m.width is not None, 6)
        assert capture(p) is None and requests == ["/a.ts"]
        gate.set()
        assert wait_until(lambda: m.eof_reached is True or m.idle_active is True, 8)
        if pool:
            # mpv can exhaust its buffered clip while the DVR is still
            # trying A. Its EOF is not the final upstream failure.
            assert wait_until(lambda: s.state == "failed", 6)
            assert requests.count("/a.ts") == 1 + Ingest.MAX_FAILURES
        if bridge:
            assert bridge.served > 0
        guard = capture(p)
        assert guard and guard.begin() and wait_until(guard.ready, 5)
        assert counts[-1] == 0
        m.play(base + "/b.ts")
        assert wait_until(lambda: "/b.ts" in requests, 5)
        assert max(counts) == 1
    finally:
        gate.set()
        m.terminate()
        if pool:
            pool.close_all(wait=3)
        if bridge:
            bridge.close()
        server.shutdown()
        server.server_close()
