"""Playback across catalogue changes, delayed jobs and the Qt event queue."""
from __future__ import annotations

import threading
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QApplication

from dopeiptv.core import dvr_ingest, health, nerd, privacy
from dopeiptv.core.dvr_pool import DvrPool
from dopeiptv.core.stores import HistoryStore
from dopeiptv.media import embedded, players, video_surface, video_thread
from dopeiptv.media.embedded import EmbeddedPlayer
from dopeiptv.media.side_music import SideMusic
from dopeiptv.services.resume import ResumeStore
from dopeiptv.ui import main_window
from dopeiptv.ui.main_window import MainWindow


class Settings(dict):
    value = dict.get
    setValue = dict.__setitem__


def _bind(host, cls, *names):
    for name in names:
        setattr(host, name, getattr(cls, name).__get__(host))


def _live(sid=42):
    return {"kind": "live", "item": {"stream_id": sid}, "key": sid,
            "url": f"https://a.invalid/{sid}", "title": "Alpha"}


@pytest.fixture
def window(monkeypatch):
    w = NS(_last_playback=_live(), _diag_gen=1, _diag_shown=False, _stream_retries=0,
           MAX_STREAM_RETRIES=2, player=NS(current_url="A", isVisible=lambda: True),
           _set_status=Mock(), _health_drop=Mock(), _health_retry=Mock(), _health_failed=Mock(),
           _title_failed=Mock(return_value=False),
           client=None, play_live_channel=Mock(), _start_playback=Mock(), settings=Settings(),
           rec=NS(finish_all_inplayer=Mock()), _release_wake=Mock(), stream_error=NS(hide=Mock()),
           _player_fs=False, health=NS(current="A"), pool=None, _mirror_probe_said=Mock(),
           timers=[], jobs=[], _events_failed=Mock(), _discord_stopped=Mock(),
           _ms_leave=Mock(), _together_stopped=Mock(), _show_stream_error=Mock())
    _bind(w, MainWindow, "_retry_last_stream", "_auto_reconnect_live", "_playback_error",
          "_reconnect_live", "_early_probe_definitive", "_diagnose_stream_failure",
          "_agent_replay", "_links_later", "_invalidate_play_jobs")
    monkeypatch.setattr(main_window, "QTimer", NS(singleShot=lambda ms, cb: w.timers.append(cb)))
    monkeypatch.setattr(main_window, "run_async",
                        lambda _, work, done, failed: w.jobs.append((work, done, failed)))
    return w


def test_reconnecting_the_playing_source_does_not_resolve_on_the_browsed_source(window):
    w = window
    w._playing_src = ("A", "Alpha")
    w._active_source = lambda: {"id": "B"}
    w.playlist_store = {"A": {"id": "A"}}
    w._play_other_source = Mock()
    w._retry_last_stream()
    w._play_other_source.assert_called_once_with({"id": "A"}, {"stream_id": 42},
                                                "https://a.invalid/42", "Alpha", reconnect=True)
    w.play_live_channel.assert_not_called()


