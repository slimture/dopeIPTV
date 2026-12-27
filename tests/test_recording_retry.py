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


def test_a_format_that_cannot_be_written_is_said_and_not_tried_again(rec):
    from dopeiptv.core import own_convert
    from dopeiptv.i18n import tr
    from dopeiptv.ui.mw_recording import rec_reason
    j = _job(rec)
    j["proc"] = SimpleNamespace(poll=lambda: 1, reason=own_convert.FORMAT)
    j.pop("_feed")
    rec.tick()
    assert j["status"] == "failed" and len(rec.spawned) == 1
    assert rec_reason(j["error"]) == tr("own_why_format")


def test_the_row_says_it_is_tried_again(qapp):
    from dopeiptv.i18n import tr
    from dopeiptv.ui.mw_recording import _RecordingMixin, rec_reason
    assert _RecordingMixin._rec_wait_words(
        SimpleNamespace(), {"_held_why": recording.RecordingManager.RETRYING}) == tr("rec_retry")
    assert rec_reason(RecordingManager.RETRYING) == tr("rec_retry")


# -- read from the player's rewind buffer, whose connection ended ------------------------


class _Reader:
    """A buffer's recorder: ended by itself with its buffer."""

    def __init__(self, error=RecordingManager.BUFFER_ENDED, alive=False):
        self.error, self.alive, self.stopping, self.bytes = error, alive, False, 188

    def stop(self, *_a):
        self.stopping, self.alive = True, False


def _by_hand(rec, tmp_path, stop=None, reader=None):
    path = tmp_path / "Now.ts"
    path.write_bytes(b"G" * 188)
    return rec.add_inplayer_job("Now", str(path), stop and time.time() + stop, url=URL,
                                recorder=reader or _Reader(), extra={"source": "a"})


@pytest.mark.parametrize("stop", [None, 3600.0])
@pytest.mark.parametrize("error", [RecordingManager.BUFFER_ENDED, ""])
def test_reconnects_off_a_recording_from_the_buffer_goes_on(rec, tmp_path, stop, error):
    """The buffer of a player told not to reconnect ends at the first drop,
    cut or closed cleanly: the recording goes on by itself."""
    j = _by_hand(rec, tmp_path, stop, _Reader(error))
    rec.tick()
    assert j["status"] == "scheduled" and not j.get("inplayer")
    assert any(k["status"] == "done" and k["path"].endswith("Now.ts") for k in rec.jobs)
    rec.due(j)
    assert j["status"] == "recording" and rec.spawned == [j["id"]]


def test_the_pictures_error_does_not_end_it(rec, tmp_path):
    reader = _Reader("", alive=True)
    j = _by_hand(rec, tmp_path, None, reader)
    rec.finish_all_inplayer("stream error")
    assert j["status"] == "scheduled" and reader.stopping
    rec.due(j)
    assert j["status"] == "recording"


@pytest.mark.parametrize("why", ["playback stopped", "channel changed", "stopped"])
def test_the_persons_own_stop_ends_it(rec, tmp_path, why):
    j = _by_hand(rec, tmp_path, None, _Reader("", alive=True))
    rec.finish_all_inplayer(why)
    rec.tick()
    assert j["status"] == "done" and not rec.spawned


def test_stop_ends_what_was_recorded_until_stopped_and_not_what_has_an_end(rec, tmp_path):
    until, timed = _Reader("", alive=True), _Reader("", alive=True)
    a, b = _by_hand(rec, tmp_path, None, until), _by_hand(rec, tmp_path, 1800, timed)
    over = _by_hand(rec, tmp_path, 5, _Reader("", alive=True))
    assert rec.playback_stopped() == ["Now"]
    assert a["status"] == "done" and until.stopping and over["status"] == "done"
    assert b["status"] == "recording" and b["background"] and not b["inplayer"] and not timed.stopping
    rec.finish_all_inplayer("channel changed")              # no longer the player's
    assert b["status"] == "recording"


def _window(rec, reconnect):
    from tests.test_recording_due import Buffer, Window
    w = Window(rec)
    w.client.max_connections = 1
    w._auto_reconnect_live = lambda: reconnect
    dvr = Buffer(URL)
    dvr.state = "failed"
    w.plays(URL, 1, dvr)
    w.player.current_url = URL
    rec.may_open = w._rec_may_open
    return w


def test_reconnects_off_the_buffers_dead_connection_is_not_counted(rec, tmp_path):
    """One connection to the account: the buffer's is over and stays so, the
    recording takes it - the player's stream is not opened, nothing asked."""
    w = _window(rec, False)
    j = _by_hand(rec, tmp_path)
    rec.tick()
    rec.due(j)
    assert rec.spawned == [j["id"]] and not w.asked
    assert w.player.current_url == URL and not w.player.recorded and not w.player.stops


def test_reconnects_on_it_waits_for_the_player_to_open_it_again(rec, tmp_path):
    w = _window(rec, True)
    j = _by_hand(rec, tmp_path)
    rec.tick()
    rec.due(j)
    assert j["status"] == "scheduled" and not rec.spawned and not w.asked
    w.player._dvr.state = "streaming"       # the player is back: from its buffer
    rec.tick()
    assert j["status"] == "recording" and j["inplayer"] and not rec.spawned


def test_a_stop_for_the_connections_sake_ends_a_timed_recording_too(rec, tmp_path):
    """Stop pressed goes on recording and the next title asks again; a stop
    that makes room for another window or device leaves no stream open."""
    from tests.test_recording_due import Window
    w = Window(rec)
    w._multi_stream_ok, said = True, []
    w._show_toast = lambda words, *_a: said.append(words)
    reader = _Reader("", alive=True)
    j = _by_hand(rec, tmp_path, 1800, reader)
    w._rec_playback_stopped()
    assert j["status"] == "recording" and said and not w._multi_stream_ok
    reader = _Reader("", alive=True)
    j = _by_hand(rec, tmp_path, 1800, reader)
    w._rec_let_go()
    assert j["status"] == "done" and reader.stopping
