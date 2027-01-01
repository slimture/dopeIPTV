"""Fuzzing the NFO files beside a person's own videos (core/nfo.py,
tests/fuzz_util.py): Kodi's XML NFO of a film, a show or an episode, its URL
NFO, and the cache of what they said read back. Each is somebody else's
file - a NAS a media manager writes to, a folder copied from anywhere - so
the reader gives None or an ``Nfo`` whose every field is of its type, plain
and in range: never an exception, a hang, a RecursionError, nor time that
grows faster than the file."""
from __future__ import annotations

import json
import random

from dopeiptv.core import nfo
from tests import fuzz_util as fz

MOVIE = """<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>
<movie>
  <title>Alien</title>
  <originaltitle>Alien</originaltitle>
  <year>1979</year>
  <premiered>1979-05-25</premiered>
  <plot>In deep space, the crew of the commercial starship Nostromo is awakened.</plot>
  <outline>A crew is awakened.</outline>
  <uniqueid type="imdb" default="true">tt0078748</uniqueid>
  <uniqueid type="tmdb">348</uniqueid>
  <tmdbid>348</tmdbid>
  <imdbid>tt0078748</imdbid>
  <id>tt0078748</id>
  <thumb aspect="poster">https://image.tmdb.org/t/p/original/poster.jpg</thumb>
  <fanart><thumb>https://image.tmdb.org/t/p/original/fanart.jpg</thumb></fanart>
  <actor><name>Sigourney Weaver</name><role>Ripley</role></actor>
  <genre>Horror / Science Fiction</genre><director>Ridley Scott</director><runtime>117</runtime>
  <ratings><rating name="imdb" max="10" default="true"><value>8.5</value></rating></ratings>
  <fileinfo><streamdetails><video><durationinseconds>7020</durationinseconds></video></streamdetails></fileinfo>
</movie>
https://www.themoviedb.org/movie/348-alien
"""
SHOW = """<tvshow>
  <title>30 Rock</title>
  <year>2006</year>
  <plot>Liz Lemon, head writer of a sketch comedy show.</plot>
  <uniqueid type="tvdb">79488</uniqueid>
  <uniqueid type="tmdb">4608</uniqueid>
  <id>79488</id>
  <episodeguide><url cache="79488.xml">https://api.thetvdb.com/x</url></episodeguide>
</tvshow>"""
EPISODE = """<episodedetails>
  <title>Pilot</title>
  <showtitle>30 Rock</showtitle>
  <season>1</season>
  <episode>1</episode>
  <aired>2006-10-11</aired>
  <plot>Liz has a new boss.</plot>
  <uniqueid type="tmdb">322434</uniqueid>
</episodedetails>"""
URLS = ("https://www.themoviedb.org/movie/603-the-matrix\n",
        "https://www.imdb.com/title/tt0133093/\n",
        "http://m.imdb.com/title/tt0133093/?ref_=x\nhttps://www.themoviedb.org/tv/1399\n")
VOCAB = ("movie", "tvshow", "episodedetails", "title", "originaltitle", "showtitle", "year",
         "premiered", "aired", "plot", "outline", "season", "episode", "uniqueid", "tmdbid",
         "imdbid", "id", "genre", "director", "runtime", "actor", "name", "ratings", "rating",
         "value", "max", "type", "tmdb", "imdb", "tvdb", "thumb", "fanart", "tt0133093", "603")


