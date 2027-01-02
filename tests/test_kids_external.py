"""A kids profile and the windows of their own: every way the app opens one
- the lists' Open in its own window, a recording, a local file,
a Continue-watching episode, a station, Mine's titles, a series page's
episodes, a web page - asks the kids profile's door (_kids_may_play) with
the right kind before anything starts. The playback path asks it for what
plays here (_start_playback), and a window opened past that
path went past the door (an outside review of 1.7.3)."""
from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent / "dopeiptv"

def _calls(node: ast.AST, name: str) -> list[int]:
    out = []
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            f = sub.func
            called = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
            if called == name:
                out.append(sub.lineno)
    return out


def test_every_window_the_app_opens_asks_the_kids_door_first():
    seen = 0
    for path in sorted(ROOT.rglob("*.py")):
        if path.name == "players.py":
            continue                          # where launch_window is defined
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            launches = _calls(fn, "launch_window")
            if not launches:
                continue
            seen += len(launches)
            doors = _calls(fn, "_kids_may_play")
            for line in launches:
                assert any(d < line for d in doors), (
                    f"{path.relative_to(ROOT.parent)}:{line} opens a window in "
                    f"{fn.name}() without asking _kids_may_play first")
    assert seen >= 10


@pytest.fixture
def launched(monkeypatch):
    pytest.importorskip("PyQt6.QtWidgets")
    from dopeiptv.media import players
    from dopeiptv.ui import main_window, mw_mitt, mw_series_page
    got: list = []

    def launch(*a, **_k):
        got.append(a)
    for mod in (players, main_window, mw_mitt, mw_series_page):
        monkeypatch.setattr(mod, "launch_window", launch)
    return got


def _door(answer: bool, asked: list):
    def door(kind, item, key=None):
        asked.append(kind)
        return answer
    return door


def _never(*_a, **_k):
    raise AssertionError("went on past a kids profile's no")


@pytest.mark.parametrize("answer", [False, True])
def test_a_station_in_its_own_window(launched, answer):
    from dopeiptv.ui.mw_radio import _RadioMixin
    asked: list = []
    host = SimpleNamespace(_lock_may=lambda *a: True, _kids_may_play=_door(answer, asked))
    _RadioMixin._radio_play(host, {"url": "http://radio.example/s", "name": "R"}, external=True)
    assert asked == ["radio"] and bool(launched) is answer


@pytest.mark.parametrize("answer", [False, True])
def test_a_series_pages_episode_in_its_own_window(launched, answer):
    from dopeiptv.ui.mw_series_page import _SeriesPageMixin
    asked: list = []
    ctx = {"series_id": 7, "name": "Show"}
    host = SimpleNamespace(_lock_may=lambda *a: True, _kids_may_play=_door(answer, asked), _ow_ask=lambda *a: 0.0, _sp_local=None, _sp_ctx=ctx,
                           _links_later=lambda *a: False,
                           _sp_episode_url=lambda ep: "http://p.example/series/u/p/1.mkv",
                           _confirm_external_while_playing=lambda: True,
                           _vpn_guard_blocks=lambda url: False, series_ctx=None,
                           history=SimpleNamespace(add=lambda *a, **k: None),
                           _item_key=lambda ep: "1", _history_extra=lambda *a: {},
                           _sp_play_external=lambda *a: None,
                           _hsw_external=lambda *a, **k: True)
    _SeriesPageMixin._sp_play_external(host, {"id": 1, "name": "E1"})
    assert asked == ["episode"] and bool(launched) is answer
    # A local library's series: its files are a kids profile's never.
    asked.clear()
    launched.clear()
    host._sp_local = object()
    _SeriesPageMixin._sp_play_external(host, {"_path": "/x/e1.mkv", "name": "E1"})
    assert asked == ["local"] and bool(launched) is answer


