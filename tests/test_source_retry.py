"""One automatic attempt after reconnects, including delayed Qt callbacks."""
from __future__ import annotations

import time
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from dopeiptv.core import nerd, privacy
from dopeiptv.core.every_source import play_key
from dopeiptv.services import search_sources as ss
from dopeiptv.ui import main_window, source_retry as retry
from dopeiptv.ui.main_window import MainWindow
from dopeiptv.ui.mw_failover import _FailoverMixin
from tests.test_source_capacity import Window
from tests.test_source_release import Player
from tests.test_source_switch import Settings, channel, create, forbidden, load


class Host(Window, _FailoverMixin):
    _auto_reconnect_live = MainWindow._auto_reconnect_live
    _playback_error = MainWindow._playback_error
    _reconnect_live = MainWindow._reconnect_live
    _retry_last_stream = MainWindow._retry_last_stream
    _invalidate_play_jobs = MainWindow._invalidate_play_jobs

    def _start_playback(self, url, title, icon, key, kind, record):
        assert not record
        self.plays.append((url, key, self._conn_player_source()))
        self._failover_leave(url, key)
        self._invalidate_play_jobs()
        self._last_playback = {"kind": kind, "key": key, "item": None, "url": url}

    def advance(self):
        work, done = self.jobs.pop(0)
        done(work())


@pytest.fixture
def host(monkeypatch):
    for k in ("http_proxy", "all_proxy", "https_proxy"):
        monkeypatch.delenv(k, raising=False)
        monkeypatch.delenv(k.upper(), raising=False)
    monkeypatch.setattr(nerd, "set_source", lambda *_: None)
    w = Host()
    w.settings = Settings({retry.KEY: "true"})
    w.player = Player()
    w.player.isVisible = lambda: True
    w.player.playback_position = lambda: 10
    w.player.current_url = "https://a.invalid/42"
    w.rec.finish_all_inplayer = Mock()
    w._contest = NS(drop=lambda *_: False)
    w._playing_src = ("a", "Alpha")
    w._playing_key = w._err_last_key = 42
    w._last_playback = {"kind": "live", "key": 42, "item": channel(42), "url": w.player.current_url}
    w._sa_play_gen = w._diag_gen = 0
    w._sa_who = lambda: ("main", False, True)
    w._profile_kids = w._offline = lambda: False
    w._hs_paired = lambda: None
    w._player_fs = False
    w._stream_retries = w.MAX_STREAM_RETRIES = 2
    w._last_stream_error_ts = time.time()
    w.jobs, w.plays, w.timers, w.pool = [], [], [], None
    w._title_failed = lambda: False
    w._show_stream_error, w._show_toast, w._arm_slow_reconnect = Mock(), Mock(), Mock()
    w._release_wake = w._health_failed = w._health_stuck = w._health_drop = Mock()
    w._events_failed = w._discord_stopped = w._ms_leave = w._together_stopped = Mock()
    w._try_failover = w._diagnose_stream_failure = w._early_probe_definitive = forbidden
    w.stream_error, w._set_status, w.play_live_channel, w._health_retry = Mock(), Mock(), Mock(), Mock()
    store = ss.Sources(make_client=create, guide_path=forbidden, open_guide=forbidden)
    a, b = load(store, "a", channel(42)), load(store, "b", channel(42, "SVT1 FHD"))
    del b.client.live_url
    w.address = Mock(wraps=b.client.live_url)
    b.client.live_url = w.address
    b.client = None
    w._sa_store = lambda: store
    w._sa_plans = lambda: [a, b]
    w._active_source = lambda: a.playlist
    w.playlist_store = NS(playlists=lambda: [a.playlist, b.playlist], active_id="a",
                          active=lambda: a.playlist)
    monkeypatch.setattr(retry, "run_async", lambda pool, job, done, failed: w.jobs.append((job, done)))
    timer = NS(singleShot=lambda ms, cb: w.timers.append(cb))
    monkeypatch.setattr(retry, "QTimer", timer)
    monkeypatch.setattr(main_window, "QTimer", timer)
    return w


@pytest.mark.parametrize("reason", ["error", "eof"])
def test_error_and_eof_share_one_handoff_after_old_stream_closes(host, reason):
    w = host
    m = w.player.video.mpv
    m.eof_reached, m.path, m.idle_active = True, "old", False
    if reason == "eof":
        w._reconnect_live(reason)
    else:
        w._playback_error(reason)
    w.advance()
    assert m.calls == [True, "stop"] and not w.address.called
    w._playback_error("late error")
    w._reconnect_live("eof")
    w._retry_last_stream()
    assert not w.jobs and not w.plays
    m.path, m.idle_active = None, True
    w.timers.pop()()
    w.advance()
    key = play_key("b", 42)
    assert w.plays == [("https://b.invalid/live/sample-user/do-not-log/42.ts", key, "b")]
    assert w.playlist_store.active_id == "a" and w._show_toast.call_count == 1
    assert not retry.pending(w)
    # A retry of B may not bounce back to A, even with Nerd enabled.
    w._failover_leave(w.plays[0][0], key)
    assert retry.try_once(w, eof=False)
    assert not w.jobs
    w._failover_stopped()
    assert w._source_switched_to is None


def test_reserved_destination_leaves_normal_eof_recovery_intact(host):
    host.rec.jobs = [{"status": "scheduled", "source": "b", "_asking": True}]
    m = host.player.video.mpv
    m.eof_reached, m.path, m.idle_active = True, "old", False
    host._reconnect_live("eof")
    host.advance()
    host._arm_slow_reconnect.assert_called_once()
    assert not retry.pending(host) and not host.plays and not host.address.called
    assert not m.calls and host.player.current_url == "https://a.invalid/42"


