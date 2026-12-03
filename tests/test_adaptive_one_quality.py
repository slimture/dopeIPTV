"""An adaptive channel read by a program the app starts fetches one picture
quality (core/manifest_pick.py through the bridge, core/net_bridge.py): a
recording of an HLS channel whose variants each carry their sound fetched
two of them - the best picture's and the first sound's -, and server mode's
copy every variant, each picture copied into it. The pick never holds back
a stream that is no manifest: a TS channel read through an alias comes on
at once."""

from __future__ import annotations

import base64
import os
import shutil
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import pytest

from dopeiptv.core import dest_guard, manifest_pick, net_bridge
from dopeiptv.core.hls_cap import Cap
from dopeiptv.core.net_route import Route

MASTER = b"""#EXTM3U
#EXT-X-STREAM-INF:BANDWIDTH=900000,RESOLUTION=640x360
v/360.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=6000000,RESOLUTION=1920x1080
v/1080.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=3000000,RESOLUTION=1280x720
v/720.m3u8
"""


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY",
              "no_proxy", "NO_PROXY"):
        monkeypatch.delenv(k, raising=False)
    dest_guard.forget_names()
    yield
    dest_guard.forget_names()


def _variants(body: bytes) -> list[str]:
    return [ln for ln in body.decode().splitlines() if ln and not ln.startswith("#")]


def test_the_picker_takes_the_best_unless_a_cap_says_otherwise():
    assert _variants(manifest_pick.picker()(MASTER)) == ["v/1080.m3u8"]
    assert _variants(manifest_pick.picker(Cap(height=720))(MASTER)) == ["v/720.m3u8"]
    assert manifest_pick.picker()(b"\x47" * 376) is None


def test_what_begins_as_no_manifest_is_told_at_once():
    assert net_bridge._not_a_manifest(b"\x47\x40\x11\x10" + b"\xff" * 30)
    assert not net_bridge._not_a_manifest(b"\xef\xbb\xbf\r\n  #EXTM3U\n#EXT-X-VERSION:3\n")
    assert not net_bridge._not_a_manifest(b"<?xml version='1.0'?><MPD>")
    assert not net_bridge._not_a_manifest(b"\x47\x40")              # too few to tell
    assert not net_bridge._not_a_manifest(b" " * 200)
    # Chunked: the first chunk's size line is not the answer's.
    assert not net_bridge._not_a_manifest(b"64\r\n<?xml version='1.0'?><MPD>", chunked=True)
    assert net_bridge._not_a_manifest(b"bc\r\n\x47\x40\x11\x10" + b"\xff" * 30, chunked=True)
    assert not net_bridge._not_a_manifest(b"64", chunked=True)          # not told yet


def test_a_ts_channel_read_through_an_alias_that_picks_comes_on_at_once():
    # A live TS channel: no length, never ending. The pick waits for a
    # manifest whole; a stream's own bytes are handed on as they come.
    release = threading.Event()

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def log_message(self, *_a):
            pass

        def do_GET(self):  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Type", "video/mp2t")
            self.end_headers()
            self.wfile.write(b"\x47\x40\x00\x10" + b"\xff" * 184)
            self.wfile.flush()
            release.wait(20)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    b = net_bridge.Bridge(Route())
    try:
        alias = b.alias(f"http://127.0.0.1:{httpd.server_address[1]}/live/u/p/1.ts",
                        pick=manifest_pick.picker())
        word = base64.b64encode(f"{net_bridge.USER}:{b.secret}".encode()).decode()
        req = (f"GET {alias} HTTP/1.1\r\nHost: {urlsplit(alias).netloc}\r\n"
               f"Proxy-Authorization: Basic {word}\r\nUser-Agent: Lavf\r\n\r\n")
        got = b""
        with socket.create_connection(("127.0.0.1", b.port), timeout=5) as s:
            s.sendall(req.encode())
            start = time.monotonic()
            while b"\x47\x40\x00\x10" not in got:
                chunk = s.recv(65536)
                assert chunk, got
                got += chunk
            # The server still holds the connection open: nothing waited for it.
            assert time.monotonic() - start < 4
            assert not release.is_set()
    finally:
        release.set()
        b.close()
        httpd.shutdown()
        httpd.server_close()


