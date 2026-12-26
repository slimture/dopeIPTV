"""The app's rewind buffer gives its provider up: what it held plays out, and
that is the end of the stream, said at once - the app's reconnect, the next
source or the home server's fallback waits for that word. The player itself
asks a server again for as long as it takes, and the buffer's has nothing
more to give."""
from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from dopeiptv.media.dvr_player import DvrPlayerMixin
from tests.own_player import CLIP, playing_core, plays, until


@pytest.fixture
def buffer():
    """The buffer's own server: the clip once, then nothing there."""
    clip, asked = open(CLIP, "rb").read(), []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):  # noqa: N802 - http.server's method
            asked.append(self.path)
            if len(asked) > 1:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "video/mp2t")
            self.end_headers()
            self.wfile.write(clip)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield SimpleNamespace(base=f"http://127.0.0.1:{httpd.server_address[1]}/key/", asked=asked)
    httpd.shutdown()
    httpd.server_close()


@pytest.mark.parametrize("keep_open", ["yes", "no"])
def test_what_it_held_plays_out_and_that_is_the_end(buffer, keep_open):
    session = SimpleNamespace(key="live:1", trouble=0, state="streaming")
    core = playing_core(keep_open=keep_open)
    try:
        owner = SimpleNamespace(video=SimpleNamespace(mpv=core))
        url = DvrPlayerMixin._dvr_named(owner, session, buffer.base + "live.ts")
        core.play(url)
        assert plays(core)
        ended = lambda: core.eof_reached is True or core.path is None       # noqa: E731
        # Its provider may come back: asked again, and no end said.
        assert until(lambda: len(buffer.asked) > 1 and core["paused-for-cache"], 10)
        time.sleep(1.0)
        assert not ended()
        session.state = "failed"
        assert until(ended, 3), "an end is said once nothing more comes"
    finally:
        core.terminate()


def test_a_buffer_given_up_before_the_first_picture_is_a_start_that_failed(buffer):
    session = SimpleNamespace(key="live:1", trouble=0, state="failed")
    buffer.asked.append("taken")            # nothing there from the start
    core = playing_core(keep_open="yes")
    ends: list = []
    core.event_callback("end-file")(lambda e: ends.append(e.data.reason))
    try:
        owner = SimpleNamespace(video=SimpleNamespace(mpv=core))
        core.play(DvrPlayerMixin._dvr_named(owner, session, buffer.base + "live.ts"))
        assert until(lambda: ends, 5) and ends == [4]
    finally:
        core.terminate()
