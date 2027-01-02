"""A History row that came by sync without its address - it can hold the
provider's password, so a phone's app leaves it out (docs/SYNC_PROTOCOL.md
7.6) - plays from an address made of what played and its id."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from dopeiptv.core import mitt
from dopeiptv.ui.main_window import MainWindow
from dopeiptv.ui.mw_mitt import _MittMixin
from dopeiptv.ui.mw_phone_browse import _PhoneBrowseMixin

ROWS = {
    "live": ({"_kind": "live", "_key": 7, "stream_id": 7, "name": "C"}, "live/7.ts"),
    "movie": ({"_kind": "movie", "_key": 8, "container_extension": "mkv", "name": "F"}, "movie/8.mkv"),
    "episode": ({"_kind": "episode", "_key": "9", "container_extension": "mp4", "name": "E",
                 "_series_ctx": {"series_id": 3, "name": "S"}}, "series/9.mp4"),
}


def _host(**more):
    played: list = []
    host = SimpleNamespace(
        mode="history", series_ctx=None, played=played, _RESUMABLE=(),
        settings=SimpleNamespace(value=lambda k, d=None: d),
        client=SimpleNamespace(vod_url=lambda i, ext: f"movie/{i}.{ext}",
                               episode_url=lambda i, ext: f"series/{i}.{ext}"),
        _live_stream_address=lambda i, fmt: f"live/{i}.{fmt}",
        _links_later=lambda *a, **k: False, _box_no_live=lambda it: None,
        _item_key=MainWindow._item_key,
        _start_playback=lambda url, *a, **k: played.append(url),
        play_live_channel=lambda it: played.append(f"live/{it['stream_id']}.ts"),
        _chno_rows=lambda rows: rows)
    host._history_address = lambda it: MainWindow._history_address(host, it)
    host._continue_address = lambda it: MainWindow._continue_address(host, it)
    host._play_continue_episode = lambda it, external=False: MainWindow._play_continue_episode(
        host, it, external=external)
    host.__dict__.update(more)
    return host


@pytest.mark.parametrize("kind", ROWS)
def test_the_list_home_and_the_phone_play_it(kind):
    row, url = ROWS[kind]
    host = _host()
    MainWindow.play_item(host, dict(row))
    assert host.played == [url]
    # One with its address plays it, as ever.
    MainWindow.play_item(host, dict(row, _url="http://kept.invalid/x"))
    assert host.played[-1] == "http://kept.invalid/x"
    host.played.clear()
    assert _PhoneBrowseMixin._pb_play_history(host, dict(row)) and host.played == [url]
    if kind == "movie":
        assert _MittMixin._mitt_title_url(host, dict(row), mitt.FILM) == url
    if kind == "episode":
        host.played.clear()
        MainWindow._play_continue_episode(host, dict(row))
        assert host.played == [url]


def test_one_with_nothing_to_make_it_of_plays_nothing():
    host = _host()
    for row in ({"_kind": "movie", "name": "F"}, {"_kind": "other", "_key": 1, "name": "X"}):
        MainWindow.play_item(host, row)
        assert not _PhoneBrowseMixin._pb_play_history(host, dict(row))
    assert host.played == []


def test_a_slow_providers_address_is_waited_for_off_the_windows_thread():
    asked: list = []
    host = _host(_links_later=lambda plan, again, **k: asked.append((plan(), again)) or True)
    MainWindow.play_item(host, dict(ROWS["movie"][0]))
    assert asked[0][0] == "movie/8.mkv" and host.played == []
