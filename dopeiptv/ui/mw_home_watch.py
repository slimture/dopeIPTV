"""Watching through the home server in the window (`_HomeWatchMixin`;
docs/design/server-api.md 9, step 4; core/server_watch.py asks the server,
core/server_relay.py hands its stream on): with Settings > Home server's
"Watch through the server" on - on by default once paired - a live channel
of a source the server serves plays through a session of the server's,
never a connection of this computer's own; everything else of a served
source that this computer opens itself is told to the server as a direct
hold.

The gate (``_hs_gate``) is the playback path's, before its guards: the
stream switch's asking guards (a recording, a box's tuner, a download) are
asked first - before anything is asked of the server or ended there, and
only asked: what their answers ask is done once the play goes ahead
(``_hsw_guards_done``), a recording begun meanwhile asked about - then
what it needs of the server off the window's thread (after a tick on its
way, never beside it), then the play starts again through the whole path
(``go``) - those guards not asked twice (``_hsw_guarded``), and nothing
played when Stop, another play, another profile or another source came
meanwhile (the generation, ``_hsw_same``).
A channel the server refuses leaves what plays playing (``replaces`` keeps
the old one on the server; one the server no longer has is asked for once
without it): a full account says who holds it - Join their channel (looked
up among the channels the lists show), Stop it on their device (admin,
asked first), or Cancel -, never "play anyway"; a kids profile, and a
channel the lists do not show, hear only that a device at home holds it,
with no Stop. A reconnect and the list's auto-preview ask nothing: the
status line (or the video) says it, and a held reconnect is tried again
once the server answers with room and nothing else was picked meanwhile
(``_hsw_held_look``), else said on the video. A server that does not answer is remembered about a minute: what
plays then plays at once where the account has room (counts older than a
minute said so), else the person is asked - their Play here kept until the
server answers again; the reconnect of a channel played here, its own told
hold's, plays again at once - unless counts held say there is no room for
it, or the server no longer takes this computer's token. One that answers
with an error is one that does not answer: what is at hand decides. An
open whose answer never came may have opened its channel there: once the
server answers again, this device's sessions it does not know of are
ended.

The player takes the session through its live hook (``_live_hook_any``,
one play's): the rewind buffer reads the relay's address for it, else the player
does, and anything that fails there raises LiveHookRefused - never the
provider's address in its place - the same channel played again by the
player itself (its picture's fallback) takes the same session again. A
direct hold (a film, catch-up, an external player - at most
EXTERNAL_MAX_S, its process's life, or to the next play; an external
player's a hold of its own beside the player's, counted as this computer's
own while its process lives) is asked about first when counts asked within
a minute say the account is full or its limit is not known - never for what
only takes the place of this computer's own told play (the next episode,
the archive sought) -, renewed with the server's counts every minute while
a served source plays (counts older than five minutes are not used) - one
the server did not answer for told then -, and ended with Stop, the next
play, once the player no longer plays what it was for or played a film to
its end, or the window's close (best effort, on a thread of its own). A
channel the server answers 404 for plays here, the channel read through
it ended there first, and its reconnect plays here again, still told.
With Watch through the server off a paired desktop still asks the
server's counts, may ask and tells its direct plays: intended. A film in
place of a channel read through the server counts that channel out only
once it is ended there and the counts asked again say so - a channel
another device watches too frees nothing, and is taken back before the
question. No arithmetic is done on the counts held: what this computer
ends itself marks them not known for that source until counts asked after
it - and after its end landed - come, asked once it lands; what reads them
without asking (a download's beat, the recorder's door) waits for those
quietly, and every ask is stamped as it is made. With the player counted
as gone (a cast, a recording's 30 s question) what it holds goes with it:
the channel it reads through the server - unless another device watches
it too or a recording reads it - and its own direct hold. The server's channels
nobody watches count as in use for this computer's own untold connections
(a recording, a cell, a cast): they give way only to what is told - a
scheduled recording held by them alone waits for them quietly a moment. A channel the server let go of is asked for again once, quietly
(not while a play is being asked for); a full account then stops it as Stop
does and says why. A player whose core cannot start hands the channel to
the external player as any other play, told as a direct hold.
"""
from __future__ import annotations

import dataclasses
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from PyQt6 import sip
from PyQt6.QtCore import QTimer

from ..core import privacy
from ..core.connections import Use
from ..core.log import log
from ..core.workers import on_gui_thread, run_async
from ..i18n import tr
from . import playing_source
from .mw_home_server import pair_again_words

#: How often the server is asked while a served source plays (renewals, its
#: counts): the server lets a direct hold go after two minutes.
TICK_MS = 60_000
#: The key of a channel's buffer read through the server: its own, never the
#: buffer of the same channel read from the provider (a session keeps the
#: way it was made with).
BUFFER_PREFIX = "srv:"
#: A held reconnect (the account full, the server not answering) is looked
#: at again this often, and said on the video after HELD_MAX_S.
HELD_EVERY_MS = 15_000
HELD_MAX_S = 120.0
#: While what played through the server cannot be asked about - no way to it,
#: yet nothing says its program ended -, the most its provider connection may
#: go on there: a session nobody reads, then its channel's grace.
LET_GO_S = 45.0
#: How long an open waits for a server that is there and busy, asked again
#: every PATIENT_EVERY_S; then it is said.
PATIENT_S = 12.0
PATIENT_EVERY_S = 0.7
#: The next channel waits this long for the answer to the one before it;
#: then it is asked for all the same and the server gives that one up.
TURN_S = 1.5
#: Counts older than this that let a play go here while the server does not
#: answer are said so.
COUNTS_OLD_S = 60.0
#: Before a question about one more connection, counts older than this are
#: asked again (``_hsw_counts_now``), waited for COUNTS_NOW_S at most on
#: the window's thread - never from the recorder's tick; an answer later than
#: that is kept when it comes, for the next question.
COUNTS_AGAIN_S = 60.0
COUNTS_NOW_S = 0.4
#: The server's word on another device watching the player's channel too,
#: learned this long ago, is taken as it is: no round trip for it again.
SHARED_FRESH_S = 2.0
#: How long an ask waits, off the window's thread, for this computer's own
#: ends on their way to the server: counts asked after them never count them.
ENDS_WAIT_S = 2.0
#: Counts that name channels nobody watches there (``idle``, let go after
#: the restream's GRACE) are asked again this soon before a question: those
#: give way only to what is told to the server, never to a connection of
#: this computer's own, so they count as in use until they are gone.
IDLE_AGAIN_S = 10.0
#: A scheduled recording held only by the server's channels nobody watches
#: (in their grace after a Stop) waits for them quietly this long at most -
#: they are let go within moments - before it is held and said as any.
IDLE_WAIT_S = 3 * IDLE_AGAIN_S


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


def _picture_url_of(item: Any) -> str:
    """The logo or poster address a row names, for the loading indicator."""
    if not isinstance(item, dict):
        return ""
    for k in ("stream_icon", "cover", "logo", "icon"):
        v = item.get(k)
        if isinstance(v, str) and v:
            return v
    return ""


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
    join: bool = False      # an explicit join never falls back to a provider connection
    follow: str = ""
    after_join: str = ""
    window_idle: bool = False
    only_here: bool = False
    title_gate: bool = False
    ask_start: Callable[[], bool] | None = field(default=None, compare=False, repr=False)
    file_id: str = ""
    series_id: str = ""
    quiet: bool = False     # the list's auto-preview: asks nothing, as a reconnect
    again: Any = field(default=None, compare=False, repr=False)    # the path once more
    icon: str = field(default="", compare=False, repr=False)       # its logo or poster's address

    @property
    def ident(self) -> tuple:
        return (self.source, self.stream, str(self.key), self.url)


@dataclass
class _Guard:
    """The stream switch's guards the gate asked for *url* before the
    server: what their answers ask (*act*, done once the play really goes
    ahead - ``_hsw_guards_done``) and the recordings running then (*recs*:
    changed meanwhile, the guards are asked again)."""
    url: str
    act: Any
    recs: frozenset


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
    shared: bool = False    # another device watches its channel too (the server's word)
    shared_at: float = 0.0  # when the server was asked for its word last, that came
    shared_need: float = 0.0    # when a question last needed that word fresh
    asking: Any = None      # its word's last ask (``.at``): one at a time
    follow: str = ""
    follow_retry: bool = False
    control: bool = False   # this play's explicit consent to further shared changes
    solo: bool = False      # only here, the idle host can adopt this session
    refused: int = 0        # reads of it that found no server program


@dataclass
class _Direct:
    """A direct hold or a file session owned by this computer's player."""
    sid: str
    source: str
    since: float
    key: str = ""
    until: float | None = None      # an external player's: renewed until then
    private: bool = False
    proc: Any = None                # the external player's process, once started
    telling: bool = False           # its hold on its way to the server: not told twice
    file: bool = False              # server file session instead of a direct hold


@dataclass
class _Turn:
    """The channel being opened on the server now (``_hsw_in_turn``)."""
    began: float
    next: Callable[["_Turn", str], None] | None = None


def _host_took(err: Any) -> bool:
    """The server's own window plays on this account (``409 host_playing``):
    a viewer may join what it plays, and open nothing beside it."""
    return (getattr(err, "error", None) or {}).get("code") == "host_playing"


def _end_all(paired: Any, sids: list[str], at_once: bool = False) -> None:
    """*sids* ended there, best effort - *at_once*: their channels let go
    now, not after the server's grace (``server_watch.end``)."""
    sw = _sw()
    for sid in sids:
        try:
            if at_once:
                sw.end(paired, sid, at_once=True)
            else:
                sw.end(paired, sid)
        except Exception as e:  # noqa: BLE001 - best effort
            log.debug("home server: a session not ended: %s", e)


