"""Standby and power off when done in the window (MainWindow mixin; what
starts and what powers off is core/standby.py and core/power_off.py).

**Close and keep recording** (File; not in the Flatpak, ``standby.available``):
``dopeiptv --server --standby`` started in the background (no console
window), its presence awaited among the recordings' claims
(core/rec_claims.py: ``server.alive``) for ``standby.WAIT_S`` at most, then
the window closes - and what records now is carried on to it as a closing
always carries it to a server that runs (ui/mw_rec_close.py). A server that
runs already takes it at once: nothing started. A server that did not come
up in time is ended and the window stays, saying so. Power off when done
chosen here goes with it (``--power-off-when-done``). Never while offline mode
is on: the server would go to the internet, and offline mode is the
window's alone.

**Power off when recordings are done** (File, checked while chosen): this
run's choice alone, never kept. Every ``power_off.LOOK_S`` while chosen,
nothing records, is due within half an hour, is saved as MP4, and nothing
plays (the player, a multiview cell, a cast): then the question - "Power
off now" or "Cancel" (Enter: Cancel) - for ``power_off.NOTICE_S``; no answer
by then powers off. Something that comes back meanwhile (a recording due
early) closes the question and keeps the choice. Cancel takes the choice
back. A command that fails is said, and the choice taken back. Never in a
kids profile."""
from __future__ import annotations

import time
from typing import Any

from PyQt6 import sip
from PyQt6.QtCore import QTimer
from PyQt6.QtGui import QAction

from ..core import offline, power_off, standby
from ..core.log import log
from ..i18n import tr
from . import message_box

#: How often the window looks for the standby server while it starts.
STANDBY_LOOK_MS = 250


