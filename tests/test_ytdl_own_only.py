"""mpv's ytdl hook takes the person's own web page alone
(media/video_surface.YTDL_OWN_ONLY): libmpv's default ran it, as its "full
hook", on any http(s) address that failed to load - a provider's channel
that answers with no stream had yt-dlp fetch the address itself, past the
bridge, the guard and Nerd's route, with the person's own yt-dlp settings
(an outside review of 1.7.3). The address the app gives a web stream
(core/ytdlp.mpv_address: ytdl://...) still goes through it and plays. The
real tests run the player's own core with a stand-in yt-dlp that notes how
it was run."""
from __future__ import annotations

import http.server
import json
import locale
import os
import threading
import time

import pytest

from dopeiptv.media import open_guard


def _server(body: bytes, kind: str):
    seen: list[str] = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_a):
            pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, seen


@pytest.fixture
def ytdlp(tmp_path, monkeypatch):
    """A stand-in yt-dlp first on the PATH: notes its arguments in ran.txt
    and answers with *answer* (set by the test; none: it fails)."""
    if os.name != "posix":
        pytest.skip("a shell script stands in for yt-dlp")
    folder = tmp_path / "bin"
    folder.mkdir()
    ran = tmp_path / "ran.txt"
    answer = tmp_path / "answer.json"

    def write(info: dict | None) -> None:
        answer.write_text(json.dumps(info) if info else "", encoding="utf-8")
    write(None)
    (folder / "yt-dlp").write_text(
        f"#!/bin/sh\necho \"$@\" >> '{ran}'\n[ -s '{answer}' ] || exit 1\ncat '{answer}'\n",
        encoding="utf-8")
    os.chmod(folder / "yt-dlp", 0o700)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ.get('PATH', '')}")
    return ran, write


def _core():
    pytest.importorskip("PyQt6.QtWidgets")
    try:
        locale.setlocale(locale.LC_NUMERIC, "C")
        from dopeiptv.media import video_surface
        if video_surface._libmpv is None:
            pytest.skip("libmpv not available")
        core = video_surface._create_core()
    except Exception as e:     # no libmpv here: CI installs it, a dev box may not
        pytest.skip(f"libmpv not available: {e}")
    core["ao"] = "null"
    try:
        core.command("script-message-to", "ytdl_hook", "dopeiptv-probe")
    except Exception:
        core.terminate()
        pytest.skip("this libmpv has no ytdl hook (built without Lua)")
    return core


def _ends(core) -> list[int]:
    ends: list[int] = []
    core.register_event_callback(
        lambda e: ends.append(e.data.reason) if e.event_id.value == 7 else None)
    return ends


def test_a_sources_address_that_is_no_stream_is_never_handed_to_yt_dlp(ytdlp):
    """The review's own case: a provider's channel answers with a page."""
    ran, _write = ytdlp
    srv, seen = _server(b"<html><body>not a stream</body></html>", "text/html")
    core = _core()
    try:
        assert core["script-opts"].get("ytdl_hook-exclude") == "."
        ends = _ends(core)
        channel = f"http://127.0.0.1:{srv.server_port}/live/u/p/1.ts"
        open_guard.expect(core, channel, {"_kind": "xtream", "_server": "http://provider.example"})
        core.loadfile(channel)
        end = time.monotonic() + 10
        while time.monotonic() < end and not ends:
            time.sleep(0.05)
        time.sleep(1.0)
        assert seen and ends, (seen, ends)
        assert not ran.exists(), ran.read_text()
    finally:
        core.terminate()
        srv.shutdown()


def test_the_persons_own_web_stream_still_goes_through_the_hook(ytdlp):
    """Open address… with a YouTube page: the app hands mpv ytdl://<page>,
    the hook runs yt-dlp on the page and mpv opens what it answers."""
    ran, write = ytdlp
    srv, seen = _server(b"\x47" + b"\x1f\xff\x10" + b"\xff" * 184, "video/mp2t")
    media = f"http://127.0.0.1:{srv.server_port}/clip.ts"
    write({"url": media, "title": "A page", "extractor": "generic", "protocol": "http",
           "webpage_url": "https://www.youtube.com/watch?v=x"})
    core = _core()
    try:
        page = "ytdl://https://www.youtube.com/watch?v=x"
        open_guard.expect(core, page, None, web=True)
        core.command("loadfile", page, "replace")
        end = time.monotonic() + 15
        while time.monotonic() < end and not seen:
            time.sleep(0.05)
        assert ran.exists() and "-- https://www.youtube.com/watch?v=x" in ran.read_text()
        assert seen and set(seen) == {"/clip.ts"}, seen   # mpv opened what yt-dlp answered
    finally:
        core.terminate()
        srv.shutdown()


def test_the_persons_own_script_opts_keep_it():
    """A script-opts typed in Nerd's mpv options replaces the core's: the
    exclusion goes back on after it."""
    core = _core()
    try:
        core["script-opts"] = "osc-visibility=never"
        from dopeiptv.media import video_surface
        assert video_surface.keep_ytdl_to_own(core)
        opts = core["script-opts"]
        assert opts.get("ytdl_hook-exclude") == "." and opts.get("osc-visibility") == "never"
    finally:
        core.terminate()
