"""Kodi's NFO files beside a person's own videos (core/nfo.py) read as
somebody else's files (AGENTS.md rule 5), TMDB's poster asked by the id one
names (providers/metadata.py's ``poster_by_id`` / ``poster_by_imdb``: the
key and the id alone), and what the library's cache keeps of them read back
as from outside (ui/mw_local_nfo.py)."""
from __future__ import annotations

import json
import os

import pytest

from dopeiptv.core import local_art, nfo

MOVIE = b"""<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>
<movie>
  <title>The Matrix</title>
  <originaltitle>The Matrix (orig)</originaltitle>
  <year>1999</year>
  <plot>A hacker learns the truth.
He joins the fight.</plot>
  <outline>Short.</outline>
  <uniqueid type="imdb" default="true">tt0133093</uniqueid>
  <uniqueid type="tmdb">603</uniqueid>
  <thumb aspect="poster">https://image.tmdb.org/t/p/original/x.jpg</thumb>
  <fanart><thumb>http://127.0.0.1/fanart.jpg</thumb></fanart>
  <actor><name>Keanu Reeves</name><role>Neo</role></actor>
</movie>
"""
EPISODE = b"""<episodedetails>
  <title>Pilot</title>
  <showtitle>30 Rock</showtitle>
  <season>1</season>
  <episode>1</episode>
  <aired>2006-10-11</aired>
  <plot>Liz has a new boss.</plot>
  <uniqueid type="tmdb">322434</uniqueid>
</episodedetails>"""
SHOW = b"""<tvshow><title>30 Rock</title><premiered>2006-10-11</premiered>
<plot>A sketch show.</plot><id>79488</id><uniqueid type="tmdb">4608</uniqueid></tvshow>"""


# -- the fields --------------------------------------------------------------------

def test_a_films_nfo_gives_each_field():
    got = nfo.parse(MOVIE)
    assert got == nfo.Nfo(kind=nfo.MOVIE, title="The Matrix", original_title="The Matrix (orig)",
                          year=1999, plot="A hacker learns the truth.\nHe joins the fight.",
                          tmdb=603, imdb="tt0133093")
    # Nothing it names is taken to be fetched: no picture, no person.
    assert not any("http" in str(v) for v in vars(got).values())


def test_the_other_ways_a_film_names_its_year_plot_and_ids():
    got = nfo.parse(b"<movie><title>A</title><premiered>1984-06-08</premiered>"
                    b"<outline>The outline.</outline><tmdbid>78</tmdbid>"
                    b"<imdbid>tt0087332</imdbid></movie>")
    assert (got.year, got.plot, got.tmdb, got.imdb) == (1984, "The outline.", 78, "tt0087332")
    # Kodi's old <id> is an IMDb id; a film's digits there are no TMDB id.
    got = nfo.parse(b"<movie><title>A</title><id>tt0087332</id></movie>")
    assert (got.imdb, got.tmdb, got.tvdb) == ("tt0087332", None, None)
    assert nfo.parse(b"<movie><title>A</title><id>1234</id></movie>").tvdb is None
    # uniqueid wins over the others; the case of the names does not matter.
    got = nfo.parse(b"<MOVIE><Title>B</Title><tmdbid>1</tmdbid>"
                    b'<uniqueid type="TMDB">2</uniqueid></MOVIE>')
    assert (got.title, got.tmdb) == ("B", 2)


def test_an_episodes_nfo_and_a_shows():
    got = nfo.parse(EPISODE)
    assert (got.kind, got.title, got.show, got.season, got.episode, got.year) == \
        (nfo.EPISODE, "Pilot", "30 Rock", 1, 1, 2006)
    assert got.plot == "Liz has a new boss." and got.tmdb == 322434
    show = nfo.parse(SHOW)
    assert (show.kind, show.title, show.year, show.tvdb, show.tmdb) == \
        (nfo.SHOW, "30 Rock", 2006, 79488, 4608)
    # A season and an episode only an episode has.
    film = nfo.parse(b"<movie><title>A</title><season>2</season><episode>3</episode></movie>")
    assert film.season is None and film.episode is None
    # Kodi's multi-episode file: the first of them.
    two = nfo.parse(EPISODE + b"\n<episodedetails><title>Second</title></episodedetails>")
    assert two.title == "Pilot"


