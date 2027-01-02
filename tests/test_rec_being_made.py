"""A recording being made is neither deleted, renamed nor moved
(ui/mw_recording.py, core/recording.job_writing): its recorder went on
writing to a file nobody finds, and all of it was lost."""
from __future__ import annotations

import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication, QWidget

from dopeiptv.core.recording import RecordingManager
from dopeiptv.services.resume import ResumeStore
from dopeiptv.ui import mw_recording as mr


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


class Win(mr._RecordingMixin):
    """The window as those actions need it."""

    def __init__(self, rec):
        self.rec = rec
        self.cat_list = SimpleNamespace(currentItem=lambda: None)
        self.selected: list = []
        self.stop_asked: list = []
        self.resume = ResumeStore(rec.settings, None)

    def _rec_disk(self, folder=None):
        return self.rec.files(folder), self.rec.folders()

    def _rec_server_shown(self):
        return False

    def _selected_recordings(self, _clicked=None):
        return self.selected

    def _rec_ask_stop(self, jid):
        self.stop_asked.append(jid)
        return False

    def _rec_watched(self):
        return SimpleNamespace(unmark=lambda _p: None, moved=lambda _o, _n: None)

    def _load_items(self, _sel):
        pass

    def _load_categories(self):
        pass


@pytest.fixture
def win(qapp, tmp_path, monkeypatch):
    s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    folder = tmp_path / "rec"
    folder.mkdir()
    s.setValue("recordings_dir", str(folder))
    rec = RecordingManager(s)
    rec._timer.stop()
    for name in ("Now.ts", "Old.ts"):
        (folder / name).write_bytes(b"G" * 188)
    rec.jobs.append({"id": "n", "title": "Now", "status": "recording", "error": "",
                     "path": str(folder / "Now.ts"), "start": 0.0, "stop": None})
    monkeypatch.setattr(mr, "confirm", lambda *a, **k: True)
    monkeypatch.setattr(mr.message_box, "get_text", lambda *a, **k: ("Other", True))
    w = Win(rec)
    w.folder = folder
    yield w
    rec._shut = True


def _names(win):
    return sorted(p.name for p in win.folder.iterdir() if p.is_file())


def _item(win, name):
    return next(i for i in win.rec.files() if i["_path"].endswith(name))


def test_delete_all_leaves_it(win):
    win._delete_all_recordings()
    assert _names(win) == ["Now.ts"] and win.stop_asked == []


@pytest.mark.parametrize("act", ["delete", "rename", "move"])
@pytest.mark.parametrize("whose", ["this window's", "the server's"])
def test_alone_it_is_asked_to_stop_instead(win, act, whose):
    if whose == "the server's":
        win.rec.jobs[0]["_elsewhere"] = {"who": "server", "state": "recording"}
    it = _item(win, "Now.ts")
    win.selected = [it]
    {"delete": win._delete_recordings_selected,
     "rename": lambda: win._rename_recording(it),
     "move": lambda: win._move_recordings([it], "Films")}[act]()
    assert _names(win) == ["Now.ts", "Old.ts"] and win.stop_asked == ["n"]


def test_among_others_the_rest_go(win):
    win.selected = [_item(win, "Now.ts"), _item(win, "Old.ts")]
    win._delete_recordings_selected()
    assert _names(win) == ["Now.ts"]


def test_done_it_is_as_any(win):
    win.rec.jobs[0]["status"] = "done"
    it = _item(win, "Now.ts")
    win._rename_recording(it)
    assert _names(win) == ["Old.ts", "Other.ts"]
    win._move_recordings([_item(win, "Other.ts")], "Films")
    assert (win.folder / "Films" / "Other.ts").exists() and win.stop_asked == []


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="the time zone is the process's")
def test_new_times_leave_the_one_not_touched_in_the_hour_that_comes_twice(qapp, monkeypatch):
    """25 October 2026 has 02:30 twice in Sweden: a new stop time took a
    start in the second an hour back."""
    from PyQt6.QtWidgets import QDateTimeEdit, QDialog
    monkeypatch.setenv("TZ", "Europe/Stockholm")
    time.tzset()
    try:
        start = int(datetime(2026, 10, 25, 1, 30, tzinfo=timezone.utc).timestamp())

        def later(d):
            stop = d.findChildren(QDateTimeEdit)[1]
            stop.setDateTime(stop.dateTime().addSecs(1800))
            return QDialog.DialogCode.Accepted
        monkeypatch.setattr(QDialog, "exec", later)
        w = QWidget()
        got = mr._RecordingMixin._ask_job_times(w, "Film", start, start + 7200)
        assert got == (start, start + 7200 + 1800)
    finally:
        monkeypatch.undo()
        time.tzset()


def test_where_it_got_to_goes_with_a_new_name_and_folder(win):
    """Kept under its path: renamed, moved or saved as MP4 it began from
    the start again."""
    win.rec.jobs[0]["status"] = "done"
    win.resume.record("rec", str(win.folder / "Now.ts"), 1200.0, 3600.0)
    win._rename_recording(_item(win, "Now.ts"))
    win._move_recordings([_item(win, "Other.ts")], "Films")
    new = str(win.folder / "Films" / "Other.ts")
    assert win.resume.saved_position(new, "recording") == 1200.0
    assert win.resume.saved_position(str(win.folder / "Now.ts"), "recording") == 0.0