def test_reconnect_first_and_a_stall_is_not_an_end(host):
    host._stream_retries = 0
    host._playback_error("drop")
    host.timers.pop()()
    host.play_live_channel.assert_called_once()
    host._stream_retries = 2
    host._reconnect_live("stall")
    assert host._arm_slow_reconnect.called and not host.jobs


@pytest.mark.parametrize("block", ["stop", "zap", "profile", "permissions", "disabled",
                                   "url", "server", "capacity", "new_file", "unloaded", "private"])
def test_revalidate_before_playing_even_after_url_resolution(host, block, monkeypatch):
    w = host
    assert retry.try_once(w, eof=False)
    w.advance()
    work, done = w.jobs.pop()
    url = work()
    assert url and w.address.called
    if block == "stop":
        w._failover_stopped()
    elif block == "zap":
        w._invalidate_play_jobs()
    elif block == "profile":
        w._profile_gen = 1
    elif block == "permissions":
        w._sa_who = lambda: ("main", False, False)
    elif block == "disabled":
        w.settings[retry.KEY] = "false"
    elif block == "url":
        url = w._last_playback["url"]
    elif block == "server":
        w._hs_paired = lambda: True
    elif block == "capacity":
        w.rec.jobs = [{"status": "scheduled", "source": "b", "_asking": True}]
    elif block == "new_file":
        w.player._play_gen += 1
    elif block == "unloaded":
        w._sa_store().drop("b")
    elif block == "private":
        monkeypatch.setattr(privacy, "playing_private", lambda: True)
    done(url)
    assert not w.plays and not w._show_toast.called and not retry.pending(w)
    assert not w._failover_source


def test_timeout_invalidates_queued_retry_and_no_probe_after_late_error(host, monkeypatch):
    w = host
    MainWindow._queue_retry(w, 1500)
    core = w.player.video.mpv
    core.idle_active, core.path, core.eof_reached = False, "old", True
    monkeypatch.setattr(retry, "_WAIT_SECONDS", 0)
    w._playback_error("drop")
    w.advance()
    assert not retry.pending(w) and w._show_stream_error.called
    w.timers.pop()()
    w._playback_error("late")
    assert not w.address.called and not w.plays and not w.jobs and not w.timers
    assert not w.play_live_channel.called


def test_refused_play_restores_source_without_an_announcement(host):
    w = host
    w._start_playback = Mock()
    w._playback_error("error")
    w.advance()
    w.advance()
    assert w._start_playback.called and w._failover_source is None
    assert w._show_stream_error.called and not w._show_toast.called


def test_changed_origin_with_same_id_does_not_detach_player(host):
    host._last_playback["item"] = channel(42, "Other channel")
    host._reconnect_live("eof")
    host.advance()
    assert host._arm_slow_reconnect.called and not host.address.called
    assert not host.player.video.mpv.calls


@pytest.mark.parametrize("skip", ["off", "auto_off", "archive", "kids", "address", "movie", "mv"])
def test_unrelated_sessions_keep_their_ordinary_recovery(host, skip):
    if skip == "off":
        host.settings.clear()
    elif skip == "auto_off":
        host.settings["auto_reconnect_live"] = "false"
    elif skip == "archive":
        host._playing_catchup = True
    elif skip == "kids":
        host._profile_kids = lambda: True
    elif skip == "address":
        host._last_playback["own_buffer"] = False
    elif skip == "movie":
        host._last_playback["kind"] = "movie"
    elif skip == "mv":
        host._multiview_win = NS()
    assert not retry.applies(host) and not retry.try_once(host, eof=False)
    assert not host.jobs and not host.address.called


def _only_in_a(w):
    """The other source has no channel 42."""
    store = ss.Sources(make_client=create, guide_path=forbidden, open_guide=forbidden)
    a, b = load(store, "a", channel(42)), load(store, "b", channel(77, "Other"))
    w._sa_store = lambda: store
    w._sa_plans = lambda: [a, b]
    w.playlist_store = NS(playlists=lambda: [a.playlist, b.playlist], active_id="a",
                          active=lambda: a.playlist)
    core = w.player.video.mpv
    core.eof_reached, core.path, core.idle_active = False, None, True
    w.player.current_url = None
    w._diagnose_stream_failure = Mock()
    return w


def test_no_other_source_leaves_an_error_its_ordinary_recovery(host):
    w = _only_in_a(host)
    w._playback_error("loading failed")
    w.advance()
    w._diagnose_stream_failure.assert_called_once_with("https://a.invalid/42")
    assert not retry.pending(w) and not retry.owns_recovery(w)
    assert not w._show_stream_error.called and not w.player.video.mpv.calls
    # ...and the slow reconnect the diagnosis arms is not turned away.
    w._retry_last_stream()
    w.play_live_channel.assert_called_once()


def test_a_busy_destination_after_an_error_only_reconnects_slowly(host):
    w = host
    w.rec.jobs = [{"status": "scheduled", "source": "b", "_asking": True}]
    core = w.player.video.mpv
    core.eof_reached, core.path, core.idle_active = False, None, True
    w._playback_error("loading failed")         # the diagnosis is forbidden here
    w.advance()
    w._arm_slow_reconnect.assert_called_once()
    assert not retry.owns_recovery(w) and not w.address.called and not core.calls


def test_nothing_captured_after_an_error_goes_on_to_the_diagnosis(host):
    w = host
    w._diagnose_stream_failure = Mock()
    core = w.player.video.mpv
    core.eof_reached, core.path, core.idle_active = False, "old", False    # not provably ended
    w._playback_error("loading failed")
    assert not w.jobs and not retry.owns_recovery(w)
    w._diagnose_stream_failure.assert_called_once()
