"""The recordings' folder and the mounted shares never hold the window: a
disk that does not answer shows what was known, and what it says is shown
once it has."""
from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

pytest.importorskip("PyQt6")

from PyQt6.QtCore import QSettings  # noqa: E402

from dopeiptv.core import disk_look  # noqa: E402
from dopeiptv.core.disk_look import DiskLook  # noqa: E402
from dopeiptv.core.recording import RecordingManager  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _wait(cond, qapp=None, secs=5.0):
    end = time.monotonic() + secs
    while not cond() and time.monotonic() < end:
        if qapp is not None:
            qapp.processEvents()
        time.sleep(0.01)
    assert cond()


def test_a_disk_that_answers_is_read_as_before():
    said = [1]
    look = DiskLook(lambda _k: list(said), [])
    assert look.look() == [1]
    said.append(2)
    assert look.look() == [1, 2] and not look.waiting


def test_a_held_disk_gives_what_was_known_and_is_waited_for_once(qapp):
    free, asked, told = threading.Event(), [], []
    free.set()

    def ask(_key):
        asked.append(1)
        free.wait(10)
        return len(asked)
    look = DiskLook(ask, 0)
    assert look.look() == 1
    free.clear()
    t0 = time.monotonic()
    assert look.look(lambda: told.append(threading.current_thread())) == 1 and look.waiting
    for _ in range(20):
        assert look.look(lambda: told.append(threading.current_thread())) == 1
    assert time.monotonic() - t0 < disk_look.PATIENCE_S * 4 + 0.5
    assert len(asked) == 2, "one look at a time"
    free.set()
    _wait(lambda: told, qapp)
    assert told == [threading.main_thread()] and look.known() == 3 and not look.waiting


def test_another_folder_knows_nothing_of_the_last(qapp):
    free = threading.Event()

    def ask(key):
        if key == "slow":
            free.wait(10)
        return key
    look = DiskLook(ask, "")
    assert look.look(key="slow") == ""
    assert look.look(key="b") == "b"
    free.set()
    time.sleep(0.1)
    assert look.known() == "b", "the first folder's late answer is nobody's"


def test_a_look_that_fails_keeps_what_was_known():
    fails = []

    def ask(_k):
        if fails:
            raise OSError("gone")
        return [1]
    look = DiskLook(ask, [])
    assert look.look() == [1]
    fails.append(1)
    assert look.look() == [1]


@pytest.fixture
def rec(tmp_path, qapp):
    root = tmp_path / "rec"
    (root / "Sub").mkdir(parents=True)
    (root / "a.ts").write_bytes(b"x" * 10)
    (root / "Sub" / "b.ts").write_bytes(b"x" * 5)
    s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    s.setValue("recordings_dir", str(root))
    r = RecordingManager(s)
    yield r
    r.shutdown()


def test_the_listing_is_what_files_and_folders_say(rec):
    for folder in (None, "Sub"):
        assert rec.listing(folder) == (rec.files(folder), rec.folders())
    assert rec.folder_used_bytes() == 15


def test_the_window_never_walks_the_folder_itself(rec, monkeypatch, qapp):
    from types import SimpleNamespace

    from dopeiptv.ui.mw_recording import _RecordingMixin
    assert len(rec.listing()[0]) == 2
    free = threading.Event()
    walk = rec.files

    def slow(folder=None, root=None):
        assert threading.current_thread() is not threading.main_thread()
        free.wait(10)
        return walk(folder, root)
    monkeypatch.setattr(rec, "files", slow)
    drawn = []

    class W(_RecordingMixin):
        mode = "rec"
        cat_list = SimpleNamespace(count=lambda: 0, currentItem=lambda: None)
        _rec_server_shown = staticmethod(lambda: False)
        _rec_categories = staticmethod(lambda: [])

        def __init__(self):
            self.rec = rec

        def _load_items(self, _cat):
            drawn.append(len(self._rec_disk()[0]))
    w = W()
    (Path(rec.directory()) / "c.ts").write_bytes(b"x")
    t0 = time.monotonic()
    assert len(w._rec_disk()[0]) == 2 and rec.listing_waits()
    rec.settings.setValue("rec_total_value", 1)
    assert not rec.total_cap_exceeded()
    assert time.monotonic() - t0 < 2
    free.set()
    _wait(lambda: drawn, qapp)
    assert drawn == [3] and not w._rec_disk_shown


def test_a_share_that_is_gone_never_holds_the_window(monkeypatch, qapp):
    from dopeiptv.ui.mw_local import _LocalFilesMixin
    free, reloaded = threading.Event(), []

    class W(_LocalFilesMixin):
        mode = "local"

        class cat_list:
            count = staticmethod(lambda: 0)

        @staticmethod
        def _mounted_roots():
            free.wait(10)
            return [("nas", "/m/nas")]

        def _local_dirs(self):
            return []

        def _local_reload_roots(self):
            reloaded.append(self._mounts_now())
    w = W()
    t0 = time.monotonic()
    assert w._mounts_now(w._local_mounts_late) == [] and w._mounts_now() == []
    assert time.monotonic() - t0 < 2
    free.set()
    _wait(lambda: reloaded, qapp)
    assert reloaded == [[("nas", "/m/nas")]]


def test_a_file_about_to_play_is_waited_for_a_moment_at_most(tmp_path, monkeypatch):
    song, gone = tmp_path / "a.mp3", tmp_path / "b.mp3"
    song.write_bytes(b"x")
    assert disk_look.file_there(str(song)) and not disk_look.file_there(str(gone))
    assert not disk_look.file_there("") and not disk_look.file_there(None)
    free = threading.Event()
    monkeypatch.setattr(disk_look, "_FILES", DiskLook(lambda _p: free.wait(10) and False, None))
    t0 = time.monotonic()
    assert disk_look.file_there(str(song)), "the player waits for it, not the window"
    assert not disk_look.file_there(str(song), unsure=False)
    assert time.monotonic() - t0 < disk_look.PATIENCE_S * 4 + 0.5
    free.set()
    _wait(lambda: not disk_look._FILES.waiting)
    assert not disk_look.file_there(str(song))