def test_saved_as_mp4_what_is_kept_of_it_goes_along(win):
    moved: list = []
    win.rec.file_moved.connect(lambda old, new: moved.append((old, new)))
    win.rec._remux_done("/r/A.ts", "/r/A.mp4", "")
    win.rec._remux_done("/r/B.ts", "/r/B.ts", "ffmpeg ended with 1")
    assert moved == [("/r/A.ts", "/r/A.mp4")]


# -- a hidden recording ------------------------------------------------------

def test_a_hidden_one_given_the_name_it_has_is_no_error(win, monkeypatch):
    from dopeiptv.core.recording import is_hidden
    old = str(win.folder / "Old.ts")
    assert win.rec.set_hidden(old, True)
    said: list = []
    monkeypatch.setattr(mr.message_box, "warning", lambda *a, **k: said.append(a))
    monkeypatch.setattr(mr.message_box, "get_text", lambda *a, **k: ("Old", True))
    win._rename_recording({"_path": old, "name": "Old"})
    assert said == [] and is_hidden(old)


def test_a_hidden_one_already_in_the_folder_does_not_stop_the_rest(win, monkeypatch):
    from dopeiptv.core.recording import is_hidden
    films = win.folder / "Films"
    films.mkdir()
    there = str(films / "There.ts")
    (films / "There.ts").write_bytes(b"G" * 188)
    assert win.rec.set_hidden(there, True)
    said: list = []
    monkeypatch.setattr(mr.message_box, "warning", lambda *a, **k: said.append(a))
    win._move_recordings([{"_path": there}, _item(win, "Old.ts")], "Films")
    assert said == [] and is_hidden(there)
    assert (films / "Old.ts").exists() and not (win.folder / "Old.ts").exists()


@pytest.mark.parametrize("act", ["rename", "move"])
def test_a_hidden_one_that_could_not_go_leaves_nothing_where_it_was_to_go(win, monkeypatch, act):
    """A note with the recording's title was left at the new name, and
    hid the next recording that got it."""
    from dopeiptv.core.recording import is_hidden

    def refused(*_a, **_k):
        raise PermissionError("in use")
    old = str(win.folder / "Old.ts")
    assert win.rec.set_hidden(old, True)
    said: list = []
    monkeypatch.setattr(mr.message_box, "warning", lambda *a, **k: said.append(a))
    monkeypatch.setattr(mr.os, "rename", refused)
    monkeypatch.setattr(mr.shutil, "move", refused)
    if act == "rename":
        win._rename_recording({"_path": old, "name": "Old"})
    else:
        win._move_recordings([{"_path": old}], "Films")
    assert len(said) == 1 and is_hidden(old)
    assert not list(win.folder.rglob("Other.ts*"))
    assert not list((win.folder / "Films").glob("*"))


def test_keep_that_could_not_be_written_is_said(win, monkeypatch):
    said: list = []
    monkeypatch.setattr(mr.message_box, "warning", lambda *a, **k: said.append(a))
    win.mode = "rec"
    it = _item(win, "Old.ts")
    win._rec_set_keep([it], True)
    assert it["_keep"] is True and said == [] and win.rec.is_kept(it["_path"])
    monkeypatch.setattr(win.rec, "write_info", lambda *a, **k: False)
    win._rec_set_keep([it], False)
    assert it["_keep"] is True and len(said) == 1


@pytest.mark.parametrize("act", ["rename", "move", "mp4"])
def test_its_job_goes_with_a_recording_to_its_new_place(win, act):
    from dopeiptv.core.recording import is_hidden
    win.rec.file_moved.connect(win._rec_file_moved)
    job = win.rec.jobs[0]
    job["status"] = "done"
    other = dict(job, id="o", status="failed", path=str(win.folder / "Old.ts"))
    win.rec.jobs.append(other)
    assert win.rec.set_hidden(job["path"], True)
    if act == "rename":
        win._rename_recording(_item(win, "Now.ts"))
    elif act == "move":
        win._move_recordings([_item(win, "Now.ts")], "Films")
    else:
        new = str(win.folder / "Now.mp4")
        win.rec.info_ahead(job["path"], new)
        mr.os.rename(job["path"], new)
        win.rec._remux_done(job["path"], new, "")
    assert mr.os.path.isfile(job["path"]) and is_hidden(job["path"])
    assert other["path"] == str(win.folder / "Old.ts")
    win.rec.delete_recording(job["path"])
    assert win.rec.jobs == [other]


def test_a_job_that_left_no_recording_names_none(win):
    empty = win.folder / "Empty.ts"
    empty.write_bytes(b"")
    some = str(win.folder / "Old.ts")
    for path, left in ((str(empty), ""), (some, some), (str(win.folder / "away" / "x.ts"),) * 2, ("", "")):
        j = {"path": path}
        win.rec._left_nothing(j)
        assert j["path"] == left
    assert not empty.exists()
