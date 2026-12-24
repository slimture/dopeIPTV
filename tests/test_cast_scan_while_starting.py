"""A search for devices never takes one away from a cast that is starting."""
from __future__ import annotations

import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest

from dopeiptv.providers import chromecast as cc_mod


class Device:
    def __init__(self, name: str) -> None:
        self.name = name
        self.cast_info = SimpleNamespace(host="192.0.2.7")
        self.media_controller = SimpleNamespace()
        self.waiting, self.go = threading.Event(), threading.Event()
        self.gone = False

    def wait(self, timeout=None) -> None:
        self.waiting.set()
        self.go.wait(5)

    def disconnect(self, timeout=None) -> None:
        self.gone = True


@pytest.fixture
def manager(monkeypatch):
    searches: list = []

    def search(timeout=None):
        searches.append(1)
        return [Device("Living room")], SimpleNamespace(stop_discovery=lambda: None)

    monkeypatch.setattr(cc_mod, "_pc", lambda: SimpleNamespace(get_chromecasts=search))
    m = cc_mod.ChromecastManager()
    m.searches = searches
    monkeypatch.setattr(m, "_watch", lambda *a: None)
    return m


@pytest.mark.parametrize("fails", [False, True])
def test_a_search_leaves_the_device_a_cast_is_connecting_to(manager, monkeypatch, fails):
    def play(*a, **k):
        if fails:
            raise RuntimeError("no")
        return True

    monkeypatch.setattr(manager, "_play_and_verify", play)
    monkeypatch.setattr(cc_mod, "_resolve_redirects", lambda url: (url, "video/mp4"))
    assert manager.scan() == ["Living room"]
    device = manager.devices[0]
    out: list = []

    def cast() -> None:
        try:
            out.append(manager.cast("Living room", "http://192.0.2.1/a.mp4", "t"))
        except RuntimeError as e:
            out.append(str(e))

    t = threading.Thread(target=cast)
    t.start()
    assert device.waiting.wait(5)
    assert manager.scan() == ["Living room"]
    assert not device.gone and manager.devices == [device]
    device.go.set()
    t.join(5)
    assert out == (["no"] if fails else ["Living room"])
    # The cast begun, the next search is a real one again - round the device
    # it runs on; the cast over, that one is let go of too.
    manager.scan()
    assert len(manager.searches) == 2 and not device.gone and manager.active is device
    manager.stop()
    manager.scan()
    assert device.gone and len(manager.searches) == 3


def test_a_device_let_go_while_it_connects_is_no_crash():
    pytest.importorskip("pychromecast")
    code = """
import threading
from dopeiptv import app
from dopeiptv.core import report
told = []
report.notify_error = told.append
app._install_crash_hooks()
from pychromecast.error import PyChromecastStopped
def run(e):
    def f():
        raise e
    t = threading.Thread(target=f); t.start(); t.join()
run(PyChromecastStopped("stopped"))
assert not told, told
run(RuntimeError("real"))
assert len(told) == 1
"""
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
