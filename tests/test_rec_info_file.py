"""A recording's sidecar is written whole or not at all, and says whether it
was (core/recording.write_info): what it holds - the person's title, Keep,
that it is hidden - is never lost to a full disk or a share that went."""
from __future__ import annotations

import errno
import json
import os
import stat
import threading

import pytest

from dopeiptv.core import recording as rec
from dopeiptv.core.recording import RecordingManager, is_hidden, read_info


@pytest.fixture
def m():
    return RecordingManager.__new__(RecordingManager)


@pytest.fixture
def video(tmp_path):
    path = tmp_path / "News.ts"
    path.write_bytes(b"G" * 188)
    return str(path)


def _names(video):
    return sorted(os.listdir(os.path.dirname(video)))


class _Full:
    """A file on a full disk: some of it goes, then no more."""

    def __init__(self, fh):
        self.fh = fh

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        self.fh.close()

    def write(self, data):
        self.fh.write(data[:5])
        self.fh.flush()
        raise OSError(errno.ENOSPC, "No space left on device")


@pytest.fixture
def full(monkeypatch):
    real = os.fdopen

    def on():
        monkeypatch.setattr(rec.os, "fdopen", lambda fd, mode="r", *a, **k: (
            _Full(real(fd, mode, *a, **k)) if "w" in mode else real(fd, mode, *a, **k)))
    return on


@pytest.mark.parametrize("hidden", [False, True])
def test_a_full_disk_leaves_what_was_there_and_is_said(m, video, full, hidden):
    assert m.write_info(video, "Mine", "Words", rule="r1", keep=True, hidden=hidden)
    before = read_info(video)
    full()
    assert m.write_info(video, "Another", "x") is False
    assert m.set_keep(video, False) is False and m.set_hidden(video, not hidden) is False
    assert read_info(video) == before and before["keep"] is True and is_hidden(video) is hidden
    assert _names(video) == ["News.ts", "News.ts.info.json"]


def test_shown_again_is_not_said_of_one_that_could_not_be_read(m, video, monkeypatch):
    """An unreadable one reads as not hidden, so it was said to be shown -
    and then the whole of it was written over."""
    assert m.write_info(video, "Mine", "", keep=True, hidden=True)
    real = os.open

    def gone(path, flags, *a, **k):
        if str(path).endswith(".info.json"):
            raise OSError(errno.EIO, "Input/output error")
        return real(path, flags, *a, **k)
    with monkeypatch.context() as at:
        at.setattr(rec.os, "open", gone)
        assert m.set_hidden(video, False) is False
    assert is_hidden(video) and read_info(video)["title"] == "Mine"


def test_a_share_that_puts_no_file_over_another(m, video, monkeypatch):
    def refused(_a, _b):
        raise OSError(errno.EEXIST, "File exists")
    assert m.write_info(video, "Mine", "")
    monkeypatch.setattr(rec.os, "replace", refused)
    assert m.write_info(video, "Another", "") and read_info(video)["title"] == "Another"
    assert m.set_hidden(video, True) and is_hidden(video)
    # A hidden one is never there without saying so, not for a moment.
    assert m.write_info(video, "Third", "") is False and is_hidden(video)
    assert m.set_hidden(video, False) and read_info(video)["title"] == "Another"
    assert _names(video) == ["News.ts", "News.ts.info.json"]


@pytest.mark.skipif(os.name == "nt", reason="modes and links")
def test_its_access_stays_and_a_link_is_not_written_through(m, video, tmp_path):
    side = video + ".info.json"
    was = os.umask(0o022)
    try:
        assert m.write_info(video, "Mine", "") and stat.S_IMODE(os.stat(side).st_mode) == 0o644
    finally:
        os.umask(was)
    os.chmod(side, 0o640)
    assert m.write_info(video, "Another", "") and stat.S_IMODE(os.stat(side).st_mode) == 0o640
    elsewhere = tmp_path / "elsewhere"
    elsewhere.write_text("{}")
    os.remove(side)
    os.symlink(elsewhere, side)
    assert m.write_info(video, "Third", "") and elsewhere.read_text() == "{}"
    assert not os.path.islink(side) and read_info(video)["title"] == "Third"


def test_two_that_write_at_once_leave_one_whole_and_lose_no_mark(m, video):
    other = RecordingManager.__new__(RecordingManager)
    assert m.set_hidden(video, True)
    bad: list = []

    def titles(mgr):
        for n in range(150):
            if not mgr.write_info(video, f"{id(mgr)} {n}", "w" * 500) or not is_hidden(video):
                bad.append(n)
    threads = [threading.Thread(target=titles, args=(x,)) for x in (m, other)]
    for t in threads:
        t.start()
    assert m.set_keep(video, True)
    for t in threads:
        t.join()
    assert not bad and read_info(video)["keep"] is True
    with open(video + ".info.json", encoding="utf-8") as fh:
        assert json.load(fh)["hidden"] is True
    assert _names(video) == ["News.ts", "News.ts.info.json"]


def test_a_name_as_long_as_a_name_can_be_has_its_info_changed(m, tmp_path):
    path = tmp_path / ("n" * (255 - len(".ts.info.json")) + ".ts")
    path.write_bytes(b"G")
    assert m.write_info(str(path), "Mine", "") and m.set_hidden(str(path), True)
    assert m.write_info(str(path), "Another", "") and read_info(str(path))["title"] == "Another"
