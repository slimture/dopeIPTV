"""Rate dopeIPTV in the window (MainWindow mixin): Help's "Rate dopeIPTV…"
(the command palette lists it with the menu's), its window
(ui/review_dialog.py) and the send on a worker (core/review.py), and the
card that asks now and then (core/review_ask.py decides when).

The card - "Enjoying dopeIPTV?", short enough for the sidebar in every
language, with Rate dopeIPTV… - comes at most twice, ever, on this computer: the first
time ``review_ask.ASK_AFTER_S`` into a session once the copy was first
started two days before, the second a month after the first if no review
went. A light look every ``LOOK_MS`` from then: never while the first-run
guide is up or waits, a kids profile, private viewing, the demo, offline
mode, a modified build, another decision on the card, the tip's bright day,
the window minimised, or while the notices are held (full screen, TV mode,
the pop-out) - it waits for a better moment then. Nothing leaves the computer until the person
presses Send in the window, and the window is never a kids profile's.
"""

from __future__ import annotations

import time
from functools import partial

from PyQt6 import sip
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QAction

from ..core import build_check, offline, privacy, report
from ..core.log import log
from ..core.workers import run_async
from ..i18n import current_language, tr
from .notices import hub_of


class _ReviewMixin:
    """MainWindow mixin: Rate dopeIPTV."""

    #: How often the card's moment is looked for, once it may come.
    LOOK_MS = 60_000
    #: The first look, a while after the window is up: core/review.py and
    #: core/review_ask.py are read then, never on the start's own import
    #: chain (tests/test_perf_start.py).
    ARM_MS = 20_000
    #: The card's key (the notices' hub).
    ASK_KEY = "review_ask"

    _review_dlg = None
    _review_timer = None
    _review_arm_timer = None
    _review_up_at = 0.0

    # -- the menu entry ----------------------------------------------------------------

    def _build_review_action(self) -> QAction:
        """Help's Rate dopeIPTV… (app_menu places it beside Send feedback)."""
        act = QAction(tr("review_menu") + "…", self)
        act.triggered.connect(lambda *_a: self.open_review())
        self._review_action = act
        return act

    def _review_menu_state(self) -> None:
        """(Help's aboutToShow, the palette) Not a kids profile's."""
        act = getattr(self, "_review_action", None)
        if act is not None and not sip.isdeleted(act):
            act.setVisible(not self._profile_kids())

    # -- the window --------------------------------------------------------------------

    def open_review(self) -> None:
        if self._profile_kids():
            return
        dlg = self._review_dlg
        if dlg is not None and not sip.isdeleted(dlg):
            dlg.show()
            dlg.raise_()
            dlg.activateWindow()
            return
        hub_of(self).dismiss_key(self.ASK_KEY)
        from .review_dialog import ReviewDialog
        verdict = build_check.settled()
        can_send = verdict is None or verdict.kind != build_check.MODIFIED
        personal = self._review_personal()
        from ..core import review
        dlg = ReviewDialog(self, send=self._review_send,
                           scrub=partial(review.scrub, personal=personal), can_send=can_send)
        self._review_dlg = dlg
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        dlg.destroyed.connect(self._review_dlg_gone)
        dlg.open()

    def _review_dlg_gone(self, *_a) -> None:
        self._review_dlg = None

    def _review_personal(self) -> list:
        """The person's own values a review's words are scrubbed of: their
        sources' names, servers and logins (core/report.personal_values)."""
        store = getattr(self, "playlist_store", None)
        try:
            playlists = store.playlists() if store is not None else []
        except Exception:
            playlists = []
        return report.personal_values(playlists)

    def _review_send(self, stars: int, text: str, name: str, topics: tuple[str, ...]) -> None:
        """The window's Send: on a worker, the answer back to the window."""
        from ..core import review, review_ask
        dlg = self._review_dlg
        personal = self._review_personal()
        lang = current_language()

        def done(outcome) -> None:
            outcome = outcome if outcome in review.OUTCOMES else review.LATER
            if outcome == review.SENT:
                try:
                    review_ask.mark_sent(self.settings)
                except Exception:
                    log.debug("review: not marked as sent", exc_info=True)
                self._review_stop()
            if dlg is not None and not sip.isdeleted(dlg):
                dlg.finish(outcome)

        def failed(_err) -> None:
            if dlg is not None and not sip.isdeleted(dlg):
                dlg.finish(review.LATER)

        submit = partial(review.send, stars, text, name, personal=personal, lang=lang, topics=topics)
        run_async(self.pool, submit, done, failed)

    # -- the card that asks ------------------------------------------------------------

    def _review_arm_later(self) -> None:
        """From the end of the window's ``__init__``: the session's clock
        starts now, the first look ARM_MS later (_review_arm)."""
        self._review_up_at = time.monotonic()
        t = QTimer(self)
        t.setSingleShot(True)
        t.setInterval(self.ARM_MS)
        t.timeout.connect(self._review_arm)
        t.start()
        self._review_arm_timer = t

    def _review_arm(self) -> None:
        """A look for the card's moment, only while it could ever come."""
        from ..core import review_ask
        if not self._review_up_at:
            self._review_up_at = time.monotonic()
        try:
            state = review_ask.State.read(self.settings)
        except Exception:
            return
        if review_ask.due(state, time.time(), float(review_ask.ASK_AFTER_S)) == review_ask.NEVER:
            return
        t = QTimer(self)
        t.setSingleShot(False)
        t.setInterval(review_ask.ASK_AFTER_S * 1000)
        t.timeout.connect(self._review_tick)
        t.start()
        self._review_timer = t

    def _review_stop(self) -> None:
        t = self._review_timer
        if t is not None:
            t.stop()
            self._review_timer = None

    def _review_tick(self) -> None:
        from ..core import review_ask
        t = self._review_timer
        if t is not None and t.interval() != self.LOOK_MS:
            t.setInterval(self.LOOK_MS)
        try:
            state = review_ask.State.read(self.settings)
        except Exception:
            return
        now = time.time()
        due = review_ask.due(state, now, time.monotonic() - self._review_up_at)
        if due == review_ask.NEVER:
            self._review_stop()
            return
        if due != review_ask.ASK or self._review_quiet(now):
            return
        self._review_ask(now)

    def _review_quiet(self, now: float) -> bool:
        """Not now: a moment the card would be in the way or wrong."""
        from ..core import review_ask
        verdict = build_check.settled()
        if verdict is None:
            build_check.start()
            return True
        if verdict.kind == build_check.MODIFIED:
            self._review_stop()
            return True
        if not self.isVisible() or self.isMinimized():
            return True                 # nobody would see it now
        if offline.on() or privacy.private() or self._profile_kids():
            return True
        if getattr(self, "_demo_kept", None) is not None:
            return True
        if (getattr(self, "_welcome_waits", None) is not None or self._welcome_blocked()
                or self._welcome_due()):
            return True
        dlg = self._review_dlg
        if dlg is not None and not sip.isdeleted(dlg):
            return True
        hub = hub_of(self)
        if hub.held or self._notices_held() or hub.decisions():
            return True
        try:
            return review_ask.tip_bright(self.settings, now)
        except Exception:
            return True

    def _review_ask(self, now: float) -> None:
        from ..core import review_ask
        n = review_ask.asked(self.settings, now)
        log.info("review: asked (%d of %d)", n, review_ask.MOST)
        if n >= review_ask.MOST:
            self._review_stop()
        self._show_action_toast(tr("review_ask"), 0, self.open_review,
                                label=tr("review_menu") + "…", decide=True, key=self.ASK_KEY)
