"""TV mode's Library: this computer's films, series, other videos, music,
recordings, downloads and radio, and the paired server's own in a library
of their own (core/tv_library.py, ui/tv_library.py, ui/mw_tv_library.py).

- The categories each library has: a kids profile this computer's
  downloads alone, the server's never.
- Local files' copy read as from outside: a file outside its folder left
  out, a film by its year, a home video and a collection's file as other
  videos, a series' episodes in order; a folder with no copy walked.
- The screen: the two libraries' tabs only while a server may be had, a
  category read as the remote rests on it, OK opening a series or playing
  a title, Back up a step and then to the categories; an answer for a
  category left meanwhile never shown.
- Each title played through the window's own path for it.
"""
from __future__ import annotations

import os
import types

import pytest

from dopeiptv.core import tv_library as tl
from dopeiptv.ui import mw_tv_library

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_APP = None


def _app():
    from PyQt6.QtWidgets import QApplication
    global _APP
    _APP = QApplication.instance() or QApplication([])
    return _APP


# -- what there is --------------------------------------------------------------------------

def test_the_categories_of_each_library():
    assert tl.categories(tl.HERE) == list(tl.ORDER)
    assert tl.categories(tl.HERE, kids=True) == [tl.DOWNLOADS]
    assert tl.categories(tl.SERVER) == list(tl.ON_SERVER)
    assert tl.categories(tl.SERVER, kids=True) == []
    assert tl.categories(tl.SERVER, shared={tl.MUSIC, tl.FILMS}) == [tl.FILMS, tl.MUSIC]


def _entry(root):
    j = os.path.join
    return {
        "movies": [{"_path": j(root, "Alpha (2019).mkv"), "stream_icon": j(root, "alpha.jpg")},
                   {"_path": j(root, "Holiday.mp4"), "_home": True},
                   {"_path": "/elsewhere/Beta (2020).mkv"},
                   {"_path": j(root, "Gamma (2018).mkv"), "stream_icon": "/etc/passwd"},
                   "not a row", {"_path": 5}],
        "series": {"Coast": [[1, 2, j(root, "Coast", "Coast S01E02.mkv"), "Coast S01E02"],
                             [1, 1, j(root, "Coast", "Coast S01E01.mkv"), "Coast S01E01"],
                             [2, 1, "/elsewhere/Coast S02E01.mkv", "Coast S02E01"],
                             ["x", None, j(root, "Coast", "Coast S03E01.mkv")]],
                   "": [[1, 1, j(root, "a.mkv"), "a"]], "Bad": "nope"},
        "collections": {"Trips": [j(root, "Trips", "Rome.mp4"), "/elsewhere/x.mp4", 7]},
        "art": {"shows": {"Coast": j(root, "Coast", "poster.jpg"), "X": "/etc/x.jpg"},
                "files": {j(root, "Coast", "Coast S01E01.mkv"): j(root, "Coast", "e1.jpg")}},
    }


def test_local_files_copy_is_read_as_from_outside(tmp_path):
    root = str(tmp_path)
    v = tl.from_entry(_entry(root), root)
    assert [r["name"] for r in v.films] == ["Alpha (2019)", "Gamma (2018)"]
    assert v.films[0]["stream_icon"].endswith("alpha.jpg")
    assert v.films[1]["stream_icon"] == ""              # a picture elsewhere: none
    assert sorted(r["name"] for r in v.videos) == ["Holiday", "Rome"]
    assert list(v.series) == ["Coast"]
    assert len(v.series["Coast"]) == 3                  # the one elsewhere left out
    assert v.show_art == {"Coast": os.path.join(root, "Coast", "poster.jpg")}
    for bad in (None, [], "x", {"movies": "x", "series": [], "art": 5}):
        assert tl.from_entry(bad, root).empty()


