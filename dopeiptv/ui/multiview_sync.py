"""Alignment of already playing multiview cells, only in the player's cache.

Read the players when the menu opens and at activation. Only a group the
viewer explicitly locked is sampled on the window's existing state timer.
No seek through the cell's normal controls: that can open an archive URL.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from time import monotonic

from PyQt6.QtWidgets import QMenu, QToolTip, QWidget

from ..core import num
from ..core.local_buffer import buffer_window
from ..core.multiview_sync import Alignment, Position
from ..core.optional_tools import enabled
from ..i18n import tr
from . import message_box
from .widgets import submenu


def position(cell, *, automatic: bool = False) -> Position | None:
    """A local file or a live transport stream without native network seeks.

    Some demuxers can request a new connection during a seek, even when
    reporting buffered data. Leave archives, manifests and external tracks
    alone. Never infer a range from duration or earlier observed positions.
    """
    if (not cell.url or cell._loading_on or cell._ts_seg_start is not None
            or cell._web_file):
        return None
    m = cell.video.mpv
    if m is None:
        return None
    try:
        if m.idle_active or m.seeking or m.paused_for_cache:
            return None
        network = m.demuxer_via_network
        if network is True:
            if (m.file_format != "mpegts" or m.seekable is not False
                    or m.partially_seekable is not False):
                return None
        elif (network is not False or not os.path.isabs(cell.url)
              or cell.url.startswith(("//", "\\\\")) or m.seekable is not True):
            return None
        paused = m.pause
        at = num.number(m.playback_time)
        cache = m.demuxer_cache_state
        window = buffer_window(cache, at)
        if (type(paused) is not bool or at is None or window is None
                or not window.start <= at <= window.end):
            return None
        # The same packet/keyframe margin as the player's rewind bar.
        back = int(at - window.clamp(window.start))
        forward = int(window.clamp(window.end) - at)
        edge = None
        if automatic:
            if (paused or m.idle_active is not False or m.paused_for_cache is not False
                    or m.seeking is not False or num.number(m.speed) != 1
                    or getattr(getattr(cell, "_seek", None), "dragging", False)
                    or cache.get("underrun") is not False):
                return None
            tracks = m.track_list
            if not tracks or any(t.get("external") is not False for t in tracks):
                return None
            if network:
                # The last seekable keyframe may precede the end of the
                # demuxer's input. Check both clocks describe this range.
                end = num.number(cache.get("cache-end"))
                if (end is not None and cache.get("eof") is False and cache.get("idle") is False
                        and window.end - .25 <= end <= window.end + 5 and end >= at):
                    edge = end
            elif m.file_format.split(",")[0] not in ("mpegts", "matroska", "mov", "avi", "mpeg"):
                return None
        return Position(at, back, forward, paused, edge)
    except Exception:
        # A player going away or an older build without the properties.
        return None


def _lineup(win) -> tuple:
    return tuple((c, c._sync_generation, id(c.video.mpv), c.source_id)
                 for c in win.cells if c.url)


def _enabled(win) -> bool:
    return enabled(getattr(getattr(win, "_owner", None), "settings", None), "multiview")


@dataclass(frozen=True)
class _Group:
    lineup: tuple
    owner: tuple
    clock: Alignment


def _owner(win) -> tuple:
    owner = getattr(win, "_owner", None)
    return (getattr(owner, "_profile_gen", None), id(getattr(owner, "settings", None)),
            tuple(getattr(c, "_sync_choice", None) for c in win.cells if c.url))


def _sample(lineup: tuple, live: bool) -> tuple[Position, ...]:
    start = monotonic()
    states = []
    for cell, *_ in lineup:
        p = position(cell, automatic=True)
        if p is None or (live and p.edge is None):
            return ()
        states.append(p)
    return tuple(states) if monotonic() - start <= .15 else ()


def _current(win) -> _Group | None:
    group = getattr(win, "_automatic_sync", None)
    if group and (not _enabled(win) or group.lineup != _lineup(win) or group.owner != _owner(win)):
        win._automatic_sync = None
        return None
    return group


def _toggle(win, lineup: tuple, owner: tuple, live: bool, on: bool) -> None:
    if not on:
        win._automatic_sync = None
        return
    if not _enabled(win) or owner != _owner(win) or lineup != _lineup(win):
        return
    states = _sample(lineup, live)
    if len(states) < 2:
        message_box.warning(win, tr("mv_sync_menu"), tr("mv_sync_changed"))
        return
    win._automatic_sync = _Group(lineup, owner, Alignment(states, monotonic(), live))


def tick(win) -> None:
    """Only sample the current, user-enabled group, at most once per second."""
    group = _current(win)
    if group is None or not group.clock.due(monotonic()):
        return
    states = _sample(group.lineup, group.clock.live)
    targets = group.clock.update(states, monotonic()) if states else None
    if targets is not None:
        if not targets:
            return
        try:
            for (cell, *_), target in zip(group.lineup, targets, strict=True):
                if target is not None:
                    cell.video.mpv.command("seek", target, "absolute+exact")
            return
        except Exception:
            # A partial correction must not be retried on the next tick.
            pass
    win._automatic_sync = None
    if isinstance(win, QWidget) and win.isActiveWindow():
        QToolTip.showText(win.mapToGlobal(win.rect().center()), tr("mv_sync_auto_stopped"), win)


def _can_resume(cell) -> bool:
    try:
        return bool(cell._sync_paused and cell.video.mpv.pause is True)
    except Exception:
        return False


def _act(win, lineup: tuple, selected: tuple, seconds: int = 0, *, resume: bool = False) -> None:
    """Read every participating player before the first command. Resume
    only a pause this menu owns, never a user's previous or subsequent one."""
    def warn(text):
        message_box.warning(win, tr("mv_sync_menu"), text)

    if not resume and not _enabled(win):
        return
    if lineup != _lineup(win):
        warn(tr("mv_sync_changed"))
        return
    win._automatic_sync = None
    # A paused live player can lose its seekable range while the group
    # waits. Releasing our own pause does not seek or require that range.
    if resume:
        if not all(_can_resume(cell) for cell in selected):
            warn(tr("mv_sync_changed"))
            return
        for cell in selected:
            try:
                cell.video.mpv.pause = False
                cell._sync_paused = False
            except Exception:
                warn(tr("mv_sync_failed", number=cell.number))
                return
        return

    ready = []
    for cell in selected:
        state = position(cell)
        if state is None or not state.allows(seconds):
            warn(tr("mv_sync_changed"))
            return
        ready.append((cell, state))
    for cell, state in ready:
        try:
            mpv = cell.video.mpv
            if seconds:
                mpv.command("seek", state.at + seconds, "absolute+exact")
            elif not state.paused:
                mpv.pause = True
                cell._sync_paused = True
        except Exception:
            # There is no atomic multi-player command. Do not retry a seek
            # or disturb the other players in an attempt to reverse it.
            warn(tr("mv_sync_failed", number=cell.number))
            return


