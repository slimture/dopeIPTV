"""A guide that is old - or running out - is fetched again, an app left
open included; one that cannot be bettered is not fetched over and over."""
from __future__ import annotations

import time
from array import array

from dopeiptv.providers.epg import XmltvGuide


def _guide(ends_in: float, age: float | None, tmp_path) -> XmltvGuide:
    g = XmltvGuide(client=None, cache_path=str(tmp_path / "g.xml.gz"))
    now = time.time()
    g._by_id = {f"c{i}": (array("q", [int(now - 3600)]),
                          array("q", [int(now + ends_in + i)]), ("x",), ("",))
                for i in range(5)}
    g._note_coverage()
    if age is not None:
        g.cache_path.write_bytes(b"x")
        t = now - age
        import os
        os.utime(g.cache_path, (t, t))
    return g


def test_a_fresh_guide_with_a_day_ahead_is_left_alone(tmp_path):
    assert not _guide(24 * 3600, age=600, tmp_path=tmp_path).stale()


def test_an_old_download_is_due(tmp_path):
    assert _guide(24 * 3600, age=7 * 3600, tmp_path=tmp_path).stale()


def test_a_guide_running_out_is_due_however_new(tmp_path):
    g = _guide(3600, age=600, tmp_path=tmp_path)
    assert g.runs_out_soon() and g.stale()
    # Yesterday's guide, kept by an app left open overnight.
    assert _guide(-10 * 3600, age=600, tmp_path=tmp_path).stale()


def test_one_try_an_hour_for_a_guide_that_always_runs_out(tmp_path):
    g = _guide(3600, age=600, tmp_path=tmp_path)
    g._last_try = time.monotonic()
    assert not g.stale()
    g._last_try = time.monotonic() - 2 * XmltvGuide.REFRESH_RETRY_S
    assert g.stale()


def test_a_running_out_cache_is_downloaded_again_at_start(tmp_path, monkeypatch):
    g = _guide(1800, age=600, tmp_path=tmp_path)
    loaded = {"n": 0}

    def from_disk():
        g._loaded = True
        g._note_coverage()
        return True

    monkeypatch.setattr(g, "_load_from_disk", from_disk)
    monkeypatch.setattr(g, "_download", lambda: loaded.__setitem__("n", 1) or b"<tv/>")
    monkeypatch.setattr(g, "_parse_and_index", lambda data, keep=False: None)
    g._loaded = False
    assert g.ensure_loaded()
    assert loaded["n"] == 1


def test_a_guide_that_never_came_is_tried_again_further_and_further_apart(tmp_path, monkeypatch):
    """One timeout at the start, with no copy on disk, left the source
    without a guide until Refresh or a restart."""
    from types import SimpleNamespace

    from dopeiptv.providers import epg
    from dopeiptv.ui.mw_guide import _GuideMixin
    clock = [1000.0]
    monkeypatch.setattr(epg.time, "monotonic", lambda: clock[0])
    tries, up = [], [False]

    def download():
        tries.append(clock[0])
        if not up[0]:
            raise OSError("timed out")
        return (b'<tv><programme start="20990101100000 +0000" stop="20990101110000 +0000" '
                b'channel="a"><title>T</title></programme></tv>')
    g = XmltvGuide(None, "http://guide.invalid/x.xml", cache_path=str(tmp_path / "g.xml.gz"))
    monkeypatch.setattr(g, "_download", download)
    w = SimpleNamespace(xmltv=g, _guide_loading=None,
                        _load_guide=lambda force=False: g.ensure_loaded(force=force))
    assert not g.ensure_loaded()

    def hours(n):
        end = clock[0] + n * 3600
        while clock[0] < end:
            clock[0] += 300
            _GuideMixin._check_guide_age(w)
    hours(24)
    gaps = [b - a for a, b in zip(tries, tries[1:], strict=False)]
    assert gaps[0] >= 600 and gaps == sorted(gaps) and max(gaps) <= 6 * 3600 + 300
    assert len(tries) <= 10
    up[0] = True
    hours(7)
    assert g.is_loaded()


def test_a_source_without_a_guide_is_not_asked_again(tmp_path, monkeypatch):
    from dopeiptv.providers import epg
    clock = [1000.0]
    monkeypatch.setattr(epg.time, "monotonic", lambda: clock[0])
    g = XmltvGuide(None, "http://guide.invalid/x.xml")

    def nothing():
        raise epg.NoGuideSource("none")
    monkeypatch.setattr(g, "_download", nothing)
    assert not g.ensure_loaded()
    clock[0] += 7 * 86400
    assert not g.retry_due()
