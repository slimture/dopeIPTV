"""The paired server in the idle player and the source menu, joining live TV and changing
the server window's channel. All requests go through the paired TLS link.
Only Join follows changes, and only while that same play still owns the
player. A follower never starts a new provider stream.
"""
from __future__ import annotations

import re
from typing import Any, Callable

from PyQt6 import sip
from PyQt6.QtCore import QTimer

from ..i18n import tr


def _viewers(ch: Any, *, standalone: bool = False) -> str:
    names = list(ch.devices)
    if ch.shared:
        server = tr("hsw_h_server")
        names.append(server.capitalize() if standalone and not names else server)
    if ch.viewers > len(ch.devices):
        names.append(tr("hsw_h_taken"))
    return tr("onb_list_sep").join(names)


def _broadcasts(st: Any) -> tuple:
    return tuple(ch for ch in st.channels if ch.name and ch.stream and not ch.private
                 and (ch.viewers or ch.shared)) if st else ()


def watching_words(ch: Any) -> str:
    if ch.private:
        return tr("hs_status_private")
    who = _viewers(ch)
    return tr("hsw_h_channel", device=who, channel=ch.name) if ch.name else who


def _menu_text(text: str) -> str:
    return text.replace("&", "&&")


class _HomeActivityMixin:
    _hs_card: Any = None
    _hs_activity_timer: QTimer | None = None
    _hs_activity_rows: tuple = ()
    _hs_activity_index = 0
    _hs_activity_busy = False
    _hs_activity_context: tuple = ()
    _hs_hidden_player = False
    _hs_changing_player = False

    _hs_follow_timer: QTimer | None = None
    _hs_follow_busy = False
    _hs_follow_context: tuple = ()

    def _hs_activity_allowed(self, p: Any) -> bool:
        return bool(p and p.may("watch") and not p.kids and not self._profile_locked()
                    and self._hsw_titles_ok())

    def _hs_join_source(self, p: Any) -> str:
        from ..core import server_link as sl
        if not (self._hs_activity_allowed(p) and self.player and sl.watch_here(self.settings)):
            return ""
        source = self._conn_source()
        return source if source in self._hs_served() else ""

    def _hs_join_channel(self, p: Any, ch: Any, current: Callable[[], bool],
                         before: Callable[[], None] | None = None, *, automatic: bool = False) -> None:
        """Resolve again through this profile's visible rows after every change."""
        if ch.private or not ch.joinable or not ch.source or not ch.stream:
            return

        def found(rows: dict) -> None:
            if not current() or self._hs_paired() != p:
                return
            row = rows.get(ch.stream)
            if not row or self._hs_join_source(p) != ch.source:
                if automatic:
                    self._hs_follow_stop()
                self._show_toast(tr("hsw_not_played"), 5000)
                return
            if before is not None:
                before()
            item = dict(row, _hs_join=(p.sid, ch.source, ch.stream))
            if ch.follow:
                item["_hs_follow"] = ch.follow
            self.play_live_channel(item)
        self._hsw_shown(ch.source, found)

    def _hs_join_holder(self, p: Any, source: str, stream: str) -> None:
        """Join from the full-account question with the same checks as Me."""
        from ..core import server_link as sl
        stamp = self._hsw_stamp()

        def current() -> bool:
            return self._hsw_same(stamp) and self._hs_paired() == p

        def done(st: Any) -> None:
            if not current():
                return
            for ch in st.channels if st else ():
                if ch.source == source and ch.stream == stream and ch.joinable and not ch.private:
                    self._hs_join_channel(p, ch, current)
                    return
            self._show_toast(tr("hsw_not_played"), 5000)

        if self._hs_join_source(p) == source:
            self._hsw_job(lambda: sl.watching(p), done, lambda _e: done(None))

    def _hs_activity_sync(self) -> None:
        """Only an idle docked player needs automatic status requests."""
        if self._hs_changing_player or not hasattr(self, "_det") or sip.isdeleted(self):
            return
        p = self._hs_paired()
        if p is None and self._hs_card is None:
            return
        if self._hs_card is None:
            from .mw_home_server import _HsShown
            from .server_activity import ServerActivity
            card = self._hs_card = ServerActivity(self._det)
            self._det.layout().insertWidget(1, card)   # immediately before the docked player
            card.step.connect(self._hs_activity_step)
            card.join.clicked.connect(self._hs_activity_join)
            timer = self._hs_activity_timer = QTimer(self)
            timer.setInterval(5000)
            timer.timeout.connect(self._hs_activity_refresh)
            _HsShown(self._det, self._hs_activity_sync, self._hs_activity_clear)
            _HsShown(self.cast_bar, self._hs_activity_clear, self._hs_activity_sync)
            if self.player is not None:
                _HsShown(self.player, self._hs_activity_clear, self._hs_activity_sync)
                # stopped is emitted while current_url still names the old play.
                self.player.stopped.connect(self._hs_activity_later)
                self.player.finished.connect(self._hs_activity_later)
        if not self._hs_activity_idle(p):
            self._hs_activity_clear()
            return
        context = (p, self._hsw_stamp()[1:])
        if self._hs_activity_context != context:
            self._hs_activity_context = context
            self._hs_activity_rows = ()
            self._hs_activity_index = 0
            self._hs_card.clear()
            self._hs_activity_timer.start()
            self._hs_activity_later()
        else:
            self._hs_activity_draw()

    def _hs_activity_later(self) -> None:
        QTimer.singleShot(0, self._hs_activity_refresh)

    def _hs_activity_idle(self, p: Any) -> bool:
        return bool(self._det.isVisible() and self.cast_bar.isHidden()
                    and (self.player is None or (not self.player.current_url
                         and self.player.parentWidget() is self._det
                         and not self.player._fs_ui and not self.player._popout_mode))
                    and self._hs_activity_allowed(p) and not self._offline())

    def _hs_activity_clear(self) -> None:
        if self._hs_card is None or self._hs_changing_player:
            return
        self._hs_activity_context = ()
        self._hs_activity_timer.stop()
        self._hs_activity_rows = ()
        self._hs_activity_draw()

    def _hs_activity_refresh(self) -> None:
        from ..core import server_link as sl
        p = self._hs_paired()
        if not self._hs_activity_idle(p):
            self._hs_activity_clear()
            return
        if self._hs_activity_context != (p, self._hsw_stamp()[1:]):
            self._hs_activity_sync()
            return
        if self._hs_activity_busy or self.isMinimized():
            return
        context = self._hs_activity_context

        def done(st: Any) -> None:
            self._hs_activity_busy = False
            if context is not self._hs_activity_context:
                return
            if (self._hs_paired() != p or context[1] != self._hsw_stamp()[1:]
                    or not self._hs_activity_idle(p)):
                self._hs_activity_sync()
                return
            rows = _broadcasts(st)
            old = self._hs_activity_rows
            if old:
                selected = old[self._hs_activity_index]
                self._hs_activity_index = next((i for i, row in enumerate(rows)
                    if row.source == selected.source and (row.follow == selected.follow
                    if selected.follow else row.stream == selected.stream)), 0)
            else:
                self._hs_activity_index = 0
            self._hs_activity_rows = rows
            if rows:
                self._hs_sources_soon()
            self._hs_activity_draw()

        self._hs_activity_busy = True
        self._hsw_job(lambda: sl.watching(p), done, lambda _e: done(None))

    def _hs_player_visible(self, visible: bool) -> None:
        """Our own Show/Hide events are not the start or end of playback."""
        self._hs_changing_player = True
        try:
            self.player.setVisible(visible)
        finally:
            self._hs_changing_player = False

    def _hs_activity_draw(self) -> None:
        from .theme import P
        card, rows = self._hs_card, self._hs_activity_rows
        if not rows:
            card.clear()
            if self._hs_hidden_player:
                self._hs_hidden_player = False
                if (self.player is not None and self.player.isHidden()
                        and self.cast_bar.isHidden() and self.player.parentWidget() is self._det
                        and not self.player._fs_ui and not self.player._popout_mode):
                    self._hs_player_visible(True)
            return
        p = self._hs_paired()
        index = self._hs_activity_index
        ch = rows[index]
        if self.player is not None and not self.player.isHidden():
            self._hs_hidden_player = True
            self._hs_player_visible(False)
        can_join = ch.joinable and bool(ch.source) and self._hs_join_source(p) == ch.source
        card.show_channel(p.name, ch.name, ch.programme, _viewers(ch, standalone=True),
                          index, len(rows), can_join, self._action_pixmap("tv", 16, P["text2"]))

    def _hs_activity_step(self, by: int) -> None:
        if self._hs_activity_rows:
            self._hs_activity_index = (self._hs_activity_index + by) % len(self._hs_activity_rows)
            self._hs_activity_draw()

    def _hs_activity_join(self) -> None:
        p = self._hs_paired()
        if not self._hs_activity_rows or not self._hs_activity_idle(p):
            return
        ch = self._hs_activity_rows[self._hs_activity_index]
        stamp = self._hsw_stamp()

        def current() -> bool:
            return (self._hsw_same(stamp) and self._hs_activity_idle(p)
                    and bool(self._hs_activity_rows) and ch == self._hs_activity_rows[self._hs_activity_index])

        self._hs_join_channel(p, ch, current)

    def _hs_activity_menu(self, menu: Any) -> None:
        """One server entry in Me. Its submenu works during local playback too."""
        p = self._hs_paired()
        if p is None or self._hs_kids_here():
            return
        from ..core import server_link as sl
        name = _menu_text(p.name)
        sub = menu.addMenu(self._nav_icon("tv", 16), f"{tr('hs_title')} · {name}")
        menu.addSeparator()

        def settings() -> None:
            self.open_settings(at_page="home_server")

        def fill(rows: tuple) -> None:
            sub.clear()
            source = self._hs_join_source(p)
            for ch in rows:
                join = bool(source and ch.source == source and ch.joinable)
                words = _menu_text(f"{ch.name} · {_viewers(ch)}")
                if join:
                    sub.addAction(f"{tr('together_join')} · {words}",
                                  lambda _checked=False, ch=ch: self._hs_join_channel(p, ch, lambda: True))
                else:
                    sub.addAction(words, settings)
            if rows:
                sub.addSeparator()
            sub.addAction(tr("btn_settings"), settings)

        def ask() -> None:
            if not self._hs_activity_allowed(p) or self._offline():
                fill(())
                return
            if self._hs_activity_rows:
                fill(self._hs_activity_rows)
                return

            def done(st: Any) -> None:
                if (not sip.isdeleted(sub) and sub.isVisible() and self._hs_paired() == p
                        and self._hs_activity_allowed(p) and not self._offline()):
                    fill(_broadcasts(st))
            self._hsw_job(lambda: sl.watching(p), done, lambda _e: None)

        fill(())
        sub.aboutToShow.connect(ask)

    def _hs_follow_stop(self) -> None:
        self._hs_follow_context = ()
        if self._hs_follow_timer is not None:
            self._hs_follow_timer.stop()

    def _hs_follow_start(self, live: Any) -> None:
        self._hs_follow_stop()
        if live.follow in ("", "live") or live.private:
            return
        self._hs_follow_context = self._hsw_stamp()[1:]  # source client and profile
        if self._hs_follow_timer is None:
            timer = self._hs_follow_timer = QTimer(self)
            timer.setInterval(2000)
            timer.timeout.connect(self._hs_follow_check)
        self._hs_follow_timer.start()

    def _hs_follow_check(self) -> None:
        """Only the chosen broadcast, never a guess based on a device name."""
        from ..core import server_link as sl
        live, p = self._hsw_cur, self._hs_paired()
        if (not live or not live.follow or self._hs_follow_context != self._hsw_stamp()[1:]
                or not p or self._hs_join_source(p) != live.source
                or live.private or not self._hsw_owns_player()):
            self._hs_follow_stop()
            return
        if self._hs_follow_busy or self._hsw_asking or self._hsw_read_by_recording(live):
            return
        stamp = self._hsw_stamp()

        def current() -> bool:
            return (self._hsw_same(stamp) and self._hs_follow_context == stamp[1:]
                    and live is self._hsw_cur and self._hsw_owns_player()
                    and not self._hsw_asking and not self._hsw_read_by_recording(live))

        def check() -> Any:
            if live.follow == "host":
                return sl.host_channel(p)
            return next((ch for ch in sl.status(p).channels
                         if ch.follow == live.follow and not ch.private), None)

        def done(ch: Any) -> None:
            self._hs_follow_busy = False
            if (ch and current() and p == self._hs_paired() and ch.source == live.source
                    and ch.stream != live.stream and ch.joinable):
                self._hs_join_channel(p, ch, current, automatic=True)

        self._hs_follow_busy = True
        self._hsw_job(check, done, lambda _e: done(None))

    def _hs_host_action(self, menu: Any, row: dict) -> None:
        p = self._hs_paired()
        if not (p and p.may("control") and self._hs_activity_allowed(p)):
            return
        source = self._conn_source()
        stream = str(row.get("stream_id") or "")
        if not source or not stream or source not in self._hs_served():
            return
        from ..core import privacy, server_link as sl
        if privacy.playback_private("live", self._item_key(row)):
            return

        def valid() -> bool:
            return (self._hs_paired() == p and self._hs_activity_allowed(p)
                    and self._conn_source() == source and source in self._hs_served()
                    and not privacy.playback_private("live", self._item_key(row)))

        def send(answers: list[dict]) -> None:
            if not valid():
                return

            def failed(e: Any) -> None:
                if not valid():
                    return
                err = e.error if isinstance(e, sl.LinkError) else {}
                q = err.get("question")
                if (err.get("code") == "question" and isinstance(q, dict)
                        and len(answers) < 8 and isinstance(q.get("q"), str)
                        and re.fullmatch(r"[a-f0-9]{16}", q["q"])):
                    choices = q.get("choices")
                    if isinstance(choices, list) and 1 <= len(choices) <= 8 and all(
                            isinstance(c, dict) and sl.text(c.get("label")) for c in choices):
                        opts = [(sl.text(c["label"], 100), "danger" if c.get("kind") == "danger"
                                 else "normal") for c in choices]
                        i = self._choice_dialog(sl.text(q.get("title")), sl.text(q.get("text"), 1000), opts)
                        if i is not None and 0 <= i < len(opts):
                            send([*answers, {"q": q["q"], "i": i}])
                        return
                self._show_toast(sl.text(err.get("message")) or tr("hsw_not_played"), 5000)

            def done(_result: Any) -> None:
                if valid():
                    self._show_toast(tr("hsw_h_channel", device=p.name,
                                        channel=str(row.get("name") or stream)), 3500)
                    self._hs_follow_check()

            self._hsw_job(lambda: sl.play_on_host(p, source, stream, answers), done, failed)

        act = menu.addAction(tr("hs_play_on_server"))
        act.triggered.connect(lambda: send([]))
