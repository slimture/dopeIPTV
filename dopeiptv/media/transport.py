"""Centred playback controls. Only arrange existing widgets and actions."""
from __future__ import annotations

from PyQt6.QtCore import QSize
from PyQt6.QtWidgets import QGridLayout, QHBoxLayout

from ..i18n import tr
from .control_icons import _control_icon


def row(player, parent, full=False):
    """Equal wings keep pause centred as available actions change."""
    grid = QGridLayout()
    grid.setContentsMargins(5, 1, 5, 1)
    grid.setHorizontalSpacing(4)
    for col in (0, 2):
        grid.setColumnStretch(col, 1)
    if full:
        parent.layout().addLayout(grid)
        player._fs_rows = []
    else:
        parent.setLayout(grid)
    groups = (
        ("ts_btn", "rec_btn", "mute_btn", "vol"),
        ("prev_btn", "back_btn", "pause_btn", "fwd_btn", "next_btn"),
        ("stop_btn", "opts_btn", "exit_btn") if full else ("stop_btn", "cast_btn", "opts_btn", "pop_btn", "fs_btn"))
    for col, group in enumerate(groups):
        line = QHBoxLayout()
        line.setSpacing(10 if full else 4)
        if full:
            player._fs_rows.append(line)
        if col == 2:
            line.addStretch()
        for name in group:
            line.addWidget(getattr(player, ("fs_" if full else "") + name))
        if col == 0:
            line.addStretch()
        grid.addLayout(line, 0, col)


#: The volume beside the picture, as wide as its wing has room for.
VOL_MIN, VOL_MAX = 40, 110


def volume_width(p, width):
    """How wide the volume may be on a bar *width* wide without moving pause
    from the middle: half of what the middle's buttons leave, less the
    buttons before it."""
    def taken(buttons):
        shown = [b.width() for b in buttons if not b.isHidden()]
        return sum(shown) + 4 * max(0, len(shown) - 1)
    middle = taken((p.prev_btn, p.back_btn, p.pause_btn, p.fwd_btn, p.next_btn))
    wing = (width - 10 - 8 - middle) // 2
    return max(VOL_MIN, min(VOL_MAX, wing - taken((p.ts_btn, p.rec_btn, p.mute_btn)) - 4))


def web_live(p) -> bool:
    """A web page's stream on the air: no channel, so none beside it."""
    return p._seek_mode == "live" and bool(getattr(p, "_play_web", False))


def arrange(p, width):
    full_song, music = getattr(p, "_song_mode", (False, False))
    live = p._seek_mode in ("live", "timeline")
    skip = (not live or web_live(p)) and not music and bool(p.current_url)
    for b in (p.back_btn, p.fwd_btn, p.fs_back_btn, p.fs_fwd_btn):
        b.setVisible(skip)
    for b in (p.prev_btn, p.next_btn, p.fs_prev_btn, p.fs_next_btn):
        b.setVisible(not skip and not full_song)
    p.pause_btn.setVisible(not full_song)
    p.cast_btn.setVisible(music)
    p.stop_btn.show()
    p.pop_btn.hide()
    p.fs_btn.setVisible(not music or p._in_popout())
    p.vol.setVisible(width >= (440 if live else 338) or full_song)
    p.vol.setFixedWidth(volume_width(p, width))
    p.fs_vol.setVisible(p.width() >= 560)
    for line in p._fs_rows:
        line.setSpacing(4 if p.width() < 420 else 10)


def actions(p, menu):
    menu.addAction(tr("tooltip_popout_exit" if p._in_popout() else "tooltip_popout"), p.pop_btn.click)
    if p._zap_kind == "episode":
        for btn in (p.prev_btn, p.next_btn):
            if btn.isEnabled():
                menu.addAction(btn.accessibleName(), btn.click)


def style(p, palette):
    p.bar.setObjectName("PlaybackBar")
    p.bar.setStyleSheet(f"#PlaybackBar {{ background:{palette['pane']}; }}")
    for btn in p._icon_names:
        if btn in (p.pause_btn, p.fs_pause_btn):
            bg = "#F5F5FA" if btn is p.fs_pause_btn else palette["text"]
            btn.setStyleSheet(
                f"QPushButton {{background:{bg}; border:none; padding:0; border-radius:20px;}}"
                f"QPushButton:hover, QPushButton:focus {{background:{palette['accent']};}}")
        else:
            hover = "rgba(255,255,255,0.18)" if p.fs_controls.isAncestorOf(btn) else palette["btn_hover"]
            btn.setStyleSheet(
                "QPushButton {background:transparent; border:none; padding:0; border-radius:14px;}"
                f"QPushButton:hover, QPushButton:focus {{background:{hover};}}")


def pause_icon(p, name, palette):
    for btn, color in ((p.pause_btn, palette["pane"]), (p.fs_pause_btn, "#15151C")):
        btn.setIcon(_control_icon(name, color, 32))
        btn.setIconSize(QSize(32, 32))
