"""Common steps in independent playback buffers, with no play or archive calls."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

pytest.importorskip("PyQt6.QtWidgets")
from PyQt6.QtWidgets import QApplication, QMenu  # noqa: E402

from dopeiptv.i18n import tr  # noqa: E402
from dopeiptv.ui import multiview_sync as sync  # noqa: E402
from dopeiptv.ui.multiview_cell import _MultiviewCell  # noqa: E402


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


class Player:
    idle_active = seeking = paused_for_cache = False
    demuxer_via_network = True
    file_format = "mpegts"
    pause = partially_seekable = seekable = False

    def __init__(self, pos):
        self.playback_time = pos
        self.commands = []
        self.demuxer_cache_state = {"seekable-ranges": [
            {"start": 0, "end": 10},
            {"start": pos - 12, "end": pos + 7},
            {"start": pos - 18, "end": pos - 10},
        ]}

    def command(self, *args):
        self.commands.append(args)


def _cells(count):
    return [SimpleNamespace(number=i, url=f"http://stream.invalid/{i}", source_id="src",
                            _sync_generation=1, _sync_paused=False, _ts_seg_start=None,
                            _web_file=None, _loading_on=False, _ts_capable=True, _muted=i > 1,
                            video=SimpleNamespace(mpv=Player(i * 100))) for i in range(1, count + 1)]


@pytest.mark.parametrize("count", (2, 4, 6, 9))
def test_steps_relative_to_each_players_own_buffer_and_manual_pause_preserved(count):
    cells = _cells(count)
    win = SimpleNamespace(cells=cells)
    lineup = sync._lineup(win)
    cells[0].video.mpv.pause = True
    sync._act(win, lineup, tuple(cells))
    assert all(c.video.mpv.pause for c in cells)
    assert not cells[0]._sync_paused
    sync._act(win, lineup, tuple(cells), -10)
    for cell in cells:
        assert cell._muted == (cell.number > 1)
        assert cell.video.mpv.commands == [("seek", cell.number * 100 - 10, "absolute+exact")]
    sync._act(win, lineup, (cells[-1],), 1)
    assert cells[-1].video.mpv.commands[-1] == ("seek", count * 100 + 1, "absolute+exact")
    # Taking over an individual pause hands responsibility back to the user.
    _MultiviewCell.toggle_pause(cells[-1])
    _MultiviewCell.toggle_pause(cells[-1])
    sync._act(win, lineup, tuple(c for c in cells if c._sync_paused), resume=True)
    assert cells[0].video.mpv.pause and cells[-1].video.mpv.pause
    assert not any(c.video.mpv.pause for c in cells[1:-1])


@pytest.mark.parametrize("change", ["archive", "reload", "gap", "end", "no_cache",
                                    "new_source", "seekable", "loading", "manifest"])
def test_a_stale_or_unsafe_step_does_not_move_any_cell(change, monkeypatch):
    cells = _cells(2)
    win = SimpleNamespace(cells=cells)
    lineup = sync._lineup(win)
    last = cells[-1]
    mpv = last.video.mpv
    if change == "archive":
        last._ts_seg_start = 300
    elif change == "reload":
        last._sync_generation += 1
    elif change == "new_source":
        last.source_id = "another"
    elif change == "gap":
        mpv.demuxer_cache_state["seekable-ranges"] = [
            {"start": 20, "end": 191}, {"start": 196, "end": 220}]
    elif change == "no_cache":
        mpv.demuxer_cache_state = None
    elif change == "seekable":
        mpv.seekable = True
    elif change == "loading":
        last._loading_on = True
    elif change == "manifest":
        mpv.file_format = "hls"
    elif change == "end":
        mpv.playback_time = 208
    warnings = []
    monkeypatch.setattr(sync.message_box, "warning", lambda *args: warnings.append(args))
    sync._act(win, lineup, tuple(cells), -10)
    assert warnings and all(not c.video.mpv.commands for c in cells)


def test_local_file_and_missing_ranges():
    cell, = _cells(1)
    mpv = cell.video.mpv
    mpv.seekable = True
    mpv.demuxer_via_network = False
    cell.url = "/recordings/cup.ts"
    assert sync.position(cell) == sync.Position(100, 17, 6, False)
    mpv.demuxer_cache_state = {}
    assert sync.position(cell) is None


def test_the_menu_uses_the_common_limit_and_can_adjust_one_cell(app):
    cells = _cells(2)
    win = SimpleNamespace(cells=cells)
    pop = QMenu()
    sync.add_menu(pop, win)
    menu = pop.actions()[0].menu()
    menu.aboutToShow.emit()
    actions = {a.text(): a for a in menu.actions()}
    assert actions[tr("mv_sync_back", seconds=10)].isEnabled()
    assert not actions[tr("mv_sync_forward", seconds=10)].isEnabled()
    one = actions[tr("mv_sync_window", number=1)].menu()
    step = next(a for a in one.actions() if a.text() == tr("mv_sync_one_back", number=1, seconds=5))
    step.trigger()
    assert cells[0].video.mpv.commands == [("seek", 95, "absolute+exact")]
    assert not cells[1].video.mpv.commands

def test_resume_releases_our_pauses_even_after_a_buffer_disappears(app):
    cells = _cells(3)
    cells[2].video.mpv.pause = True  # manually paused before the group
    win = SimpleNamespace(cells=cells)
    pop = QMenu()
    sync.add_menu(pop, win)
    menu = pop.actions()[0].menu()
    menu.aboutToShow.emit()
    next(a for a in menu.actions() if a.text() == tr("mv_sync_pause")).trigger()
    assert [c._sync_paused for c in cells] == [True, True, False]
    cells[0].video.mpv.demuxer_cache_state = {}
    menu.aboutToShow.emit()
    next(a for a in menu.actions() if a.text() == tr("mv_sync_resume")).trigger()
    assert [c.video.mpv.pause for c in cells] == [False, False, True]
    assert not any(c._sync_paused or c.video.mpv.commands for c in cells)


def test_resume_rechecks_ownership_before_releasing_any_pause(monkeypatch):
    cells = _cells(2)
    win = SimpleNamespace(cells=cells)
    lineup = sync._lineup(win)
    sync._act(win, lineup, tuple(cells))
    _MultiviewCell.toggle_pause(cells[-1])
    _MultiviewCell.toggle_pause(cells[-1])
    warnings = []
    monkeypatch.setattr(sync.message_box, "warning", lambda *args: warnings.append(args))
    sync._act(win, lineup, tuple(cells), resume=True)
    assert warnings and all(c.video.mpv.pause for c in cells)


def test_disabled_sync_leaves_only_release_of_owned_pauses(app, tmp_path):
    from PyQt6.QtCore import QSettings

    from dopeiptv.core.optional_tools import set_enabled

    settings = QSettings(str(tmp_path / "prefs.ini"), QSettings.Format.IniFormat)
    cells = _cells(2)
    win = SimpleNamespace(cells=cells, _owner=SimpleNamespace(settings=settings))
    pop = QMenu()
    sync.add_menu(pop, win)
    menu = pop.actions()[0].menu()
    menu.aboutToShow.emit()
    actions = {a.text(): a for a in menu.actions()}
    set_enabled(settings, "multiview", False)
    actions[tr("mv_sync_back", seconds=10)].trigger()
    actions[tr("mv_sync_pause")].trigger()
    assert not any(c.video.mpv.commands or c.video.mpv.pause for c in cells)
    hidden = QMenu()
    sync.add_menu(hidden, win)
    assert not hidden.actions()
    set_enabled(settings, "multiview", True)
    cells[0].video.mpv.pause = True
    menu.aboutToShow.emit()
    next(a for a in menu.actions() if a.text() == tr("mv_sync_pause")).trigger()
    assert cells[1]._sync_paused
    set_enabled(settings, "multiview", False)
    release = QMenu()
    sync.add_menu(release, win)
    remaining = release.actions()[0].menu()
    remaining.aboutToShow.emit()
    resume, = remaining.actions()
    assert resume.text() == tr("mv_sync_resume") and resume.isEnabled()
    resume.trigger()
    assert cells[0].video.mpv.pause and not cells[1].video.mpv.pause
    sync.add_menu(hidden, win)
    assert not hidden.actions()
