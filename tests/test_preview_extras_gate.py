"""The list's auto-preview ("play as you select") asks what the playlist
said of a channel before it opens it, as the playback path does: one only a
DRM opens was opened all the same, and one whose ClearKey keys come from a
key server was opened without them."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

pytest.importorskip("PyQt6")

from dopeiptv.ui.main_window import MainWindow  # noqa: E402

URL = "http://192.0.2.1/live/u/p/7.mpd"
ROW = {"name": "Seven", "stream_id": 7}


def _host(gate):
    asked: list = []
    h = SimpleNamespace(
        list_model=SimpleNamespace(item_at=lambda row: ROW),
        listw=SimpleNamespace(currentIndex=lambda: SimpleNamespace(row=lambda: 0)),
        series_ctx=None, playback_mode=lambda: "embedded",
        player=SimpleNamespace(current_url=None),
        settings=SimpleNamespace(value=lambda key, default=None: default),
        _content_kind=lambda: "live",
        _links_later=lambda plan, again: False,
        _stream_for=lambda it: (URL, it["name"]),
        _item_key=MainWindow._item_key, asked=asked)

    def extras_gate(url, title, again, look=True):
        asked.append(("gate", url, title, again))
        return gate

    def hs_gate(*a, **k):
        asked.append(("server",))
        return True                    # the path is followed no further here

    h._extras_gate, h._hs_gate = extras_gate, hs_gate
    h._play_preview = lambda: MainWindow._play_preview(h)
    return h


def test_a_channel_the_gate_takes_is_not_opened_by_the_preview():
    h = _host(True)
    MainWindow._play_preview(h)
    assert [a[0] for a in h.asked] == ["gate"], "nothing after the gate"
    _, url, title, again = h.asked[0]
    assert (url, title) == (URL, "Seven")
    h.asked.clear()
    again()                            # its keys came: the preview again
    assert h.asked and h.asked[0][0] == "gate"


def test_any_other_channel_goes_on_as_before():
    h = _host(False)
    MainWindow._play_preview(h)
    assert [a[0] for a in h.asked] == ["gate", "server"]
