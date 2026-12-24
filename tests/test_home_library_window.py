"""The paired server's library in Local files (ui/mw_home_library.py, on a
stand-in window - no Qt window, no server): offered only while this computer
may watch there, never in a kids profile, and only once the server answered
that it shares something; its films, series and other videos as its
categories, a series opened on its episodes with a way back, a file played
from the server through the relay as the server's recordings are - no
History, its resume point under its key; the library shown last shown
again, this computer's once the server shares nothing."""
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


class Settings(dict):
    def value(self, key: str, default: Any = None) -> Any:
        return self.get(key, default)

    def setValue(self, key: str, value: Any) -> None:  # noqa: N802 - Qt's name
        self[key] = value


class Window(hl._HomeLibraryMixin):
    def __init__(self, paired: Any, kids: bool = False) -> None:
        self.paired, self.kids = paired, kids
        self.mode, self._current_cat = "local", hl.cat_of(hl.FILMS)
        self.settings = Settings()
        self._last_cat: dict = {}
        self.loaded = 0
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

    def _load_categories(self) -> None:
        self.loaded += 1

    def pick(self, kind: str) -> None:
        """A category of the server's picked, as Local files' column does."""
        self._current_cat = hl.cat_of(kind)
        self._hs_lib_enter(self._current_cat)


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


def test_offered_once_the_server_answered_and_shares_something(monkeypatch):
    w = Window(_paired())
    assert not w._local_srv_offered(), "a server that never answered: nothing said of it"
    w._local_srv_look()
    assert w._local_srv_offered()
    assert w._hs_lib_categories() == [(tr("nav_movies"), hl.cat_of(hl.FILMS)),
                                      (tr("nav_series"), hl.cat_of(hl.SERIES)),
                                      (tr("hs_lib_videos"), hl.cat_of(hl.VIDEOS))]
    assert hl.kind_of(hl.cat_of(hl.SERIES)) == hl.SERIES
    assert hl.kind_of("/home/me/Videos") == "" and hl.kind_of(hl.ROOT + ":x") == ""
    monkeypatch.setattr(sl, "library", lambda _p: (False, [], [], []))
    w._local_srv_look()
    assert w._local_srv_offered(), "asked again only every LOOK_S"
    w._local_srv_look(force=True)
    assert not w._local_srv_offered(), "sharing nothing: no LIBRARY"
    assert not Window(_paired(), kids=True)._local_srv_offered()


def test_a_server_paired_while_the_old_one_is_asked_is_asked_itself(monkeypatch):
    """Paired anew while the last server's library was on its way: the new
    one's ask found one under way and was dropped, and the old answer was
    thrown away - nothing asked the new server for LOOK_S, nor before Local
    files was shown again."""
    jobs: list = []
    monkeypatch.setattr(hl, "run_async", lambda _pool, work, done, _f: jobs.append((work, done)))
    asked: list = []
    monkeypatch.setattr(sl, "library", lambda p: (asked.append(p.sid), (True, [FILM], [], []))[1])
    w = Window(_paired())
    w._local_srv_look()
    assert len(jobs) == 1
    new = _paired()
    new.sid = "e" * 32
    w.paired = new
    w._local_srv_paired_changed()
    while jobs:
        work, done = jobs.pop(0)
        done(work())
    assert asked == ["f" * 32, "e" * 32] and w._local_srv_offered()
    assert w._hs_lib_got[0] == new.sid


def test_the_library_shown_last_comes_back_and_gives_way_when_nothing_is_shared(monkeypatch):
    w = Window(_paired())
    w._local_srv_look()
    w._local_library_pick(hl.SERVER)
    assert w._local_at == hl.SERVER and w.settings[hl.LIB_KEY] == hl.SERVER and w.loaded == 1
    again = Window(_paired())
    again.settings[hl.LIB_KEY] = hl.SERVER
    again._local_srv_look()
    assert again._local_at == hl.SERVER, "the one shown last, once the server answered"
    monkeypatch.setattr(sl, "library", lambda _p: (False, [], [], []))
    w._local_srv_look(force=True)
    assert w._local_at == hl.OWN and w.loaded == 2, "this computer's, the server sharing nothing"
    w._local_library_pick(hl.SERVER)
    assert w._local_at == hl.OWN, "nothing to pick"


def test_series_then_their_episodes_and_back():
    w = Window(_paired())
    w.pick(hl.SERIES)
    shows = w.rendered[-1][0]
    assert [r["name"] for r in shows] == ["Bluey"] and not w.back_btn.shown
    assert w._hs_lib_where() == (tr("nav_series"), None)
    w._hs_lib_activate(shows[0])
    eps = w.rendered[-1][0]
    assert [r["name"] for r in eps] == [tr("hs_lib_episode", season=1, episode=1,
                                           title="Magic Xylophone")]
    assert w.back_btn.shown
    assert w._hs_lib_where() == ("Bluey", tr("fp_back_to", name=tr("nav_series")))
    assert w._hs_lib_up() and [r["name"] for r in w.rendered[-1][0]] == ["Bluey"]
    assert not w.back_btn.shown
    assert not w._hs_lib_up(), "at a category's top: no way back"
    w._hs_lib_activate(shows[0])
    w.pick(hl.FILMS)
    assert [r["name"] for r in w.rendered[-1][0]] == ["Heat"]
    w.pick(hl.SERIES)
    assert [r["name"] for r in w.rendered[-1][0]] == ["Bluey"], "a category anew at its top"


def test_a_file_plays_from_the_server_through_the_relay_and_nothing_in_history():
    w = Window(_paired())
    w.pick(hl.FILMS)
    heat = w.rendered[-1][0][0]
    assert "1995" in w._hs_lib_line(heat)
    assert tr("hs_rec_where") not in w._hs_lib_line(heat), "its library's header says it"
    w._hs_lib_activate(heat)
    url, title, key, kind, record = w.played[-1]
    assert url == f"http://127.0.0.1:1/k/{FILM.id}.mkv" and title == "Heat"
    assert kind == "recording" and record is False and key == f"srvlib:{'f' * 32}:{FILM.id}"


def test_rescan_asks_the_server_again(monkeypatch):
    w = Window(_paired())
    w.pick(hl.FILMS)
    assert [r["name"] for r in w.rendered[-1][0]] == ["Heat"]
    more = sl.LibItem("l_" + "e" * 20, "film", "Alien", "1979", 4000, "mkv", False)
    monkeypatch.setattr(sl, "library", lambda _p: (True, [FILM, more], [SHOW], [VIDEO]))
    assert w._hs_lib_rescan()
    assert [r["name"] for r in w.rendered[-1][0]] == ["Heat", "Alien"], "where it stands"
    w._current_cat = "/home/me/Videos"
    assert not w._hs_lib_rescan(), "a folder of this computer's: Local files' own Rescan"


def test_the_count_names_what_is_counted():
    w = Window(_paired())
    w.pick(hl.FILMS)
    assert w._hs_lib_count(8) == tr("count_movies", n=8)
    w.pick(hl.SERIES)
    assert w._hs_lib_count(1) == tr("count_series_one", n=1)
    w._hs_lib_activate(w.rendered[-1][0][0])
    assert w._hs_lib_count(2) == tr("count_episodes", n=2)
    w.pick(hl.VIDEOS)
    assert w._hs_lib_count(1) == tr("count_files", n=1)
