"""MainWindow mixin: wake the paired home server (core/server_wake.py).

What wakes it is learnt while the server answers at home - ``wake_learnt``
on the workers that ask it anyway (the pairing, its sources asked again,
Settings' status) - and kept with the pairing on the window's thread
(``_hs_wake_keep``: the same server alone). Where the server does not
answer and this computer can wake it - Settings > Home server's status,
the Home server entry in the source menu - "Wake the server" sends the
wake-up call (``_hs_wake``) on a thread of its own, then asks the server
every few seconds for two minutes at most whether it answers; the notices
show it while it waits (their Cancel ends the wait) and say in plain words
when it answers or that it did not. One at a time; ended with the pairing
(``_hs_wake_stop``). Never on the window's thread.
"""
from __future__ import annotations

import threading
from typing import Any, Callable

from PyQt6 import sip

from ..core.log import log
from ..core.workers import on_gui_thread
from ..i18n import tr
from .notices import hub_of

#: What ``_hs_wake`` tells its *done* beside server_wake's NOT_HOME and
#: NOT_SENT: it answers, it did not, a wake-up already under way, stopped.
AWAKE, NO_ANSWER, BUSY, STOPPED = "awake", "no_answer", "busy", "stopped"

_WORDS = {AWAKE: "hs_woke", NO_ANSWER: "hs_wake_no_answer", "not_home": "hs_wake_not_home",
          "not_sent": "hs_wake_not_sent", BUSY: "hs_waking"}


def wake_learnt(paired: Any) -> Any:
    """core/server_wake.learn on a worker: what wakes *paired*, or None."""
    if paired is None:
        return None
    from ..core import server_wake
    return server_wake.learn(paired)


def wake_words(outcome: str, name: str) -> str:
    """What a wake-up's *outcome* is said as ("" when stopped)."""
    key = _WORDS.get(outcome)
    return tr(key, name=name) if key else ""


class _HomeWakeMixin:
    """MainWindow mixin: Wake the server."""

    _hs_waking: tuple[Any, threading.Event] | None = None

    def _hs_wake_keep(self, paired: Any, wake: Any) -> None:
        """What a worker learnt kept with the pairing - only while it is
        still the pairing in place."""
        now = self._hs_paired()
        if wake is None or paired is None or now is None:
            return
        if not (now.sid == paired.sid == wake.sid):
            return
        from ..core import server_wake
        server_wake.keep(self.settings, wake)

    def _hs_wake_known(self, paired: Any) -> bool:
        """Whether this computer can wake *paired*: what does is kept."""
        if paired is None:
            return False
        from ..core import server_wake
        return server_wake.read(self.settings, paired) is not None

    def _hs_wake(self, paired: Any, done: Callable[[str], None] | None = None) -> None:
        """The wake-up call to *paired*, then the wait for its answer, off the
        window's thread; *done(outcome)* on the window's thread."""
        from ..core import server_wake

        def tell(outcome: str) -> None:
            if done is not None:
                try:
                    done(outcome)
                except Exception as e:  # noqa: BLE001 - a page gone meanwhile
                    log.debug("home server: a wake-up's end not shown: %s", e)

        if paired is None:
            return
        if self._hs_waking is not None:
            tell(BUSY)
            return
        wake = server_wake.read(self.settings, paired)
        if wake is None:
            tell(server_wake.NOT_SENT)
            return
        stop = threading.Event()
        self._hs_waking = (paired, stop)
        hub = hub_of(self)
        token = hub.start(tr("hs_waking", name=paired.name), key="hs_wake", kind="network",
                          mine=True, timeout_ms=int((server_wake.WAIT_S + 60) * 1000),
                          cancel=stop.set)

        def end(outcome: str) -> None:
            try:
                if sip.isdeleted(self):
                    return
            except TypeError:
                pass
            waking = self._hs_waking
            if waking is not None and waking[1] is stop:
                self._hs_waking = None
            if outcome == STOPPED:
                hub.cancel(token)
            elif outcome == AWAKE:
                hub.finish(token)
                hub.note(wake_words(AWAKE, paired.name))
                if self._hs_paired() == paired:
                    self._hs_sources_soon(force=True)
            elif outcome == NO_ANSWER:
                hub.fail(token, wake_words(outcome, paired.name), level="warning",
                         action=lambda: self._hs_wake(paired), action_label=tr("hs_wake"))
            else:
                hub.fail(token, wake_words(outcome, paired.name), level="warning")
            tell(outcome)

        def run() -> None:
            outcome = server_wake.NOT_SENT
            try:
                outcome = server_wake.send(wake)
                if outcome == server_wake.SENT:
                    if server_wake.wait_awake(paired, wake, stop):
                        outcome = AWAKE
                    else:
                        outcome = STOPPED if stop.is_set() else NO_ANSWER
            except Exception as e:  # noqa: BLE001 - said, never left running
                log.warning("home server: the wake-up call failed: %s", e)
            on_gui_thread(end, outcome)

        log.info("home server: waking it")
        threading.Thread(target=run, name="home-server-wake", daemon=True).start()

    def _hs_wake_stop(self) -> None:
        """A wake-up's wait ended (the pairing changed or forgotten)."""
        waking = self._hs_waking
        if waking is not None:
            waking[1].set()
