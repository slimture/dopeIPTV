"""A local DVR must never seek into a hole or outside its current cache."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from dopeiptv.core.local_buffer import (
    LIVE_REOPEN_LAG, BufferWindow, LiveLag, buffer_window)
from dopeiptv.media.embedded import EmbeddedPlayer


def state(*ranges):
    return {"seekable-ranges": [{"start": s, "end": e} for s, e in ranges]}


def test_ranges_are_sorted_and_overlaps_merged():
    assert buffer_window(state((30, 60), (0, 40)), 20) == BufferWindow(0, 60)


def test_disconnected_ranges_are_not_presented_as_one_seekable_window():
    assert buffer_window(state((0, 20), (40, 90)), 50) == BufferWindow(40, 90)
    assert buffer_window(state((0, 20), (40, 90)), 30) is None


@pytest.mark.parametrize("raw,position", [
    (None, 10), ({}, 10), ({"seekable-ranges": None}, 10),
    ({"seekable-ranges": [None, {}, {"start": "bad", "end": 2}]}, 10),
    (state((0, float("inf"))), 10), (state((0, 30)), float("nan")),
    (state((0, 30)), None), (state((4, 4)), 4),
])
def test_invalid_or_unready_cache_has_no_bar(raw, position):
    assert buffer_window(raw, position) is None


class Mpv(dict):
    def __init__(self):
        self.playback_time = 70.0
        self.demuxer_cache_state = state((30, 90))
        self.commands = []

    def command(self, *args):
        self.commands.append(args)


def player():
    m = Mpv()
    p = SimpleNamespace(
        video=SimpleNamespace(mpv=m), current_url="http://stream.invalid/live.ts",
        _local_buffer_enabled=True, _local_slider_window=BufferWindow(0, 90),
        _dvr=None, at_drop=lambda: False)
    p.local_buffer_window = lambda: EmbeddedPlayer.local_buffer_window(p)
    p._seek_local_target = lambda t, w: EmbeddedPlayer._seek_local_target(p, t, w)
    p.playback_position = lambda: m.playback_time
    p._local_position = lambda: EmbeddedPlayer._local_position(p)
    p._set_mpv = lambda k, v: m.__setitem__(k, v)
    p._reveal_local_buffer = lambda: None
    p._live_lag = LiveLag()
    p._live_ahead, p._dvr_live = 0.0, True
    p.reopened = []
    p.reopen_live = SimpleNamespace(emit=lambda: p.reopened.append(True))
    p.receivers = lambda _signal: 1
    p.go_to_buffer_end = lambda w=None: EmbeddedPlayer.go_to_buffer_end(p, w)
    return p, m


def test_drag_release_rechecks_the_evicted_start_and_clamps_it():
    p, m = player()
    EmbeddedPlayer._seek_local_buffer(p, 2)
    assert m.commands == [("seek", 30.25, "absolute+exact")]


def test_live_uses_newest_cached_packet_and_unpauses_without_reloading():
    p, m = player()
    EmbeddedPlayer._local_go_live(p)
    assert m.commands == [("seek", 89.75, "absolute+exact")]
    assert m["pause"] is False


def test_live_far_behind_the_channel_opens_it_again():
    p, m = player()
    p._live_lag.lag = LIVE_REOPEN_LAG + 1
    EmbeddedPlayer._local_go_live(p)
    assert p.reopened == [True]
    assert m.commands == []


def test_live_without_anyone_to_reopen_still_goes_to_the_buffer_end():
    p, m = player()
    p._live_lag.lag = LIVE_REOPEN_LAG + 1
    p.receivers = lambda _signal: 0
    EmbeddedPlayer._local_go_live(p)
    assert p.reopened == []
    assert m.commands == [("seek", 89.75, "absolute+exact")]


def _feed(lag, clock, end, gop=2.0):
    """The seekable end moves a keyframe interval at a time."""
    return lag.observe(clock, end - (end % gop))


def test_a_buffer_keeping_up_with_the_channel_is_not_behind():
    lag = LiveLag()
    for i in range(240):
        t = i * 0.5
        assert _feed(lag, 1000 + t, 50 + t) < LIVE_REOPEN_LAG / 4


def test_a_reader_that_stopped_falls_behind_by_the_time_it_stood():
    lag = LiveLag()
    for i in range(20):
        lag.observe(1000 + i * 0.5, 50 + i * 0.5)
    # Paused past the network buffer: the end stands for 60 s.
    for i in range(1, 121):
        lag.observe(1009.5 + i * 0.5, 59.5)
    assert 59 <= lag.lag <= 61
    # Reading again: what the server held arrives in a burst, the rest is lost.
    lag.observe(1070, 64.5)
    lag.observe(1070.5, 65)
    assert 54 <= lag.lag <= 56


@pytest.mark.parametrize("jump", [-120.0, 600.0])
def test_a_timestamp_jump_starts_the_measure_again(jump):
    lag = LiveLag()
    for i in range(20):
        lag.observe(1000 + i * 0.5, 50 + i * 0.5)
    for i in range(1, 61):
        lag.observe(1009.5 + i * 0.5, 59.5)
    assert lag.lag >= 29
    lag.observe(1040, 59.5 + jump)
    assert lag.lag == 0
    lag.reset()
    assert lag.lag == 0 and lag.observe(5, 5) == 0


def test_lost_cache_cannot_turn_a_drag_into_a_network_seek():
    p, m = player()
    m.demuxer_cache_state = state((100, 180))
    EmbeddedPlayer._seek_local_buffer(p, 20)
    assert m.commands == []


def test_relative_seek_stays_inside_local_cache():
    p, m = player()
    EmbeddedPlayer._relative_seek(p, -200)
    assert m.commands == [("seek", 30.25, "absolute+exact")]


def test_relative_seek_does_not_escape_a_lost_local_cache():
    p, m = player()
    m.demuxer_cache_state = None
    EmbeddedPlayer._relative_seek(p, -10)
    assert m.commands == []


def test_non_live_and_stopped_players_have_no_local_timeline():
    p, m = player()
    p._local_buffer_enabled = False
    assert p.local_buffer_window() is None
    p._local_buffer_enabled = True
    p.current_url = None
    assert p.local_buffer_window() is None


@pytest.mark.parametrize("ahead", [0.8, 2.0, 4.9])
def test_the_playhead_past_the_last_keyframe_keeps_the_window(ahead):
    # At the live edge mpv's seekable range ends at the last keyframe, behind
    # the playhead: measured 0.8 s on Linux with a 2 s keyframe interval.
    assert buffer_window(state((0, 90)), 90 + ahead) == BufferWindow(0, 90)


def test_a_playhead_far_past_the_range_has_no_window():
    assert buffer_window(state((0, 90)), 96) is None


def test_live_says_when_it_opens_the_channel_again():
    from PyQt6.QtWidgets import QApplication, QPushButton
    from dopeiptv.i18n import tr
    app = QApplication.instance() or QApplication([])  # noqa: F841 - kept alive
    p = SimpleNamespace(_live_lag=LiveLag(), local_buffer_live=QPushButton(),
                        reopen_live=object(), receivers=lambda _s: 1)
    EmbeddedPlayer._label_live_button(p, force=True)
    assert p.local_buffer_live.text() == tr("mv_live")
    assert p.local_buffer_live.toolTip() == tr("dvr_live_tip")
    p._live_lag.lag = LIVE_REOPEN_LAG + 5
    EmbeddedPlayer._label_live_button(p)
    assert p.local_buffer_live.text() == tr("mv_live")
    assert not p.local_buffer_live.icon().isNull(), "a drawn arrow, no glyph"
    assert p.local_buffer_live.toolTip() == tr("dvr_live_reopen_tip")
    p._live_lag.reset()
    EmbeddedPlayer._label_live_button(p)
    assert p.local_buffer_live.text() == tr("mv_live")


def _dvr_player(window):
    from PyQt6.QtWidgets import QLabel, QPushButton
    from dopeiptv.media.embedded import _SeekSlider
    m = Mpv()
    p = SimpleNamespace(
        video=SimpleNamespace(mpv=m), current_url="http://x.invalid/l.ts",
        _sync_bar_switch=lambda: False,
        _local_buffer_enabled=True, _local_buffer_ready=False,
        _local_slider_window=None, _local_fs_window=None, _paused=False,
        _dvr_live=True, _live_ahead=0.0, _dvr_span=0.0, _live_lag=LiveLag(),
        local_buffer_time=QLabel(), local_buffer_seek=_SeekSlider(),
        local_buffer_live=QPushButton(), reopen_live=object(),
        receivers=lambda _s: 1, _dvr=None)
    p.local_buffer_window = lambda: window[0]
    p._set_local_buffer_visible = lambda _v: None
    p._local_buffer_hide_timer = SimpleNamespace(stop=lambda: None)
    p._label_live_button = lambda force=False: None
    p._seek_local_target = lambda t, w: EmbeddedPlayer._seek_local_target(p, t, w)
    p._set_mpv = lambda k, v: m.__setitem__(k, v)
    return p, m


def test_the_network_buffer_at_live_is_live_not_rewound():
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])  # noqa: F841 - kept alive
    window = [BufferWindow(0, 30)]
    p, m = _dvr_player(window)
    # mpv plays ~9 s behind the newest data it holds: that is live.
    EmbeddedPlayer._update_local_buffer(p, 21)
    assert p.local_buffer_time.text() == "DVR 0:21"
    assert p.local_buffer_seek.value() == p.local_buffer_seek.maximum() == 21
    assert p.local_buffer_live.property("atLive") is True
    # Rewound 16 s: the time counts from the live point, not the newest data.
    EmbeddedPlayer._seek_local_target(p, 5, window[0])
    window[0] = BufferWindow(0, 34)
    EmbeddedPlayer._update_local_buffer(p, 9)
    assert p.local_buffer_time.text() == "DVR −0:16 / 0:25"
    assert p.local_buffer_live.property("atLive") is False
    # LIVE goes back to the live point, buffer kept, and lights up again.
    EmbeddedPlayer.go_to_buffer_end(p, window[0])
    assert m.commands[-1] == ("seek", 25.0, "absolute+exact")
    EmbeddedPlayer._update_local_buffer(p, 25)
    assert p.local_buffer_time.text() == "DVR 0:25"


def test_a_pause_leaves_live():
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])  # noqa: F841 - kept alive
    window = [BufferWindow(0, 30)]
    p, _m = _dvr_player(window)
    EmbeddedPlayer._update_local_buffer(p, 21)
    p._paused = True
    window[0] = BufferWindow(0, 40)
    EmbeddedPlayer._update_local_buffer(p, 21)
    assert p.local_buffer_time.text() == "DVR −0:10 / 0:31"


def test_host_seek_only_moves_a_viewer_still_following_the_read_only_relay():
    p, m = player()
    p._local_buffer_enabled = False
    p._seek_mode = "vod"
    p._joined_movie = p._own_movie_position = p._user_paused = m.pause = False
    p.seek = p.fs_seek = SimpleNamespace(dragging=False)
    p._sync_pause_label = lambda paused: None
    p.movie_seek = 0
    p.seek_joined_here = lambda seconds: EmbeddedPlayer.seek_joined_here(p, seconds)
    p._joined_from = lambda: EmbeddedPlayer._joined_from(p)

    def event(name):
        EmbeddedPlayer._movie_seek_event(p, name, None)

    EmbeddedPlayer._do_seek(p, 40)
    event("playback-restart")  # old frame, the new seek hasn't begun
    assert p.movie_seek == 0
    event("seek")
    EmbeddedPlayer._relative_seek(p, 20)
    event("playback-restart")  # a later command overtook this jump
    assert p.movie_seek == 0
    event("seek")
    event("playback-restart")
    assert p.movie_seek == 2
    event("seek")              # automatic cache recovery, no user action
    event("playback-restart")
    assert p.movie_seek == 2
    m.commands.clear()
    EmbeddedPlayer.follow_movie_seek(p, 45)
    assert not m.commands
    p._joined_movie = True
    EmbeddedPlayer.follow_movie_seek(p, 45)
    assert m.commands == [("seek", 45, "absolute+exact")]
    EmbeddedPlayer.toggle_pause(p)
    EmbeddedPlayer.toggle_pause(p)
    EmbeddedPlayer.follow_movie_seek(p, 60)
    assert len(m.commands) == 1
    p._own_movie_position = False
    EmbeddedPlayer._do_seek(p, 300)
    assert m.commands[-1][1] <= 90
    EmbeddedPlayer.follow_movie_seek(p, 35)
    assert len(m.commands) == 2


def test_a_joined_film_s_seek_is_the_window_s_to_take_and_its_answer_is_followed():
    """A film joined from the home server: the window is asked first
    (``joined_seek_hook``). Taken - the server's player moves - this player
    does not move by itself, a step meanwhile starts from the place asked,
    and the seek that answers it is followed paused too and whatever place
    it had taken itself. Not taken, it moves within what it holds."""
    from dopeiptv.media import embedded
    p, m = player()
    p._local_buffer_enabled = False
    p._seek_mode = "vod"
    p._joined_movie = True
    p._own_movie_position = True            # a place of its own from before
    p._user_paused = False
    m.pause = False
    p.seek = p.fs_seek = SimpleNamespace(dragging=False)
    p.seek_joined_here = lambda seconds: EmbeddedPlayer.seek_joined_here(p, seconds)
    p._joined_from = lambda: EmbeddedPlayer._joined_from(p)
    p._do_seek = lambda seconds: EmbeddedPlayer._do_seek(p, seconds)
    asked = []
    p.joined_seek_hook = lambda seconds, held: (asked.append((seconds, held)), True)[1]
    m.playback_time = 40.0

    EmbeddedPlayer._do_seek(p, 1800)
    assert asked == [(1800.0, BufferWindow(30, 90))] and not m.commands
    assert p._own_movie_position is False
    # Three presses are three steps, not one: each from the place asked.
    EmbeddedPlayer._relative_seek(p, 30)
    EmbeddedPlayer._relative_seek(p, 30)
    assert [a[0] for a in asked] == [1800.0, 1830.0, 1860.0] and not m.commands
    # The server's seek arrives: followed though this player was paused.
    p._user_paused = m.pause = True
    EmbeddedPlayer.follow_movie_seek(p, 1861)
    assert m.commands == [("seek", 1861, "absolute+exact")]
    assert p._joined_asked is None
    # The next one is somebody else's: a paused player stays where it is.
    EmbeddedPlayer.follow_movie_seek(p, 2400)
    assert len(m.commands) == 1
    # An ask the server never answered is forgotten: steps start where it plays.
    p._user_paused = m.pause = False
    EmbeddedPlayer._do_seek(p, 900)
    p._joined_asked = (900.0, p._joined_asked[1] - embedded.JOINED_ASK_S - 1)
    del asked[:]
    EmbeddedPlayer._relative_seek(p, 10)
    assert asked[0][0] == 50.0
    p._joined_asked = (900.0, p._joined_asked[1] - embedded.JOINED_ASK_S - 1)
    p._own_movie_position = True
    EmbeddedPlayer.follow_movie_seek(p, 3000)
    assert len(m.commands) == 1, "a late seek is not this player's own"
    # The window does not take it (no control): within what this copy holds.
    p.joined_seek_hook = lambda seconds, held: False
    p._own_movie_position = False
    EmbeddedPlayer._do_seek(p, 1800)
    assert m.commands[-1] == ("seek", 89.75, "absolute+exact") and p._own_movie_position is True
    assert EmbeddedPlayer.seek_joined_here(p, 5) == 30.25
