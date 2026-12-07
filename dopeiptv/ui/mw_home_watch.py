"""Watching through the home server in the window (`_HomeWatchMixin`;
docs/design/server-api.md 9, step 4; core/server_watch.py asks the server,
core/server_relay.py hands its stream on): with Settings > Home server's
"Watch through the server" on - on by default once paired - a live channel
of a source the server serves plays through a session of the server's,
never a connection of this computer's own; everything else of a served
source that this computer opens itself is told to the server as a direct
hold.

The gate (``_hs_gate``) is the playback path's, before its guards: what it
needs of the server is asked off the window's thread, then the play starts
again through the whole path (``go``) - its guards asked then, and nothing
played when Stop, another profile or another source came meanwhile (the
generation, ``_hsw_same``). A channel the server refuses leaves what plays
playing (``replaces`` keeps the old one on the server): a full account says
who holds it - Join their channel (looked up among the channels the lists
show), Stop it on their device (admin, asked first), or Cancel -, never
"play anyway"; a reconnect only says so in the status line. A server that
does not answer is remembered about a minute: what plays then plays at once
where the account has room, else the person is asked - never on a
reconnect, which holds and says so.

The player takes the session through its live hook (``_live_hook_any``,
one play's): the rewind buffer reads the relay's address for it, else mpv
does, and anything that fails there raises LiveHookRefused - never the
provider's address in its place. A direct hold (a film, catch-up, an
external player - at most EXTERNAL_MAX_S, or to the next play) is asked
about first when the account is full or its limit is not known, renewed
with the server's counts every minute while a served source plays (counts
older than five minutes are not used), and ended with Stop, the next play
or the window's close (best effort, on a thread of its own). A channel the
server let go of is asked for again once, quietly; a full account then
stops it as Stop does and says why.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

from PyQt6 import sip
from PyQt6.QtCore import QTimer

from ..core import privacy
from ..core.connections import Use
from ..core.log import log
from ..core.workers import run_async
from ..i18n import tr

#: How often the server is asked while a served source plays (renewals, its
#: counts): core/server_watch.RENEW_S.
TICK_MS = 60_000
#: The key of a channel's buffer read through the server: its own, never the
#: buffer of the same channel read from the provider (a session keeps the
#: way it was made with).
BUFFER_PREFIX = "srv:"


def _sw() -> Any:
    from ..core import server_watch
    return server_watch


def _sl() -> Any:
    from ..core import server_link
    return server_link


def _relay_open(url: str, **kw: Any) -> Any:
    """The rewind buffer's way to the relay on loopback: no proxy, no
    redirect, nothing of the source's - the relay asks the server itself."""
    from ..core._lazy_requests import requests
    s = requests.Session()
    s.trust_env = False
    return s.get(url, stream=True, timeout=kw.get("timeout"), allow_redirects=False,
                 headers={"User-Agent": "dopeIPTV"})


def _relay_ingest(url: str, store: Any) -> Any:
    from ..core.dvr_ingest import Ingest
    return Ingest(url, store, opener=_relay_open)


@dataclass
class _Plan:
    """What the gate makes of a play of a served source."""
    source: str
    stream: str
    key: Any
    kind: str
    url: str
    title: str
    private: bool
    live: bool          # through the server's session; else told as a direct hold

    @property
    def ident(self) -> tuple:
        return (self.source, self.stream, str(self.key), self.url)


@dataclass
class _Live:
    """A channel this computer reads through the server."""
    sid: str
    alias: str
    source: str
    stream: str
    key: str
    url: str
    private: bool
    opened: float
    dvr: Any = None


@dataclass
class _Direct:
    """What this computer plays of a served source without it, told."""
    sid: str
    source: str
    since: float
    key: str = ""
    until: float | None = None      # an external player's: renewed until then


def _end_all(paired: Any, sids: list[str]) -> None:
    sw = _sw()
    for sid in sids:
        try:
            sw.end(paired, sid)
        except Exception as e:  # noqa: BLE001 - best effort
            log.debug("home server: a session not ended: %s", e)


