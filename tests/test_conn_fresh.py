"""The provider asked how many of the account's connections are in use
exactly when it matters (ui/mw_connections.py): just before the app opens
one more of its own, and when the account is looked at - never in the
background, never twice within ASK_AGAIN_S, never for a source that does
not say; the person's own action waits for the answer a moment at most.
Every place says it in one sentence (core/connections.count_key), for any
limit. And rewind Off is said where the buffer is read (teletext, stream
analysis)."""
from __future__ import annotations

import os
import time
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from dopeiptv.core import connections  # noqa: E402
from dopeiptv.i18n import tr  # noqa: E402

_APP = QApplication.instance() or QApplication([])


class _S(dict):
    def value(self, key, default=None):
        return self.get(key, default)


class _Store:
    def __init__(self, kind="xtream"):
        self.active_id = "a"
        self.kind = kind

    def get(self, pid):
        return {"id": pid, "kind": self.kind, "server": "http://p.example.com",
                "username": "u", "password": "p"} if pid in ("a", "b") else None

    def playlists(self):
        return [self.get("a"), self.get("b")]


def _window(answers, limit=1, kind="xtream"):
    from dopeiptv.ui.mw_connections import _ConnectionsMixin
    from dopeiptv.ui.mw_recording import _RecordingMixin

    class W(_ConnectionsMixin, _RecordingMixin):
        def __init__(self):
            self.client = SimpleNamespace(max_connections=limit, account_seen=None)
            self.player = SimpleNamespace(current_url=None, _dvr=None, _dvr_pool=None)
            self.rec = SimpleNamespace(jobs=[], tick=lambda: self.ticks.append(1))
            self._multiview_win = None
            self.playlist_store = _Store(kind)
            self.settings = _S(mv_stop_docked="true")
            self._failover_source = None
            self.cast = SimpleNamespace(active=None)
            self._cast_ctx = None
            self.pool = object()
            self.asked: list[str] = []
            self.answer = 1
            self.ticks: list[int] = []
            self.requests = 0
            self._answers = answers

        def _choice_dialog(self, title, message, options, dont_ask_setting=None):
            self.asked.append(message)
            return self.answer
    return W()


@pytest.fixture
def worker(monkeypatch):
    """run_async as a worker would: the answer comes back on the window's
    thread a moment later (or never, for a provider that hangs)."""
    from PyQt6.QtCore import QTimer

    from dopeiptv.ui import mw_connections

    def fake(pool, fn, done, fail=None, *args):
        # fn() asks make_client(...).account_info(): stood in for by the
        # window's own list of answers.
        w = fake.window
        w.requests += 1
        info = w._answers.pop(0) if w._answers else None
        if info == "hang":
            return None
        QTimer.singleShot(20, lambda: done(info or {}))
        return None

    monkeypatch.setattr(mw_connections, "run_async", fake)
    return fake


def _spin(ms):
    end = time.monotonic() + ms / 1000
    while time.monotonic() < end:
        QApplication.processEvents()
        time.sleep(0.005)


def test_asked_just_before_one_more_and_said_in_one_sentence(worker):
    # The other app plays: the provider counts 1 of 1, the app holds none.
    w = _window([{"user_info": {"max_connections": "1", "active_cons": "1"}}])
    worker.window = w
    assert not w._conn_ok_multiview(None, "http://p.example.com/live/u/p/2.ts")
    assert w.requests == 1                              # asked, and waited for
    assert tr("conn_count", n=1, max=1, own=0, others=1) in w.asked[-1]
    # Asked again within ASK_AGAIN_S: the answer stands.
    w._conn_ok_multiview(None, "http://p.example.com/live/u/p/3.ts")
    assert w.requests == 1


def test_two_or_more_connections_any_limit(worker):
    w = _window([{"user_info": {"max_connections": "3", "active_cons": "3"}}], limit=3)
    worker.window = w
    w.player.current_url = "http://p.example.com/live/u/p/1.ts"
    w._last_playback = {"url": w.player.current_url, "kind": "live"}
    w.settings["mv_stop_docked"] = "false"
    assert not w._conn_ok_multiview(None, "http://p.example.com/live/u/p/2.ts")
    assert tr("conn_count", n=3, max=3, own=1, others=2) in w.asked[-1]
    assert tr("conn_count", n=3, max=3, own=1, others=2).startswith("3 of 3")


def test_a_provider_that_does_not_answer_is_waited_for_a_moment_only(worker, monkeypatch):
    from dopeiptv.ui import mw_connections
    monkeypatch.setattr(mw_connections, "ASK_WAIT_MS", 150)
    w = _window(["hang"])
    worker.window = w
    began = time.monotonic()
    assert w._conn_ok_multiview(None, "http://p.example.com/live/u/p/2.ts")   # room: own 0 + 1 of 1
    assert time.monotonic() - began < 2.0
    assert w.requests == 1 and not w.asked
    assert not w._conn_asking                           # let go at the deadline


