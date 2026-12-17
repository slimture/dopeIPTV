"""What the player said while a stream started, in the log
(``StartSaidMixin``; core/player_said.py keeps and cleans it).

From each play() to its first picture the core sends its warnings and
errors (python-mpv's ``set_loglevel`` "warn"); once the picture comes,
nothing of it is kept and the core is quiet again. A start that never came
to one says what mpv said - as a file of it ends in an error, at the next
play() (the app's reconnect after a stall among them), at Stop, or
``LISTEN_MS`` after the load: the reason a channel did not play, which the
log never had (#78). One left for another stream or Stop within
``QUIET_S`` says nothing: a quick zap. Its addresses are their host and file ending alone; a
private start says only how many messages there were.

The core's log level is one for its every ear (``core_level``): this one's
"warn" while it listens, else "error" while a ClearKey stream
(media/key_watch.py) or the deinterlacing (EmbeddedPlayer._deint_ear)
listens, else "no". One callback per core, for start-file,
playback-restart, end-file and its messages, on mpv's event thread, keeps
no core: by its weakref, as every other ear of the player.
"""
from __future__ import annotations

import time
import weakref

from PyQt6.QtCore import QTimer

from ..core import player_said, privacy
from ..core.log import log

#: How long after the load a start is listened to at most.
LISTEN_MS = 30_000
#: A start left sooner than this for another stream, or Stop, says nothing:
#: the person moved on before it could have played (a quick zap).
QUIET_S = 8.0

#: mpv's events, as python-mpv numbers them.
START_FILE, END_FILE, LOG_MESSAGE, PLAYBACK_RESTART = 6, 7, 2, 21
#: Why a file ended (MPV_END_FILE_REASON_ERROR).
END_ERROR = 4


def core_level(player) -> str:
    """The level the player's core is to send its messages at, for every
    ear of it."""
    if getattr(player, "_said_loud", False):
        return player_said.LISTEN_LEVEL
    if getattr(player, "_kw_loud", False) or getattr(player, "_deint_loud", False):
        return "error"
    return "no"


class StartSaidMixin:
    """Mixed into EmbeddedPlayer, which declares ``_said_event`` (Qt needs
    signals on the class)."""

    _said: player_said.Heard | None = None
    _said_core = None
    _said_loud = False
    _said_gen = 0

    def _said_init(self) -> None:
        self._said_event.connect(self._said_on_event)

    def _said_arm(self, core) -> None:
        """This play()'s start listened to, before its load - the one before
        said first if it never came to a picture."""
        self._said_end(left=True)
        if core is None or not self._said_hook(core):
            return
        self._said_gen += 1
        gen = self._said_gen
        self._said = player_said.Heard(gen, private=privacy.withheld(),
                                       since=time.monotonic())
        self._said_loud = True
        try:
            core.set_loglevel(core_level(self))
        except Exception as e:
            log.debug("player: the core's warnings not asked for: %s", e)
            self._said, self._said_loud = None, False
            return
        QTimer.singleShot(LISTEN_MS, lambda g=gen: self._said_end(g))

    def _said_hook(self, core) -> bool:
        """One callback on *core* for its start, first picture, end and
        messages."""
        ref = self._said_core
        if ref is not None and ref() is core:
            return True
        me = weakref.ref(self)

        def on_event(event) -> None:                    # mpv's event thread
            player = me()
            heard = getattr(player, "_said", None) if player is not None else None
            if heard is None:
                return
            try:
                eid = event.event_id.value
                if eid == LOG_MESSAGE:
                    data = event.data
                    heard.feed(data.level, data.prefix, data.text)
                    return
                if eid == START_FILE:
                    heard.started()
                    return
                if eid == PLAYBACK_RESTART:
                    if not heard.picture():
                        return
                    tell = -heard.gen - 1               # pictured: quiet again
                elif eid == END_FILE and event.data.reason == END_ERROR:
                    tell = heard.gen                    # a file of it failed: said
                else:
                    return
            except Exception:
                return
            try:
                player._said_event.emit(tell)
            except (RuntimeError, AttributeError):
                pass

        try:
            core.event_callback("start-file", "playback-restart", "end-file",
                                "log-message")(on_event)
        except Exception as e:
            log.debug("player: the core's warnings not listened to: %s", e)
            return False
        self._said_core = weakref.ref(core)
        return True

    def _said_on_event(self, gen: int) -> None:
        """(the window's thread) A file of start *gen* failed - what it said
        so far goes in the log; or, as -gen-1, it came to its picture."""
        if gen < 0:
            heard = self._said
            if heard is not None and heard.gen == -gen - 1:
                self._said = None
                self._said_quiet()
            return
        heard = self._said
        if heard is not None and heard.gen == gen:
            self._said_tell(heard)

    def _said_tell(self, heard: player_said.Heard) -> None:
        said = heard.take(private=privacy.withheld())
        if not said:
            return
        if said.lines:
            log.info("player: the stream did not start - mpv said:")
            for line in said.lines:
                log.info("player:   %s", line)
        if said.more:
            log.info("player:   and %d more", said.more)
        if said.withheld:
            log.info("player: the stream did not start - %d messages from mpv, "
                     "not kept: it played privately", said.withheld)

    def _said_end(self, gen: int | None = None, left: bool = False) -> None:
        """The start listened to (*gen*'s, or whichever) over: what it said
        goes in the log if it never came to a picture - unless it was *left*
        for another stream or Stop within QUIET_S; the core quiet again."""
        heard = self._said
        if heard is None or (gen is not None and heard.gen != gen):
            return
        self._said = None
        if not left or time.monotonic() - heard.since >= QUIET_S:
            self._said_tell(heard)
        self._said_quiet()

    def _said_quiet(self) -> None:
        if not self._said_loud:
            return
        self._said_loud = False
        ref = self._said_core
        core = ref() if ref is not None else None
        if core is None:
            return
        try:
            core.set_loglevel(core_level(self))
        except Exception as e:
            log.debug("player: the core not made quiet: %s", e)

    def _said_stop(self) -> None:
        """Stop: the start listened to said, if it never had a picture."""
        self._said_end(left=True)
