"""The player's tools in the window: what its keys do, and what the window
knows that the player does not.

Playback speed (media/speed.py): the keys one step slower, faster and back
to normal - only where a speed is offered (never a live channel), said in
the picture's corner as it changes; Watch together's room keeps everyone
at normal speed, so while one is open the speed is locked (``speed_lock``,
the menu's entry greyed saying why, the keys saying it) and entering one
puts what plays back to normal speed (mw_together). TV mode's Options has
a Speed tile of its own, there only where a speed is offered.

Mixed into MainWindow; thin dispatch into self.player.
"""
from __future__ import annotations

from ..core import play_speed
from ..i18n import tr

#: How long the speed chosen by a key is said in the picture's corner (ms).
SAY_MS = 1200
#: The rebindable actions of the player's tools: in the command palette only
#: where they apply (_player_tool_applies).
TOOL_ACTIONS = frozenset({"speed_slower", "speed_faster", "speed_normal"})


class _PlayerToolsMixin:
    def _player_tools_wire(self, p) -> None:
        """The player told what only the window knows (mw_build_detail)."""
        p.speed_lock = self._speed_lock_reason

    def _player_tool_applies(self, sid: str) -> bool:
        """Whether the player's tool *sid* (TOOL_ACTIONS) does something for
        what plays now - the command palette lists it only then."""
        if not self._player_up():
            return False
        p = self.player
        if sid.startswith("speed_"):
            return bool(p.speed_offered() and not p.speed_locked())
        return False

    # -- playback speed --------------------------------------------------------------

    def _speed_lock_reason(self) -> str:
        """Why the speed cannot be changed now: a room of Watch together keeps
        everyone in step."""
        return tr("speed_together") if getattr(self, "_together_room", None) is not None else ""

    def _shortcut_speed(self, direction: int) -> None:
        """A speed key: one step slower (< 0), faster (> 0) or normal (0) -
        for what has a length alone; said in the picture's corner."""
        if self._typing() or not self._player_up():
            return
        p = self.player
        if not p.speed_offered():
            return
        why = p.speed_locked()
        if why and direction != 0:
            p.show_number_entry(why, 3000)
            return
        got = p.speed_step(direction)
        if got is not None:
            words = tr("sc_speed_normal") if got == play_speed.NORMAL else p.speed_label(got)
            p.show_number_entry(words, SAY_MS)

    def _tv_speed_tile(self) -> tuple[bool, str, bool]:
        """TV mode's Speed tile: (shown, the words under it, may be pressed) -
        shown only where a speed is offered."""
        p = getattr(self, "player", None)
        if p is None or not p.speed_offered():
            return False, "", False
        why = p.speed_locked()
        if why:
            return True, why, False
        now = p.speed()
        return True, tr("opt_speed_normal") if now == play_speed.NORMAL else p.speed_label(now), True

    def _tv_speed_next(self) -> None:
        """OK on the tile: the next speed round the list."""
        p = getattr(self, "player", None)
        if p is not None and p.speed_offered() and not p.speed_locked():
            p.set_speed(play_speed.cycle(p.speed()))

    def _shortcut_speed_slower(self) -> None:
        self._shortcut_speed(-1)

    def _shortcut_speed_faster(self) -> None:
        self._shortcut_speed(1)

    def _shortcut_speed_normal(self) -> None:
        self._shortcut_speed(0)
