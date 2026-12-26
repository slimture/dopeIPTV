"""What the player opens by itself after the address the app handed it. A
channel's address may answer with a playlist, and mpv opened its entries over
rtsp, rtmp, mmsh, gopher... - past the bridge, and past every look the app
takes at a source's addresses (an outside review of 1.7.3). The app's own
player follows http and https entries alone, through the bridge it is given
(tests/test_no_proxy_player.py: whatever no_proxy says), and never a file of
this computer. Tried with the real player against servers on this computer.
What the app says each core opens (media/open_guard.py) is kept beside it."""
from __future__ import annotations

import http.server
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from dopeiptv.media import open_guard
from dopeiptv.media.open_guard import Opened
from tests.own_player import CLIP, needs_player, playing_core

INTERNET_SRC = {"_kind": "xtream", "_server": "http://provider.example:8080"}
CHANNEL = "http://provider.example:8080/live/u/p/1.ts"


def test_what_the_player_says_it_opens():
    class Core:
        pass
    c = Core()
    open_guard.expect(c, CHANNEL, INTERNET_SRC)
    assert open_guard.expected(c) == Opened(CHANNEL, INTERNET_SRC, False)
    open_guard.expect(c, "ytdl://x", None, web=True)
    assert open_guard.expected(c) == Opened("ytdl://x", None, True)
    key = id(c)
    del c
    assert key not in open_guard._expected


def test_the_apps_own_reopen_of_the_rewind_buffer_keeps_whose_stream_it_is():
    """The rewind buffer's next run on its server here, loaded by the app
    (DvrPlayerMixin._dvr_open) for an internet source's channel."""
    from types import SimpleNamespace

    from dopeiptv.media.dvr_player import DvrPlayerMixin

    class Core:
        def __init__(self):
            self.played: list[str] = []

        def play(self, url):
            self.played.append(url)
    first = "http://127.0.0.1:41000/dvr/TOKEN/live.ts?seg=1"
    later = "http://127.0.0.1:41000/dvr/TOKEN/live.ts?seg=7"
    core = Core()
    open_guard.expect(core, first, INTERNET_SRC)
    seg = SimpleNamespace(t0=100.0, seq=7)
    session = SimpleNamespace(url_for=lambda s: later if s is seg else first)
    me = SimpleNamespace(_dvr=session, video=SimpleNamespace(mpv=core), _user_paused=True)
    DvrPlayerMixin._dvr_open(me, seg)
    assert core.played == [later]
    assert open_guard.expected(core) == Opened(later, INTERNET_SRC, False)


def test_collecting_an_old_player_during_expect_does_not_deadlock():
    # A blocked finalizer would hang the entire test worker.
    subprocess.run([sys.executable, "-c", """
import gc
from dopeiptv.media import open_guard
class Core:
    pass

gc.disable()
old = Core()
old.loop = old
key = id(old)
open_guard.expect(old, "old")
del old
init = open_guard.Opened
def collect(*args):
    gc.collect()
    return init(*args)

open_guard.Opened = collect
new = Core()
open_guard.expect(new, "new")
assert key not in open_guard._expected
assert open_guard.expected(new).address == "new"
"""], timeout=15, check=True)


# -- the real player ----------------------------------------------------------------

class _Victim:
    """A service on this computer nobody was to reach through the player."""

    def __init__(self) -> None:
        self.got: list[bytes] = []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            c.settimeout(2)
            try:
                self.got.append(c.recv(300) or b"(connected)")
            except OSError:
                self.got.append(b"(connected)")
            c.close()

    def close(self) -> None:
        self.sock.close()


def _answers_with(body: bytes, kind: str = "audio/x-mpegurl"):
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_a):
            pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def _play(url: str, seconds: float = 8.0):
    """*url* on the real player until it has loaded or ended: the ends it
    told, whether it loaded, and whether a picture came."""
    core = playing_core()
    ends: list[int] = []
    loaded: list[int] = []

    def note(event):
        if event.event_id.value == 7:          # end-file
            ends.append(event.data.reason)
        elif event.event_id.value == 8:        # file-loaded
            loaded.append(1)
    core.register_event_callback(note)
    try:
        core.play(url)
        end = time.monotonic() + seconds
        while time.monotonic() < end and not ends and not loaded:
            time.sleep(0.05)
        time.sleep(0.5)
        return ends, bool(loaded), core.width is not None
    finally:
        core.terminate()


