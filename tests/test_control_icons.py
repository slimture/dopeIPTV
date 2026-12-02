"""The player's control glyphs (media/control_icons.py): the channel or
episode before and after are skip arrows, ⏮ ⏭ - a triangle and a bar -
never Play's triangle beside it (#66), and ⏮ is ⏭ mirrored."""
from __future__ import annotations

import os

import pytest

pytest.importorskip("PyQt6")

_APP = []


def _qapp():
    """A QApplication kept for the module (one let go at once ends Qt)."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    if not _APP:
        _APP.append(QApplication.instance() or QApplication([]))
    return _APP[0]


def _ink(name: str, px: int = 28):
    """Which pixels the glyph *name* inks, as rows of booleans."""
    _qapp()
    from PyQt6.QtCore import QSize
    from dopeiptv.media.control_icons import _control_icon
    image = _control_icon(name, "#FFFFFF", px).pixmap(QSize(px, px)).toImage()
    return [[image.pixelColor(x, y).alpha() > 128 for x in range(image.width())]
            for y in range(image.height())]


def _columns(ink):
    """For each column, how many of its pixels are inked."""
    return [sum(row[x] for row in ink) for x in range(len(ink[0]))]


def test_the_arrows_before_and_after_are_not_play():
    play, nxt, prev = _ink("play"), _ink("next"), _ink("prev")
    assert any(any(r) for r in nxt) and any(any(r) for r in prev)
    assert nxt != play and prev != play


def test_next_ends_in_a_bar_and_prev_is_it_mirrored():
    play, nxt, prev = _ink("play"), _ink("next"), _ink("prev")
    cols = [c for c in _columns(nxt) if c]
    # ⏭'s last inked columns are its bar: as tall as the glyph, where Play's
    # triangle narrows to a point.
    assert max(cols[-2:]) == max(cols)
    play_cols = [c for c in _columns(play) if c]
    assert play_cols[-1] < max(play_cols) // 2
    # Between the triangle and the bar, a gap: a column with no ink.
    first = next(i for i, c in enumerate(_columns(nxt)) if c)
    last = max(i for i, c in enumerate(_columns(nxt)) if c)
    assert any(c == 0 for c in _columns(nxt)[first:last])
    assert prev == [list(reversed(row)) for row in nxt]


def test_no_next_episode_glyph_of_its_own():
    """⏭ beside ▶ was the same button twice; the glyph went with it."""
    import inspect

    from dopeiptv.media import control_icons
    assert '"nextep"' not in inspect.getsource(control_icons)