@pytest.mark.parametrize("private", [True, False])
def test_retry_across_catalogues_keeps_the_same_viewing_and_health_attempt(window, private):
    w = window
    _bind(w, MainWindow, "_play_other_source", "_failover_leave", "_failover_row_for", "_last_channel",
          "_start_playback", "_play_note", "_note_playing_source", "_play_open",
          "_health_retry", "_health_begin", "_health_key", "_health_source_id",
          "_stats_begin", "_stats_what", "_stats_source", "_conn_player_source")
    w.playlist_store = NS(active_id="A", get=lambda pid: {"id": pid},
                          active=lambda: {"id": w.playlist_store.active_id})
    w._active_source = w.playlist_store.active
    w._playing_group = w._playing_src = w._last_playback = None
    w._failover_gen = 0
    w._failover_url = w._failover_source = w._failover_tried = None
    w.health = health.StreamHealth(w.settings, on=lambda: True)
    w.history = HistoryStore(w.settings)
    w.player, w.wake, w._stats_timer = Mock(), Mock(), Mock()
    for name in ("_trakt_stop_current", "_simkl_stop_current", "_history_extra",
                 "_sync_mark_play", "_sync_player_buttons", "_play_tell", "_sm_hand_over",
                 "_play_prepare", "_arm_loading", "_loop_arm", "_ytdl_arm", "_events_started",
                 "_together_started", "_stats_flush", "_discord_started", "_lb_started",
                 "_ms_started", "_player_extras", "_tv_started", "_apply_play_icon",
                 "_apply_seek_mode"):
        setattr(w, name, Mock(return_value=None))
    w._extras_gate = w._sm_takes = lambda *a: False
    w._lock_may = lambda *a, **k: True
    w._sm_remote, w._sm_ask = lambda *a: None, lambda *a: True
    w._play_may_start = w._cast_let_go = lambda *a: True
    w._play_start_at = lambda *a: 0.0
    w._play_leave = lambda url, key, catchup: w._failover_leave(url, key)
    w._item_key = lambda row: row["stream_id"]
    stages = []

    def observe(stage, key):
        stages.append((stage, privacy.playback_private("live", key), privacy.private_key(key)))

    w._watch_accounts_start = lambda kind, key, item: observe("accounts", key)
    held = False

    def gate(url, title, key, *a):
        observe("server", key)
        return held

    w._hs_gate = gate

    def play(url, title, **kwargs):
        observe("player", w._playing_key)
        assert privacy.playing_private() == privacy.title_private(title)
        return True

    w.player.play = play
    old = nerd.source()
    try:
        privacy.set_private(private)
        w._start_playback("https://a.invalid/42", "Alpha", "", 42, "live", item={"stream_id": 42})
        privacy.set_private(False)
        w.playlist_store.active_id = "B"
        # A previous attempt has set up failover but never reached the player.
        held = True
        w._retry_last_stream()
        assert stages[-1] == ("server", private, private)
        assert w._playing_key == 42 and privacy.playback_private("live", 42) == private
        held = False
        for _ in range(2):
            stages.clear()
            w._retry_last_stream()
            w.play_live_channel.assert_not_called()
            assert stages == [(s, private, private) for s in ("server", "accounts", "player")]
            assert w._playing_key == "failover:A:42" and w._conn_player_source() == "A"
            w._arm_loading.assert_called_with(None, True)
            assert (w._stats_now is None) == private
            assert len(w.history.items()) == (0 if private else 1)
            if private:
                assert not w.health.entries()
            else:
                assert w.health.current == "A:42" and w.health.entry("A:42")["starts"] == 1
        # A channel selected on B with the same numeric id is a fresh play.
        w._start_playback("https://b.invalid/42", "Beta", "", 42, "live", item={"stream_id": 42})
        assert not privacy.playing_private() and w._stats_now["name"] == "Beta"
        assert w.history.items()[0]["name"] == "Beta" and w.health.current == "B:42"
        # Last channel goes back to A's, and from there to B's.
        assert w._prev_live_from[1:3] == ("A", "https://a.invalid/42")
        w._typing = lambda: False
        w._failover_named = True
        w._last_channel()
        assert w._playing_key == "failover:A:42" and w._prev_live_from[1] == "B"
        w._last_channel()
        w.play_live_channel.assert_called_once_with({"stream_id": 42})
    finally:
        privacy.set_private(False)
        privacy.playback_stopped()
        nerd.set_source(old)


def test_save_only_after_a_frame_and_to_the_original_catalogue(window):
    w = window
    db = Settings()
    w.resume = ResumeStore(db, "B")
    w._playing_resume = ResumeStore(db, "A")
    w.resume.record("vod", 42, 400, 5400, item={"name": "Beta"})
    w._playing_resume.record("vod", 42, 900, 5400, item={"name": "Alpha"})
    w._last_playback = {"kind": "movie", "item": {"name": "Alpha"}}
    w._playing_group, w._playing_key = "vod", 42
    w._podcast_save_position, w._playback_max_pct = Mock(), 0.0
    w.player._frame_told = False
    w.player.playback_position = lambda: 0
    w.player.playback_duration = lambda: 0
    w.player.progress_percent = lambda: 0
    MainWindow._save_resume_position(w)
    assert w._playing_resume.saved_position(42, "movie") == 900
    w.player._frame_told = True
    w.player.playback_duration = lambda: 5400
    w.player.playback_position = lambda: 2000
    MainWindow._save_resume_position(w)
    assert w.resume.saved_position(42, "movie") == 400
    assert w._playing_resume.saved_position(42, "movie") == 2000


