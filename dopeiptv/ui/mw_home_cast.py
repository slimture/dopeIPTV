"""MainWindow mixin: a live channel cast through the paired home server, on
the channel's one connection (core/server_watch.open_cast; the server's side
is services/server_sessions.py's ``cast``).

A channel of a source the server serves, that this computer watches through
it (a device that only watches, or "Watch through the server" on), goes to a
TV the same way: a session of the server's for the cast, read by the TV - a
DLNA TV or a Kodi at its own address, a Chromecast's or an Apple TV's
converter on this computer (``HERE``) - over plain http on the server's
tuner port. Nothing of the provider's is opened here: the TV is on the
connection the server holds for everyone on that channel, so a device that
only watches casts too. The cast's session is made before the player here
lets go of the channel (both on the one connection meanwhile), ends as the
cast does, and a change of channel on the TV replaces it.
"""
from __future__ import annotations

import ipaddress
import socket
from typing import Any

from ..core import privacy
from ..core.log import log
from ..core.privacy import for_log
from ..i18n import LocalizedError, tr

#: What the server's refusal of a cast is said as (core/server_link's
#: codes); any other: ``cast_err_server``.
_WHY = {"full": "hsw_full_status", "conflict": "hsw_full_status", "busy": "hs_err_busy",
        "private": "hsw_private_status", "no_data": "hsw_no_data",
        "scope": "hs_err_scope", "kids": "hs_err_scope", "gone": "hs_err_gone",
        "unreachable": "hs_err_unreachable"}


def _sw() -> Any:
    from ..core import server_watch
    return server_watch


def _sl() -> Any:
    from ..core import server_link
    return server_link