class _StandbyMixin:
    """MainWindow mixin: standby and power off when done."""

    _standby_proc: Any = None
    _standby_timer: Any = None
    _standby_until = 0.0
    _power_off_on = False
    _power_off_timer: Any = None
    _power_off_asking = False

    # -- the menu -------------------------------------------------------------------------
    def _build_standby_actions(self) -> dict[str, QAction]:
        """File's two entries (mw_build): {"standby"?, "power_off"}."""
        out: dict[str, QAction] = {}
        if standby.available():
            act = QAction(tr("standby_menu"), self)
            act.triggered.connect(self._standby_close)
            self._standby_action = act
            out["standby"] = act
        off = QAction(tr("power_off_menu"), self)
        off.setCheckable(True)
        off.toggled.connect(self._power_off_toggled)
        self._power_off_action = off
        out["power_off"] = off
        return out

    # -- close and keep recording ---------------------------------------------------------
    def _standby_close(self) -> None:
        if self._standby_timer is not None:
            return                      # starting already
        if self._rec_close_server():
            log.info("standby: a server runs already - it records from now on")
            self._standby_done()
            return
        if offline.on():
            # The server would go to the internet: offline mode is this window's.
            message_box.information(self, tr("standby_title"), tr("standby_offline"))
            return
        argv = standby.server_argv()
        if self._power_off_on:
            argv.append("--power-off-when-done")
        try:
            self._standby_proc = standby.start(argv=argv)
        except OSError as e:
            log.warning("standby: the server not started: %s", e)
            message_box.warning(self, tr("standby_title"), tr("standby_failed"))
            return
        log.info("standby: the server started - waiting for it")
        self._standby_until = time.monotonic() + standby.WAIT_S
        self._flash_status(tr("standby_starting"), int(standby.WAIT_S * 1000))
        t = self._standby_timer = QTimer(self)
        t.setInterval(STANDBY_LOOK_MS)
        t.timeout.connect(self._standby_look)
        t.start()

    def _standby_look(self) -> None:
        proc = self._standby_proc
        if self._rec_close_server():
            self._standby_stop_timer()
            log.info("standby: the server runs - the window closes")
            self._standby_done()
            return
        ended = proc is not None and proc.poll() is not None
        if ended or time.monotonic() >= self._standby_until:
            self._standby_stop_timer()
            log.warning("standby: the server %s", "ended" if ended else "did not answer in time")
            if not ended:
                try:
                    proc.terminate()
                except Exception:
                    pass
            self._standby_proc = None
            message_box.warning(self, tr("standby_title"), tr("standby_failed"))

    def _standby_stop_timer(self) -> None:
        t, self._standby_timer = self._standby_timer, None
        if t is not None and not sip.isdeleted(t):
            t.stop()
            t.deleteLater()

    def _standby_done(self) -> None:
        """The window closes: the server carries on what records here, and
        the power off is the server's now."""
        self._power_off_set(False)
        self.close()

    # -- power off when done --------------------------------------------------------------
    def _power_off_toggled(self, on: bool) -> None:
        if bool(on) == self._power_off_on:
            return
        if on and self._profile_kids():
            self._power_off_set(False)
            return
        self._power_off_set(bool(on))
        if on:
            log.info("power off when done: on")
            self._flash_status(tr("power_off_on"))
            QTimer.singleShot(0, self._power_off_look)
        else:
            log.info("power off when done: off")

    def _power_off_set(self, on: bool) -> None:
        self._power_off_on = on
        act = getattr(self, "_power_off_action", None)
        if act is not None and act.isChecked() != on:
            act.setChecked(on)
        t = self._power_off_timer
        if on and t is None:
            t = self._power_off_timer = QTimer(self)
            t.setInterval(int(power_off.LOOK_S * 1000))
            t.timeout.connect(self._power_off_look)
            t.start()
        elif not on and t is not None:
            self._power_off_timer = None
            t.stop()
            t.deleteLater()

    def _power_off_plays(self) -> bool:
        """Whether anything plays here - the player, a multiview cell, a cast."""
        try:
            if self._stoppable():
                return True
            mv = getattr(self, "_multiview_win", None)
            if mv is not None and not sip.isdeleted(mv) and any(
                    getattr(c, "url", None) for c in getattr(mv, "cells", ())):
                return True
            runs = getattr(self, "_cast_runs", None)
            return bool(callable(runs) and runs())
        except Exception:
            log.debug("power off when done: what plays not told", exc_info=True)
            return True

    def _power_off_blocker(self) -> str:
        rec = getattr(self, "rec", None)
        try:
            saving = rec.saving() if rec is not None else 0
        except Exception:
            saving = 0
        return power_off.blocker(list(getattr(rec, "jobs", None) or []), time.time(),
                                 saving, self._power_off_plays())

    def _power_off_look(self) -> None:
        if not self._power_off_on or self._power_off_asking:
            return
        why = self._power_off_blocker()
        if why:
            log.debug("power off when done: waiting - %s", why)
            return
        self._power_off_asking = True
        until = time.time() + power_off.NOTICE_S
        try:
            idx = self._choice_dialog(
                tr("power_off_title"), tr("power_off_body").format(n=int(power_off.NOTICE_S)),
                [(tr("power_off_now"), "danger"), (tr("common_cancel"), "primary")],
                until=until, stay=lambda: self._power_off_on and not self._power_off_blocker())
        except Exception:
            log.warning("power off when done: the question not asked", exc_info=True)
            idx = 1
        finally:
            self._power_off_asking = False
        if not self._power_off_on:
            return
        if idx == 1:
            log.info("power off when done: cancelled")
            self._power_off_set(False)
            return
        why = self._power_off_blocker()
        if why:
            log.info("power off when done: put off - %s", why)
            return
        if idx is None and time.time() < until - 0.5:
            # Closed without an answer before its time: as Cancel.
            log.info("power off when done: the question closed - cancelled")
            self._power_off_set(False)
            return
        self._power_off_go()

    def _power_off_go(self) -> None:
        self._power_off_set(False)
        why = power_off.run()
        if why:
            log.warning("power off when done: the computer could not be powered off - %s", why)
            message_box.warning(self, tr("power_off_title"), tr("power_off_failed"))
            return
        log.info("power off when done: powering the computer off")
        self._close_forced = True
        self.close()