_LISTS = {"a plain list": "#EXTM3U\n#EXTINF:-1,x\n{}\n",
          "an HLS list": "#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:2,\n{}\n#EXT-X-ENDLIST\n",
          "a list of qualities": "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1000000\n{}\n"}


@needs_player
@pytest.mark.parametrize("kind", _LISTS)
@pytest.mark.parametrize("entry", ["mmsh://127.0.0.1:PORT/cgi-bin/reboot?now=1", "rtsp://127.0.0.1:PORT/x",
                                   "gopher://127.0.0.1:PORT/9/x%20y", "mmst://127.0.0.1:PORT/x",
                                   "rtmp://127.0.0.1:PORT/live/x", "srt://127.0.0.1:PORT",
                                   "tcp://127.0.0.1:PORT"])
def test_the_player_never_opens_what_a_channels_playlist_names_on_this_computer(entry, kind):
    """The review's own case: a channel answers with a playlist that names
    a port on this computer."""
    victim = _Victim()
    srv = _answers_with(_LISTS[kind].format(entry.replace("PORT", str(victim.port))).encode())
    try:
        ends, loaded, _picture = _play(f"http://127.0.0.1:{srv.server_port}/live/u/p/1.ts")
        assert victim.got == [], victim.got
        assert not loaded and ends == [4], ends               # its load failed: error
    finally:
        srv.shutdown()
        victim.close()


@needs_player
@pytest.mark.parametrize("kind", _LISTS)
@pytest.mark.parametrize("entry", [CLIP, "file://" + CLIP])
def test_a_channels_playlist_never_opens_a_file_of_this_computer(entry, kind):
    """A file there is and the player can play: it is not for want of one."""
    srv = _answers_with(_LISTS[kind].format(entry).encode())
    try:
        _ends, loaded, picture = _play(f"http://127.0.0.1:{srv.server_port}/live/u/p/1.ts", 3.0)
        assert not loaded and not picture
    finally:
        srv.shutdown()


@needs_player
def test_the_apps_own_address_and_an_http_entry_play():
    """What must still work, and what shows that the tests above would see
    an entry opened: a stream on this computer, as the rewind buffer's, the
    same one named by a channel's playlist, and a file of the person's."""
    with open(CLIP, "rb") as f:
        srv = _answers_with(f.read(), "video/mp2t")
    own = f"http://127.0.0.1:{srv.server_port}/live.ts"
    named = _answers_with(_LISTS["a plain list"].format(own).encode())
    try:
        for url in (own, f"http://127.0.0.1:{named.server_port}/live/u/p/1.ts", CLIP):
            ends, loaded, picture = _play(url)
            assert loaded and picture and 4 not in ends, url
    finally:
        srv.shutdown()
        named.shutdown()


@needs_player
def test_a_playlists_web_page_never_runs_yt_dlp(tmp_path, monkeypatch):
    fake = tmp_path / "bin"
    fake.mkdir()
    ran = tmp_path / "ran.txt"
    (fake / "yt-dlp").write_text(f"#!/bin/sh\necho \"$@\" >> {ran}\nexit 1\n", encoding="utf-8")
    os.chmod(fake / "yt-dlp", 0o700)
    monkeypatch.setenv("PATH", f"{fake}{os.pathsep}{os.environ.get('PATH', '')}")
    srv = _answers_with(b"#EXTM3U\n#EXTINF:-1,x\nytdl://https://www.youtube.com/watch?v=x\n")
    try:
        ends, loaded, _picture = _play(f"http://127.0.0.1:{srv.server_port}/live/u/p/1.ts")
        assert ends == [4] and not loaded
        assert not ran.exists()
    finally:
        srv.shutdown()


def test_the_mpv_recorder_never_reads_a_playlist_itself():
    src = Path(__file__).resolve().parent.parent / "dopeiptv" / "core" / "recording.py"
    assert '"--demuxer=lavf"' in src.read_text(encoding="utf-8")
