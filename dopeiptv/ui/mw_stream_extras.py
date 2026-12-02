"""What a playlist said about a channel, in the window (core/stream_extras.py
keeps it, core/playlist_extras.py reads it): before anything of a channel
is opened, one only a DRM the app cannot use opens is said so - nothing
opened, what plays left playing - and a ClearKey channel whose keys come
from its key server has them asked off the window's thread, then plays."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..core import stream_extras
from ..core.log import log
from ..core.privacy import for_log
from ..core.workers import run_async
from ..i18n import tr
from .notices import hub_of


class _StreamExtrasMixin:

    def _extras_gate(self, url: str, title: str, again: Callable[[], None]) -> bool:
        """Whether *url* is taken care of here instead of being opened now -
        by the player (_start_playback) or a multiview cell: a channel only a
        DRM the app cannot use opens (said, nothing opened), or a ClearKey
        channel whose keys its key server has yet to give (asked on a
        worker; *again* opens it once they came)."""
        extras = stream_extras.of(url)
        if extras is None:
            return False
        if extras.protected:
            log.info("play: %s - protected by %s, not opened", for_log(title), extras.protected)
            self._extras_refuse(tr("diag_protected", drm=extras.protected))
            return True
        if not stream_extras.needs_license(url):
            return False
        token = getattr(self, "_ck_token", 0) + 1
        self._ck_token = token
        job = hub_of(self).start(tr("clearkey_fetching"), key="clearkey", kind="guide",
                                 mine=True, timeout_ms=40_000)
        from ..core import nerd
        n = nerd.current()
        mine = dict(n.headers(nerd.source()))
        own_ua = n.own_user_agent(nerd.source())
        if own_ua:
            mine["User-Agent"] = own_ua
        log.info("play: %s - its keys asked of its key server", for_log(title))
        run_async(self.pool,
                  lambda: stream_extras.fetch_license(url, extras, person=mine),
                  lambda keys, t=token, j=job: self._extras_license_done(t, j, url, again, keys),
                  lambda _err, t=token, j=job: self._extras_license_done(t, j, url, again, ()))
        return True

    def _extras_license_done(self, token: int, job: int, url: str,
                             again: Callable[[], None], keys: Any) -> None:
        hub_of(self).finish(job)
        if token != getattr(self, "_ck_token", 0):
            return                      # another channel was asked for since
        if keys or stream_extras.keys_for(url):
            again()
        else:
            self._extras_refuse(tr("diag_license_failed"))

    def _extras_refuse(self, text: str) -> None:
        """*text* where it is seen: on the video when nothing plays there,
        else as a passing note - what plays goes on."""
        player = getattr(self, "player", None)
        if player is not None and not getattr(player, "current_url", None):
            self._show_stream_error(text)
            if getattr(self, "_tv_on", False):
                self._tv_refused()
        else:
            self._show_toast(text, 6000)
