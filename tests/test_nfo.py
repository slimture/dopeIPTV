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
    got = nfo.parse(b"\xef\xbb\xbfhttps://www.themoviedb.org/tv/1399\r\n", nfo.SHOW)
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
    assert got.title == "The Big Sleep"
    assert not any(c in got.title for c in "<\n\x85\u2028\u202e")
    # A control character XML does not allow: no document, the guess stands.
    assert nfo.parse(b"<movie><title>A\x1bB</title></movie>") is None
    assert len(got.plot) <= nfo.PLOT_MAX
    long = nfo.parse(b"<movie><title>" + b"A" * 5000 + b"</title></movie>")
    assert len(long.title) == nfo.TITLE_MAX
    # A tag of HTML's inside the plot in place: its words kept.
    assert nfo.parse(b"<movie><plot>One <b>two</b> three</plot></movie>").plot == "One two three"
    assert nfo.clean_line(5) == "" and nfo.clean_plot(None) == ""


def test_an_episodes_words_from_it():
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


# -- what the review asked for ------------------------------------------------------

def test_a_tmdb_address_keeps_its_kind_and_one_that_does_not_fit_the_file_is_dropped():
    tv, film = b"https://www.themoviedb.org/tv/1399", b"https://www.themoviedb.org/movie/603"
    assert nfo.parse(tv, nfo.MOVIE) is None                     # a film's file, a show's id
    assert nfo.parse(film, nfo.SHOW) is None                    # tvshow.nfo, a film's id
    assert nfo.parse(film, nfo.EPISODE) is None
    got = nfo.parse(tv)                                         # a file that says nothing
    assert (got.kind, got.tmdb) == (nfo.SHOW, 1399)
    # The IMDb id beside it stays: it names no kind.
    got = nfo.parse(tv + b"\nhttps://www.imdb.com/title/tt0944947/", nfo.MOVIE)
    assert (got.kind, got.tmdb, got.imdb) == (nfo.MOVIE, None, "tt0944947")
    # After an XML NFO: a film's document and a show's address, an episode's
    # document and its show's address - the id not taken.
    got = nfo.parse(b"<movie><title>Alien</title></movie>\n" + tv)
    assert (got.title, got.tmdb) == ("Alien", None)
    got = nfo.parse(b"<episodedetails><title>Pilot</title></episodedetails>\n" + tv)
    assert (got.kind, got.tmdb) == (nfo.EPISODE, None)
    got = nfo.parse(b"<tvshow><title>GoT</title></tvshow>\n" + tv)
    assert (got.kind, got.tmdb) == (nfo.SHOW, 1399)


@pytest.mark.parametrize("mark", ["‪", "‫", "‬", "‭", "‮", "⁦",
                                  "⁧", "⁨", "⁩", "‎", "‏", "؜"])
def test_the_marks_that_turn_text_around_are_dropped(mark):
    raw = f"<movie><title>A{mark}lien</title><plot>gpj.{mark}exe</plot></movie>"
    got = nfo.parse(raw.encode("utf-8"))
    assert got.title == "Alien" and got.plot == "gpj.exe"
    assert nfo.clean_line(f"x{mark}y") == "xy" and nfo.clean_plot(f"x{mark}y") == "xy"
    kept = nfo.from_dict({"k": "movie", "t": f"A{mark}lien", "p": f"a{mark}b"})
    assert (kept.title, kept.plot) == ("Alien", "ab")


def test_nesting_past_the_depth_is_no_nfo_even_with_a_title():
    deep = nfo.MAX_DEPTH
    doc = b"<movie><title>T</title>" + b"<a>" * deep + b"</a>" * deep + b"</movie>"
    assert nfo.parse(doc) is None
    ok = b"<movie><title>T</title>" + b"<a>" * (deep - 2) + b"</a>" * (deep - 2) + b"</movie>"
    assert nfo.parse(ok).title == "T"


def test_an_elements_text_is_kept_to_its_most_while_it_is_read(monkeypatch):
    seen = []
    real = nfo._fields

    def fields(kind, found, uniqueids):
        seen.extend(len(v) for v in found.values())
        return real(kind, found, uniqueids)
    monkeypatch.setattr(nfo, "_fields", fields)
    nfo.parse(b"<movie><title>" + b"A" * (3 * nfo.TEXT_KEPT) + b"</title>"
              b"<plot>" + b"word " * nfo.TEXT_KEPT + b"</plot></movie>")
    assert seen and max(seen) <= nfo.TEXT_KEPT


