"""One optional cross-source retry after live TV has definitively ended.

The lookup is local. Nothing is played to test availability. Only the GUI
thread can detach the old player or start the replacement. Failed proof
of release is terminal: no speculative probe, second candidate or retry.

An attempt that let go of nothing - no other source has the channel, or
nothing could be captured - leaves the channel its ordinary recovery, as
with the switch off: why it does not play is found out and said, and one
that played is tried again for as long as it is left on. Where the other
account is in use, or something began here meanwhile, only the player's own
slow reconnect goes on: no request is made beside another stream.
"""
from __future__ import annotations

import time
from typing import Any

from PyQt6.QtCore import QTimer

from ..core import nerd, privacy, stream_extras
from ..core.every_source import play_key
from ..core.log import log
from ..core.workers import run_async
from ..i18n import tr
from ..services import source_switch
from . import source_capacity, source_release

KEY = "_channel_variants_every_retry"
_WAIT_SECONDS = 5.0


def configured(win: Any) -> bool:
    read = getattr(getattr(win, "settings", None), "value", None)
    return bool(read and read(KEY, "false") == "true")


def shown_on(win: Any) -> bool:
    """Whether Settings' one switch stands on: this one, or Nerd's failover
    that a person turned on while it had a switch of its own - which goes on
    as it did (mw_failover) until the switch here is turned off."""
    n = nerd.current()
    return configured(win) or (n.on and n.flag("nerd_failover"))


def pending(win: Any) -> bool:
    return getattr(win, "_source_retry", None) is not None


def owns_recovery(win: Any) -> bool:
    # Late errors from the stopped file must not start another quick or
    # slow retry after a refused handoff. A new play clears this marker.
    ended = getattr(win, "_source_ended", None)
    return pending(win) or (ended is not None and ended is getattr(win, "_last_playback", None))


def _allowed(win: Any) -> bool:
    if (not configured(win) or not win._auto_reconnect_live()
            or privacy.keeping_nothing() or getattr(win, "_profile_must_pick", False)
            or win._profile_kids() or privacy.private() or privacy.playing_private()
            or win._offline() or win._hs_paired()
            or any(getattr(win, flag, None) for flag in (
                "_hsw_cur", "_hsw_direct", "_hsw_pending", "_playing_catchup",
                "_reconnect_off", "_diag_shown", "_resetting", "_cast_device",
                "_cast_inflight", "_cast_zap_busy", "_multiview_win"))
            or getattr(getattr(win, "cast", None), "active", None) is not None):
        return False
    # The normal player may offer to interrupt other jobs. A background
    # choice must never perform such an action or enter a modal event loop.
    downloads = getattr(win, "downloads", None)
    return ((downloads is None or downloads.current() is None)
            and not any(j["status"] == "recording" for j in win.rec.jobs))


def applies(win: Any) -> bool:
    """Leave ordinary diagnosis (including an event yet to start) alone
    for hand-entered addresses, archives and sessions we cannot move."""
    lp = getattr(win, "_last_playback", None) or {}
    if (lp.get("kind") != "live" or not lp.get("own_buffer", True)
            or lp.get("key") is None or not configured(win)):
        return False
    try:
        row = win._failover_row_for(lp["key"]) or lp.get("item") or {}
        return (row.get("stream_id") is not None and _allowed(win)
                and len(win.playlist_store.playlists()) > 1)
    except Exception:
        return False


def _dropped(win: Any) -> None:
    win._source_ended = win._last_playback
    win._show_stream_error(tr("status_stream_dropped"))


def _ordinary(win: Any, lp: dict) -> None:
    """The end of the reconnects as it is with the switch off (main_window.
    _playback_error's last step): the reason looked for and said, then
    _keep_trying. Nothing of another source plays or was let go."""
    url = lp.get("url")
    if not url:
        _dropped(win)
        return
    win._set_status(tr("status_checking_stream"), emphasis=True)
    if getattr(win, "_player_fs", False) and win.player:
        win.player.set_overlay_info(tr("status_checking_stream"))
    win._diagnose_stream_failure(url)


def try_once(win: Any, *, eof: bool) -> bool:
    """True when this takes over from the normal end-of-retry path."""
    if owns_recovery(win):
        return True
    lp = getattr(win, "_last_playback", None) or {}
    if not applies(win):
        return False
    try:
        key = lp.get("key")
        if key != getattr(win, "_source_switched_to", None):
            sid = (win._failover_row_for(key) or lp.get("item") or {}).get("stream_id")
            release = source_release.capture(win.player) if sid is not None else None
            if release is not None and isinstance(sid, (int, str)):
                job = _Attempt(win, lp, release, eof, sid)
                # Invalidate scheduled callbacks before yielding to the event loop.
                win._diag_gen = getattr(win, "_diag_gen", 0) + 1
                win._slow_reconnect_armed = False
                win._source_retry = job
                run_async(win.pool, job.lookup, job.found, job.failed)
                return True
    except Exception as exc:
        win._source_retry = None
        log.debug("automatic source switch unavailable (%s)", type(exc).__name__)
    # For a normal EOF, ordinary slow recovery on the SAME source still
    # applies.
    if eof:
        return False
    if lp.get("key") == getattr(win, "_source_switched_to", None):
        # The channel it switched to failed too: never back and forth, and
        # no probe of the other source's stream.
        _dropped(win)
        return True
    # Nothing was let go and nothing of another source plays: the diagnosis
    # is the caller's next step (it does not chain Nerd's less strict lookup
    # while this switch is on).
    return False


