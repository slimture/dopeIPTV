"""A recording whose provider refuses it, or drops it, is tried again until
its end - through the same door as any recording that comes due, so never
over the account's one connection (core/recording._try_again)."""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication

from dopeiptv.core import recording
from dopeiptv.core.recording import RecordingManager

URL = "http://provider.example/live/1.ts"


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


class _Rec(RecordingManager):
    """The recorder with nothing started: what it would open is noted."""

    def __init__(self, tmp_path):
        s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
        s.setValue("rec_dir", str(tmp_path))
        super().__init__(s)
        self._timer.stop()
        self.spawned: list[str] = []
        self.after: list[str] = []
        self.said: list[str] = []
        self.recording_stopped.connect(lambda _t, why: self.said.append(why))

    def _spawn(self, j):
        self.spawned.append(j["id"])
        j.update(status="recording", proc=SimpleNamespace(poll=lambda: 1), _own=True,
                 _feed=SimpleNamespace(alive=False, classic="", stop=lambda *a: None,
                                       ingest=SimpleNamespace(state="failed")))

    def _after(self, j):
        self.after.append(j.get("path") or "")

    def due(self, j):
        """The wait before the next try, over."""
        j["_retry_at"] = 0.0
        self.tick()


@pytest.fixture
def rec(qapp, tmp_path):
    r = _Rec(tmp_path)
    yield r
    r._shut = True


def _job(rec, stop=3600.0, **kw):
    now = time.time()
    # Due already: add_job starts it at once.
    return rec.add_job(URL, "Film", now - 1, None if stop is None else now + stop, **kw)


def test_a_refused_recording_is_tried_until_its_end(rec):
    j = _job(rec)
    assert rec.spawned == [j["id"]]
    waits = []
    for _ in range(7):
        rec.tick()                  # refused: back on the list
        assert j["status"] == "scheduled" and j["_held_why"] == rec.RETRYING
        waits.append(round(j["_retry_at"] - time.monotonic()))
        n = len(rec.spawned)
        rec.tick()
        assert len(rec.spawned) == n    # not before its wait is over
        rec.due(j)
        assert len(rec.spawned) == n + 1 and j["status"] == "recording"
    assert waits == [5, 15, 30, 60, 120, 120, 120]
    assert rec.said == [rec.RETRYING]   # said once, not at every try
    assert len(rec.jobs) == 1           # nothing recorded: no part of it left


def test_each_try_asks_for_room_first(rec):
    j = _job(rec)
    rec.tick()
    rec.may_open = lambda _j: rec.HOLD
    rec.due(j)
    assert j["status"] == "scheduled" and j["_held"] and len(rec.spawned) == 1
    assert j.get("_held_why") != rec.RETRYING   # it waits for room now, and says so
    rec.may_open = lambda _j: rec.OPEN
    rec.tick()
    assert len(rec.spawned) == 2


def test_what_was_recorded_is_kept_as_a_part(rec, tmp_path):
    j = _job(rec)
    path = tmp_path / "Film.ts"
    path.write_bytes(b"G" * 188)
    j["path"] = str(path)
    rec.tick()
    part = next(k for k in rec.jobs if k is not j)
    assert part["status"] == "done" and part["path"] == str(path)
    assert rec.after == [str(path)]
    assert j["status"] == "scheduled" and j["path"] == "" and path.exists()
    assert rec.carried_from(j) == pytest.approx(time.time(), abs=5)


def test_its_time_over_it_says_why(rec):
    j = _job(rec)
    rec.tick()
    j["stop"] = time.time() - 1
    rec.tick()
    assert (j["status"], j["error"]) == ("failed", rec.STREAM_ENDED)


@pytest.mark.parametrize("change", [{"stop": None}, {"stop": 5.0},
                                    {"extra": {"_private": True}}])
def test_one_with_no_end_to_try_until_ends_as_before(rec, change):
    j = _job(rec, **change)
    rec.tick()
    assert (j["status"], j["error"]) == ("failed", rec.STREAM_ENDED)


def test_a_stop_while_it_waits_ends_it(rec):
    j = _job(rec)
    rec.tick()
    rec.cancel(j["id"])
    rec.due(j)
    assert j["status"] == "cancelled" and len(rec.spawned) == 1


def test_an_address_its_source_did_not_give_is_asked_again(qapp, rec):
    rec.address_for = lambda _j: (lambda: "")
    j = _job(rec, extra={rec.LATER: {"stream_id": "1"}})
    end = time.monotonic() + 5
    while j.get("_asking") is not None and time.monotonic() < end:
        qapp.processEvents()
    assert j["status"] == "scheduled" and j["_held_why"] == rec.RETRYING


def test_a_disk_that_takes_nothing_is_no_reason_to_try_again(rec):
    j = _job(rec)
    gone = SimpleNamespace(alive=False, stopping=False, error="[Errno 28] No space left",
                           stop=lambda *a: None)
    j.update(status="recording", recorder=gone)
    rec.tick()
    assert j["status"] == "failed"


def test_the_row_says_it_is_tried_again(qapp):
    from dopeiptv.i18n import tr
    from dopeiptv.ui.mw_recording import _RecordingMixin, rec_reason
    assert _RecordingMixin._rec_wait_words(
        SimpleNamespace(), {"_held_why": recording.RecordingManager.RETRYING}) == tr("rec_retry")
    assert rec_reason(RecordingManager.RETRYING) == tr("rec_retry")
