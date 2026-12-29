"""The player's ear for a ClearKey key that does not fit (``KeyWatchMixin``;
core/key_check.py).

Only for a stream with ClearKey keys - straight from its server with its
keys, or the rewind buffer the app decrypted it into - does the core send
its error messages (``set_loglevel`` "error", back to "no" ``ARMED_MAX_MS``
after the load, at the next stream and at Stop): nothing else is listened to
for it, and nothing of a message is kept (every start's own warnings until its
first picture are media/start_said.py's, which asks the core for "warn"
meanwhile - ``core_level`` says the one level for every ear). One callback
per core hands them on from the core's event thread; the verdict comes to the
window's thread as ``keys_wrong`` - the window stops the stream and says its
keys do not fit (ui/mw_stream_extras.py).
"""
from __future__ import annotations

import weakref

from PyQt6.QtCore import QTimer

from ..core import key_check, stream_extras
from ..core.log import log
from ..core.privacy import url_for_log
from .start_said import core_level

#: How long after the load the core is listened to at most.
ARMED_MAX_MS = 45_000


class KeyWatchMixin:
    """Mixed into EmbeddedPlayer, which declares ``_kw_wrong`` and
    ``keys_wrong`` (Qt needs signals on the class)."""

    #: Which play() is listened to.
    _kw_gen: int | None = None
    _kw_core = None
    _kw_loud = False

    def _kw_init(self) -> None:
        self._kw_wrong.connect(self._kw_on_wrong)

    def _kw_arm(self, core, url: str) -> None:
        """This play()'s stream listened to if it has ClearKey keys, else
        nothing listened to (the last stream's ear taken away)."""
        self._kw_gen = None
        extras = stream_extras.of(url)
        if extras is None or not extras.encrypted or not stream_extras.keys_for(url, extras):
            self._kw_unlocked(core, False)
            self._kw_quiet(core)
            return
        self._kw_unlocked(core, True)
        if not self._kw_hook(core):
            return
        gen = getattr(self, "_play_gen", 0)
        self._kw_loud = True
        try:
            core.set_loglevel(core_level(self))
        except Exception as e:
            self._kw_loud = False
            log.debug("clearkey: the core's errors not asked for: %s", e)
            return
        self._kw_gen = gen
        QTimer.singleShot(ARMED_MAX_MS, lambda g=gen: self._kw_end(g))

    @staticmethod
    def _kw_unlocked(core, on: bool) -> None:
        """*core* told whether what plays came through keys: in the rewind
        buffer it is unlocked already, and the core has none to doubt."""
        try:
            core.came_unlocked(on)
        except Exception as e:
            log.debug("clearkey: the core not told of the keys: %s", e)

    def _kw_hook(self, core) -> bool:
        """One callback on *core* for its messages."""
        ref = self._kw_core
        if ref is not None and ref() is core:
            return True
        self._kw_core = weakref.ref(core)
        me = weakref.ref(self)

        def on_event(event) -> None:                    # the core's event thread
            player = me()
            gen = getattr(player, "_kw_gen", None) if player is not None else None
            try:
                if gen is not None and key_check.said_outright(str(event.data.prefix), str(event.data.text)):
                    player._kw_wrong.emit(gen)
            except (RuntimeError, AttributeError):
                pass

        try:
            core.event_callback("log-message")(on_event)
        except Exception as e:
            log.debug("clearkey: the core's errors not listened to: %s", e)
            return False
        return True

    def _kw_quiet(self, core=None) -> None:
        """The core sends no messages any more."""
        if not self._kw_loud:
            return
        self._kw_loud = False
        ref = self._kw_core
        core = core if core is not None else (ref() if ref is not None else None)
        if core is None:
            return
        try:
            # A start may hear its warnings still (media/start_said.py).
            core.set_loglevel(core_level(self))
        except Exception as e:
            log.debug("clearkey: the core not made quiet: %s", e)

    def _kw_end(self, gen: int) -> None:
        """Play() *gen*'s ear taken away - nothing for a later stream's."""
        if self._kw_gen is None or self._kw_gen != gen:
            return
        self._kw_gen = None
        self._kw_quiet()

    def _kw_stop(self) -> None:
        """Stop: nothing listened to."""
        self._kw_gen = None
        self._kw_quiet()

    def _kw_on_wrong(self, gen: int) -> None:
        """(the window's thread) The key of play() *gen* does not fit."""
        if self._kw_gen is None or self._kw_gen != gen or gen != getattr(self, "_play_gen", 0):
            return
        self._kw_end(gen)
        log.warning("clearkey: %s - its key does not fit",
                    url_for_log(getattr(self, "current_url", "") or ""))
        self.keys_wrong.emit()