class _HomeCastMixin:
    """MainWindow mixin: casting a channel through the home server."""

    #: The server's session the TV reads now ("" for none): kept apart from
    #: the cast's context, which a cast window opened and closed again
    #: replaces - ended as the cast ends, replaced by the next one.
    _hs_cast_sid = ""

    def _hs_cast_plan(self, it: Any, source_id: str | None = None
                      ) -> tuple[str, str, bool] | None:
        """(the server's source, the channel, private) when live channel row
        *it* - of *source_id*, else of the source in use - would play
        through the paired server here; None when it is the provider's."""
        paired = self._hs_paired()
        if paired is None or not paired.may("watch"):
            return None
        if not isinstance(it, dict) or it.get("stream_id") is None:
            return None
        from ..core import offline
        if offline.on():
            return None
        if not (_sl().watch_here(self.settings) or not paired.may("control")):
            return None
        local = self._cast_source_of(source_id)
        if not local:
            return None
        _known, matches = self._hs_account_sources(local)
        source = self._hs_live_source(local)
        if not source or (source not in matches and source not in self._hs_served()):
            return None
        key = self._item_key(it)
        return source, str(it["stream_id"]), bool(privacy.playback_private("live", key))

    def _hs_cast_receiver(self, name: str) -> str:
        """(off the window's thread) Who reads a cast to device *name*: the
        converter here for a Chromecast or an Apple TV (``HERE``), the
        device's own address for a DLNA TV or a Kodi (a name looked up)."""
        cast = self.cast
        takes = getattr(cast, "takes_feed", None)
        if callable(takes) and takes(name):
            return _sw().HERE
        where = str(getattr(cast, "where", lambda _n: "")(name) or "").strip("[]")
        try:
            return str(ipaddress.ip_address(where))
        except ValueError:
            pass
        from ..core import offline
        if where and not offline.host_refusal(where):
            try:
                for info in socket.getaddrinfo(where, None, type=socket.SOCK_STREAM):
                    return str(info[4][0]).split("%", 1)[0]
            except OSError as e:
                log.info("cast: the device's name did not resolve (%s)", e)
        raise LocalizedError("cast_err_server")

    def _hs_cast_open(self, name: str, plan: tuple[str, str, bool], replaces: str = "") -> Any:
        """(off the window's thread) The server's cast of *plan* to device
        *name*: a server_watch.Cast - LocalizedError when it cannot be had."""
        paired = self._hs_paired()
        if paired is None:
            raise LocalizedError("cast_err_server")
        receiver = self._hs_cast_receiver(name)
        source, stream, private = plan
        try:
            got = _sw().open_cast(paired, source, stream, receiver, private, replaces)
        except Exception as e:  # noqa: BLE001 - said as the server's refusal
            log.info("cast: the home server would not cast the channel (%s)", e)
            raise LocalizedError(_WHY.get(str(getattr(e, "code", "")), "cast_err_server")) from e
        log.info("cast: through the home server, on its connection to the channel")
        return got

    def _hs_cast_took(self, got: Any) -> None:
        """The server's cast *got* is the one the TV reads from now on (the
        one it replaced is gone there)."""
        self._hs_cast_sid = str(getattr(got, "session", "") or "")

    def _hs_cast_end(self, sid: str | None = None) -> None:
        """The server's cast ended there - *sid*, else the one the TV reads -,
        its channel let go at once when nobody else watches it."""
        if sid is None:
            sid, self._hs_cast_sid = self._hs_cast_sid, ""
        if sid:
            self._hsw_end_soon([sid], at_once=True)

    def _hs_cast_drop(self, sid: str | None = None) -> None:
        """(off the window's thread) As ``_hs_cast_end``, now: before the
        provider's stream goes to the TV in its place, so the server's
        connection to the channel is gone first."""
        if sid is None:
            sid, self._hs_cast_sid = self._hs_cast_sid, ""
        paired = self._hs_paired()
        if not sid or paired is None:
            return
        from .mw_home_watch import _end_all
        _end_all(paired, [sid], at_once=True)

    def _hs_cast_via(self, it: Any, source_id: str | None = None) -> bool:
        """The cast window for live channel *it* when it goes through the
        paired server (``_hs_cast_plan``) - True; False when it is the
        provider's to cast as before. A device that only watches casts so
        too: nothing here opens the provider."""
        plan = self._hs_cast_plan(it, source_id)
        if plan is None:
            return False
        from .cast_dialog import CastDialog
        src = self._cast_source_of(source_id)
        title = it.get("name") or it.get("title") or "dopeIPTV"
        if not getattr(self, "_cast_device", None):
            self._cast_drop_feed()
        self._cast_release_buffer()
        # The server's address at home, no source's headers or route.
        self._cast_route_from(src, outside=True)
        self._cast_ctx = {
            "source_id": src, "sid": it.get("stream_id"), "archive": False,
            "title": title, "group": None, "key": self._item_key(it), "item": it,
            "resume": getattr(self, "resume", None),
            "history": getattr(self, "history", None),
            "series_ctx": None, "kind": "live", "row_url": "", "row_source": "",
            "feed": None, "archive_from": None, "buffer": None, "buffer_hold": None,
            "server": plan,
        }
        CastDialog(self, "", title, self._local_codecs(), self._local_audio_index(), 0.0,
                   self._local_tracks(it), probe=False, live=True).exec()
        return True

    def _hs_cast_zap(self, url: str, title: str, icon_url: Any, key: Any,
                     item: Any) -> bool | None:
        """A live channel picked while a cast runs, through the paired server
        (``_hs_cast_plan``): the TV moved to it on the server's connection
        (``replaces``) - True; None when it is the provider's (mw_cast's
        ``_cast_zap`` goes on as before)."""
        plan = self._hs_cast_plan(item)
        if plan is None:
            return None
        if self._cast_refused_row(item, url):
            return True
        timer = getattr(self, "_preview_timer", None)
        if timer is not None:
            timer.stop()
        device = self._cast_device
        old = self._cast_ctx or {}
        if old.get("sid") is not None and old.get("key") == key:
            log.info("cast: that channel is on %s already", device)
            return True
        kodi = self._kodi_plain_ask(device) if self._cast_is_kodi(device) else "send"
        if not kodi:
            return True                 # its login not sent: the TV left as it is
        src = self._cast_source_of()
        self._cast_route_from(src, outside=True)
        self._save_cast_position()
        self._failover_leave(url, key)
        self._trakt_stop_current()
        self._simkl_stop_current()
        self._ms_leave()
        if old.get("sid") is not None and old.get("item"):
            self._prev_live_item = old["item"]
        self._cast_drop_feed()
        self._cast_release_buffer()
        self._cast_ctx = {
            "source_id": src, "sid": item.get("stream_id"), "archive": False,
            "title": title, "group": None, "key": key, "item": item,
            "history": getattr(self, "history", None),
            "kind": "live", "row_url": "", "row_source": "",
            "url": "", "source": "", "codecs": [], "height": 0, "fps": 0.0,
            "audio": None, "subs": None, "duration": 0.0, "tracks": {},
            "server": plan,
            "_zap_pending": True,
            "_kodi_https": kodi == "https",
        }
        self._last_playback = {"url": url, "title": title, "icon_url": icon_url,
                               "key": key, "kind": "live", "item": item,
                               "series_ctx": None}
        log.info("cast: zapping %s to %s through the home server", device, for_log(title))
        self._set_status(tr("cast_starting", name=device))
        self.show_cast_strip(device, title)
        self._cast_zap_send()
        return True

    def _hs_cast_zap_open(self, device: str, ctx: dict, gen: int) -> None:
        """(off the window's thread, mw_cast's ``_cast_zap_work``) The
        server's cast of the channel picked, in place of the one the TV
        reads: its address into *ctx*. Stopped meanwhile (*gen*): let go."""
        got = self._hs_cast_open(device, ctx["server"], self._hs_cast_sid)
        if gen != self._cast_zap_gen:
            self._hs_cast_drop(got.session)
            raise LocalizedError("cast_stopped")
        self._hs_cast_took(got)
        ctx.update(url=got.url, source=got.url, row_url=got.url, row_source=got.url)