@pytest.mark.parametrize("answer", [False, True])
def test_mines_titles_in_its_own_window(launched, answer):
    from dopeiptv.core import mitt
    from dopeiptv.ui.mw_mitt import _MittMixin
    asked: list = []
    host = SimpleNamespace(_lock_may=lambda *a: True, _kids_may_play=_door(answer, asked), _ow_ask=lambda *a: 0.0, _links_later=lambda *a: False,
                           _mitt_title_url=lambda row, kind: "http://p.example/movie/u/p/9.mp4",
                           _confirm_external_while_playing=lambda: True,
                           _vpn_guard_blocks=lambda url: False, series_ctx=None,
                           history=SimpleNamespace(add=lambda *a, **k: None),
                           _item_key=lambda row: "9", _history_extra=lambda *a: {},
                           _mitt_external=lambda *a: None,
                           _hsw_external=lambda *a, **k: True)
    e = SimpleNamespace(kind=mitt.FILM, row={"stream_id": 9, "name": "F"}, title="F", ident="9")
    _MittMixin._mitt_external(host, e)
    assert asked == ["movie"] and bool(launched) is answer


@pytest.mark.parametrize("answer", [False, True])
def test_a_continue_watching_episode_in_its_own_window(launched, answer):
    from dopeiptv.ui.main_window import MainWindow
    asked: list = []
    host = SimpleNamespace(_lock_may=lambda *a: True, _kids_may_play=_door(answer, asked), _ow_ask=lambda *a: 0.0, series_ctx=None,
                           client=SimpleNamespace(episode_url=lambda i, ext: "http://p/1.mkv"),
                           _item_key=lambda ep: "1",
                           _continue_address=lambda it: "http://p/1.mkv",
                           _vpn_guard_blocks=lambda url: False,
                           _hsw_external=lambda *a, **k: True)
    MainWindow._play_continue_episode(host, {"id": 1, "name": "E1", "_series_ctx": {}},
                                      external=True)
    assert asked == ["episode"] and bool(launched) is answer


@pytest.mark.parametrize("mode, kind", [("rec", "recording"), ("local", "local")])
def test_a_recording_or_a_file_in_its_own_window(launched, tmp_path, mode, kind):
    from dopeiptv.ui.main_window import MainWindow
    f = tmp_path / "a.ts"
    f.write_bytes(b"\x47")
    for answer in (False, True):
        asked: list = []
        launched.clear()
        host = SimpleNamespace(_lock_may=lambda *a: True, _kids_may_play=_door(answer, asked), _ow_ask=lambda *a: 0.0, mode=mode, series_ctx=None,
                               _start_playback=_never)
        MainWindow.play_item(host, {"_path": str(f), "name": "A", "_kind": "local"},
                             external=True)
        assert asked == [kind] and bool(launched) is answer, (mode, answer)


@pytest.mark.parametrize("answer", [False, True])
def test_the_lists_open_in_its_own_window(launched, answer):
    from dopeiptv.ui.main_window import MainWindow
    asked: list = []
    added: list = []
    host = SimpleNamespace(
        _ow_ask=lambda *a: 0.0, _lock_may=lambda *a: True, _kids_may_play=_door(answer, asked), mode="vod", series_ctx=None,
        _links_later=lambda *a: False,
        _stream_for=lambda it: ("http://p.example/movie/u/p/9.mp4", "F"),
        _item_key=lambda it: "9", _play_kind_for=lambda it: "movie",
        _confirm_external_while_playing=lambda: True, _vpn_guard_blocks=lambda url: False,
        _hsw_external=lambda *a, **k: True,
        history=SimpleNamespace(add=lambda *a, **k: added.append(a)))
    MainWindow.play_item(host, {"stream_id": 9, "name": "F", "_kind": "vod"},
                         external=True)
    assert asked == ["movie"] and bool(launched) is answer and bool(added) is answer


def test_a_no_to_the_resume_question_opens_no_window(launched):
    from dopeiptv.ui.main_window import MainWindow
    host = SimpleNamespace(
        _ow_ask=lambda *a: None, _lock_may=lambda *a: True, _kids_may_play=lambda *a: True, mode="vod", series_ctx=None,
        _links_later=lambda *a: False, _stream_for=lambda it: ("http://p.example/movie/u/p/9.mp4", "F"),
        _item_key=lambda it: "9", _play_kind_for=lambda it: "movie", _hsw_external=_never)
    MainWindow.play_item(host, {"stream_id": 9, "name": "F", "_kind": "vod"}, external=True)
    assert launched == []
