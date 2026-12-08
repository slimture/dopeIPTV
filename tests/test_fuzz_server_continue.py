"""Fuzzing what Continue watching on the home server reads from outside
(tests/fuzz_util.py; services/server_continue.py): where a device says a
title is (``position_of``), a resume point as kept (``point``), what the
resume file holds - which a sync may have written - as Continue watching
lists it (``continue_items``), and a device's stored choice of profile
(core/server_devices.parse_one). Each gives values of its type and in
range - or the one error it documents - and never another exception, a
hang or a RecursionError."""
from __future__ import annotations

import json
import random

from dopeiptv.core import server_devices as sd
from dopeiptv.services import server_api as sa
from dopeiptv.services import server_continue as sc
from tests import fuzz_util as fz

FILMS = {"1": {"stream_id": 1, "name": "Dune"}, "2": {"stream_id": 2, "name": "Amélie"}}
SHOWS = {"10": {"series_id": 10, "name": "Show", "cover": "http://img.example/s.jpg"}}
ROWS = [{"_kind": "vod", "stream_id": 1, "name": "Dune", "_resume_pos": 600,
         "_resume_dur": 6000, "_ts": 1767225600},
        {"_kind": "episode", "id": "100", "title": "Show - S01E01 - Pilot", "season": 1,
         "episode_num": 1, "_series_ctx": {"series_id": 10, "name": "Show"},
         "_resume_pos": 1200.5, "_resume_dur": 2700, "_ts": "1767225601"}]
DEVICE = {"id": "d_" + "a" * 16, "name": "TV", "kind": "apple-tv", "scopes": ["watch"],
          "kids": False, "token_sha256": "b" * 64, "created": 1, "seen": "",
          "viewer": "me", "viewer_pin": "c" * 32}


def _check_point(got: object) -> None:
    if got is None:
        return
    assert isinstance(got, dict) and set(got) == {"position", "length", "at"}
    assert type(got["position"]) is int and 60 <= got["position"] <= sc.LENGTH_MAX
    assert type(got["length"]) is int and 0 <= got["length"] <= sc.LENGTH_MAX
    assert got["at"] is None or (type(got["at"]) is int and 0 < got["at"] <= 10 ** 11)


def test_fuzz_where_a_device_says_a_title_is():
    def target(data: object) -> object:
        try:
            pos, length = sc.position_of(data)
        except sa.ApiError as e:
            assert e.status == 422
            return None
        assert 0 <= pos <= length <= sc.LENGTH_MAX and length > 0
        return pos

    def make(rng: random.Random) -> object:
        return fz.mutate_json(rng, {"position": 600.5, "length": 6000})
    fz.fuzz("server-continue-position", target, make,
            seeds=[{"position": 1, "length": 2}, {}, {"position": 1e309, "length": 2}])


def test_fuzz_a_resume_point_as_kept():
    def target(data: object) -> object:
        row = data if isinstance(data, dict) else {}
        got = sc.point(row.get("pos"), row.get("dur"), row.get("ts"))
        _check_point(got)
        return got

    def make(rng: random.Random) -> object:
        return fz.mutate_json(rng, {"pos": 600, "dur": 6000, "ts": 1767225600})
    fz.fuzz("server-continue-point", target, make, seeds=[{}, {"pos": "61", "dur": "1e3"}])


def test_fuzz_continue_watching_as_kept():
    def target(data: object) -> object:
        rows = data if isinstance(data, list) else [data]
        got = sc.continue_items("p1", rows, FILMS, SHOWS)
        assert len(got) <= sc.CONTINUE_MAX
        for entry in got:
            assert entry["kind"] in ("film", "episode")
            if entry["kind"] == "film":
                assert entry["film"] in FILMS
            else:
                assert entry["series"] in SHOWS and sc._ID.fullmatch(entry["episode"])
                assert entry["season"] is None or type(entry["season"]) is int
                t = entry["episode_title"]
                assert t is None or (isinstance(t, str) and len(t) <= 300)
            _check_point(entry["resume"])
            assert entry["resume"] is not None
        json.dumps(got)
        return got

    def make(rng: random.Random) -> object:
        return fz.mutate_json(rng, ROWS)
    fz.fuzz("server-continue-items", target, make, seeds=[ROWS, [], [None], {"_kind": "vod"}])


def test_fuzz_a_device_s_choice_as_stored():
    def target(data: object) -> object:
        got = sd.parse_one(data)
        if got is None:
            return None
        assert got.viewer == "" or (sc._PROFILE.fullmatch(got.viewer) and not got.kids)
        assert got.viewer_pin == "" or (got.viewer and len(got.viewer_pin) == 32)
        json.dumps(got.stored())
        json.dumps(got.public())
        return got.viewer

    def make(rng: random.Random) -> object:
        return fz.mutate_json(rng, DEVICE)
    fz.fuzz("server-continue-device", target, make, seeds=[DEVICE, {}, {**DEVICE, "kids": True}])
