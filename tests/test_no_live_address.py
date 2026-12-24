"""A live channel its source gives no address for - a portal whose
create_link does not answer - is never handed to the playback path: with no
address the path hid the docked player and offered "" to an external mpv,
and the app's reconnect of the channel ended there for good."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

pytest.importorskip("PyQt6")

from dopeiptv.i18n import tr  # noqa: E402
from dopeiptv.ui.main_window import MainWindow  # noqa: E402

ONE = {"name": "One", "stream_id": 7}


def _host(address: str = "", **more):
    said: list = []
    h = SimpleNamespace(
        settings=SimpleNamespace(value=lambda key, default=None: default),
        _links_later=lambda plan, again: False,
        _live_stream_address=lambda sid, fmt: address,
        _box_no_live=lambda it: False,
        _item_key=MainWindow._item_key,
        _reconnect_key=None, _playing_key=None,
        started=[], armed=[], said=said,
        _extras_refuse=said.append)
    h._start_playback = lambda *a, **k: h.started.append(a)
    h._arm_slow_reconnect = lambda: h.armed.append(1)
    h._no_live_address = lambda it: MainWindow._no_live_address(h, it)
    for name, value in more.items():
        setattr(h, name, value)
    return h


def test_a_reconnect_without_an_address_is_tried_again_later_not_played():
    h = _host(_reconnect_key=7, _playing_key=7)
    MainWindow.play_live_channel(h, ONE)
    assert h.started == [], "no address was handed to the playback path"
    assert h.armed == [1] and h.said == []
    assert h._reconnect_key is None, "the next click is no reconnect"


def test_a_click_without_an_address_is_told_and_nothing_starts():
    h = _host()
    MainWindow.play_live_channel(h, ONE)
    assert h.started == [] and h.armed == []
    assert h.said == [tr("diag_generic")]


def test_a_reconnect_of_a_channel_no_longer_on_is_not_armed():
    h = _host(_reconnect_key=7, _playing_key=8)
    MainWindow.play_live_channel(h, ONE)
    assert h.started == [] and h.armed == [] and h.said == [tr("diag_generic")]


def test_a_channel_with_an_address_plays_as_before():
    h = _host("http://192.0.2.1/live/7.ts", _reconnect_key=7)
    MainWindow.play_live_channel(h, ONE)
    assert h.started == [("http://192.0.2.1/live/7.ts", "One", None, 7, "live")]
    assert h._reconnect_key == 7, "the playback path takes it"
