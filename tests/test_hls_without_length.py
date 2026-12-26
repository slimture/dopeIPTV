"""An HLS channel whose server answers without a length and without ranges,
and closes (issue #83): the end of such an answer is its end, never a dropped
connection to ask again for - the channel once never started."""
from __future__ import annotations

import http.server
import threading
from pathlib import Path

import pytest

from tests.own_player import CLIP, needs_player, playing_core, until


class _NoLength(http.server.BaseHTTPRequestHandler):
    """Answers without a length and without ranges, and closes."""

    segment = b""
    asked = 0

    def log_message(self, *_a):
        pass

    def do_GET(self):
        type(self).asked += 1
        body = self.segment
        if self.path.endswith(".m3u8"):
            body = b"#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:2\n" + b"".join(
                b"#EXTINF:2.0,\n/%d.ts\n" % n for n in range(3))
            if not self.path.startswith("/live"):
                body = b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=900000\n/live.m3u8\n"
        self.send_response(200)
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass


@pytest.fixture
def server():
    handler = type("H", (_NoLength,), {"segment": Path(CLIP).read_bytes(), "asked": 0})
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", handler
    srv.shutdown()
    srv.server_close()


@needs_player
def test_the_channel_starts(server):
    base, handler = server
    core = playing_core()
    try:
        core.play(base + "/master.m3u8")
        assert until(lambda: (core.time_pos or 0) > 0.2, 15), f"never started, {handler.asked} requests"
        assert handler.asked < 20
    finally:
        core.terminate()
