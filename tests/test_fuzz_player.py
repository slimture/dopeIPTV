"""Fuzzing what the player reads from outside besides the stream
(tests/fuzz_util.py): a media server's marks of a title's intro, recap and
credits - Jellyfin's chapters, Plex's markers - and a file's chapters by
their titles; the pictures along a timeline - Jellyfin's trickplay
description, Plex's BIF file; multiview's saved sets as a synced copy or a
backup brings them. Each holds to what it says it raises: nothing."""
from __future__ import annotations

import math
import random
import struct

from dopeiptv.core import chapters, mv_layout, skip_marks, trickplay
from tests import fuzz_util as fz

JELLY = [{"StartPositionTicks": 0, "Name": "Prologue"},
         {"StartPositionTicks": 300_000_000, "Name": "Intro"},
         {"StartPositionTicks": 950_000_000, "Name": "Part 1"},
         {"StartPositionTicks": 12_000_000_000, "Name": "End Credits"}]
PLEX = [{"type": "intro", "startTimeOffset": 12000, "endTimeOffset": 70500},
        {"type": "credits", "startTimeOffset": 1250000, "endTimeOffset": 1320000, "final": True}]
DURATIONS = (None, 0, -5, 1300.0, "1300", float("nan"), float("inf"), 10 ** 400, True, "x")


def _held(marks: list) -> None:
    assert len(marks) <= skip_marks.MARKS_MAX
    for m in marks:
        assert m.kind in skip_marks.KINDS
        assert math.isfinite(m.start) and math.isfinite(m.end) and 0 <= m.start < m.end
        assert skip_marks.LEAST_S <= m.end - m.start <= skip_marks.MOST_S


def test_fuzz_skip_marks():
    def make(rng: random.Random) -> tuple:
        which = rng.randrange(4)
        base = (JELLY, PLEX, skip_marks.rows([skip_marks.Mark("intro", 3.0, 60.0)]),
                [{"title": "Intro", "time": 1.0}, {"title": "x", "time": 40.0}])[which]
        return which, fz.json_value(rng, base), rng.choice(DURATIONS)

    def target(data: tuple) -> None:
        which, raw, duration = data
        if which == 0:
            got = skip_marks.from_jellyfin(raw, duration)
        elif which == 1:
            got = skip_marks.from_plex(raw, duration)
        elif which == 2:
            got = skip_marks.clean(raw, duration)
        else:
            got = skip_marks.from_chapters(chapters.parse(raw, duration), duration)
        _held(got)
        skip_marks.at(got, 30)
        skip_marks.merged(got, got)
        for title in (raw if isinstance(raw, list) else [raw])[:5]:
            skip_marks.kind_of(title.get("Name") if isinstance(title, dict) else title)
    fz.fuzz("skip_marks", target, make)


TRICK = {"b" * 32: {"320": {"Width": 320, "Height": 180, "TileWidth": 10, "TileHeight": 10,
                            "ThumbnailCount": 300, "Interval": 10000}}}


def _bif(frames: list[bytes]) -> bytes:
    head = trickplay.BIF_MAGIC + struct.pack("<III", 0, len(frames), 2000) + b"\0" * 44
    start = 64 + (len(frames) + 1) * 8
    table, body = b"", b""
    for i, f in enumerate(frames):
        table += struct.pack("<II", i, start + len(body))
        body += f
    return head + table + struct.pack("<II", 0xFFFFFFFF, start + len(body)) + body


def test_fuzz_timeline_pictures():
    seed_bif = _bif([b"\xff\xd8one", b"two", b"three!"])

    def make(rng: random.Random) -> tuple:
        if rng.random() < 0.5:
            return "bif", fz.mutate_bytes(rng, seed_bif)
        return "tiles", fz.json_value(rng, TRICK)

    def target(data: tuple) -> None:
        kind, raw = data
        if kind == "bif":
            entries = trickplay.parse_bif(raw)
            assert len(entries) <= trickplay.BIF_FRAMES
            for e in entries:
                assert 64 <= e.start < e.end <= len(raw) and e.end - e.start <= trickplay.BIF_FRAME_MAX
            trickplay.bif_frame(entries, 3.0)
            return
        spec = trickplay.spec_jellyfin(raw, "a" * 32)
        if spec is not None:
            assert trickplay.clean_spec(spec) == spec
            for secs in (0, 59.9, 1e6):
                t = trickplay.tile_of(spec, secs)
                assert t is not None and t.n >= 0 and 0 <= t.x < spec["width"] * spec["cols"]
                assert 0 <= t.y < spec["height"] * spec["rows"]
    fz.fuzz("timeline_pictures", target, make)


SETS = [{"name": "Evening", "layout": "1+3",
         "cells": [{"source": "s1", "stream": "12", "name": "One"}, None,
                   {"source": "s2", "stream": 13, "name": "Two"}, None]}]


def test_fuzz_multiview_sets():
    def make(rng: random.Random) -> object:
        got = fz.json_value(rng, SETS)
        return fz.to_json(got) if rng.random() < 0.5 else got

    def target(raw: object) -> None:
        sets = mv_layout.parse_sets(raw)
        assert len(sets) <= mv_layout.SETS_MAX
        for st in sets:
            assert 0 < len(st["name"]) <= mv_layout.NAME_MAX
            assert len(st["cells"]) == mv_layout.count(st["layout"]) and any(st["cells"])
        assert mv_layout.parse_sets(mv_layout.dump_sets(sets)) == sets
    fz.fuzz("multiview_sets", target, make)