def test_nothing_asked_of_a_source_that_does_not_say(worker):
    w = _window([{"user_info": {"max_connections": "1", "active_cons": "1"}}], kind="m3u")
    worker.window = w
    w._conn_ok_multiview(None, "http://p.example.com/live/u/p/2.ts")
    assert w.requests == 0
    # The source in use whose client is no Xtream account's: none either.
    x = _window([{"user_info": {}}])
    worker.window = x
    x.client = SimpleNamespace(max_connections=1)
    assert x._conn_tells("a") is None and not x._conn_ask_provider("a")
    # A file takes no connection: nothing asked.
    y = _window([{"user_info": {}}])
    worker.window = y
    assert y._conn_ok_multiview(None, "/home/me/film.mkv") and y.requests == 0


def test_offline_asks_nothing(worker, monkeypatch):
    from dopeiptv.ui import mw_connections
    monkeypatch.setattr(mw_connections.offline, "on", lambda: True)
    w = _window([{"user_info": {}}])
    worker.window = w
    assert w._conn_tells("a") is None
    assert not w._conn_ask_provider("a") and w.requests == 0


def test_an_ask_under_way_is_joined_never_sent_twice(worker):
    w = _window([{"user_info": {"max_connections": "1", "active_cons": "0"}}])
    worker.window = w
    came: list[str] = []
    assert w._conn_ask_provider("a", lambda: came.append("one"))
    assert w._conn_ask_provider("a", lambda: came.append("two"))
    assert w.requests == 1
    _spin(120)
    assert came == ["one", "two"]
    led = w._conn_ledger()
    assert led.told("a") and led.others("a") == 0 and led.limit("a") == 1


def test_a_recording_that_comes_due_asks_without_holding_anything(worker):
    from dopeiptv.core.recording import RecordingManager
    w = _window([{"user_info": {"max_connections": "2", "active_cons": "1"}}], limit=2)
    worker.window = w
    j = {"id": "j1", "source": "a", "url": "http://p.example.com/live/u/p/9.ts",
         "status": "scheduled"}
    w._rec_plays = lambda _j: False
    assert w._rec_may_open(j) == RecordingManager.WAIT
    assert not j.get("_held") and not w.asked
    assert w._rec_may_open(j) == RecordingManager.WAIT     # still waiting: not asked again
    assert w.requests == 1
    _spin(120)
    assert w.ticks                                        # the answer ticks the recorder
    # The other device holds one of two: room for the recording.
    assert w._rec_may_open(j) == RecordingManager.OPEN
    assert w.requests == 1


def test_diagnostics_asks_as_it_is_looked_at(worker):
    w = _window([{"user_info": {"max_connections": "1", "active_cons": "1"}}])
    worker.window = w
    w._tuner_boxes = lambda: []
    w._satip_servers = lambda: []
    filled: list[list] = []
    w._in_use_fill = lambda lines: filled.append(lines)
    first = [t for k, t in w._in_use_lines() if k == "head"]
    assert w.requests == 1 and tr("conn_asking") in first[0]
    assert tr("conn_count_own", own=0, max=1) in first[0]
    _spin(120)
    w._in_use_fill = None
    after = [t for k, t in w._in_use_lines(ask=False) if k == "head"]
    assert tr("conn_count", n=1, max=1, own=0, others=1) in after[0]
    assert tr("conn_asking") not in after[0]


def test_the_sentence_for_every_case():
    assert connections.count_key(1, 1, 2) == ("conn_count", {"n": 2, "max": 2, "own": 1, "others": 1})
    assert connections.count_key(0, 3, None) == ("conn_count_open", {"n": 3, "own": 0, "others": 3})
    assert connections.count_key(2, None, 5) == ("conn_count_own", {"own": 2, "max": 5})
    assert connections.count_key(1, None, None) == ("conn_count_own_open", {"own": 1})
    for key, values in (connections.count_key(1, 1, 2), connections.count_key(2, None, 5)):
        assert "?" not in tr(key, **values)


def test_rewind_off_is_said_where_the_buffer_is_read():
    from dopeiptv.core.local_buffer import rewind_off
    from dopeiptv.ui.ts_analysis_dialog import status_text
    assert rewind_off(_S(live_rewind_minutes="0")) and rewind_off(_S(live_rewind_minutes=0))
    assert not rewind_off(_S()) and not rewind_off(_S(live_rewind_minutes="2"))
    assert not rewind_off(None) and not rewind_off(_S(live_rewind_minutes="x"))
    said = status_text("rewind_off")
    assert tr("setting_live_rewind") in said and tr("tab_playback") in said