def test_kodis_url_nfo_by_a_strict_pattern_and_never_fetched(monkeypatch):
    from dopeiptv.core._lazy_requests import requests

    def no(*_a, **_k):
        raise AssertionError("an NFO's address was fetched")
    monkeypatch.setattr(requests, "get", no, raising=False)
    monkeypatch.setattr("urllib.request.urlopen", no)
    got = nfo.parse(b"https://www.themoviedb.org/movie/603-the-matrix\n", nfo.MOVIE)
    assert (got.kind, got.tmdb, got.imdb) == (nfo.MOVIE, 603, "")
    got = nfo.parse(b"\xef\xbb\xbfhttps://www.themoviedb.org/tv/1399\r\n", nfo.MOVIE)
    assert (got.kind, got.tmdb) == (nfo.SHOW, 1399)
    got = nfo.parse(b"http://m.imdb.com/title/tt0133093/?ref_=fn_al_tt_1", nfo.MOVIE)
    assert (got.kind, got.imdb, got.tmdb) == (nfo.MOVIE, "tt0133093", None)
    # The address after an XML one: its id where the XML named none.
    got = nfo.parse(b"<movie><title>Alien</title></movie>\nhttps://www.imdb.com/title/tt0078748/")
    assert (got.title, got.imdb) == ("Alien", "tt0078748")
    for bad in (b"https://evil.example/www.themoviedb.org/movie/603",
                b"https://www.themoviedb.org.evil.example/movie/603",
                b"see https://www.imdb.com/title/tt0133093/",
                b"https://www.imdb.com/title/tt123/",
                b"https://www.imdb.com/title/tt\xd9\xa1\xd9\xa2\xd9\xa3\xd9\xa4\xd9\xa5\xd9\xa6\xd9\xa7/",
                b"https://www.themoviedb.org/movie/0",
                b"https://www.themoviedb.org/person/603",
                b"ftp://www.themoviedb.org/movie/603"):
        assert nfo.parse(bad, nfo.MOVIE) is None, bad


def test_numbers_and_ids_out_of_range_or_odd_are_none():
    def one(xml: bytes) -> nfo.Nfo | None:
        return nfo.parse(b"<episodedetails><title>T</title>" + xml + b"</episodedetails>")
    assert one(b"<year>3000</year>").year is None
    assert one(b"<year>1e3</year>").year is None
    assert one(b"<year>\xc2\xb2</year>").year is None              # "²"
    assert one("<year>١٩٩٩</year>".encode()).year == 1999           # any script's digits
    assert one(b"<season>100000</season>").season is None
    assert one(b"<season>-1</season>").season is None
    assert one(b"<episode>9" + b"9" * 4000 + b"</episode>").episode is None
    assert one(b"<aired>soon</aired>").year is None
    assert one(b'<uniqueid type="tmdb">603abc</uniqueid>').tmdb is None
    assert one(b'<uniqueid type="tmdb">12345678901</uniqueid>').tmdb is None
    assert one("<uniqueid type=\"tmdb\">٦٠٣</uniqueid>".encode()).tmdb is None
    assert one(b'<uniqueid type="imdb">tt012345</uniqueid>').imdb == ""
    assert one(b'<uniqueid type="imdb">tt01234567890</uniqueid>').imdb == ""
    assert one(b'<uniqueid type="imdb"> tt0123456 </uniqueid>').imdb == "tt0123456"
    assert nfo.tmdb_id(True) is None and nfo.tmdb_id(-3) is None and nfo.tmdb_id(0) is None


def test_its_words_are_plain_one_line_and_cut():
    got = nfo.parse(b"<movie><title>  The &lt;b&gt;Big&lt;/b&gt;\n\xc2\x85\xe2\x80\xa8 Sleep\xe2\x80\xae  </title>"
                    b"<plot>" + b"word " * 2000 + b"</plot></movie>")
    assert got.title.startswith("The Big") and got.title.endswith("Sleep\u202e")
    assert not any(c in got.title for c in "<\n\x85\u2028")
    # A control character XML does not allow: no document, the guess stands.
    assert nfo.parse(b"<movie><title>A\x1bB</title></movie>") is None
    assert len(got.plot) <= nfo.PLOT_MAX
    long = nfo.parse(b"<movie><title>" + b"A" * 5000 + b"</title></movie>")
    assert len(long.title) == nfo.TITLE_MAX
    # A tag of HTML's inside the plot in place: its words kept.
    assert nfo.parse(b"<movie><plot>One <b>two</b> three</plot></movie>").plot == "One two three"
    assert nfo.clean_line(5) == "" and nfo.clean_plot(None) == ""


