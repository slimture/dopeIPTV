"""Local files reads the NFO files beside a person's own videos
(ui/mw_local_nfo.py, core/nfo.py): a film's title, year and plot over the
file name's guess, its poster by the TMDB or IMDb id the NFO names - the
key and the id alone -, an episode's title, a show's plot and id; nothing
asked offline or about a title playing privately by any name it goes by; a
broken, hostile or linked NFO is nothing and the guess stands; what they
said kept between runs and read back as from outside. Driven on the Local
files stub of tests/test_local_section.py, its pool's jobs run inline."""
from __future__ import annotations

import json

import pytest

from dopeiptv.core import nfo, offline, privacy
from tests.test_local_section import _Asks, _art_window, _listed, _Stub

POSTER_ID = "https://image.tmdb.org/t/p/w500/by-id.jpg"
POSTER_FIND = "https://image.tmdb.org/t/p/w500/by-find.jpg"
POSTER_WORDS = "https://image.tmdb.org/t/p/w500/by-words.jpg"

MATRIX = b"""<?xml version="1.0" encoding="UTF-8"?>
<movie>
  <title>The Matrix</title>
  <year>1999</year>
  <plot>A hacker learns the truth.</plot>
  <uniqueid type="tmdb">603</uniqueid>
  <uniqueid type="imdb">tt0133093</uniqueid>
  <thumb>http://127.0.0.1/never.jpg</thumb>
</movie>"""


@pytest.fixture(autouse=True)
def _inline(monkeypatch):
    import dopeiptv.ui.mw_local as ml
    import dopeiptv.ui.mw_local_library as mll

    def run_now(_pool, fn, done, err=None):
        try:
            done(fn())
        except Exception as e:      # noqa: BLE001 - as run_async hands it on
            if err:
                err(e)
    monkeypatch.setattr(ml, "run_async", run_now)
    monkeypatch.setattr(mll, "run_async", run_now)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def blocked(*_a, **_k):
        raise AssertionError("test tried to open a network connection")
    monkeypatch.setattr("urllib.request.urlopen", blocked)
    from dopeiptv.core._lazy_requests import requests
    monkeypatch.setattr(requests, "get", blocked, raising=False)


@pytest.fixture(autouse=True)
def _online():
    offline.set_mode(offline.OFF)
    yield
    offline.set_mode(offline.OFF)


class _ById(_Asks):
    """TMDB asked by id, by IMDb id and by words, each written down."""

    def __init__(self, ids=None, finds=None, words=None):
        super().__init__(words or {})
        self.ids, self.finds = ids or {}, finds or {}

    def poster_by_id(self, tmdb_id, kind):
        self.asked.append(("id", tmdb_id, kind))
        return self.ids.get(tmdb_id, "")

    def poster_by_imdb(self, imdb_id, kind):
        self.asked.append(("imdb", imdb_id, kind))
        return self.finds.get(imdb_id, "")


def _window(tmp_path, tm):
    w, frames = _art_window(tmp_path, tm)
    w._nfo_cache_path = lambda: str(tmp_path / "cache" / "local_nfo.json")
    return w, frames


def _film(root, stem="The.Matrix.1999.1080p.BluRay.x264", nfo_bytes=MATRIX):
    root.mkdir(parents=True, exist_ok=True)
    (root / f"{stem}.mkv").write_bytes(b"x")
    if nfo_bytes is not None:
        (root / f"{stem}.nfo").write_bytes(nfo_bytes)
    return str(root / f"{stem}.mkv")


def _row(w, path):
    return next(r for r in w.rendered if r.get("_path") == path)


def test_a_films_nfo_names_its_card_and_its_poster_is_asked_by_its_id(tmp_path):
    root = tmp_path / "Movies"
    path = _film(root, "Matrix.1999.1080p.BluRay.x264")
    tm = _ById(ids={603: POSTER_ID})
    w, _frames = _window(tmp_path, tm)
    _listed(w, root)
    row = _row(w, path)
    assert row["name"] == "The Matrix (1999)"
    assert (row["_clean_title"], row["_year"], row["_plot"]) == \
        ("The Matrix", "1999", "A hacker learns the truth.")
    assert row["stream_icon"] == POSTER_ID
    assert tm.asked == [("id", 603, "vod")]                     # no search, no words
    assert row["_guess"]["name"] == "Matrix (1999)"             # the file's, kept


