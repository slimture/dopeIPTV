"""Multiview closed by the person: the cell they followed - the one heard -
goes on in the window (ui/mw_multiview.py), a live channel as a zap, a film
where the cell got to; never while the window plays or the app is closing."""
from __future__ import annotations

import os
from types import SimpleNamespace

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


@pytest.mark.parametrize("already_closed", [False, True])
def test_switching_profile_cancels_the_grid_and_any_pending_return(monkeypatch, already_closed):
    from PyQt6.QtCore import QObject

    from dopeiptv.ui import mw_multiview, mw_profiles

    timers, stopped = [], []
    monkeypatch.setattr(mw_multiview, "QTimer", SimpleNamespace(
        singleShot=lambda ms, cb: timers.append(cb)))
    h = _Host()
    h.settings = SimpleNamespace(value=lambda *_: "false")
    h.wake = SimpleNamespace(release=lambda: None)

    def open_grid(number):
        cell = _Cell("a", muted=False, item={"stream_id": number})
        cell.shutdown = lambda: stopped.append(number)
        grid = h._multiview_win = QObject()
        grid.cells, grid._focused = [cell], cell
        grid.isVisible = lambda: True
        grid.close = lambda: h._close_multiview(hand_back=True)

    open_grid(1)
    if already_closed:
        h._multiview_win.close()
        assert len(timers) == 1
    mw_profiles._ProfilesMixin._profile_stop_all(h)
    assert h._multiview_win is None and stopped == [1]
    assert getattr(h, "_mv_back", None) is None
    assert len(timers) == int(already_closed)
    h._profile_gen = 1

    # A timer left from the previous profile must not take the new one's return.
    open_grid(2)
    h._multiview_win.close()
    if already_closed:
        timers.pop(0)()
        assert h.calls == []
    timers.pop(0)()
    assert h.calls == [("live", 2)]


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


# -- a web page's sound and headers go with its picture to a cell and back ----------

PIC = "https://rr1.example.googlevideo.com/videoplayback?itag=137"
SOUND = "https://rr1.example.googlevideo.com/videoplayback?itag=140"
HEADERS = {"Referer": "https://www.youtube.com/", "User-Agent": "Mozilla/5.0"}


class _WebPlayer:
    current_url = PIC
    _web_file = (SOUND, dict(HEADERS))

    def __init__(self):
        self.armed = []

    def set_web_file(self, audio, headers):
        self.armed.append((audio, dict(headers)))


def test_a_web_page_sent_from_the_window_comes_back_with_its_sound_and_headers():
    """The window's own pick of a page (mw_webstreams._web_pick) may be
    another page's by the time multiview closes: what went to the cell is
    kept with the title and armed again for that picture alone."""
    from dopeiptv.ui.mw_webstreams import _WebStreamsMixin
    h = _Lister()
    h.player = _WebPlayer()
    h._last_playback = {"url": PIC, "title": "A Trailer", "key": "https://www.youtube.com/watch?v=x",
                        "kind": "web", "item": {"name": "A Trailer"}}
    h._mv_note_docked(PIC, "A Trailer")
    assert h._mv_docked[PIC]["web_file"] == (SOUND, HEADERS)
    h._web_pick = {"url": "https://other.example/v.mp4", "audio": "https://other.example/a.m4a",
                   "headers": {}}
    h.player = _Player()                        # the window's player let go for the cell
    h._mv_back = h._mv_hand_back_pick(_Win([_Cell(PIC, muted=False, duration=120.0)]))
    h._mv_hand_back_due()
    assert h.seen[-1]["kind"] == "web" and h.seen[-1]["url"] == PIC
    assert h._web_pick == {"url": PIC, "audio": SOUND, "headers": HEADERS}
    # The start's own arm (main_window._play_open) takes it for that picture.
    h.player = _WebPlayer()
    _WebStreamsMixin._web_arm(h, PIC, "web")
    assert h.player.armed == [(SOUND, HEADERS)]
    # A film sent to a cell sets no pick of a page.
    h2 = _Lister()
    h2.player = _WebPlayer()
    h2._last_playback = {"url": "http://x/movie/1.mkv", "key": "vod-1", "kind": "movie"}
    h2._mv_note_docked("http://x/movie/1.mkv", "F")
    h2.player = _Player()
    h2._mv_back = h2._mv_hand_back_pick(_Win([_Cell("http://x/movie/1.mkv", muted=False,
                                                     duration=99.0)]))
    h2._mv_hand_back_due()
    assert getattr(h2, "_web_pick", None) is None and h2.seen[-1]["kind"] == "movie"


class _CoreMpv(dict):
    """A cell's mpv: what it was told, and whether it takes a file's options."""

    def __init__(self, takes=True):
        super().__init__()
        self.takes = takes
        self.ops: list = []

    def play(self, url):
        self.ops.append(("play", url))

    def command(self, *args):
        if args[0] == "loadfile" and len(args) > 2 and not self.takes:
            raise SystemError("this libmpv takes no options for a file")
        self.ops.append(args)


def _web_cell(m, web_file):
    from types import SimpleNamespace

    from dopeiptv.ui.multiview_cell import _MultiviewCell
    cell = _MultiviewCell.__new__(_MultiviewCell)     # its mpv only, no GL surface
    cell.video = SimpleNamespace(mpv=m, show=lambda: None)
    cell.title, cell._ts_capable, cell._muted = "A Trailer", False, True
    cell._want_aid = cell._want_sid = None
    cell._nerd_applied = False
    cell._live_url = PIC
    cell._web_file = web_file
    return cell


@pytest.fixture
def _no_proxy(monkeypatch):
    pytest.importorskip("PyQt6.QtWidgets")
    from PyQt6.QtWidgets import QApplication
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(var, raising=False)
    return QApplication.instance() or QApplication([])


def test_a_cell_plays_a_web_pages_picture_with_its_sound_and_headers(_no_proxy):
    m = _CoreMpv()
    cell = _web_cell(m, (SOUND, dict(HEADERS)))
    assert cell._mpv_play(PIC)
    load = [op for op in m.ops if op[0] == "loadfile"]
    assert len(load) == 1 and load[0][1] == PIC and ("play", PIC) not in m.ops
    opts = load[0][-1]
    assert "audio-files-append=" in opts and SOUND in opts
    assert "referrer=" in opts and "user-agent=" in opts
    # Another address through the same cell (an archive's): never with them.
    m.ops.clear()
    assert cell._mpv_play("https://rr1.example.googlevideo.com/other")
    assert ("play", "https://rr1.example.googlevideo.com/other") in m.ops
    assert not [op for op in m.ops if op[0] == "loadfile"]
    # No page's file: played as before.
    m.ops.clear()
    plain = _web_cell(m, None)
    assert plain._mpv_play(PIC) and ("play", PIC) in m.ops


def test_a_cell_never_plays_a_web_pages_picture_without_its_sound(_no_proxy):
    """A libmpv that takes no options for a file: the picture is not played
    alone - stopped, the cell says it did not start."""
    m = _CoreMpv(takes=False)
    assert _web_cell(m, (SOUND, dict(HEADERS)))._mpv_play(PIC) is False
    assert ("play", PIC) not in m.ops and ("stop",) in m.ops
    # Headers alone, no sound apart: the picture plays as it would anyway.
    m = _CoreMpv(takes=False)
    assert _web_cell(m, ("", dict(HEADERS)))._mpv_play(PIC)
    assert ("play", PIC) in m.ops
