"""Who watches through this computer, said in the window (MainWindow mixin).

While this window runs the home server (ui/mw_server.py), its restream says
when a device starts or stops watching (``on_watch``), and core/file_watch.py
when one plays a shared file or a recording of this computer; the server's status is
then read off the window's thread - its lock may be held while a provider
answers - and shown by an icon at the sidebar's foot (ui/serving_line.py). A
device that starts to watch is said once in a passing note too, kept in no
history; one back within ``AGAIN_S``, or on another channel, is no news.
Nothing is made, and no timer runs, before the first device watches. While
one does, what may be named is looked at again every ``LOOK_MS``: a parental
lock that shuts, or a kids profile, takes the names away.
"""
from __future__ import annotations

import time
from typing import Any

from PyQt6 import sip
from PyQt6.QtCore import QPoint, QTimer
from PyQt6.QtWidgets import QWidget

from ..core.workers import on_gui_thread, run_async
from ..i18n import tr
from .notices import hub_of

#: A zap is a leave and a join: looked at once both are in.
SOON_MS = 400
LOOK_MS = 2000
NOTE_MS = 6000
AGAIN_S = 120.0


class _ServingMixin:
    _serving: Any = None                # ui/serving_line.ServingIcon, once needed
    _serving_said: list[str] = []
    _serving_seen: dict[str, float] = {}        # each device, when it last watched
    _serving_status: dict | None = None
    _serving_wait: QTimer | None = None
    _serving_look: QTimer | None = None
    _serving_busy = False
    _serving_again = False

    def _serving_listen(self, srv: Any) -> None:
        """*srv* just started: told of its devices from now on."""
        srv.restream.on_watch = lambda: on_gui_thread(self._serving_soon)
        srv.media_traffic.files.on_watch = srv.restream.on_watch

    def _serving_end(self, srv: Any) -> None:
        """The server is off: nothing watches through it."""
        if srv is not None:
            srv.restream.on_watch = srv.media_traffic.files.on_watch = None
        self._serving_show(None)

    def _serving_soon(self) -> None:
        if sip.isdeleted(self) or self._home is None:
            return
        if self._serving_wait is None:
            self._serving_wait = QTimer(self)
            self._serving_wait.setSingleShot(True)
            self._serving_wait.timeout.connect(self._serving_read)
        if not self._serving_wait.isActive():
            self._serving_wait.start(SOON_MS)

    def _serving_read(self) -> None:
        srv = self._home
        if srv is None:
            return
        if self._serving_busy:
            self._serving_again = True
            return
        self._serving_busy, self._serving_again = True, False

        def done(status: Any) -> None:
            self._serving_busy = False
            if self._home is srv:
                self._serving_show(status)
            if self._serving_again:
                self._serving_soon()

        run_async(self.pool, srv.restream.status, done, lambda _e: done(None))

    def _serving_named(self) -> bool:
        """Whether what a device watches may be named in this window now."""
        return not self._profile_locked() and self._hsw_titles_ok()

    def _serving_show(self, status: dict | None) -> None:
        from .serving_line import devices, lines
        self._serving_status = status
        if self._home is not None:      # and the files it gives: their reader knows, no lock waited for
            files = self._home.media_traffic.files.channels()
            if files:
                status = {**(status or {}),
                          "channels": [*((status or {}).get("channels") or []), *files]}
        said = lines(status, self._serving_named()) if status else []
        if self._serving is None:
            if not said or getattr(self, "_actions_box", None) is None:
                return
            self._serving_make()
        self._serving_said = said
        self._serving_news(status)
        self._serving.set_said(said, devices(status))
        if said and not self._serving_look.isActive():
            self._serving_look.start()
        elif not said:
            self._serving_look.stop()

    def _serving_news(self, status: dict | None) -> None:
        """A device that was not watching a moment ago is said once. Where
        names may not be said nothing is, then or later."""
        from .serving_line import SEP, songs, watching
        now, on = time.monotonic(), watching(status)
        seen = {d: at for d, at in self._serving_seen.items() if now - at < AGAIN_S}
        fresh = [d for d in on if d not in seen]
        self._serving_seen = {**seen, **dict.fromkeys(on, now)}
        if fresh and self._serving_named():
            who, what = fresh[-1], on[fresh[-1]]
            hub_of(self).note(who + SEP + what if what in songs(status)
                              else tr("hsw_h_channel", device=who, channel=what),
                              ms=NOTE_MS, keep=False)

    def _serving_make(self) -> None:
        """The icon in the sidebar's foot, made as the first device watches."""
        from .nav_widgets import SourceAvatar
        from .serving_line import ServingIcon
        self._serving = ServingIcon(
            SourceAvatar.SIZE,
            lambda colour: self._action_pixmap("server", ServingIcon.GLYPH, colour))
        self._serving.clicked.connect(lambda _on=False: self._serving_open())
        self._actions_box.addWidget(self._serving)
        QWidget.setTabOrder(self._notice_bell, self._serving)
        look = self._serving_look = QTimer(self)
        look.setInterval(LOOK_MS)
        look.timeout.connect(lambda: self._serving_show(self._serving_status))

    def _serving_open(self) -> None:
        from .serving_line import menu
        at = self._serving              # at the window's foot: the menu upward
        m = menu(self, self._serving_said, lambda: self.open_settings(at_page="home_server"))
        m.popup(at.mapToGlobal(QPoint(0, -m.sizeHint().height() - 4)))