def test_series_and_their_episodes_in_order(tmp_path):
    root = str(tmp_path)
    v = tl.merged([tl.from_entry(_entry(root), root)])
    rows = tl.series_rows(v)
    assert [(r["name"], r["_seasons"], r["_episodes"]) for r in rows] == [("Coast", 2, 3)]
    eps = tl.episode_rows(v, "Coast")
    assert [(e["_season"], e["_episode"]) for e in eps] == [(0, 0), (1, 1), (1, 2)]
    assert eps[1]["stream_icon"].endswith("e1.jpg")
    assert eps[1]["name"].startswith("Coast · S1 E1")


def test_two_folders_as_one(tmp_path):
    a, b = str(tmp_path / "a"), str(tmp_path / "b")
    one = tl.from_entry({"movies": [{"_path": os.path.join(a, "Zed (2001).mkv")}],
                         "series": {"S": [[1, 1, os.path.join(a, "S S01E01.mkv"), "S S01E01"]]}}, a)
    two = tl.from_entry({"movies": [{"_path": os.path.join(b, "Ann (2002).mkv")}],
                         "series": {"S": [[1, 2, os.path.join(b, "S S01E02.mkv"), "S S01E02"]]}}, b)
    v = tl.merged([one, two, one])
    assert [r["name"] for r in v.films] == ["Ann (2002)", "Zed (2001)"]
    assert len(v.series["S"]) == 2


def test_a_folder_with_no_copy_is_walked(tmp_path):
    (tmp_path / "Film (2010)").mkdir()
    (tmp_path / "Film (2010)" / "Film (2010).mkv").write_bytes(b"")
    (tmp_path / "Show").mkdir()
    (tmp_path / "Show" / "Show S01E01.mkv").write_bytes(b"")
    (tmp_path / "home.mp4").write_bytes(b"")
    v = tl.from_entry(tl.walk(str(tmp_path)), str(tmp_path))
    assert [r["name"] for r in v.films] == ["Film (2010)"]
    assert list(v.series) == ["Show"]
    assert [r["name"] for r in v.videos] == ["home"]
    assert tl.walk(str(tmp_path), stop=lambda: True)["movies"] == []


# -- the screen -----------------------------------------------------------------------------

class _ScreenWin:
    """What LibraryScreen asks of the window."""

    def __init__(self, server=""):
        self.poster_art = None
        self.logos = None
        self.settings = None
        self.server = server
        self.asked: list = []
        self.played: list = []
        self.answers: dict = {}

    def _tv_has_picture(self):
        return False

    def _tv_now_title(self):
        return ""

    def _tvl_server(self):
        return self.server

    def _tvl_categories(self, where):
        return tl.categories(where)

    def _tvl_rows(self, where, cat, opened, done):
        self.asked.append((where, cat, opened, done))
        key = (where, cat, (opened or {}).get("name"))
        if key in self.answers:
            done(self.answers[key], "")

    def _tvl_play(self, where, cat, row, rows, opened):
        self.played.append((where, cat, row["name"], opened))


def _screen(win):
    from dopeiptv.ui import tv_mode
    from dopeiptv.ui.tv_library import LibraryScreen
    _app()
    page = tv_mode.TvPage(win)
    scr = page.screen("library")
    assert isinstance(scr, LibraryScreen)
    page.show_screen("library", focus=False)
    return page, scr


def test_the_library_tab_is_among_the_pages_tabs():
    from dopeiptv.ui.tv_mode import TvPage
    keys = [k for k, _w in TvPage.TABS]
    assert keys.index("library") == keys.index("series") + 1


def test_the_server_s_tab_only_while_it_may_be_had():
    page, scr = _screen(_ScreenWin())
    assert scr.libs_row.isHidden() and not scr.left_title.isHidden()
    assert scr.lib_tiles[0] not in scr.focusables()
    win = _ScreenWin(server="Home server")
    page, scr = _screen(win)
    assert not scr.libs_row.isHidden()
    assert scr.lib_tiles[1] in scr.focusables()
    scr.lib_tiles[1].click()
    assert scr.where == tl.SERVER
    assert [c["_cat"] for c in scr.cats.items()] == list(tl.ON_SERVER)
    assert win.asked[-1][:2] == (tl.SERVER, tl.FILMS)
    win.server = ""
    scr.server_changed()
    assert scr.where == tl.HERE and scr.libs_row.isHidden()


