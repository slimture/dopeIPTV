"""A scheduled recording that comes due while something plays from the same
account is counted as one started by hand (AGENTS.md, one connection):
its channel playing - recorded from the player's rewind buffer, else the
player's stream, no connection of its own; room on the account (a known
limit with room, nothing of the app's on it) - its own connection; else it
waits, nothing opened, a note offers to record anyway, and it starts by
itself once there is room - or fails at its stop time, saying why."""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

pytest.importorskip("PyQt6.QtWidgets")

from PyQt6.QtCore import QSettings  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from dopeiptv.core.recording import RecordingManager  # noqa: E402
from dopeiptv.i18n import tr  # noqa: E402
from dopeiptv.ui.mw_connections import _ConnectionsMixin  # noqa: E402
from dopeiptv.ui.mw_recording import _RecordingMixin, rec_reason  # noqa: E402
from dopeiptv.ui.mw_source_label import _SourceLabelMixin  # noqa: E402

H = 3600.0
A7 = "http://a.example.com/live/u/p/7.ts"
A8 = "http://a.example.com/live/u/p/8.ts"


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


class _S(dict):
    def value(self, key, default=None):
        return self.get(key, default)

    def setValue(self, key, value):  # noqa: N802 - Qt's name
        self[key] = value


class Store:
    """a and b: one provider account added twice; c another account."""

    def __init__(self):
        self.active_id = "a"
        self.items = {pid: {"id": pid, "name": pid.upper(), "kind": "xtream",
                            "server": "http://a.example.com", "username": user}
                      for pid, user in (("a", "u"), ("b", "u"), ("c", "w"))}

    def get(self, pid):
        return self.items.get(pid)

    def active(self):
        return self.items.get(self.active_id)

    def playlists(self):
        return list(self.items.values())


class Player:
    def __init__(self, url, dvr=None):
        self.current_url, self._dvr, self._dvr_pool = url, dvr, None
        self._paused = False
        self.recorded: list[str] = []
        self.stops = 0
        self.stop_btn = SimpleNamespace(click=self._stop)

    def _stop(self):
        self.stops += 1
        self.current_url = None

    def start_stream_record(self, path):
        self.recorded.append(path)
        return True

    def take_buffer_recorder(self):
        return None


class Buffer:
    """The player's rewind buffer: holds the last ten minutes."""
    KEY_LEAD = 3.0

    def __init__(self, url):
        self.url, self.streaming, self.recording = url, True, False
        self.asked: list[tuple[str, float | None]] = []

    def span(self):
        now = time.time()
        return now - 600, now

    def record(self, path, since):
        self.asked.append((path, since))
        return SimpleNamespace(alive=True, error="", stop=lambda *a: None)


class Window(_RecordingMixin, _ConnectionsMixin, _SourceLabelMixin):
    _lock_may = staticmethod(lambda *a: True)     # no parental lock here
    def __init__(self, rec):
        self.rec = rec
        self.playlist_store = Store()
        self.client = SimpleNamespace(max_connections=None)
        self.player = None
        self._multiview_win = None
        self._failover_source = self._failover_key = None
        self._last_playback = None
        self._playing_key = self._playing_item = self._playing_group = None
        self.cast = SimpleNamespace(active=None)
        self._cast_ctx = None
        self._player_fs = False
        self.settings = _S()
        self.asked: list[str] = []
        self.toasts: list[tuple[str, object]] = []
        self.answer = 1

    def _item_key(self, it):
        return (it or {}).get("stream_id")

    def _flash_status(self, *_a, **_k):
        pass

    def _set_status(self, *_a, **_k):
        pass

    def _show_action_toast(self, text, _ms, on_click):
        self.toasts.append((text, on_click))

    def _choice_dialog(self, title, message, options, dont_ask_setting=None, until=None, stay=None):
        self.asked.append(message)
        self.until = until
        return self.answer

    def plays(self, url, sid, dvr=None):
        """Channel *sid* of a, the source in use, plays in the player."""
        self.player = Player(url if dvr is None else "http://127.0.0.1:9/dvr", dvr)
        self._note_playing_source(url, sid, "live")
        self._last_playback = {"url": url, "kind": "live", "key": sid}
        self._playing_group, self._playing_key = "live", sid
        self._playing_item = {"stream_id": sid, "name": f"Ch {sid}"}


