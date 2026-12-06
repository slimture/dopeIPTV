"""Fuzzing what the player reads from outside besides the stream
(tests/fuzz_util.py): a media server's marks of a title's intro, recap and
credits - Jellyfin's chapters, Plex's markers - and a file's chapters by
their titles. Each holds to what it says it raises: nothing."""
from __future__ import annotations

import math
import random

from dopeiptv.core import chapters, skip_marks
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