def test_retry_waits_for_probe_then_obeys_the_switch(window):
    w = window
    w._playback_error("error")
    assert len(w.jobs) == 1 and not w.timers
    w.jobs.pop()[1]((200, False))
    assert len(w.timers) == 1
    w.settings["auto_reconnect_live"] = "false"
    w.timers.pop()()
    w.play_live_channel.assert_not_called()
    w._playback_error("another error")
    assert not w.jobs and not w.timers
    assert w._show_stream_error.called


def test_retry_after_a_failed_probe_is_still_possible(window):
    window._playback_error("error")
    window.jobs.pop()[2]("network")
    window.timers.pop()()
    window.play_live_channel.assert_called_once_with({"stream_id": 42})


def test_rewind_uses_the_reconnect_setting_when_frozen_and_reopened(window, tmp_path, monkeypatch):
    monkeypatch.setattr(dvr_ingest.Ingest, "start", lambda self: None)
    pool = DvrPool(tmp_path, 600, 10**9, min_free=0)
    w = window
    w._dvr_pool = pool
    w._settings = w.settings
    w._dvr_wanted = lambda url: True
    w._live_rewind_minutes = lambda: 10
    w._dvr_source = lambda: "A"
    w._dvr_private = Mock()
    w._dvr_playing_private = lambda: False
    w._dvr_from = None
    _bind(w, EmbeddedPlayer, "_dvr_keep", "_dvr_space_bytes", "_dvr_own_pool", "_dvr_start",
          "_dvr_named")
    try:
        w.settings["auto_reconnect_live"] = "false"
        assert w._dvr_start("http://a.invalid/42", "live:42")
        first = w._dvr
        assert not first.ingest.reconnects
        first.store.append(b"A" * 188)
        pool.release(first)
        w.settings["auto_reconnect_live"] = "true"
        assert w._dvr_start("http://a.invalid/42", "live:42")
        assert first is w._dvr and first.ingest.reconnects
    finally:
        pool.close_all()


@pytest.mark.parametrize("reason", ["error", "stall"])
def test_a_late_timer_does_not_restart_the_new_channel(window, reason):
    if reason == "stall":
        window._reconnect_live(reason)
    else:
        window._playback_error(reason)
        window.jobs.pop()[1]((403, True))
    window._last_playback = _live(7)
    window.player.current_url = "B"
    window.timers.pop()()
    window.play_live_channel.assert_not_called()


def test_missing_portal_command_and_superseding_cache_hit(window):
    w = window
    w.client = NS(slow_links=True, link_ready=lambda name, sid: sid == 2,
                  live_url=lambda sid: "")
    play = Mock()
    assert w._links_later(lambda: w.client.live_url(1), play)
    work, done, _ = w.jobs.pop()
    done(work())
    play.assert_not_called()
    assert not w.jobs
    assert w._links_later(lambda: w.client.live_url(1), play)
    assert not w._links_later(lambda: w.client.live_url(2), play)
    w.jobs.pop()[1]("https://a.invalid/1")
    play.assert_not_called()


def test_web_and_diagnosis_replies_expire_even_while_nothing_is_playing(window, monkeypatch):
    w = window
    w.player.current_url = None
    w._last_playback = {"kind": "episode", "url": "episode", "key": 1}
    w._agent_began = {"url": "episode", "key": 1, "as_vlc": False}
    w._web_gen = 5
    monkeypatch.setattr(main_window.agent_fallback, "chosen", lambda url: True)
    w._diagnose_stream_failure("episode")
    w._invalidate_play_jobs()
    w.jobs.pop()[1]("old")
    MainWindow._web_resolved(w, 5, "page", "Title", {}, None, {"url": "resolved"})
    w._start_playback.assert_not_called()
    w._show_stream_error.assert_not_called()
    assert not w._diag_shown