def _setup(tmp_path):
    s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    s.setValue("recordings_dir", str(tmp_path / "rec"))
    rec = RecordingManager(s)
    rec._timer.stop()
    rec.recorder = lambda: ("ffmpeg", "/bin/true")
    spawned: list[str] = []

    def spawn(j):
        spawned.append(j["title"])
        j.update(status="recording", proc=SimpleNamespace(
            poll=lambda: None, terminate=lambda: None, wait=lambda _t=None: 0))

    rec._spawn = spawn
    w = Window(rec)
    rec.may_open = w._rec_may_open
    return w, rec, spawned


def _due(rec, title, url, sid, source="a", stop_in=H):
    now = time.time()
    return rec.add_job(url, title, now + H, now + stop_in, channel=title,
                       extra={"source": source, "source_kind": "xtream", "stream_key": str(sid)})


def _start_now(rec, job):
    rec.update_job_times(job["id"], time.time() - 1, job["stop"])
    rec.tick()


def test_beside_another_channel_it_waits_and_never_opens_a_second_silently(app, tmp_path):
    w, rec, spawned = _setup(tmp_path)
    w.plays(A7, 7)
    job = _due(rec, "Film", A8, 8)
    changed: list[int] = []
    rec.jobs_changed.connect(lambda: changed.append(1))
    _start_now(rec, job)
    assert not spawned and job["status"] == "scheduled" and job["_held"]
    assert len(w.toasts) == 1 and tr("rec_held", title="Film") in w.toasts[0][0]
    assert tr("rec_waiting_room") in w._job_item(job)["name"]
    n = len(changed)
    rec.tick()
    rec.tick()
    assert not spawned and len(w.toasts) == 1 and len(changed) == n, "said once, not every tick"
    assert "_held" not in rec.settings.value("recording_jobs"), "never kept past a restart"
    # Record anyway, from the note: asked with what is in use; Keep waiting.
    w.toasts[0][1]()
    assert len(w.asked) == 1 and tr("rec_held_what", title="Film") in w.asked[0]
    assert tr("conn_test_unknown") in w.asked[0] and not spawned
    w.answer = 0                                    # Go ahead anyway
    w._rec_go_ahead(job["id"])
    assert spawned == ["Film"] and "_held" not in job


def test_it_starts_by_itself_once_the_player_lets_its_connection_go(app, tmp_path):
    w, rec, spawned = _setup(tmp_path)
    w.plays(A7, 7)
    job = _due(rec, "Film", A8, 8)
    _start_now(rec, job)
    assert not spawned
    w.player.current_url = None                     # Stop
    rec.tick()
    assert spawned == ["Film"] and not w.asked


def test_a_known_limit_with_room_opens_it_and_a_full_one_holds_it(app, tmp_path):
    w, rec, spawned = _setup(tmp_path)
    w.plays(A7, 7)
    w.client.max_connections = 2                    # nothing chosen: on
    _start_now(rec, _due(rec, "Film", A8, 8))
    assert spawned == ["Film"] and not w.toasts
    # Now the player and that recording hold both.
    late = _due(rec, "Late", "http://a.example.com/live/u/p/9.ts", 9)
    _start_now(rec, late)
    assert spawned == ["Film"] and late["_held"]
    # Full by the count, the player holding one: it wins (#52) - unless
    # nothing can stop for it, where Record anyway asks with what is in use.
    assert "_wins_at" in late and not w.toasts
    late["_win_over"] = True
    w._rec_go_ahead(late["id"])
    assert tr("conn_count_own", own=2, max=2) in w.asked[-1]
    assert tr("conn_k_player") in w.asked[-1] and tr("conn_k_recording") in w.asked[-1]


def test_the_limit_set_on_the_source_wins_over_the_providers(app, tmp_path):
    """The source's own page says how many connections at once
    (core/connections.own_limit): its word over what the provider said, for
    every source of the account (b is a's account added again)."""
    from dopeiptv.core import connections as cn
    w, rec, spawned = _setup(tmp_path)
    w.plays(A7, 7)
    w.client.max_connections = 1                    # the provider says one
    w.playlist_store.items["b"]["options"] = {cn.OWN_KEY: "2"}
    w.playlist_store.items["a"]["options"] = {cn.REC_MORE_KEY: "true"}
    _start_now(rec, _due(rec, "Film", A8, 8))
    assert spawned == ["Film"] and not w.toasts     # room for it beside the player
    late = _due(rec, "Late", "http://a.example.com/live/u/p/9.ts", 9)
    _start_now(rec, late)
    assert spawned == ["Film"] and late["_held"]    # two in use: full
    # No limit: never asked, never held - nothing of the app's would be one too many.
    w.playlist_store.items["b"]["options"] = {cn.OWN_KEY: cn.OWN_NONE}
    rec.tick()
    assert spawned == ["Film", "Late"] and not w.asked
    # Back to Automatic: the provider's one again, and unknown stays asked first.
    w.playlist_store.items["b"]["options"] = {}
    assert w._conn_limit() == 1
    w.client.max_connections = None
    assert w._conn_limit() is None