# -- for real --------------------------------------------------------------------

_REAL = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
                           reason="needs ffmpeg and ffprobe")


def _make_hls(folder) -> None:
    # Two variants, each carrying its own sound in its segments - as an
    # IPTV channel's HLS usually does.
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error",
         "-f", "lavfi", "-i", "testsrc=size=640x360:rate=25",
         "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-t", "8",
         "-map", "0:v", "-map", "1:a", "-map", "0:v", "-map", "1:a", "-pix_fmt", "yuv420p",
         "-c:v", "libx264", "-preset", "ultrafast", "-g", "25",
         "-b:v:0", "150k", "-s:v:0", "320x180", "-b:v:1", "600k",
         "-c:a", "aac", "-b:a", "64k", "-f", "hls", "-hls_time", "1",
         "-hls_playlist_type", "vod", "-hls_segment_filename", str(folder / "v%v/seg%03d.ts"),
         "-master_pl_name", "chan.m3u8", "-var_stream_map", "v:0,a:0 v:1,a:1",
         str(folder / "v%v/index.m3u8")], check=True, timeout=60)


def _serve(folder):
    asked: list[str] = []

    class H(SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=str(folder), **kw)

        def log_message(self, *_a):
            pass

        def do_GET(self):  # noqa: N802
            asked.append(self.path)
            super().do_GET()

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, asked


def _pictures(path: str) -> list[str]:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v",
                          "-show_entries", "stream=width,height", "-of", "csv=p=0", path],
                         capture_output=True, text=True, timeout=30).stdout
    return sorted({ln for ln in out.split() if ln})


@pytest.fixture
def hls(tmp_path):
    try:
        _make_hls(tmp_path)
    except (subprocess.CalledProcessError, OSError, subprocess.TimeoutExpired) as e:
        pytest.skip(f"this ffmpeg cannot make an HLS stream ({e})")
    httpd, asked = _serve(tmp_path)
    yield f"http://127.0.0.1:{httpd.server_address[1]}/chan.m3u8", asked
    httpd.shutdown()
    httpd.server_close()


@_REAL
def test_a_recording_of_an_hls_channel_fetches_the_best_variant_alone(hls, tmp_path):
    from PyQt6.QtCore import QSettings

    from dopeiptv.core import recording
    url, asked = hls
    s = QSettings("dopeIPTV-test", "onequality")
    s.clear()
    out = tmp_path / "rec"
    out.mkdir()
    s.setValue("recordings_dir", str(out))
    rm = recording.RecordingManager(s)
    if rm.recorder()[0] != "ffmpeg":
        pytest.skip("the recorder here is not ffmpeg")
    j = {"id": "q", "url": url, "title": "Q", "stop": None, "status": "scheduled",
         "start": time.time()}
    rm.jobs = [j]
    try:
        rm._spawn(j)
        assert j.get("status") == "recording", j
        deadline = time.monotonic() + 30
        while j["proc"].poll() is None and time.monotonic() < deadline:
            time.sleep(0.1)
    finally:
        rm._stop_proc(j)
        rm._let_go(j)
        s.clear()
    assert any(p.startswith("/v1/seg") for p in asked), asked
    assert not any(p.startswith("/v0/") for p in asked), asked
    assert _pictures(j["path"]) == ["640,360"]


@_REAL
def test_server_modes_copy_of_an_hls_channel_is_the_best_variant_alone(hls, tmp_path):
    from dopeiptv.core import restream
    from dopeiptv.core.recording import RecordingManager
    url, asked = hls
    resp = restream.ffmpeg_opener(RecordingManager.ffmpeg(), None)(url)
    copy = tmp_path / "copy.ts"
    try:
        with open(copy, "wb") as f:
            for chunk in resp.iter_content(65536):
                f.write(chunk)
                if os.path.getsize(copy) > 400_000:
                    break
    finally:
        resp.close()
    assert any(p.startswith("/v1/seg") for p in asked), asked
    assert not any(p.startswith("/v0/") for p in asked), asked
    assert _pictures(str(copy)) == ["640,360"]