def test_movie_kind_can_use_the_learned_agent(window):
    w = window
    w.mode, w.series_ctx = "vod", None
    kind = MainWindow._play_kind_for(w, {"_kind": "vod", "stream_id": 42})
    w._agent_began = {"start_at": 12}
    assert w._agent_replay({"kind": kind, "url": "movie"})
    w._start_playback.assert_called_once()


def test_gl_failure_closes_the_core_without_a_network_retry(monkeypatch):
    timer, core = Mock(), Mock()
    monkeypatch.setattr(video_surface, "QTimer", timer)
    surface = NS(makeCurrent=Mock(), _mirror_of=None, _ctx_id=lambda *_: "",
                 width=lambda: 1, height=lambda: 1, mpv=None, _free_render_context=Mock())

    def build():
        surface.mpv = core
        raise RuntimeError("no GL")

    surface._build_mpv_render = build
    video_surface._MpvGLWidget.initializeGL(surface)
    core.terminate.assert_called_once()
    timer.singleShot.assert_not_called()
    assert surface.mpv is None


def test_stop_before_fallback_runs(monkeypatch):
    timers = []
    p = Mock(video=NS(threaded=True), _mirror=None, _play_args=("A", "A", 3, {}),
             current_url="A", _web_file=None, _stopping=False)
    monkeypatch.setattr(embedded, "QTimer", NS(singleShot=lambda ms, cb: timers.append(cb)))
    monkeypatch.setattr(embedded, "swap_for_fallback", lambda *args: NS())
    EmbeddedPlayer._video_fallback(p, "test")
    p.current_url = None
    timers.pop()()
    p.play.assert_not_called()


@pytest.mark.parametrize("reason", [0, 4])
def test_end_file_queued_for_an_old_load_never_reaches_a_new_load(monkeypatch, reason):
    app = QApplication.instance() or QApplication([])

    class Surface(QObject):
        playback_error = pyqtSignal(str)
        eof_event = pyqtSignal()

    slots, events = {}, []
    monkeypatch.setattr(players, "_libmpv", NS(MpvEventEndFile=NS(ERROR=4, EOF=0)))
    s = Surface()
    s.mpv = NS(event_callback=lambda key: lambda cb: slots.update({key: cb}))
    s.eof_event.connect(lambda: events.append("end"))
    s.playback_error.connect(events.append)
    players._register_error_callback(s.mpv, s)
    players.begin_load(s)
    event = NS(data=NS(reason=reason, playlist_entry_id=1))
    slots["start-file"](event)
    thread = threading.Thread(target=slots["end-file"], args=(event,))
    thread.start()
    thread.join()
    assert not events
    players.begin_load(s)
    app.processEvents()
    assert not events
    new = NS(data=NS(reason=reason, playlist_entry_id=2))
    slots["start-file"](new)
    slots["end-file"](event)
    assert not events
    slots["end-file"](new)
    assert len(events) == 1


def test_renderer_timeout_keeps_resources_until_the_thread_stops(monkeypatch):
    timers = []
    monkeypatch.setattr(video_thread, "QTimer", NS(singleShot=lambda ms, cb: timers.append(cb)))
    r = NS(isRunning=Mock(return_value=True), wait=lambda ms: False, stop=Mock(),
           objectName=lambda: "test")
    _bind(r, video_thread._Renderer, "finish")
    ending = video_thread._Ending()
    core, gl = Mock(), Mock()
    ending.renderer, ending.gl, ending.core = r, gl, core
    ending.end()
    ending.end()
    timers.pop()()
    core.terminate.assert_not_called()
    gl.close.assert_not_called()
    r.isRunning.return_value = False
    timers.pop()()
    gl.close.assert_called_once()
    core.terminate.assert_called_once()