def test_room_for_more_but_recordings_kept_off_another_connection(app, tmp_path):
    """The account allows two, yet a recording opens no second connection
    while the player holds one where its source says its recordings may not
    (core/connections.rec_more, on by default): it waits, the note's
    question says why, Record anyway opens it; turned on again, it starts by
    itself at the next look."""
    from dopeiptv.core import connections as cn
    w, rec, spawned = _setup(tmp_path)
    w.plays(A7, 7)
    w.client.max_connections = 2
    w.playlist_store.items["a"]["options"] = {cn.REC_MORE_KEY: "false"}
    job = _due(rec, "Film", A8, 8)
    _start_now(rec, job)
    assert not spawned and job["_held"] and len(w.toasts) == 1
    w._rec_go_ahead(job["id"])
    assert tr("rec_held_alone") in w.asked[-1] and not spawned
    w.playlist_store.items["a"]["options"] = {}
    rec.tick()
    assert spawned == ["Film"]
    # Nothing of the app's on the account: off or on, the recording takes the first.
    rec.cancel(job["id"])
    w.playlist_store.items["a"]["options"] = {cn.REC_MORE_KEY: "false"}
    w.player.current_url = None
    _start_now(rec, _due(rec, "News", A8, 8))
    assert spawned == ["Film", "News"]


def test_nothing_of_the_apps_on_its_account_opens_it(app, tmp_path):
    """Another account's channel plays (c): the recording of a's is a's
    first connection. b is a's account added again: its recording waits."""
    w, rec, spawned = _setup(tmp_path)
    w.plays("http://a.example.com/live/w/p/7.ts", 7)
    w._playing_src = ("c", "C")                     # c's channel plays
    _start_now(rec, _due(rec, "Film", A8, 8))
    assert spawned == ["Film"] and not w.toasts
    rec.cancel(rec.jobs[-1]["id"])
    w._playing_src = ("b", "B")                     # the same account as a
    job = _due(rec, "News", A8, 8)
    _start_now(rec, job)
    assert spawned == ["Film"] and job["_held"]


def test_its_channel_playing_is_recorded_from_the_rewind_buffer(app, tmp_path):
    w, rec, spawned = _setup(tmp_path)
    buf = Buffer(A7)
    w.plays(A7, 7, dvr=buf)
    job = _due(rec, "News", A7, 7)
    start = time.time() - 120                       # the padding before, in the buffer
    rec.update_job_times(job["id"], start, job["stop"])
    rec.tick()
    assert not spawned and not w.toasts
    assert job["status"] == "recording" and job["inplayer"] and job["recorder"] is not None
    assert len(buf.asked) == 1 and abs(buf.asked[0][1] - start) < 1, "from its start"
    assert job["path"] == buf.asked[0][0] and not w.player.recorded


def test_its_channel_playing_without_a_buffer_rides_the_players_stream(app, tmp_path):
    """A portal's recording (its address asked at the start) on the channel
    that plays: no address asked, the player's stream recorded."""
    w, rec, spawned = _setup(tmp_path)
    w.plays(A7, 7)
    now = time.time()
    job = rec.add_job("", "Show", now + H, now + 2 * H, channel="Show",
                      extra={"source": "a", "source_kind": "stalker",
                             RecordingManager.LATER: {"source": "a", "stream_id": 7}})
    rec.address_for = lambda j: pytest.fail("no address asked")
    _start_now(rec, job)
    assert job["status"] == "recording" and job["inplayer"] and job["recorder"] is None
    assert w.player.recorded == [job["path"]] and job["url"] == A7 and not spawned
    # Another source's channel 7 is another channel.
    other = rec.add_job("", "Other", now + H, now + 2 * H,
                        extra={"source": "c", RecordingManager.LATER: {"source": "c",
                                                                      "stream_id": 7}})
    rec.address_for = lambda j: None
    _start_now(rec, other)
    assert other["status"] == "failed" and len(w.player.recorded) == 1


