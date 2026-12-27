"""The person's own player settings (core/own_settings.py) onto the player.

``OwnPlayer`` is dopeplayer's Player with one thing more. What the app sets
goes through ``set`` as before and is remembered; as a stream opens, the
person's settings for it are laid over that, and what the last stream had is
put back. While it plays, the app setting the same value again changes
nothing - but another value is the person's hand on a control: it counts
until the next stream.

A setting the player refuses is said in the log and left out. It never stops
a stream from opening.

The window says what the text is (``install``) and what plays (``now_plays``);
both may be called from any thread. The player's own calls are made on its
core's work thread, never on the window's.
"""
from __future__ import annotations

import threading
import weakref
from typing import Any, Callable

import dopeplayer

from ..core import own_settings
from ..core.log import log

_settings = own_settings.Settings()
_now: own_settings.Playing | None = None
_main: Callable[[], Any] = lambda: None
_players: weakref.WeakSet[OwnPlayer] = weakref.WeakSet()
_listed = threading.Lock()
#: The person's settings that a player here did not take: it is older than
#: the app. Said on the settings' page.
refused: set[str] = set()


class OwnPlayer(dopeplayer.Player):
    def __init__(self, device: str | None = None, core: Any = None) -> None:
        self._guard = threading.RLock()
        self._usual: dict[str, str] = {}        # what the app set last
        self._over: dict[str, str] = {}         # ours in force
        self._script: dict[str, str] = {}       # a script's, for this stream
        self._core = weakref.ref(core) if core is not None else lambda: None
        super().__init__(device)
        with _listed:
            _players.add(self)

    def set(self, name: str, value: Any) -> None:
        if name not in own_settings.CHOICES:
            super().set(name, value)
            return
        value = str(value)
        with self._guard:
            known = self._usual.get(name, value)
            self._usual[name] = value
            if name in self._over and known == value:
                return
            self._over.pop(name, None)
            super().set(name, value)

    def open(self, address: str, *sound: Any) -> None:
        with self._guard:
            self._script.clear()
            self._lay()
        super().open(address, *sound)

    def value(self, name: str) -> str:
        """What *name* is now, the person's or the app's."""
        with self._guard:
            return self._over.get(name) or self._usual.get(name, "")

    def follow(self) -> None:
        """The settings changed while it plays."""
        with self._guard:
            self._lay()

    def let_go(self, name: str) -> None:
        """The person's hand is on *name*'s control: ours goes until the next
        stream, also where the control is put to what the app had anyway."""
        with self._guard:
            if self._over.pop(name, None) is not None:
                self._script.pop(name, None)
                self._give(name, self._usual.get(name, ""))

    def script(self, name: str, value: str | None) -> None:
        """A script's setting until the next stream; None takes it back."""
        with self._guard:
            if value is None:
                self._script.pop(name, None)
            else:
                self._script[name] = value
            self._lay()

    def _lay(self) -> None:
        core = self._core()
        want = _settings.of(_now if core is not None and core is _main() else None)
        want = {**want, **self._script}
        for name in self._over.keys() - want.keys():
            del self._over[name]
            self._give(name, self._usual.get(name, ""))
        for name, value in want.items():
            if self._over.get(name) != value and self._give(name, value):
                self._over[name] = value

    def _give(self, name: str, value: str) -> bool:
        try:
            super().set(name, value)
            return True
        except ValueError:
            refused.add(name)
            log.warning("own settings: this player did not take %s - it may be older than the app", name)
            return False


def main_core(core: Callable[[], Any]) -> None:
    """*core*() is the window's player, whose stream ``now_plays`` tells of."""
    global _main
    _main = core


def now_plays(now: own_settings.Playing) -> None:
    global _now
    _now = now


def install(text: str) -> own_settings.Settings:
    """*text* counts from now on, on what plays too. Its reading."""
    global _settings
    _settings = own_settings.parse(text)
    refused.clear()
    for player in _all():
        _on_work(player, player.follow)
    return _settings


def script(name: str, value: str | None) -> None:
    """A script's setting on the window's player."""
    core = _main()
    for player in _all():
        if core is not None and player._core() is core:
            _on_work(player, lambda p=player: p.script(name, value))


def _all() -> list[OwnPlayer]:
    with _listed:
        return list(_players)


def _on_work(player: OwnPlayer, job: Callable[[], None]) -> None:
    core = player._core()
    if core is not None and not core._closed:
        core._todo.put(lambda: job() if core._player is player else None)
