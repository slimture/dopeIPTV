"""Fuzzing what films and series through the home server read from a
provider (tests/fuzz_util.py; services/server_vod.py): a film's or a series'
list row (``item``), a film's vod_info (``film_answer``), a series'
series_info with its seasons and episodes (``series_answer``,
``find_episode``) and the words in them (``text``). Each gives values of
their type and in range - plain words no longer than their most, the
server's own picture addresses alone, never a provider's - and never
another exception, a hang or a RecursionError."""
from __future__ import annotations

import json
import random
import unicodedata

from dopeiptv.services import server_vod as sv
from tests import fuzz_util as fz

ROW = {"stream_id": 1, "series_id": 10, "name": "Dune (2021)", "category_id": "7",
       "added": "1767225600", "last_modified": "1767000000", "rating": "7.9",
       "rating_5based": 4, "container_extension": "mkv",
       "stream_icon": "http://img.example/dune.jpg", "cover": "http://img.example/show.jpg",
       "backdrop_path": ["http://img.example/b.jpg"], "genre": "Drama", "cast": "A, B"}
INFO = {"info": {"plot": "<b>Sand</b> &amp; spice", "genre": "Sci-fi", "director": "D. V.",
                 "cast": "T. C.", "duration_secs": 9300, "duration": "02:35:00",
                 "movie_image": "http://img.example/i.jpg",
                 "backdrop_path": ["http://img.example/back.jpg"], "releasedate": "2021-09-15"},
        "episodes": {"1": [{"id": "100", "episode_num": 1, "title": "Show - S01E01 - Pilot",
                            "season": 1, "container_extension": "mp4",
                            "info": {"duration_secs": 2700, "plot": "First",
                                     "movie_image": "http://img.example/e1.jpg"}},
                           {"id": 101, "episode_num": "2", "title": "Second", "info": {}}],
                     "0": [{"id": "190", "episode_num": 1, "title": "Special"}]}}
OWN = "/api/v1/posters/"


def _plain(text: object, most: int) -> bool:
    return isinstance(text, str) and len(text) <= most and text == text.strip() \
        and "  " not in text and all(
            unicodedata.category(c)[0] not in "CZ" or c == " " for c in text)


def _ours(value: object) -> bool:
    return value is None or (isinstance(value, str) and value.startswith(OWN)
                             and "://" not in value)


def _check_item(out: dict) -> None:
    assert _plain(out["name"], sv.NAME_MAX)
    assert out["year"] is None or (isinstance(out["year"], str) and len(out["year"]) == 4)
    assert out["category"] is None or isinstance(out["category"], str)
    assert _ours(out["poster"])
    assert out["rating"] is None or (isinstance(out["rating"], float) and 0 < out["rating"] <= 10)
    assert out["added"] is None or (type(out["added"]) is int and 0 < out["added"] <= 10 ** 11)
    json.dumps(out)


def _row(data: object) -> dict:
    return data if isinstance(data, dict) else {}


def test_fuzz_a_list_row():
    def target(data: object) -> object:
        row = _row(data)
        for kind in (sv.FILM, sv.SERIES):
            _check_item(sv.item("p1", kind, "1", row))
        return None

    def make(rng: random.Random) -> object:
        return fz.mutate_json(rng, ROW)
    fz.fuzz("server-vod-row", target, make, seeds=[ROW, {}, {"name": None}])


def test_fuzz_a_film_s_details():
    def target(data: object) -> object:
        info = _row(data)
        details = info.get("info")
        out = sv.film_answer("p1", "1", ROW, details if isinstance(details, dict) else {})
        _check_item(out)
        assert out["plot"] is None or _plain(out["plot"], sv.TEXT_MAX)
        for k in ("genre", "director"):
            assert out[k] is None or _plain(out[k], sv.NAME_MAX)
        assert out["cast"] is None or _plain(out["cast"], sv.CAST_MAX)
        assert out["minutes"] is None or (type(out["minutes"]) is int and out["minutes"] > 0)
        assert _ours(out["backdrop"])
        return out

    def make(rng: random.Random) -> object:
        return fz.mutate_json(rng, INFO)
    fz.fuzz("server-vod-film", target, make, seeds=[INFO, {}, {"info": []}])


def test_fuzz_a_series_with_its_episodes():
    def target(data: object) -> object:
        info = _row(data)
        out = sv.series_answer("p1", "10", ROW, info)
        _check_item(out)
        assert len(out["seasons"]) <= sv.SEASONS_MAX
        told = 0
        for season in out["seasons"]:
            assert season["number"] is None or type(season["number"]) is int
            assert isinstance(season["specials"], bool) and season["episodes"]
            for ep in season["episodes"]:
                told += 1
                assert sv._ID.fullmatch(ep["episode"])
                assert ep["title"] is None or _plain(ep["title"], sv.NAME_MAX)
                assert ep["plot"] is None or _plain(ep["plot"], sv.TEXT_MAX)
                assert _ours(ep["still"])
                assert sv.find_episode(info, ep["episode"]) is not None
        assert told <= sv.EPISODES_MAX
        json.dumps(out)
        assert sv.find_episode(info, "nope/") is None
        return out

    def make(rng: random.Random) -> object:
        return fz.mutate_json(rng, INFO)
    fz.fuzz("server-vod-series", target, make,
            seeds=[INFO, {}, {"episodes": []}, {"episodes": {"1": 5}}])


def test_fuzz_a_provider_s_words():
    def target(data: bytes) -> object:
        got = sv.text(data.decode("utf-8", "replace"), 200)
        assert _plain(got, 200) or got == ""
        return got

    def make(rng: random.Random) -> bytes:
        return fz.mutate_bytes(rng, "<p>A&amp;B‮\x1b[31m   &#0; <script>x</script>".encode()
                               * 10)
    fz.fuzz("server-vod-text", target, make)
    fz.linear(lambda t: sv.text(t, 200), lambda n: "<" * n + "&" * n, 50_000)
