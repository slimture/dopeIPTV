"""What the app reads itself for a recording - a DVB tuner's channel -,
handed to the recorder on its input (core/recording.Feed), and a stream the
recorder reads over a connection of its own."""
from __future__ import annotations

import http.server
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from dopeiptv.core import own_convert, recording
from tests.own_player import CLIP, app_player, needs_player, no_program


def _ts_packets(n: int) -> bytes:
    pkt = bytes([0x47, 0x1F, 0xFF, 0x10]) + b"\xff" * 184      # null packets
    return pkt * n


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True


def _serve(body: bytes, ctype: str, chunks: int = 1, pause: float = 0.0):
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.server.paths.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            step = max(1, len(body) // chunks)
            for i in range(0, len(body), step):
                try:
                    self.wfile.write(body[i:i + step])
                    self.wfile.flush()
                except OSError:
                    return
                if pause:
                    time.sleep(pause)

        def log_message(self, *_a):
            pass

    srv = _Server(("127.0.0.1", 0), H)
    srv.paths = []
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


class _Proc:
    """A recorder that reads its input into memory."""

    def __init__(self):
        r, w = os.pipe()
        self.stdin = os.fdopen(w, "wb", buffering=0)
        self._r = os.fdopen(r, "rb")
        self.got = bytearray()
        self._t = threading.Thread(target=self._read, daemon=True)
        self._t.start()

    def _read(self):
        while True:
            b = self._r.read(65536)
            if not b:
                return
            self.got += b

    def done(self):
        self._t.join(5)
        return bytes(self.got)


def _open_plain(url, **kw):
    from dopeiptv.core.dvr_ingest import open_for
    return open_for(None, url, **kw)


def test_the_feed_hands_the_stream_over_on_the_recorders_input():
    body = _ts_packets(4000)
    srv = _serve(body, "video/mp2t", chunks=8)
    try:
        url = f"http://127.0.0.1:{srv.server_port}/live/user/secretpass/1.ts"
        proc = _Proc()
        feed = recording.Feed(proc, url, None, live=False, opener=_open_plain)
        feed.start()
        feed._thread.join(15)
        assert not feed.alive
        assert proc.done() == body
        assert srv.paths == ["/live/user/secretpass/1.ts"]
    finally:
        srv.shutdown()


def test_the_feed_loads_nothing_beside_its_connection():
    """requests loaded beside the connection's own thread loading it:
    "deadlock detected", and nothing was recorded."""
    code = ("import sys\n"
            "from dopeiptv.core import recording\n"
            "recording.Feed(None, 'http://127.0.0.1:9/1.ts', None, opener=lambda *a, **k: None)\n"
            "print('requests.exceptions' in sys.modules)\n")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == "False", out.stdout + out.stderr[-1500:]


@needs_player
def test_a_stream_is_recorded_whole(tmp_path, monkeypatch):
    body = Path(CLIP).read_bytes()
    srv = _serve(body, "video/mp2t", chunks=6, pause=0.05)
    app_player(monkeypatch)
    started = no_program(monkeypatch)
    try:
        from PyQt6.QtCore import QSettings
        s = QSettings("dopeIPTV-test", "recfeed")
        s.clear()
        s.setValue("recordings_dir", str(tmp_path / "rec"))
        rm = recording.RecordingManager(s)
        url = f"http://127.0.0.1:{srv.server_port}/timeshift/user/secretpass/60/x/1.ts"
        j = {"id": "a", "url": url, "title": "Feed test", "stop": None,
             "status": "scheduled", "start": time.time()}
        rm._spawn(j)
        assert j["status"] == "recording", j.get("error")
        assert j["proc"].wait(30) == 0, j["proc"].error
        got, whole = own_convert.look(j["path"]), own_convert.look(CLIP)
        assert got is not None and whole is not None
        assert got[0].seconds == pytest.approx(whole[0].seconds, abs=0.5)
        assert [t.codec for t in got[1]] == [t.codec for t in whole[1]]
        assert started == []
    finally:
        srv.shutdown()
