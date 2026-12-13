"""The paired server's library in Local files (ui/mw_home_library.py, on a
stand-in window - no Qt window, no server): its row only while this computer
may watch there and never in a kids profile, its films, series and other
videos as three folders with the way back of a folder's, a series opened on
its episodes, a file played from the server through the relay as the
server's recordings are - no History, its resume point under its key."""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from dopeiptv.core import server_link as sl
from dopeiptv.i18n import set_language, tr
from dopeiptv.ui import mw_home_library as hl

FILM = sl.LibItem("l_" + "a" * 20, "film", "Heat", "1995", 4000, "mkv", False)
VIDEO = sl.LibItem("l_" + "b" * 20, "video", "beach", "", 300, "mp4", False, collection="Holiday")
SHOW = sl.LibSeries("s_" + "c" * 20, "Bluey", 1, 2, False)
EPS = [sl.LibItem("l_" + "d" * 20, "episode", "Magic Xylophone", "", 300, "mp4", False,
                  series=SHOW.id, season=1, episode=1)]


class Relay:
    def library_url(self, lid: str, fmt: str) -> str:
        return f"http://127.0.0.1:1/k/{lid}.{fmt}"


class Window(hl._HomeLibraryMixin):
    def __init__(self, paired: Any, kids: bool = False) -> None:
        self.paired, self.kids = paired, kids
        self.mode, self._current_cat = "local", hl.ROOT
        self.all_items: list = []
        self.rendered: list = []
        self.played: list = []
        self.status: list = []
        self.back_btn = SimpleNamespace(shown=False, setText=lambda _t: None,
                                        show=lambda: setattr(self.back_btn, "shown", True),
                                        hide=lambda: setattr(self.back_btn, "shown", False))
        self.pool = None
        self._hs_lib_posters_at = ""

    def _hs_paired(self) -> Any:
        return self.paired

    def _hs_kids_here(self) -> bool:
        return self.kids

    def _render_rows(self, rows: list, _kind: str, empty: str | None = None) -> None:
        self.rendered.append((list(rows), empty))

    def _apply_filter(self) -> None:
        self.rendered.append((list(self.all_items), None))

    def _set_status(self, words: str, error: bool = False) -> None:
        self.status.append(words)

    def _set_list_status(self, words: str) -> None:
        self.status.append(words)

    def _hs_relay_for(self, _paired: Any) -> Relay:
        return Relay()

    def _hs_hold_relay(self) -> None:
        self.held = True

    def _start_playback(self, url: str, title: str, icon: Any, key: str, kind: str,
                        record: bool = True, **_k: Any) -> None:
        self.played.append((url, title, key, kind, record))

    def _kids_may_play(self, _kind: str, _it: dict) -> bool:
        return not self.kids


@pytest.fixture(autouse=True)
def now(monkeypatch):
    set_language("en")
    monkeypatch.setattr(hl, "run_async", lambda _pool, work, done, _failed: done(work()))
    monkeypatch.setattr(sl, "library", lambda _p: (True, [FILM], [SHOW], [VIDEO]))
    monkeypatch.setattr(sl, "library_episodes", lambda _p, sid: EPS if sid == SHOW.id else [])


def _paired(**more: Any) -> Any:
    return SimpleNamespace(sid="f" * 32, name="NAS", kids=False, may=lambda s: s == "watch",
                           **more)


def test_the_row_only_where_this_computer_may_watch_and_never_for_kids():
    assert Window(_paired())._hs_lib_row() == (f"{tr('hs_title')} · NAS", hl.ROOT)
    assert Window(None)._hs_lib_row() is None
    assert Window(_paired(), kids=True)._hs_lib_row() is None, "a kids profile"
    child = _paired()
    child.kids = True
    assert Window(child)._hs_lib_row() is None, "a child's device"


def test_three_folders_then_their_files_and_back_as_a_folder_s():
    w = Window(_paired())
    w._hs_lib_show()
    top = w.rendered[-1][0]
    assert [r["name"] for r in top] == [tr("nav_movies"), tr("nav_series"), tr("hs_lib_videos")]
    assert not w.back_btn.shown
    w._hs_lib_activate(top[1])
    shows = w.rendered[-1][0]
    assert [r["name"] for r in shows] == ["Bluey"] and w.back_btn.shown
    w._hs_lib_activate(shows[0])
    eps = w.rendered[-1][0]
    assert [r["name"] for r in eps] == [tr("hs_lib_episode", season=1, episode=1,
                                           title="Magic Xylophone")]
    assert w._hs_lib_where()[0] == f"Bluey · {tr('hs_title')} · NAS"
    assert w._hs_lib_up() and [r["name"] for r in w.rendered[-1][0]] == ["Bluey"]
    assert w._hs_lib_up() and not w.back_btn.shown
    assert not w._hs_lib_up(), "at its top: the way back is Local files' own"


def test_a_file_plays_from_the_server_through_the_relay_and_nothing_in_history():
    w = Window(_paired())
    w._hs_lib_show()
    w._hs_lib_activate(w.rendered[-1][0][0])
    heat = w.rendered[-1][0][0]
    assert w._hs_lib_line(heat).endswith(tr("hs_rec_where")) and "1995" in w._hs_lib_line(heat)
    w._hs_lib_activate(heat)
    url, title, key, kind, record = w.played[-1]
    assert url == f"http://127.0.0.1:1/k/{FILM.id}.mkv" and title == "Heat"
    assert kind == "recording" and record is False and key == f"srvlib:{'f' * 32}:{FILM.id}"


def test_nothing_shared_is_said_as_such(monkeypatch):
    monkeypatch.setattr(sl, "library", lambda _p: (False, [], [], []))
    w = Window(_paired())
    w._hs_lib_show()
    assert w.rendered[-1] == ([], tr("hs_lib_off"))


def test_rescan_asks_the_server_again_and_the_folders_say_what_they_hold(monkeypatch):
    w = Window(_paired())
    w._hs_lib_show()
    films, shows, videos = w.rendered[-1][0]
    assert w._hs_lib_line(films) == tr("count_movies_one", n=1)
    assert w._hs_lib_line(shows) == tr("count_series_one", n=1)
    assert w._hs_lib_line(videos) == tr("count_files", n=1)
    more = sl.LibItem("l_" + "e" * 20, "film", "Alien", "1979", 4000, "mkv", False)
    monkeypatch.setattr(sl, "library", lambda _p: (True, [FILM, more], [SHOW], [VIDEO]))
    w._hs_lib_activate(films)
    assert [r["name"] for r in w.rendered[-1][0]] == ["Heat"]
    assert w._hs_lib_rescan()
    assert [r["name"] for r in w.rendered[-1][0]] == ["Heat", "Alien"], "where it stands"
    w._current_cat = "/home/me/Videos"
    assert not w._hs_lib_rescan(), "a folder of this computer's: Local files' own Rescan"


def test_the_count_names_what_is_counted():
    w = Window(_paired())
    w._hs_lib_show()
    assert w._hs_lib_count(3) == tr("hs_lib_where", name="NAS")
    w._hs_lib_activate(w.rendered[-1][0][0])
    assert w._hs_lib_count(8) == tr("count_movies", n=8)
    w._hs_lib_up()
    w._hs_lib_activate(w.rendered[-1][0][1])
    assert w._hs_lib_count(1) == tr("count_series_one", n=1)
    w._hs_lib_activate(w.rendered[-1][0][0])
    assert w._hs_lib_count(2) == tr("count_episodes", n=2)