def test_an_archive_of_its_channel_is_not_what_airs(app, tmp_path):
    w, rec, spawned = _setup(tmp_path)
    w.plays(A7, 7)
    w._playing_catchup = True                       # a programme from the archive
    job = _due(rec, "News", A7, 7)
    _start_now(rec, job)
    assert job["_held"] and not w.player.recorded and not spawned


def test_held_past_its_stop_time_it_fails_saying_why(app, tmp_path):
    w, rec, spawned = _setup(tmp_path)
    w.plays(A7, 7)
    job = _due(rec, "Film", A8, 8)
    _start_now(rec, job)
    assert job["_held"]
    rec.update_job_times(job["id"], time.time() - 60, time.time() - 1)
    job["_held"] = True                             # it waited until then
    rec.tick()
    assert job["status"] == "failed" and job["error"] == RecordingManager.NO_ROOM
    assert rec_reason(job["error"]) == tr("rec_reason_no_room") and not spawned


# -- every connection taken: the recording wins after 30 s (#52) ---------------------------

def _full(tmp_path):
    """The account allows one, known; channel 7 plays; Film (8) comes due."""
    w, rec, spawned = _setup(tmp_path)
    w.plays(A7, 7)
    w.client.max_connections = 1
    job = _due(rec, "Film", A8, 8)
    _start_now(rec, job)
    return w, rec, spawned, job


def test_on_a_full_account_what_plays_stops_after_30_seconds(app, tmp_path):
    from dopeiptv.ui.mw_recording import REC_WINS_S
    w, rec, spawned, job = _full(tmp_path)
    assert not spawned and job["status"] == "scheduled" and job["_held"]
    assert abs(job["_wins_at"] - (time.time() + REC_WINS_S)) < 2
    assert not w.toasts, "not the held note: the question says what happens"
    at = time.strftime("%H:%M:%S", time.localtime(job["_wins_at"]))
    assert tr("rec_wins_row", time=at) in w._job_item(job)["name"]
    rec.tick()
    assert not spawned and w.player.stops == 0, "nothing stops before its time"
    job["_wins_at"] = time.time() - 1                 # 30 s on, nobody answered
    rec.tick()
    assert w.player.stops == 1 and spawned == ["Film"]
    rec.tick()
    assert w.player.current_url is None, "what played stays stopped"


def test_the_question_says_when_and_record_now_stops_it_at_once(app, tmp_path):
    w, rec, spawned, job = _full(tmp_path)
    w.answer = None                                   # closed early: the deadline holds
    w._rec_win_ask(job["id"])
    at = time.strftime("%H:%M:%S", time.localtime(job["_wins_at"]))
    assert w.asked[-1] == tr("rec_wins_body", title="Film", time=at)
    assert w.until == job["_wins_at"] and not spawned and "_win_asking" not in job
    w.answer = 0                                      # Record now
    w._rec_win_ask(job["id"])
    assert w.player.stops == 1 and spawned == ["Film"]


def test_record_anyway_during_the_countdown_is_record_now(app, tmp_path):
    w, rec, spawned, job = _full(tmp_path)
    w._rec_go_ahead(job["id"])                        # the row's menu
    assert not w.asked and w.player.stops == 1 and spawned == ["Film"]
    assert not job.get("_go_ahead"), "never one connection more"


def test_no_answer_until_the_deadline_records(app, tmp_path):
    w, rec, spawned, job = _full(tmp_path)
    job["_wins_at"] = time.time() - 1
    w.answer = None                                   # the question closed itself
    w._rec_win_ask(job["id"])
    assert spawned == ["Film"]


def test_keep_watching_skips_it_and_its_row_says_why(app, tmp_path):
    w, rec, spawned, job = _full(tmp_path)
    w.answer = 1
    w._rec_win_ask(job["id"])
    assert job["status"] == "cancelled" and job["error"] == RecordingManager.SKIPPED
    assert rec_reason(job["error"]) == tr("rec_reason_kept_watching")
    assert tr("rec_reason_kept_watching") in w._job_item(job)["name"]
    job["_wins_at"] = time.time() - 1
    rec.tick()
    assert not spawned and w.player.stops == 0 and w.player.current_url == A7
    assert not rec.skip(job["id"]), "only one waiting to start"


