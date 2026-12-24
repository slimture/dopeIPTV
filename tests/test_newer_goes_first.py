"""What was asked for last is what counts: a channel of one's own on a slow
disk, a title sent to the TV as the one before it ended, a second AirPlay
send, private viewing begun after the disk was full, a preview a newer play
overtook."""

from __future__ import annotations

import os
import sys
import threading
import time
from datetime import datetime
from types import SimpleNamespace as NS
from unittest.mock import MagicMock

import pytest

from dopeiptv.core import privacy
from dopeiptv.core import virtual_channels as vc
from dopeiptv.providers import airplay_bridge as ab
from dopeiptv.providers import casting
from tests.test_airplay import _pump, fake_ffmpeg, macos, qapp  # noqa: F401
from tests.test_cast_kodi_end import _gone, _played_to, _window, tv  # noqa: F401
from tests.test_virtual_channels import channel, window  # noqa: F401
from tests.test_virtual_disk import until


@pytest.mark.parametrize("delay", [0.1, 0.4])
def test_a_channel_of_ones_own_on_a_slow_disk_starts(window, channel, monkeypatch, delay):  # noqa: F811
    """Every look at the disk past the wait: the answer that came is used,
    not asked for again for ever."""
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    real, asked = vc.available, []

    def slow(*k):
        asked.append(1)
        time.sleep(delay)
        return real(*k)
    monkeypatch.setattr(vc, "available", slow)
    window._virtual_tune(channel.uid)
    until(app, lambda: window.plays, 25)
    window.stop()
    assert window.plays and len(asked) <= 2


def _on_its_way(tv, kind):  # noqa: F811
    """A Kodi whose episode has ended, and another title sent to it."""
    _played_to(tv.kodi, 44, 50)
    _gone(tv.kodi)
    w = _window(tv, kind)
    w._cast_ctx["_going"] = True
    w._cast_inflight, w._cast_zap_busy = 1, False
    return w


def test_an_episode_on_its_way_is_not_ended_by_the_last_one(tv):  # noqa: F811
    w = _on_its_way(tv, "episode")
    assert not w._cast_title_ended() and not w.did


def test_a_film_on_its_way_is_not_called_off_by_the_episode_before_it(tv):  # noqa: F811
    w = _on_its_way(tv, "movie")
    assert not w._cast_ended_there() and not w.did


def test_a_new_cast_on_its_way_is_not_sent_over_by_the_archive(tv):  # noqa: F811
    from dopeiptv.ui.mw_cast_moment import _CastMomentMixin
    _played_to(tv.kodi, 44, 50)
    _gone(tv.kodi)
    did = []
    w = NS(_cast_ctx={"archive_from": datetime.now(), "_going": True}, _cast_device="K", cast=tv,
           _cast_zap_busy=False, _cast_moment=datetime.now, _cast_arrived=lambda: False,
           _cast_from_archive=lambda at: did.append("sent again"))
    _CastMomentMixin._cast_continue_archive(w)
    assert not did


def test_an_airplay_send_another_replaced_was_stopped_not_failed(qapp, macos, fake_ffmpeg, monkeypatch):  # noqa: F811
    am, _ = macos
    fake_ffmpeg(0, "live")
    monkeypatch.setattr(am.ab, "probe", lambda *a, **k: {"video": "h264", "audio": ["aac"], "duration": 0.0})
    monkeypatch.setattr(casting.ChromecastManager, "available", staticmethod(lambda: True))
    rx = am.AirPlayReceiver()
    rx.bridge.exe = sys.executable
    rx.context = lambda: {"kind": "live"}
    hub = casting.CastHub()
    hub.add_receiver(rx)
    hub._current = rx
    out = {}

    def cast(n):
        try:
            out[n] = hub.cast(am.NAME, f"http://p/live/u/pw/{n}.ts", "x")
        except Exception as e:
            out[n] = getattr(e, "key", None) or repr(e)
    a = threading.Thread(target=cast, args=(1,))
    a.start()
    _pump(qapp, 1.0)
    fake_ffmpeg(4, "live")
    b = threading.Thread(target=cast, args=(2,))
    b.start()
    end = time.monotonic() + 25
    while (a.is_alive() or b.is_alive()) and time.monotonic() < end:
        _pump(qapp, 0.02)
    rx.stop()
    assert "stopped" in str(out[1]), out


def test_private_viewing_after_a_full_disk_leaves_nothing_of_an_airplay_cast(fake_ffmpeg, monkeypatch):  # noqa: F811
    fake_ffmpeg(4, "live")
    free = [10 << 40]
    monkeypatch.setattr(ab.shutil, "disk_usage", lambda _p: NS(free=free[0]))
    monkeypatch.setattr(ab, "WATCH_EVERY", 0.05)
    b = ab.AirPlayBridge()
    b.exe = sys.executable
    b.start(ab.plan("", "http://p/movie/u/pw/1.mkv", ["mpeg2video"], live=False))
    try:
        assert b.wait_ready(10)
        folder, proc = b.folder, b._proc
        free[0] = 1 << 20
        proc.wait(timeout=20)
        privacy.set_private(True)
        end = time.monotonic() + 10
        while os.path.exists(folder) and os.listdir(folder) and time.monotonic() < end:
            time.sleep(0.05)
        assert not os.path.exists(folder) or not os.listdir(folder)
    finally:
        privacy.set_private(False)
        b.stop()


def test_a_preview_a_newer_play_overtook_is_told_to_nobody():
    from dopeiptv.ui.main_window import MainWindow
    one = {"stream_id": 1, "name": "One"}
    w = MagicMock()
    w.series_ctx = None
    w.playback_mode.return_value = "embedded"
    w._content_kind.return_value = w._listing_kind.return_value = "live"
    w.list_model.item_at.return_value = w.current_item = one
    w._extras_gate.return_value = w._hs_gate.return_value = w._vpn_guard_blocks.return_value = False
    w._links_later.return_value = w._cast_zap.return_value = False
    w._stream_for.return_value = ("http://192.0.2.1/1.ts", "One")
    w._item_key.return_value = 1
    w.player.current_url = w.player.refusal = ""
    w.player.play.return_value = w.player.gave_way = True
    MainWindow._play_preview(w)
    assert w.player.play.called and not w._stats_begin.called and not w._discord_started.called
    w.player.gave_way = False
    MainWindow._play_preview(w)
    assert w._stats_begin.called or w._discord_started.called
