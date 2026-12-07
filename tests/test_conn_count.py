"""The account's connections counted by the app alone (ui/mw_connections.py,
core/connections.py): its own against the limit the account gives, nothing
asked of the provider for it and nothing of another device said - a
provider's own count is too often wrong (0 while another device plays). One
sentence everywhere ("dopeIPTV uses 1 of 1 connections"), the account's
line in Settings kept whole fact by fact where it wraps, and rewind Off said
where the buffer is read (teletext, stream analysis)."""
from __future__ import annotations

import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from dopeiptv.i18n import tr  # noqa: E402

_APP = QApplication.instance() or QApplication([])


class _S(dict):
    def value(self, key, default=None):
        return self.get(key, default)


class _Store:
    active_id = "a"

    def get(self, pid):
        return {"id": pid, "kind": "xtream", "server": "http://p.example.com",
                "username": "u", "password": "p"} if pid == "a" else None

    def playlists(self):
        return [self.get("a")]


def _window(limit=1):
    from dopeiptv.ui.mw_connections import _ConnectionsMixin
    from dopeiptv.ui.mw_recording import _RecordingMixin

    class W(_ConnectionsMixin, _RecordingMixin):
        def __init__(self):
            self.client = SimpleNamespace(max_connections=limit)
            self.player = SimpleNamespace(current_url=None, _dvr=None, _dvr_pool=None)
            self.rec = SimpleNamespace(jobs=[], tick=lambda: None)
            self._multiview_win = None
            self.playlist_store = _Store()
            self.settings = _S(mv_stop_docked="false")
            self._failover_source = None
            self.cast = SimpleNamespace(active=None)
            self._cast_ctx = None
            self.pool = object()
            self.asked: list[str] = []
            self.answer = 1

        def _choice_dialog(self, title, message, options, dont_ask_setting=None):
            self.asked.append(message)
            return self.answer
    return W()


@pytest.fixture
def no_requests(monkeypatch):
    """Nothing is asked of the provider: no worker started, no client made."""
    from dopeiptv.providers import client
    from dopeiptv.ui import mw_connections
    sent: list = []
    monkeypatch.setattr(mw_connections, "run_async", lambda *a, **k: sent.append(a))
    monkeypatch.setattr(client, "make_client", lambda *a, **k: sent.append(a))
    return sent


def _playing(w):
    w.player.current_url = "http://p.example.com/live/u/p/1.ts"
    w._last_playback = {"url": w.player.current_url, "kind": "live"}


def test_one_more_is_asked_about_from_the_apps_own_count(no_requests):
    w = _window(limit=1)
    _playing(w)
    assert not w._conn_ok_multiview(None, "http://p.example.com/live/u/p/2.ts")
    said = w.asked[-1]
    assert tr("conn_count_own", own=1, max=1) in said
    assert "other devices" not in said and not no_requests
    # Nothing of the app's on it: room, whatever another device may hold.
    x = _window(limit=1)
    assert x._conn_ok_multiview(None, "http://p.example.com/live/u/p/2.ts")
    assert not x.asked and not no_requests


def test_any_limit(no_requests):
    w = _window(limit=3)
    _playing(w)
    assert w._conn_ok_multiview(None, "http://p.example.com/live/u/p/2.ts")
    assert not w.asked
    assert w._conn_count_text("a") == tr("conn_count_own", own=1, max=3)
    assert tr("conn_count_own", own=1, max=3).startswith("dopeIPTV")


def test_a_recording_that_comes_due_waits_for_nothing(no_requests):
    from dopeiptv.core.recording import RecordingManager
    assert not hasattr(RecordingManager, "WAIT")
    w = _window(limit=2)
    _playing(w)
    w._rec_plays = lambda _j: False
    w._rec_more = lambda _source: True                      # its source lets them
    j = {"id": "j1", "source": "a", "url": "http://p.example.com/live/u/p/9.ts",
         "status": "scheduled"}
    assert w._rec_may_open(j) == RecordingManager.OPEN       # 1 + 1 of 2
    assert not no_requests