def test_only_the_roots_own_children_are_read():
    assert nfo.parse(b"<movie><set><title>The Saga</title></set></movie>") is None
    got = nfo.parse(b"<movie><set><title>The Saga</title><year>1970</year></set>"
                    b"<title>Alien</title></movie>")
    assert (got.title, got.year) == ("Alien", None)
    got = nfo.parse(b"<movie><actor><name>X</name><title>Ripley</title></actor>"
                    b"<year>1979</year></movie>")
    assert (got.title, got.year) == ("", 1979)


def test_an_address_is_a_whole_line_within_the_first_lines():
    url = b"https://www.themoviedb.org/movie/603"
    assert nfo.parse(b"see " + url, nfo.MOVIE) is None
    assert nfo.parse(url + b" here", nfo.MOVIE) is None
    assert nfo.parse(b"\n" * (nfo.LINES_MAX - 1) + url, nfo.MOVIE).tmdb == 603
    assert nfo.parse(b"\n" * nfo.LINES_MAX + url, nfo.MOVIE) is None


def test_a_season_and_an_episode_within_their_range():
    def ep(xml: bytes) -> nfo.Nfo:
        return nfo.parse(b"<episodedetails><title>T</title>" + xml + b"</episodedetails>")
    assert ep(b"<season>999</season><episode>9999</episode>").season == 999
    assert ep(b"<season>999</season><episode>9999</episode>").episode == 9999
    assert ep(b"<season>1000</season>").season is None
    assert ep(b"<episode>10000</episode>").episode is None
    assert ep(b"<season>-1</season>").season is None
    assert nfo.from_dict({"k": "episode", "t": "T", "se": 1000, "ep": 10000}).season is None
    assert nfo.from_dict({"k": "episode", "t": "T", "se": 1, "ep": 10000}).episode is None
    assert nfo.from_dict({"k": "episode", "t": "T", "se": 999, "ep": 9999}).episode == 9999


def test_an_aired_date_that_is_no_date_gives_no_year():
    def year(xml: bytes) -> int | None:
        return nfo.parse(b"<episodedetails><title>T</title>" + xml + b"</episodedetails>").year
    assert year(b"<aired>2001-13-45</aired>") is None
    assert year(b"<aired>2001-00-10</aired>") is None
    assert year(b"<aired>2001-02-00</aired>") is None
    assert year(b"<aired>2001-12-31</aired>") == 2001
    assert year(b"<premiered>1979-05-25</premiered>") == 1979


