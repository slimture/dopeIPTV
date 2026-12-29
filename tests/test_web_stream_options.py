"""A web page through yt-dlp opens with options of its own, for that file alone."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys

import pytest

from dopeiptv.media.embedded import load_with_options
from tests.own_player import CLIP, playing_core, until
from tests.test_nerd import Recorder

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _asked_as(server, path: str) -> str:
    return next((r["headers"].get("user-agent", "") for r in server.requests if r["path"] == path), "")


def _started(core, url: str) -> None:
    """*url* is what plays, past its start."""
    assert until(lambda: core.path == url and core.time_pos is not None, 10), (url, core.path)


def test_a_files_own_options_are_that_files_alone():
    """The player opens the web file with them - told here by who asks, which
    the server sees - and the next stream, and the core itself, as before."""
    server, core = Recorder(), playing_core(keep_open="yes")
    base = f"http://127.0.0.1:{server.port}"
    try:
        core["user-agent"] = "Own/1"
        for n in range(3):
            load_with_options(core, f"{base}/web{n}.ts", {"user-agent": "Web/1"})
            _started(core, f"{base}/web{n}.ts")
            assert core["user-agent"] == "Own/1"
            core.play(f"{base}/own{n}.ts")
            _started(core, f"{base}/own{n}.ts")
            assert _asked_as(server, f"/web{n}.ts") == "Web/1" and _asked_as(server, f"/own{n}.ts") == "Own/1"
    finally:
        core.terminate()
        server.httpd.shutdown()


def test_what_the_next_stream_sets_holds_once_the_web_file_has_ended():
    """What is written before the next stream opens is what it opens with:
    nothing of the web file's end puts an older value back over it."""
    from dopeiptv.media.embedded import end_file_options
    server, core = Recorder(), playing_core(keep_open="yes")
    base = f"http://127.0.0.1:{server.port}"
    try:
        for n in range(4):
            core["user-agent"] = "Before/1"
            load_with_options(core, f"{base}/web{n}.ts", {"user-agent": "Web/1"})
            _started(core, f"{base}/web{n}.ts")
            if n % 2:                                   # ended first, as play() does - or not
                assert end_file_options(core) and core.path is None
            core["user-agent"] = f"Next/{n}"
            core.play(f"{base}/next{n}.ts")
            _started(core, f"{base}/next{n}.ts")
            assert _asked_as(server, f"/next{n}.ts") == f"Next/{n}" == core["user-agent"]
        # Nothing loaded (a web page that failed, or Stop): nothing to wait for.
        core.command("stop")
        assert until(lambda: core.path is None, 5)
        assert end_file_options(core, wait=0.0)
    finally:
        core.terminate()
        server.httpd.shutdown()


_PLAYER_CHILD = r"""
import os, sys, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tempfile.mkdtemp())
from PyQt6.QtWidgets import QApplication
from dopeiptv.core import live_latency, nerd
from dopeiptv.media.embedded import EmbeddedPlayer

clips = iter(sys.argv[1:])
app = QApplication.instance() or QApplication([])
s = QSettings(os.path.join(tempfile.mkdtemp(), "s.ini"), QSettings.Format.IniFormat)
for k, v in {"nerd_enabled": "true", live_latency.KEY: "true", "live_rewind_minutes": 0}.items():
    s.setValue(k, v)
nerd.install(s)
p = EmbeddedPlayer(settings=s)
from tests.own_player import playing_core
m = p.video.mpv = playing_core(keep_open="yes")


def play(title, **kw):
    path = next(clips)
    assert p.play(path, title, **kw)
    end = time.monotonic() + 10
    while not (m.path == path and m.time_pos is not None):
        assert time.monotonic() < end, (title, m.path)
        time.sleep(0.01)


def low_latency():
    return m["max-behind"] == "2"


# A live channel straight from the provider: low latency.
play("Live", local_buffer=True)
assert low_latency(), m["max-behind"]
for _round in range(3):
    # A web page: none of it.
    play("Web", web=True)
    assert m["max-behind"] == "", m["max-behind"]
    # The live channel after it has its low latency again - and keeps it.
    play("Live", local_buffer=True)
    assert low_latency(), m["max-behind"]
    time.sleep(0.3)
    assert low_latency(), m["max-behind"]
# A film after a web page: no low latency.
play("Web", web=True)
play("Film")
assert m["max-behind"] == "", m["max-behind"]
print("WEB_THEN_LIVE_OK", flush=True)
m.terminate()
os._exit(0)
"""


def test_the_player_gives_the_stream_after_a_web_page_its_own_options(tmp_path):
    """EmbeddedPlayer.play on a real core: a live channel after a web page
    plays with Nerd's low latency, a film without."""
    pytest.importorskip("PyQt6.QtWidgets")
    clips = [str(shutil.copyfile(CLIP, tmp_path / f"{n}.ts")) for n in range(10)]
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    out = subprocess.run([sys.executable, "-c", _PLAYER_CHILD, *clips], cwd=_REPO_ROOT,
                         env=env, capture_output=True, text=True, timeout=180)
    assert "WEB_THEN_LIVE_OK" in out.stdout, out.stdout + out.stderr[-3000:]


def test_the_window_asks_for_it_only_for_a_web_page():
    from pathlib import Path
    src = (Path(__file__).resolve().parent.parent
           / "dopeiptv/ui/main_window.py").read_text()
    assert 'web=kind == "web"' in src
