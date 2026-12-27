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


def _running():
    cells = _cells(2)
    for cell in cells:
        m = cell.video.mpv
        m.speed = 1.0
        m.track_list = [{"type": "video", "external": False}]
        m.demuxer_cache_state.update({"cache-end": m.playback_time + 7, "eof": False,
                                      "underrun": False, "idle": False})
    return SimpleNamespace(cells=cells, _owner=SimpleNamespace(settings=None, _profile_gen=1))


def _advance(win, dt=1, drift=0):
    for i, cell in enumerate(win.cells):
        m = cell.video.mpv
        m.playback_time += dt - (drift if i else 0)
        m.demuxer_cache_state["cache-end"] += dt
        for r in m.demuxer_cache_state["seekable-ranges"]:
            r["start"] += dt
            r["end"] += dt


def _auto_menu(win, live=False):
    pop = QMenu()
    sync.add_menu(pop, win)
    menu = pop.actions()[0].menu()
    menu.aboutToShow.emit()
    action = next(a for a in menu.actions() if a.text() == tr("mv_sync_live" if live else "mv_sync_auto"))
    return pop, action


def test_auto_is_opt_in_preserves_offsets_and_corrects_only_sustained_drift(app, monkeypatch):
    now = [0]
    monkeypatch.setattr(sync, "monotonic", lambda: now[0])
    win = _running()
    a, b = [c.video.mpv for c in win.cells]
    pop, action = _auto_menu(win)
    assert action.isCheckable() and not action.isChecked() and action.isEnabled()
    action.trigger()
    for i in range(1, 7):
        now[0] = i
        _advance(win, drift=.25 if i <= 4 else 0)
        sync.tick(win)
        if i < 5:
            assert not a.commands
    assert len(a.commands) == 1 and not b.commands
    name, target, flags = a.commands[0]
    assert name == "seek" and flags == "absolute+exact" and target in (104, 105)
    # A player ignoring a correction must not cause repeated seeks.
    for i in range(7, 42):
        now[0] = i
        _advance(win)
        sync.tick(win)
    assert len(a.commands) == 1 and not b.commands and win._automatic_sync is None


def test_live_delay_alignment_only_moves_ahead_panes_back_in_their_own_cache(app, monkeypatch):
    now = [0]
    monkeypatch.setattr(sync, "monotonic", lambda: now[0])
    win = _running()
    a, b = [c.video.mpv for c in win.cells]
    # Independent PTS epochs. B is four more seconds behind its own edge.
    b.demuxer_cache_state["cache-end"] += 4
    b.demuxer_cache_state["seekable-ranges"][1]["end"] += 4
    pop, action = _auto_menu(win, live=True)
    assert action.isEnabled() and not action.isChecked()
    action.trigger()
    for i in range(1, 4):
        now[0] = i
        _advance(win)
        sync.tick(win)
    assert a.commands == [("seek", 99., "absolute+exact")] and not b.commands
    a.playback_time = 99
    for i in range(4, 12):
        now[0] = i
        _advance(win)
        sync.tick(win)
    assert len(a.commands) == 1 and not b.commands
    other, stop = _auto_menu(win, live=True)
    assert stop.isChecked() and stop.isEnabled()
    stop.trigger()
    assert win._automatic_sync is None


@pytest.mark.parametrize("change", ["profile", "source", "player", "reload", "removed", "disable",
                                    "individual", "group", "dragging", "paused", "speed", "stalled",
                                    "unreliable", "cached_end", "gap", "unseekable", "external",
                                    "timestamp", "partially_seekable", "seekable", "archive"])
def test_auto_stops_before_a_stale_or_unsafe_group_correction(app, monkeypatch, tmp_path, change):
    from PyQt6.QtCore import QSettings
    from dopeiptv.core.optional_tools import set_enabled

    now = [0]
    monkeypatch.setattr(sync, "monotonic", lambda: now[0])
    win = _running()
    win._owner.settings = QSettings(str(tmp_path / "prefs.ini"), QSettings.Format.IniFormat)
    a, b = win.cells
    p = b.video.mpv
    p.demuxer_cache_state["cache-end"] += 4
    p.demuxer_cache_state["seekable-ranges"][1]["end"] += 4
    pop, action = _auto_menu(win, live=True)
    action.trigger()
    assert win._automatic_sync
    _advance(win, 3)
    now[0] = 3
    if change == "profile":
        win._owner._profile_gen += 1
    elif change == "source":
        b.source_id = "another"
    elif change == "player":
        b.video.mpv = Player(299)
    elif change == "reload":
        b._sync_generation += 1
    elif change == "removed":
        win.cells.pop()
    elif change == "disable":
        set_enabled(win._owner.settings, "multiview", False)
    elif change == "individual":
        _MultiviewCell.toggle_pause(b)
        _MultiviewCell.toggle_pause(b)
    elif change == "group":
        sync._act(win, sync._lineup(win), tuple(win.cells))
        assert p.pause and a.video.mpv.pause
    elif change == "dragging":
        b._seek = SimpleNamespace(dragging=True)
    elif change == "paused":
        p.pause = True
    elif change == "speed":
        p.speed = .9
    elif change == "stalled":
        p.playback_time -= 3
    elif change == "unreliable":
        p.demuxer_cache_state["cache-end"] = float("nan")
    elif change == "cached_end":
        p.demuxer_cache_state["cache-end"] += 2
    elif change == "gap":
        a.video.mpv.demuxer_cache_state["seekable-ranges"] = [
            {"start": 80, "end": 100}, {"start": 101, "end": 110}]
    elif change == "unseekable":
        p.demuxer_cache_state = {}
    elif change == "external":
        p.track_list.append({"type": "sub", "external": True})
    elif change == "timestamp":
        p.playback_time += 1.5
    elif change == "partially_seekable":
        p.partially_seekable = True
    elif change == "seekable":
        p.seekable = True
    elif change == "archive":
        b._ts_seg_start = 100
    sync.tick(win)
    assert win._automatic_sync is None
    assert not p.commands and not a.video.mpv.commands
    assert p.pause == (change in ("paused", "group"))
    assert not a._muted and b._muted


