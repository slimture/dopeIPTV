"""Multiview closed by the person: the cell they followed - the one heard -
goes on in the window (ui/mw_multiview.py), a live channel as a zap, a film
where the cell got to; never while the window plays or the app is closing."""
from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PyQt6.QtWidgets")

from dopeiptv.ui.mw_multiview import _MultiviewMixin  # noqa: E402


class _Mpv:
    def __init__(self, duration):
        self.duration = duration


class _Video:
    def __init__(self, duration):
        self.mpv = _Mpv(duration)


class _Cell:
    def __init__(self, url, muted=True, duration=None, item=None, client="c", pos=0.0):
        self.url = url
        self._live_url = url
        self.title = f"T {url}"
        self._item = item or {"stream_id": 7, "name": f"N {url}"}
        self._client = client
        self._ts_capable = False
        self.video = _Video(duration)
        self._muted = muted
        self._pos = pos

    def is_muted(self):
        return self._muted

    def resume_pos(self):
        return self._pos


class _Win:
    def __init__(self, cells, focused=None):
        self.cells = cells
        self._focused = focused


class _Player:
    current_url = None


class _Host(_MultiviewMixin):
    def __init__(self, visible=True):
        self.player = _Player()
        self.client = "c"
        self._visible = visible
        self.calls = []
        self._sp_start_once = None

    def isVisible(self):
        return self._visible

    def play_live_channel(self, it):
        self.calls.append(("live", it["stream_id"]))

    def _start_playback(self, url, title, icon, key, kind, item=None):
        self.calls.append(("start", url, kind, self._sp_start_once))

    def _item_key(self, it):
        return it.get("stream_id")

    def _play_kind_for(self, it):
        return "episode"


def test_the_cell_heard_is_picked_else_the_focused_else_the_first():
    h = _Host()
    a, b, c = _Cell("a"), _Cell("b", muted=False), _Cell("c")
    assert h._mv_hand_back_pick(_Win([a, b, c], focused=a))["url"] == "b"
    b._muted = True
    assert h._mv_hand_back_pick(_Win([a, b, c], focused=c))["url"] == "c"
    assert h._mv_hand_back_pick(_Win([_Cell(None), b, c]))["url"] == "b"
    assert h._mv_hand_back_pick(_Win([_Cell(None)])) is None
    h.player.current_url = "playing"                # the window plays: nothing
    assert h._mv_hand_back_pick(_Win([a, b, c], focused=a)) is None


def test_a_live_cell_zaps_a_film_goes_on_where_it_got_to():
    h = _Host()
    h._mv_back = h._mv_hand_back_pick(_Win([_Cell("a", muted=False)]))
    h._mv_hand_back_due()
    assert h.calls == [("live", 7)]
    film = _Cell("f", muted=False, duration=5400.0, item={"stream_id": 9, "_kind": "episode"},
                 pos=1234.0)
    h._mv_back = h._mv_hand_back_pick(_Win([film]))
    h._mv_hand_back_due()
    assert h.calls[-1] == ("start", "f", "episode", (9, 1234.0)) and h._sp_start_once is None
    other = _Cell("o", muted=False, client="another source")
    h._mv_back = h._mv_hand_back_pick(_Win([other]))
    h._mv_hand_back_due()
    assert h.calls[-1] == ("start", "o", "live", None)


def test_nothing_while_the_app_closes_or_something_started_meanwhile():
    h = _Host(visible=False)
    h._mv_back = h._mv_hand_back_pick(_Win([_Cell("a", muted=False)]))
    h._mv_hand_back_due()
    h2 = _Host()
    h2._mv_back = h2._mv_hand_back_pick(_Win([_Cell("a", muted=False)]))
    h2.player.current_url = "started"
    h2._mv_hand_back_due()
    assert h.calls == [] and h2.calls == []


class _Lister(_Host):
    """A host that plays an episode and records what the start saw."""

    def __init__(self):
        super().__init__()
        self.series_ctx = None
        self._ep_queue_override = None
        self._ep_index_override = -1
        self.seen = []

    def _start_playback(self, url, title, icon, key, kind, item=None):
        self.seen.append({"url": url, "title": title, "icon": icon, "key": key, "kind": kind,
                          "item": item, "series": self.series_ctx,
                          "queue": self._ep_queue_override, "index": self._ep_index_override,
                          "at": self._sp_start_once})


def test_an_episode_sent_from_the_window_comes_back_as_that_episode():
    """The window's episode sent to a cell (its _playing_item is a channel's
    alone, so the cell holds nothing of it) comes back with its key, its
    series and what plays on after it - Now playing finds its series' page -
    never as a nameless film keyed by its address."""
    h = _Lister()
    ep = {"id": 55, "title": "Pilot", "_kind": "episode"}
    series = {"series_id": 3, "name": "Show"}
    queue = [ep, {"id": 56}]
    h._last_playback = {"url": "http://x/series/55.mkv", "title": "Pilot", "icon_url": "i.jpg",
                        "key": "ep-55", "kind": "episode", "item": ep, "series_ctx": series,
                        "ep_queue": queue, "ep_index": 0}
    h._mv_note_docked("http://x/series/55.mkv", "Show · S1 E1 · Pilot")
    cell = _Cell("http://x/series/55.mkv", muted=False, duration=2700.0, item={}, pos=600.0)
    big, small = _Cell("a"), _Cell("b")
    h._mv_back = h._mv_hand_back_pick(_Win([cell, big, small], focused=cell))
    h._mv_docked = {}                           # multiview closed
    h._mv_hand_back_due()
    got = h.seen[-1]
    assert got["kind"] == "episode" and got["key"] == "ep-55" and got["item"] is ep
    assert got["series"] == series and got["queue"] == queue and got["index"] == 0
    assert got["title"] == "Pilot" and got["icon"] == "i.jpg" and got["at"] == ("ep-55", 600.0)
    # Put back as it was: no series, no queue left for the next start.
    assert h.series_ctx is None and h._ep_queue_override is None and h._sp_start_once is None


def test_a_downloaded_episode_comes_back_through_its_file_and_a_live_cell_as_before():
    h = _Lister()
    h._dl_start = lambda *a, **k: h.seen.append(("dl", a[3], a[4]))
    h._last_playback = {"url": "/films/f.mp4", "title": "F", "key": "vod-9", "kind": "movie",
                        "item": {"stream_id": 9}}
    h._mv_note_docked("/films/f.mp4", "F")
    h._mv_back = h._mv_hand_back_pick(_Win([_Cell("/films/f.mp4", muted=False, duration=99.0)]))
    h._mv_hand_back_due()
    assert h.seen[-1] == ("dl", "vod-9", "movie")
    # A live channel sent from the window keeps nothing: it zaps as before.
    h._last_playback = {"url": "http://x/live/7.ts", "key": 7, "kind": "live"}
    h._mv_note_docked("http://x/live/7.ts", "Seven")
    assert "http://x/live/7.ts" not in h._mv_docked
    # A cell whose address is not the one sent is no title of the window's.
    h._mv_back = h._mv_hand_back_pick(_Win([_Cell("other", muted=False)]))
    assert h._mv_back["sent"] is None


def test_the_titles_kept_for_the_hand_back_are_bounded():
    h = _Lister()
    for n in range(h.MV_DOCKED_MAX + 5):
        h._last_playback = {"url": f"u{n}", "key": n, "kind": "movie"}
        h._mv_note_docked(f"u{n}", "t")
    assert len(h._mv_docked) == h.MV_DOCKED_MAX and "u0" not in h._mv_docked