def test_the_cache_file_by_its_size_its_count_and_its_form_alone():
    row = ["/m/a.nfo", {"k": "movie", "t": "A"}]
    good = json.dumps({"v": nfo.CACHE_VERSION, "nfo": [row]})
    assert list(nfo.parse_cache(good)) == ["/m/a.nfo"]
    for v in (2, 0, True, 1.0, "1", None, [1]):
        assert nfo.parse_cache(json.dumps({"v": v, "nfo": [row]})) == {}, v
    big = good[:-2] + "]" + " " * nfo.CACHE_FILE_MAX + "}"
    assert nfo.parse_cache(big) == {} and nfo.parse_cache(big.encode()) == {}
    # Fewer characters than the most, more bytes: the file's bytes decide.
    wide = good[:-1] + ',"pad":"' + "\u00e9" * (nfo.CACHE_FILE_MAX // 2 + 8) + '"}'
    assert len(wide) <= nfo.CACHE_FILE_MAX < len(wide.encode("utf-8"))
    assert list(nfo.parse_cache(wide)) == ["/m/a.nfo"]
    assert nfo.parse_cache(wide.encode("utf-8")) == {}
    many = [[f"/m/{i}.nfo", {"k": "movie", "t": f"T{i}"}] for i in range(nfo.CACHE_MAX + 5)]
    got = nfo.parse_cache(json.dumps({"v": nfo.CACHE_VERSION, "nfo": many}))
    assert len(got) == nfo.CACHE_MAX and "/m/4.nfo" not in got and "/m/5.nfo" in got


def test_a_whole_cache_of_films_with_long_plots_fits_its_file():
    """The plot kept short enough that the file holds every entry it may: a
    longer one had the newest alone written, and 16 MB read at each start."""
    info = nfo.Nfo(kind=nfo.MOVIE, title="A film of an ordinary title length",
                   year=2001, plot="p" * nfo.PLOT_MAX)
    entries = [(f"/home/someone/Videos/Films/A film {i:05d}/film.nfo", info)
               for i in range(nfo.CACHE_MAX)]
    assert len(nfo.parse_cache(nfo.dumps(entries))) == nfo.CACHE_MAX


def test_a_path_that_is_not_utf8_is_written_so_it_reads_back():
    odd = "/m/Am\udce9lie (2001)/Am\udce9lie.nfo"
    text = nfo.dumps([(odd, nfo.Nfo(kind=nfo.MOVIE, title="Amelie")), ("/m/b.nfo", None)])
    text.encode("utf-8")                                        # writable as it is
    back = nfo.parse_cache(text.encode("utf-8"))
    assert back[odd].title == "Amelie" and back["/m/b.nfo"] is None
    cache = nfo.Cache()
    cache.put(odd, nfo.Nfo(kind=nfo.MOVIE, title="Amelie"), 1.0)
    again = nfo.Cache()
    again.load(nfo.dumps(cache.snapshot()))
    assert again.knows(odd) and again.get(odd).title == "Amelie"


def test_the_files_looked_at_are_remembered_to_a_bound(monkeypatch):
    monkeypatch.setattr(nfo, "CHECKED_MAX", 50)
    cache = nfo.Cache()
    for i in range(200):
        cache.checked(f"/m/{i}.nfo", float(i))
    assert len(cache._checked) == 50
    assert not cache.due("/m/199.nfo", 199.5) and cache.due("/m/0.nfo", 199.5)
    cache.checked("/m/x.mkv", 1.0)                              # no NFO's path: nothing
    assert "/m/x.mkv" not in cache._checked


def test_one_that_cannot_be_read_is_not_asked_again_and_what_it_said_is_kept():
    cache = nfo.Cache()
    path = "/share/Alien.nfo"
    cache.put(path, nfo.Nfo(kind=nfo.MOVIE, title="Alien"), 0.0)
    later = nfo.FRESH_S + 1
    assert cache.due(path, later)
    cache.checked(path, later)
    assert not cache.due(path, later + 1) and cache.get(path).title == "Alien"


@pytest.mark.skipif(os.name == "nt", reason="links of POSIX")
def test_what_is_no_nfo_any_more_and_what_cannot_be_reached_are_told_apart(tmp_path):
    good = tmp_path / "a.nfo"
    good.write_bytes(b"<movie><title>A</title></movie>")
    assert nfo.look(str(good)) == (nfo.READ, good.read_bytes())
    link = tmp_path / "b.nfo"
    link.symlink_to(good)
    assert nfo.look(str(link)) == (nfo.NOTHING, None)          # a link put in its place
    big = tmp_path / "c.nfo"
    big.write_bytes(b"<movie><title>A</title>" + b" " * nfo.NFO_MAX + b"</movie>")
    assert nfo.look(str(big)) == (nfo.NOTHING, None)           # grown too large
    assert nfo.look(str(tmp_path / "gone.nfo")) == (nfo.NOTHING, None)
    assert nfo.look(str(tmp_path / "away" / "d.nfo")) == (nfo.AWAY, None)   # its folder gone
    fifo = tmp_path / "e.nfo"
    os.mkfifo(fifo)
    assert nfo.look(str(fifo)) == (nfo.NOTHING, None)          # never waited on


MORE = b"""<movie><title>Heat</title><genre>Crime / Drama</genre><genre>Crime</genre>
<director>Michael Mann</director><rating>1.0</rating>
<ratings><rating name="imdb" max="10"><value>8.3</value></rating>
<rating name="other" max="100" default="true"><value>79</value></rating></ratings>
<fileinfo><streamdetails><video><durationinseconds>10200</durationinseconds></video></streamdetails></fileinfo>
<actor><name>Al <b>Pacino</b></name><role>Hanna</role></actor><actor><name>Robert\nDe Niro</name></actor></movie>"""


def test_what_a_titles_page_shows():
    got = nfo.parse(MORE)
    assert (got.genre, got.director, got.cast) == (
        "Crime, Drama", "Michael Mann", "Al Pacino, Robert De Niro")
    assert (got.rating, got.minutes) == (7.9, 170)
    assert nfo.parse(b"<movie><title>A</title><runtime>136 min</runtime>"
                     b"<rating>7,4</rating></movie>").minutes == 136
    assert nfo.parse(b"<movie><title>A</title><rating>7,4</rating></movie>").rating == 7.4


def test_what_a_titles_page_shows_is_bounded():
    many = b"".join(b"<actor><name>N%d %s</name></actor>" % (i, b"x" * 300) for i in range(400))
    got = nfo.parse(b"<movie><title>A</title>" + many + b"<rating>1e9</rating><runtime>99999</runtime></movie>")
    assert got.cast.count(",") == nfo.CAST_MAX - 1
    assert all(len(n) <= nfo.NAME_MAX for n in got.cast.split(", "))
    assert got.rating is None and got.minutes is None


def test_a_rating_or_a_cast_is_no_reason_to_draw_a_row_again():
    plain = nfo.Nfo(kind=nfo.MOVIE, title="Heat")
    assert nfo.parse(MORE) == plain and nfo.from_dict(nfo.to_dict(nfo.parse(MORE))) == plain
