"""Recordings are hidden from the home server's devices off the window's
thread, in order, and none is shown while the others are written
(core/rec_hide.py)."""
from __future__ import annotations

import os
import threading
import time

import pytest

pytest.importorskip("PyQt6.QtWidgets")

from dopeiptv.core import library_kept, rec_hide  # noqa: E402
from dopeiptv.core.recording import is_hidden, read_info  # noqa: E402
from dopeiptv.services import server_rec as sr  # noqa: E402
from dopeiptv.ui import mw_recording as mr  # noqa: E402
from tests.test_rec_being_made import _item, qapp, win  # noqa: E402, F401


@pytest.fixture
def slow(win, monkeypatch):  # noqa: F811
    """The window with six recordings on a share that answers when let."""
    for n in range(6):
        (win.folder / f"r{n}.ts").write_bytes(b"G" * 188)
    win.mode, win.told = "rec", []
    win.loads: list = []
    win._load_items = lambda _sel: win.loads.append(1)
    win._rec_srv_api = lambda: None
    win.rec.hides_done.connect(win._rec_hides_done)
    win.go, win.writes = threading.Event(), []
    real = win.rec._set_hidden

    def write(path, hidden):
        assert threading.current_thread() is not threading.main_thread() or win.inline
        win.writes.append((os.path.basename(path), hidden))
        assert win.go.wait(10)
        return real(path, hidden)
    win.inline = False
    monkeypatch.setattr(win.rec, "_set_hidden", write)
    monkeypatch.setattr(mr.message_box, "warning", lambda *a, **k: win.told.append(a[-1]))
    yield win
    win.go.set()
    if win.rec._hides is not None:
        win.rec._hides.finish(5)
        win.rec._hides.settled()
    rec_hide._hiding.clear()


def _done(win, times=1):  # noqa: F811
    from PyQt6.QtWidgets import QApplication
    end = time.monotonic() + 10
    while len(win.loads) < times and time.monotonic() < end:
        QApplication.processEvents()
        time.sleep(0.005)
    assert len(win.loads) >= times


def _rows(win):  # noqa: F811
    return [_item(win, f"r{n}.ts") for n in range(6)]


def test_the_window_goes_on_and_what_is_kept_is_forgotten_once(slow, monkeypatch):
    forgotten: list = []
    monkeypatch.setattr(library_kept, "forget_all", lambda: forgotten.append(1))
    rows = _rows(slow)
    slow._rec_set_hidden(rows, True)            # returns, though nothing is written yet
    assert all(r["_hidden"] for r in rows) and slow.loads == []
    assert all(is_hidden(r["_path"]) for r in rows), "from the press on"
    assert not read_info(rows[5]["_path"]).get("hidden")
    slow.go.set()
    _done(slow)
    assert slow.writes == [(f"r{n}.ts", True) for n in range(6)] and forgotten == [1]
    assert slow.told == [] and not rec_hide._hiding
    assert all(read_info(r["_path"])["hidden"] is True for r in rows)


def test_two_quick_presses_end_in_the_last_ones_word(slow):
    rows = _rows(slow)
    slow._rec_set_hidden(rows, True)
    slow._rec_set_hidden(rows, False)
    assert not any(r["_hidden"] for r in _rows(slow)), "the next press turns what was asked"
    slow.go.set()
    _done(slow)
    assert not any(is_hidden(r["_path"]) for r in rows)
    slow._rec_set_hidden(rows, False)
    slow._rec_set_hidden(rows[:3], True)
    _done(slow, 2)
    slow.rec._hides.finish(5)
    assert [is_hidden(r["_path"]) for r in rows] == [True] * 3 + [False] * 3


def test_no_device_sees_one_before_the_window_has_told_its_server(slow, tmp_path):
    """The listing a device is given is kept a while: what was in it from
    before the press is not in the answer."""
    rows = _rows(slow)
    seen = sr.Seen.__new__(sr.Seen)
    seen.recordings, seen.all, seen.names = True, False, set()
    listed = sr.Recording("r_1", rows[4]["_path"], "r4.ts", "Secret", "", 1, 1, ".ts", 1, False)
    assert seen.recording(listed)
    slow._rec_set_hidden(rows, True)
    assert not seen.recording(listed)
    at_told: list = []
    slow._rec_srv_api = lambda: at_told.append(seen.recording(listed))
    slow.go.set()
    _done(slow)
    assert at_told == [False]


def test_what_could_not_be_changed_is_said_once_and_shown_as_it_is(slow, monkeypatch):
    rows = _rows(slow)
    monkeypatch.setattr(slow.rec, "write_info", lambda path, *a, **k: False)
    slow.go.set()
    slow._rec_set_hidden(rows, True)
    _done(slow)
    assert len(slow.told) == 1 and not any(is_hidden(r["_path"]) for r in rows)
    assert not any(r["_hidden"] for r in _rows(slow))


@pytest.mark.parametrize("act", ["rename", "move", "mp4", "delete"])
def test_one_that_gets_another_name_while_it_waits_is_hidden_there(slow, act):
    rows = _rows(slow)
    slow._rec_set_hidden(rows, True)
    end = time.monotonic() + 10
    while not slow.writes and time.monotonic() < end:       # the first is being written
        time.sleep(0.005)
    old = rows[5]["_path"]
    if act in ("rename", "move"):
        slow.inline = True
        slow.go.set()
        if act == "rename":
            slow._rename_recording(rows[5])
        else:
            slow._move_recordings([rows[5]], "Films")
    elif act == "mp4":
        os.rename(old, old[:-3] + ".mp4")
        slow._rec_file_moved(old, old[:-3] + ".mp4")
    else:
        slow.rec.delete_recording(old)
    slow.go.set()
    slow.rec._hides.finish(5)
    _done(slow, 1)
    new = {"rename": "Other.ts", "move": "Films/r5.ts", "mp4": "r5.mp4"}.get(act)
    if new is None:
        assert not os.path.exists(old + ".info.json")
    else:
        assert read_info(str(slow.folder / new))["hidden"] is True
    assert slow.told == []


def test_the_apps_closing_waits_for_them(slow):
    rows = _rows(slow)
    slow._rec_set_hidden(rows, True)
    threading.Timer(0.05, slow.go.set).start()
    slow.rec.shutdown()
    assert all(read_info(r["_path"])["hidden"] is True for r in rows)
