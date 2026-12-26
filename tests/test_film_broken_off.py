"""A film whose provider goes away in the middle: the player gives up after a
while, and the core then stands at the place where it broke off, at its end -
the app opens it again there (ui/mw_title_drop.py). Said as an error, the
place was lost and nothing went on."""
from __future__ import annotations

import shutil
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from tests.own_player import needs_player, playing_core, plays, until

pytestmark = [needs_player, pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg for its clip")]


@pytest.fixture
def film(tmp_path):
    """A film of 60 s whose provider answers once, sends a tenth and is gone."""
    path = tmp_path / "film.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=25:duration=60",
                    "-c:v", "mpeg4", "-b:v", "300k", "-movflags", "+faststart", str(path)], check=True, timeout=60)
    data, down = path.read_bytes(), threading.Event()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):  # noqa: N802 - http.server's method
            self.close_connection = True
            if down.is_set():
                return
            asked = self.headers.get("Range")
            at = int(asked.partition("=")[2].partition("-")[0]) if asked else 0
            self.send_response(206 if asked else 200)
            if asked:
                self.send_header("Content-Range", f"bytes {at}-{len(data) - 1}/{len(data)}")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(len(data) - at))
            self.end_headers()
            self.wfile.write(data[at:at + len(data) // 10])
            down.set()

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}/film.mp4"
    httpd.shutdown()
    httpd.server_close()


def test_it_stands_where_it_broke_off(film):
    core = playing_core(keep_open="yes")
    ends: list = []
    core.event_callback("end-file")(lambda e: ends.append(e.data.reason))
    try:
        core.play(film)
        assert plays(core)
        assert until(lambda: core.eof_reached is True or ends, 60)
        assert core.eof_reached is True and not ends and core.pause
        at = core.time_pos
        assert 2 < at < 15 and core.duration > 55
        time.sleep(1.0)
        assert core.time_pos == at and core.eof_reached is True and not ends, "and stays there"
    finally:
        core.terminate()
