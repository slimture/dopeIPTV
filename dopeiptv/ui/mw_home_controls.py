"""Move the picture between paired desktops without leaving the shared stream.

What plays from the paired server is said in the picture itself: the
server's pill in its corner (media/origin_pill.py), whose menu holds what
can be done about it - watch only here or show it on the server too, stop
here, stop on the server - and, while the window waits for the server to
play again, one line in the picture's middle with Stop waiting. The same
choices are in the player's options menu (the keyboard's way to them) and,
as tiles, in TV mode's Options (the remote's and the phone's).
"""
from __future__ import annotations

from typing import Any, Callable

from PyQt6 import sip
from PyQt6.QtCore import QTimer

from ..i18n import tr


class _HomeControlsMixin:
    _hs_next_action: tuple | None = None
    _hs_screen_busy = False
    _hs_screen_job: Any = None  # whose command to the server is on its way (_hs_stop_target, _hs_screen_toggle)
    _hs_media_context: tuple = ()
    _hs_wait_host: tuple = ()
    _hs_down: tuple = ()        # the channel waited for (mw_home_activity._hs_wait_down)
    _hs_extras_added = False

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

    def _hs_media_current(self, said: bool = False) -> bool:
        """Whether what the window was told plays from the server plays now,
        for this profile to act on. *said*: only to say whose stream it is -
        the server's name in the pill, also while a parental PIN is set and
        the lock is shut (it hides what the lists hide, never the server's
        name; the title and the choices still go - ``_hs_media_sync``)."""
        if not self._hs_media_context or not self.player:
            return False
        p, stamp, url, _, _ = self._hs_media_context
        if not (self.player.current_url == url and stamp == self._hsw_stamp()[1:]
                and self._hs_paired() == p):
            return False
        if said:
            return bool(p and p.may("watch") and not p.kids and not self._profile_locked()
                        and not self._hsw_kids())
        return bool(self._hs_activity_allowed(p))

    def _hs_media_clear(self) -> None:
        self._hs_media_context = ()
        self._hs_wait_host = ()
        # A song of the server's music that plays here keeps the pill that
        # says so (mw_music_server): only what this mixin put up goes.
        keeps = getattr(self, "_mu_srv_pill", None)
        if self.player is not None and not (callable(keeps) and keeps()):
            try:
                self.player.clear_origin()
            except RuntimeError:        # the player went with the window
                pass
        self._hs_tv_tiles_changed()

    def _hs_pill_icon(self, colour: str) -> Any:
        """The server's mark in *colour*, as the pill draws it."""
        return self._action_pixmap("server", 14, colour)

    def _hs_media_sync(self) -> None:
        """What plays from the server said in the picture: its pill in the
        corner while a stream of its plays here, one line in the middle
        while the window waits for it to play again."""
        if not self._hs_wait_host and not self._hs_media_current(said=True):
            self._hs_media_clear()
            return
        if not self._hs_extras_added:
            self._hs_extras_added = True
            # The keyboard's way to the pill's choices: the options menu.
            self.player.extra_options += [
                (lambda: self._hs_choice("screen")[0], lambda: self._hs_choice("screen")[1]()),
                (lambda: self._hs_choice("stop")[0], lambda: self._hs_choice("stop")[1]())]
        if self._hs_wait_host:
            p, _ = self._hs_wait_host
            down = self._hs_down_now()
            words = (tr("hs_wait_channel_down", channel=down[4], name=p.name)
                     if down and down[4] else tr("hs_wait_for_host", name=p.name))
            self.player.set_origin_waiting(words, tr("hs_stop_waiting"), self._hs_media_leave,
                                           self._hs_pill_icon)
        else:
            p, _, _, title, _row = self._hs_media_context
            named = self._hs_media_current()
            said = tr("hs_stream_from", name=p.name) + (" · " + title if title and named else "")
            self.player.set_origin(p.name, tip=said, icon=self._hs_pill_icon,
                                   menu=self._hs_pill_menu if named else None)
        self._hs_tv_tiles_changed()

    def _hs_choices(self) -> list[tuple[str, str, bool, Callable[[], None]]]:
        """What can be done about what plays from the server now, as (key,
        words, whether it can be pressed, what it does): "screen" - watch
        only here, or show it on the server too -, "leave" - stop here, or
        stop waiting - and "stop" - stop it on the server, for a device that
        controls it. The pill's menu, the options menu and TV mode's tiles
        all read this."""
        if self._hs_wait_host:
            return [("leave", tr("hs_stop_waiting"), True, self._hs_media_leave)]
        if not self._hs_media_current():
            return []
        p, _, _, _, row = self._hs_media_context
        live, busy = self._hsw_cur, self._hs_screen_busy
        out: list[tuple[str, str, bool, Callable[[], None]]] = []
        if self._hs_controls_allowed(live, p):
            out.append(("screen", tr("hs_show" if live.solo else "hs_here"), not busy,
                        self._hs_screen_toggle))
        out.append(("leave", tr("hs_stop_here"), True, self._hs_media_leave))
        if ((row and row.version or self._hs_live_target(p)) and p.may("control")
                and not self._offline()):
            out.append(("stop", tr("hs_stop_server"), not busy, self._hs_media_stop_host))
        return out

    def _hs_choice(self, key: str) -> tuple[str, Callable[[], None]]:
        """One of the choices for a menu that names it: its words ("" when
        it is not to be had now) and what it does."""
        for k, words, on, fn in self._hs_choices():
            if k == key and on:
                return words, fn
        return "", lambda: None

    def _hs_state_words(self) -> str:
        """Where the picture is, for a device that may move it ("" else)."""
        live, p = self._hsw_cur, self._hs_paired()
        if not self._hs_media_current() or not self._hs_controls_allowed(live, p):
            return ""
        return tr("hs_here_only" if live.solo else ("hs_controlling" if live.control
                                                    else "hs_rec_where"))

    def _hs_pill_menu(self, menu: Any) -> None:
        from ..media.control_icons import _control_icon
        from .theme import P
        from .widgets import as_label
        state = self._hs_state_words()
        if state:
            menu.addAction(as_label(state)).setEnabled(False)
        for key, words, on, fn in self._hs_choices():
            if key == "stop":
                menu.addSeparator()
            act = menu.addAction(as_label(words), fn)
            act.setEnabled(on)
            if key == "screen":
                act.setToolTip(tr("hs_here_hint") if words == tr("hs_here") else words)
            elif key == "stop":
                act.setIcon(_control_icon("stop", P["error"], 14))
        menu.setToolTipsVisible(True)

    def _tv_server_tiles(self) -> list[tuple[str, str, bool, Callable[[], None]]]:
        """TV mode's Options: the same choices as tiles - the words, the
        server's name under them, whether they can be pressed, what they do.
        Stop here is the remote's own Stop; Stop waiting has no other key."""
        p = self._hs_wait_host[0] if self._hs_wait_host else self._hs_paired()
        name = p.name if p else ""
        return [(words, name, on, fn) for key, words, on, fn in self._hs_choices()
                if key != "leave" or self._hs_wait_host]

    def _hs_tv_tiles_changed(self) -> None:
        page = getattr(self, "_tv_page", None)
        refresh = getattr(page, "refresh_server", None) if page is not None else None
        if callable(refresh):
            refresh()

    def _hs_media_leave(self) -> None:
        if self._hs_wait_host:
            self._hs_down = ()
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
        job = self._hs_screen_job = object()

        def finish(ok: bool, err: Any = None) -> None:
            if sip.isdeleted(self):
                return
            if not self._hsw_same(stamp):
                # Another play came before the answer: the command is over
                # all the same - left busy, nothing followed the server nor
                # asked about it until the next Stop.
                if self._hs_screen_job is job:
                    self._hs_controls_clear()
                return
            self._hs_screen_busy = False
            if self._hs_media_context:
                self._hs_media_sync()
            if not ok and valid():
                self._show_toast(self._hs_failed_words(err), 5000)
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
        self._hsw_gate_job(lambda: stop(p, row), lambda _: finish(True),
                           lambda err: finish(False, err))

    def _hs_controls_clear(self) -> None:
        self._hs_screen_busy = False
        self._hs_screen_job = None
        self._hs_tv_tiles_changed()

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
        """Whether this device may move the picture changed. The pill's menu
        and the options menu read the choices as they open (``_hs_choices``);
        TV mode's tiles, which stand there, are told."""
        if not self._hs_controls_allowed(live, self._hs_paired()):
            self._hs_controls_clear()
            return
        self._hs_tv_tiles_changed()

    def _hs_screen_toggle(self) -> None:
        from ..core import server_link as sl
        live, p = self._hsw_cur, self._hs_paired()
        if self._hs_screen_busy or not self._hs_controls_allowed(live, p):
            return
        show = live.solo
        self._hs_screen_busy = True
        job = self._hs_screen_job = object()
        self._hs_controls_draw(live)
        stamp = self._hsw_stamp()

        def valid() -> bool:
            return (self._hsw_same(stamp) and self._hs_paired() == p and self._hs_screen_busy
                    and show == live.solo and self._hs_controls_allowed(live, p))

        def finish(ok: bool) -> None:
            if sip.isdeleted(self):
                return
            if live is not self._hsw_cur:
                if self._hs_screen_job is job:
                    self._hs_controls_clear()   # its channel went meanwhile: over all the same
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

        def failed(err: Any) -> None:
            if valid():
                self._show_toast(self._hs_failed_words(err), 5000)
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
