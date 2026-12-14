"""Move the picture between paired desktops without leaving the shared stream."""
from __future__ import annotations

from typing import Any, Callable

from PyQt6 import sip
from PyQt6.QtCore import QTimer

from ..i18n import tr


class _HomeControlsMixin:
    _hs_next_action: tuple | None = None
    _hs_controls: Any = None
    _hs_screen_busy = False
    _hs_media_bar: Any = None
    _hs_media_context: tuple = ()
    _hs_wait_host: tuple = ()

    def _hs_media_started(self, paired: Any, url: str, title: str, row: Any = None) -> None:
        """Only an accepted play may label the player or take over its buttons."""
        if self.player and self.player.current_url == url:
            self._hs_media_context = (paired, self._hsw_stamp()[1:], url, title, row)
            self._hs_media_sync()
            # Reconcile a visible Join card immediately. Starting a new
            # status poll here could race the next playback request.
            if self._hs_card is not None and self._hs_activity_rows:
                if self._hs_activity_wanted(paired):
                    self._hs_activity_draw()
                else:
                    self._hs_activity_clear()

    def _hs_media_current(self) -> bool:
        if not self._hs_media_context or not self.player:
            return False
        p, stamp, url, _, _ = self._hs_media_context
        return bool(self.player.current_url == url and stamp == self._hsw_stamp()[1:]
                    and self._hs_paired() == p and self._hs_activity_allowed(p))

    def _hs_media_clear(self) -> None:
        self._hs_media_context = ()
        self._hs_wait_host = ()
        if self._hs_media_bar is not None and not sip.isdeleted(self._hs_media_bar):
            self._hs_media_bar.clear()

    def _hs_media_sync(self) -> None:
        if not self._hs_wait_host and not self._hs_media_current():
            self._hs_media_clear()
            return
        from .server_activity import ServerStream
        from .theme import P
        if self._hs_media_bar is None:
            bar = self._hs_media_bar = ServerStream(self._det)
            self._det.layout().insertWidget(1, bar)
            bar.here.clicked.connect(self._hs_media_leave)
            bar.host.clicked.connect(self._hs_media_stop_host)
        icon = self._action_pixmap("server", 16, P["accent"])
        if self._hs_wait_host:
            p, _ = self._hs_wait_host
            self._hs_media_bar.show_stream(p.name, "", False, icon, waiting=True)
            return
        p, _, _, title, row = self._hs_media_context
        may_stop = bool((row and row.version or self._hs_live_target(p))
                        and p.may("control") and not self._offline())
        self._hs_media_bar.host.setEnabled(not self._hs_screen_busy)
        self._hs_media_bar.show_stream(p.name, title, may_stop, icon)

    def _hs_media_leave(self) -> None:
        if self._hs_wait_host:
            self._hs_follow_stop()
            self._hs_activity_sync()
        elif self._hs_media_current():
            self.player.stop_btn.click()    # Stop here is the player's own Stop

    def _hs_live_target(self, p: Any) -> Any:
        from ..core import server_link as sl
        live = self._hsw_cur
        if not (self._hs_media_context and self._hs_controls_allowed(live, p) and live.follow == "host"):
            return None
        return sl.Watching(self._hs_media_context[3], source=live.source, stream=live.stream, follow="host")

    def _hs_media_stop_host(self) -> None:
        if not self._hs_media_current():
            return
        context = self._hs_media_context
        p, _, _, _, row = context
        self._hs_stop_target(p, row or self._hs_live_target(p),
                             lambda: self._hs_media_context is context and self._hs_media_current())

    def _hs_stop_target(self, p: Any, row: Any, current: Callable[[], bool]) -> None:
        """A host command never starts a local player or stops an unrelated one."""
        from ..core import server_link as sl
        if (not row or row.private or self._hs_screen_busy or not p or not p.may("control")
                or (not row.media and row.follow != "host")
                or (row.media and (not row.joinable or not row.version))):
            return
        stamp = self._hsw_stamp()

        def valid() -> bool:
            return (self._hsw_same(stamp) and self._hs_paired() == p and self._hs_activity_allowed(p)
                    and not self._offline() and current())

        if not valid():
            return
        title = " · ".join(filter(None, (row.name, row.programme if row.media else "")))
        choice = self._choice_dialog(tr("hs_stop_server"), tr("hs_stop_shared", title=title),
                                     [(tr("common_cancel"), "normal"), (tr("hs_stop_server"), "danger")],
                                     stay=valid)
        if choice != 1 or not valid() or self._hs_screen_busy:
            return
        self._hs_screen_busy = True
        if self._hs_media_bar is not None:
            self._hs_media_bar.host.setEnabled(False)

        def finish(ok: bool) -> None:
            if sip.isdeleted(self) or not self._hsw_same(stamp):
                return
            self._hs_screen_busy = False
            if self._hs_media_context:
                self._hs_media_sync()
            if not ok and valid():
                self._show_toast(tr("hs_screen_failed"), 5000)
            if ok and self._hs_paired() == p and self._hs_media_current():
                context = self._hs_media_context
                playing = context[4] or self._hs_live_target(p)
                if playing and (playing.source, playing.stream) == (row.source, row.stream):
                    if row.stream.startswith("l_"):
                        # The library player has its own file reader.
                        self._hs_follow_stop()
                        self._hs_media_started(p, context[2], context[3])
                    else:
                        self._hs_media_leave()
            if self._hs_activity_context:
                self._hs_activity_refresh()

        stop = sl.stop_host_media if row.media else sl.stop_host_channel
        self._hsw_gate_job(lambda: stop(p, row), lambda _: finish(True), lambda _: finish(False))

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
        if not p or live.private:
            return
        live.control = p.may("control") and plan.after_join == "control"
        stamp = self._hsw_stamp()

        def ready() -> None:
            if (not self._hsw_same(stamp) or p != self._hs_paired()
                    or live is not self._hsw_cur or not self._hsw_owns_player()):
                return
            self._hs_media_started(p, self.player.current_url, plan.title)
            if self._hs_controls_allowed(live, p):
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
                title = self._hs_media_context[3] if self._hs_media_context else ""
                self._hs_follow_start(live)
                self._hs_media_started(p, self.player.current_url, title)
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