def test_an_imdb_id_alone_through_find_and_a_miss_asks_by_the_nfos_words(tmp_path):
    root = tmp_path / "Movies"
    only_imdb = MATRIX.replace(b'<uniqueid type="tmdb">603</uniqueid>', b"")
    path = _film(root, "Matrix.1999", only_imdb)
    tm = _ById(finds={"tt0133093": POSTER_FIND})
    w, _frames = _window(tmp_path, tm)
    _listed(w, root)
    assert _row(w, path)["stream_icon"] == POSTER_FIND
    assert tm.asked == [("imdb", "tt0133093", "vod")]
    # Neither id known to TMDB: its words then - the NFO's, not the file's.
    path2 = _film(tmp_path / "More", "Matrix.1999")
    tm2 = _ById(words={"The Matrix": POSTER_WORDS})
    w2, _ = _window(tmp_path / "w2", tm2)
    _listed(w2, tmp_path / "More")
    assert tm2.asked == [("id", 603, "vod"), ("imdb", "tt0133093", "vod"),
                         ("The Matrix", "vod", 1999, True)]
    assert _row(w2, path2)["stream_icon"] == POSTER_WORDS


def test_kodis_url_nfo_gives_the_id_and_the_name_stays_the_files(tmp_path):
    root = tmp_path / "Movies"
    path = _film(root, "Alien.1979.720p", b"https://www.themoviedb.org/movie/348-alien\n")
    tm = _ById(ids={348: POSTER_ID})
    w, _ = _window(tmp_path, tm)
    _listed(w, root)
    row = _row(w, path)
    assert row["name"] == "Alien (1979)" and row["stream_icon"] == POSTER_ID
    assert tm.asked == [("id", 348, "vod")]


@pytest.mark.parametrize("bad", [
    b'<!DOCTYPE movie [<!ENTITY t "Evil">]><movie><title>&t;</title></movie>',
    b"<movie><title>Cut short",
    b"<movie>" + b"<a>" * 64 + b"</a>" * 64 + b"</movie>",
    b"<movie><title>A</title><plot>" + b"x" * nfo.NFO_MAX + b"</plot></movie>",
    b"\x00\xff garbage",
])
def test_a_broken_or_hostile_nfo_is_nothing_and_the_guess_stands(tmp_path, bad):
    root = tmp_path / "Movies"
    path = _film(root, "Matrix.1999", bad)
    tm = _ById(words={"Matrix": POSTER_WORDS})
    w, _ = _window(tmp_path, tm)
    _listed(w, root)
    row = _row(w, path)
    assert row["name"] == "Matrix (1999)" and "_plot" not in row
    assert tm.asked == [("Matrix", "vod", 1999, True)]
    assert row["stream_icon"] == POSTER_WORDS


def test_an_nfo_that_is_a_link_is_never_read(tmp_path):
    elsewhere = tmp_path / "elsewhere.nfo"
    elsewhere.write_bytes(MATRIX)
    root = tmp_path / "Movies"
    path = _film(root, "Matrix.1999", None)
    (root / "Matrix.1999.nfo").symlink_to(elsewhere)
    tm = _ById(ids={603: POSTER_ID})
    w, _ = _window(tmp_path, tm)
    _listed(w, root)
    assert _row(w, path)["name"] == "Matrix (1999)"
    assert all(a[0] != "id" for a in tm.asked)


@pytest.mark.parametrize("private", ["The Matrix", "Matrix", "Matrix (1999)", "The Matrix (1999)"])
def test_nothing_is_asked_about_a_title_playing_privately_by_any_name(tmp_path, monkeypatch,
                                                                      private):
    """The NFO's title, the file name's guess, the card's name: whichever
    private viewing holds, neither its id nor its words go to TMDB."""
    monkeypatch.setattr(privacy, "title_private", lambda t: t == private)
    root = tmp_path / "Movies"
    path = _film(root, "Matrix.1999")
    tm = _ById(ids={603: POSTER_ID})
    w, _ = _window(tmp_path, tm)
    _listed(w, root)
    assert tm.asked == []
    assert _row(w, path)["name"] == "The Matrix (1999)"         # read here, sent nowhere