def test_explicit_subtitles_off_wins_over_saved_file_and_pending_language_rule():
    class Core(dict):
        command = Mock()

    m = Core()
    p = NS(_pref_aid=None, _pref_sid="no", _pref_sub_files=["test.srt"],
           video=NS(mpv=m), track_selected=Mock(), _ttx_forget=Mock(), _beside_over=Mock())
    EmbeddedPlayer._play_tracks(p, m, False)
    assert not m["sub-visibility"]
    assert m.command.call_args.args[2] == "append"
    p._sub_rule = ("lang", ["swe"])
    _bind(p, EmbeddedPlayer, "_set_mpv", "_apply_sub_rule", "_pick_track")
    p._pick_track("sid", "no")
    p._apply_sub_rule(m)
    assert p._sub_rule is None and not m["sub-visibility"]


def test_usb_disconnected_and_restored_on_the_same_core():
    class Core(dict):
        audio_device_list = [{"name": "pulse/usb"}]
        command = Mock()

    m = Core()
    p = NS(_settings=Settings(audio_device="pulse/usb"), sound_device_gone=Mock())
    EmbeddedPlayer._sound_init(p, 75)
    EmbeddedPlayer._sync_device(p, m)
    m.audio_device_list = []
    EmbeddedPlayer._sync_device(p, m)
    assert m["audio-device"] == "auto"
    p.sound_device_gone.emit.assert_called_once()
    m.audio_device_list = [{"name": "pulse/usb"}]
    EmbeddedPlayer._sync_device(p, m)
    assert m["audio-device"] == "pulse/usb"
    side = NS(_core=Core(), station=False)
    assert SideMusic.play(side, "one", device="pulse/usb")
    assert SideMusic.play(side, "two", device="auto")
    assert side._core["audio-device"] == "auto"


def test_side_music_limits_consecutive_async_failures():
    side = NS(made=True, idle=True, play=Mock(return_value=True))
    h = NS(_sm=side, _sm_index=0, _sm_queue=[{"_path": str(k)} for k in range(10)],
           _sm_tries=0, _sm_url=lambda row: row["_path"], _sm_volume=lambda _row=None: 75,
           _sm_station=lambda: False, _sm_say_failed=Mock(),
           settings=Settings(), _np_level_on=lambda: False, _sm_af=lambda: "",
           _sm_show=Mock(), _sm_mark=Mock(), _sm_end=Mock(), _sm_hub=lambda: None)
    _bind(h, MainWindow, "_sm_failed", "_sm_step", "_sm_play_row", "_sm_core",
          "_sm_adopt", "_sm_queue_holding")
    for _ in range(4):
        h._sm_failed("missing")
    assert side.play.call_count == 3
    h._sm_end.assert_called_once()


def test_subtitles_and_track_choices_are_scoped_by_playing_source(window, tmp_path):
    w = window
    w._playing_src = ("A", "Alpha")
    w._last_playback = {"kind": "movie", "key": 42}
    w._RESUMABLE = MainWindow._RESUMABLE
    w._TRACK_PREFS_MAX = MainWindow._TRACK_PREFS_MAX
    _bind(w, MainWindow, "_track_prefs", "_on_track_selected", "_series_pref_keys",
          "_subtitle_memory", "_on_subtitle_added", "_remembered_subtitles")
    sub = tmp_path / "sub.srt"
    sub.write_text("test")
    w._on_subtitle_added(str(sub))
    w._on_track_selected("sid", 2)
    assert w._remembered_subtitles("movie", 42) == [str(sub)]
    w._playing_src = ("B", "Beta")
    w._on_track_selected("sid", "no")
    assert w._remembered_subtitles("movie", 42) == []
    assert len(w._track_prefs()) == 2


def test_a_buffer_that_is_still_reading_never_gets_a_second_probe(window):
    w = window
    w.player._dvr = NS(state="streaming")
    w.player._end_dvr = Mock()
    w._playback_error("local error")
    assert not w.jobs and len(w.timers) == 1
    w.player._end_dvr.assert_not_called()
    w.settings["auto_reconnect_live"] = "false"
    w._playback_error("local error")
    w.player._end_dvr.assert_called_once()
    assert not w.jobs


