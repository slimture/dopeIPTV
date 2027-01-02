"""A converter whose playlist no TV reads any more ends by itself, and one
that fills the disk stops (providers/cast_bridge._unread, _disk_full): a TV
stopped with its own remote left it holding the provider's connection for as
long as the app ran. A paused TV is never taken for one that has gone."""
from __future__ import annotations

import http.client
import os
import threading
import time
from types import SimpleNamespace as NS

import pytest

from dopeiptv.core import recording
from dopeiptv.providers import cast_bridge as cb


class Proc:
    def __init__(self) -> None:
        self.ended = threading.Event()

    def poll(self):
        return 0 if self.ended.is_set() else None

    def terminate(self) -> None:
        self.ended.set()

    kill = terminate

    def wait(self, timeout=None) -> int:
        return 0


@pytest.fixture
def run(monkeypatch, tmp_path):
    """A bridge serving a feed's playlist, its converter a stand-in."""
    monkeypatch.setattr(cb, "cast_cache_dir", lambda: str(tmp_path))
    monkeypatch.setattr(cb, "WATCH_EVERY", 0.02)
    monkeypatch.setattr(cb, "lan_address", lambda *_a: "127.0.0.1")
    b = cb.CastBridge()
    b.UNREAD_IDLE_S, b.UNREAD_S = 0.3, 1.2
    b.state = "PLAYING/None"
    b.receiver_state = lambda: b.state
    feed = NS(kind="archive", closed=False, detach=lambda: None)
    feed.close = lambda: setattr(feed, "closed", True)
    b.start("http://192.0.2.9/a.ts", ["h264"], feed=feed, receiver="127.0.0.1")
    proc = Proc()
    b._procs.append(proc)
    b.proc, b.piece = proc, feed
    yield b
    b.stop()


def _until(what, seconds=10.0) -> float:
    began = time.monotonic()
    while not what():
        assert time.monotonic() - began < seconds
        time.sleep(0.005)
    return time.monotonic() - began


def test_a_tv_that_stopped_is_noticed(run):
    run.state = "IDLE/CANCELLED"
    _until(run.proc.ended.is_set)
    _until(lambda: run.path is None)
    assert run.piece.closed                 # what the feed held is let go


def test_a_tv_unplugged_while_it_played_is_noticed_later(run):
    assert _until(run.proc.ended.is_set) >= 1.0


def test_a_paused_tv_is_left_alone_however_long(run):
    run.state = "PAUSED/None"
    run.asked_at -= 3600.0
    assert not run._unread()
    # Going on, it has all its time again.
    run.state = "PLAYING/None"
    assert not run._unread()
    run.state = "IDLE/None"
    assert not run._unread()


def test_a_slow_tv_that_still_asks_is_left_alone(run):
    host, port = run._server.server_address
    os.makedirs(run.hls_dir, exist_ok=True)
    with open(f"{run.hls_dir}/seg00001.ts", "wb") as f:
        f.write(b"x" * 188)
    run.hls_started = True
    end = time.monotonic() + 2.0
    while time.monotonic() < end:
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        c.request("GET", run.prefix + "seg00001.ts")
        assert c.getresponse().read() == b"x" * 188
        c.close()
        time.sleep(0.4)
    assert not run.proc.ended.is_set() and run.path


def test_a_nearly_full_disk_stops_the_converter_not_the_picture(run, monkeypatch):
    monkeypatch.setattr(cb.shutil, "disk_usage",
                        lambda p: NS(free=recording.DISK_FLOOR - 1, total=1, used=1))
    _until(run.proc.ended.is_set)
    assert run.path and run._server is not None      # what is there is still served
    assert run.spawn() is None                       # and nothing more is made


def test_the_chromecast_s_state_is_what_it_goes_by():
    from dopeiptv.providers.chromecast import ChromecastManager
    m = ChromecastManager()
    m.state = "PAUSED/None"
    assert m.bridge.receiver_state() == "PAUSED/None"