def test_nothing_is_asked_offline(tmp_path):
    offline.set_mode(offline.HAND)
    root = tmp_path / "Movies"
    path = _film(root)
    tm = _ById(ids={603: POSTER_ID})
    w, _ = _window(tmp_path, tm)
    _listed(w, root)
    assert tm.asked == [] and not _row(w, path)["stream_icon"]
    assert _row(w, path)["name"] == "The Matrix (1999)"


def test_an_episodes_nfo_names_it_and_its_id_is_never_asked(tmp_path):
    root = tmp_path / "TV" / "30 Rock" / "Season 1"
    root.mkdir(parents=True)
    (root / "30.Rock.S01E01.mkv").write_bytes(b"x")
    (root / "30.Rock.S01E01.nfo").write_bytes(
        b"<episodedetails><title>Pilot</title><showtitle>30 Rock</showtitle><season>1</season>"
        b"<episode>1</episode><plot>Liz.</plot><uniqueid type='tmdb'>322434</uniqueid>"
        b"</episodedetails>")
    tm = _ById(ids={322434: POSTER_ID})
    w, _ = _window(tmp_path, tm)
    _listed(w, root)
    row = _row(w, str(root / "30.Rock.S01E01.mkv"))
    assert row["name"] == "30 Rock · S1 E1 · Pilot" and row["_plot"] == "Liz."
    assert "_tmdb" not in row and tm.asked == []


def test_tmdb_and_the_frame_wait_for_an_nfo_still_read(tmp_path, monkeypatch):
    """The guess is never looked up, nor a frame grabbed, for a title its
    NFO is still to name."""
    import dopeiptv.providers.cast_bridge as cb
    import dopeiptv.ui.mw_local_library as mll
    from dopeiptv.ui.mw_local import _LocalFilesMixin
    root = tmp_path / "Movies"
    path = _film(root, "Matrix.1999")
    tm = _ById(words={"Matrix": POSTER_WORDS})
    w, _frames = _window(tmp_path, tm)
    held = []
    monkeypatch.setattr(w, "_local_run", lambda pool, job, done, fail: held.append((job, done)),
                        raising=False)
    _listed(w, root)
    row = _row(w, path)
    assert w._nfo_waits(row) and tm.asked == [] and not row.get("stream_icon")
    # The frame grab as it would go: not for it while its NFO is read.
    monkeypatch.setattr(cb, "ffmpeg_path", lambda: "ffmpeg")
    inline = mll.run_async
    monkeypatch.setattr(mll, "run_async", lambda pool, job, done, fail=None: None)
    _LocalFilesMixin._local_make_thumbs(w, [row])
    assert path not in getattr(w, "_local_thumb_busy", set())
    monkeypatch.setattr(mll, "run_async", inline)
    for job, done in held:
        done(job())
    assert not w._nfo_waits(row)
    assert tm.asked == [("id", 603, "vod"), ("imdb", "tt0133093", "vod"),
                        ("The Matrix", "vod", 1999, True)]
    monkeypatch.setattr(mll, "run_async", lambda pool, job, done, fail=None: None)
    _LocalFilesMixin._local_make_thumbs(w, [row])
    assert path in w._local_thumb_busy                           # its frame now


