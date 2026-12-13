"""The paired server in the source menu, joining live TV and changing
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


def watching_words(ch: Any) -> str:
    if ch.private:
        return tr("hs_status_private")
    names = list(ch.devices)
    if ch.shared:
        names.append(tr("hsw_h_server"))
    if ch.viewers > len(ch.devices):
        names.append(tr("hsw_h_taken"))
    who = tr("onb_list_sep").join(names)
    return tr("hsw_h_channel", device=who, channel=ch.name) if ch.name else who


def _menu_text(text: str) -> str:
    return text.replace("&", "&&")


class _HomeActivityMixin:
    _hs_follow_timer: QTimer | None = None
    _hs_follow_busy = False
    _hs_follow_context: tuple = ()

    def _hs_activity_allowed(self, p: Any) -> bool:
        return bool(p and p.may("watch") and not p.kids and self._hsw_titles_ok())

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

    def _hs_activity_menu(self, menu: Any) -> None:
        """Show the paired server before the playlists. Ask only on opening."""
        p = self._hs_paired()
        if p is None or self._hs_kids_here():
            return
        from ..core import server_link as sl
        name = _menu_text(p.name)
        head = menu.addAction(f"{tr('hs_title')} · {name}")
        head.triggered.connect(lambda: self.open_settings(at_page="home_server"))
        note = menu.addAction(tr("hs_status_asking"))
        note.setEnabled(False)
        end = menu.addSeparator()

        def visible() -> bool:
            return not sip.isdeleted(menu) and menu.isVisible() and self._hs_paired() == p

        def done(st: Any) -> None:
            if not visible():
                return
            head.setText(tr("hs_head_paired", name=name))
            rows = [ch for ch in st.channels if ch.private or ch.viewers or ch.shared] \
                if self._hs_activity_allowed(p) else []
            note.setText(tr("srv_watching") if rows else
                         tr("hs_status_tuners", used=st.in_use, total=st.total))
            source = self._hs_join_source(p)
            for ch in rows:
                join = bool(source and ch.source == source and ch.stream and ch.name
                            and ch.joinable and not ch.private)
                words = _menu_text(watching_words(ch))
                act = menu.addAction(f"{tr('together_join')} · {words}" if join else words)
                menu.insertAction(end, act)
                act.setEnabled(join)
                if join:
                    act.triggered.connect(lambda _checked=False, ch=ch:
                                          self._hs_join_channel(p, ch, lambda: True))

        def failed(_err: Any) -> None:
            if visible():
                note.setText(tr("hs_err_unreachable"))

        menu.aboutToShow.connect(lambda: self._hsw_job(lambda: sl.watching(p), done, failed))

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