def _fill(menu: QMenu, win, lineup: tuple) -> None:
    menu.clear()
    if lineup != _lineup(win):
        menu.addAction(tr("mv_sync_changed")).setEnabled(False)
        return
    cells = tuple(item[0] for item in lineup)
    active = _enabled(win)
    states = [position(c) for c in cells] if active else []

    def step(target: QMenu, text: str, selected: tuple, seconds: int, allowed: bool):
        action = target.addAction(text, lambda: _act(win, lineup, selected, seconds))
        action.setEnabled(allowed)
        action.setToolTip(tr("mv_sync_hint"))

    def limits(target: QMenu, back: int, forward: int):
        target.addAction(tr("mv_sync_range", back=back, forward=forward)).setEnabled(False)
        target.setToolTipsVisible(True)

    if active and len(cells) >= 2:
        group = _current(win)
        owner = _owner(win)
        samples = _sample(lineup, False)
        menu.setToolTipsVisible(True)
        for live, label, hint in ((False, tr("mv_sync_auto"), tr("mv_sync_auto_hint")),
                                  (True, tr("mv_sync_live"), tr("mv_sync_live_hint"))):
            action = menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(bool(group and group.clock.live == live))
            action.setToolTip(hint)
            usable = bool(samples) and (not live or all(p.edge is not None for p in samples))
            action.setEnabled(action.isChecked() or usable)
            action.triggered.connect(lambda on, mode=live: _toggle(win, lineup, owner, mode, on))
        menu.addSeparator()
        good = [state for state in states if state is not None]
        pause = menu.addAction(tr("mv_sync_pause"), lambda: _act(win, lineup, cells))
        pause.setEnabled(len(good) == len(cells) and any(not s.paused for s in good))
    owned = tuple(c for c in cells if _can_resume(c))
    if owned:
        menu.addAction(tr("mv_sync_resume"), lambda: _act(win, lineup, owned, resume=True))
    if not active:
        return
    if len(cells) >= 2 and all(states):
        back = min(s.back for s in states if s)
        forward = min(s.forward for s in states if s)
        limits(menu, back, forward)
        step(menu, tr("mv_sync_back", seconds=10), cells, -10, back >= 10)
        step(menu, tr("mv_sync_forward", seconds=10), cells, 10, forward >= 10)
    menu.addSeparator()
    for cell, state in zip(cells, states, strict=True):
        if state is None:
            menu.addAction(tr("mv_sync_no_buffer", number=cell.number)).setEnabled(False)
            continue
        sub = submenu(menu, tr("mv_sync_window", number=cell.number))
        limits(sub, state.back, state.forward)
        for seconds in (-5, -1, 1, 5):
            text = (tr("mv_sync_one_back", number=cell.number, seconds=-seconds)
                    if seconds < 0 else tr("mv_sync_one_forward", number=cell.number, seconds=seconds))
            step(sub, text, (cell,), seconds, state.allows(seconds))


def add_menu(menu: QMenu, win) -> None:
    if not _enabled(win) and not any(c.url and _can_resume(c) for c in win.cells):
        return
    lineup = _lineup(win)
    if len(lineup) < 2 and not any(c._sync_paused for c in win.cells):
        return
    sub = submenu(menu, tr("mv_sync_menu"))
    sub.aboutToShow.connect(lambda: _fill(sub, win, lineup))
    menu.addSeparator()
