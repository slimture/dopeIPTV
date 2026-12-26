"""yt-dlp is for the person's own web page alone: libmpv's default ran it on
any http(s) address that failed to load - a provider's channel that answers
with no stream had yt-dlp fetch the address itself, past the bridge, the
guard and Nerd's route, with the person's own yt-dlp settings (an outside
review of 1.7.3). An address the person opened by hand is tried once through
it. The real test runs the player with a stand-in yt-dlp that notes how it
was run."""
from __future__ import annotations

import http.server
import json
import os
import threading
import time

import pytest

from dopeiptv.media import open_guard
from tests.own_player import playing_core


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


def _ends(core) -> list[int]:
    ends: list[int] = []
    core.register_event_callback(
        lambda e: ends.append(e.data.reason) if e.event_id.value == 7 else None)
    return ends


def test_a_sources_address_that_is_no_stream_is_never_handed_to_yt_dlp(ytdlp):
    """The review's own case: a provider's channel answers with a page."""
    ran, _write = ytdlp
    srv, seen = _server(b"<html><body>not a stream</body></html>", "text/html")
    core = playing_core()
    try:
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
# The same with a player that has no hook: the window is asked, once.
asked = []
p.has_ytdl_hook = lambda: False
for takes in (True, False):
    p.ytdl_ask = lambda u: asked.append(u) or takes
    p.ytdl_next()
    p.play(url, "x", own_buffer=False, outside=True)
    p._on_playback_error("unrecognized file format")
    out["asked_" + str(takes)] = {"errors": list(errors), "asked": list(asked),
                                  "ytdl": core.loads.count("ytdl://" + url)}
    errors.clear(); asked.clear(); core.loads.clear()
p.play("http://192.0.2.1/live/u/p/1.ts", "One")
p._on_playback_error("loading failed")
out["asked_source"] = {"errors": list(errors), "asked": list(asked), "ytdl": 0}
p.has_ytdl_hook = lambda: True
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


def test_a_player_without_the_hook_has_the_window_ask(player_said):
    url = "http://192.0.2.5/watch/something"
    assert player_said["asked_True"] == {"errors": [], "asked": [url], "ytdl": 0}
    # Nobody to ask (no yt-dlp here): what went wrong is said.
    assert player_said["asked_False"] == {"errors": ["unrecognized file format"], "asked": [url], "ytdl": 0}
    assert player_said["asked_source"] == {"errors": ["loading failed"], "asked": [], "ytdl": 0}


def test_the_window_tries_the_address_as_a_page_once_and_offers_no_download():
    qt = pytest.importorskip("PyQt6.QtWidgets")
    from types import SimpleNamespace

    from dopeiptv.ui.mw_webstreams import _WebStreamsMixin
    app = qt.QApplication.instance() or qt.QApplication([])
    url, played = "http://192.0.2.5/watch/something", []
    host = SimpleNamespace(_web_item=lambda u: {"url": u}, _ytdlp_found=lambda: object(),
                           _kids_may_play=lambda *_a: True, _play_web=lambda *a: played.append(a))
    assert _WebStreamsMixin._web_try_address(host, url)
    app.processEvents()
    assert played == [(url, None, {"url": url})]
    for no in ({"_ytdlp_found": lambda: None}, {"_kids_may_play": lambda *_a: False}):
        assert not _WebStreamsMixin._web_try_address(SimpleNamespace(**{**vars(host), **no}), url)
    app.processEvents()
    assert len(played) == 1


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