def test_a_file_that_is_gone_is_said_at_once_and_asked_of_no_server(window, tmp_path):
    from dopeiptv.i18n import tr
    w = window
    w._events_failed = w._discord_stopped = w._ms_leave = w._together_stopped = Mock()
    w._show_stream_error, w._diagnose_stream_failure, w.player._end_dvr = Mock(), Mock(), Mock()
    w._last_playback = {"kind": "local", "url": str(tmp_path / "gone.ts"), "key": "gone"}
    w._playback_error(tr("own_why_file"))
    w._show_stream_error.assert_called_once_with(tr("own_why_file"))
    w._diagnose_stream_failure.assert_not_called()
    assert not w.jobs and not w.timers and w.player.current_url is None
    # A channel, whose buffer is a file too, is tried again as ever.
    w._last_playback = _live(7)
    w._playback_error(tr("own_why_file"))
    assert w._show_stream_error.call_count == 1 and (w.jobs or w.timers)


def test_with_reconnect_off_a_channel_that_never_started_is_told_why(window):
    w = window
    w.settings["auto_reconnect_live"] = "false"
    w._diagnose_stream_failure = Mock()
    w._try_failover = Mock(return_value=False)
    w.player._frame_told = False
    w._playback_error("error")
    w._diagnose_stream_failure.assert_called_once_with(w._last_playback["url"])
    w._try_failover.assert_called_once()
    assert not w.timers, "nothing opened again by itself"
    w.player._frame_told = True
    w._playback_error("error")
    assert w._diagnose_stream_failure.call_count == 1, "one that played and dropped just stops"


def _outage(w, reason):
    """The quick tries fail, and *reason* is what the look says."""
    w.player._frame_told = True             # it played, then dropped
    for _ in range(w.MAX_STREAM_RETRIES + 1):
        w._playback_error("error")
        w.player._frame_told = False        # no try shows a picture
    assert w._last_playback and not w.player.current_url
    w.jobs[-1][1](reason)
    w.jobs.clear()


def test_a_channel_that_played_is_tried_for_as_long_as_it_is_left_on(window, monkeypatch):
    from dopeiptv.i18n import tr
    w, waits = window, []
    _bind(w, MainWindow, "_slow_reconnect", "_arm_slow_reconnect")
    w.SLOW_RECONNECT_MS, w.SLOW_RECONNECT_STEPS = MainWindow.SLOW_RECONNECT_MS, (1, 2, 4)
    w._playing_key, w._try_failover = w._last_playback["key"], Mock(return_value=False)
    monkeypatch.setattr(main_window, "QTimer", NS(singleShot=lambda ms, cb: (
        waits.append(ms), w.timers.append(cb))))
    for n, wait in enumerate((15000, 30000, 60000, 60000)):
        w.timers.clear()
        _outage(w, tr("diag_unreachable")) if not n else w._diagnose_stream_failure("https://a.invalid/42")
        if n:
            w.player.current_url = None
            w.jobs.pop()[1](tr("diag_unreachable"))
        w._show_stream_error.assert_called_with(tr("diag_unreachable"))
        assert waits[-1] == wait
        w.play_live_channel.reset_mock()
        w.timers[-1]()
        w.play_live_channel.assert_called_once()        # asked for again
        w._slow_reconnect_armed = False                 # as every play does


@pytest.mark.parametrize("why", ["never played", "no", "off", "stopped", "zapped"])
def test_a_channel_is_not_tried_for_ever_when_it_should_not(window, monkeypatch, why):
    from dopeiptv.i18n import tr
    w = window
    _bind(w, MainWindow, "_slow_reconnect", "_arm_slow_reconnect")
    w.SLOW_RECONNECT_MS, w.SLOW_RECONNECT_STEPS = 15000, (1, 2, 4)
    w._playing_key, w._try_failover = w._last_playback["key"], Mock(return_value=False)
    if why == "never played":
        w.player._frame_told = False
        w._diagnose_stream_failure("u")
        w.player.current_url = None
        w.jobs.pop()[1](tr("diag_unreachable"))
    else:
        if why == "off":
            w._diagnose_stream_failure("u")
            w.settings["auto_reconnect_live"] = "false"
            w._live_shown_key = w._playing_key
            w.player.current_url = None
            w.jobs.pop()[1](tr("diag_unreachable"))
        else:
            _outage(w, tr("diag_expired" if why == "no" else "diag_unreachable"))
    armed = bool(getattr(w, "_slow_reconnect_armed", False))
    assert armed == (why in ("stopped", "zapped"))
    if why == "stopped":
        w._reconnect_off = True
    if why == "zapped":
        w._playing_key = 7
    w.play_live_channel.reset_mock()
    if armed:
        w.timers[-1]()
    w.play_live_channel.assert_not_called()


