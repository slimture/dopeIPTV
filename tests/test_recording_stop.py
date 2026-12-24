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


def _until(qapp, cond, timeout=10.0):
    end = time.monotonic() + timeout
    while not cond() and time.monotonic() < end:
        qapp.processEvents()
        time.sleep(0.01)
    assert cond()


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


@pytest.mark.parametrize("slow", [0.0, 0.6])
def test_what_follows_a_recording_follows_one_stopped_by_hand(qapp, rec, tmp_path, slow):
    """Its MP4, the command after it, its rule's retention and the adverts:
    _after - only a recording that reached its time had them."""
    after: list = []
    said: list = []
    rec._after = lambda j: after.append(j["id"])
    rec.recording_stopped.connect(lambda title, why: said.append((title, why)))
    j, _stops = _recording(rec, tmp_path, slow)
    rec.cancel("r")
    _until(qapp, lambda: j["status"] == "done")
    assert after == ["r"] and said == [("R", "stopped")]


@pytest.mark.parametrize("slow", [0.0, 0.6])
def test_one_stopped_before_anything_came_leaves_no_empty_file(qapp, rec, tmp_path, slow):
    after: list = []
    rec._after = lambda j: after.append(j["id"])
    j, _stops = _recording(rec, tmp_path, slow)
    (tmp_path / "r.ts").write_bytes(b"")
    rec.cancel("r")
    _until(qapp, lambda: j["status"] == "failed")
    assert j["error"] == "no data captured" and after == []
    assert not (tmp_path / "r.ts").exists()


def test_one_from_the_buffer_stopped_as_the_app_closes_is_finished_too(rec, tmp_path):
    """Its last look comes a moment after the stop: closed before it, it
    never became the MP4 asked for."""
    after: list = []
    rec._after = lambda j: after.append(j["id"])
    path = tmp_path / "b.ts"
    path.write_bytes(b"G" * 188)
    reader = SimpleNamespace(alive=False, stopping=False, error="", stop=lambda: None,
                             join=lambda _t: None)
    j = rec.add_inplayer_job("B", str(path), None, url="http://p.example/1.ts", recorder=reader)
    rec.cancel(j["id"])
    assert j["status"] == "done" and after == []
    rec.shutdown()
    rec.after_shutdown()
    assert after == [j["id"]]