def test_another_server_never_keeps_what_was_open_of_the_one_before():
    win = _ScreenWin(server="Home server")
    win.answers[(tl.SERVER, tl.SERIES, None)] = [{"name": "Coast", "_open": True}]
    win.answers[(tl.SERVER, tl.SERIES, "Coast")] = [{"name": "S1 E1"}]
    page, scr = _screen(win)
    scr.lib_tiles[1].click()
    scr.cats.set_row([c["_cat"] for c in scr.cats.items()].index(tl.SERIES))
    scr.load_items()
    scr.open_folder(scr.rows[0])
    assert scr.opened is not None and page.focus_widget() is scr.plain
    scr.server_changed()
    assert scr.opened is None and [r["name"] for r in scr.rows] == ["Coast"]
    assert page.focus_widget() in scr.focusables(), "the remote is never left nowhere"
    # Not on show: nothing asked of the server until it is opened.
    page.current = "home"
    asked = len(win.asked)
    scr.server_changed()
    assert len(win.asked) == asked
    page.show_screen("library", focus=False)
    assert len(win.asked) > asked and scr.where == tl.SERVER
    # This computer's own library is left as it is.
    scr.lib_tiles[0].click()
    asked = len(win.asked)
    scr.server_changed()
    assert len(win.asked) == asked


def test_a_series_opens_and_back_goes_up():
    win = _ScreenWin()
    win.answers[(tl.HERE, tl.SERIES, None)] = [{"name": "Coast", "_open": True}]
    win.answers[(tl.HERE, tl.SERIES, "Coast")] = [{"name": "S1 E1"}, {"name": "S1 E2"}]
    page, scr = _screen(win)
    scr.cats.set_row(1)
    scr.load_items()
    assert scr.shown() is scr.grid and scr.grid.count() == 1
    scr.activate(scr.grid)
    assert scr.opened["name"] == "Coast"
    assert scr.shown() is scr.plain and scr.plain.count() == 2
    assert scr.head.text() == "Coast"
    scr.plain.set_row(1)
    scr.activate(scr.plain)
    assert win.played == [(tl.HERE, tl.SERIES, "S1 E2", {"name": "Coast", "_open": True})]
    assert scr.back(scr.plain) is True
    assert scr.opened is None and scr.shown() is scr.grid
    assert scr.back(scr.grid) is True
    assert scr.back(scr.cats) is False


def test_recordings_and_radio_are_a_list_with_logos():
    win = _ScreenWin()
    win.answers[(tl.HERE, tl.RADIO, None)] = [{"name": "Station", "_sub": "Sweden"}]
    page, scr = _screen(win)
    scr.cats.set_row(tl.ORDER.index(tl.RADIO))
    scr.load_items()
    assert scr.shown() is scr.list and scr.list.count() == 1
    scr.activate(scr.list)
    assert win.played[-1][:3] == (tl.HERE, tl.RADIO, "Station")


def test_an_answer_for_a_category_left_meanwhile_is_dropped():
    win = _ScreenWin()
    page, scr = _screen(win)
    late = win.asked[-1][3]                 # Films', still on its way
    scr.cats.set_row(1)
    scr.load_items()
    late([{"name": "Old"}], "")
    assert scr.grid.count() == 0
    win.asked[-1][3]([{"name": "Coast", "_open": True}], "")
    assert [r["name"] for r in scr.grid.items()] == ["Coast"]


def test_none_says_why():
    win = _ScreenWin()
    page, scr = _screen(win)
    win.asked[-1][3]([], "Add folders")
    assert not scr.note.isHidden() and scr.note.text() == "Add folders"


# -- the window's side ----------------------------------------------------------------------