def test_auto_disabled_stale_toggle_cannot_activate(app, tmp_path):
    from PyQt6.QtCore import QSettings
    from dopeiptv.core.optional_tools import set_enabled

    win = _running()
    win._owner.settings = QSettings(str(tmp_path / "prefs.ini"), QSettings.Format.IniFormat)
    pop, action = _auto_menu(win)
    set_enabled(win._owner.settings, "multiview", False)
    action.trigger()
    assert not sync._current(win)
    set_enabled(win._owner.settings, "multiview", True)
    _MultiviewCell.toggle_pause(win.cells[-1])
    _MultiviewCell.toggle_pause(win.cells[-1])
    action.setChecked(False)
    action.trigger()
    assert not sync._current(win)


def test_local_files_can_only_keep_their_relative_alignment(app):
    win = _running()
    for cell in win.cells:
        cell.url = f"/local/test{cell.number}.ts"
        m = cell.video.mpv
        m.demuxer_via_network = False
        m.seekable = True
    pop, live = _auto_menu(win, live=True)
    assert not live.isEnabled()
    other, relative = _auto_menu(win)
    assert relative.isEnabled()
    relative.trigger()
    assert sync._current(win)
    sync._act(win, sync._lineup(win), (win.cells[0],), -1)
    assert win._automatic_sync is None
    assert win.cells[0].video.mpv.commands == [("seek", 99., "absolute+exact")]


def test_auto_does_not_retry_a_partial_group_seek(app, monkeypatch):
    now = [0]
    monkeypatch.setattr(sync, "monotonic", lambda: now[0])
    win = _running()
    win.cells.extend(_running().cells)
    a, b, c, d = [cell.video.mpv for cell in win.cells]
    d.demuxer_cache_state["cache-end"] += 4
    d.demuxer_cache_state["seekable-ranges"][1]["end"] += 4

    def fail(*args):
        b.commands.append(args)
        raise RuntimeError("interrupted")

    b.command = fail
    pop, action = _auto_menu(win, live=True)
    action.trigger()
    _advance(win, 3)
    now[0] = 3
    sync.tick(win)
    assert win._automatic_sync is None
    _advance(win, 3)
    now[0] = 6
    sync.tick(win)
    assert len(a.commands) == len(b.commands) == 1
    assert not c.commands and not d.commands


def test_a_player_late_after_its_correction_is_no_reason_to_stop():
    """The exact seek of a correction takes a busy computer a second."""
    from dopeiptv.core.multiview_sync import Alignment, Position

    def states(*ats):
        return tuple(Position(at, 60, 5, False, None) for at in ats)

    clock = Alignment(states(100, 100), 0, False)
    now, ats = 0.0, [100.0, 100.0]
    targets: tuple | None = ()
    while not targets:
        now += 1
        ats = [ats[0] + 1, ats[1] + (.6 if now < 4 else 1)]
        targets = clock.update(states(*ats), now)
        assert targets is not None and now < 10
    assert targets[0] is not None and targets[1] is None
    ats = [targets[0] + 2 - 1.2, ats[1] + 2]        # 1.2 s behind once it plays again
    now += 2
    assert clock.update(states(*ats), now) == ()
    ats = [a + 1 for a in ats]
    assert clock.update(states(*ats), now + 1) == ()
    ats = [ats[0] + .3, ats[1] + 1]                 # one that stalls later still ends it
    assert clock.update(states(*ats), now + 2) is None


def test_play_where_a_cells_film_ended_starts_it_over():
    cell, = _cells(1)
    m = cell.video.mpv
    m.pause = m.eof_reached = m.seekable = True
    m.duration, m.command = 5400.0, lambda *a: m.commands.append(a)
    _MultiviewCell.toggle_pause(cell)
    assert m.commands == [("seek", 0, "absolute")] and m.pause is False