def test_an_unknown_limit_holds_it_as_before(app, tmp_path):
    w, rec, spawned = _setup(tmp_path)
    w.plays(A7, 7)                                    # the provider says nothing
    job = _due(rec, "Film", A8, 8)
    _start_now(rec, job)
    assert "_wins_at" not in job and len(w.toasts) == 1 and w.player.stops == 0


def test_room_its_source_keeps_its_recordings_off_holds_it_as_before(app, tmp_path):
    """Two allowed, one in use, the source's recordings kept to one
    connection (core/connections.rec_more off): not every connection is
    taken - it waits with Record anyway, nothing stopped."""
    w, rec, spawned = _setup(tmp_path)
    w.plays(A7, 7)
    w.client.max_connections = 2
    w.playlist_store.items["a"]["options"] = {"rec_more": "false"}
    job = _due(rec, "Film", A8, 8)
    _start_now(rec, job)
    assert "_wins_at" not in job and len(w.toasts) == 1 and w.player.stops == 0


def test_a_recording_of_what_plays_is_never_cut_off_for_another(app, tmp_path):
    w, rec, spawned = _setup(tmp_path)
    w.plays(A7, 7)
    w.client.max_connections = 1
    rec.jobs.append({"id": "hand", "title": "By hand", "status": "recording", "inplayer": True,
                     "start": time.time(), "stop": None, "url": A7})
    job = _due(rec, "Film", A8, 8)
    _start_now(rec, job)
    assert "_wins_at" not in job and len(w.toasts) == 1


def test_no_room_once_it_stopped_it_waits_as_before(app, tmp_path):
    from dopeiptv.ui.mw_recording import REC_WAY_S
    w, rec, spawned, job = _full(tmp_path)
    w.player.stop_btn = SimpleNamespace(click=lambda: None)   # the stream does not let go
    job["_wins_at"] = time.time() - 1
    rec.tick()
    assert not spawned and job["_way_made"]
    job["_way_made"] -= REC_WAY_S + 1
    rec.tick()
    assert not spawned and job["_win_over"] and len(w.toasts) == 1
    assert tr("rec_waiting_room") in w._job_item(job)["name"]


def test_a_question_that_waits_for_nobody_closes_itself(app):
    from PyQt6.QtWidgets import QDialog

    from dopeiptv.ui.mw_recording import close_unanswered
    d = QDialog()
    close_unanswered(d, time.time() + 60, stay=lambda: False)
    assert d.exec() == QDialog.DialogCode.Rejected
    d = QDialog()
    close_unanswered(d, time.time() - 1)
    assert d.exec() == QDialog.DialogCode.Rejected


def test_without_a_window_to_ask_it_opens_as_before(app, tmp_path):
    w, rec, spawned = _setup(tmp_path)
    w.plays(A7, 7)
    rec.may_open = None
    _start_now(rec, _due(rec, "Film", A8, 8))
    assert spawned == ["Film"]


# -- server mode in the window: a device watching is never cut off --------------------------

class Restream:
    """Server mode's channels on a (the restream as the window asks it): each
    one's stream id and how many devices watch it; *limit* the account's."""

    def __init__(self, limit, channels):
        self.limit = limit
        self.channels = [{"sid": sid, "viewers": n} for sid, n in channels]
        self.idle_only: list[bool] = []
        self.sessions: dict = {}

    def in_use(self, source=None, wait=True):
        return len(self.channels) if source in (None, "a") else 0

    def make_room(self, source, own, keep=None, idle_only=False):
        self.idle_only.append(idle_only)
        over = own + len(self.channels) - self.limit
        gone = 0
        for ch in sorted(self.channels, key=lambda c: c["viewers"]):
            if over <= 0:
                break
            if idle_only and ch["viewers"]:
                continue
            self.channels.remove(ch)
            over -= 1
            gone += 1
        return gone

    def session_of(self, source, stream):
        return self.sessions.get((source, stream))

    def watched(self):
        return sorted(ch["sid"] for ch in self.channels)


def _with_server(tmp_path, limit, channels):
    from dopeiptv.ui.mw_server import _ServerMixin

    class Served(Window, _ServerMixin):
        pass

    w, rec, spawned = _setup(tmp_path)
    w.__class__ = Served
    w._home = SimpleNamespace(restream=Restream(limit, channels))
    w.client.max_connections = limit
    return w, rec, spawned


