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


# -- the person's own address: tried once more through yt-dlp ------------------------

_PLAYER = r"""
import json, os, sys, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings
tmp = tempfile.mkdtemp()
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tmp)
from PyQt6.QtWidgets import QApplication
app = QApplication.instance() or QApplication([])
from dopeiptv.media.embedded import EmbeddedPlayer


class Core(dict):
    def __init__(self):
        super().__init__()
        object.__setattr__(self, "loads", [])

    def __getattr__(self, name):
        return None

    def __setattr__(self, name, value):
        object.__setattr__(self, name, value)

    def command(self, *a):
        if a and a[0] == "loadfile":
            self.loads.append(a[1])

    def play(self, url):
        self.loads.append(url)


p = EmbeddedPlayer()
p.video.mpv = core = Core()
p.has_ytdl_hook = lambda: True
p._dvr_start = lambda url, key=None: None
errors = []
p.playback_error.connect(errors.append)
out = {}
url = "http://192.0.2.5/watch/something"
# The person's own address that does not load: once through yt-dlp.
p.ytdl_next()
p.play(url, "x", own_buffer=False, outside=True)
p._on_playback_error("unrecognized file format")
out["own"] = {"last": core.loads[-1], "errors": list(errors), "current": p.current_url}
p._on_playback_error("loading failed")
out["own_again"] = {"errors": list(errors), "ytdl": core.loads.count("ytdl://" + url)}
errors.clear(); core.loads.clear()
# A source's channel: not armed.
p.play("http://192.0.2.1/live/u/p/1.ts", "One")
p._on_playback_error("loading failed")
out["source"] = {"errors": list(errors), "loads": list(core.loads)}
errors.clear(); core.loads.clear()
# Armed, but the stream loaded and failed later.
p.ytdl_next()
p.play("http://192.0.2.5/x.ts", "x", own_buffer=False, outside=True)
p._ao_loaded = True
p._on_playback_error("connection lost")
out["loaded"] = {"errors": list(errors), "loads": list(core.loads)}
errors.clear(); core.loads.clear()
# One-shot: the next play is not armed.
p.play("http://192.0.2.5/x.ts", "x", own_buffer=False, outside=True)
p._on_playback_error("loading failed")
out["next"] = {"errors": list(errors), "loads": list(core.loads)}
p.video.mpv = None
print("RESULT" + json.dumps(out), flush=True)
os._exit(0)
"""


@pytest.fixture(scope="module")
def player_said():
    pytest.importorskip("PyQt6.QtWidgets")
    import subprocess
    import sys
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    got = subprocess.run([sys.executable, "-c", _PLAYER], cwd=str(root), env=env,
                         capture_output=True, text=True, timeout=120)
    line = next((ln for ln in got.stdout.splitlines() if ln.startswith("RESULT")), None)
    assert line, got.stdout[-2000:] + got.stderr[-3000:]
    return json.loads(line[6:])


def test_an_address_opened_by_hand_that_does_not_load_goes_once_through_yt_dlp(player_said):
    url = "http://192.0.2.5/watch/something"
    own = player_said["own"]
    assert own["last"] == "ytdl://" + url and own["errors"] == [] and own["current"] == url
    again = player_said["own_again"]
    assert again["errors"] == ["loading failed"] and again["ytdl"] == 1   # once: then said


def test_never_for_a_sources_address_or_one_that_loaded(player_said):
    for case in ("source", "loaded", "next"):
        got = player_said[case]
        assert len(got["errors"]) == 1, (case, got)
        assert not any(str(x).startswith("ytdl://") for x in got["loads"]), (case, got)


def test_whose_word_arms_it():
    """The window arms it for the person's own address alone: Open
    address, --play, a link let play - and that address's reconnect -, not
    the remote API's, a channel or a web page."""
    pytest.importorskip("PyQt6.QtWidgets")
    from types import SimpleNamespace

    from dopeiptv.ui.main_window import MainWindow
    from dopeiptv.ui.mw_commands import _CommandsMixin

    armed: list = []
    started: list = []
    host = SimpleNamespace(_cmd_make_way=lambda: None, _play_web=lambda *a: None,
                           _start_playback=lambda *a, **k: started.append(a[0]),
                           player=SimpleNamespace(ytdl_next=lambda: armed.append(1)))
    url = "http://192.0.2.5/stream"
    _CommandsMixin._play_address(host, url)
    assert host._own_word == url and started == [url]
    MainWindow._ytdl_arm(host, url, "live", False)
    assert armed == [1]
    MainWindow._ytdl_arm(host, url, "live", True)               # a source's channel
    MainWindow._ytdl_arm(host, "http://other/x", "live", False)
    MainWindow._ytdl_arm(host, url, "web", False)
    assert armed == [1]
    host._remote_asks = True                                   # the remote API asks
    _CommandsMixin._play_address(host, url)
    assert host._own_word == ""
    MainWindow._ytdl_arm(host, url, "live", False)
    assert armed == [1]