class _Win(mw_tv_library._TvLibraryMixin):
    def __init__(self, kids=False, paired=None):
        self.kids = kids
        self.paired = paired
        self.calls: list = []

    def _profile_kids(self):
        return self.kids

    def _hs_lib_row(self):
        return ("Home server · Hemma", "x") if self.paired is not None else None

    def _hs_paired(self):
        return self.paired

    def __getattr__(self, name):
        if name.startswith(("_pb_", "_dl_", "_radio_", "_hs_", "_mu_", "_start_", "_show_")):
            return lambda *a, **k: self.calls.append((name, a))
        raise AttributeError(name)


def test_a_kids_profile_has_the_downloads_alone():
    w = _Win(kids=True, paired=types.SimpleNamespace(sid="s"))
    assert w._tvl_categories(tl.HERE) == [tl.DOWNLOADS]
    assert w._tvl_categories(tl.SERVER) == []
    assert w._tvl_server() == ""
    got = []
    w._tvl_here_rows(tl.FILMS, None, lambda rows, note="": got.append(rows))
    assert got == [[]]


def test_no_server_no_server_library():
    w = _Win()
    assert w._tvl_server() == ""
    assert w._tvl_categories(tl.SERVER) == []
    assert w._tvl_categories(tl.HERE) == list(tl.ORDER)


@pytest.mark.parametrize("where,cat,row,call", [
    (tl.SERVER, tl.FILMS, {"name": "F", "_srvlib": "1"}, "_hs_lib_play"),
    (tl.SERVER, tl.RECORDINGS, {"name": "R", "_srv": "2"}, "_hs_rec_play"),
    (tl.HERE, tl.RADIO, {"name": "St", "url": "https://x"}, "_radio_play"),
    (tl.HERE, tl.DOWNLOADS, {"name": "D", "_dl": object()}, "_dl_play"),
    (tl.HERE, tl.FILMS, {"name": "L", "_path": "/m/L.mkv"}, "_pb_play_local"),
])
def test_each_title_plays_through_the_window_s_own_path(where, cat, row, call):
    w = _Win()
    w._tvl_play(where, cat, row, [row], None)
    assert [c[0] for c in w.calls] == [call]


def test_an_episode_plays_with_its_series_as_the_queue():
    w = _Win()
    rows = [{"name": "E1", "_path": "/m/S/E1.mkv"}, {"name": "E2", "_path": "/m/S/E2.mkv"}]
    w._tvl_play(tl.HERE, tl.SERIES, rows[1], rows, {"name": "S"})
    assert w.calls == [("_pb_play_local", ("/m/S/E2.mkv", ["/m/S/E1.mkv", "/m/S/E2.mkv"]))]
    w.calls.clear()
    w._tvl_play(tl.HERE, tl.FILMS, rows[0], rows, None)
    assert w.calls == [("_pb_play_local", ("/m/S/E1.mkv", ["/m/S/E1.mkv"]))]


def test_a_recording_here_that_is_gone_plays_nothing(tmp_path):
    w = _Win()
    w._tvl_play(tl.HERE, tl.RECORDINGS, {"name": "R", "_path": str(tmp_path / "gone.ts")},
                [], None)
    assert [c[0] for c in w.calls] == ["_show_toast"]


def test_this_computer_s_videos_as_its_categories(tmp_path):
    root = str(tmp_path)
    w = _Win()
    w._tvl_videos = tl.merged([tl.from_entry(_entry(root), root)])
    films = w._tvl_videos_of(tl.FILMS, None)
    assert [r["name"] for r in films] == ["Alpha (2019)", "Gamma (2018)"]
    shows = w._tvl_videos_of(tl.SERIES, None)
    assert shows[0]["_open"] is True
    eps = w._tvl_videos_of(tl.SERIES, shows[0])
    assert [e["name"] for e in eps][1:] == ["S1 E1", "S1 E2"]
    assert [r["name"] for r in w._tvl_videos_of(tl.VIDEOS, None)] == ["Holiday", "Rome"]


def test_no_folders_says_where_they_come_from():
    w = _Win()
    w._local_dirs = lambda: []
    got = []
    w._tvl_videos_rows(tl.FILMS, None, lambda rows, note="": got.append((rows, note)))
    assert got[0][0] == [] and got[0][1]