def test_room_made_from_a_channel_nobody_watches_never_from_one_a_device_watches(app, tmp_path):
    from dopeiptv.core import connections as cn
    w, rec, spawned = _with_server(tmp_path, 2, [("9", 1), ("10", 0)])
    w.playlist_store.items["a"]["options"] = {cn.REC_MORE_KEY: "true"}   # beside the device's
    _start_now(rec, _due(rec, "Film", A8, 8))
    assert spawned == ["Film"] and not w.toasts
    assert w._home.restream.watched() == ["9"], "the idle channel let go, the watched kept"
    assert all(w._home.restream.idle_only)


def test_a_full_account_with_a_device_watching_holds_the_recording_until_it_stops(app, tmp_path):
    w, rec, spawned = _with_server(tmp_path, 1, [("9", 1)])
    job = _due(rec, "Film", A8, 8)
    _start_now(rec, job)
    assert not spawned and job["_held"] and len(w.toasts) == 1
    assert "_wins_at" not in job, "a device holds the room: never cut off for it"
    assert w._home.restream.watched() == ["9"], "the device goes on watching"
    w._rec_go_ahead(job["id"])                      # Record anyway: asked, with the device named
    assert tr("conn_k_server") in w.asked[-1]
    w.asked.clear()
    w._home.restream.channels[0]["viewers"] = 0     # the device stopped
    w.answer = 1
    rec.tick()
    assert spawned == ["Film"] and not w.asked
    assert w._home.restream.watched() == []


def test_record_anyway_and_the_recorders_last_step_never_cut_off_a_device(app, tmp_path):
    w, rec, spawned = _with_server(tmp_path, 1, [("9", 1)])
    job = _due(rec, "Film", A8, 8)
    _start_now(rec, job)
    w.answer = 0                                    # Go ahead anyway
    w._rec_go_ahead(job["id"])
    assert spawned == ["Film"]
    w._server_rec_room(job)                         # what the recorder asks before its spawn
    assert w._home.restream.watched() == ["9"] and w._home.restream.idle_only[-1] is True


def test_its_channel_streamed_to_a_device_is_recorded_from_that_buffer(app, tmp_path):
    w, rec, spawned = _with_server(tmp_path, 1, [("8", 1)])
    buf = Buffer(A8)
    w._home.restream.sessions[("a", "8")] = buf
    job = _due(rec, "Film", A8, 8)
    _start_now(rec, job)
    assert not spawned and job["status"] == "recording" and job.get("background")
    assert job["recorder"] is not None and buf.asked and buf.asked[0][0] == job["path"]
    assert w._home.restream.watched() == ["8"] and not w.toasts


def test_a_held_record_now_is_said_on_a_card_until_it_records(app, tmp_path, monkeypatch):
    """Record now on another channel while the account's one connection is
    in use: held as a scheduled one is, but said on a decision card with
    Record anyway - the person just asked for it - not a count on the bell.
    The card goes once the recording starts; a scheduled one keeps the
    bell's message."""
    from dopeiptv.ui import mw_recording

    dismissed: list[str] = []
    monkeypatch.setattr(mw_recording, "hub_of",
                        lambda _w: SimpleNamespace(dismiss_key=dismissed.append))
    w, rec, spawned = _setup(tmp_path)
    cards: list[dict] = []

    def toast(text, _ms, on_click, label=None, decide=False, key=None):
        cards.append({"text": text, "go": on_click, "label": label, "decide": decide, "key": key})
    w._show_action_toast = toast
    w.plays(A7, 7)
    now = time.time()
    job = rec.add_job(A8, "Film", now, now + H, channel="Film",
                      extra={"source": "a", "source_kind": "xtream", "stream_key": "8",
                             mw_recording.BY_HAND: True})
    assert not spawned and job["_held"], "never a second connection silently"
    assert len(cards) == 1 and cards[0]["decide"], "a card, not the bell"
    assert cards[0]["text"] == tr("rec_held_now", title="Film")
    assert cards[0]["label"] == tr("rec_record_anyway")
    assert cards[0]["key"] == f"rec_held:{job['id']}"
    w._rec_held_cards_settle()
    assert not dismissed, "still waiting: the card stays"
    w.answer = 0                                    # Record anyway, Go ahead anyway
    cards[0]["go"]()
    assert spawned == ["Film"]
    w._rec_held_cards_settle()
    assert dismissed == [f"rec_held:{job['id']}"], "recording: the card goes"
    # A scheduled one held: the bell's message, as before.
    late = _due(rec, "Late", A8, 8)
    rec.jobs.remove(job)
    _start_now(rec, late)
    assert late["_held"] and len(cards) == 2 and not cards[1]["decide"]
    assert tr("rec_held", title="Late") in cards[1]["text"]