def test_a_buffer_whose_connection_gave_up_holds_none(no_requests):
    # N1: the pool's sessions counted as the server's recorder counts them -
    # one whose connection gave up, or stopped, holds none: the channel on
    # screen set apart for a device's session of its own is no second use.
    w = _window(limit=1)

    def held(state, n):
        return SimpleNamespace(streaming=True, state=state, source="a",
                               url=f"http://p.example.com/live/u/p/{n}.ts",
                               held_only_by=lambda _who: False)
    sessions = [held("streaming", 1), held("failed", 2), held("stopped", 3),
                held("reconnecting", 4)]
    w.player._dvr_pool = SimpleNamespace(sessions=sessions)
    uses = w._conn_uses()
    assert [u.url[-4:] for u in uses] == ["1.ts", "4.ts"], uses
    assert not no_requests


def test_diagnostics_says_the_apps_own_and_asks_nothing(no_requests):
    w = _window(limit=1)
    w._tuner_boxes = lambda: []
    w._satip_servers = lambda: []
    heads = [t for k, t in w._in_use_lines() if k == "head"]
    assert tr("conn_count_own", own=0, max=1) in heads[0]
    assert "…" not in heads[0] and not no_requests


def test_the_provider_machinery_is_gone():
    from dopeiptv.core import connections
    from dopeiptv.providers.client import XtreamClient
    from dopeiptv.ui import mw_connections
    for name in ("_conn_ask_provider", "_conn_fresh", "_conn_tells", "_conn_ask_due"):
        assert not hasattr(mw_connections._ConnectionsMixin, name), name
    assert not hasattr(connections, "FRESH_SECS")
    c = XtreamClient("http://p.example.com", "u", "p")
    assert not hasattr(c, "account_seen")


def test_account_info_keeps_the_limit(monkeypatch):
    from dopeiptv.providers.client import XtreamClient
    c = XtreamClient("http://p.example.com", "u", "p")
    monkeypatch.setattr(c, "_api", lambda *a, **k: {
        "user_info": {"max_connections": "2", "active_cons": "0"}})
    assert c.account_info()["user_info"]["max_connections"] == "2"
    assert c.max_connections == 2
    monkeypatch.setattr(c, "_api", lambda *a, **k: {"user_info": {"status": "Active"}})
    c.account_info()
    assert c.max_connections == 2               # an answer without a limit keeps it


def test_the_account_line_wraps_between_facts_only():
    from dopeiptv.ui.mw_settings import _SettingsMixin
    from dopeiptv.ui.widgets import PARTS_SEP, parts_line
    assert parts_line(["Xtream Codes", "", None, "Status: Active"]) == \
        "Xtream Codes" + PARTS_SEP + "Status: Active"
    text = _SettingsMixin._format_account(None, {"user_info": {
        "status": "Active", "is_trial": "1", "exp_date": "0", "max_connections": "2"}})
    facts = text.split(PARTS_SEP)
    assert len(facts) == 3 and all(" " not in f for f in facts)
    assert facts[0] == f"{tr('account_status')}: Active ({tr('account_trial')})".replace(" ", " ")
    assert facts[2] == tr("conn_count_own", own=0, max=2).replace(" ", " ")
    assert "     " not in text


def test_rewind_off_is_said_where_the_buffer_is_read():
    from dopeiptv.core.local_buffer import rewind_off
    from dopeiptv.ui.ts_analysis_dialog import status_text
    assert rewind_off(_S(live_rewind_minutes="0")) and rewind_off(_S(live_rewind_minutes=0))
    assert not rewind_off(_S()) and not rewind_off(_S(live_rewind_minutes="2"))
    assert not rewind_off(None) and not rewind_off(_S(live_rewind_minutes="x"))
    said = status_text("rewind_off")
    assert tr("setting_live_rewind") in said and tr("tab_playback") in said
