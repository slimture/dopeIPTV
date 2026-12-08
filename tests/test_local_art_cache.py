"""Local files' pictures found on the disk, kept between runs
(core/local_art_cache.py): which picture each folder and video has, so a
folder of thousands of films shows its covers at once. What is known is
looked at again once a run, then every FRESH_S, and at once after Rescan;
the file is read as from outside - a picture only in or beside the folder it
is of, never another path."""
from __future__ import annotations

import json
import os

import pytest

from dopeiptv.core import local_art_cache as lac
from dopeiptv.core.local_art_cache import Cache, Found, key

ROOT = os.path.join(os.sep, "films")


def p(*parts: str) -> str:
    return os.path.join(ROOT, *parts)


ENTRIES = [
    (key("localdir", p("Alien (1979)")), Found(p("Alien (1979)", "poster.jpg"), False, True)),
    (key("localdir", p("30 Rock", "Season 1")), Found(p("30 Rock", "season01-poster.jpg"))),
    (key("localdir", p("Artist")), Found(p("Artist", "Album", "cover.jpg"))),
    (key("local", p("Home", "summer.mkv")), Found(p("Home", "summer.jpg"))),
    (key("local", p("30 Rock", "Season 1", "ep1.mkv"), episode=True),
     Found(p("30 Rock", "Season 1", "ep1-thumb.jpg"))),
    (key("localdir", p("Bare")), Found("", True, True)),
]


def test_what_was_found_comes_back_from_the_file():
    back = lac.parse(lac.dumps(ENTRIES))
    assert back == dict(ENTRIES)
    # Kept relative to the folder: the file does not repeat every path.
    rows = json.loads(lac.dumps(ENTRIES))["found"]
    assert rows[0][1] == "Alien (1979)/poster.jpg" and rows[1][1] == "season01-poster.jpg"


def test_a_folder_a_video_and_an_episode_are_kept_apart():
    path = p("A", "a.mkv")
    assert len({key("localdir", path), key("local", path), key("local", path, True)}) == 3


def test_a_picture_elsewhere_is_kept_for_this_run_alone():
    odd = [(key("localdir", p("Alien")), Found(os.path.join(os.sep, "etc", "passwd"))),
           (key("localdir", p("Alien")), Found(p("Other", "poster.jpg"))),
           (key("local", p("Home", "a.mkv")), Found(p("Home", "Sub", "a.jpg")))]
    for k, found in odd:
        assert lac.parse(lac.dumps([(k, found)])) == {}, found
    cache = Cache()
    cache.put(*odd[0], now=1.0)
    assert cache.get(odd[0][0]) == odd[0][1]          # in memory as found


@pytest.mark.parametrize("row", [
    ["d\t/films/Alien", "/etc/passwd", 0],
    ["d\t/films/Alien", "../x/poster.jpg", 0],
    ["d\t/films/Alien", "Other/poster.jpg", 0],
    ["d\t/films/Alien", "Alien/../../etc/passwd", 0],
    ["d\t/films/Alien", "Alien//poster.jpg", 0],
    ["d\t/films/Alien", "C:/x.jpg", 0],
    ["v\t/films/Home/a.mkv", "Sub/a.jpg", 0],
    ["v\t/films/Home/a.mkv", "a.jpg", 4],
    ["v\t/films/Home/a.mkv", "a.jpg", True],
    ["v\t/films/Home/a.mkv", "a.jpg", "1"],
    ["x\t/films/Home/a.mkv", "a.jpg", 0],
    ["/films/Home/a.mkv", "a.jpg", 0],
    ["d\t", "", 0],
    ["d\t/films/A\x00", "", 0],
    ["d\t/films/Alien", "poster.jpg"],
    "d\t/films/Alien",
])
def test_an_entry_that_is_none_the_look_gives_is_left_out(row):
    text = json.dumps({"v": lac.VERSION, "found": [row]})
    assert lac.parse(text) == {}


def test_a_file_of_another_form_too_large_or_no_json_holds_nothing():
    good = lac.dumps(ENTRIES)
    assert lac.parse(good.replace('"v":1', '"v":2')) == {}
    assert lac.parse("not json") == {}
    assert lac.parse(b"\xff\xfe") == {}
    assert lac.parse("[" * 5000 + "]" * 5000) == {}
    assert lac.parse(json.dumps({"v": 1, "found": {"a": 1}})) == {}
    assert lac.parse(" " * (lac.FILE_MAX + 1)) == {}
    assert lac.parse(good.encode() + b" " * lac.FILE_MAX) == {}