@pytest.mark.parametrize("action", ["cancel", "refused", "switch", "player", "same", "stale"])
def test_record_now_identifies_the_channel_by_source_and_stream(app, tmp_path, action):
    """A and B both have channel 42. A keeps playing while browsing B."""
    from PyQt6.QtWidgets import QMenu

    w, rec, spawned = _setup(tmp_path)
    a = "http://a.example.com/live/u/p/42.ts"
    b = "http://b.example.com/live/u/p/42.ts"
    w.plays(a, 42)
    w.player.isVisible = lambda: True
    w.playback_mode = lambda: "embedded"
    w.channel_display_name = lambda it: it["name"]
    w.playlist_store.active_id = "b"
    w.client.live_url = lambda sid, fmt: b
    row = {"stream_id": 42, "name": "B 42"}
    menu = QMenu()
    if action == "player":
        w._build_record_menu(menu, w._playing_item, from_player=True)
    else:
        if action == "same":
            w.playlist_store.active_id = "a"
            w.client.live_url = lambda sid, fmt: a
            row = dict(w._playing_item)
        w._build_record_menu(menu, row)
    if action == "stale":
        w.playlist_store.active_id = "a"  # the menu outlived its source
    w.answer = 2 if action == "cancel" else 0
    w.play_live_channel = lambda it: w.plays(b, it["stream_id"]) if action == "switch" else None
    label = (tr("rec_record_now_duration", duration=tr("dur_30min")) if action == "switch"
             else tr("rec_record_now_until_stopped"))
    next(act for act in menu.actions() if act.text() == label).trigger()
    assert not spawned
    assert len(w.asked) == (1 if action in ("cancel", "refused", "switch") else 0)
    if action in ("cancel", "refused", "stale"):
        assert not rec.jobs and not w.player.recorded
        return
    job, = rec.jobs
    assert job["inplayer"] and w.player.recorded == [job["path"]]
    if action == "switch":
        assert (job["source"], job["url"], job["title"]) == ("b", b, "B 42")
        assert job["stop"] is not None
    else:
        assert (job["source"], job["url"], job["title"]) == ("a", a, "Ch 42")
        assert job["stop"] is None


def test_record_now_marks_its_job_as_asked_for_by_hand(app, tmp_path):
    from dopeiptv.ui import mw_recording

    added: list[dict] = []
    w = Window(SimpleNamespace(jobs=[], add_job=lambda *a, **k: added.append(k["extra"]),
                               directory=lambda: str(tmp_path)))
    w.client = SimpleNamespace(live_url=lambda sid, fmt: f"http://a.example.com/live/u/p/{sid}.ts")
    w.channel_display_name = lambda it: it["name"]
    w._record_in_background({"stream_id": 8, "name": "Film"}, "Film", time.time(), None, "")
    assert added and added[0][mw_recording.BY_HAND] is True and added[0]["source"] == "a"


def test_the_wait_for_the_home_server_s_word_is_never_stored():
    """Its stamp is on the monotonic clock (D-L5): a stored one would mean
    nothing after a restart."""
    saved = RecordingManager._saved({"title": "News", "_win_shared_at": 12.5,
                                     "_win_unknown": True})
    assert saved == {"title": "News"}


@pytest.mark.parametrize("where", ["callback", "count"])
def test_a_counting_error_holds_the_job_until_a_successful_check(app, tmp_path, monkeypatch, where):
    w, rec, spawned = _setup(tmp_path)
    job = _due(rec, "News", A7, 7)

    def fail(*args, **kwargs):
        raise RuntimeError("count unavailable")

    with monkeypatch.context() as m:
        if where == "callback":
            m.setattr(rec, "may_open", fail)
        else:
            m.setattr(w, "_conn_uses", fail)
        _start_now(rec, job)
        assert not spawned and job["status"] == "scheduled" and job["_held"]
    rec.tick()
    assert spawned == ["News"]


# -- the countdown is this start's, in this window ------------------------------------------

def _again(tmp_path):
    """The app started anew on the same settings, another channel playing."""
    s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    rec = RecordingManager(s)
    rec._timer.stop()
    rec.recorder = lambda: ("ffmpeg", "/bin/true")
    spawned: list[str] = []
    rec._spawn = lambda j: (spawned.append(j["title"]), j.update(status="recording", proc=None))
    w = Window(rec)
    rec.may_open = w._rec_may_open
    w.plays(A7, 7)
    w.client.max_connections = 1
    return w, rec, spawned