def test_what_an_nfo_said_is_kept_shown_at_once_and_read_back_as_from_outside(tmp_path,
                                                                              monkeypatch):
    root = tmp_path / "Movies"
    path = _film(root, "Matrix.1999")
    w, _ = _window(tmp_path, _ById(ids={603: POSTER_ID}))
    _listed(w, root)
    w._nfo_cache_save(now=True)
    kept = json.loads((tmp_path / "cache" / "local_nfo.json").read_text())
    assert kept["v"] == nfo.CACHE_VERSION and kept["nfo"][0][1]["tm"] == 603
    # The next run: its name at once, before the file is read again.
    w2, _ = _window(tmp_path, _ById(ids={603: POSTER_ID}))
    assert w2._nfo_ready()                       # the kept ones came from their file
    held = []
    monkeypatch.setattr(w2, "_local_run", lambda pool, job, done, fail: held.append(job),
                        raising=False)
    _listed(w2, root)
    assert _row(w2, path)["name"] == "The Matrix (1999)" and held     # read again behind
    # A cache file somebody changed: each entry checked as an NFO's own.
    nfo_at = str(root / "Matrix.1999.nfo")
    (tmp_path / "cache" / "local_nfo.json").write_text(json.dumps({"v": nfo.CACHE_VERSION, "nfo": [
        [nfo_at, {"k": "movie", "t": "<i>Evil</i>\nTitle", "y": "1999", "tm": "603",
                  "im": "tt1"}]]}))
    w3, _ = _window(tmp_path, _ById())
    assert w3._nfo_ready()
    monkeypatch.setattr(w3, "_local_run", lambda *a: None, raising=False)
    _listed(w3, root)
    row = _row(w3, path)
    assert row["name"] == "Evil Title (1999)" and "_tmdb" not in row and "_imdb" not in row


def test_a_poster_tmdb_gave_for_the_guess_is_asked_again_by_the_nfos_id(tmp_path):
    root = tmp_path / "Movies"
    path = _film(root, "Matrix.1999")
    tm = _ById(ids={603: POSTER_ID})
    w, _ = _window(tmp_path, tm)
    w.all_items = [{"_kind": "local", "_path": path, "_key": path, "name": "Matrix (1999)",
                    "_clean_title": "Matrix", "_year": "1999", "_filename": "Matrix.1999",
                    "stream_icon": POSTER_WORDS, "_nfo": str(root / "Matrix.1999.nfo")}]
    w._local_find_nfo(w.all_items)
    assert w.all_items[0]["stream_icon"] == POSTER_ID and tm.asked == [("id", 603, "vod")]
    # One's own picture beside it is never replaced.
    tm.asked.clear()
    own = str(root / "poster.jpg")
    w.all_items[0]["stream_icon"] = own
    w._local_resolve_posters(w.all_items)
    assert w.all_items[0]["stream_icon"] == own and tm.asked == []