def test_what_is_known_is_looked_at_again_once_a_run_then_now_and_then():
    cache = Cache()
    cache.load(lac.dumps(ENTRIES))
    k = ENTRIES[0][0]
    assert cache.get(k) == ENTRIES[0][1]
    assert cache.due(k, 100.0)                       # read from the file: due
    assert cache.put(k, ENTRIES[0][1], 100.0) is False   # the same: not changed
    assert not cache.dirty
    assert not cache.due(k, 100.0 + lac.FRESH_S - 1)
    assert cache.due(k, 100.0 + lac.FRESH_S)
    assert cache.put(k, Found(""), 200.0) is True and cache.dirty


def test_rescan_makes_a_folder_and_what_is_in_it_due_again():
    cache = Cache()
    for k, found in ENTRIES:
        cache.put(k, found, 1.0)
    cache.put(key("localdir", p("30 Rock 2")), Found(), 1.0)
    cache.recheck_under(p("30 Rock"))
    due = {k for k, _f in ENTRIES + [(key("localdir", p("30 Rock 2")), Found())]
           if cache.due(k, 2.0)}
    assert due == {key("localdir", p("30 Rock", "Season 1")),
                   key("local", p("30 Rock", "Season 1", "ep1.mkv"), True)}


def test_the_newest_are_kept_and_the_file_never_overrides_this_run(monkeypatch):
    monkeypatch.setattr(lac, "MAX_ENTRIES", 3)
    cache = Cache()
    for i in range(5):
        cache.put(key("localdir", p(f"F{i}")), Found(), float(i))
    assert len(cache) == 3
    assert cache.get(key("localdir", p("F0"))) is None
    assert cache.get(key("localdir", p("F4"))) is not None
    k = key("localdir", p("F4"))
    cache.put(k, Found(p("F4", "poster.jpg")), 9.0)
    cache.load(lac.dumps([(k, Found())]))
    assert cache.get(k).picture == p("F4", "poster.jpg")
    assert len(json.loads(lac.dumps(cache.snapshot()))["found"]) == 3


def test_cleared_it_is_empty_and_said_to_be_written():
    cache = Cache()
    cache.put(*ENTRIES[0], now=1.0)
    cache.dirty = False
    cache.clear()
    assert len(cache) == 0 and cache.dirty and cache.due(ENTRIES[0][0], 2.0)


def test_a_path_that_is_not_utf8_is_written_so_it_reads_back():
    odd = p("Am\udce9lie (2001)")
    entries = [(key("localdir", odd), Found(os.path.join(odd, "poster.jpg"))),
               (key("local", os.path.join(odd, "Am\udce9lie.mkv")), Found(""))]
    text = lac.dumps(entries)
    text.encode("utf-8")                                        # writable as it is
    assert lac.parse(text.encode("utf-8")) == dict(entries)


def test_a_name_that_is_not_utf8_in_a_folder_never_stops_the_windows_close(tmp_path,
                                                                            monkeypatch):
    import dopeiptv.ui.mw_local as ml
    import dopeiptv.ui.mw_local_library as mll
    from tests.test_local_section import _art_window, _Asks, _listed

    def run_now(_pool, fn, done, err=None):
        done(fn())
    monkeypatch.setattr(ml, "run_async", run_now)
    monkeypatch.setattr(mll, "run_async", run_now)
    root = tmp_path / "Movies"
    root.mkdir()
    folder = os.fsencode(str(root))
    with open(os.path.join(folder, b"Am\xe9lie.2001.mkv"), "wb") as fh:
        fh.write(b"x")
    w, _ = _art_window(tmp_path, _Asks())
    w._art_cache_path = lambda: str(tmp_path / "cache" / "art.json")
    # Left for the close, as the real save's timer would be still to come
    # (the stub's own saves at once).
    w._art_cache_save_soon = lambda: None
    _listed(w, root)
    assert w._art_cache().dirty
    w._local_close_caches()
    again = lac.Cache()
    with open(tmp_path / "cache" / "art.json", "rb") as fh:
        again.load(fh.read())
    path = os.path.join(str(root), os.fsdecode(b"Am\xe9lie.2001.mkv"))
    assert again.get(key("local", path)) is not None