class _HomeWatchMixin:
    """MainWindow mixin: watching through the home server."""

    _hs_local_once: tuple | None = None
    _hsw_gen = 0
    _hsw_cur: _Live | None = None
    _hsw_kept: list | None = None
    _hsw_ready: tuple | None = None
    _hsw_pending: tuple | None = None
    _hsw_inflight: dict | None = None
    _hsw_direct: _Direct | None = None
    _hsw_file_ready: tuple = ()
    _hsw_counts: Any = None
    _hsw_reach: Any = None
    _hsw_timer: QTimer | None = None
    _hsw_bypass: tuple | None = None
    _hsw_ticking = False
    _hsw_guarded: _Guard | None = None  # the guards the gate asked, while the path runs again
    _hsw_asking = 0                     # gate asks on their way to the server
    _hs_switch_stamp: tuple | None = None
    _hsw_said_here = False              # Play here, until the server answers again
    _hsw_ext_wait: _Direct | None = None
    _external_source_wait: str | None = None
    _external_streams: tuple[tuple[str, Any], ...] = ()
    _hsw_held: tuple | None = None
    _hsw_retried: tuple | None = None
    _hsw_counts_tried = -1e9
    _hsw_counts_asked: threading.Event | None = None    # its counts on their way
    _hsw_waiting: tuple | None = None   # the ask whose loading indicator shows
    _hsw_tick_wait: list | None = None  # gate asks waiting for the tick in flight
    _hsw_ending: list | None = None     # this computer's ends on their way (Events)
    _hsw_counts_held_rec = False        # a due recording held for the counts asked
    _hsw_stale: dict | None = None      # source -> when this computer last ended its own there
    _hsw_ext: _Direct | None = None     # an external player's hold, beside the player's own
    _hsw_sweep = False                  # an open did not answer: its session looked for there
    _hsw_idle_out = False               # the server's idle channels counted out (_hsw_idle_wait)
    _hsw_marked_soon = False            # an ask of the counts for an end's mark coming
    _hsw_turn: _Turn | None = None      # the channel being opened there now
    _hsw_ended_meanwhile = False        # ... and what played ended while it was
    _hsw_gone = False                   # its program was not running when last asked
    _hsw_lost_at: float | None = None   # no way to it since then
    _hsw_at_once = False                # the player hands over to a connection of its own
    _hsw_ext_others: list | None = None  # older external players still playing (D4)

    # -- the generation ----------------------------------------------------------------------
    def _hsw_stamp(self) -> tuple:
        return (self._hsw_gen, id(getattr(self, "client", None)),
                getattr(self, "_profile_gen", 0))

    def _hsw_same(self, stamp: tuple) -> bool:
        return not sip.isdeleted(self) and stamp == self._hsw_stamp()

    def _hs_switch_pending(self) -> bool:
        """A confirmed retune, including the time until its new buffer appears."""
        return self._hs_switch_stamp is not None and self._hsw_same(self._hs_switch_stamp)

    def _hsw_changing_shared(self) -> bool:
        # EOF of the old broadcast must not start a competing play.
        cur = self._hsw_cur
        if cur is not None and self._hsw_turn is not None:
            # A change of channel: the server closes the one that plays
            # first. Its end opens nothing - looked at again should the new
            # one be refused (``_hsw_turn_over``).
            self._hsw_ended_meanwhile = True
            return True
        return self._hs_switch_pending() or bool(cur and cur.follow and self._hsw_asking)

    # -- one change of channel at a time ----------------------------------------------------
    def _hsw_in_turn(self, start: Callable[[_Turn, str], None]) -> None:
        """A channel opened on the server, in turn: sent side by side, quick
        changes of channel reached it in any order, each to take the place
        of a session another had just replaced - and none played. *start*
        (its turn, the session an earlier change opened for nothing: this
        one takes its place) runs at once, or once the one before it is
        answered - TURN_S at the most, for a channel that never comes - and
        of those waiting the newest alone runs at all."""
        turn = self._hsw_turn
        if turn is None:
            self._hsw_ended_meanwhile = False
            self._hsw_turn = _Turn(time.monotonic())
            start(self._hsw_turn, "")
            return
        first, turn.next = turn.next is None, start
        if first:
            left = max(0.0, TURN_S - (time.monotonic() - turn.began))
            QTimer.singleShot(int(left * 1000), lambda: self._hsw_turn_over(turn))

    def _hsw_turn_over(self, turn: _Turn, left: str = "", played: bool = False) -> None:
        """*turn* is answered (or waited for long enough): the change waiting
        for it runs. *left*: the session it opened that nobody plays - the
        next takes its place, else it is ended. Nothing more to open and
        nothing *played*: what played, if it ended meanwhile, reconnects."""
        if sip.isdeleted(self):
            return
        if self._hsw_turn is not turn:
            if left:
                self._hsw_end_soon([left])
            return
        start, self._hsw_turn = turn.next, None
        if start is not None:
            self._hsw_turn = _Turn(time.monotonic())
            start(self._hsw_turn, left)
            return
        if left:
            self._hsw_end_soon([left])
        ended, self._hsw_ended_meanwhile = self._hsw_ended_meanwhile, False
        cur = self._hsw_cur
        if ended and not played and cur is not None:
            def again() -> None:
                if self._hsw_cur is cur and self._hsw_turn is None and self._stoppable():
                    self._reconnect_live("eof")
            QTimer.singleShot(0, again)

    def _hsw_note_err(self, err: Any) -> None:
        """What a failed ask says of the server: remembered as down only
        when no connection to it was made - one that took it and said
        nothing, or whose answer was lost, is there."""
        sl = _sl()
        if getattr(err, "code", "") != sl.UNREACHABLE:
            if getattr(err, "status", 0):
                # It answered, whatever it said: its program runs.
                self._hsw_gone, self._hsw_lost_at = False, None
            return
        self._hsw_gone = bool(getattr(err, "gone", False))
        if getattr(err, "detail", "") == sl.SILENT:
            return
        self._hsw_reach_now().note(False)
        if self._hsw_lost_at is None:
            self._hsw_lost_at = time.monotonic()

    def _hsw_new_pairing(self) -> None:
        """Another pairing, or none: what was known of how the one before
        did not answer, what it counted and what it was told is nothing of
        its (mw_home_server's ``_hs_set``)."""
        self._hs_unmade_at = self._hsw_lost_at = self._hsw_reach = None
        self._hs_account_tries = 0
        self._hsw_gone = self._hsw_said_here = False
        # Its counts and this computer's ends there are the old server's
        # (a synced playlist has the same id on every server), and a hold
        # told there is not known here: told anew by the tick.
        self._hsw_counts = self._hsw_stale = None
        self._hsw_counts_tried = -1e9
        for d in (self._hsw_direct, self._hsw_ext, *(self._hsw_ext_others or [])):
            if d is not None and not d.file:
                d.sid = ""

    def _hsw_none_there(self) -> bool:
        """The server holds no connection to the provider for this computer
        any more: its program is not running, or it has been out of reach
        for as long as it keeps a channel nobody reads."""
        lost = self._hsw_lost_at
        return self._hsw_gone or (lost is not None and time.monotonic() - lost >= LET_GO_S)

    def _hsw_without(self, plan: _Plan, go: Callable[[], None]) -> None:
        """The server is not running: played here at once, its session
        forgotten - there is none any more. Kept as a direct hold it was
        not told of (``_hsw_hold_soon``): the tick tells it once the server
        answers again, so its counts hold this computer's own connection
        and a channel asked of it then stops this one first."""
        log.info("home server: it is not running - played here")
        cur = self._hsw_cur
        if cur is not None:
            self._hsw_cur = None
            self._hs_follow_stop()
            self._hsw_forget(cur)
        plan.live = False
        self._hsw_bypass = (plan.ident, False)
        go()

    def _hsw_told_gone(self, alias: str) -> None:
        """(the relay's thread) A read of the channel found no server
        program: looked at on the window's thread."""
        on_gui_thread(self._hsw_program_gone, alias)

    def _hsw_program_gone(self, alias: str) -> None:
        """The server's program ended while its channel plays here: found so
        twice, the buffer gives up now, not after every try - what it holds
        plays out and the app's reconnect plays the channel here. Not beside
        a recording of that buffer nor with the reconnect off: both wait for
        the server as long as they did."""
        cur = self._hsw_cur
        if sip.isdeleted(self) or cur is None or cur.alias != alias or cur.dvr is None:
            return
        cur.refused += 1
        if (cur.refused < 2 or cur.follow or self._hsw_asking
                or not self._auto_reconnect_live() or self._hsw_read_by_recording(cur)):
            return
        give_up = getattr(cur.dvr.ingest, "give_up", None)
        if give_up is not None:
            log.info("home server: its program ended - the channel is played here")
            self._hsw_gone = True
            give_up()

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
        through = _sl().watch_here(self.settings) or not paired.may("control")
        live = kind == "live" and not catchup and bool(stream) and through
        verified = False
        vod = kind in ("movie", "episode", "vod") and not catchup and through
        local = source
        if live or vod or (catchup and not paired.may("control")):
            # A fresh comparison can precede the general /sources cache,
            # particularly on the first click after pairing.
            _, matches = self._hs_account_sources(source)
            source = self._hs_live_source(source)
            verified = source in matches
        if not source or (not verified and source not in self._hs_served()):
            return None
        if not self._hsw_quiet_ok(url, kind, item, key, to_cast):
            return None
        plan = _Plan(source, stream, key, kind, url, title,
                     bool(privacy.playback_private(kind, key)), live)
        if catchup and not paired.may("control"):
            plan.title_gate = True
        if vod:
            store = getattr(self, "playlist_store", None)
            playlist = (store.get(local) if store else None) or {}
            plan.title_gate = bool(verified or playlist or not paired.may("control")
                                   or (self._hsw_cur and self._hsw_cur.follow == "host"))
            if verified and (playlist.get("kind") or "xtream") == "xtream":
                row = item if isinstance(item, dict) else {}
                if kind == "episode":
                    ctx = row.get("_series_ctx") or getattr(self, "series_ctx", None) or {}
                    plan.series_id = str(row.get("series_id") or ctx.get("series_id") or "")
                    if plan.series_id:
                        plan.file_id = str(row.get("id") or stream or key or "")
                else:
                    plan.file_id = str(stream or key or "")
        return plan

    def _hsw_source_of(self, key: Any, item: Any) -> tuple[str, str]:
        """(source id, the channel's stream id) of what is about to play:
        failover's or another source's row, else the source in use's."""
        fo = getattr(self, "_failover_source", None)
        if fo is not None and key is not None and key == getattr(self, "_failover_key", None):
            row = getattr(self, "_failover_row", None) or {}
            return str(fo.get("id") or ""), str(row.get("stream_id") or "")
        stream = item.get("stream_id") if isinstance(item, dict) else None
        return (playing_source.source_for(self, item) or self._conn_source(),
                "" if stream is None else str(stream))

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
                 again: Callable[[], None], quiet: bool = False) -> bool:
        """(the playback path, before its guards) True when the play is the
        gate's: asked of the server off the window's thread and started
        again through the path (*again*) once it may - or not at all.
        *quiet*: the list's auto-preview - no question, as a reconnect."""
        start_once: tuple | None = None
        if kind == "episode":
            # The series page restores these as soon as the click returns.
            # Preserve the selected series and queue across both async asks.
            fields = ("series_ctx", "_ep_queue_override", "_ep_index_override", "_sp_start_once",
                      "_replay_resume", "_origin_next")

            def episode_context() -> tuple:
                # The first episode may have no list. Preserve the player's
                # missing-index sentinel for both the click and the restore.
                return tuple(getattr(self, name, -1 if name == "_ep_index_override" else None)
                             for name in fields)

            snapshot = episode_context()
            resume = again

            def again() -> None:
                previous = episode_context()
                try:
                    for name, value in zip(fields, snapshot, strict=True):
                        setattr(self, name, value)
                    if start_once is not None:
                        self._sp_start_once = start_once
                    resume()
                finally:
                    for name, value in zip(fields, previous, strict=True):
                        setattr(self, name, value)

        if self._hs_wait_host and not reconnect:
            self._hs_follow_stop()
        if not reconnect:
            # Any play but the app's own reconnect: a held reconnect is moot.
            self._hsw_held = None
        pend = self._hsw_pending
        if pend is not None and not self._hsw_promised(pend[0]):
            # Made ready for a play that never reached the player: let go.
            self._hsw_pending = None
            self._hsw_end_soon([pend[1].session])
        join = item.get("_hs_join") if isinstance(item, dict) else None
        if self._hs_local_once == (self._hsw_stamp(), url, key, kind) and not join:
            self._hs_local_once = None
            cur = self._hsw_cur
            if cur is not None:
                # Played here past a server whose program is not running
                # (the account check found it so, ``_hs_can_play_off_server``)
                # while its channel was on the screen: that session is no
                # more - forgotten as ``_hsw_without`` forgets it, or the
                # player's hook would hand its dead buffer back for the same
                # channel, and nothing would play.
                log.info("home server: it is not running - its channel forgotten, played here")
                self._hsw_cur = None
                self._hs_follow_stop()
                self._hsw_forget(cur)
            self._hsw_not_ours()
            # Played here with no way to the server: kept as a direct hold
            # it was not told of - told by the tick once it answers again.
            try:
                untold = self._hsw_plan(url, key, kind, item, catchup, own_buffer, to_cast, title)
            except Exception as e:  # noqa: BLE001 - never in the way of playback
                log.debug("home server: a play here not kept to tell: %s", e)
                untold = None
            if untold is not None and getattr(self, "player", None) is not None:
                self._hsw_hold_soon(untold)
                QTimer.singleShot(0, self._hsw_direct_check)    # for what never played
            return False
        if (kind in ("live", "movie", "episode", "vod") and own_buffer
                and not self._hsw_ready and self._hsw_guarded is None and self._hs_paired()
                and self._hsw_source_of(key, item)[0] == self._conn_source()
                and not self._hsw_bypass):
            from ..core import connections
            def local_play() -> None:
                self._hs_local_once = (self._hsw_stamp(), url, key, kind)
                if reconnect:
                    self._reconnect_key = key   # still the app's reconnect, second time round
                try:
                    again()
                finally:
                    self._hs_local_once = None

            # No way to the server (switched off, out of reach from away):
            # played here, as before there was a server - a channel picked,
            # the app's own reconnect, the archive, the list's preview alike;
            # never a join, which is the server's own stream.
            can_start = not (join or self._hsw_guarded)
            if (connections.is_network(url) and self._hsw_quiet_ok(url, kind, item, key, to_cast)
                    and self._hs_check_account(self._hs_paired(), again,
                                               local_play if can_start else None,
                                               title=None if quiet else title,
                                               reconnect=reconnect, icon=_picture_url_of(item))):
                return True
        try:
            plan = self._hsw_plan(url, key, kind, item, catchup, own_buffer, to_cast, title)
        except Exception as e:  # noqa: BLE001 - never in the way of playback
            log.warning("home server: the play not looked at (%s)", e)
            plan = None
            if not join and self._hs_paired() and not self._hs_paired().may("control"):
                self._hsw_say(tr("hsw_not_played"), reconnect)
                return True
            if not join:
                return False
        if join:
            paired = self._hs_paired()
            if (plan is None or not plan.live or self.player is None or paired is None
                    or join != (paired.sid, plan.source, plan.stream)):
                self._hsw_say(tr("hsw_not_played"), reconnect)
                return True
            plan.join = True
            plan.follow = item.get("_hs_follow") or "live"
            action = self._hs_next_action
            if self._hsw_ready and action and action[0] is item:
                self._hs_next_action = None
                if (action[1:3] == (paired, self._hsw_stamp()[1:]) and paired.may("control")
                        and plan.follow == "host" and not plan.private):
                    plan.after_join = action[3]
        # A local copy of the server playlist may have an unrelated source
        # ID. Check the visible broadcast before starting a direct play.
        candidate = None
        if (plan is None and not catchup and kind == "live" and own_buffer and not join
                and not self._hsw_guarded and self._hs_activity_rows and self.player is not None):
            from ..core import connections
            source, stream = self._hsw_source_of(key, item)
            host = next((ch for ch in self._hs_activity_rows if ch.follow == "host"), None)
            if host is None:
                # Status can still name the shared stream when the separate
                # host query timed out. Use it only to ask the host again.
                host = next((ch for ch in self._hs_activity_rows if ch.shared and not getattr(ch, "media", "")), None)
            if (host and stream and connections.is_network(url) and source == self._conn_source()
                    and source not in self._hs_served()
                    and self._hs_can_join(self._hs_paired(), host)
                    and not privacy.playback_private(kind, key)
                    and self._hsw_quiet_ok(url, kind, item, key, to_cast)):
                if quiet or reconnect:
                    return True
                candidate = host
                plan = _Plan(host.source, stream, key, kind, url, title, False, True)
        if plan is None:
            self._hsw_not_ours()
            return False
        if getattr(self, "player", None) is None:
            # No embedded player (dopeplayer or OpenGL missing): nothing plays
            # here, and the path says so (main_window._start_playback).
            return False

        def ask_start() -> bool:
            nonlocal start_once
            pos = self._play_start_at(key, kind, item, catchup, 0.0)
            if pos is None:
                return False
            start_once = (key, pos)
            return True

        plan.ask_start = ask_start
        plan.quiet, plan.again = bool(quiet), again
        plan.icon = _picture_url_of(item)
        plan.window_idle = self._hs_window_idle
        asked: list[_Guard] = []

        def go() -> None:
            if reconnect:
                self._reconnect_key = key       # still the app's reconnect, second time round
            # Its stream switch's guards were asked before the server (below);
            # what their answers ask is done as the path goes ahead.
            before = self._hsw_guarded
            self._hsw_guarded = asked[0] if asked else before
            try:
                if not plan.live:
                    if start_once is None or kind == "episode":
                        again()
                    else:
                        self._sp_start_once = start_once
                        try:
                            again()
                        finally:
                            self._sp_start_once = None
                    return
                # A channel made ready on the server: while the path runs
                # again, the player's hook takes its session - or nothing at
                # all, never the provider's address (_live_hook_any); one the
                # path left unplayed (a guard said no) let go there as it
                # returns.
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
            finally:
                self._hsw_guarded = before
                self._hsw_after_go(plan)
        bypass, self._hsw_bypass = self._hsw_bypass, None
        if not plan.join and bypass is not None and bypass[0] == plan.ident:
            if not bypass[1]:
                self._hsw_hold_soon(plan)
            return False                        # asked, or room: played here, told
        # The stream switch's asking guards (a recording, a box's tuner, a
        # download) before anything is asked of the server or ended there -
        # only asked: what the answers ask is done once the play goes ahead.
        g = self._hsw_guarded
        if g is not None and g.url == url:
            asked.append(g)                     # the path again: asked already
        else:
            act = self._guard_stream_ask(url, title)
            if act is None:
                return True
            asked.append(_Guard(url, act, self._hsw_rec_state()))
        if item is not None and item is self._hs_here_item and not quiet and not reconnect:
            self._hs_here_item = None
            plan.only_here = True
            self._hs_menu_play = ()
        if not reconnect and not self._hsw_ready and self._hs_switch_playback(plan, go):
            return True
        if plan.live:
            if plan.only_here:
                return self._hsw_live_gate(plan, go, reconnect)
            cur = self._hsw_cur
            known = (cur and cur.source == plan.source and cur.follow == "host") or any(
                ch.source == plan.source and (ch.follow == "host" or ch.shared) for ch in self._hs_activity_rows)
            if candidate or (known and not plan.join and not quiet and not reconnect and not plan.private
                             and not self._hsw_ready and self._hsw_guarded is None):
                self._hsw_gen += 1
                local = self._conn_source()

                def normal() -> None:
                    if candidate:
                        # A different playlist or a multi-connection account.
                        # No server association was made. Resume the local path.
                        plan.live = False
                        go()
                    else:
                        self._hsw_live_gate(plan, go, reconnect)

                def check(shown: dict) -> None:
                    if (candidate and shown and not self._hs_match_live(self._hs_paired(), candidate, shown)):
                        normal()
                    else:
                        self._hs_switch_offer(plan, shown, normal)

                self._hsw_shown(local, check)
                return True
            return self._hsw_live_gate(plan, go, reconnect)
        if plan.title_gate:
            self._hsw_title_gate(plan, go, reconnect)
            return True
        return self._hsw_direct_gate(plan, go, reconnect)

    def _hsw_title_gate(self, plan: _Plan, go: Callable[[], None], reconnect: bool) -> None:
        """Reserve the connection before opening any bytes. Never use cached counts
        as permission, or retry a refused file at its provider address."""
        p, sw, sl = self._hs_paired(), _sw(), _sl()
        old = self._hsw_direct
        if (old and old.source == plan.source and old.file != bool(plan.file_id)
                and not p.may("control")):
            # The player's archive hold and a file session have different
            # lifetimes. Release only this player's, after the resume
            # question and after the archive connection really stopped.
            if plan.quiet or reconnect:
                return
            if old.telling or self._hsw_cur or any(
                    j.get("status") == "recording" and j.get("inplayer")
                    for j in getattr(getattr(self, "rec", None), "jobs", ())):
                self._hsw_say(tr("hsw_not_played"), reconnect)
                return
            if plan.file_id and plan.ask_start is not None:
                stamp = self._hsw_stamp()
                if not plan.ask_start() or not self._hsw_same(stamp) or self._hsw_direct is not old:
                    return
            self._hsw_direct = None
            if not old.file and self.player.current_url:
                self._hsw_stop_first(plan)
                if self.player.current_url:
                    self._hsw_direct = old
                    self._hsw_say(tr("hsw_not_played"), reconnect)
                    return
            self._hsw_end_direct(old)
        self._hsw_gen += 1
        stamp = self._hsw_stamp()
        local = self._conn_source()
        live, old = self._hsw_cur, self._hsw_direct
        own_live = live if (live and live.source == plan.source
                            and not self._hsw_read_by_recording(live)) else None
        replace = old.sid if old and old.file and plan.file_id else ""
        can_ask = (not (plan.quiet or reconnect or plan.private or self._hs_screen_busy)
                   and p.may("control") and self._hs_activity_allowed(p))

        def current() -> bool:
            return (self._hsw_same(stamp) and self._hs_paired() == p
                    and self._conn_source() == local and not self._offline())

        def reserve() -> str:
            if plan.file_id:
                return sw.open_title(p, plan.source, plan.file_id, plan.series_id,
                                     plan.private, replace)
            return sw.hold_direct(p, plan.source, plan.private, "" if p.kids else plan.title, if_room=True)

        def work() -> Any:
            if can_ask and plan.only_here and plan.file_id:
                # Do not open the same movie beside the window's buffer,
                # even if the account happens to have a free slot.
                active = next((row for row in sl.activity(p).channels if row.media), None)
                if active and not active.media_source and not active.stream.startswith("l_"):
                    raise sl.LinkError(sl.BUSY)
                if (active and active.media_source == plan.source and active.media_id == plan.file_id
                        and active.series_id == plan.series_id):
                    return active
            # Release a channel only this player opened. A joined host keeps
            # playing throughout the question, including when it is cancelled.
            if own_live and not own_live.follow:
                sw.end(p, own_live.sid, at_once=True)
            try:
                return reserve()
            except sl.LinkError as err:
                if err.code not in (sl.FULL, sl.CONFLICT) or not can_ask:
                    raise
                ch = sl.host_playback(p)
                if not ch or ch.private or not ch.stream or not ch.version:
                    raise
                if ch.media:
                    if not ch.joinable or ch.media_source != plan.source:
                        raise
                elif ch.source != plan.source or ch.follow != "host":
                    raise
                return ch

        def failed(err: Any) -> None:
            if current() and not plan.quiet:
                full = getattr(err, "code", "") in (sl.FULL, sl.CONFLICT)
                occupied = _host_took(err)
                key = "hs_join_only" if occupied else "hsw_full_status" if full else "hsw_not_played"
                self._hsw_say(tr(key), reconnect)
                self._hs_activity_sync()
                self._hs_activity_later()

        def accepted(sid: str) -> None:
            if not current():
                if sid != replace:
                    self._hsw_job(lambda: sw.end(p, sid), lambda _: None, lambda _: None)
                return
            relay_url = ""
            if plan.file_id:
                try:
                    fmt = "mp4" if plan.url.partition("?")[0].lower().endswith(".mp4") else "mkv"
                    relay_url = self._hs_relay_for(p).url(sid, fmt)
                except (OSError, RuntimeError) as err:
                    self._hsw_end_soon([sid])
                    failed(err)
                    return
            if live and self._hsw_cur is live:
                self._hsw_left(live, replaced=live is own_live and not live.follow)
            if old and old.sid != sid and old.sid != replace:
                self._hsw_end_direct(old)
            self._hsw_answered()
            self._hsw_direct = _Direct(sid, plan.source, time.monotonic(), str(plan.key),
                                       private=plan.private, file=bool(relay_url))
            self._hsw_timer_on()
            self._hsw_bypass = (plan.ident, True)
            # History and resume keep the original playlist identity. Only
            # the embedded player gets the ephemeral loopback address.
            self._hsw_file_ready = (plan.url, plan.kind, str(plan.key), relay_url)
            try:
                go()
            finally:
                self._hsw_file_ready = ()
            if relay_url and self.player.current_url == relay_url:
                self._hs_hold_relay()
                self._hs_media_started(p, relay_url, plan.title)
                self._hs_activity_sync()

        def result(value: Any) -> None:
            if isinstance(value, str):
                accepted(value)
                return
            if not current() or self._hs_screen_busy:
                return
            def there() -> None:
                if not self._hs_switch_playback(plan, go):
                    failed(None)

            if not self._hsw_confirm_transfer(p, plan, value, current, there):
                return

            def transfer() -> str:
                if value.media:
                    sl.stop_host_media(p, value)
                else:
                    sl.stop_host_channel(p, value)
                if own_live and own_live.follow:
                    sw.end(p, own_live.sid, at_once=True)
                # The host's DVR and its followers may still be releasing.
                for delay in (0.0, 0.2, 0.5, 1.0):
                    if delay:
                        time.sleep(delay)
                    try:
                        return reserve()
                    except sl.LinkError as err:
                        if err.code != sl.FULL:
                            raise
                raise sl.LinkError(sl.FULL)

            self._hsw_gate_job(transfer, accepted, failed)

        self._hsw_gate_job(self._hsw_after_ends(work), result, failed)

    def _hsw_confirm_transfer(self, p: Any, plan: _Plan, value: Any, current: Callable[[], bool],
                              there: Callable[[], None]) -> bool:
        """Only an explicit choice may take the window's slot for viewing here.
        "Play on the server computer" gives up "only here": *there* lets go
        of what this play held, and the window is changed to it and followed."""
        if (not current() or not p.may("control") or self._hs_screen_busy
                or not value or not value.version or value.private
                or (value.media_source or value.source) != plan.source
                or not (value.media or value.follow == "host")):
            return False
        title = " · ".join(filter(None, (value.name, value.programme if value.media else "")))
        choice = self._choice_dialog(
            tr("hsw_full_title"), tr("hs_vod_switch", channel=title, target=plan.title),
            [(tr("common_cancel"), "normal"), (tr("hs_play_on_server"), "normal"),
             (tr("hs_vod_start"), "primary")], stay=current)
        if choice == 1 and current():
            plan.only_here = False
            there()
            return False
        return choice == 2 and current() and self._hs_activity_allowed(p) and not self._hs_screen_busy

    def _hsw_after_go(self, plan: _Plan) -> None:
        """The path ran again for *plan*: what was made ready for it and not
        taken - the path stopped before the gate (a channel's keys asked
        first) - let go, a direct hold told for a play that did not open
        ended once the path is through, and the loading indicator with it
        when the player was never asked."""
        b = self._hsw_bypass
        if b is not None and b[0] == plan.ident:
            self._hsw_bypass = None
        ready = self._hsw_ready
        if ready is not None and ready[1] == plan.ident:
            self._hsw_ready = None
            self._hsw_end_soon([ready[2].session])
        d = self._hsw_direct
        if not plan.live and d is not None:
            QTimer.singleShot(0, self._hsw_direct_check)    # a hold for what never played
        self._hsw_wait_hide()

    def _hsw_guards_done(self, url: str) -> bool:
        """(the playback path's guard step) True when the home server's gate
        asked the stream switch's guards for *url*: what their answers asked
        - a recording stopped, carried on over a connection of its own, a
        download giving way - done now that the play goes ahead, once. False:
        the path asks them itself - nothing asked by the gate, or the
        recordings changed while the server was asked: one began (riding the
        player), one asked about ended - an answer about what is no longer so
        is never carried out."""
        g = self._hsw_guarded
        if g is None or g.url != url:
            return False
        now = self._hsw_rec_state()
        if now != g.recs:
            log.info("home server: the recordings changed while the server was asked - "
                     "the guards asked again")
            g.act, g.recs = None, now
            return False
        act, g.act = g.act, None
        if act is not None:
            act()
        return True

    def _hsw_rec_state(self) -> frozenset:
        """The recordings running now, by id."""
        try:
            return frozenset(str(j.get("id")) for j in self.rec.jobs
                             if j.get("status") == "recording")
        except Exception:  # noqa: BLE001 - none known
            return frozenset()

    def _hsw_not_ours(self) -> None:
        """A play that is nothing of the server's: what was asked of it for
        an earlier play is moot (the generation), a held reconnect given up,
        and a direct hold looked at once this play went its way - kept
        while the player still plays what it was for."""
        self._hsw_gen += 1
        self._hsw_held = None
        d = self._hsw_direct
        if d is not None:
            QTimer.singleShot(0, self._hsw_direct_check)

    def _hsw_plays_key(self, key: str) -> bool:
        """Whether the player plays (or is about to play again) what *key*
        names."""
        try:
            return self._stoppable() and str(getattr(self, "_playing_key", None)) == key
        except Exception:  # noqa: BLE001 - not known: kept
            return True

    def _hsw_direct_check(self) -> None:
        """This computer's direct hold for the player ended once the player
        no longer plays what it was for - a film or an episode played to its
        end (the player's end-file) and nothing asked for since, too."""
        d = self._hsw_direct
        if d is None:
            return
        if self._hsw_plays_key(d.key) and not (self._hsw_eof() and not self._hsw_asking):
            return
        log.debug("home server: a direct hold ended - its play is over")
        self._hsw_direct = None
        self._hsw_end_direct(d)

    def _hsw_eof(self) -> bool:
        """The player reached the end of what it played - a film, an episode,
        never a live channel, whose end is the app's reconnect - and nothing
        played since (its Stop button still there: ``_stoppable``)."""
        p = getattr(self, "player", None)
        last = getattr(self, "_last_playback", None) or {}
        return bool(p is not None and getattr(p, "_eof_seen", False)
                    and last.get("kind") not in ("live", None))

    def _hsw_finished(self) -> None:
        """(the player's end of file, after the window's own handler - the
        next episode asked for there takes the hold's place) The direct
        hold looked at once that is through."""
        QTimer.singleShot(0, self._hsw_direct_check)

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
        if not plan.join and self._hsw_reach_now().down():
            return self._hsw_unanswered(plan, go, reconnect)
        self._hsw_gen += 1
        stamp = self._hsw_stamp()
        self._hsw_wait_show(plan, reconnect, stamp)

        def start(turn: _Turn, left: str) -> None:
            if not self._hsw_same(stamp):
                self._hsw_turn_over(turn, left)     # another play, or Stop, came meanwhile
                return
            self._hsw_live_ask(plan, go, reconnect, stamp, turn, left)
        self._hsw_in_turn(start)
        return True

    def _hsw_live_ask(self, plan: _Plan, go: Callable[[], None], reconnect: bool,
                      stamp: tuple, turn: _Turn, left: str) -> None:
        """(its turn) The channel asked of the server, in place of *left* -
        the session an earlier change opened for nothing - or of the one
        the player reads."""
        paired = self._hs_paired()
        cur = self._hsw_cur
        replaces = left or (cur.sid if cur is not None and not self._hsw_read_by_recording(cur)
                            else "")
        d = self._hsw_direct
        # An external player's hold is never what a channel here replaces:
        # that player plays on beside it, told to its own end.
        own_direct = d.sid if d is not None else ""
        # Its own direct hold for this very channel (played here after the
        # server answered 404 for it): kept until the server opens it - a
        # 404 again plays it here, still told (``_hsw_refused``) - and what
        # plays is never stopped for it: it is that channel.
        keep = bool(own_direct and d is not None
                    and d.key == str(plan.key))
        # Another film or channel played here on the account's one
        # connection: stopped before the server opens the channel - never
        # after its yes, which would be the server's connection to the
        # provider beside the player's own, two at once.
        stopped = not keep and self._hsw_playing_direct_here()
        if stopped:
            self._hsw_stop_first(plan)
            stamp = self._hsw_stamp()
            self._hsw_wait_show(plan, reconnect, stamp)
            # Stop's path ended its hold (``_hsw_moot``): this ask waits for
            # that end (``_hsw_after_ends``) and ends nothing more.
            d = self._hsw_direct
            own_direct = d.sid if d is not None else ""
        # Nothing plays here: its own hold may give its room to the channel.
        idle = reconnect or not getattr(getattr(self, "player", None), "current_url", None)
        ended = {"hold": False}
        sw, sl = _sw(), _sl()

        def over(session: str = "", played: bool = False) -> None:
            self._hsw_turn_over(turn, session, played)

        def open_it() -> Any:
            """The channel opened, a busy server waited for (PATIENT_S)
            while this is still the play asked for; one whose answer was
            lost asked once more - it is the same session or its place."""
            until, lost = time.monotonic() + PATIENT_S, False
            while True:
                try:
                    return open_once()
                except sl.LinkError as e:
                    busy = e.code == sl.BUSY or (
                        # An older server that still opens the change before.
                        e.code == sl.CONFLICT and e.error.get("code") == "too_many_sessions"
                        and time.monotonic() < until - PATIENT_S / 2)
                    if e.code == sl.UNREACHABLE and e.detail == sl.SILENT:
                        busy = True
                    elif e.code == sl.UNREACHABLE and e.detail != sl.UNMADE and not lost:
                        busy = lost = True
                    if (plan.join or not busy or time.monotonic() >= until
                            or self._hsw_gen != stamp[0]):
                        raise
                time.sleep(PATIENT_EVERY_S)

        def open_once() -> Any:
            kw = {"follow": plan.follow} if plan.join else {}
            try:
                return sw.open_session(paired, plan.source, plan.stream, plan.private, replaces, **kw)
            except sl.LinkError as e:
                if not (replaces and e.code == sl.NOT_FOUND):
                    raise
            # What it was to replace is gone there: asked once without it -
            # a 404 then is the channel's own.
            return sw.open_session(paired, plan.source, plan.stream, plan.private, "", **kw)

        def work() -> Any:
            if own_direct and not keep:
                ended["hold"] = True
                sw.end(paired, own_direct)      # its own film is what the channel replaces
            try:
                opened = open_it()
            except sl.LinkError as e:
                if not (keep and idle and e.code == sl.FULL):
                    raise
                # Its own hold takes the room the channel needs: ended
                # there, and asked once more.
                ended["hold"] = True
                sw.end(paired, own_direct)
                return open_it()
            if keep:
                ended["hold"] = True
                sw.end(paired, own_direct)      # the channel takes its hold's place
            return opened

        def done(opened: Any) -> None:
            if ended["hold"] and d is not None:
                # Its own hold ended there, whatever came since (as failed()).
                self._hsw_mark_stale(d.source)
                if self._hsw_direct is d:
                    self._hsw_direct = None     # no longer told
                    if not self._hsw_same(stamp) and self._hsw_plays_key(d.key):
                        # Another play came meanwhile and what it was for
                        # plays on: told again - kept untold until then.
                        self._hsw_direct = _Direct("", d.source, time.monotonic(), d.key,
                                                   d.until, d.private, d.proc)
                        self._hsw_timer_on()
            if not self._hsw_same(stamp):
                self._hsw_wait_hide(stamp)
                over(opened.session)
                return
            over(played=True)
            self._hsw_answered()
            if own_direct and self._hsw_direct is not None and self._hsw_direct.sid == own_direct:
                self._hsw_direct = None
            self._hsw_ready = (stamp, plan.ident, opened)
            go()

        def failed(err: Any) -> None:
            kept: _Direct | None = None
            if ended["hold"] and d is not None:
                self._hsw_mark_stale(d.source)
            if ended["hold"] and d is not None and self._hsw_direct is d:
                self._hsw_direct = None         # ended there: no longer told
                if self._hsw_plays_key(d.key):
                    # What it played plays on (the channel was refused): told
                    # again - kept untold until then.
                    kept = self._hsw_direct = _Direct("", d.source, time.monotonic(), d.key,
                                                      d.until, d.private, d.proc)
                    self._hsw_timer_on()
            if not self._hsw_same(stamp):
                self._hsw_wait_hide(stamp)
                over()
                return
            over()
            self._hsw_wait_hide()
            if not plan.join and keep and not ended["hold"] and getattr(err, "code", "") == sl.FULL:
                # The channel it plays here picked again while its own hold
                # takes the room: played here again, its own connection.
                log.info("home server: the channel played here kept - its own hold is the room")
                plan.live = False
                if not self._hsw_direct_gate(plan, go, reconnect):
                    self._hsw_bypass = (plan.ident, True)
                    go()
            else:
                self._hsw_refused(plan, err, go, reconnect)
            if kept is not None and self._hsw_direct is kept and not self._hsw_asking:
                self._hsw_tick()                # told now, the counts with it
        def refused(err: Any) -> None:
            if not (plan.only_here and paired.may("control") and not plan.private
                    and getattr(err, "code", "") == sl.FULL and self._hsw_same(stamp)):
                failed(err)
                return

            def current() -> bool:
                return (self._hsw_same(stamp) and self._hs_paired() == paired and not self._offline()
                        and self._hs_live_source(self._conn_source()) == plan.source)

            def ask(host: Any) -> None:
                if not host:
                    failed(err)
                    return
                def there() -> None:
                    over()
                    self._hsw_wait_hide(stamp)
                    if not self._hs_switch_playback(plan, go):
                        failed(err)

                if not self._hsw_confirm_transfer(paired, plan, host, current, there):
                    if plan.only_here:          # else its turn went with there()
                        over()
                        self._hsw_wait_hide(stamp)
                    return

                def transfer() -> Any:
                    stop = sl.stop_host_media if host.media else sl.stop_host_channel
                    stop(paired, host)
                    return open_it()
                self._hsw_gate_job(transfer, done, failed)

            self._hsw_gate_job(lambda: sl.host_playback(paired), ask, failed)

        self._hsw_gate_job(work, done, refused)

    def _hsw_refused(self, plan: _Plan, err: Any, go: Callable[[], None],
                     reconnect: bool) -> None:
        """The server did not open the channel: what plays plays on."""
        sl = _sl()
        code = getattr(err, "code", sl.UNREACHABLE)
        log.info("home server: a channel not opened there (%s)", code)
        paired = self._hs_paired()
        if (code == sl.NO_DATA and plan.join and plan.follow == "host" and paired is not None
                and self._hs_activity_allowed(paired) and self._hsw_zapped_to(paired, plan)):
            # This computer's zap, or its try again: the server's window
            # plays it and its provider sends no picture. Not the end of
            # zapping - waited for, named, joined once the server has it,
            # the channel up and down going on from it.
            self._hs_wait_down(paired, plan.source, plan.stream, plan.title)
            return
        cur = self._hsw_cur
        if (plan.join and cur and cur.follow and cur.source == plan.source
                and (reconnect or (cur.follow == plan.follow and cur.stream != plan.stream))):
            # The broadcast we followed has moved or dropped. Do not leave
            # its dead player covering the server card. A local Stop keeps
            # the host, other viewers and any recording's buffer running.
            if code == sl.UNREACHABLE:
                self._hsw_note_err(err)
                self._hsw_sweep = True
            self._hsw_back_to_activity(pair_again_words(code))
            return
        if plan.join and not getattr(self.player, "current_url", None):
            self._hs_activity_later()
        if _host_took(err) and reconnect:
            # Not a drop: the server's window took the account, and no
            # reconnect has the channel back.
            self._hsw_window_took()
        elif _host_took(err):
            self._hsw_say(tr("hs_join_only"), reconnect)
            self._hs_activity_later()
        elif self._hsw_shared_only(plan) and code in (sl.NOT_FOUND, sl.SCOPE, sl.KIDS, sl.PRIVATE):
            self._hsw_say(tr("hsw_not_played"), reconnect)
        elif code == sl.FULL and plan.only_here:
            self._hsw_say(tr("hsw_full_status"), reconnect)
        elif code == sl.FULL:
            self._hsw_full(plan, _sw().read_holders(getattr(err, "error", None)), go, reconnect)
        elif code == sl.PRIVATE:
            self._hsw_private(plan, go, reconnect)
        elif code == sl.NO_DATA:
            ended = (getattr(err, "error", None) or {}).get("ended")
            cur = self._hsw_cur
            if cur is not None and isinstance(ended, str) and ended == cur.sid:
                # The channel it was to replace went first and could not be
                # opened again there: stopped as Stop does, and said.
                self._hsw_cur_gone(cur, tr("hsw_no_data_ended"))
            else:
                self._hsw_say(tr("hsw_no_data"), reconnect)
        elif code == sl.CONFLICT:
            self._hsw_say(tr("hsw_conflict"), reconnect)
        elif code in (sl.NOT_FOUND, sl.SCOPE, sl.KIDS):
            # Not a channel the server serves this device: played here,
            # told as a direct hold - asked first where it may be too many;
            # the channel read through it (asked for once without it after a
            # 404, so this one is the channel's own) ended there first and
            # counted out of the room. The reconnect of its own direct hold
            # plays here again at once, still told.
            plan.live = False
            if not self._hsw_direct_gate(plan, go, reconnect):
                self._hsw_bypass = (plan.ident, True)
                go()
        else:
            if code == sl.UNREACHABLE:
                self._hsw_note_err(err)
                # It may have opened the channel after all: its session
                # looked for once the server answers again (_hsw_sweep_soon).
                self._hsw_sweep = True
            # One that is there and does not answer has what it had: no
            # counts held say what it opened since.
            busy = code == sl.UNREACHABLE and getattr(err, "detail", "") != sl.UNMADE
            self._hsw_unanswered(plan, go, reconnect, sl.BUSY if busy else code)

    def _hsw_zapped_to(self, paired: Any, plan: _Plan) -> bool:
        """*plan* joins the channel this computer itself just put on the
        server's window (``_hs_switch_playback``'s join, after_join
        "control"), or tries again the one it waits for (``_hs_wait_down``)
        - never a change the window made by itself, whose failed join gives
        the card back with Join."""
        action, here = self._hs_next_action, (paired.sid, plan.source, plan.stream)
        if (action and action[3] == "control" and action[1] == paired
                and action[2] == self._hsw_stamp()[1:] and isinstance(action[0], dict)
                and action[0].get("_hs_join") == here):
            return True
        down = self._hs_down_now()
        return bool(down and down[2:4] == (plan.source, plan.stream))

    def _hsw_window_took(self, gone: _Live | None = None) -> None:
        """The server's window began to play on the account the channel
        here was on: its session is ended there and none is opened in its
        place. Stopped as Stop does - so nothing reconnects -, said on the
        video in the words a refused start gets, and the server's card,
        with what it plays and Join, asked for at once. *gone*: its session,
        when the server said it is no more."""
        log.info("home server: the server's window took the account - stopped, Join offered")
        if gone is not None:
            self._hsw_cur_gone(gone, tr("hs_join_only"))
        else:
            try:
                self._rec_let_go()
                self.player.stop_btn.click()
            except Exception as e:  # noqa: BLE001
                log.debug("home server: not stopped: %s", e)
            self._show_stream_error(tr("hs_join_only"), notice=True)
        self._hs_activity_later()

    def _hsw_back_to_activity(self, words: str = "") -> None:
        self._rec_let_go()
        self.player.stop_btn.click()
        self._hs_activity_later()
        self._show_toast(words or tr("hsw_not_played"), 5000)

    def _hsw_say(self, text: str, reconnect: bool) -> None:
        """A refusal: what plays plays on - said beside it, on the video when
        nothing plays, in the status line on a reconnect."""
        if reconnect:
            self._set_status(text, error=True)
        elif self._stoppable():
            self._show_toast(text, 6000)
        else:
            self._show_stream_error(text, notice=True)

    def _hsw_shared_only(self, plan: _Plan) -> bool:
        cur = self._hsw_cur
        p = self._hs_paired()
        return (plan.join or bool(p and not p.may("control"))
                or bool(plan.live and cur and cur.source == plan.source and (cur.follow or cur.solo)))

    def _hsw_unanswered(self, plan: _Plan, go: Callable[[], None], reconnect: bool,
                        code: str | None = None) -> bool:
        """The server does not answer (*code*: what it answered instead,
        None when known not to answer): played here at once where the
        account has room - or the person said Play here since it last
        answered -, else asked; a reconnect holds and is tried again, the
        auto-preview only says it. The reconnect of this computer's own
        told play - a channel played here (a 404, Play here) whose hold is
        kept - is its own connection again: played here again at once,
        still told, while the server is down or its answer did not come -
        never past counts held that say the account has no room for it, nor
        for a token the server no longer takes. One that no longer knows this
        computer, or shows another key, is said so - and the reconnect ended
        with the first (``_hsw_reconnect_over``)."""
        if code is None and _sl().dead(self._hs_paired()):
            code = _sl().GONE
        pair = pair_again_words(code)
        if not plan.join and self._hsw_none_there():
            self._hsw_without(plan, go)
            return True
        if self._hsw_shared_only(plan) and not (reconnect and not plan.join):
            if reconnect and code == _sl().GONE:
                self._hsw_reconnect_over(pair)
            else:
                self._hsw_say(pair or tr("hsw_unanswered_status"), reconnect)
            return True
        d = self._hsw_direct
        if reconnect and d is not None and d.key == str(plan.key) \
                and code in (None, _sl().UNREACHABLE) and self._hsw_room(plan) is not False:
            log.info("home server: does not answer - its own play here reconnects, still told")
            plan.live = False
            self._hsw_bypass = (plan.ident, True)
            go()
            return True
        # A server that answered it is busy (its connections could not be
        # counted, starting, too many asks) is up and its account being
        # taken right now: counts held are no room then - asked.
        room = None if code == _sl().BUSY else self._hsw_room(plan)
        if room is True or self._hsw_said_here:
            self._hsw_play_here(plan, go)
            if room is True:
                self._hsw_say_counts_age()
            return True
        if reconnect and code == _sl().GONE:
            self._hsw_reconnect_over(pair)
            return True
        if reconnect:
            log.info("home server: does not answer - a reconnect not opened past it")
            self._hsw_hold_reconnect(plan, pair or tr("hsw_unanswered_status"))
            return True
        if plan.quiet:
            self._hsw_quiet_say(pair or tr("hsw_unanswered_status"))
            return True
        idx = self._choice_dialog(tr("hs_title"), f"{pair} {tr('hsw_play_here_cost')}" if pair
                                  else tr("hsw_unanswered_body"),
                                  [(tr("common_cancel"), "primary"),
                                   (tr("hsw_play_here"), "normal")])
        if idx == 1:
            # Kept for the whole spell: until the server answers again.
            self._hsw_said_here = True
            self._hsw_play_here(plan, go)
        return True

    def _hsw_reconnect_over(self, text: str) -> None:
        """The reconnect of a play the server will never open again - it no
        longer knows this computer -: ended, and said (*text*)."""
        log.info("home server: it no longer knows this computer - the reconnect ended")
        self._reconnect_off = True
        self._set_status(text, error=True)
        self._show_stream_error(text, notice=True)

    def _hsw_say_counts_age(self) -> None:
        """Room known only from counts older than COUNTS_OLD_S while the
        server does not answer: said in the status line."""
        c = self._hsw_counts
        if c is None:
            return
        age = time.monotonic() - c.at
        if age >= COUNTS_OLD_S:
            self._set_status(tr("hsw_counts_old", n=max(1, int(age // 60))))

    def _hsw_play_here(self, plan: _Plan, go: Callable[[], None],
                       leaving: _Live | None = None) -> None:
        """Played here, past the gate once: told as a direct hold - once
        *leaving*, the channel read through the server it takes the place
        of, ended there."""
        plan.live = False
        if leaving is not None:
            self._hsw_hold_then(plan, go, leaving)
            return
        self._hsw_drop_same(plan)
        self._hsw_bypass = (plan.ident, False)
        go()

    def _hsw_drop_same(self, plan: _Plan) -> None:
        """A play here of the very channel read through the server: that
        session let go first, so the player's hook does not hand it back."""
        cur = self._hsw_cur
        if cur is not None and cur.key == f"{plan.kind}:{plan.key}":
            self._hsw_left(cur)

    def _hsw_cur_gone(self, cur: _Live, text: str) -> None:
        """The server ended the channel the player reads: forgotten here,
        stopped as Stop does, and said."""
        self._hsw_mark_stale(cur.source)
        self._hsw_forget(cur)
        if self._hsw_cur is cur:
            self._hsw_cur = None
        try:
            self._rec_let_go()
            self.player.stop_btn.click()
        except Exception as e:  # noqa: BLE001
            log.debug("home server: not stopped: %s", e)
        self._show_stream_error(text, notice=True)

    def _hsw_quiet_say(self, text: str, reconnect: bool = False) -> None:
        """What a reconnect or the auto-preview cannot ask: the status line
        while something plays (or on a reconnect), else on the video."""
        if reconnect or self._stoppable():
            self._set_status(text, error=True)
        else:
            self._show_stream_error(text, notice=True)

    def _hsw_hold_reconnect(self, plan: _Plan, text: str) -> None:
        """A reconnect held (the account full, the server not answering):
        said in the status line and looked at again every HELD_EVERY_MS -
        tried again once the server answers with room, else said on the
        video after HELD_MAX_S. One tried again that is held once more is
        said on the video at once."""
        self._set_status(text, error=True)
        tried = self._hsw_retried
        self._hsw_retried = None
        if tried is not None and tried[0] == plan.ident and time.monotonic() - tried[1] < 60.0:
            self._show_stream_error(text, notice=True)
            return
        if plan.again is None:
            return
        self._hsw_held = (self._hsw_stamp(), plan, time.monotonic() + HELD_MAX_S, text)
        QTimer.singleShot(HELD_EVERY_MS, self._hsw_held_look)

    def _hsw_held_look(self) -> None:
        held = self._hsw_held
        if held is None or sip.isdeleted(self):
            return
        stamp, plan, until, text = held
        paired = self._hs_paired()
        if paired is None or not self._hsw_same(stamp) or \
                str(getattr(self, "_playing_key", None)) != str(plan.key):
            self._hsw_held = None               # something else came meanwhile
            return

        def later() -> None:
            if self._hsw_held is not held:
                return
            if time.monotonic() >= until:
                self._hsw_held = None
                log.info("home server: a held reconnect given up")
                self._show_stream_error(text, notice=True)
                return
            QTimer.singleShot(HELD_EVERY_MS, self._hsw_held_look)

        def done(c: Any) -> None:
            if self._hsw_held is not held:
                return
            self._hsw_answered()
            self._hsw_counts_in(c)
            if not self._hsw_same(stamp) or \
                    str(getattr(self, "_playing_key", None)) != str(plan.key):
                self._hsw_held = None           # another play came meanwhile: not replaced
                return
            if self._hsw_room(plan) is False:
                later()
                return
            self._hsw_held = None
            log.info("home server: a held reconnect tried again")
            self._hsw_retried = (plan.ident, time.monotonic())
            self._reconnect_key = plan.key
            plan.again()

        def failed(err: Any) -> None:
            self._hsw_note_err(err)
            if (self._hsw_held is held and self._hsw_same(stamp)
                    and getattr(err, "code", "") == _sl().GONE):
                self._hsw_held = None
                self._hsw_reconnect_over(pair_again_words(err))
                return
            if self._hsw_held is held and self._hsw_same(stamp) and self._hsw_none_there():
                # Nothing of its left there: the channel is this computer's.
                self._hsw_held = None
                self._reconnect_key = plan.key
                plan.again()
                return
            later()
        self._hsw_job(self._hsw_after_ends(self._hsw_counts_call(paired)), done, failed)

    def _hsw_private(self, plan: _Plan, go: Callable[[], None], reconnect: bool) -> None:
        """No memory on the server for a private channel: played here
        directly, asked first (never on the disk there)."""
        if reconnect or plan.quiet:
            self._hsw_quiet_say(tr("hsw_private_status"), reconnect)
            return
        idx = self._choice_dialog(tr("hs_title"), tr("hsw_private_body"),
                                  [(tr("common_cancel"), "primary"),
                                   (tr("hsw_play_here"), "normal")])
        if idx == 1:
            # The channel read through the server ends there before the
            # play here is told: one connection, never two side by side.
            cur = self._hsw_cur
            leaving = cur if cur is not None and not self._hsw_read_by_recording(cur) else None
            self._hsw_play_here(plan, go, leaving)

    # -- a full account ---------------------------------------------------------------------
    def _hsw_who(self, holders: list, shown: dict | None = None, kids: bool = False) -> str:
        """Who holds a full account, in words: for a kids profile only that
        a device at home does, and a channel the lists do not show (not in
        *shown*, when given: hidden, locked, a kids profile's) not named."""
        if kids:
            return tr("hsw_h_taken")
        # A film another device plays named only while the lists here show
        # everything: no category locked while the lock is shut.
        titles = self._hsw_titles_ok()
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
                parts.append(tr("hsw_h_direct_title", device=h.device, title=h.title)
                             if h.title and titles else tr("hsw_h_direct", device=h.device))
            elif h.channel and (shown is None or h.stream in shown):
                device = tr("hsw_h_server") if h.device == _sw().THE_SERVER else h.device
                parts.append(tr("hsw_h_channel", device=device, channel=h.channel))
            else:
                parts.append(tr("hsw_h_taken"))
        return tr("onb_list_sep").join(parts) or tr("hsw_h_taken")

    def _hsw_titles_ok(self) -> bool:
        """Whether a title another device plays may be named here: not for a
        kids profile, nor while a parental PIN is set and the lock is shut -
        what it plays may be of a category the lists here hide."""
        try:
            if self._profile_kids():
                return False
            lock = getattr(self, "parental", None)
            return lock is None or not lock.has_pin() or bool(lock.session_unlocked)
        except Exception:  # noqa: BLE001 - not known: not named
            return False

    def _hsw_kids(self) -> bool:
        try:
            return bool(self._profile_kids())
        except Exception:  # noqa: BLE001 - not known: the safer side
            return True

    def _hsw_shown(self, source: str, then: Callable[[dict], None]) -> None:
        """The channels the lists show of *source* by stream id (hidden,
        locked while the lock is shut, a kids profile's left out) handed to
        *then* - {} for another source's or when none could be read."""
        if source not in (self._conn_source(), self._hs_live_source(self._conn_source())):
            then({})
            return
        client, stamp = getattr(self, "client", None), self._hsw_stamp()
        from .mw_commands import _rows_job

        def found(rows: Any) -> None:
            if not self._hsw_same(stamp) or client is not getattr(self, "client", None):
                return
            then({str(r.get("stream_id")): r for r in self._chno_rows(list(rows or []))})

        def failed(_e: Any = None) -> None:
            if self._hsw_same(stamp):
                then({})
        run_async(self.pool, _rows_job(self, client), found, failed)

    def _hsw_full(self, plan: _Plan, holders: list, go: Callable[[], None],
                  reconnect: bool) -> None:
        """Every connection is in use: who holds them said; Join their
        channel, Stop it on their device (admin), or Cancel - a kids profile
        and a channel the lists do not show hear only that a device at home
        holds it, with no Stop. A reconnect holds (tried again once there
        is room), the auto-preview only says it - no question over what
        dropped or what was only looked at."""
        if reconnect:
            self._hsw_hold_reconnect(plan, tr("hsw_full_status"))
            return
        if plan.quiet:
            self._hsw_quiet_say(tr("hsw_full_status"))
            return
        kids = self._hsw_kids()
        chans = [h for h in holders if h.channel and h.source == plan.source and h.stream
                 and not h.private]
        paired = self._hs_paired()
        # A window playing a film holds a slot without a channel ID. The
        # holder alone says nothing about which title the window shows.
        if (not kids and paired and paired.may("control") and not plan.join and not plan.private
                and any(h.server and not h.recording and not h.private for h in holders)):
            def window(rows: dict) -> None:
                self._hs_switch_offer(plan, rows, lambda: self._hsw_full_ask(
                    plan, self._hsw_who(holders, rows), chans, rows, go), include_media=True)
            self._hsw_shown(plan.source, window)
            return
        if kids or not any(h.channel for h in holders):
            self._hsw_full_ask(plan, self._hsw_who(holders, {}, kids), [], {}, go)
            return
        def loaded(shown: dict) -> None:
            def normal() -> None:
                self._hsw_full_ask(plan, self._hsw_who(holders, shown), chans, shown, go)

            if any(h.device == _sw().THE_SERVER and h.stream in shown for h in chans):
                self._hs_switch_offer(plan, shown, normal)
            else:
                normal()
        self._hsw_shown(plan.source, loaded)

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
                acts.append(lambda h=h: self._hs_join_holder(paired, h.source, h.stream))
        if paired is not None and paired.may("admin") and not self._hsw_kids():
            for h in chans:
                if h.sessions and h.stream in shown:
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
            self._hsw_mark_stale(holder.source or plan.source)  # their channel ended there
            if self._hsw_same(stamp):
                go()
        self._hsw_job(lambda: _end_all(paired, sids), done, lambda _e: done(None))

    # -- a direct hold ------------------------------------------------------------------------
    def _hsw_direct_gate(self, plan: _Plan, go: Callable[[], None], reconnect: bool) -> bool:
        """A film, catch-up or a channel the server does not take: played
        here and told first. Asked about when the account is full or its
        limit is not known; the channel this computer reads through the
        server ended there before the film opens - one connection - and
        only once it is to play (a Cancel leaves it playing). False: the
        reconnect of its own direct hold - it goes on, still told."""
        direct = self._hsw_direct
        if reconnect and direct is not None and direct.key == str(plan.key):
            return False                        # its own connection again: still told
        # Whatever loading indicator an earlier ask put up is moot now.
        self._hsw_wait_hide()
        cur = self._hsw_cur
        cur = cur if cur is not None and not self._hsw_read_by_recording(cur) else None
        c = self._hsw_counts
        if self._hsw_counts_known(plan.source) and c is not None \
                and 0.0 <= time.monotonic() - c.at <= COUNTS_AGAIN_S:
            # Asked within a minute (the tick asks every minute while
            # something plays): another device may have opened one since
            # older ones - those are asked again first.
            self._hsw_direct_decide(plan, go, reconnect, cur)
            return True
        if self._hsw_reach_now().down():
            return self._hsw_unanswered(plan, go, reconnect)
        paired = self._hs_paired()
        self._hsw_gen += 1
        stamp = self._hsw_stamp()

        def done(got: Any) -> None:
            if not self._hsw_same(stamp):
                return
            self._hsw_answered()
            self._hsw_counts_in(got)
            self._hsw_direct_decide(plan, go, reconnect, cur if cur is self._hsw_cur else None)

        def failed(err: Any) -> None:
            if not self._hsw_same(stamp):
                return
            self._hsw_note_err(err)
            code = getattr(err, "code", None)
            self._hsw_unanswered(plan, go, reconnect, code if pair_again_words(code) else None)
        self._hsw_gate_job(self._hsw_counts_call(paired), done, failed)
        return True

    def _hsw_direct_decide(self, plan: _Plan, go: Callable[[], None], reconnect: bool,
                           leaving: _Live | None = None) -> None:
        """Room, or asked: the server told first, then played (through
        *go*). Room only once *leaving* - the channel read through the
        server that this play takes the place of - goes: ended there first
        and the counts asked again (``_hsw_freed_then``). What only takes
        the place of this computer's own told play is never asked about."""
        room = self._hsw_room(plan)
        if room is not True and leaving is not None \
                and self._hsw_room(plan, leaving=leaving) is True:
            self._hsw_freed_then(plan, go, reconnect, leaving)
            return
        if room is not True and not self._hsw_replaces_own(plan):
            if reconnect:
                self._hsw_hold_reconnect(plan, tr("hsw_full_status"))
                return
            if plan.quiet:
                self._hsw_quiet_say(tr("hsw_full_status"))
                return
            if not self._hsw_ask_direct(plan):
                return
        self._hsw_hold_then(plan, go, leaving)

    def _hsw_replaces_own(self, plan: _Plan) -> bool:
        """Whether this play only takes the place of this computer's own
        play told as a direct hold - the next episode, the archive sought,
        a programme's timeshift: the player's own connection, not one more."""
        d = self._hsw_direct
        return (d is not None and d.source == plan.source
                and self._hsw_plays_key(d.key))

    def _hsw_freed_then(self, plan: _Plan, go: Callable[[], None], reconnect: bool,
                        leaving: _Live) -> None:
        """A play with room only once *leaving* gives its connection back:
        ended there and the counts asked again - room then, the server told
        and played; none (another device watches it too), taken back at once
        - a join, no connection more - then asked, its Cancel leaving it
        playing."""
        paired, sw, sl = self._hs_paired(), _sw(), _sl()
        private = bool(plan.private or privacy.playback_private(plan.kind, plan.key))
        title = "" if private or self._profile_kids() else plan.title
        until = None
        d = self._hsw_direct
        own_since = d.since if d is not None and d.sid \
            and d.source == plan.source else None
        e = self._hsw_ext_alive()
        ext_since = e.since if e is not None and e.sid and e.source == plan.source else None
        here: int | None
        try:
            uses = [u for u in self._conn_uses(free_player=True) if u.kind != "home"]
            here = self._conn_own(uses, plan.source)
            cap = self._conn_cap(self._conn_account(plan.source))
        except Exception as e:  # noqa: BLE001 - not known: asked
            log.debug("home server: the room not counted: %s", e)
            here, cap = None, None
        self._hsw_gen += 1
        stamp = self._hsw_stamp()
        counts = self._hsw_counts_call(paired)

        def work() -> dict:
            out: dict = {}
            sw.end(paired, leaving.sid)
            c = None
            try:
                c = out["counts"] = counts()
            except sl.LinkError as e:
                out["down"] = e.code == sl.UNREACHABLE
            room = None
            if c is not None and here is not None:
                own = (1 if own_since is not None and own_since <= c.at else 0) + \
                    (1 if ext_since is not None and ext_since <= c.at else 0)
                room = sw.room(c.of(plan.source), cap, own_direct=own, here=here)
            out["room"] = room
            if room is True:
                try:
                    out["sid"] = sw.hold_direct(paired, plan.source, private, title)
                except sl.LinkError:
                    pass                        # not told: it plays as decided
                return out
            try:
                out["again"] = sw.open_session(paired, leaving.source, leaving.stream,
                                               leaving.private)
            except sl.LinkError as e:
                out["again_err"] = e
            return out

        def done(out: dict) -> None:
            if "counts" in out:
                self._hsw_answered()
                self._hsw_counts_in(out["counts"])
            else:
                self._hsw_mark_stale(leaving.source)    # ended there, no counts after it
                if out.get("down"):
                    self._hsw_reach_now().note(False)
            if not self._hsw_same(stamp):
                again = out.get("again")
                self._hsw_end_soon([str(out.get("sid") or ""),
                                    again.session if again is not None else ""])
                return
            if out["room"] is True:
                self._hsw_forget(leaving)
                if self._hsw_cur is leaving:
                    self._hsw_cur = None
                # Not told (the server did not answer): kept untold, and
                # told by the tick once it answers again.
                self._hsw_direct = _Direct(str(out.get("sid") or ""), plan.source,
                                           time.monotonic(), str(plan.key), until, private)
                self._hsw_timer_on()
                self._hsw_bypass = (plan.ident, True)
                go()
                return
            log.info("home server: its channel freed nothing - taken back before asking")
            self._hsw_lost(leaving, out.get("again"), out.get("again_err"), stamp)
            if self._hsw_cur is not leaving:
                return                          # not had back: stopped and said
            if reconnect:
                self._hsw_hold_reconnect(plan, tr("hsw_full_status"))
            elif plan.quiet:
                self._hsw_quiet_say(tr("hsw_full_status"))
            elif self._hsw_ask_direct(plan):
                self._hsw_hold_then(plan, go, leaving)

        def failed(err: Any) -> None:
            self._hsw_mark_stale(leaving.source)
            if self._hsw_same(stamp):
                log.info("home server: a film in place of its channel not looked at (%s)",
                         type(err).__name__)
                self._hsw_lost(leaving, None, err, stamp)
        self._hsw_gate_job(work, done, failed)

    def _hsw_hold_then(self, plan: _Plan, go: Callable[[], None],
                       leaving: _Live | None = None) -> None:
        """The channel *leaving* ended there and the server told of the play
        before it opens - the channels nobody watches there give way to a
        direct hold (the room counted them out) - then played. A server
        that does not answer is not told: it plays as decided."""
        paired, sw = self._hs_paired(), _sw()
        private = bool(plan.private or privacy.playback_private(plan.kind, plan.key))
        title = "" if private or self._profile_kids() else plan.title
        until = None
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
                self._hsw_mark_stale(leaving.source)    # ended there before the hold
            self._hsw_drop_same(plan)

        def done(sid: Any) -> None:
            old = self._hsw_direct
            if old is not None and old.sid and old.source == plan.source:
                # One per device, kind and source: the hold before it ended
                # there by it - the counts held that count it asked again.
                self._hsw_mark_stale(old.source)
            if not self._hsw_same(stamp):
                self._hsw_mark_stale(plan.source)
                self._hsw_end_soon([str(sid)])
                return
            if old is not None and old.sid and old.source != plan.source:
                self._hsw_end_direct(old)       # of another source: kept there otherwise
            self._hsw_answered()
            let_go_leaving()
            self._hsw_direct = _Direct(str(sid), plan.source, time.monotonic(), str(plan.key),
                                       until, private)
            self._hsw_timer_on()
            self._hsw_bypass = (plan.ident, True)
            go()

        def failed(err: Any) -> None:
            if not self._hsw_same(stamp):
                return
            self._hsw_note_err(err)
            log.info("home server: a play here not told (%s)", getattr(err, "code", "error"))
            let_go_leaving()
            old = self._hsw_direct
            if old is not None and old.sid and old.source != plan.source:
                self._hsw_end_direct(old)       # of another source: kept there otherwise
            # Kept untold: the tick tells the server once it answers again.
            self._hsw_direct = _Direct("", plan.source, time.monotonic(), str(plan.key),
                                       until, private)
            self._hsw_timer_on()
            self._hsw_bypass = (plan.ident, True)
            go()
        log.debug("home server: telling it of a play here (%s)",
                  "private" if private else plan.kind)
        self._hsw_gate_job(work, done, failed)

    def _hsw_ask_direct(self, plan: _Plan, late: bool = False) -> bool:
        c = self._hsw_counts
        count = c.of(plan.source) if c is not None and c.fresh() and not late else None
        cap = self._conn_cap(self._conn_account(plan.source))
        if count is None:
            said = tr("hsw_direct_not_known")       # no fresh counts: never "0 of N"
        else:
            # This computer's own external players of the source counted too:
            # those the counts do not count yet as well.
            ext = sum(1 for x in self._hsw_exts_living() if x.source == plan.source)
            n = max(0, count.in_use - count.idle - self._hsw_ext_held(plan.source, c.at)) + ext
            limit = cap if cap is not None else count.limit
            said = (tr("hsw_direct_count", n=n, limit=limit) if limit is not None
                    else tr("hsw_direct_unknown", n=n))
        idx = self._choice_dialog(tr("hs_title"), tr("hsw_direct_body", count=said),
                                  [(tr("common_cancel"), "primary"),
                                   (tr("hsw_play_anyway"), "normal")])
        return idx == 1

    def _hsw_room(self, plan: _Plan | _Live, keep_player: bool = False,
                  leaving: _Live | None = None) -> bool | None:
        """Room for this play on the account, as the server's fresh counts
        and this computer's own other connections say - the player's in
        place of what it plays now, or beside it (*keep_player*); *leaving*,
        a channel read through the server that the play takes the place of,
        counted out of the server's. None: not known."""
        c = self._hsw_counts
        if c is None or not c.fresh():
            return None
        try:
            # First: an external player that ended has its hold ended.
            uses = [u for u in self._conn_uses(free_player=not keep_player) if u.kind != "home"]
            here = self._conn_own(uses, plan.source)
            cap = self._conn_cap(self._conn_account(plan.source))
        except Exception as e:  # noqa: BLE001 - not known then
            log.debug("home server: the room not counted: %s", e)
            return None
        count = c.of(plan.source)
        d = self._hsw_direct
        # This computer's own direct hold: the player's connection, counted
        # here already (or taken the place of); an external player's hold on
        # the source, those players counted here too (``_hsw_home_uses``) as
        # they go on beside it.
        own = 1 if (d is not None and d.sid and d.source == plan.source
                    and d.since <= c.at) else 0
        own += self._hsw_ext_held(plan.source, c.at)
        if leaving is not None and leaving.source == plan.source and leaving.opened <= c.at:
            own += 1
        cur = self._hsw_cur
        if leaving is None and cur is not None and cur.source == plan.source \
                and cur.opened > c.at:
            here += 1       # opened there since the counts were asked: not in them
        return _sw().room(count, cap, own_direct=own, here=here)

    def _hsw_may_look_beside(self) -> bool:
        """Whether a short request to the provider may go out beside what
        plays (the archive's look, mw_timeshift): not while the player reads
        a channel through the server and no room for one more is known."""
        cur = self._hsw_cur
        if cur is None or not self._hsw_owns_player():
            return True
        return self._hsw_room(cur, keep_player=True) is True

    def _hsw_hold_soon(self, plan: _Plan, until: float | None = None,
                       external: bool = False) -> None:
        """The server told of what plays here without it (never refused,
        one per device, kind and source - the older of the same source
        replaced there: the player's, or with *external* an external
        player's, ``_hsw_ext``), off the window's thread. The one it replaces
        there, once told, is ended there by it: the counts held that count it
        are asked again (``_hsw_mark_stale``). The player's own hold of
        another source is ended (the server would keep it). An external
        player still playing is kept counted (``_hsw_ext_others``), its hold
        too where it is of another source; of the same one the new hold is
        theirs together (the server counts one per source)."""
        paired = self._hs_paired()
        if paired is None:
            return
        sw = _sw()
        private = bool(plan.private or privacy.playback_private(plan.kind, plan.key))
        title = "" if private or self._profile_kids() else plan.title
        held = _Direct("", plan.source, time.monotonic(), str(plan.key), until, private,
                       telling=True)
        if external:
            replaced = plan.source if self._hsw_ext_held(plan.source) else ""
            before = self._hsw_ext
            if before is not None and self._hsw_ext_alive() is before:
                self._hsw_ext_others = [*(self._hsw_ext_others or []), before]
            self._hsw_ext = held
        else:
            before = self._hsw_direct
            self._hsw_direct = held
            replaced = before.source if before is not None and before.sid else ""
            if replaced and replaced != plan.source:
                # The server keeps a hold of another source beside this one:
                # ended - the play it was for is over.
                self._hsw_end_direct(before)
                replaced = ""

        def mine() -> bool:
            return (self._hsw_ext if external else self._hsw_direct) is held

        def done(sid: Any) -> None:
            held.telling = False
            self._hsw_gone, self._hsw_lost_at = False, None     # its program runs
            self._hsw_sweep_later()             # the server answers again
            if replaced:
                # Its older one ended there by this one: counts held that
                # count it are asked again, never read as they are.
                self._hsw_mark_stale(replaced)
            if mine() or (external and self._hsw_ext_counts(held)):
                # Counted there from its answer on: counts asked before it
                # came may not count it. Older players of its source share it.
                held.sid, held.since = str(sid), time.monotonic()
                if external:
                    self._hsw_ext_cover(held)
                self._hsw_timer_on()
            elif external and (heir := next((y for y in self._hsw_exts_living()
                                             if y.source == plan.source), None)) is not None:
                # It replaced there the hold of an external player of its
                # source that plays on (D-L7): that player's, counted from now.
                heir.sid, heir.since = str(sid), time.monotonic()
                self._hsw_ext_cover(heir)
                self._hsw_timer_on()
            else:
                self._hsw_mark_stale(plan.source)
                self._hsw_end_soon([str(sid)])  # Stop or another play came first

        def failed(err: Any) -> None:
            held.telling = False
            self._hsw_note_err(err)
            if mine():
                self._hsw_timer_on()            # kept untold: the tick tells it later
        log.debug("home server: told of a play here (%s)", "private" if private else plan.kind)
        # The one of before is replaced there by the new one (one per device,
        # kind and source).
        more = {"external": True} if external else {}
        self._hsw_job(lambda: sw.hold_direct(paired, plan.source, private, title, **more),
                      done, failed)

    def _hsw_viewer_direct(self, local: str) -> bool:
        """A viewer can't hand a shared source to an unmanaged player.
        Separate logins stay independent, even when playlist IDs match."""
        p = self._hs_paired()
        if not p or p.may("control") or not local:
            return False
        known, matches = self._hs_account_sources(local)
        if matches:
            return True
        if local in known:
            return False
        if local in self._hs_served():
            return True
        # A first external click can precede the account comparison.
        key = self._hs_account_key(p, local)
        if key and (not self._hs_accounts or self._hs_accounts[0] != key):
            self._hs_check_account(p)
            return True
        return False

    def _hsw_external(self, url: str, title: str, kind: str, key: Any, item: Any = None,
                      own_buffer: bool = True) -> bool:
        """An external player about to open *url*: told to the server as a
        direct hold - asked first where the account may be full - renewed
        for EXTERNAL_MAX_S at most. False: not opened. *own_buffer* False:
        an address opened by hand, no source's - nothing told."""
        if (isinstance(item, dict) and item.get("_hs_join")) or (
                own_buffer and kind in ("live", "movie", "episode", "vod")
                and self._hsw_viewer_direct(self._conn_source())):
            self._hsw_say(tr("hsw_not_played"), False)
            return False
        from ..core import connections, rec_target
        self._external_source_wait = None
        try:
            plan = self._hsw_plan(url, key, kind, item, False, own_buffer, False, title)
        except Exception as e:  # noqa: BLE001 - opened as before
            log.debug("home server: an external play not looked at: %s", e)
            plan = None
        if plan is None:
            if own_buffer and kind in ("live", "movie", "episode", "vod") and connections.is_network(url):
                source = self._hsw_source_of(key, item)[0]
                held = rec_target.reserved(getattr(getattr(self, "rec", None), "jobs", ()))
                if held:
                    accounts = self._conn_accounts()
                    if not source or any(accounts.get(s, s) == accounts.get(source, source) for s in held):
                        self._hsw_say(tr("hsw_full_status"), False)
                        return False
                self._external_source_wait = source
            return True
        return self._hsw_external_plan(plan)

    def _hsw_external_plan(self, plan: _Plan) -> bool:
        """``_hsw_external`` for *plan*, a served source's play. False: not
        opened."""
        paired = self._hs_paired()
        if paired and not paired.may("control"):
            # An external player cannot follow a server change or revocation.
            self._hsw_say(tr("hsw_not_played"), False)
            return False
        plan.live = False
        # Asked again when not fresh, a moment at most; not had in time and
        # old, not known (D-M3): asked.
        late = self._hsw_counts_now(plan.source)
        # Beside the player here, which goes on (its own told play counted
        # as its connection): never one more opened unasked.
        if (late or self._hsw_room(plan, keep_player=True) is not True) \
                and not self._hsw_ask_direct(plan, late):
            return False
        # A hold of its own beside the player's (``_hsw_ext``): a film played
        # here next never replaces it, here or there, and the player counts
        # as this computer's own connection while its process lives - each
        # of them, with no embedded player too (every play an external one).
        self._hsw_hold_soon(plan, until=time.monotonic() + _sw().EXTERNAL_MAX_S, external=True)
        self._hsw_ext_wait = self._hsw_ext
        return True

    def _hsw_ext_alive(self) -> _Direct | None:
        """The external player's hold while that player plays (or is about
        to start): its process not ended, its time not past."""
        e = self._hsw_ext
        return e if e is not None and self._hsw_ext_lives(e) else None

    def _hsw_ext_lives(self, e: _Direct) -> bool:
        """External player *e* plays (or is about to start): its process not
        ended, its time not past."""
        return not self._hsw_proc_ended(e) and \
            (e.until is None or time.monotonic() <= e.until)

    def _hsw_exts_living(self) -> list[_Direct]:
        """Every external player of this computer's that plays, the newest
        first: the one told last and those before it still playing."""
        e = self._hsw_ext_alive()
        others = [o for o in reversed(self._hsw_ext_others or []) if self._hsw_ext_lives(o)]
        return ([e] if e is not None else []) + others

    def _hsw_ext_counts(self, d: _Direct) -> bool:
        """External player *d* is still counted here: the one told last or
        one before it that still plays."""
        return d is self._hsw_ext or any(o is d for o in (self._hsw_ext_others or []))

    def _hsw_ext_held(self, source: str, at: float | None = None) -> int:
        """Whether the server counts an external hold of this computer's on
        *source* (one per source: 1 or 0) - told by *at* when given."""
        return 1 if any(x.sid and x.source == source and (at is None or x.since <= at)
                        for x in self._hsw_exts_living()) else 0

    def _hsw_ext_cover(self, held: _Direct) -> None:
        """*held*'s hold told: it replaced there the older one of its source,
        which every external player of that source shares from now on."""
        for o in [self._hsw_ext, *(self._hsw_ext_others or [])]:
            if o is not None and o is not held and o.source == held.source:
                o.sid = ""

    def _hsw_ext_holders(self) -> list[_Direct]:
        """The external players the server holds for, one per source: the
        newest of each source that plays (the others share its hold)."""
        out: dict[str, _Direct] = {}
        for x in self._hsw_exts_living():
            if x.source not in out:
                out[x.source] = x
            elif x.sid and not out[x.source].sid and not out[x.source].telling:
                # Older, still told: its hold goes on for its source's newest.
                h = out[x.source]
                h.sid, h.since, x.sid = x.sid, x.since, ""
        return list(out.values())

    def _hsw_ext_settle(self) -> None:
        """External players that ended (their process, or their time is
        past) forgotten: a hold there of one that ended is handed to another
        external player of its source still playing (the server counts one
        per source) - else ended there and the counts held asked again; the
        newest still playing is the one told last from then on. Asked by the
        tick, the counts asked and the account's connections counted (so a
        player that ended is never counted until the next minute) - on the
        window's thread alone."""
        if threading.current_thread() is not threading.main_thread():
            return
        every = [x for x in [self._hsw_ext, *reversed(self._hsw_ext_others or [])]
                 if x is not None]
        living = [x for x in every if self._hsw_ext_lives(x)]
        for x in every:
            if any(y is x for y in living) or not x.sid:
                continue
            heir = next((y for y in living if y.source == x.source and not y.sid), None)
            if heir is not None and not heir.telling:
                # Its hold goes on for the player of its source still
                # playing, counted there from when it was.
                heir.sid, heir.since = x.sid, x.since
            else:
                self._hsw_end_direct(x)
            x.sid = ""
        self._hsw_ext = living[0] if living else None
        self._hsw_ext_others = list(reversed(living[1:])) or None

    def _external_launched(self, proc: Any) -> None:
        """(media/players.launch_window) The external player for the direct
        hold just told: its process kept, so the hold ends with it (the
        tick) - or none started, and the hold ended at once."""
        d, self._hsw_ext_wait = self._hsw_ext_wait, None
        source, self._external_source_wait = self._external_source_wait, None
        if d is None:
            if source is not None and proc is not None:
                # The external process can keep the provider connection after
                # a source switch. Keep its process and source, never its URL.
                self._external_streams = tuple(
                    (pid, p) for pid, p in self._external_streams if p.poll() is None
                ) + ((source, proc),)
            return
        if d is self._hsw_ext:
            if proc is None:
                d.until = -1.0                  # none started: over at once
                self._hsw_ext_settle()          # kept for another still playing, else ended
                if self._hsw_ext is d:
                    self._hsw_ext = None
                    self._hsw_end_direct(d)
            else:
                d.proc = proc
            return
        others = getattr(self, "_hsw_ext_others", None) or []
        if any(o is d for o in others):
            # Its hold replaced there by a later external player's already.
            if proc is None:
                self._hsw_ext_others = [o for o in others if o is not d] or None
            else:
                d.proc = proc

    def _hsw_core_failed(self, kind: str, key: Any) -> None:
        """(the playback path: the player's core could not start) The
        channel the server's session was to play here: that session let go
        there, and the play's direct hold."""
        cur = self._hsw_cur
        if cur is not None and cur.key == f"{kind}:{key}":
            log.info("home server: the player could not start - its session let go")
            self._hsw_left(cur)
        d = self._hsw_direct
        if d is not None and d.key == str(key):
            # Its direct hold too (D-L8): the player still names the play
            # (``_stoppable``), so ``_hsw_direct_check`` would keep it.
            self._hsw_direct = None
            self._hsw_end_direct(d)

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
        from ..media.dvr_player import LiveHookRefused
        pend, self._hsw_pending = self._hsw_pending, None
        if pend is not None and key is not None and key == pend[0]:
            try:
                return self._hsw_take(url, key, pend[1], pend[2])
            except LiveHookRefused:
                raise
            except Exception as e:  # noqa: BLE001 - never the provider's address instead
                # Anything else the player would take for "play it as
                # before": its session ended there, and refused.
                log.warning("home server: the channel not taken (%s)", type(e).__name__)
                cur = self._hsw_cur
                if cur is not None and cur.sid == pend[1].session:
                    self._hsw_forget(cur)
                    self._hsw_cur = None
                self._hsw_end_soon([pend[1].session])
                raise LiveHookRefused(f"its session not taken: {type(e).__name__}") from None
            finally:
                self._live_hook_sync()
        if pend is not None:
            self._hsw_end_soon([pend[1].session])
        if key is not None and self._hsw_promised(key):
            # A channel made ready on the server whose session is gone by
            # now (another play took the hook meanwhile): never the
            # provider's address in its place.
            self._live_hook_sync()
            raise LiveHookRefused("its session was let go before the player took it")
        cur = self._hsw_cur
        if cur is not None and key is not None and key == cur.key:
            # The same channel played again by the player itself (the
            # picture's fallback plays its stream once more): the server's
            # session again - its buffer, else the relay - or nothing.
            try:
                return self._hsw_again(cur)
            finally:
                self._live_hook_sync()
        if cur is not None:
            self._hsw_left(cur)         # the player leaves the server's channel
        self._live_hook_sync()
        if self.__dict__.get("_home") is not None:
            return self._server_live_hook(url, key)
        return None

    def _hsw_again(self, cur: _Live) -> str:
        """*cur*'s way for the player once more: its buffer adopted again
        while it is open, else the relay's address for its session.
        LiveHookRefused when neither can be had."""
        from ..media.dvr_player import LiveHookRefused
        relay = getattr(self, "_hs_relay", None)
        try:
            s = cur.dvr
            if s is not None and not s.closed:
                got = self.player._dvr_adopt(s)
                if got is not None:
                    return str(got)
            elif relay is not None and cur.alias:
                return str(relay.watch_url(cur.alias))
        except Exception as e:  # noqa: BLE001 - refused below
            log.debug("home server: the channel not taken again: %s", e)
        raise LiveHookRefused("the server's channel could not be taken again")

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
        old = self._hsw_cur
        solo = bool(not plan.follow and not plan.private and paired.may("control")
                    and (plan.window_idle or (old and old.solo and old.source == plan.source)))
        if old is not None and old.sid == opened.session and old.alias:
            # The same session (the channel it plays asked for again): its
            # alias kept, nothing ended - or, one the relay let go of (past
            # its most), a fresh one for the same session.
            alias = old.alias
            if not relay.point(alias, opened.session):
                self._hsw_forget(old)
                alias = relay.watch(opened.session)
        else:
            alias = relay.watch(opened.session)
            if old is not None:
                self._hsw_left(old, replaced=old.sid == opened.replaced)
        address = relay.watch_url(alias)
        if plan.follow == "host" and (old is None or
                                      (old.source, old.stream) != (plan.source, plan.stream)):
            # EOF during a remote zap belongs to the previous channel. Only
            # retries of the same broadcast share its reconnect budget.
            self._stream_retries = 0
        live = _Live(opened.session, alias, plan.source, plan.stream, key, url, plan.private,
                     time.monotonic(), shared=bool(getattr(opened, "shared", False)),
                     shared_at=time.monotonic(), follow=plan.follow, solo=solo)
        self._hsw_cur = live
        relay.on_gone = self._hsw_told_gone
        self._hs_follow_start(live)
        self._hs_player_controls(live, plan)
        self._hsw_timer_on()
        p = self.player
        if p._dvr_wanted(address) and p._live_rewind_minutes() > 0:
            session = None
            try:
                pool = p.dvr_pool_for_server(0.0)
                pool.configure(p._live_rewind_minutes() * 60, p._dvr_space_bytes())
                session = pool.open(address, BUFFER_PREFIX + key, source=plan.source,
                                    private=plan.private, ingest_factory=_relay_ingest)
            except Exception as e:  # noqa: BLE001 - the player reads the relay itself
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
            self._hs_follow_stop()
        if not replaced and self._hsw_read_by_recording(live):
            kept = self._hsw_kept if self._hsw_kept is not None else []
            if live not in kept:
                kept.append(live)
            self._hsw_kept = kept
            return
        self._hsw_forget(live)
        # Ended there - by this computer now, or by its replacement: the
        # counts held are asked again before they decide anything (another
        # device may watch the same channel - nothing is taken out of them).
        self._hsw_mark_stale(live.source)
        if not replaced:
            self._hsw_end_soon([live.sid], at_once=self._hsw_at_once)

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

    def _hsw_player_on(self, account: str) -> bool:
        """(a recording that must make way, mw_recording) Whether the player
        reads a channel through the server on *account* - the server's
        connection, counted as the server's ("home"), not the player's -
        that stopping it frees (``_hsw_frees``): never one another device
        watches too - the server keeps it - or whose word on that was wanted
        fresh and not had, nor one a recording reads."""
        cur = self._hsw_cur
        if cur is None or not self._hsw_frees(cur):
            return False
        try:
            return self._conn_account(cur.source) == account
        except Exception as e:  # noqa: BLE001 - not known: not stopped for it
            log.debug("home server: the channel's account not known: %s", e)
            return False

    def _hsw_hand_over(self, stop: Callable[[], Any]) -> Any:
        """The player stopped by *stop* to hand what it plays to a connection
        of this computer's own - a cast, multiview, a recording that needs
        the account's connection: the channel it read through the server
        ended there at once, not after the server's grace, when no other
        device watches it (the server keeps it then). What *stop* returns."""
        self._hsw_at_once = True
        try:
            got = stop()
            cur = self._hsw_cur
            if cur is not None and not self._hsw_owns_player():
                self._hsw_left(cur)         # Stop's own hook did not come
            return got
        finally:
            self._hsw_at_once = False

    def _hsw_playing_direct_here(self) -> bool:
        """What plays here is a served source's own connection that must go
        before the server opens a channel - an account without room for both
        - and no recording rides it."""
        p = getattr(self, "player", None)
        if p is None or not getattr(p, "current_url", None) or self._hsw_owns_player():
            return False
        d = self._hsw_direct
        if d is None:
            return False
        rec = getattr(self, "rec", None)
        if rec is not None and any(j.get("status") == "recording" and j.get("inplayer")
                                   for j in rec.jobs):
            return False
        plan = _Plan(d.source, "", d.key, "live", "", "", False, True)
        return self._hsw_room(plan, keep_player=True) is not True

    def _hsw_stop_first(self, plan: _Plan) -> None:
        log.info("home server: what plays here stops before the server opens the channel")
        # Music beside what plays waits beside the channel (mw_side_music).
        self._sm_held = True
        try:
            self.player.stop()
        except Exception as e:  # noqa: BLE001
            log.debug("home server: the player not stopped first: %s", e)

    def _hsw_home_uses(self, free_player: bool = False) -> list:
        """The connections the paired server holds to its sources' accounts:
        this computer's channels through it and, from its fresh counts, the
        other devices' - its idle channels too (they give way only to what
        is told to the server, never to the connection of this computer's
        own a question here is about: a recording, a multiview cell, a cast,
        a download; ``_hsw_idle_wait`` counts them out once) -, this
        computer's own direct hold left out (the player's, counted as such
        or with the player), and an external player's counted as this
        computer's own player while its process lives. With *free_player*
        (the player counted as gone) what the player holds goes with it:
        the channel it reads through the server - unless a recording reads
        it too or another device watches it as well (the server keeps that
        connection) - and its own direct hold. Counts held since this
        computer ended one of its own count it still - more, never fewer,
        until they are asked again (what reads them without asking waits
        for that quietly: ``_hsw_quiet``)."""
        self._hsw_ext_settle()
        out: list = []
        cur = self._hsw_cur
        lives = [x for x in [cur, *(self._hsw_kept or [])] if x is not None]
        gone = cur if (free_player and cur is not None and self._hsw_frees(cur)) else None
        d = self._hsw_direct
        c = self._hsw_counts
        fresh = c is not None and c.fresh()
        for count in (c.sources if fresh else ()):
            own = sum(1 for x in lives if x.source == count.source and x.opened <= c.at)
            mine = 1 if (d is not None and d.sid
                         and d.source == count.source and d.since <= c.at) else 0
            ext = self._hsw_ext_held(count.source, c.at)
            idle = count.idle if self._hsw_idle_out else 0
            n = max(0, count.in_use - idle - own - mine - ext)
            out.extend([Use("home", count.source)] * min(n, 64))
        out.extend(Use("home", x.source) for x in lives if x is not gone)
        # Every external player that plays: a connection of this computer's
        # own each (the server counts one hold for those of a source, left
        # out above).
        out.extend(Use("player", x.source) for x in self._hsw_exts_living())
        return out

    def _hsw_quiet(self, source: str | None = None) -> bool:
        """(what reads the counts without a question: a download's beat)
        Whether the counts held for *source*, a source the paired server
        serves, still count an end of this computer's own - asked before it
        - and are being asked again now: such a reader waits for them
        quietly (a running download runs on, a waiting one waits) rather
        than take the ended one as still taking the account's room. False
        when none can be asked (the server not answering of late) or none
        are held: what is at hand decides - more, never fewer."""
        try:
            paired = self._hs_paired()
            if paired is None or not paired.may("watch"):
                return False
            src = str(source or self._conn_source())
            if not src or src not in self._hs_served():
                return False
            c = self._hsw_counts
            if c is None or not c.fresh() or str(src) not in (self._hsw_stale or {}) \
                    or self._hsw_counts_known(src):
                return False
            if any(not e.is_set() for e in (self._hsw_ending or [])):
                return True     # its end still on its way: they are asked as it lands
            self._hsw_counts_now(src, wait=False, look=True)
            return self._hsw_counts_asked is not None
        except Exception as e:  # noqa: BLE001 - not known: what is at hand decides
            log.debug("home server: the counts not looked at: %s", e)
            return False

    def _hsw_idle_wait(self, j: dict) -> bool:
        """(a scheduled recording held, mw_recording's door) Whether it is
        held only by the paired server's channels nobody watches - in their
        grace after a Stop, let go within moments: a quiet wait, the counts
        asked again once IDLE_AGAIN_S old (the recorder's next looks) -
        never said for that. Past IDLE_WAIT_S it is held and said as any."""
        try:
            paired = self._hs_paired()
            if paired is None or not paired.may("watch"):
                return False
            src = str(j.get("source") or "") or self._conn_source()
            if not src or src not in self._hs_served():
                return False
            c = self._hsw_counts
            count = c.of(src) if c is not None and c.fresh() else None
            if count is None or count.idle <= 0:
                return False
            now = time.monotonic()
            since = j.setdefault("_hsw_idle_since", now)
            if not 0.0 <= now - float(since) <= IDLE_WAIT_S:
                return False
            self._hsw_idle_out = True
            try:
                room = self._rec_held_why(j) is None
            finally:
                self._hsw_idle_out = False
        except Exception as e:  # noqa: BLE001 - held as any
            log.debug("home server: the idle channels not looked at: %s", e)
            return False
        if room:
            self._hsw_counts_now(src, wait=False)   # asked again once IDLE_AGAIN_S old
        return room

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
        self._hsw_direct_check()
        d = self._hsw_direct
        self._hsw_ext_settle()                  # its process ended, or its time is past
        holders = self._hsw_ext_holders()
        if paired is None or (cur is None and d is None and not holders and not self._hsw_kept):
            if paired is not None and self._hsw_marks_matter():
                # Nothing plays: counts that still count an end of this
                # computer's own asked again (they are read without a
                # question - a download's beat), looked at again next tick.
                self._hsw_ask_marked()
                return
            if self._hsw_timer is not None:
                self._hsw_timer.stop()
            return
        sw, sl = _sw(), _sl()
        stamp = self._hsw_stamp()
        direct_sid = d.sid if d is not None else ""
        # A hold on its way to the server already (``_hsw_hold_soon``) is
        # not told a second time beside it.
        tell = d is not None and not d.telling
        if d is not None and tell and not direct_sid:
            d.telling = True
        # Each external hold renewed - one per source - and one the server
        # did not answer for told now.
        exts = [(x, x.sid) for x in holders if not x.telling]
        for x, sid in exts:
            if not sid:
                x.telling = True
        # Not while a play is being asked for: the channel it replaces is
        # that ask's (never asked for again beside it).
        live = cur if not self._hsw_asking and not self._hs_switch_pending() else None

        counts = self._hsw_counts_call(paired)

        def work() -> dict:
            out: dict = {}
            try:
                out["counts"] = counts()
            except sl.LinkError as e:
                out["down"] = e.code == sl.UNREACHABLE
                return out
            if d is not None and tell:
                try:
                    # One the server did not answer for is told now.
                    if not direct_sid or not sw.renew(paired, direct_sid):
                        if not d.file:
                            out["direct"] = sw.hold_direct(paired, d.source, d.private, "")
                except sl.LinkError:
                    pass
            told: list = []
            for x, sid in exts:
                try:
                    if not sid or not sw.renew(paired, sid):
                        told.append((x, sw.hold_direct(paired, x.source, x.private, "",
                                                       external=True)))
                except sl.LinkError:
                    pass
            out["ext"] = told
            if live is not None:
                try:
                    out["word_at"] = time.monotonic()   # its word stamped as asked (D-L6)
                    looked = sw.renew(paired, live.sid)
                    out["shared"] = getattr(looked, "shared", None)
                    if not looked:
                        out["lost"] = True
                        if live.follow == "host":
                            # The host, not this expired session, decides
                            # whether there is still a channel to open.
                            out["again_err"] = sl.LinkError(sl.CONFLICT)
                            return out
                        # Not while a play is asked for meanwhile: its own
                        # ask decides (the gate waits for this tick).
                        if not self._hsw_asking:
                            kw = {"follow": live.follow} if live.follow else {}
                            out["again"] = sw.open_session(paired, live.source, live.stream,
                                                           live.private, **kw)
                except sl.LinkError as e:
                    if out.get("lost"):
                        out["again_err"] = e
            return out

        def untell() -> None:
            for x, sid in exts:
                if not sid:
                    x.telling = False

        def done(out: dict) -> None:
            self._hsw_ticking = False
            if d is not None and tell and not direct_sid:
                d.telling = False
            untell()
            if sip.isdeleted(self):
                return
            if "counts" in out:
                self._hsw_answered()
                self._hsw_counts_in(out["counts"])
            elif out.get("down"):
                self._hsw_reach_now().note(False)
            new = out.get("direct")
            if new and self._hsw_direct is d and d is not None:
                # Told after the counts were asked: counted from now.
                d.sid, d.since = str(new), time.monotonic()
            elif new:
                self._hsw_end_soon([str(new)])
            for x, new_ext in out.get("ext") or []:
                if not new_ext:
                    continue
                if self._hsw_ext_counts(x) and self._hsw_ext_lives(x):
                    x.sid, x.since = str(new_ext), time.monotonic()
                    self._hsw_ext_cover(x)
                elif (heir := next((y for y in self._hsw_exts_living()
                                    if y.source == x.source), None)) is not None:
                    # Its player ended meanwhile: another of its source plays
                    # on, and the hold is its (D-L7).
                    heir.sid, heir.since = str(new_ext), time.monotonic()
                    self._hsw_ext_cover(heir)
                else:
                    self._hsw_end_soon([str(new_ext)])
            if live is not None and isinstance(out.get("shared"), bool):
                live.shared, live.shared_at = out["shared"], float(out["word_at"])
            again = out.get("again")
            if out.get("lost") and (self._hsw_asking or self._hs_switch_pending()):
                # A play is being asked for meanwhile: its own answer decides
                # - what was opened again ended before that ask goes on.
                self._hsw_tick_release([again.session] if again is not None else [])
                return
            self._hsw_tick_release()
            if out.get("lost"):
                self._hsw_lost(live, again, out.get("again_err"), stamp)

        def failed(_e: Any) -> None:
            self._hsw_ticking = False
            if d is not None and tell and not direct_sid:
                d.telling = False
            untell()
            if not sip.isdeleted(self):
                self._hsw_tick_release()
        self._hsw_ticking = True
        run_async(self.pool, self._hsw_after_ends(work), done, failed)

    def _hsw_tick_release(self, end_first: list[str] | None = None) -> None:
        """The tick is through: the gate's asks that waited for it go on -
        what it opened again meanwhile (*end_first*) ended there before the
        first of them asks for anything."""
        waiting, self._hsw_tick_wait = self._hsw_tick_wait or [], None
        ends = [s for s in (end_first or []) if s]
        paired = self._hs_paired()
        if ends and (not waiting or paired is None):
            self._hsw_end_soon(ends)
            ends = []
        for work, ok, no in waiting:
            if ends:
                def first(work: Callable[[], Any] = work, ends: list[str] = ends) -> Any:
                    _end_all(paired, ends)
                    return work()
                work, ends = first, []
            self._hsw_job(work, ok, no)

    def _hsw_lost(self, live: _Live, again: Any, err: Any, stamp: tuple) -> None:
        """The server let go of the channel the player reads: asked for again
        once - room, it plays on quietly; a full account stops it as Stop
        does, saying who holds it; a server that does not answer is asked
        again at the next tick."""
        if again is not None:
            relay = getattr(self, "_hs_relay", None)
            if self._hsw_cur is live and self._hsw_same(stamp) and relay is not None \
                    and relay.point(live.alias, again.session):
                # A session of its own from now: counts asked before this
                # never count it (``opened``), and those held are asked again.
                live.sid = again.session
                live.follow_retry = False
                live.opened = time.monotonic()
                live.shared = bool(getattr(again, "shared", False))
                live.shared_at = time.monotonic()
                self._hsw_mark_stale(live.source)
                log.info("home server: the channel asked for again - it plays on")
            else:
                self._hsw_end_soon([again.session])
            return
        sl = _sl()
        if err is None or getattr(err, "code", "") == sl.UNREACHABLE:
            if err is not None:
                self._hsw_sweep = True          # it may have opened it after all
            return                              # tried again at the next tick
        if self._hsw_cur is not live or not self._hsw_same(stamp):
            return
        # A zap can retire the old session just before its renewal. Give
        # the follower a turn to resolve the new channel before stopping.
        if (self._hs_follow_context and (live.follow == "host" or not live.follow_retry)
                and err.code in (sl.NO_DATA, sl.CONFLICT)):
            live.follow_retry = True
            self._hs_follow_check()
            return
        if _host_took(err):
            self._hsw_window_took(live)
            return
        holders = []
        if getattr(err, "code", "") == sl.FULL:
            holders = _sw().read_holders(getattr(err, "error", None))
        log.info("home server: the channel let go there and not opened again (%s)",
                 getattr(err, "code", ""))
        self._hsw_forget(live)
        self._hsw_cur = None
        try:
            self._rec_let_go()
            self.player.stop_btn.click()
        except Exception as e:  # noqa: BLE001
            log.debug("home server: not stopped: %s", e)
        if getattr(err, "code", "") != sl.FULL:
            self._show_toast(tr("hsw_not_played"), 8000)
            return
        kids = self._hsw_kids()

        def say(shown: dict) -> None:
            self._show_toast(tr("hsw_lost", who=self._hsw_who(holders, shown, kids)), 8000)
        if kids or not any(h.channel for h in holders):
            say({})
        else:
            self._hsw_shown(live.source, say)

    # -- Stop, a profile, the close ----------------------------------------------------------
    def _hsw_moot(self) -> None:
        """Stop was pressed: what waited on the server is moot, the channel
        read through it and the direct hold ended (an external player's
        kept to its own time; a buffer a recording reads kept until it is
        done)."""
        self._hsw_gen += 1
        self._hsw_held = None
        self._hsw_wait_hide()
        # Keep the verified source mapping for this client, profile and
        # pairing. Stop ends the session and control, not the identity of
        # the playlist. The next click may precede the idle card refresh.
        self._hs_switch_stamp = None
        self._hs_menu_play = ()
        self._hs_here_item = None
        self._hs_next_action = None
        self._hs_down = ()
        self._hs_follow_stop()
        ready, self._hsw_ready = self._hsw_ready, None
        if ready is not None:
            self._hsw_end_soon([ready[2].session])
        # A session made ready for the play under way is left to it (go()
        # lets it go should the path not reach the player): a guard may
        # press Stop on the way there and go on.
        cur = self._hsw_cur
        if cur is not None:
            self._hsw_hand_over(lambda: self._hsw_left(cur))
        d = self._hsw_direct
        if d is not None:
            self._hsw_direct = None
            self._hsw_end_direct(d)
        self._live_hook_sync()

    def _hsw_close(self) -> None:
        """The window closes: every session of this computer's on the server
        ended, best effort, on a thread of its own - never waited for."""
        self._hs_follow_stop()
        paired = self._hs_paired()
        sids = [x.sid for x in [self._hsw_cur, *(self._hsw_kept or [])] if x is not None]
        for d in (self._hsw_direct, self._hsw_ext, *(self._hsw_ext_others or [])):
            if d is not None and d.sid:
                sids.append(d.sid)
        if self._hsw_ready is not None:
            sids.append(self._hsw_ready[2].session)
        if self._hsw_pending is not None:
            sids.append(self._hsw_pending[1].session)
        self._hsw_cur, self._hsw_kept, self._hsw_direct = None, None, None
        self._hsw_ext = self._hsw_ext_wait = self._hsw_ext_others = None
        self._hsw_ready = self._hsw_pending = self._hsw_held = None
        if self._hsw_timer is not None:
            self._hsw_timer.stop()
        if paired is None or not sids:
            return
        threading.Thread(target=_end_all, args=(paired, sids), name="home-server-close",
                         daemon=True).start()

    # -- helpers ------------------------------------------------------------------------------
    def _hsw_answered(self) -> None:
        """The server answered: no longer remembered as down, a Play here
        said while it did not is asked about again next time, and an open
        whose answer did not come looked for there now (``_hsw_sweep_soon``)
        - whatever the answer was to."""
        self._hsw_reach_now().note(True)
        self._hsw_said_here = self._hsw_gone = False
        self._hsw_lost_at = None
        self._hsw_sweep_later()

    def _hsw_sweep_later(self) -> None:
        """The server answered something: an open whose answer did not come
        looked for there once the window's thread is free."""
        if self._hsw_sweep:
            QTimer.singleShot(0, self._hsw_sweep_soon)

    @staticmethod
    def _hsw_proc_ended(d: _Direct) -> bool:
        p = d.proc
        try:
            return p is not None and p.poll() is not None
        except Exception:  # noqa: BLE001 - not known: kept to its time
            return False

    def _hsw_wait_show(self, plan: _Plan, reconnect: bool, stamp: tuple | None = None) -> None:
        """The loading indicator while the server opens the channel - the
        ask *stamp*'s."""
        self._hsw_wait_title(plan.title, reconnect, stamp, plan.icon)

    def _hsw_wait_title(self, title: str, reconnect: bool, stamp: tuple | None = None,
                        icon: str = "") -> None:
        """The loading indicator under *title* while the server is asked -
        the ask *stamp*'s (``_hsw_wait_hide``) -, with the logo or poster
        at *icon* where the window holds it already, as a play shows it
        (main_window._loading_picture)."""
        p = getattr(self, "player", None)
        if p is not None:
            self._hsw_waiting = stamp
            try:
                p.show_waiting(title, reconnect, self._loading_picture(icon))
            except Exception as e:  # noqa: BLE001 - only a picture
                log.debug("home server: no loading indicator: %s", e)

    def _hsw_wait_hide(self, stamp: tuple | None = None) -> None:
        """The loading indicator gone - with *stamp*, only while it is that
        ask's (one a newer ask put up stays)."""
        if stamp is not None and self._hsw_waiting != stamp:
            return
        self._hsw_waiting = None
        p = getattr(self, "player", None)
        if p is not None and getattr(p, "_ld_waiting", False):
            try:
                p.hide_loading()
            except Exception as e:  # noqa: BLE001
                log.debug("home server: the loading indicator not hidden: %s", e)

    def _hsw_counts_now(self, source: str | None = None, wait: bool = True,
                        look: bool = False, shared: bool = False) -> bool:
        """(before a question about one more connection of this computer's
        own: a multiview cell, a cast, a recording over its own connection,
        a download, an external player) The server's counts asked again when
        *source* is one it serves and those held are older than
        COUNTS_AGAIN_S, asked before this computer last ended one of its own
        there (``_hsw_mark_stale``), or name channels nobody watches there
        and are IDLE_AGAIN_S old - on a thread of its own, one at a time,
        waited for COUNTS_NOW_S at most (*wait* False, the recorder's tick:
        not at all - what is at hand is used); an answer later than that is
        kept as it comes (``_hsw_counts_came``), for the next question. One
        that failed - no answer, or a bad one: the same rule - is not asked
        again for COUNTS_AGAIN_S. *look*: an ask nobody waits on (an end's
        mark, ``_hsw_ask_marked``) - one that did not answer is not
        remembered as the server down: a play asks it itself. *shared* (a
        cast, a multiview cell, a recording that stops what plays - the
        player's channel counted as gone with it unless another device
        watches it too): the channel the player reads through the server
        asked about with them - whether another device joined it, or left
        it, since the server last said (``_Live.shared``) - so they are
        asked even while fresh; a word SHARED_FRESH_S old taken as it is.
        Not had in time - the server not answering, an ask on its way that
        does not ask it, a slow answer - the channel is counted as kept
        (``_hsw_frees``): the person asked rather than a connection opened
        beside it. Telling the server of those connections is not done
        (only the player's plays are). An external player that ended has
        its hold ended first. True: waited for and not had in time, and
        those held are none or older than COUNTS_AGAIN_S - not known, so
        the person is asked (D-M3); a server known not to answer is not
        asked, and what is held decides as for a film. Never raises."""
        try:
            self._hsw_ext_settle()
            paired = self._hs_paired()
            if paired is None or not paired.may("watch"):
                return False
            src = str(source or self._conn_source())
            cur = self._hsw_cur
            if shared and cur is not None and src not in self._hs_served() \
                    and self._hsw_owns_player():
                # Another source of the same account (D-M1): the player's
                # channel is asked about all the same, with its source's counts.
                src = cur.source
            if not src or src not in self._hs_served():
                return False
            now = time.monotonic()
            live = None
            if shared and cur is not None and self._hsw_owns_player() \
                    and not 0.0 <= now - cur.shared_at <= SHARED_FRESH_S:
                # Needed fresh from now on - asked unless a play is being
                # asked for (its own answer replaces the channel).
                cur.shared_need = now
                w = cur.asking
                # One ask of its word at a time, and one that did not come
                # not asked again within SHARED_FRESH_S (D-L4): counted as kept.
                if not self._hsw_asking and (w is None or w.is_set()) \
                        and (w is None or not 0.0 <= now - w.at <= SHARED_FRESH_S):
                    live = cur
            c = self._hsw_counts
            # Counts asked before the player's channel opened count what was
            # there then - what gave it room among it: asked again for a
            # question that counts that channel as gone.
            before = shared and cur is not None and c is not None and c.at < cur.opened \
                and self._hsw_owns_player()
            if live is None and not before and c is not None \
                    and 0.0 <= now - c.at <= COUNTS_AGAIN_S \
                    and self._hsw_counts_known(src) and not self._hsw_idle_due(c, src, now):
                return False
            asked = beside = self._hsw_counts_asked
            if asked is not None and live is not None and getattr(asked, "live", None) is not live:
                # The counts on their way do not ask the channel: its word
                # asked beside them, never stood in for by them.
                asked = threading.Event()
                asked.live, asked.only_shared = live, True     # type: ignore[attr-defined]
                asked.at = now      # type: ignore[attr-defined]
                self._hsw_counts_ask(paired, asked)
                live.asking = asked
            elif asked is None:
                if self._hsw_reach_now().down() or now - self._hsw_counts_tried < COUNTS_AGAIN_S:
                    return False        # one that did not answer in time: not asked again yet
                self._hsw_counts_tried = now
                asked = self._hsw_counts_asked = threading.Event()
                asked.look = look   # type: ignore[attr-defined]
                asked.live = live   # type: ignore[attr-defined]
                asked.at = now      # type: ignore[attr-defined]
                try:
                    self._hsw_counts_ask(paired, asked)
                except Exception:
                    self._hsw_counts_asked = None   # never left on its way for good
                    raise
                if live is not None:
                    live.asking = asked
        except Exception as e:  # noqa: BLE001 - asked without them
            log.debug("home server: its counts not asked: %s", e)
            return False
        if not wait:
            return False
        until = time.monotonic() + COUNTS_NOW_S
        each = [asked] + ([beside] if beside is not None and beside is not asked else [])
        came = all(e.wait(max(0.0, until - time.monotonic())) for e in each)
        if not came:
            log.info("home server: its counts did not come in time - asked as not known")
        # In time, an answer is on its way to the window's thread already:
        # handled there now, before the question.
        for e in each:
            got = getattr(e, "got", None) if e.is_set() else None
            if got is not None:
                self._hsw_counts_came(got, e)
        c = self._hsw_counts
        return not came and (c is None or not 0.0 <= time.monotonic() - c.at <= COUNTS_AGAIN_S)

    def _hsw_frees(self, cur: _Live) -> bool:
        """Whether the player letting go of *cur* frees its connection there:
        no recording reads it, and nobody else watches it on the server's
        word - given since a question last needed it fresh (fails closed:
        not had, the channel is kept)."""
        return (not cur.shared and cur.shared_at >= cur.shared_need
                and self._hsw_owns_player() and not self._hsw_read_by_recording(cur))

    def _hsw_shared_now(self, source: str | None = None) -> bool:
        """(a recording about to stop what plays for it, mw_recording) Whether
        the server's word on another device watching the player's channel
        too is fresh - asked when not, its answer looking at the recorder
        again (``_hsw_counts_came``). True when the player reads no channel
        through the server."""
        cur = self._hsw_cur
        if cur is None or not self._hsw_owns_player():
            return True
        if not 0.0 <= time.monotonic() - cur.shared_at <= SHARED_FRESH_S:
            self._hsw_counts_now(source, wait=False, shared=True)
        if 0.0 <= time.monotonic() - cur.shared_at <= SHARED_FRESH_S \
                and cur.shared_at >= cur.shared_need:
            return True
        self._hsw_counts_held_rec = True
        return False

    def _hsw_counts_pending(self, source: str | None = None) -> bool:
        """(a scheduled recording due, RecordingManager.may_open) Whether the
        paired server's counts are on their way for *source*, a source it
        serves - the recording then waits for them quietly, never opening
        its connection on what was at hand: the answer ticks the recorder
        again (``_hsw_counts_came``). One already back is taken now. False
        when none is asked - the server known not to answer: what is at
        hand decides."""
        try:
            paired = self._hs_paired()
            if paired is None or not paired.may("watch"):
                return False
            src = str(source or self._conn_source())
            if not src or src not in self._hs_served():
                return False
            asked = self._hsw_counts_asked
            if asked is None:
                return False
            if asked.is_set():
                got = getattr(asked, "got", None)
                if got is not None:
                    self._hsw_counts_came(got, asked)
                return False
        except Exception as e:  # noqa: BLE001 - not known: what is at hand decides
            log.debug("home server: its counts not looked at: %s", e)
            return False
        self._hsw_counts_held_rec = True
        return True

    def _hsw_counts_ask(self, paired: Any, asked: threading.Event) -> None:
        """The counts asked on a thread of its own; the answer handed to the
        window's thread (``_hsw_counts_came``) whenever it comes."""
        sl, sw = _sl(), _sw()
        from ..core.workers import on_gui_thread
        counts = self._hsw_after_ends(self._hsw_counts_call(paired))
        live = getattr(asked, "live", None)
        sid = live.sid if live is not None else ""
        only = getattr(asked, "only_shared", False)

        def ask() -> None:
            got: dict = {}
            if not only:
                try:
                    got["counts"] = counts()
                except sl.LinkError as e:
                    got["down"] = e.code == sl.UNREACHABLE
                except Exception as e:  # noqa: BLE001
                    got["error"] = type(e).__name__
            if sid and (only or "counts" in got):
                # Whether another device watches the player's channel too.
                try:
                    got["word_at"] = time.monotonic()   # its word stamped as asked (D-L6)
                    looked = sw.renew(paired, sid)
                    if looked:
                        got["shared"] = bool(getattr(looked, "shared", False))
                except Exception as e:  # noqa: BLE001 - the tick looks again
                    log.debug("home server: the channel not looked at: %s", type(e).__name__)
            asked.got = got     # type: ignore[attr-defined]
            asked.set()
            on_gui_thread(self._hsw_counts_came, got, asked)
        threading.Thread(target=ask, name="home-server-counts", daemon=True).start()

    def _hsw_counts_came(self, got: dict, asked: threading.Event) -> None:
        """(the window's thread) The counts asked by ``_hsw_counts_now``:
        kept unless newer ones came meanwhile, a server that did not answer
        remembered - once, whichever way it came first."""
        if getattr(asked, "used", False) or sip.isdeleted(self):
            return
        asked.used = True       # type: ignore[attr-defined]
        if self._hsw_counts_asked is asked:
            self._hsw_counts_asked = None
        live = getattr(asked, "live", None)
        if live is not None and live is self._hsw_cur and isinstance(got.get("shared"), bool):
            live.shared, live.shared_at = got["shared"], float(got["word_at"])
        c = got.get("counts")
        if c is not None:
            self._hsw_counts_tried = -1e9
            self._hsw_answered()
            self._hsw_counts_in(c)
            if self._hsw_stale:
                self._hsw_marked_later()    # an end made while they were on their way
        elif got.get("down") and not getattr(asked, "look", False):
            self._hsw_reach_now().note(False)
        if self._hsw_counts_held_rec:
            # A due recording waited for them: the recorder looks again now.
            self._hsw_counts_held_rec = False
            rec = getattr(self, "rec", None)
            if rec is not None:
                QTimer.singleShot(0, rec.tick)

    def _hsw_gate_job(self, work: Callable[[], Any], done: Callable[[Any], None],
                      failed: Callable[[Any], None]) -> None:
        """A gate's ask (``_hsw_job``), counted while on its way: the tick
        leaves the channel it may replace to it."""
        self._hsw_asking += 1

        def ok(got: Any) -> None:
            self._hsw_asking = max(0, self._hsw_asking - 1)
            done(got)

        def no(err: Any) -> None:
            self._hsw_asking = max(0, self._hsw_asking - 1)
            failed(err)
        work = self._hsw_after_ends(work)
        if self._hsw_ticking:
            # A tick on its way may ask for the channel this play replaces
            # again: this ask waits for it (``_hsw_tick_release``).
            self._hsw_tick_wait = [*(self._hsw_tick_wait or []), (work, ok, no)]
            return
        self._hsw_job(work, ok, no)

    def _hsw_end_soon(self, sids: list[str], at_once: bool = False) -> None:
        """This computer's own sessions or holds *sids* ended there, off the
        window's thread - what asks the server next waits for these ends
        first (``_hsw_after_ends``). *at_once*: their channels let go there
        now, nobody else watching them (``_hsw_hand_over``)."""
        sids = [s for s in sids if s]
        paired = self._hs_paired()
        if paired is None or not sids:
            return
        gone = threading.Event()
        self._hsw_ending = [e for e in (self._hsw_ending or []) if not e.is_set()] + [gone]

        def work() -> None:
            try:
                if at_once:
                    _end_all(paired, sids, at_once=True)
                else:
                    _end_all(paired, sids)
            finally:
                gone.set()

        def landed(_r: Any = None) -> None:
            gone.set()
            # Counts that count what it ended asked again now - what reads
            # them without a question (a download's beat, the recorder's
            # door) never takes the ended one as taking room for long.
            self._hsw_marked_later()
        self._hsw_job(work, landed, landed)

    def _hsw_end_direct(self, d: _Direct) -> None:
        """This computer's direct hold *d* ended there (once told)."""
        if d.sid:
            self._hsw_mark_stale(d.source)
            self._hsw_end_soon([d.sid])

    # -- the counts held: never arithmetic on them ----------------------------------------
    def _hsw_mark_stale(self, source: str) -> None:
        """This computer ended a session or a hold of its own on *source*
        (or a device's channel stopped for it): the counts held are not
        taken as they are for *source* until counts asked after this come -
        the next gate ask or recorder look asks them, waiting for that end
        on its way (``_hsw_after_ends``). Nothing is taken out of them here:
        another device may watch the same channel, and the server keeps its
        one connection to it. Meanwhile they count the ended one still -
        more, never fewer."""
        if source:
            self._hsw_stale = {**(self._hsw_stale or {}), str(source): time.monotonic()}
            self._hsw_marked_later()

    def _hsw_marked_later(self) -> None:
        """``_hsw_ask_marked`` once the window's thread is free - one for
        however many marks and ends come together."""
        if not self._hsw_marked_soon:
            self._hsw_marked_soon = True
            QTimer.singleShot(0, self._hsw_ask_marked)

    def _hsw_ask_marked(self) -> None:
        """The counts asked once, off the window's thread, for a source the
        paired server serves whose counts held were asked before this
        computer last ended one of its own there - none while an end is
        still on its way (it asks as it lands), at most one ask at a time
        and none again soon after one that failed (``_hsw_counts_now``)."""
        self._hsw_marked_soon = False
        if sip.isdeleted(self) or not self._hsw_stale:
            return
        if any(not e.is_set() for e in (self._hsw_ending or [])):
            return
        try:
            served = self._hs_served()
            src = next((s for s in self._hsw_stale
                        if s in served and not self._hsw_counts_known(s)), None)
        except Exception as e:  # noqa: BLE001 - asked at the next look
            log.debug("home server: the marked sources not read: %s", e)
            return
        if src is not None:
            self._hsw_counts_now(src, wait=False, look=True)

    def _hsw_marks_matter(self) -> bool:
        """Counts held are fresh and count an end of this computer's own for
        a source the server serves: worth asking again while nothing plays
        (once they are no longer fresh nothing reads them)."""
        c = self._hsw_counts
        if c is None or not c.fresh() or not self._hsw_stale:
            return False
        try:
            served = self._hs_served()
        except Exception:  # noqa: BLE001 - not known: nothing asked
            return False
        return any(s in served and not self._hsw_counts_known(s) for s in self._hsw_stale)

    def _hsw_counts_known(self, source: str) -> bool:
        """The counts held may decide for *source*: fresh (COUNTS_FRESH_S)
        and asked after this computer last ended one of its own there - with
        every end of its own on its way then landed (``ends_open``)."""
        c = self._hsw_counts
        if c is None or not c.fresh():
            return False
        mark = (self._hsw_stale or {}).get(str(source))
        return mark is None or (c.at >= mark and not getattr(c, "ends_open", False))

    def _hsw_counts_in(self, c: Any) -> None:
        """Counts the server gave kept - unless newer ones are held - and
        the marks of the ends they were asked after forgotten: none while an
        end of this computer's own was still on its way as they were asked
        (``ends_open``) - they may count what it ended. Once the server
        answers again after an open that did not answer, that open's session
        is looked for there (``_hsw_sweep_soon``)."""
        held = self._hsw_counts
        if held is not None and getattr(held, "at", 0.0) > c.at:
            return
        self._hsw_counts = c
        if self._hsw_stale and not getattr(c, "ends_open", False):
            self._hsw_stale = {k: v for k, v in self._hsw_stale.items() if v > c.at} or None
        self._hsw_sweep_later()

    def _hsw_counts_call(self, paired: Any) -> Callable[[], Any]:
        """The server's counts, to be asked off the window's thread, stamped
        no later than now - the moment the ask is made here - so they are
        never taken to know of an end this computer made after it, nor of a
        session or hold told after it; marked ``ends_open`` when an end of
        this computer's own on its way now is still on its way as they are
        asked (one slower than ENDS_WAIT_S)."""
        sw, asked = _sw(), time.monotonic()
        ending = [e for e in (self._hsw_ending or []) if not e.is_set()]

        def call() -> Any:
            still = any(not e.is_set() for e in ending)
            c = sw.counts(paired)
            if c.at > asked:
                c = dataclasses.replace(c, at=asked)
            if still:
                c = dataclasses.replace(c, ends_open=True)
            return c
        return call

    def _hsw_known_sids(self) -> set[str]:
        """This computer's sessions on channels there that it knows of."""
        sids = {x.sid for x in [self._hsw_cur, *(self._hsw_kept or [])] if x is not None}
        if self._hsw_direct and self._hsw_direct.file:
            sids.add(self._hsw_direct.sid)
        if self._hsw_ready is not None:
            sids.add(self._hsw_ready[2].session)
        if self._hsw_pending is not None:
            sids.add(self._hsw_pending[1].session)
        return sids

    def _hsw_sweep_soon(self) -> None:
        """An open whose answer did not come may have opened its session
        there after all, holding the account's connection: once the server
        answers again, this device's sessions on channels there that this
        computer does not know of are ended - never while an open or a tick
        is on its way (one of theirs may be about to be known): looked at
        again with the next counts then."""
        if sip.isdeleted(self) or not self._hsw_sweep:
            return
        paired = self._hs_paired()
        if paired is None:
            self._hsw_sweep = False
            return
        if self._hsw_asking or self._hsw_ticking:
            return
        self._hsw_sweep = False
        sw, gen = _sw(), self._hsw_gen

        def done(sids: Any) -> None:
            if self._hsw_asking or self._hsw_ticking or self._hsw_gen != gen:
                self._hsw_sweep = True          # an open meanwhile: next time
                return
            known = self._hsw_known_sids()
            stray = [(s, src) for s, src in sids if s not in known]
            if stray:
                log.info("home server: %d session(s) an unanswered open left there - ended",
                         len(stray))
                for _s, src in stray:
                    self._hsw_mark_stale(src)   # the counts held count it still
                self._hsw_end_soon([s for s, _src in stray])

        def failed(_err: Any) -> None:
            self._hsw_sweep = True
        self._hsw_job(lambda: sw.own_sessions(paired), done, failed)

    @staticmethod
    def _hsw_idle_due(c: Any, source: str, now: float) -> bool:
        """Counts *c* name channels of *source* nobody watches there and are
        IDLE_AGAIN_S old: asked again - those channels are let go by then."""
        count = c.of(source)
        return bool(count is not None and count.idle > 0 and now - c.at >= IDLE_AGAIN_S)

    def _hsw_after_ends(self, work: Callable[[], Any]) -> Callable[[], Any]:
        """*work* that waits first, off the window's thread, for this
        computer's ends on their way now - ENDS_WAIT_S at most - so the
        server answers it with them done."""
        pending = [e for e in (self._hsw_ending or []) if not e.is_set()]
        if not pending:
            return work

        def first() -> Any:
            until = time.monotonic() + ENDS_WAIT_S
            for e in pending:
                e.wait(max(0.0, until - time.monotonic()))
            return work()
        return first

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
