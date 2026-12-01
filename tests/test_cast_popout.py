"""Casting from the pop-out (ui/mw_cast.py): the player comes home to the
main window before the cast window opens - opened over the pop-out, the
main window came up with it and buried the picture, and once the cast ran
the pop-out stood behind it empty until the window was switched to."""
from __future__ import annotations

import pytest

pytest.importorskip("PyQt6")


class _Stop(Exception):
    pass


def test_cast_playing_brings_the_player_home_first():
    from dopeiptv.ui.mw_cast import _CastMixin

    steps: list[str] = []

    class W(_CastMixin):
        player = type("P", (), {"current_url": "http://x/live/1.ts"})()

        def _exit_popout_if_active(self):
            steps.append("home")

        @property
        def _playing_item(self):            # the next thing cast_playing reads
            steps.append("item")
            raise _Stop

    with pytest.raises(_Stop):
        W().cast_playing()
    assert steps == ["home", "item"]


def test_nothing_playing_leaves_the_pop_out_alone():
    from dopeiptv.ui.mw_cast import _CastMixin

    steps: list[str] = []

    class W(_CastMixin):
        player = type("P", (), {"current_url": None})()

        def _exit_popout_if_active(self):
            steps.append("home")

    W().cast_playing()
    assert steps == []


def test_the_cast_card_takes_the_pop_out_down_too():
    import inspect

    from dopeiptv.ui.mw_cast import _CastMixin
    src = inspect.getsource(_CastMixin.show_cast_strip)
    # Before the docked player is hidden for the card.
    assert src.index("_exit_popout_if_active") < src.index("pl.hide()")