class _HomeWatchMixin:
    """MainWindow mixin: watching through the home server."""

    _hsw_gen = 0
    _hsw_cur: _Live | None = None
    _hsw_kept: list | None = None
    _hsw_ready: tuple | None = None
    _hsw_pending: tuple | None = None
    _hsw_inflight: dict | None = None
    _hsw_direct: _Direct | None = None
    _hsw_counts: Any = None
    _hsw_reach: Any = None
    _hsw_timer: QTimer | None = None
    _hsw_bypass: tuple | None = None
    _hsw_down_ok: float = 0.0
    _hsw_ticking = False

    # -- the generation ----------------------------------------------------------------------
    def _hsw_stamp(self) -> tuple:
        return (self._hsw_gen, id(getattr(self, "client", None)),
                getattr(self, "_profile_gen", 0))

    def _hsw_same(self, stamp: tuple) -> bool:
        return not sip.isdeleted(self) and stamp == self._hsw_stamp()

    def _hsw_reach_now(self) -> Any:
        if self._hsw_reach is None:
            self._hsw_reach = _sw().Reach()
        return self._hsw_reach

    # -- what a play is -------------------------------------------------------------------
    def _hsw_plan(self, url: str, key: Any, kind: str, item: Any, catchup: bool,
                  own_buffer: bool, to_cast: bool, title: str) -> _Plan | None:
        """A play of a source the paired server serves, or None: nothing of
        the server's in it."""
        paired = self._hs_paired()
        if paired is None or not paired.may("watch"):
            return None
        if kind not in ("live", "movie", "episode", "vod") or not own_buffer:
            return None
        from ..core import connections, offline
        if not connections.is_network(url) or offline.on():
            return None
        source, stream = self._hsw_source_of(key, item)
        self._hs_sources_soon()
        if not source or source not in self._hs_served():
            return None
        if not self._hsw_quiet_ok(url, kind, item, key, to_cast):
            return None
        # No embedded player (libmpv missing): an external mpv plays it,
        # told as a direct hold.
        live = (kind == "live" and not catchup and bool(stream)
                and getattr(self, "player", None) is not None
                and _sl().watch_here(self.settings))
        return _Plan(source, stream, key, kind, url, title,
                     bool(privacy.playback_private(kind, key)), live)

    def _hsw_source_of(self, key: Any, item: Any) -> tuple[str, str]:
        """(source id, the channel's stream id) of what is about to play:
        failover's or another source's row, else the source in use's."""
        fo = getattr(self, "_failover_source", None)
        if fo is not None and key is not None and key == getattr(self, "_failover_key", None):
            row = getattr(self, "_failover_row", None) or {}
            return str(fo.get("id") or ""), str(row.get("stream_id") or "")
        stream = item.get("stream_id") if isinstance(item, dict) else None
        return self._conn_source(), ("" if stream is None else str(stream))

    def _hsw_quiet_ok(self, url: str, kind: str, item: Any, key: Any, to_cast: bool) -> bool:
        """Whether the playback path's own guards would let it through - said
        by nobody: what they would refuse goes their way, no server asked."""
        try:
            if to_cast and getattr(getattr(self, "cast", None), "active", None) is not None:
                return False            # a running cast takes it (mw_cast)
            from ..core import nerd
            if nerd.blocks_stream(url, (nerd.source() or {}).get("_kind")):
                return False
            if not self._kids_ok(kind, item, key):
                return False            # the kids profile's door says it
        except Exception as e:  # noqa: BLE001 - the path's own guards decide
            log.debug("home server: not looked at before the guards: %s", e)
            return False
        return True

    # -- the gate ---------------------------------------------------------------------------
    def _hs_gate(self, url: str, title: str, key: Any, kind: str, item: Any, catchup: bool,
                 own_buffer: bool, to_cast: bool, reconnect: bool,
                 again: Callable[[], None]) -> bool:
        """(the playback path, before its guards) True when the play is the
        gate's: asked of the server off the window's thread and started
        again through the path (*again*) once it may - or not at all."""
        pend = self._hsw_pending
        if pend is not None and not self._hsw_promised(pend[0]):
            # Made ready for a play that never reached the player: let go.
            self._hsw_pending = None
            self._hsw_end_soon([pend[1].session])
        try:
            plan = self._hsw_plan(url, key, kind, item, catchup, own_buffer, to_cast, title)
        except Exception as e:  # noqa: BLE001 - never in the way of playback
            log.warning("home server: the play not looked at (%s) - played as before", e)
            return False
        if plan is None:
            return False

        def go() -> None:
            if reconnect:
                self._reconnect_key = key       # still the app's reconnect, second time round
            if not plan.live:
                again()
                return
            # A channel made ready on the server: while the path runs again,
            # the player's hook takes its session - or nothing at all, never
            # the provider's address (_live_hook_any); one the path left
            # unplayed (a guard said no) let go there as it returns.
            promised = f"{plan.kind}:{plan.key}"
            inflight = self._hsw_inflight = self._hsw_inflight or {}
            inflight[promised] = inflight.get(promised, 0) + 1
            try:
                again()
            finally:
                inflight[promised] -= 1
                if not inflight[promised]:
                    del inflight[promised]
                    pend = self._hsw_pending
                    if pend is not None and pend[0] == promised:
                        self._hsw_pending = None
                        self._hsw_end_soon([pend[1].session])
                        self._live_hook_sync()
        bypass, self._hsw_bypass = self._hsw_bypass, None
        if bypass is not None and bypass[0] == plan.ident:
            if not bypass[1]:
                self._hsw_hold_soon(plan, self._hsw_until())
            return False                        # asked, or room: played here, told
        if plan.live:
            return self._hsw_live_gate(plan, go, reconnect)
        return self._hsw_direct_gate(plan, go, reconnect)

    # -- a live channel through the server ---------------------------------------------------
    def _hsw_live_gate(self, plan: _Plan, go: Callable[[], None], reconnect: bool) -> bool:
        ready, self._hsw_ready = self._hsw_ready, None
        if ready is not None:
            stamp, ident, opened = ready
            if ident == plan.ident and self._hsw_same(stamp):
                # Its session is open: the player takes it (the live hook),
                # for this play alone (go() lets it go as the path returns).
                old, self._hsw_pending = self._hsw_pending, (
                    f"{plan.kind}:{plan.key}", opened, plan)
                if old is not None:
                    self._hsw_end_soon([old[1].session])
                self._live_hook_sync()
                return False
            self._hsw_end_soon([opened.session])
        if self._hsw_reach_now().down():
            return self._hsw_unanswered(plan, go, reconnect)
        paired = self._hs_paired()
        cur = self._hsw_cur
        replaces = cur.sid if cur is not None and not self._hsw_read_by_recording(cur) else ""
        own_direct = self._hsw_direct.sid if self._hsw_direct is not None else ""
        if self._hsw_playing_direct_here():
            self._hsw_stop_first(plan)
        self._hsw_gen += 1
        stamp = self._hsw_stamp()
        sw = _sw()

        def work() -> Any:
            if own_direct:
                sw.end(paired, own_direct)      # its own film is what the channel replaces
            return sw.open_session(paired, plan.source, plan.stream, plan.private, replaces)

        def done(opened: Any) -> None:
            if not self._hsw_same(stamp):
                self._hsw_end_soon([opened.session])
                return
            self._hsw_reach_now().note(True)
            if own_direct and self._hsw_direct is not None and self._hsw_direct.sid == own_direct:
                self._hsw_direct = None
            self._hsw_ready = (stamp, plan.ident, opened)
            go()

        def failed(err: Any) -> None:
            if self._hsw_same(stamp):
                self._hsw_refused(plan, err, go, reconnect)
        self._hsw_job(work, done, failed)
        return True

    def _hsw_refused(self, plan: _Plan, err: Any, go: Callable[[], None],
                     reconnect: bool) -> None:
        """The server did not open the channel: what plays plays on."""
        sl = _sl()
        code = getattr(err, "code", sl.UNREACHABLE)
        log.info("home server: a channel not opened there (%s)", code)
        if code == sl.FULL:
            self._hsw_full(plan, _sw().read_holders(getattr(err, "error", None)), go, reconnect)
        elif code == sl.PRIVATE:
            self._hsw_private(plan, go, reconnect)
        elif code == sl.NO_DATA:
            self._hsw_say(tr("hsw_no_data"), reconnect)
        elif code == sl.CONFLICT:
            self._hsw_say(tr("hsw_conflict"), reconnect)
        elif code in (sl.NOT_FOUND, sl.SCOPE, sl.KIDS):
            # Not a channel the server serves this device: played here,
            # told as a direct hold - asked first where it may be too many.
            plan.live = False
            self._hsw_direct_gate(plan, go, reconnect)
        else:
            if code == sl.UNREACHABLE:
                self._hsw_reach_now().note(False)
            self._hsw_unanswered(plan, go, reconnect)

    def _hsw_say(self, text: str, reconnect: bool) -> None:
        """A refusal: what plays plays on - said beside it, on the video when
        nothing plays, in the status line on a reconnect."""
        if reconnect:
            self._set_status(text, error=True)
        elif self._stoppable():
            self._show_toast(text, 6000)
        else:
            self._show_stream_error(text)

    def _hsw_unanswered(self, plan: _Plan, go: Callable[[], None], reconnect: bool) -> bool:
        """The server does not answer: played here at once where the account
        has room, else asked - never on a reconnect, which holds."""
        if self._hsw_room(plan) is True or self._hsw_zap_here():
            self._hsw_play_here(plan, go)
            return True
        if reconnect:
            log.info("home server: does not answer - a reconnect not opened past it")
            self._set_status(tr("hsw_unanswered_status"), error=True)
            return True
        idx = self._choice_dialog(tr("hs_title"), tr("hsw_unanswered_body"),
                                  [(tr("common_cancel"), "primary"),
                                   (tr("hsw_play_here"), "normal")])
        if idx == 1:
            self._hsw_down_ok = time.monotonic() + _sw().UNREACHABLE_S
            self._hsw_play_here(plan, go)
        return True

    def _hsw_zap_here(self) -> bool:
        """Whether this play takes the place of one the person let play here
        past the question a moment ago (UNREACHABLE_S): the player's own
        connection, not one more - so a zap is not asked about again."""
        d = self._hsw_direct
        return (time.monotonic() < self._hsw_down_ok and d is not None and d.until is None
                and self._stoppable())

    def _hsw_play_here(self, plan: _Plan, go: Callable[[], None]) -> None:
        """Played here, past the gate once: told as a direct hold."""
        plan.live = False
        self._hsw_bypass = (plan.ident, False)
        go()

    def _hsw_private(self, plan: _Plan, go: Callable[[], None], reconnect: bool) -> None:
        """No memory on the server for a private channel: played here
        directly, asked first (never on the disk there)."""
        if reconnect:
            self._set_status(tr("hsw_private_status"), error=True)
            return
        idx = self._choice_dialog(tr("hs_title"), tr("hsw_private_body"),
                                  [(tr("common_cancel"), "primary"),
                                   (tr("hsw_play_here"), "normal")])
        if idx == 1:
            self._hsw_play_here(plan, go)

    # -- a full account ---------------------------------------------------------------------
    def _hsw_who(self, holders: list) -> str:
        parts: list[str] = []
        for h in holders:
            if h.server:
                parts.append(tr("hsw_h_server_title", title=h.recording) if h.recording
                             else tr("hsw_h_server"))
            elif h.taken:
                parts.append(tr("hsw_h_taken"))
            elif h.private:
                parts.append(tr("hsw_h_private", device=h.device))
            elif h.direct:
                parts.append(tr("hsw_h_direct_title", device=h.device, title=h.title) if h.title
                             else tr("hsw_h_direct", device=h.device))
            elif h.channel:
                parts.append(tr("hsw_h_channel", device=h.device, channel=h.channel))
            else:
                parts.append(tr("hsw_h_taken"))
        return tr("onb_list_sep").join(parts) or tr("hsw_h_taken")

    def _hsw_full(self, plan: _Plan, holders: list, go: Callable[[], None],
                  reconnect: bool) -> None:
        """Every connection is in use: who holds them said; Join their
        channel, Stop it on their device (admin), or Cancel. On a reconnect
        only the status line says it - no question over what dropped."""
        who = self._hsw_who(holders)
        if reconnect:
            self._set_status(tr("hsw_full_status"), error=True)
            return
        chans = [h for h in holders if h.channel and h.source == plan.source and h.stream
                 and not h.private]
        if not chans or plan.source != self._conn_source():
            self._hsw_full_ask(plan, who, [], {}, go)
            return
        client, stamp = getattr(self, "client", None), self._hsw_stamp()
        from .mw_commands import _rows_job

        def found(rows: Any) -> None:
            if not self._hsw_same(stamp) or client is not getattr(self, "client", None):
                return
            shown = {str(r.get("stream_id")): r for r in self._chno_rows(list(rows or []))}
            self._hsw_full_ask(plan, who, chans, shown, go)

        def failed(_e: Any = None) -> None:
            if self._hsw_same(stamp):
                self._hsw_full_ask(plan, who, chans, {}, go)
        run_async(self.pool, _rows_job(self, client), found, failed)

    def _hsw_full_ask(self, plan: _Plan, who: str, chans: list, shown: dict,
                      go: Callable[[], None]) -> None:
        paired = self._hs_paired()
        options: list[tuple[str, str]] = []
        acts: list[Callable[[], None]] = []
        joined: set[str] = set()
        for h in chans:
            row = shown.get(h.stream)
            if row is not None and h.stream not in joined and h.stream != plan.stream:
                joined.add(h.stream)
                options.append((tr("hsw_join", channel=h.channel), "primary"))
                acts.append(lambda row=row: self.play_live_channel(row))
        if paired is not None and paired.may("admin"):
            for h in chans:
                if h.sessions:
                    options.append((tr("hsw_stop", device=h.device), "normal"))
                    acts.append(lambda h=h: self._hsw_stop_theirs(plan, h, go))
        options.append((tr("common_cancel"), "normal"))
        idx = self._choice_dialog(tr("hsw_full_title"), tr("hsw_full_body", who=who), options)
        if idx is not None and 0 <= idx < len(acts):
            acts[idx]()

    def _hsw_stop_theirs(self, plan: _Plan, holder: Any, go: Callable[[], None]) -> None:
        """(admin) Their channel stopped on their device - asked first - and
        this one opened in its place."""
        from . import message_box
        if not message_box.confirm(self, tr("hsw_stop", device=holder.device),
                                   tr("hsw_stop_body", device=holder.device,
                                      channel=holder.channel, target=plan.title),
                                   danger=True, default_yes=False,
                                   yes=tr("hsw_stop", device=holder.device),
                                   no=tr("common_cancel")):
            return
        paired, stamp = self._hs_paired(), self._hsw_stamp()
        sids = list(holder.sessions)
        log.info("home server: a device's channel stopped there to watch here")

        def done(_r: Any) -> None:
            if self._hsw_same(stamp):
                go()
        self._hsw_job(lambda: _end_all(paired, sids), done, lambda _e: done(None))

    # -- a direct hold ------------------------------------------------------------------------
    def _hsw_direct_gate(self, plan: _Plan, go: Callable[[], None], reconnect: bool) -> bool:
        """A film, catch-up or a channel the server does not take: played
        here and told first. Asked about when the account is full or its
        limit is not known; the channel this computer reads through the
        server ended there before the film opens - one connection - and
        only once it is to play (a Cancel leaves it playing)."""
        direct = self._hsw_direct
        if reconnect and direct is not None and direct.key == str(plan.key):
            return False                        # its own connection again: still told
        cur = self._hsw_cur
        cur = cur if cur is not None and not self._hsw_read_by_recording(cur) else None
        if self._hsw_counts is not None and self._hsw_counts.fresh():
            self._hsw_direct_decide(plan, go, reconnect, cur)
            return True
        if self._hsw_reach_now().down():
            return self._hsw_unanswered(plan, go, reconnect)
        paired, sw = self._hs_paired(), _sw()
        self._hsw_gen += 1
        stamp = self._hsw_stamp()

        def done(got: Any) -> None:
            if not self._hsw_same(stamp):
                return
            self._hsw_reach_now().note(True)
            self._hsw_counts = got
            self._hsw_direct_decide(plan, go, reconnect, cur if cur is self._hsw_cur else None)

        def failed(err: Any) -> None:
            if not self._hsw_same(stamp):
                return
            if getattr(err, "code", "") == _sl().UNREACHABLE:
                self._hsw_reach_now().note(False)
            self._hsw_unanswered(plan, go, reconnect)
        self._hsw_job(lambda: sw.counts(paired), done, failed)
        return True

    def _hsw_direct_decide(self, plan: _Plan, go: Callable[[], None], reconnect: bool,
                           leaving: _Live | None = None) -> None:
        """Room - *leaving*, the channel read through the server that this
        play takes the place of, counted out -, or asked: the server told
        first, then played (through *go*)."""
        if self._hsw_room(plan, leaving=leaving) is not True:
            if reconnect:
                self._set_status(tr("hsw_full_status"), error=True)
                return
            if not self._hsw_ask_direct(plan):
                return
        self._hsw_hold_then(plan, go, leaving)

    def _hsw_hold_then(self, plan: _Plan, go: Callable[[], None],
                       leaving: _Live | None = None) -> None:
        """The channel *leaving* ended there and the server told of the play
        before it opens - the channels nobody watches there give way to a
        direct hold (the room counted them out) - then played. A server
        that does not answer is not told: it plays as decided."""
        paired, sw = self._hs_paired(), _sw()
        private = bool(plan.private or privacy.playback_private(plan.kind, plan.key))
        title = "" if private or self._profile_kids() else plan.title
        until = self._hsw_until()
        self._hsw_gen += 1
        stamp = self._hsw_stamp()
        end_first = leaving.sid if leaving is not None else ""

        def work() -> Any:
            if end_first:
                sw.end(paired, end_first)       # its channel goes before the film opens
            return sw.hold_direct(paired, plan.source, private, title)

        def let_go_leaving() -> None:
            if leaving is not None:
                self._hsw_forget(leaving)
                if self._hsw_cur is leaving:
                    self._hsw_cur = None

        def done(sid: Any) -> None:
            if not self._hsw_same(stamp):
                self._hsw_end_soon([str(sid)])
                return
            self._hsw_reach_now().note(True)
            let_go_leaving()
            self._hsw_direct = _Direct(str(sid), plan.source, time.monotonic(), str(plan.key),
                                       until)
            self._hsw_timer_on()
            self._hsw_bypass = (plan.ident, True)
            go()

        def failed(err: Any) -> None:
            if not self._hsw_same(stamp):
                return
            if getattr(err, "code", "") == _sl().UNREACHABLE:
                self._hsw_reach_now().note(False)
            log.info("home server: a play here not told (%s)", getattr(err, "code", "error"))
            let_go_leaving()
            self._hsw_bypass = (plan.ident, True)
            go()
        log.debug("home server: telling it of a play here (%s)",
                  "private" if private else plan.kind)
        self._hsw_job(work, done, failed)

    def _hsw_ask_direct(self, plan: _Plan) -> bool:
        count = self._hsw_counts.of(plan.source) if self._hsw_counts is not None else None
        cap = self._conn_cap(self._conn_account(plan.source))
        n = max(0, count.in_use - count.idle) if count is not None else 0
        limit = cap if cap is not None else (count.limit if count is not None else None)
        said = (tr("hsw_direct_count", n=n, limit=limit) if limit is not None
                else tr("hsw_direct_unknown", n=n))
        idx = self._choice_dialog(tr("hs_title"), tr("hsw_direct_body", count=said),
                                  [(tr("common_cancel"), "primary"),
                                   (tr("hsw_play_anyway"), "normal")])
        return idx == 1

    def _hsw_room(self, plan: _Plan, keep_player: bool = False,
                  leaving: _Live | None = None) -> bool | None:
        """Room for this play on the account, as the server's fresh counts
        and this computer's own other connections say - the player's in
        place of what it plays now, or beside it (*keep_player*); *leaving*,
        a channel read through the server that the play takes the place of,
        counted out of the server's. None: not known."""
        c = self._hsw_counts
        if c is None or not c.fresh():
            return None
        count = c.of(plan.source)
        d = self._hsw_direct
        # This computer's own direct hold: the player's connection, counted
        # here already (or taken the place of) - an external player's goes
        # on beside it, so it is not.
        own = 1 if (d is not None and d.until is None and d.source == plan.source
                    and d.since <= c.at) else 0
        if leaving is not None and leaving.source == plan.source and leaving.opened <= c.at:
            own += 1
        try:
            uses = [u for u in self._conn_uses(free_player=not keep_player) if u.kind != "home"]
            here = self._conn_own(uses, plan.source)
            cap = self._conn_cap(self._conn_account(plan.source))
        except Exception as e:  # noqa: BLE001 - not known then
            log.debug("home server: the room not counted: %s", e)
            return None
        return _sw().room(count, cap, own_direct=own, here=here)

    def _hsw_hold_soon(self, plan: _Plan, until: float | None = None) -> None:
        """The server told of what plays here without it (never refused,
        one per device - the older replaced), off the window's thread."""
        paired = self._hs_paired()
        if paired is None:
            return
        sw = _sw()
        private = bool(plan.private or privacy.playback_private(plan.kind, plan.key))
        title = "" if private or self._profile_kids() else plan.title
        self._hsw_direct = _Direct("", plan.source, time.monotonic(), str(plan.key), until)
        held = self._hsw_direct

        def done(sid: Any) -> None:
            if self._hsw_direct is held:
                held.sid = str(sid)
                self._hsw_timer_on()
            else:
                self._hsw_end_soon([str(sid)])  # Stop or another play came first

        def failed(err: Any) -> None:
            if getattr(err, "code", "") == _sl().UNREACHABLE:
                self._hsw_reach_now().note(False)
            if self._hsw_direct is held:
                self._hsw_direct = None
        log.debug("home server: told of a play here (%s)", "private" if private else plan.kind)
        # The one of before is replaced there by the new one (one per device).
        self._hsw_job(lambda: sw.hold_direct(paired, plan.source, private, title), done, failed)

    def _hsw_until(self) -> float | None:
        """How long a direct hold for the play under way is renewed: to the
        next play or Stop - or, with no embedded player (an external mpv
        plays everything), EXTERNAL_MAX_S at most."""
        if getattr(self, "player", None) is None:
            return time.monotonic() + _sw().EXTERNAL_MAX_S
        return None

    def _hsw_external(self, url: str, title: str, kind: str, key: Any, item: Any = None) -> bool:
        """An external player about to open *url*: told to the server as a
        direct hold - asked first where the account may be full - renewed
        for EXTERNAL_MAX_S at most. False: not opened."""
        try:
            plan = self._hsw_plan(url, key, kind, item, False, True, False, title)
        except Exception as e:  # noqa: BLE001 - opened as before
            log.debug("home server: an external play not looked at: %s", e)
            return True
        if plan is None:
            return True
        plan.live = False
        if self._hsw_room(plan) is not True and not self._hsw_ask_direct(plan):
            return False
        self._hsw_hold_soon(plan, until=time.monotonic() + _sw().EXTERNAL_MAX_S)
        return True

    # -- the player's side -----------------------------------------------------------------
    def _live_hook_sync(self) -> None:
        """The player's live hook while it is wanted: server mode on this
        computer, or a play made ready for the home server - else None, and
        playback as it always was."""
        p = getattr(self, "player", None)
        if p is None:
            return
        server = self.__dict__.get("_home") is not None and callable(
            getattr(p, "dvr_pool_for_server", None))
        want = server or self._hsw_pending is not None or self._hsw_cur is not None
        p.live_hook = self._live_hook_any if want else None

    def _live_hook_any(self, url: str, key: str | None) -> Any:
        """(the player, before a stream opens) The home server's session made
        ready for this play, else server mode's - else None."""
        pend, self._hsw_pending = self._hsw_pending, None
        if pend is not None and key is not None and key == pend[0]:
            try:
                return self._hsw_take(url, key, pend[1], pend[2])
            finally:
                self._live_hook_sync()
        if pend is not None:
            self._hsw_end_soon([pend[1].session])
        if key is not None and self._hsw_promised(key):
            # A channel made ready on the server whose session is gone by
            # now (another play took the hook meanwhile): never the
            # provider's address in its place.
            from ..media.dvr_player import LiveHookRefused
            self._live_hook_sync()
            raise LiveHookRefused("its session was let go before the player took it")
        cur = self._hsw_cur
        if cur is not None:
            self._hsw_left(cur)         # the player leaves the server's channel
        self._live_hook_sync()
        if self.__dict__.get("_home") is not None:
            return self._server_live_hook(url, key)
        return None

    def _hsw_promised(self, key: str) -> bool:
        """Whether a play made ready on the server for *key* is running the
        path again right now (go())."""
        return bool(self._hsw_inflight and self._hsw_inflight.get(key))

    def _hsw_take(self, url: str, key: str, opened: Any, plan: _Plan) -> str:
        """The session *opened* as the player's one way to the channel: its
        buffer reading the relay (adopted here), else the relay itself.
        LiveHookRefused - its session ended - when neither can be had."""
        from ..media.dvr_player import LiveHookRefused
        paired = self._hs_paired()
        if paired is None:
            self._hsw_end_soon([opened.session])
            raise LiveHookRefused("no longer paired")
        try:
            relay = self._hs_relay_for(paired)
        except OSError as e:
            self._hsw_end_soon([opened.session])
            raise LiveHookRefused(f"no relay: {type(e).__name__}") from None
        alias = relay.watch(opened.session)
        address = relay.watch_url(alias)
        old = self._hsw_cur
        if old is not None:
            self._hsw_left(old, replaced=old.sid == opened.replaced)
        live = _Live(opened.session, alias, plan.source, plan.stream, key, url, plan.private,
                     time.monotonic())
        self._hsw_cur = live
        self._hsw_timer_on()
        p = self.player
        if p._dvr_wanted(address) and p._live_rewind_minutes() > 0:
            session = None
            try:
                pool = p.dvr_pool_for_server(0.0)
                pool.configure(p._live_rewind_minutes() * 60, p._dvr_space_bytes())
                session = pool.open(address, BUFFER_PREFIX + key, source=plan.source,
                                    private=plan.private, ingest_factory=_relay_ingest)
            except Exception as e:  # noqa: BLE001 - mpv reads the relay itself
                log.info("home server: the channel without the app's buffer (%s)",
                         type(e).__name__)
                session = None
            if session is not None:
                got = p._dvr_adopt(session)
                if got is None:
                    self._hsw_cur = None
                    self._hsw_forget(live)
                    self._hsw_end_soon([live.sid])
                    raise LiveHookRefused("its buffer not taken")
                live.dvr = session
                log.info("home server: a channel through the server, %s",
                         "shared" if opened.shared else "its connection")
                return str(got)
        log.info("home server: a channel through the server's relay")
        return address

    def _hsw_read_by_recording(self, live: _Live) -> bool:
        s = live.dvr
        return bool(s is not None and not s.closed and (s.recording or getattr(s, "held", False)))

    def _hsw_left(self, live: _Live, replaced: bool = False) -> None:
        """The player left *live*: ended there (the server ended it already
        when *replaced*), unless a recording still reads its buffer - then
        it is ended once nothing does (the tick)."""
        if self._hsw_cur is live:
            self._hsw_cur = None
        if not replaced and self._hsw_read_by_recording(live):
            kept = self._hsw_kept if self._hsw_kept is not None else []
            if live not in kept:
                kept.append(live)
            self._hsw_kept = kept
            return
        self._hsw_forget(live)
        if not replaced:
            self._hsw_end_soon([live.sid])

    def _hsw_forget(self, live: _Live) -> None:
        relay = getattr(self, "_hs_relay", None)
        if relay is not None and live.alias:
            relay.forget(live.alias)
        if self._hsw_kept and live in self._hsw_kept:
            self._hsw_kept.remove(live)

    def _hsw_owns_player(self) -> bool:
        """The player plays a channel through the server now: none of its
        connections is this computer's own (the server counts it)."""
        cur, p = self._hsw_cur, getattr(self, "player", None)
        if cur is None or p is None:
            return False
        if cur.dvr is not None:
            return getattr(p, "_dvr", None) is cur.dvr
        return getattr(p, "current_url", None) == cur.url

    def _hsw_playing_direct_here(self) -> bool:
        """What plays here is a served source's own connection that must go
        before the server opens a channel - an account without room for both
        - and no recording rides it."""
        p = getattr(self, "player", None)
        if p is None or not getattr(p, "current_url", None) or self._hsw_owns_player():
            return False
        d = self._hsw_direct
        if d is None or d.until is not None:
            return False
        rec = getattr(self, "rec", None)
        if rec is not None and any(j.get("status") == "recording" and j.get("inplayer")
                                   for j in rec.jobs):
            return False
        plan = _Plan(d.source, "", d.key, "live", "", "", False, True)
        return self._hsw_room(plan, keep_player=True) is not True

    def _hsw_stop_first(self, plan: _Plan) -> None:
        log.info("home server: what plays here stops before the server opens the channel")
        try:
            self.player.stop()
        except Exception as e:  # noqa: BLE001
            log.debug("home server: the player not stopped first: %s", e)

    def _hsw_home_uses(self) -> list:
        """The connections the paired server holds to its sources' accounts:
        this computer's channels through it and, from its fresh counts, the
        other devices' - its idle channels, which give way, and this
        computer's own direct hold (counted as the player) left out."""
        out: list = []
        lives = [x for x in [self._hsw_cur, *(self._hsw_kept or [])] if x is not None]
        c = self._hsw_counts
        fresh = c is not None and c.fresh()
        for count in (c.sources if fresh else ()):
            own = sum(1 for x in lives if x.source == count.source and x.opened <= c.at)
            d = self._hsw_direct
            # Its own direct hold is the player's (counted as such); an
            # external player's is counted here.
            mine = 1 if (d is not None and d.until is None and d.source == count.source
                         and d.since <= c.at) else 0
            n = max(0, count.in_use - count.idle - own - mine)
            out.extend([Use("home", count.source)] * min(n, 64))
        out.extend(Use("home", x.source) for x in lives)
        return out

    # -- the tick ------------------------------------------------------------------------------
    def _hsw_timer_on(self) -> None:
        t = self._hsw_timer
        if t is None:
            t = self._hsw_timer = QTimer(self)
            t.setInterval(TICK_MS)
            t.timeout.connect(self._hsw_tick)
        if not t.isActive():
            t.start()

    def _hsw_tick(self) -> None:
        """Every minute while a served source plays: what the player left
        ended there, the direct hold renewed, the channel looked at (asked
        for again once if the server let go of it), the counts asked."""
        if self._hsw_ticking:
            return
        paired = self._hs_paired()
        cur = self._hsw_cur
        if cur is not None and not self._hsw_owns_player():
            self._hsw_left(cur)
            cur = None
        for x in list(self._hsw_kept or []):
            if not self._hsw_read_by_recording(x):
                self._hsw_left(x)
        d = self._hsw_direct
        now = time.monotonic()
        if d is not None and d.until is not None and now > d.until:
            self._hsw_end_soon([d.sid] if d.sid else [])
            self._hsw_direct = d = None
        if paired is None or (cur is None and d is None and not self._hsw_kept):
            if self._hsw_timer is not None:
                self._hsw_timer.stop()
            return
        sw, sl = _sw(), _sl()
        stamp = self._hsw_stamp()
        direct_sid = d.sid if d is not None else ""
        live = cur

        def work() -> dict:
            out: dict = {}
            try:
                out["counts"] = sw.counts(paired)
            except sl.LinkError as e:
                out["down"] = e.code == sl.UNREACHABLE
                return out
            if direct_sid:
                try:
                    if not sw.renew(paired, direct_sid):
                        out["direct"] = sw.hold_direct(paired, d.source, False, "")
                except sl.LinkError:
                    pass
            if live is not None:
                try:
                    if not sw.renew(paired, live.sid):
                        out["lost"] = True
                        out["again"] = sw.open_session(paired, live.source, live.stream,
                                                       live.private)
                except sl.LinkError as e:
                    if out.get("lost"):
                        out["again_err"] = e
            return out

        def done(out: dict) -> None:
            self._hsw_ticking = False
            if sip.isdeleted(self):
                return
            if "counts" in out:
                self._hsw_reach_now().note(True)
                self._hsw_counts = out["counts"]
            elif out.get("down"):
                self._hsw_reach_now().note(False)
            new = out.get("direct")
            if new and self._hsw_direct is d and d is not None:
                d.sid = str(new)
            if out.get("lost"):
                self._hsw_lost(live, out.get("again"), out.get("again_err"), stamp)

        def failed(_e: Any) -> None:
            self._hsw_ticking = False
        self._hsw_ticking = True
        run_async(self.pool, work, done, failed)

    def _hsw_lost(self, live: _Live, again: Any, err: Any, stamp: tuple) -> None:
        """The server let go of the channel the player reads: asked for again
        once - room, it plays on quietly; a full account stops it as Stop
        does, saying who holds it; a server that does not answer is asked
        again at the next tick."""
        if again is not None:
            relay = getattr(self, "_hs_relay", None)
            if self._hsw_cur is live and self._hsw_same(stamp) and relay is not None \
                    and relay.point(live.alias, again.session):
                live.sid = again.session
                log.info("home server: the channel asked for again - it plays on")
            else:
                self._hsw_end_soon([again.session])
            return
        sl = _sl()
        if err is None or getattr(err, "code", "") == sl.UNREACHABLE:
            return                              # tried again at the next tick
        if self._hsw_cur is not live or not self._hsw_same(stamp):
            return
        who = ""
        if getattr(err, "code", "") == sl.FULL:
            who = self._hsw_who(_sw().read_holders(getattr(err, "error", None)))
        log.info("home server: the channel let go there and not opened again (%s)",
                 getattr(err, "code", ""))
        try:
            self.player.stop_btn.click()
        except Exception as e:  # noqa: BLE001
            log.debug("home server: not stopped: %s", e)
        self._show_toast(tr("hsw_lost", who=who or tr("hsw_h_taken"))
                         if who else tr("hsw_not_played"), 8000)

    # -- Stop, a profile, the close ----------------------------------------------------------
    def _hsw_moot(self) -> None:
        """Stop was pressed: what waited on the server is moot, the channel
        read through it and the direct hold ended (an external player's
        kept to its own time; a buffer a recording reads kept until it is
        done)."""
        self._hsw_gen += 1
        ready, self._hsw_ready = self._hsw_ready, None
        if ready is not None:
            self._hsw_end_soon([ready[2].session])
        # A session made ready for the play under way is left to it (go()
        # lets it go should the path not reach the player): a guard may
        # press Stop on the way there and go on.
        cur = self._hsw_cur
        if cur is not None:
            self._hsw_left(cur)
        d = self._hsw_direct
        if d is not None and d.until is None:
            self._hsw_direct = None
            if d.sid:
                self._hsw_end_soon([d.sid])
        self._live_hook_sync()

    def _hsw_close(self) -> None:
        """The window closes: every session of this computer's on the server
        ended, best effort, on a thread of its own - never waited for."""
        paired = self._hs_paired()
        sids = [x.sid for x in [self._hsw_cur, *(self._hsw_kept or [])] if x is not None]
        if self._hsw_direct is not None and self._hsw_direct.sid:
            sids.append(self._hsw_direct.sid)
        if self._hsw_ready is not None:
            sids.append(self._hsw_ready[2].session)
        if self._hsw_pending is not None:
            sids.append(self._hsw_pending[1].session)
        self._hsw_cur, self._hsw_kept, self._hsw_direct = None, None, None
        self._hsw_ready = self._hsw_pending = None
        if self._hsw_timer is not None:
            self._hsw_timer.stop()
        if paired is None or not sids:
            return
        threading.Thread(target=_end_all, args=(paired, sids), name="home-server-close",
                         daemon=True).start()

    # -- helpers ------------------------------------------------------------------------------
    def _hsw_end_soon(self, sids: list[str]) -> None:
        sids = [s for s in sids if s]
        paired = self._hs_paired()
        if paired is None or not sids:
            return
        self._hsw_job(lambda: _end_all(paired, sids), lambda _r: None, lambda _e: None)

    def _hsw_job(self, work: Callable[[], Any], done: Callable[[Any], None],
                 failed: Callable[[Any], None]) -> None:
        """*work* off the window's thread; *failed* is handed what it raised."""
        def wrapped() -> tuple[str, Any]:
            try:
                return "ok", work()
            except Exception as e:  # noqa: BLE001 - handed to failed
                return "err", e

        def back(got: tuple[str, Any]) -> None:
            if sip.isdeleted(self):
                return
            (done if got[0] == "ok" else failed)(got[1])
        run_async(self.pool, wrapped, back, lambda m: failed(RuntimeError(str(m))))