class _Attempt:
    def __init__(self, win: Any, lp: dict, release: source_release.Release,
                 eof: bool, sid: int | str):
        self.win, self.lp, self.release, self.eof = win, lp, release, eof
        self.player = win.player
        self.origin = win._conn_player_source()
        self.row = dict(win._failover_row_for(lp["key"]) or lp["item"])
        self.lookup = source_switch.prepare(win._sa_store(), win._sa_plans(),
                                            win.settings, self.origin, sid)
        self.token = (win._sa_who(), win._sa_play_gen, win._failover_gen,
                      getattr(win, "_profile_gen", 0))
        self.target: source_switch.Candidate | None = None
        self.started_release = False

    def current(self) -> bool:
        w = self.win
        if w._source_retry is not self:
            return False
        if (w._last_playback is not self.lp or self.player is not w.player
                or getattr(w, "_reconnect_off", False)
                or self.token != (w._sa_who(), w._sa_play_gen, w._failover_gen,
                                  getattr(w, "_profile_gen", 0))):
            w._source_retry = None
            return False
        return True

    def failed(self, _error=None, *, busy: bool = False) -> None:
        """*busy*: the other account is in use, or something began here
        meanwhile - no request of the app's own is made beside it."""
        if self.current():
            self.win._source_retry = None
            if self.started_release:
                _dropped(self.win)
            elif self.eof or busy:
                self.win._arm_slow_reconnect()
            else:
                _ordinary(self.win, self.lp)

    def valid(self) -> bool:
        if not self.current():
            return False
        w = self.win
        try:
            if (_allowed(w) and w._conn_player_source() == self.origin
                    and self.row == (w._failover_row_for(self.lp["key"]) or self.lp.get("item"))
                    and self.lookup.current(w._sa_store(), w._sa_plans(), w.settings)):
                return True
        except Exception as exc:
            log.debug("automatic source check unavailable (%s)", type(exc).__name__)
        self.failed(busy=True)
        return False

    def found(self, target: source_switch.Candidate | None) -> None:
        if target is None or not target.matches_origin(self.row):
            self.failed()
            return
        if not self.valid():
            return
        # Preserve normal EOF recovery on the original channel when the
        # destination is already reserved. This never authorises playback.
        if not source_capacity.available(self.win, target.plan.source.id, preflight=True):
            self.failed(busy=True)
            return
        self.target = target
        self.started_release = True
        if not self.release.begin():
            self.failed()
            return
        self.deadline = time.monotonic() + _WAIT_SECONDS
        self.wait()

    def wait(self) -> None:
        if not self.current():
            return
        if time.monotonic() >= self.deadline:
            self.failed()
            return
        if not self.release.ready():
            QTimer.singleShot(60, self.wait)
            return
        if not self.valid():
            return
        assert self.target is not None
        self.player.current_url = None
        w = self.win
        if not source_capacity.available(w, self.target.plan.source.id):
            self.failed()
            return
        fmt = str(w.settings.value("stream_format", "ts"))
        target = self.target
        run_async(w.pool, lambda: target.address(fmt), self.open, self.failed)

    def open(self, url: str) -> None:
        if not self.valid():
            return
        w, target = self.win, self.target
        assert target is not None
        source = target.plan.source
        if (not url or not url.lower().startswith(("http://", "https://"))
                or url == self.lp.get("url") or stream_extras.of(url) is not None
                or not self.release.ready() or not source_capacity.available(w, source.id)):
            self.failed()
            return
        item = target.item
        name = str(item.get("name") or source.name)
        key = play_key(source.id, item["stream_id"])
        old = w._failover_source, w._failover_url, w._failover_named, w._failover_row, w._failover_key
        w._source_retry = None
        w._source_switched_to = key
        try:
            w._play_other_source(dict(target.plan.playlist), item, url,
                                 f"{name} · {source.name}", named=True)
        finally:
            if w._last_playback is self.lp:
                # A guard (e.g. VPN) refused the start. Don't mislabel or
                # reassign the player's connection to the rejected account.
                w._failover_source, w._failover_url, w._failover_named, w._failover_row, w._failover_key = old
                nerd.set_source(old[0] or w.playlist_store.active())
                w._source_switched_to = None
        if w._last_playback is self.lp:
            _dropped(w)
        elif w._last_playback and w._last_playback.get("key") == key:
            w._show_toast(tr("failover_playing", name=name, source=source.name), 6000)