def test_what_may_come_back_is_told_in_every_language():
    from dopeiptv import i18n
    from dopeiptv.providers import diagnostics as d
    try:
        for lang in i18n.LANGUAGES:
            i18n.set_language(lang)
            tr = i18n.tr
            for yes in (tr("diag_timeout"), tr("diag_unreachable"), d.reason_for_code(503),
                        d.reason_for_code(521), tr("diag_conn_limit", active=1, maxc=1)):
                assert d.may_come_back(yes), (lang, yes)
            for no in (tr("diag_expired"), d.reason_for_code(403), d.reason_for_code(404),
                       tr("diag_certificate"), tr("diag_account_status", status="Banned")):
                assert not d.may_come_back(no), (lang, no)
    finally:
        i18n.set_language("en")


@pytest.fixture
def swapped(monkeypatch):
    """A real player whose picture's thread fails mid-title: gives the
    player and a function that makes it fail, with the core that follows."""
    from tests.test_own_sound import _falls_back, _Told
    app = QApplication.instance() or QApplication([])
    p = EmbeddedPlayer()
    p.app = app

    def core():
        if p.video.mpv is None:
            p.video.mpv = _Told()
    monkeypatch.setattr(p, "_core_start", core)
    yield p, lambda: _falls_back(p, monkeypatch)
    p.video.mpv = None
    p.shutdown()


def _begun(p, at, whole):
    p._frame_told = True
    object.__setattr__(p.video.mpv, "playback_time", at)
    object.__setattr__(p.video.mpv, "duration", whole)


def test_a_film_goes_on_where_it_was_with_all_it_had_on_the_other_surface(swapped, tmp_path):
    p, fail = swapped
    sub = tmp_path / "film.srt"
    sub.write_text("1\n00:00:01,000 --> 00:00:02,000\nhi\n")
    p.set_track_prefs(2, 3)
    p.set_sub_files([str(sub)])
    p.set_sound_kind("music")
    p.set_station("radio:1")
    assert p.play("http://192.0.2.1/1.mp4", "One", 600.0, buffer_key="movie:1")
    _begun(p, 754.5, 5400.0)
    fail()
    told = p.video.mpv.told
    assert ("start", "754.5") in told and ("aid", 2) in told and ("sid", 3) in told
    assert ("change-list", "sub-files", "append", str(sub)) in told
    assert p._vol_kind == "music" and p._play_armed["_vol_armed"] == "radio:1"
    # One use: the next title has none of it.
    told.clear()
    assert p.play("http://192.0.2.1/2.mp4", "Two", buffer_key="movie:2")
    assert ("aid", 2) not in told and ("sid", 3) not in told and p._vol_kind == "tv"
    assert ("start", "none") in told


def test_a_film_that_had_not_begun_starts_where_it_was_asked_to(swapped):
    p, fail = swapped
    assert p.play("http://192.0.2.1/1.mp4", "One", 600.0, buffer_key="movie:1")
    fail()
    assert ("start", "600.0") in p.video.mpv.told


def test_a_channel_is_the_same_channel_on_the_other_surface_and_has_no_place(swapped):
    p, fail = swapped
    p.set_channel("pl1:7")
    assert p.play("http://192.0.2.1/1.ts", "One", local_buffer=True, own_buffer=False,
                  buffer_key="live:7")
    _begun(p, 300.0, 3600.0)            # a server's list may look as long as a film
    fail()
    told = p.video.mpv.told
    assert p._chan_key == "pl1:7" and ("start", "none") in told


def test_a_film_on_a_loop_loops_on_the_other_surface(swapped):
    p, fail = swapped
    p.loop_next()
    assert p.play("http://192.0.2.1/1.mp4", "One")
    _begun(p, 30.0, 60.0)
    fail()
    assert p._loop_this and ("start", "none") in p.video.mpv.told
