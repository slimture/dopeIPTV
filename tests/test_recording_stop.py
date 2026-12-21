"""Stop recording never waits for a slow recorder on the window's thread."""
from __future__ import annotations

import subprocess
import sys
import time
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication

from dopeiptv.core.recording import RecordingManager


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def rec(qapp, tmp_path):
    r = RecordingManager(QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat))
    r._timer.stop()
    yield r
    r._shut = True


def _recording(rec, tmp_path, slow):
    """A recorder that takes *slow* seconds to end once told to."""
    code = ("import signal, sys, time\n"
            f"signal.signal(signal.SIGTERM, lambda *a: (time.sleep({slow}), sys.exit(0)))\n"
            "print('up', flush=True)\n"
            "time.sleep(60)\n")
    proc = subprocess.Popen([sys.executable, "-I", "-c", code], stdout=subprocess.PIPE)
    proc.stdout.readline()
    path = tmp_path / "r.ts"
    path.write_bytes(b"G" * 188)
    stops: list[int] = []
    j = {"id": "r", "title": "R", "url": "http://p.example/1.ts", "start": time.time() - 9,
         "stop": time.time() + 900, "status": "recording", "path": str(path), "error": "",
         "proc": proc, "_own": True, "_feed": SimpleNamespace(
             stop=lambda: stops.append(1), alive=True, ingest=SimpleNamespace(state="stopped"))}
    rec.jobs.append(j)
    return j, stops


def test_a_slow_recorder_does_not_hold_the_window(qapp, rec, tmp_path):
    j, stops = _recording(rec, tmp_path, 1.0)
    began = time.monotonic()
    rec.cancel("r")
    assert time.monotonic() - began < 0.7
    assert stops and j["status"] == "recording"     # its connection closed, its file not yet
    rec.cancel("r")                                 # pressed again: nothing more
    rec.tick()                                      # nor is it a stream that dropped
    end = time.monotonic() + 10
    while j["status"] != "done" and time.monotonic() < end:
        qapp.processEvents()
        time.sleep(0.01)
    assert j["status"] == "done" and j["proc"].poll() is not None and not j["error"]


def test_one_that_ends_at_once_is_done_at_once(rec, tmp_path):
    j, stops = _recording(rec, tmp_path, 0.0)
    rec.cancel("r")
    assert stops and j["status"] == "done"