def test_a_film_and_an_episodes_words_from_it():
    assert nfo.film_name(nfo.parse(MOVIE)) == ("The Matrix (1999)", "The Matrix", "1999")
    assert nfo.film_name(nfo.Nfo(kind=nfo.MOVIE, tmdb=1)) == ("", "", "")
    ep = nfo.parse(EPISODE)
    assert nfo.episode_name(ep, "Rock", 3, 4) == "30 Rock · S1 E1 · Pilot"
    assert nfo.episode_name(nfo.Nfo(kind=nfo.EPISODE, title="X"), "Rock", 3, 4) == "Rock · S3 E4 · X"


# -- what is refused ---------------------------------------------------------------

def test_a_dtd_of_its_own_an_entity_and_an_encoding_nobody_reads_are_refused():
    assert nfo.parse(b'<!DOCTYPE movie [<!ENTITY t "Matrix">]><movie><title>&t;</title></movie>') is None
    bomb = (b'<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol">'
            b'<!ENTITY lol2 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">]>'
            b"<movie><title>&lol2;</title></movie>")
    assert nfo.parse(bomb) is None
    assert nfo.parse(b"<movie><title>&undeclared;</title></movie>") is None
    assert nfo.parse(b'<?xml version="1.0" encoding="rot13"?><movie><title>A</title></movie>') is None
    utf16 = '<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE m [<!ENTITY a "b">]><movie/>'
    assert nfo.parse(utf16.encode("utf-16")) is None
    # A DOCTYPE that only names Kodi's DTD has no subset: read, nothing fetched.
    assert nfo.parse(b'<!DOCTYPE movie SYSTEM "http://x/movie.dtd"><movie><title>A</title></movie>').title == "A"
    # Written in UTF-16 with its BOM, a document that is fine.
    assert nfo.parse("<movie><title>Åsa</title></movie>".encode("utf-16")).title == "Åsa"


def test_no_nfo_nesting_and_size_past_what_is_read_are_none():
    assert nfo.parse(b"<html><title>A</title></html>") is None
    assert nfo.parse(b"<movie></movie>") is None                    # says nothing
    assert nfo.parse(b"<movie><title>A</title>") is None            # cut short
    deep = b"<movie>" + b"<a>" * (nfo.MAX_DEPTH + 2) + b"</a>" * (nfo.MAX_DEPTH + 2) + b"</movie>"
    assert nfo.parse(deep) is None
    wide = b"<movie><title>A</title>" + b"<x/>" * (nfo.MAX_ELEMENTS + 1) + b"</movie>"
    assert nfo.parse(wide) is None
    big = b"<movie><title>A</title><plot>" + b"x" * nfo.NFO_MAX + b"</plot></movie>"
    assert nfo.parse(big) is None
    assert nfo.parse(b"") is None and nfo.parse(None) is None


def test_the_file_a_plain_one_never_through_a_link_nor_too_large(tmp_path):
    good = tmp_path / "Matrix (1999).nfo"
    good.write_bytes(MOVIE)
    assert nfo.load(str(good), nfo.MOVIE).tmdb == 603
    link = tmp_path / "Linked (1999).nfo"
    link.symlink_to(good)
    assert nfo.read(str(link)) is None and nfo.load(str(link)) is None
    big = tmp_path / "Big.nfo"
    big.write_bytes(b"<movie><title>A</title>" + b" " * nfo.NFO_MAX + b"</movie>")
    assert nfo.read(str(big)) is None and nfo.load(str(big)) is None
    assert nfo.load(str(tmp_path / "missing.nfo")) is None
    assert nfo.load(str(tmp_path)) is None                          # a folder
    if hasattr(os, "mkfifo"):
        pipe = tmp_path / "Pipe.nfo"
        os.mkfifo(pipe)
        assert nfo.load(str(pipe)) is None                         # never waited on
    assert nfo.load("bad\x00path.nfo") is None


