"""Manual alignment of already playing multiview cells, only in mpv's cache.

Read the players when the menu opens and at activation, never on a timer.
No seek through the cell's normal controls: that can open an archive URL.
No clock is shared between players, so steps are relative to each playhead.
"""
from __future__ import annotations

from dataclasses import dataclass
import os

from PyQt6.QtWidgets import QMenu

from ..core import num
from ..core.local_buffer import buffer_window
from ..core.optional_tools import enabled
from ..i18n import tr
from . import message_box


@dataclass(frozen=True)
class Position:
    at: float
    back: int
    forward: int
    paused: bool

    def allows(self, seconds: int) -> bool:
        return -self.back <= seconds <= self.forward


def position(cell) -> Position | None:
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
        window = buffer_window(m.demuxer_cache_state, at)
        if (type(paused) is not bool or at is None or window is None
                or not window.start <= at <= window.end):
            return None
        # The same packet/keyframe margin as the player's rewind bar.
        back = int(at - window.clamp(window.start))
        forward = int(window.clamp(window.end) - at)
        return Position(at, back, forward, paused)
    except Exception:
        # A player going away or an older build without the properties.
        return None


def _lineup(win) -> tuple:
    return tuple((c, c._sync_generation, id(c.video.mpv), c.source_id)
                 for c in win.cells if c.url)


def _enabled(win) -> bool:
    return enabled(getattr(getattr(win, "_owner", None), "settings", None), "multiview")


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
        sub = menu.addMenu(tr("mv_sync_window", number=cell.number))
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
    sub = menu.addMenu(tr("mv_sync_menu"))
    sub.aboutToShow.connect(lambda: _fill(sub, win, lineup))
    menu.addSeparator()
