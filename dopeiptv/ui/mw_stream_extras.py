"""What a playlist said about a channel, in the window (core/stream_extras.py
keeps it, core/playlist_extras.py reads it): before anything of a channel
is opened, one only a DRM the app cannot use opens is said so - nothing
opened, what plays left playing - and a ClearKey channel whose keys come
from its key server has them asked off the window's thread, then plays.
One the app would decrypt into the rewind buffer has its manifest read
first, once: a finished file plays straight from its server with its keys
(core/stream_extras.look_on_demand). And a stream whose decoders say its
key does not fit is stopped and said so (``_extras_keys_wrong``, from the
player: media/key_watch.py)."""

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

    def _extras_gate(self, url: str, title: str, again: Callable[[], None],
                     look: bool = True) -> bool:
        """Whether *url* is taken care of here instead of being opened now -
        by the player (_start_playback) or a multiview cell: a channel only a
        DRM the app cannot use opens (said, nothing opened), a ClearKey
        channel whose keys its key server has yet to give (asked on a
        worker; *again* opens it once they came), or - with *look*, the
        player's: a cell has no rewind buffer - one the app would decrypt
        into the buffer whose manifest is not read yet (read on a worker:
        whether it is a finished file, then *again*)."""
        extras = stream_extras.of(url)
        if extras is None:
            return False
        if extras.protected:
            log.info("play: %s - protected by %s, not opened", for_log(title), extras.protected)
            self._extras_refuse(tr("diag_protected", drm=extras.protected))
            return True
        if not stream_extras.needs_license(url):
            from ..core import decrypt_here
            if look and decrypt_here.wants_look(url):
                self._extras_look(url, title, extras, again)
                return True
            return False
        token = getattr(self, "_ck_token", 0) + 1
        self._ck_token = token
        job = hub_of(self).start(tr("clearkey_fetching"), key="clearkey", kind="guide",
                                 mine=True, timeout_ms=40_000)
        mine = self._extras_person()
        log.info("play: %s - its keys asked of its key server", for_log(title))
        run_async(self.pool,
                  lambda: stream_extras.fetch_license(url, extras, person=mine),
                  lambda keys, t=token, j=job: self._extras_license_done(t, j, url, again, keys),
                  lambda _err, t=token, j=job: self._extras_license_done(t, j, url, again, ()))
        return True

    @staticmethod
    def _extras_person() -> dict[str, str]:
        """The person's own headers for the source in use (Nerd's), its own
        user agent among them - over the playlist's, as the player sends."""
        from ..core import nerd
        n = nerd.current()
        mine = dict(n.headers(nerd.source()))
        own_ua = n.own_user_agent(nerd.source())
        if own_ua:
            mine["User-Agent"] = own_ua
        return mine

    def _extras_look(self, url: str, title: str, extras: Any,
                     again: Callable[[], None]) -> None:
        """Whether *url* is a finished file, read from its manifest on a
        worker; *again* opens it then, whatever came - a manifest that
        could not be read is not asked again for a while, so this never
        loops (core/stream_extras.kind_known)."""
        token = getattr(self, "_ck_token", 0) + 1
        self._ck_token = token
        log.info("play: %s - its manifest read first: a file or a stream that goes on",
                 for_log(title))

        def done(_got: Any = None, t: int = token) -> None:
            if not stream_extras.kind_known(url):
                stream_extras.note_kind(url, None)
            if t == getattr(self, "_ck_token", 0):
                again()

        mine = self._extras_person()
        run_async(self.pool, lambda: stream_extras.look_on_demand(url, extras, person=mine),
                  done, lambda _err: done())

    def _extras_keys_wrong(self) -> None:
        """The player's decoders said the stream's key does not fit (media/
        key_watch.py): stopped as Stop stops it - never played on as a
        mess of blocks, nor reconnected - and said where it is seen."""
        player = getattr(self, "player", None)
        if player is None:
            return
        log.warning("play: a ClearKey key that does not fit - stopped")
        player.stop()
        self._extras_refuse(tr("diag_key_mismatch"))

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
