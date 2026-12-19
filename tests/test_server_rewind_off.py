"""Server mode with rewind off: the window's live channel goes through the
server's buffer all the same, so a device asking for it joins the window's
one connection - in 2.0.0 the window played the provider straight and a
device on an account of one connection was refused.

A real EmbeddedPlayer in a child process, with a stand-in mpv and a
stand-in pool (no provider is asked): rewind off with server mode on reads
the channel from the pool and shows no rewind row; rewind off with server
mode off plays the provider's address as before; a DASH stream is never
read through it; a film never; and the pool, shared, is never set to keep
less than server mode asked for, whatever the rewind setting.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

_CHILD = r"""
import json, os, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings
tmp = tempfile.mkdtemp()
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tmp)
from PyQt6.QtWidgets import QApplication
app = QApplication.instance() or QApplication([])
from dopeiptv.media.embedded import EmbeddedPlayer

loaded = []


class FakeMpv(dict):
    def __getattr__(self, n):
        return None

    def __setattr__(self, n, v):
        object.__setattr__(self, n, v)

    def command(self, *a):
        if a[:1] == ("loadfile",):
            loaded.append(a[1])

    def play(self, url):
        loaded.append(url)


class Sess:
    def __init__(self, url):
        self.url, self.closed, self.origin, self.source = url, False, "o", ""

    def live_url(self):
        return "http://127.0.0.1:41000/live.ts?t=x"

    def mark_private(self):
        pass


class Pool:
    def __init__(self):
        self.shared, self.keeps, self.opened = False, [], []

    def configure(self, keep, most):
        self.keeps.append(keep)

    def open(self, url, key, source="", private=False, ingest_factory=None, reconnects=None):
        assert reconnects is True
        self.opened.append([url, key])
        return Sess(url)

    def release(self, session, stopped=False):
        pass

    def close_all(self, wait=0.0):
        pass


class Settings(dict):
    def value(self, k, default=None, type=None):
        return self.get(k, default)

    def setValue(self, k, v):
        self[k] = v


p = EmbeddedPlayer()
p.video.mpv = FakeMpv()
p._settings = Settings()
pool = Pool()
p._dvr_new_pool = lambda keep: pool
out = {}


def run(label, url, key, minutes, shared, **kw):
    loaded.clear()
    pool.opened.clear()
    pool.keeps.clear()
    p._settings.setValue("live_rewind_minutes", minutes)
    pool.shared = shared
    ok = p.play(url, label, 0.0, buffer_key=key, **kw)
    out[label] = {"ok": ok, "loaded": list(loaded), "opened": list(pool.opened),
                  "keeps": list(pool.keeps), "row": bool(p._local_buffer_enabled),
                  "expected": p.buffer_expected(url)}


got = p.dvr_pool_for_server(120.0)
out["same_pool"] = got is pool
run("off_shared", "http://192.0.2.1/live/u/p/1.ts", "live:1", 0, True, local_buffer=True)
run("off_alone", "http://192.0.2.1/live/u/p/2.ts", "live:2", 0, False, local_buffer=True)
run("dash", "http://192.0.2.1/live/u/p/3.mpd", "live:3", 0, True, local_buffer=True)
run("film", "http://192.0.2.1/movie/u/p/4.mp4", "movie:4", 0, True)
run("one_minute", "http://192.0.2.1/live/u/p/5.ts", "live:5", 1, True, local_buffer=True)
p.dvr_pool_for_server(0.0)          # watching through a home server asks with 0
run("after_zero", "http://192.0.2.1/live/u/p/6.ts", "live:6", 1, True, local_buffer=True)
run("long", "http://192.0.2.1/live/u/p/7.ts", "live:7", 30, True, local_buffer=True)
print("RESULT" + json.dumps(out), flush=True)
os._exit(0)
"""


@pytest.fixture(scope="module")
def got(tmp_path_factory):
    pytest.importorskip("PyQt6.QtWidgets")
    home = tmp_path_factory.mktemp("rewind-off")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    for var in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME",
                "XDG_RUNTIME_DIR"):
        (home / var.lower()).mkdir(mode=0o700)
        env[var] = str(home / var.lower())
    out = subprocess.run([sys.executable, "-c", _CHILD], cwd=str(ROOT), env=env,
                         capture_output=True, text=True, timeout=300)
    line = next((ln for ln in out.stdout.splitlines() if ln.startswith("RESULT")), None)
    assert line, out.stdout[-2000:] + out.stderr[-4000:]
    return json.loads(line[6:])


BUFFER = "http://127.0.0.1:41000/live.ts?t=x"


def test_rewind_off_with_server_mode_reads_the_channel_through_its_buffer(got):
    r = got["off_shared"]
    assert got["same_pool"] and r["ok"]
    assert r["opened"] == [["http://192.0.2.1/live/u/p/1.ts", "live:1"]]
    assert r["loaded"] == [BUFFER]
    # The server's minutes alone, and no rewind row for the person.
    assert r["keeps"] == [120.0] and not r["row"]
    # A device asking meanwhile is told a buffer is coming (app_coming).
    assert r["expected"]


def test_rewind_off_without_server_mode_plays_the_provider_as_before(got):
    r = got["off_alone"]
    assert r["ok"] and r["opened"] == [] and r["keeps"] == []
    assert r["loaded"] == ["http://192.0.2.1/live/u/p/2.ts"]
    assert not r["row"] and not r["expected"]


def test_a_stream_the_buffer_cannot_read_and_a_film_are_never_read_through_it(got):
    for label in ("dash", "film"):
        r = got[label]
        assert r["opened"] == [] and r["loaded"] and r["loaded"][0] != BUFFER, label
    # buffer_expected is asked of live channels alone (mw_server's app_coming).
    assert not got["dash"]["expected"]


def test_the_shared_pool_never_keeps_less_than_server_mode_asked(got):
    assert got["one_minute"]["keeps"] == [120.0] and got["one_minute"]["row"]
    assert got["after_zero"]["keeps"] == [120.0]
    assert got["long"]["keeps"] == [1800.0]