def test_which_nfo_a_video_has_by_its_folders_names():
    exts = (".mkv", ".mp4")
    here = local_art.Names(["Heat (1995).mkv", "Heat (1995)-trailer.mkv", "MOVIE.NFO",
                            "poster.jpg"])
    assert here.nfo_for("Heat (1995).mkv", False, exts) == "MOVIE.NFO"
    assert here.nfo_for("Heat (1995)-trailer.mkv", False, exts) is None   # an extra's none
    assert here.nfo_for("Heat (1995).mkv", True, exts) is None            # nor an episode's
    two = local_art.Names(["A.mkv", "B.mkv", "B.nfo", "movie.nfo"])
    assert two.nfo_for("A.mkv", False, exts) is None                      # not alone
    assert two.nfo_for("B.mkv", False, exts) == "B.nfo"
    assert local_art.Names(["tvshow.NFO"]).show_nfo() == "tvshow.NFO"
    assert local_art.Names(["x.nfo"]).show_nfo() is None


# -- kept between runs -------------------------------------------------------------

def test_the_cache_reads_back_only_what_an_nfo_could_say():
    kept = nfo.dumps([("/f/A (1999)/movie.nfo", nfo.parse(MOVIE)),
                      ("/tv/S/S01E01.nfo", nfo.parse(EPISODE)), ("/f/B/B.nfo", None)])
    got = nfo.parse_cache(kept)
    assert got["/f/A (1999)/movie.nfo"] == nfo.parse(MOVIE)
    assert got["/tv/S/S01E01.nfo"] == nfo.parse(EPISODE) and got["/f/B/B.nfo"] is None
    hostile = {"v": nfo.CACHE_VERSION, "nfo": [
        ["/a/x.nfo", {"k": "movie", "t": "<b>Bold</b>\nTwo", "y": "1999", "tm": -1,
                      "im": "tt1", "se": 3, "p": "x" * 99999}],
        ["/a/y.nfo", {"k": "episode", "se": 10 ** 9, "ep": True, "t": "Ep", "tm": 1.5}],
        ["/a/z.nfo", {"k": "nope", "y": 1999, "tv": "123"}],
        ["/a/notes.txt", {"k": "movie", "t": "A"}],
        ["/a/w.nfo", {"t": 5}], ["/a/v.nfo", "string"], "row", ["/a/u.nfo"],
        ["x\x00.nfo", {"t": "A"}]]}
    got = nfo.parse_cache(json.dumps(hostile))
    assert set(got) == {"/a/x.nfo", "/a/y.nfo", "/a/z.nfo"}
    x = got["/a/x.nfo"]
    assert (x.title, x.year, x.tmdb, x.imdb, x.season) == ("Bold Two", None, None, "", None)
    assert len(x.plot) == nfo.PLOT_MAX
    y = got["/a/y.nfo"]
    assert (y.season, y.episode, y.tmdb, y.title) == (None, None, None, "Ep")
    z = got["/a/z.nfo"]
    assert (z.kind, z.year, z.tvdb) == ("", 1999, None)
    for bad in ("", "[]", "{", '{"v": 99, "nfo": []}', '{"v": 1, "nfo": {}}',
                "[" * 5000 + "]" * 5000, b"\xff\xfe", b"x" * (nfo.CACHE_FILE_MAX + 1)):
        assert nfo.parse_cache(bad) == {}


