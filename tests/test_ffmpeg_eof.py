"""An HLS channel that never started (issue #83): FFmpeg's reconnect took the
ordinary end of an answer without a length for a dropped connection and asked
again, for ever (core/ffmpeg_eof.py). The real test plays from a server on
this computer that answers that way, with the player's own core."""
from __future__ import annotations

import http.server
import locale
import shutil
import subprocess
import threading
import time

import pytest

from dopeiptv.core import ffmpeg_eof
from dopeiptv.core.recording import RecordingManager
from dopeiptv.providers import airplay_bridge, cast_bridge

LIST = "http://tv.example/live/1.m3u8?token=a.ts"
STREAM = "http://tv.example/live/u/p/1.ts"


@pytest.mark.parametrize("version", ["9.1", "n9.1", "9.1.0", "n9.0.2-17-g2a571b6068-20260930",
                                     "8.1", "7.0.2-static", "6.1.1-3ubuntu5", "4.2.2"])
def test_the_versions_with_the_fault(version):
    assert ffmpeg_eof.faulty(version)
    assert ffmpeg_eof.off_for(LIST, version)
    assert not ffmpeg_eof.off_for(STREAM, version)


@pytest.mark.parametrize("version", ["9.0.3", "n9.0.3", "9.0.4", "9.1.1", "n9.2", "10.0",
                                     "N-129419-gf45a79f62", "git-2026-12-01", "", None])
def test_the_versions_without_it(version):
    assert not ffmpeg_eof.faulty(version)
    assert not ffmpeg_eof.off_for(LIST, version)


def test_only_a_network_playlist_is_an_hls_list():
    assert ffmpeg_eof.is_hls("https://tv.example/MASTER.M3U8")
    for other in (STREAM, "/home/me/list.m3u8", "file:///list.m3u8", "rtsp://h/x.m3u8",
                  "http://h/get.php?type=m3u8", "http://[bad/x.m3u8", ""):
        assert not ffmpeg_eof.is_hls(other), other


@pytest.mark.parametrize("version, kept", [("9.1", False), ("9.0.3", True)])
def test_a_recording_and_a_cast(monkeypatch, version, kept):
    monkeypatch.setattr(ffmpeg_eof, "program_version", lambda _exe: version)
    monkeypatch.setattr(RecordingManager, "ffmpeg", staticmethod(lambda: "/x/ffmpeg"))
    monkeypatch.setattr(cast_bridge, "ffmpeg_path", lambda: "/x/ffmpeg")
    monkeypatch.setattr(airplay_bridge, "ffmpeg_path", lambda: "/x/ffmpeg")
    for options in (RecordingManager._input_options, cast_bridge._input_options,
                    lambda url: airplay_bridge.input_options(url, "UA")):
        assert ("-reconnect" in options(LIST)) is kept
        assert "-user_agent" in options(LIST)
        assert "-reconnect" in options(STREAM)


def test_a_plain_stream_never_asks_the_program(monkeypatch):
    def asked(_exe):
        raise AssertionError("ffmpeg was started")
    monkeypatch.setattr(ffmpeg_eof, "program_version", asked)
    assert ffmpeg_eof.program_reconnects(STREAM, "/x/ffmpeg")
    assert ffmpeg_eof.program_reconnects(LIST, None)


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
def server(tmp_path):
    exe = shutil.which("ffmpeg")
    if not exe:
        pytest.skip("no ffmpeg here")
    made = tmp_path / "s.ts"
    done = subprocess.run([exe, "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x90:r=25",
                           "-t", "2", "-c:v", "mpeg2video", "-f", "mpegts", str(made)],
                          capture_output=True, timeout=60)
    if done.returncode:
        pytest.skip("this ffmpeg makes no test stream")
    handler = type("H", (_NoLength,), {"segment": made.read_bytes(), "asked": 0})
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", handler
    srv.shutdown()
    srv.server_close()


def _core():
    pytest.importorskip("mpv")
    from dopeiptv.media import video_surface as vs

    class Owner:
        EXTRA_OPTS: dict = {}
        variant_picker = False
        _settings = None
    try:
        locale.setlocale(locale.LC_NUMERIC, "C")
        core = vs.build_core(Owner())
    except Exception as e:
        pytest.skip(f"no libmpv core here: {e}")
    core["vo"] = "null"
    core["ao"] = "null"
    return core


def test_the_channel_starts(server):
    base, handler = server
    core = _core()
    try:
        before = dict(core["demuxer-lavf-o"])
        assert before["reconnect"] == "1"
        core.play(base + "/master.m3u8")
        end = time.monotonic() + 15
        while time.monotonic() < end and not (core.time_pos or 0) > 0.2:
            time.sleep(0.05)
        assert (core.time_pos or 0) > 0.2, f"never started, {handler.asked} requests"
        assert handler.asked < 20
        if ffmpeg_eof.faulty(core.ffmpeg_version):
            assert core["demuxer-lavf-o"]["reconnect"] == "0"
            assert core["demuxer-lavf-o"]["reconnect_on_network_error"] == "1"
        # For that file alone: the next stream has the app's own again.
        core.play(base + "/0.ts")
        end = time.monotonic() + 15
        while time.monotonic() < end and not str(core.path or "").endswith("/0.ts"):
            time.sleep(0.05)
        time.sleep(0.3)
        assert dict(core["demuxer-lavf-o"]) == before
    finally:
        core.terminate()
