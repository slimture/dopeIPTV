"""Move the picture between paired desktops without leaving the shared stream."""
from __future__ import annotations

from typing import Any

from PyQt6 import sip
from PyQt6.QtCore import QTimer

from ..i18n import tr


class _HomeControlsMixin:
    _hs_next_action: tuple | None = None
    _hs_controls: Any = None
    _hs_screen_busy = False

    def _hs_controls_clear(self) -> None:
        if self._hs_controls is not None and not sip.isdeleted(self._hs_controls):
            self._hs_controls.hide()
        self._hs_screen_busy = False

    def _hs_controls_allowed(self, live: Any, p: Any) -> bool:
        from ..core import privacy
        return bool(live and live is self._hsw_cur and p and p.may("control")
                    and self._hs_join_source(p) == live.source and not self._offline()
                    and self._hsw_owns_player() and not live.private
                    and not privacy.playback_private("live", live.key.removeprefix("live:"))
                    and (live.follow == "host" or live.solo))

    def _hs_player_controls(self, live: Any, plan: Any) -> None:
        """A transfer starts with a successful Join. Only then can it stop
        the server player. The existing session keeps the buffer alive."""
        p = self._hs_paired()
        if not (p and p.may("control") and (live.follow == "host" or live.solo)):
            return
        live.control = plan.after_join == "control"
        stamp = self._hsw_stamp()

        def ready() -> None:
            if (self._hsw_same(stamp) and p == self._hs_paired()
                    and self._hs_controls_allowed(live, p)):
                self._hs_controls_draw(live)
                if plan.after_join == "solo":
                    self._hs_screen_toggle()
        # The player's hook runs before it adopts its new buffer and URL.
        QTimer.singleShot(0, ready)

    def _hs_controls_draw(self, live: Any) -> None:
        if not self._hs_controls_allowed(live, self._hs_paired()):
            self._hs_controls_clear()
            return
        from .server_activity import ServerControls
        from .theme import P
        if self._hs_controls is None:
            bar = self._hs_controls = ServerControls()
            self._info_scroll.widget().layout().insertWidget(0, bar)
            bar.button.clicked.connect(self._hs_screen_toggle)
        key = "hs_here_only" if live.solo else ("hs_controlling" if live.control else "hs_rec_where")
        self._hs_controls.show_state(tr(key), live.solo, self._action_pixmap("server", 16, P["accent"]))
        self._hs_controls.button.setEnabled(not self._hs_screen_busy)

    def _hs_screen_toggle(self) -> None:
        from ..core import server_link as sl
        live, p = self._hsw_cur, self._hs_paired()
        if self._hs_screen_busy or not self._hs_controls_allowed(live, p):
            return
        show = live.solo
        self._hs_screen_busy = True
        self._hs_controls_draw(live)
        stamp = self._hsw_stamp()

        def valid() -> bool:
            return (self._hsw_same(stamp) and self._hs_paired() == p and self._hs_screen_busy
                    and show == live.solo and self._hs_controls_allowed(live, p))

        def finish(ok: bool) -> None:
            if sip.isdeleted(self) or live is not self._hsw_cur:
                return
            if ok and valid():
                live.solo = not show
                live.control = False
                live.follow = "host" if show else ""
                self._hs_follow_start(live)
            self._hs_screen_busy = False
            self._hs_controls_draw(live)

        def failed(_err: Any) -> None:
            if valid():
                self._show_toast(tr("hs_screen_failed"), 5000)
            finish(False)

        def shown(ch: Any) -> None:
            if ch and (ch.source, ch.stream) == (live.source, live.stream) and ch.joinable:
                finish(True)
            else:
                failed(None)

        def check(ch: Any) -> None:
            if not valid():
                finish(False)
            elif show and not ch:
                # The server adopts the stream already playing here. Never
                # replace a different or private play with an idle-only request.
                self._hs_change_host(p, live.source, live.stream, valid, shown, idle=True,
                                     cancelled=lambda: finish(False))
            elif not ch or (ch.source, ch.stream) != (live.source, live.stream):
                failed(None)
            elif show:
                shown(ch)
            else:
                self._hsw_gate_job(lambda: sl.stop_on_host(p, ch.version), lambda _r: finish(True), failed)

        self._hsw_gate_job(lambda: sl.host_channel(p), check, failed)
