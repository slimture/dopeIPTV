"""The player's ear for a ClearKey key that does not fit (``KeyWatchMixin``;
core/key_check.py judges).

Only while a stream with ClearKey keys starts - straight from its server
with its keys, or the rewind buffer the app's own ffmpeg decrypted it into
- does the core send its error messages (python-mpv's ``set_loglevel``
"error", back to "no" after ``key_check.WINDOW_S``, at the next stream and
at Stop): nothing else is listened to for it, and nothing of a message is
kept but its level and who said it (every start's own warnings until its
first picture are media/start_said.py's, which asks the core for "warn"
meanwhile - ``core_level`` says the one level for every ear). One callback per core, for its
playback-restart and its messages, hands them on from mpv's event thread;
the verdict comes to the window's thread as ``keys_wrong`` - the window
stops the stream and says its keys do not fit (ui/mw_stream_extras.py).
"""
from __future__ import annotations

import time
import weakref

from PyQt6.QtCore import QTimer

from ..core import key_check, stream_extras
from ..core.log import log
from ..core.privacy import url_for_log
from .start_said import core_level

#: How long after the load the core is listened to at most, the first
#: picture not come (a stream that never starts says why by itself).
ARMED_MAX_MS = 45_000


class KeyWatchMixin:
    """Mixed into EmbeddedPlayer, which declares ``_kw_wrong`` and
    ``keys_wrong`` (Qt needs signals on the class)."""

    _kw_watch: key_check.Watch | None = None
    _kw_core = None
    _kw_loud = False

    def _kw_init(self) -> None:
        self._kw_wrong.connect(self._kw_on_wrong)

    def _kw_arm(self, core, url: str) -> None:
        """This play()'s stream listened to if it has ClearKey keys, else
        nothing listened to (the last stream's ear taken away)."""
        self._kw_watch = None
        extras = stream_extras.of(url)
        if extras is None or not extras.encrypted or not stream_extras.keys_for(url, extras):
            self._kw_quiet(core)
            return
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
        self._kw_watch = key_check.Watch(gen)
        QTimer.singleShot(ARMED_MAX_MS, lambda g=gen: self._kw_end(g))

    def _kw_hook(self, core) -> bool:
        """One callback on *core* for its playback-restart and messages."""
        ref = self._kw_core
        if ref is not None and ref() is core:
            return True
        self._kw_core = weakref.ref(core)
        me = weakref.ref(self)

        def on_event(event) -> None:                    # mpv's event thread
            player = me()
            watch = getattr(player, "_kw_watch", None) if player is not None else None
            if watch is None:
                return
            now = time.monotonic()
            try:
                if event.event_id.value == 21:          # MpvEventID.PLAYBACK_RESTART
                    watch.begin(now)
                    return
                data = event.data
                said = watch.feed(str(data.level), str(data.prefix), now)
                if key_check.said_outright(str(data.prefix), str(data.text)):
                    said, watch.said = not watch.said, True
            except Exception:
                return
            if said:
                try:
                    player._kw_wrong.emit(watch.gen)
                except (RuntimeError, AttributeError):
                    pass
            elif watch.past(now):
                try:
                    player._kw_wrong.emit(-watch.gen - 1)       # over: quiet again
                except (RuntimeError, AttributeError):
                    pass

        try:
            core.event_callback("playback-restart", "log-message")(on_event)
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
            # Deinterlacing hears the core's errors too (EmbeddedPlayer's
            # _deint_ear), and a start its warnings (media/start_said.py):
            # it stays at their level then.
            core.set_loglevel(core_level(self))
        except Exception as e:
            log.debug("clearkey: the core not made quiet: %s", e)

    def _kw_end(self, gen: int) -> None:
        """Play() *gen*'s ear taken away - nothing for a later stream's."""
        watch = self._kw_watch
        if watch is None or watch.gen != gen:
            return
        self._kw_watch = None
        self._kw_quiet()

    def _kw_stop(self) -> None:
        """Stop: nothing listened to."""
        self._kw_watch = None
        self._kw_quiet()

    def _kw_on_wrong(self, gen: int) -> None:
        """(the window's thread) The decoders' verdict for play() *gen* - or,
        as -gen-1, its window past with none."""
        if gen < 0:
            self._kw_end(-gen - 1)
            return
        watch = self._kw_watch
        if watch is None or watch.gen != gen or gen != getattr(self, "_play_gen", 0):
            return
        self._kw_end(gen)
        log.warning("clearkey: %s - its decoders said %d errors in %d seconds: its key does "
                    "not fit", url_for_log(getattr(self, "current_url", "") or ""),
                    watch.count, len(watch.seconds))
        self.keys_wrong.emit()
