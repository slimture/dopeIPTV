"""Programme title searches on the Guide board, using only loaded schedules."""
from __future__ import annotations

from array import array

import pytest

from dopeiptv.core import guide_rows
from dopeiptv.core.guide_rows import TITLE_LIMIT, title_hits
from dopeiptv.providers.epg import XmltvGuide


def _guide(**channels):
    guide = XmltvGuide(None)
    for key, programmes in channels.items():
        guide._by_id[key] = (array("q", (p[0] for p in programmes)),
                             array("q", (p[1] for p in programmes)),
                             tuple(p[2] for p in programmes),
                             ("En Julberättelse",) * len(programmes))
    guide._loaded = True
    return guide


@pytest.mark.parametrize("query", [
    "En Julberättelse", "EN JULBERATTELSE", "En julbera\u0308ttelse",
    "  En:   Julberättelse! ", "jul", "ä", "en",
])
def test_current_svt_title_without_loading_or_searching_description(monkeypatch, query):
    title = "En – Julbera\u0308ttelse"
    guide = _guide(svt=[(100, 200, title), (200, 300, "Film")])
    rows = [{"name": "Heading"}, {"epg_channel_id": "svt", "name": "SVT 1"}]
    monkeypatch.setattr(guide, "ensure_loaded", lambda: pytest.fail("tried to load"))
    assert title_hits(guide, rows, query, 120, 300, 150, lambda: False) == [(1, 100, title)]


def test_on_air_first_then_upcoming_then_past_stable_in_channel_order():
    guide = _guide(a=[(0, 10, "X excluded"), (10, 20, "X earlier"), (20, 50, "X past"),
                      (50, 80, "X now"), (80, 90, "X next"), (90, 110, "X later"),
                      (110, 120, "X excluded")],
                   b=[(40, 60, "X live"), (60, 80, "X soon"), (80, 85, "X tie")])
    rows = [{"epg_channel_id": ch} for ch in ("a", "missing", "b")]
    assert title_hits(guide, rows, "x", 10, 110, 50, lambda: False) == [
        (0, 50, "X now"), (2, 40, "X live"), (2, 60, "X soon"), (0, 80, "X next"),
        (2, 80, "X tie"), (0, 90, "X later"), (0, 20, "X past"), (0, 10, "X earlier")]


def test_channel_shift_matches_board_and_the_end_of_the_week_is_searchable():
    week = 7 * 86400
    guide = _guide(a=[(100, 200, "X"), (week - 20, week + 40, "X")])
    rows = [{"epg_channel_id": "a", "tvg_shift": shift} for shift in (0, 3600)]
    assert title_hits(guide, rows, "x", 3700, week, 3700, lambda: False) == [
        (1, 3700, "X"), (0, week - 20, "X")]


def test_bounded_repeats_keep_late_channel_live_hit(monkeypatch):
    guide = _guide(a=[(100, 200, "X")], b=[(0, 100, "X")])
    rows = [{"epg_channel_id": "a"}] * (TITLE_LIMIT * 3) + [{"epg_channel_id": "b"}]
    folded = []
    fold = guide_rows.fold

    def count(title):
        folded.append(title)
        return fold(title)

    monkeypatch.setattr(guide_rows, "fold", count)
    hits = title_hits(guide, rows, "x", 0, 200, 50, lambda: False)
    assert folded == ["X"]
    assert hits == [(len(rows) - 1, 0, "X")] + [(i, 100, "X") for i in range(TITLE_LIMIT - 1)]


def test_cancel_inside_one_schedule_discards_partial_results():
    guide = _guide(a=[(i, i + 1, "X") for i in range(5000)])
    checks = 0

    def cancelled():
        nonlocal checks
        checks += 1
        return checks >= 3

    assert title_hits(guide, [{"epg_channel_id": "a"}], "x", 0, 5000, 1, cancelled) == []
    assert checks == 3


def test_no_schedule_or_no_search_terms():
    rows = [{"epg_channel_id": "a"}]
    guide = _guide(a=[(100, 200, "X")])
    assert title_hits(guide, rows, " ?! ", 0, 300, 100, lambda: False) == []
    guide._loaded = False
    for empty in (guide, None, object()):
        assert title_hits(empty, rows, "X", 0, 300, 100, lambda: False) == []