def test_the_app_started_anew_within_a_countdown_asks_anew(app, tmp_path):
    """The old deadline was kept with the job: the next start stopped what
    played at once, unasked - and one closed with its question open waited
    for that question's answer until the programme was over."""
    from dopeiptv.ui.mw_recording import REC_WINS_S
    w, rec, _spawned, job = _full(tmp_path)
    w._choice_dialog = lambda *a, **k: rec.shutdown()       # closed while it asks
    w._rec_win_ask(job["id"])
    kept = rec.settings.value("recording_jobs")
    assert "Film" in kept and "_win" not in kept and "_way_made" not in kept
    w2, rec2, spawned = _again(tmp_path)
    rec2.tick()
    film = rec2.jobs[0]
    assert w2.player.stops == 0 and not spawned
    assert abs(film["_wins_at"] - (time.time() + REC_WINS_S)) < 2
    film["_wins_at"] = time.time() - 1
    rec2.tick()
    assert w2.player.stops == 1 and spawned == ["Film"]


def test_a_list_an_older_version_wrote_with_a_countdown_is_read_without_it(app, tmp_path):
    import json
    _w, rec, _spawned, job = _full(tmp_path)
    rec.settings.setValue("recording_jobs", json.dumps([{
        **rec._saved(job), "_wins_at": time.time() - 60, "_win_asking": True,
        "_way_made": 1.0, "_win_over": True}]))
    rec.settings.sync()
    w2, rec2, _ = _again(tmp_path)
    rec2.tick()
    assert w2.player.stops == 0 and rec2.jobs[0]["_wins_at"] > time.time()
    assert not {"_win_asking", "_way_made", "_win_over"} & set(rec2.jobs[0])


def test_put_off_during_its_countdown_it_counts_down_anew_at_its_new_time(app, tmp_path):
    w, rec, spawned, job = _full(tmp_path)
    asked: list[bool] = []

    def put_off(*_a, stay, **_k):
        asked.append(stay())
        rec.update_job_times(job["id"], time.time() + H, time.time() + 2 * H)
        asked.append(stay())
    w._choice_dialog = put_off
    w._rec_win_ask(job["id"])
    assert asked == [True, False], "its question closes with it"
    assert not [k for k in job if k.startswith(("_win", "_way"))]
    job["start"] = time.time() - 1                      # an hour on
    rec.tick()
    assert w.player.stops == 0 and not spawned and job["_wins_at"] > time.time() + 20


def test_another_stop_time_leaves_a_running_countdown_as_it_is(app, tmp_path):
    w, rec, spawned, job = _full(tmp_path)
    at = job["_wins_at"]
    rec.update_job_times(job["id"], job["start"], job["stop"] + 600)
    rec.tick()
    assert job["_wins_at"] == at and w.player.stops == 0 and not spawned


def test_a_countdown_goes_on_through_a_save_and_the_other_recorders_edits(app, tmp_path):
    """The window beside a `dopeiptv --server` on one list: a job added, a
    later stop set there - the countdown stays; put off there, it is gone."""
    from dopeiptv.core import rec_claims as rc
    w, rec, _spawned = _setup(tmp_path)
    folder = str(tmp_path / "claims")
    path = rec.settings.fileName()
    window = RecordingManager(QSettings(path, QSettings.Format.IniFormat),
                              claims=rc.Claims(folder, rc.WINDOW))
    server = RecordingManager(QSettings(path, QSettings.Format.IniFormat),
                              claims=rc.Claims(folder, rc.SERVER))
    for r in (window, server):
        r._timer.stop()
    window._spawn = server._spawn = lambda j: None
    w.rec, window.may_open = window, w._rec_may_open
    w.plays(A7, 7)
    w.client.max_connections = 1
    job = _due(window, "Film", A8, 8)
    _start_now(window, job)
    at = job["_wins_at"]
    _due(window, "Later", A8, 9)
    server.refresh_shared()
    theirs = next(j for j in server.jobs if j["id"] == job["id"])
    assert "_wins_at" not in theirs
    for late in (False, True):
        theirs.pop("_elsewhere", None)              # as one the server may edit
        server.update_job_times(job["id"], time.time() + H if late else job["start"],
                                time.time() + 2 * H)
        window.refresh_shared()
        assert job["stop"] == theirs["stop"]
        assert job.get("_wins_at") == (None if late else at)