def test_the_library_reads_its_films_and_shows_nfo_files_and_keeps_where_they_are(tmp_path,
                                                                                  monkeypatch):
    from dopeiptv.ui.mw_local import _LocalFilesMixin

    class _Real(_Stub):
        _library_cache = _LocalFilesMixin._library_cache
        _save_library_cache = _LocalFilesMixin._save_library_cache

    root = tmp_path / "Lib"
    film = _film(root / "Matrix (1999)", "Matrix (1999)")
    show = root / "Rock"
    (show / "Season 1").mkdir(parents=True)
    (show / "tvshow.nfo").write_bytes(b"<tvshow><title>30 Rock</title><year>2006</year>"
                                      b"<plot>Sketches.</plot><uniqueid type='tmdb'>4608</uniqueid>"
                                      b"</tvshow>")
    ep = show / "Season 1" / "Rock.S01E01.mkv"
    ep.write_bytes(b"x")
    (show / "Season 1" / "Rock.S01E01.nfo").write_bytes(
        b"<episodedetails><title>Pilot</title><season>1</season><episode>1</episode>"
        b"</episodedetails>")
    monkeypatch.setattr(_Real, "_library_cache_path",
                        lambda self: str(tmp_path / "cache" / "lib.json"))
    tm = _ById(ids={603: POSTER_ID, 4608: POSTER_FIND})
    w = _Real()
    w._nfo_cache_path = lambda: str(tmp_path / "cache" / "local_nfo.json")
    w.tmdb = type("R", (), {"client": tm})()
    w.list_model = type("M", (), {"refresh_all": lambda self: None})()
    w.settings.setValue("music_art_online", "false")
    w._local_make_thumbs = lambda rows, _round=0: None
    w.settings.setValue("local_view", "series")
    w._current_cat = str(root)
    w._load_local_items(str(root))
    rows = {r.get("_key"): r for r in w.rendered if not r.get("_header")}
    assert rows[film]["name"] == "The Matrix (1999)" and rows[film]["stream_icon"] == POSTER_ID
    series = rows["localseries::Rock"]
    assert series["name"] == "Rock"                              # its index is by name
    assert series["_plot"] == "Sketches." and series["stream_icon"] == POSTER_FIND
    assert ("id", 4608, "tv") in tm.asked and ("id", 603, "vod") in tm.asked
    assert w._local_file_nfo[str(ep)] == str(show / "Season 1" / "Rock.S01E01.nfo")
    kept = json.loads((tmp_path / "cache" / "lib.json").read_text())["roots"][str(root)]
    assert kept["art"]["shownfo"] == {"Rock": str(show / "tvshow.nfo")}
    # A library cache somebody changed: NFO paths elsewhere, an NFO's words
    # and ids written into a row - none of it taken.
    kept["art"]["nfo"] = {str(ep): "/etc/passwd.nfo", "/x/a.mkv": "/y/a.nfo"}
    kept["art"]["shownfo"] = {"Rock": "/etc/tvshow.nfo", "Bad": 5}
    row = next(r for r in kept["movies"] if r["_path"] == film)
    row.update({"_nfo": "/etc/evil.nfo", "_tmdb": 1, "_imdb": "tt9999999", "_plot": "Evil",
                "_guess": {"name": "Matrix (1999)", "_clean_title": "Matrix", "_year": "1999"}})
    path = tmp_path / "cache" / "lib.json"
    data = json.loads(path.read_text())
    data["roots"][str(root)] = kept
    path.write_text(json.dumps(data))
    w2 = _Real()
    w2._nfo_cache_path = lambda: str(tmp_path / "nothing.json")
    w2._local_scan_done = {str(root): __import__("time").monotonic()}
    w2.settings.setValue("local_view", "series")
    w2._current_cat = str(root)
    w2._load_local_items(str(root))
    assert w2._local_file_nfo == {} and w2._local_show_nfo == {}
    cached = next(r for r in w2.rendered if r.get("_path") == film)
    assert cached["name"] == "Matrix (1999)"
    assert not any(k in cached for k in ("_nfo", "_tmdb", "_imdb", "_plot", "_guess"))


def test_the_detail_column_shows_the_nfos_plot():
    from dopeiptv.ui.mw_detail_media import _DetailMediaMixin

    class _Md:
        def __init__(self):
            self.plot_set = []

        def clear(self):
            pass

        def set_cast_look(self, _look):
            pass

        def set_head(self, *_a):
            pass

        def set_extra(self, **_k):
            pass

        def set_plot(self, text):
            self.plot_set.append(text)

    class _W(_DetailMediaMixin):
        _detail_name = "The Matrix (1999)"
        _tmdb_details = None

        def __init__(self):
            self.media_detail = _Md()
            self.settings = type("S", (), {"value": lambda self, k, d=None: d})()

        def _md_line(self, *_a):
            return ""

        def _md_rating_from(self, *_a):
            pass

        def _md_toggles(self):
            pass

        def _md_castable(self, *_a):
            return False

        def _md_sync_primary(self, *_a):
            pass

    w = _W()
    w._md_begin({"_kind": "local", "_plot": "A hacker learns the truth."}, "local")
    assert w.media_detail.plot_set == ["A hacker learns the truth."]
    w.media_detail.plot_set.clear()
    w._md_begin({"_kind": "local"}, "local")
    assert w.media_detail.plot_set == []


def test_a_local_series_pages_episode_takes_its_nfos_title_and_plot():
    from dopeiptv.ui.mw_local_nfo import _LocalNfoMixin
    ep = {"name": "E01 · Pilot WEBRip", "title": "Pilot WEBRip", "episode_num": 1}
    _LocalNfoMixin._sp_episode_nfo(ep, nfo.Nfo(kind=nfo.EPISODE, title="Pilot", plot="Liz."))
    assert (ep["name"], ep["title"], ep["plot"]) == ("E01 · Pilot", "Pilot", "Liz.")
    _LocalNfoMixin._sp_episode_nfo(ep, None)                     # gone: the file's again
    assert (ep["name"], ep["title"]) == ("E01 · Pilot WEBRip", "Pilot WEBRip") and "plot" not in ep