def test_the_cache_in_memory(monkeypatch):
    cache = nfo.Cache()
    a = nfo.parse(MOVIE)
    assert cache.due("/f/a.nfo", 0.0) and not cache.knows("/f/a.nfo")
    assert cache.put("/f/a.nfo", a, 10.0) and cache.knows("/f/a.nfo")
    stamp = cache.stamp("/f/a.nfo")
    assert stamp and not cache.put("/f/a.nfo", a, 11.0) and cache.stamp("/f/a.nfo") == stamp
    assert not cache.due("/f/a.nfo", 12.0) and cache.due("/f/a.nfo", 11.0 + nfo.FRESH_S)
    assert cache.put("/f/a.nfo", None, 13.0) and cache.stamp("/f/a.nfo") != stamp
    cache.checked("/g/unreadable.nfo", 14.0)
    assert not cache.due("/g/unreadable.nfo", 15.0) and not cache.knows("/g/unreadable.nfo")
    cache.recheck_under("/f")
    assert cache.due("/f/a.nfo", 16.0)
    assert not cache.put("/f/notes.txt", a, 1.0)                   # no NFO's path
    monkeypatch.setattr(nfo, "CACHE_MAX", 3)
    for i in range(5):
        cache.put(f"/m/{i}.nfo", a, 20.0)
    assert len(cache) == 3 and not cache.knows("/m/0.nfo") and cache.stamp("/m/0.nfo") == 0
    again = nfo.Cache()
    again.load(nfo.dumps(cache.snapshot()))
    assert [k for k, _v in again.snapshot()] == [k for k, _v in cache.snapshot()]


# -- TMDB by the id ----------------------------------------------------------------

class _Answer:
    def __init__(self, data, status=200):
        self._data, self.status_code = data, status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)

    def json(self):
        return self._data


def _tmdb(monkeypatch, answers):
    from dopeiptv.providers import metadata
    asked = []

    def get(url, params=None, timeout=None, **_k):
        asked.append((url, dict(params or {})))
        return answers(url)
    monkeypatch.setattr(metadata.requests, "get", get, raising=False)
    return metadata.TmdbClient("KEY"), asked


def test_a_poster_by_the_tmdb_id_sends_the_key_and_the_id_alone(monkeypatch):
    tm, asked = _tmdb(monkeypatch, lambda url: _Answer({"poster_path": "/p.jpg", "title": "x"}))
    assert tm.poster_by_id(603, "vod") == tm.IMG_BASE + "/p.jpg"
    assert tm.poster_by_id(4608, "tv") == tm.IMG_BASE + "/p.jpg"
    assert asked == [(tm.BASE + "/movie/603", {"api_key": "KEY"}),
                     (tm.BASE + "/tv/4608", {"api_key": "KEY"})]
    assert tm.poster_by_id("603/../../account", "vod") == "" and len(asked) == 2
    assert tm.poster_by_id(-1, "vod") == "" and tm.poster_by_id(True, "vod") == ""
    tm, _ = _tmdb(monkeypatch, lambda url: _Answer({}, 404))
    assert tm.poster_by_id(1, "vod") == ""
    for path in ("http://evil/p.jpg", "/p.jpg?x=1", "/a b.jpg", "", None, 5):
        tm, _ = _tmdb(monkeypatch, lambda url, p=path: _Answer({"poster_path": p}))
        assert tm.poster_by_id(1, "vod") == "", path
    tm, _ = _tmdb(monkeypatch, lambda url: _Answer(["not", "a", "record"]))
    assert tm.poster_by_id(1, "vod") == ""
    tm, _ = _tmdb(monkeypatch, lambda url: _Answer({}, 500))
    with pytest.raises(RuntimeError):
        tm.poster_by_id(1, "vod")                                  # an error is no miss


def test_a_poster_by_the_imdb_id_through_find_sends_nothing_else(monkeypatch):
    found = {"movie_results": [{"poster_path": None}, {"poster_path": "/m.jpg"}],
             "tv_results": [{"poster_path": "/t.jpg"}]}
    tm, asked = _tmdb(monkeypatch, lambda url: _Answer(found))
    assert tm.poster_by_imdb("tt0133093", "vod") == tm.IMG_BASE + "/m.jpg"
    assert tm.poster_by_imdb("tt0133093", "tv") == tm.IMG_BASE + "/t.jpg"
    assert asked[0] == (tm.BASE + "/find/tt0133093",
                        {"api_key": "KEY", "external_source": "imdb_id"})
    assert tm.poster_by_imdb("tt1", "vod") == "" and tm.poster_by_imdb("x&y=1", "vod") == ""
    assert len(asked) == 2
    tm, _ = _tmdb(monkeypatch, lambda url: _Answer({"movie_results": "x", "tv_results": [5]}))
    assert tm.poster_by_imdb("tt0133093", "vod") == ""