def _held(info: object) -> str | None:
    """Words for what is wrong with *info*, a reader's answer; None when it
    is what the module promises."""
    if info is None:
        return None
    if not isinstance(info, nfo.Nfo):
        return f"not an Nfo: {type(info)}"
    if info.kind not in ("", *nfo.KINDS):
        return f"kind {info.kind!r}"
    for name, most in (("title", nfo.TITLE_MAX), ("original_title", nfo.TITLE_MAX),
                       ("show", nfo.TITLE_MAX)):
        v = getattr(info, name)
        if not isinstance(v, str) or len(v) > most or any(c in v for c in "\n\r\t\x00  "):
            return f"{name} {v!r}"
        if v != v.strip() or any(0x7f <= ord(c) <= 0x9f or ord(c) < 0x20 for c in v):
            return f"{name} not one plain line: {v!r}"
    if not isinstance(info.plot, str) or len(info.plot) > nfo.PLOT_MAX or "\x00" in info.plot:
        return f"plot {info.plot!r}"[:300]
    for name, people in (("genre", nfo.GENRES_MAX), ("director", nfo.DIRECTORS_MAX),
                         ("cast", nfo.CAST_MAX)):
        v = getattr(info, name)
        if not isinstance(v, str) or len(v) > people * (nfo.NAME_MAX + 2) \
                or any(ord(c) < 0x20 or 0x7f <= ord(c) <= 0x9f for c in v):
            return f"{name} {v!r}"[:300]
    if info.rating is not None and not (type(info.rating) is float and 0 < info.rating <= 10):
        return f"rating {info.rating!r}"
    if info.minutes is not None and not (type(info.minutes) is int
                                         and 0 < info.minutes <= nfo.MINUTES_MAX):
        return f"minutes {info.minutes!r}"
    if info.year is not None and not (type(info.year) is int and nfo.YEAR_MIN <= info.year <= nfo.YEAR_MAX):
        return f"year {info.year!r}"
    for name, most in (("season", nfo.SEASON_MAX), ("episode", nfo.EPISODE_MAX)):
        v = getattr(info, name)
        if v is not None and not (type(v) is int and 0 <= v <= most):
            return f"{name} {v!r}"
    for name in ("tmdb", "tvdb"):
        v = getattr(info, name)
        if v is not None and not (type(v) is int and 0 < v < 10 ** 10):
            return f"{name} {v!r}"
    if info.imdb and not (info.imdb.startswith("tt") and info.imdb[2:].isascii()
                          and info.imdb[2:].isdigit() and 7 <= len(info.imdb) - 2 <= 10):
        return f"imdb {info.imdb!r}"
    if info.kind != nfo.EPISODE and (info.season is not None or info.episode is not None or info.show):
        return "an episode's fields on another kind"
    if not info.says_anything():
        return "an Nfo that says nothing"
    if nfo.from_dict(json.loads(json.dumps(nfo.to_dict(info)))) != info:
        return "not read back as it was kept"
    return None


def _make(rng: random.Random) -> bytes:
    k = rng.random()
    if k < 0.7:
        return fz.mutate_xml(rng, rng.choice((MOVIE, SHOW, EPISODE)).encode(), VOCAB)
    if k < 0.85:
        return fz.mutate_text(rng, rng.choice(URLS)).encode("utf-8", "surrogatepass")
    if k < 0.95:
        return fz.mutate_bytes(rng, rng.choice((MOVIE, SHOW, EPISODE, *URLS)).encode())
    return fz.odd_encoding(rng, rng.choice((MOVIE, SHOW, EPISODE)))


def test_fuzz_nfo_files():
    def target(data: bytes) -> object:
        return nfo.parse(data, random.Random(len(data)).choice(("", *nfo.KINDS)))
    fz.fuzz("nfo", target, _make, check=lambda _d, out: _held(out),
            seeds=[MOVIE.encode(), SHOW.encode(), EPISODE.encode(), *(u.encode() for u in URLS)])


def test_fuzz_nfo_files_on_disk(tmp_path):
    path = str(tmp_path / "Alien (1979).nfo")

    def target(data: bytes) -> object:
        with open(path, "wb") as f:
            f.write(data)
        return nfo.load(path, nfo.MOVIE)
    fz.fuzz("nfo-file", target, _make, check=lambda _d, out: _held(out), seconds=fz.budget() / 2,
            min_runs=20)


def test_fuzz_nfo_cache():
    kept = nfo.dumps([("/films/Alien (1979)/movie.nfo", nfo.parse(MOVIE.encode())),
                      ("/tv/30 Rock/tvshow.nfo", nfo.parse(SHOW.encode())),
                      ("/tv/30 Rock/Season 1/30 Rock S01E01.nfo", nfo.parse(EPISODE.encode())),
                      ("/films/Bare/Bare.nfo", None)])
    base = json.loads(kept)

    def make(rng: random.Random) -> bytes:
        if rng.random() < 0.85:
            return fz.json_body(rng, base)
        return fz.mutate_bytes(rng, kept.encode())

    def target(data: bytes) -> object:
        got = nfo.parse_cache(data)
        assert isinstance(got, dict) and len(got) <= nfo.CACHE_MAX
        for k, info in got.items():
            assert isinstance(k, str) and k.lower().endswith(".nfo") and "\x00" not in k
            assert info is None or _held(info) is None, (k, info, _held(info))
        cache = nfo.Cache()
        cache.load(data)
        assert len(cache) == len(got)
        return got
    fz.fuzz("nfo-cache", target, make, seeds=[kept.encode()])


def test_an_nfo_takes_time_in_proportion_to_its_size():
    def plot(n: int) -> bytes:
        return (f"<movie><title>A</title><plot>{'&amp;<b>x</b>' * n}</plot>"
                f"{'<actor><name>N</name></actor>' * n}</movie>").encode()
    fz.linear(lambda d: nfo.parse(d), plot, 600)

    def deep(n: int) -> bytes:
        return b"<movie>" + b"<a>" * n + b"</a>" * n + b"</movie>"
    fz.linear(lambda d: nfo.parse(d), deep, 2000)

    def lines(n: int) -> bytes:
        return ("x\n" * n + "https://www.imdb.com/title/tt0133093/\n").encode()
    fz.linear(lambda d: nfo.parse(d), lines, 2000)
