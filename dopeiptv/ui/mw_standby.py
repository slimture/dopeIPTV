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

import sys
import threading
import time
from typing import Any

from PyQt6 import sip
from PyQt6.QtCore import QTimer
from PyQt6.QtGui import QAction

from ..core import offline, power_off, rec_claims, standby
from ..core.log import log
from ..core.workers import on_gui_thread
from ..i18n import tr
from . import message_box

#: How often the window looks for the standby server while it starts.
STANDBY_LOOK_MS = 250
#: Server mode's own server stopped for standby: its port waited for this
#: long at most, a look this often - never on the window's thread.
STANDBY_PORT_WAIT_S = 3.0
STANDBY_PORT_LOOK_MS = 50
#: Server mode's own server, its port held by a standby server that ends:
#: tried again this often, this many times.
STANDBY_RETRY_MS = 10_000
STANDBY_RETRIES = 18
#: How often a standby server left to finish its recording is looked at.
STANDBY_KEPT_LOOK_MS = 10_000
#: How long a server that runs is given to take the power off asked of it.
POWER_HAND_WAIT_S = 10.0


class _StandbyMixin:
    """MainWindow mixin: standby and power off when done."""

    _standby_proc: Any = None
    _standby_kept_timer: Any = None
    _standby_timer: Any = None
    _standby_until = 0.0
    _power_off_on = False
    _power_off_timer: Any = None
    _power_off_asking = False
    #: The end of the last recording listed as the choice was made.
    _power_off_until: float | None = None
    #: The window's own server (server mode) stopped for standby: started
    #: again if standby does not come up.
    _standby_paused_server = False
    _standby_retries = 0

    # -- the menu -------------------------------------------------------------------------
    def _build_standby_actions(self) -> dict[str, QAction]:
        """File's two entries (mw_build): {"standby"?, "power_off"}."""
        out: dict[str, QAction] = {}
        if standby.available():
            act = QAction(tr("standby_menu"), self)
            act.triggered.connect(self._standby_close)
            self._standby_action = act
            out["standby"] = act
        if power_off.available():
            off = QAction(tr("power_off_menu"), self)
            off.setCheckable(True)
            off.toggled.connect(self._power_off_toggled)
            self._power_off_action = off
            out["power_off"] = off
        return out

    def _standby_menu_state(self) -> None:
        """(File's aboutToShow) Power off when done is not a kids profile's."""
        act = getattr(self, "_power_off_action", None)
        if act is not None:
            act.setVisible(not self._profile_kids())

    # -- close and keep recording ---------------------------------------------------------
    def _standby_close(self) -> None:
        if self._standby_timer is not None:
            return                      # starting already
        if self._rec_close_server():
            log.info("standby: a server runs already - it records from now on")
            if self._power_off_on:
                self._power_off_hand_over()     # the window closes once it took it
                return
            self._standby_done()
            return
        if offline.on():
            # The server would go to the internet: offline mode is this window's.
            message_box.information(self, tr("standby_title"), tr("standby_offline"))
            return
        if self._standby_pause_server():
            return                      # its port free first: _standby_launch then
        self._standby_launch()

    # -- the power off handed to a server that runs already -------------------------------
    def _power_off_hand_over(self) -> None:
        """Power off when done is chosen and a server runs already: it is
        asked to do it (core/rec_claims.ask_power_off, answered by it within a
        second or so). The window closes only once it says it took it
        (power_off_answer); one that refuses it or does not answer
        - an older server, one that cannot power off - leaves the window
        open, the choice still its own, and says so."""
        claims = getattr(getattr(self, "rec", None), "claims", None)
        try:
            claims.ask_power_off()
        except Exception as e:
            log.warning("power off when done: the server not asked: %s", e)
            self._power_off_not_handed()
            return
        self._standby_until = time.monotonic() + POWER_HAND_WAIT_S
        t = self._standby_timer = QTimer(self)
        t.setInterval(STANDBY_LOOK_MS)
        t.timeout.connect(self._power_off_hand_look)
        t.start()

    def _power_off_hand_look(self) -> None:
        claims = getattr(getattr(self, "rec", None), "claims", None)
        try:
            said = str(claims.power_off_answer())
        except Exception:
            said = ""
        if said == rec_claims.POWER_TAKEN:
            self._standby_stop_timer()
            try:
                claims.drop_power_off()     # its answer read: nothing left there
            except Exception:
                pass
            log.info("power off when done: the server took it - the window closes")
            self._standby_done()
        elif said or time.monotonic() >= self._standby_until or not self._rec_close_server():
            # Refused, or no answer in time: an ask merely gone is no "taken".
            self._standby_stop_timer()
            try:
                claims.drop_power_off()
            except Exception:
                pass
            log.warning("power off when done: the server %s - the window stays",
                        "refused it" if said else "did not take it")
            self._power_off_not_handed()

    def _power_off_not_handed(self) -> None:
        message_box.warning(self, tr("power_off_title"), tr("power_off_not_taken"))

    def _standby_launch(self) -> None:
        argv = standby.server_argv()
        if self._power_off_on:
            argv.append("--power-off-when-done")
        try:
            self._standby_proc = standby.start(argv=argv)
        except OSError as e:
            log.warning("standby: the server not started: %s", e)
            self._standby_failed()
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
            self._standby_failed()

    def _standby_failed(self) -> None:
        self._standby_resume_server()
        message_box.warning(self, tr("standby_title"), tr("standby_failed"))

    # -- server mode beside standby (mw_server) -------------------------------------------
    def _standby_pause_server(self) -> bool:
        """Server mode's own server stopped before standby starts: the
        standby server is server mode then, on the same port. True while its
        port is still being let go - _standby_launch follows once it is (a
        look every STANDBY_PORT_LOOK_MS, never a wait on this thread). One
        still to start (mw_server's ``_server_start_later``) is called off."""
        if getattr(self, "_home", None) is None and not getattr(self, "_home_start_since", 0.0):
            return False
        log.info("standby: server mode's server stopped for the standby server")
        self._server_stop()
        self._standby_paused_server = True
        stopping = getattr(self, "_home_stopping", None)
        if stopping is None or not stopping.is_alive():
            return False
        self._standby_until = time.monotonic() + STANDBY_PORT_WAIT_S
        t = self._standby_timer = QTimer(self)
        t.setInterval(STANDBY_PORT_LOOK_MS)
        t.timeout.connect(self._standby_port_look)
        t.start()
        return True

    def _standby_port_look(self) -> None:
        stopping = getattr(self, "_home_stopping", None)
        if stopping is not None and stopping.is_alive() \
                and time.monotonic() < self._standby_until:
            return
        self._standby_stop_timer()
        self._standby_launch()

    def _standby_resume_server(self) -> None:
        if self._standby_paused_server:
            self._standby_paused_server = False
            self._server_apply()

    def _standby_holds_port(self) -> bool:
        """(mw_server, its port in use) Whether a standby server holds it -
        it ends by itself now that a window runs (core/standby.Lifetime): the
        window's server tries again in a moment instead of asking. A server
        the person runs themselves (not a standby one) is asked about at
        once."""
        if not self._standby_server_runs() or self._standby_retries >= STANDBY_RETRIES:
            self._standby_retries = 0
            return False
        self._standby_retries += 1
        QTimer.singleShot(STANDBY_RETRY_MS, self._standby_retry_server)
        return True

    def _standby_server_runs(self) -> bool:
        """Whether a ``dopeiptv --server --standby`` runs: its presence says
        it is one (core/rec_claims.standby_present)."""
        rec = getattr(self, "rec", None)
        claims = getattr(rec, "claims", None)
        if claims is None or getattr(rec, "_no_claims", ""):
            return False
        try:
            return bool(claims.standby_present())
        except Exception as e:
            log.debug("standby: whether a standby server runs not known: %s", e)
            return False

    def _standby_retry_server(self) -> None:
        if getattr(self, "_home", None) is None:
            self._server_apply()

    def _standby_stop_timer(self) -> None:
        t, self._standby_timer = self._standby_timer, None
        if t is not None and not sip.isdeleted(t):
            t.stop()
            t.deleteLater()

    def _standby_done(self) -> None:
        """The window closes: the server carries on what records here, and
        the power off is the server's now."""
        chosen = self._power_off_on
        self._power_off_set(False)
        if self.close() is False:
            self._standby_kept_open(chosen)

    # -- the window stays after all ("Keep dopeIPTV open") --------------------------------
    def _standby_kept_open(self, power_off_chosen: bool = False) -> None:
        """The closing was turned down - the question about the recordings
        answered Keep dopeIPTV open: the window is the recorder again. Its
        power off choice is its own again, the standby server it started is
        ended (it has nothing to stand in for; it never ends by itself while
        this window is there) and server mode's own server started again.
        One that records already is left to finish - said, and looked at
        again every STANDBY_KEPT_LOOK_MS. A server the person runs
        themselves is never touched."""
        if power_off_chosen and not self._power_off_on and not self._profile_kids():
            self._power_off_set(True)
        if self._standby_proc is None:
            return
        if self._standby_kept_look():
            return
        self._flash_status(tr("standby_still_records"), 8000)
        t = self._standby_kept_timer = QTimer(self)
        t.setInterval(STANDBY_KEPT_LOOK_MS)
        t.timeout.connect(self._standby_kept_look)
        t.start()

    def _standby_kept_look(self) -> bool:
        """The standby server this window started, ended unless it records:
        True once it is gone (server mode's own server asked for again)."""
        proc = self._standby_proc
        if proc is not None and proc.poll() is None:
            if self._standby_records():
                return False
            log.info("standby: the window stays open - the standby server it started is ended")
            try:
                proc.terminate()
            except Exception as e:
                log.debug("standby: the server not ended: %s", e)
        self._standby_proc = None
        t, self._standby_kept_timer = self._standby_kept_timer, None
        if t is not None and not sip.isdeleted(t):
            t.stop()
            t.deleteLater()
        self._standby_resume_server()
        return True

    def _standby_records(self) -> bool:
        """Whether a server records something now (its claims) - not known
        counts as recording: never ended under one."""
        claims = getattr(getattr(self, "rec", None), "claims", None)
        if claims is None:
            return False
        try:
            return any(c.who == rec_claims.SERVER and c.state == rec_claims.RECORDING
                       and not c.job.startswith("mp4:") for c in claims.others())
        except Exception as e:
            log.debug("standby: whether the server records not known: %s", e)
            return True

    # -- power off when done --------------------------------------------------------------
    def _power_off_toggled(self, on: bool) -> None:
        if bool(on) == self._power_off_on:
            return
        if on and self._profile_kids():
            self._power_off_set(False)
            return
        self._power_off_set(bool(on))
        if on:
            rec = getattr(self, "rec", None)
            self._power_off_until = power_off.last_end(
                list(getattr(rec, "jobs", None) or []), time.time())
            log.info("power off when done: on")
            self._flash_status(tr("power_off_on"))
            if sys.platform == "darwin":
                self._power_off_ask_consent()
            else:
                QTimer.singleShot(0, self._power_off_look)
        else:
            log.info("power off when done: off")

    def _power_off_ask_consent(self) -> None:
        """macOS: its consent to System Events asked now, while the person is
        here - not at night (core/power_off.consent, off this thread)."""
        def ask() -> None:
            why = power_off.consent()
            on_gui_thread(self._power_off_consent_said, why)
        threading.Thread(target=ask, name="power-off-consent", daemon=True).start()

    def _power_off_consent_said(self, why: str) -> None:
        if sip.isdeleted(self) or not self._power_off_on:
            return
        if why:
            log.warning("power off when done: macOS did not allow it - %s", why)
            self._power_off_set(False)
            message_box.warning(self, tr("power_off_title"), tr("power_off_consent"))
            return
        self._power_off_look()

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
        """Whether anything plays here - the player, a multiview cell, a cast -
        or a device watches through server mode (the standby server counts
        that too: services/server_recorder.power_off_blocker)."""
        try:
            if self._stoppable():
                return True
            mv = getattr(self, "_multiview_win", None)
            if mv is not None and not sip.isdeleted(mv) and any(
                    getattr(c, "url", None) for c in getattr(mv, "cells", ())):
                return True
            runs = getattr(self, "_cast_runs", None)
            if callable(runs) and runs():
                return True
            home = getattr(self, "_home", None)
            return bool(home is not None and home.restream.in_use())
        except Exception:
            log.debug("power off when done: what plays not told", exc_info=True)
            return True

    def _power_off_blocker(self) -> str:
        rec = getattr(self, "rec", None)
        try:
            saving = rec.saving() if rec is not None else 0
            after = rec.after_running(power_off.AFTER_WAIT_S) if rec is not None else 0
        except Exception:
            saving = after = 0
        try:
            look = getattr(rec, "analysing", None)
            analysing = look() if callable(look) else 0
        except Exception:
            analysing = 0
        return power_off.blocker(list(getattr(rec, "jobs", None) or []), time.time(),
                                 saving, self._power_off_plays(),
                                 until=self._power_off_until, after=after,
                                 analysing=analysing)

    def _power_off_hold(self, on: bool) -> None:
        """comskip starts nothing new while the power off's notice is up
        (core/comskip.py's hold)."""
        hold = getattr(getattr(self, "rec", None), "hold_analysis", None)
        if callable(hold):
            hold(on)

    def _power_off_look(self) -> None:
        if not self._power_off_on or self._power_off_asking:
            return
        why = self._power_off_blocker()
        if why:
            log.debug("power off when done: waiting - %s", why)
            return
        self._power_off_asking = True
        self._power_off_hold(True)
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
            self._power_off_hold(False)
            return
        if idx == 1:
            log.info("power off when done: cancelled")
            self._power_off_hold(False)
            self._power_off_set(False)
            return
        why = self._power_off_blocker()
        if why:
            log.info("power off when done: put off - %s", why)
            self._power_off_hold(False)
            return
        if idx is None and time.time() < until - 0.5:
            # Closed without an answer before its time: as Cancel.
            log.info("power off when done: the question closed - cancelled")
            self._power_off_hold(False)
            self._power_off_set(False)
            return
        self._power_off_go()

    def _power_off_go(self) -> None:
        self._power_off_set(False)
        why = power_off.run()
        if why:
            self._power_off_hold(False)
            log.warning("power off when done: the computer could not be powered off - %s", why)
            message_box.warning(self, tr("power_off_title"), tr("power_off_failed"))
            return
        log.info("power off when done: powering the computer off")
        self._close_forced = True
        self.close()
