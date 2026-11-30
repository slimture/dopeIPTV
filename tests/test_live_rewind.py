"""Rewinding a live channel the player keeps itself (an HLS channel, or
Nerd's way back to the player's memory): in its memory, sized by Settings
and never past MEMORY_MAX_MINUTES - a longer rewind is dopeIPTV's own
buffer on disk. mpv's disk cache is never used: append-only, its hidden
file grew 1-4 GB an hour for as long as a channel played."""
from __future__ import annotations

from types import SimpleNamespace

from PyQt6.QtCore import QSettings

from dopeiptv.core.local_buffer import (
    BYTES_PER_MINUTE, MEMORY_MAX_MINUTES, rewind_bytes)
from dopeiptv.media.embedded import EmbeddedPlayer
from dopeiptv.ui.main_window import MainWindow


def _player(tmp_path, minutes=None, disk=None):
    s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    if minutes is not None:
        s.setValue("live_rewind_minutes", str(minutes))
    if disk is not None:
        s.setValue("live_rewind_disk", disk)        # an older release's switch
    p = SimpleNamespace(_settings=s)
    p._live_rewind_minutes = lambda: EmbeddedPlayer._live_rewind_minutes(p)
    return p


def test_two_minutes_of_hd_in_memory_by_default(tmp_path):
    p = _player(tmp_path)
    assert EmbeddedPlayer._live_rewind_minutes(p) == 2
    assert EmbeddedPlayer._back_buffer(p, True) == 2 * 60 * 1024 * 1024


def test_memory_stops_at_ten_minutes_whatever_an_older_release_kept(tmp_path):
    assert rewind_bytes(5) == 5 * BYTES_PER_MINUTE
    assert rewind_bytes(360) == MEMORY_MAX_MINUTES * BYTES_PER_MINUTE
    assert rewind_bytes(-3) == 0
    p = _player(tmp_path, 240, "true")
    assert EmbeddedPlayer._back_buffer(p, True) == MEMORY_MAX_MINUTES * BYTES_PER_MINUTE
    assert not hasattr(EmbeddedPlayer, "_live_rewind_disk")


def test_other_streams_keep_what_they_had(tmp_path, monkeypatch):
    p = _player(tmp_path, 10, "true")
    monkeypatch.delenv("DOPEIPTV_DEMUX_MAX_BACK", raising=False)
    assert EmbeddedPlayer._back_buffer(p, False) == "50MiB"
    monkeypatch.setenv("DOPEIPTV_DEMUX_MAX_BACK", "192MiB")
    assert EmbeddedPlayer._back_buffer(p, False) == "192MiB"


def test_off_and_damaged_values(tmp_path):
    assert EmbeddedPlayer._live_rewind_minutes(_player(tmp_path, 0)) == 0
    assert EmbeddedPlayer._live_rewind_minutes(_player(tmp_path, "x")) == 2


def test_play_never_puts_the_player_s_buffer_on_disk():
    import inspect
    # play()'s steps: its base options set mpv's cache and rewind, and its
    # first step turns the app's buffer on only with minutes to keep.
    src = inspect.getsource(EmbeddedPlayer._play_base_options)
    assert 'm["cache-on-disk"] = "no"' in src and "on_disk" not in src
    assert "_live_rewind_minutes() > 0" in inspect.getsource(EmbeddedPlayer._play_arm)


def _window(playback=None, catchup=False, jobs=()):
    calls = []
    w = SimpleNamespace(
        _last_playback=playback, _playing_catchup=catchup, _diag_shown=True,
        rec=SimpleNamespace(jobs=list(jobs)),
        player=SimpleNamespace(go_to_buffer_end=lambda: calls.append("end")),
        _retry_last_stream=lambda: calls.append("reopen"))
    return w, calls


LIVE = {"kind": "live", "url": "http://x.invalid/live/1.ts", "item": {}}


def test_live_far_behind_opens_the_channel_again():
    w, calls = _window(LIVE)
    MainWindow._reopen_live_edge(w)
    assert calls == ["reopen"]
    assert w._diag_shown is False


def test_never_while_recording_or_in_an_archive():
    for w, calls in (_window(LIVE, jobs=[{"status": "recording"}]),
                     _window(LIVE, catchup=True),
                     _window(None),
                     _window({"kind": "movie"})):
        MainWindow._reopen_live_edge(w)
        assert calls == ["end"]
    w, calls = _window(LIVE, jobs=[{"status": "done"}])
    MainWindow._reopen_live_edge(w)
    assert calls == ["reopen"]
