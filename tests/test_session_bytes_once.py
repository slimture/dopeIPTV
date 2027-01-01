"""What a device gets of a channel through the home server is what the
provider sent, each packet once and in order: a provider starts a connection
with the seconds it holds, and a device that changes channel quickly - or
comes back to one - gets none of them twice."""
from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from tests import test_server_sessions as base
from tests.test_server_api import Client, _Conn, _pair

_names_forgotten = base._names_forgotten
#: Packets a second, and how many seconds a connection starts with.
RATE, BURST = 400, 6.0


def _packet(n: int) -> bytes:
    """Transport packet *n* of an hour-long count, audio with a PTS."""
    pts = n * 90000 // RATE
    stamp = bytes((0x21 | (pts >> 29 & 0xE), pts >> 22 & 0xFF, 1 | (pts >> 14 & 0xFE),
                   pts >> 7 & 0xFF, 1 | (pts << 1 & 0xFE)))
    body = b"\x00\x00\x01\xc0\x00\x00\x80\x80\x05" + stamp + n.to_bytes(8, "big")
    return (b"\x47\x41\x00" + bytes((0x10 | n & 15,)) + body).ljust(188, b"\xff")


@pytest.fixture
def numbered():
    """A live channel at every address, numbered by the clock."""
    began = time.monotonic() - 60

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Type", "video/mp2t")
            self.end_headers()
            n = int((time.monotonic() - began - BURST) * RATE)
            try:
                while True:
                    upto = int((time.monotonic() - began) * RATE)
                    self.wfile.write(b"".join(_packet(i) for i in range(n, upto)))
                    n = upto
                    time.sleep(0.05)
            except OSError:
                pass
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield SimpleNamespace(server_address=srv.server_address)
    srv.shutdown()
    srv.server_close()


def _numbers(api, path, seconds):
    c = Client(api)
    conn = _Conn(api.port, c.ctx, c.name)
    got, until = b"", time.monotonic() + seconds
    try:
        conn.request("GET", path)
        r = conn.getresponse()
        assert r.status == 200
        while time.monotonic() < until:
            got += r.read(188 * 40)
    finally:
        conn.close()
    return [int.from_bytes(got[i + 18:i + 26], "big")
            for i in range(0, len(got) // 188 * 188, 188)]


def test_each_packet_comes_once_however_the_channel_is_changed(numbered, tmp_path):
    home, api, _host, pool = base._start(tmp_path, numbered)
    try:
        token, _d = _pair(api, "watch")
        before = None
        for stream, seconds in (("1", 2.5), ("2", 0.6), ("3", 0.6), ("1", 2.5), ("2", 1.0)):
            status, _h, s = base._open(api, token, {"source": "p1", "stream": stream,
                                                    **({"replaces": before} if before else {})})
            assert status == 201, s
            before = s["session"]
            got = _numbers(api, f"/api/v1/sessions/{s['session']}/stream.ts?key={s['stream_key']}",
                           seconds)
            assert len(got) > RATE * seconds / 2
            twice = [b for a, b in zip(got, got[1:], strict=False) if b <= a]
            assert not twice, (stream, len(twice), twice[:3])
            print(stream, "first", got[0], "count", len(got),
                  "holes", sum(b != a + 1 for a, b in zip(got, got[1:], strict=False)))
    finally:
        api.stop()
        home.stop()
        pool.close_all(wait=2.0)
