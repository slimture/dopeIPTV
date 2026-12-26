"""The player's side of the application-kept rewind buffer (DvrSession).

With Settings -> Playback -> "Rewind with dopeIPTV's own buffer" on, a live
channel in the TS format is no longer opened by mpv: a DvrSession reads it
from the provider into its store, and mpv plays the session's local server.
current_url stays the provider's address, so history, recording and the
app's reconnect see the channel as before.

The DVR row works in the session's time - wall-clock seconds since it began
- instead of mpv's: the position is where the opened segment began plus
mpv's position in it. A seek within what mpv holds is mpv's own; anything
further opens the local stream at another segment, which is quick, and never
touches the provider. An end of file (a reconnect gap in the store) moves on
to what follows; a stall is answered from the store. Only when the session's
own provider connection gives up does the app's reconnect take over.

Mixed into EmbeddedPlayer; it reads the player's attributes.
"""
from __future__ import annotations

import threading
import time
from pathlib import Path
from urllib.parse import urlparse

from PyQt6.QtCore import QTimer

from typing import TYPE_CHECKING, Any

from ..core.local_buffer import BufferWindow, buffer_window, own_buffer
from ..core.log import log
from ..core.privacy import url_for_log
from ..i18n import tr

if TYPE_CHECKING:
    from collections.abc import Callable

    from ..core.dvr_pool import DvrPool
    from ..core.dvr_record import BufferRecorder
    from ..core.dvr_session import DvrSession
    from ..core.dvr_store import Kept, Segment

#: Space choices for the buffer, in GB (Settings -> Playback).
DVR_SPACE_GB = ("1", "2", "5", "10", "20")
_swept = False


def is_tuner(url: Any) -> bool:
    """A DVB tuner's channel (core/dvb_tuner.py) - its module loaded the
    first time the player asks, never at the window's start."""
    from ..core.dvb_tuner import is_tuner as tuner
    return tuner(url)


def dvr_base() -> Path:
    """Where sessions keep their segments; abandoned ones swept once."""
    global _swept
    from ..core.app_folders import cache
    loc = cache()
    base = Path(loc or Path.home() / ".cache" / "dopeiptv") / "dvr"
    if not _swept:
        _swept = True
        from ..core.dvr_store import memory_base, sweep_abandoned

        def sweep() -> None:
            sweep_abandoned(base)
            memory = memory_base()
            if memory is not None and memory.is_dir():
                sweep_abandoned(memory)
        threading.Thread(target=sweep, name="dvr-sweep", daemon=True).start()
    return base


def dvr_memory() -> Path | None:
    """Where a channel watched privately from its start keeps its buffer
    in memory (core/dvr_store.memory_base), or None."""
    from ..core.dvr_store import memory_base
    try:
        return memory_base()
    except Exception as e:      # never in the way of playback
        log.debug("DVR: no buffer in memory: %s", e)
        return None


class LiveHookRefused(RuntimeError):
    """The live hook's one way to the channel could not be played here (the
    home server's session, ui/mw_home_watch.py): nothing else is opened in
    its place - never the provider's address, which would be a connection
    of its own beside the server's. Its words are said on the video."""


class TunerRefused(LiveHookRefused):
    """A DVB tuner's channel (core/dvb_tuner.py) that could not be tuned:
    only the rewind buffer reads it, so nothing else is tried. *words* say
    why on the video."""

    def __init__(self, words: str) -> None:
        super().__init__("a DVB tuner's channel not tuned")
        self.words = words


class DvrPlayerMixin:
    _dvr: "DvrSession | None" = None
    _dvr_pool: "DvrPool | None" = None
    _dvr_hls_hint = False
    _buffer_rec: "BufferRecorder | None" = None
    _dvr_origin = 0.0
    _dvr_open_wall: float | None = None
    _dvr_open_seq: int | None = None
    _dvr_reopened = 0.0
    # An end of file with no run after it found: since when, and after how
    # long the player goes on at live instead of waiting on.
    _dvr_eof_since: float | None = None
    EOF_LIVE_AFTER = 5.0
    # Its session's connection gave up under it: nothing more of it played
    # by itself until the next play() - the app's own reconnect, or the
    # person - whatever opens that session again meanwhile.
    _dvr_gave_up = False
    #: Server mode (ui/mw_server.py) while it runs: asked before a stream
    #: opens, with (url, a live channel's buffer key or None) - the session
    #: the server streams that channel from, to play without a connection of
    #: its own, or None (the server let go of what the player needs first).
    #: Watching through the home server (ui/mw_home_watch.py), for the one
    #: play it made ready: an address of the app's own that is the one way
    #: to the channel (a str: its buffer, adopted already, or the relay), or
    #: LiveHookRefused - never the provider's address instead.
    #: None while neither is on: playback is as it always was.
    live_hook: "Callable[[str, str | None], DvrSession | None] | None" = None
    #: The window's answer to which source (id) the stream about to open is
    #: from (ui/mw_connections): put on its session, so a buffer a recording
    #: or a cast keeps after the player moved on is counted on its own
    #: account. None: not known, as before.
    source_of: "Callable[[], str] | None" = None
    #: How long server mode keeps of a channel (dvr_pool_for_server): the
    #: shared pool is never set to keep less, whatever the rewind setting.
    _dvr_server_keep = 0.0

    #: Where the next channel starts (wall clock), instead of at live: one
    #: taken over from the app's player, or handed back to it (dvr_go_on).
    _dvr_from: tuple[str, float] | None = None

    def dvr_go_on(self, key: str, wall: float | None) -> None:
        """Arm where in its rewind buffer channel *key* starts next: wall-clock
        time *wall*, None for live. One-shot; without that history there it
        starts at live."""
        self._dvr_from = (key, wall) if wall is not None else None

    def _dvr_own_pool(self) -> "DvrPool":
        if self._dvr_pool is None:
            self._dvr_pool = self._dvr_new_pool(
                self._live_rewind_minutes() * 60)       # type: ignore[attr-defined]
        return self._dvr_pool

    def dvr_read_by(self, reader: "Callable[[str, Any], Any] | None") -> None:
        """Channels read by *reader*'s connections (DvrPool's factory); None: as usual."""
        self._dvr_own_pool().reads_by(reader)

    def dvr_bring(self, url: str, key: str, kept: "Kept", private: bool) -> bool:
        """The history of channel *key* that another process of the app handed
        over, in this player's buffer: the next play() of it goes on in it."""
        return self._dvr_own_pool().bring(url, key, self._dvr_source(), kept, private) is not None

    def dvr_place(self) -> float | None:
        """The wall-clock time of the picture, None while it follows live
        (or without the app's own buffer)."""
        if self._dvr is None or getattr(self, "_local_at_live", False):
            return None
        return self._dvr_wall_now()

    def dvr_hand_out(self, pid: int) -> "tuple[DvrSession, Kept] | None":
        """The channel left as another is tuned to - its provider's connection
        closed, unless something else reads it - and its history in a folder
        of process *pid*'s: (the session, what it was given). None without the
        app's own buffer, or where nothing of it could be given. The session
        is the pool's still, to go on in should *pid* not manage."""
        session = self._dvr
        if session is None:
            return None
        self._end_dvr()
        from ..core.dvr_store import session_dir
        try:
            kept = session.store.hand_out(
                session_dir(session.store.root.parent, session.token, pid), session.origin)
        except OSError as e:
            log.warning("DVR: the history not handed over (%s)", type(e).__name__)
            return None
        return session, kept

    def _dvr_source(self) -> str:
        ask = self.source_of
        try:
            return str(ask() or "") if ask is not None else ""
        except Exception as e:      # never in the way of playback
            log.debug("DVR: the stream's source not known: %s", e)
            return ""

    # -- settings --------------------------------------------------------------

    def _dvr_wanted(self, url: str) -> bool:
        if is_tuner(url):
            return True     # a DVB tuner's channel: only the buffer reads it
        if not own_buffer(self._settings):
            return False
        parts = urlparse(url or "")
        if parts.scheme not in ("http", "https"):
            return False
        if parts.path.lower().endswith(".m3u8"):
            # An HLS playlist the buffer cannot read - but for an encrypted
            # one the app's own ffmpeg decrypts into it (core/decrypt_here).
            from ..core import decrypt_here
            return decrypt_here.ready(url)
        return True

    def buffer_expected(self, url: str) -> bool:
        """Whether play() of live channel *url* reads it through a rewind
        buffer of the app's own - one server mode's devices may join - as
        play() decides it (``_play_arm``, ``_play_source``): rewind on, an
        address the buffer reads, not a stream it skips (DASH, an encrypted
        one it does not decrypt)."""
        try:
            from ..core import stream_extras
            minutes = self._live_rewind_minutes()       # type: ignore[attr-defined]
            return ((minutes > 0 or self.server_shares(url) or is_tuner(url))
                    and not stream_extras.skips_buffer(url) and self._dvr_wanted(url))
        except Exception as e:
            log.debug("DVR: whether a buffer is opened not known: %s", e)
            return False

    def server_shares(self, url: str) -> bool:
        """Server mode runs on this player's pool (dvr_pool_for_server, marked
        shared while it runs): live channel *url* is read through a buffer of
        the pool even with rewind off - with only the server's own minutes of
        it and no rewind row -, so a device asking for the channel the
        window plays joins its one connection instead of needing a second
        (play()'s _play_source). False while server mode is off: playback
        as it always was."""
        pool = self._dvr_pool
        if pool is None or not getattr(pool, "shared", False):
            return False
        try:
            from ..core import stream_extras
            return not stream_extras.skips_buffer(url) and self._dvr_wanted(url)
        except Exception as e:      # never in the way of playback
            log.debug("DVR: whether the server shares the channel not known: %s", e)
            return False

    def _dvr_keep(self, minutes: int) -> float:
        """What the pool keeps of a channel: the rewind setting's minutes, and
        never less than server mode keeps while the pool is shared."""
        keep = float(minutes) * 60.0
        pool = self._dvr_pool
        if pool is not None and getattr(pool, "shared", False):
            keep = max(keep, float(self._dvr_server_keep))
        return keep

    def _dvr_space_bytes(self) -> int:
        try:
            gb = int(self._settings.value("live_rewind_space_gb", "2"))
        except (TypeError, ValueError, AttributeError):
            gb = 2
        return max(1, gb) << 30

    # -- start and end ---------------------------------------------------------

    def _dvr_start(self, url: str, key: str | None = None) -> str | None:
        """Start (or resume) the session for *url*; the address mpv should
        play, or None to play the provider's as before."""
        armed, self._dvr_from = self._dvr_from, None
        wall = armed[1] if armed and armed[0] == key else None
        if not self._dvr_wanted(url):
            if (self._dvr_pool is not None and not self._settings_dvr_on()
                    and not self._dvr_pool.shared
                    and not any(s.recording for s in self._dvr_pool.sessions)):
                # Turned off: the history of the channels left goes too.
                self._dvr_pool.close_all()
                self._dvr_pool = None
            return None
        minutes = self._live_rewind_minutes()
        if is_tuner(url):
            # Rewind off: a minute of it all the same, with no rewind row.
            minutes = max(minutes, 1)
        try:
            if self._dvr_pool is None:
                self._dvr_pool = self._dvr_new_pool(minutes * 60)
            self._dvr_pool.configure(self._dvr_keep(minutes), self._dvr_space_bytes())
            settings = getattr(self, "_settings", None)
            reconnect = (is_tuner(url) or settings is None
                         or settings.value("auto_reconnect_live", "true") == "true")
            session = self._dvr_pool.open(url, key, source=self._dvr_source(),
                                          private=self._dvr_playing_private(),
                                          reconnects=reconnect)
        except Exception as e:
            from ..core.dvr_ingest import NotAStream
            from ..core.dvr_pool import NoPrivateBuffer
            if isinstance(e, NotAStream):
                # Its provider sent a page or a message, not a stream: mpv
                # opens the address itself and says what it found.
                self._dvr_hls_hint = e.hls
                log.info("DVR: %s, not a stream - %s", e,
                         "opening as HLS" if e.hls else "playing as before")
            elif isinstance(e, NoPrivateBuffer):
                # Watched privately with no memory out of a disk's reach:
                # no buffer of the app's - never one on the disk.
                log.info("DVR: private viewing - no rewind buffer of the app's (%s)", e)
            else:
                log.warning("DVR: own buffer unavailable (%s) - playing as "
                            "before", e)
            return None
        self._dvr = session
        self._dvr_private(session)
        self._dvr_origin = session.origin
        self._dvr_open_wall = None
        self._dvr_open_seq = None
        self._dvr_reopened = 0.0
        self._dvr_eof_since = None      # the channel before's wait is not this one's
        self._dvr_gave_up = False
        log.info("DVR: own buffer for %s (%d min, %d GB)", url_for_log(url),
                 minutes, self._dvr_space_bytes() >> 30)
        seg = session.segment_at(wall) if wall is not None else None
        if seg is not None:
            log.info("DVR: on from segment %d, %.0f s back", seg.seq, time.time() - seg.t0)
            self._dvr_open_wall, self._dvr_open_seq = seg.t0, seg.seq
            # Rewound once play() has made the row ready for it (it says live).
            QTimer.singleShot(0, self._dvr_not_live)
            return self._dvr_named(session, session.url_for(seg))
        return self._dvr_named(session, session.live_url())

    def _dvr_not_live(self) -> None:
        if self._dvr is not None:
            self._dvr_live = False

    def _dvr_named(self, session: "DvrSession", url: str) -> str:
        """*url*, the session's own, with the player told which channel it is."""
        tell = getattr(getattr(getattr(self, "video", None), "mpv", None), "plays_channel", None)
        if callable(tell):
            tell(url.rpartition("/")[0] + "/", session.key, lambda: session.trouble,
                 lambda: session.state in ("failed", "stopped"))
        return url

    def _dvr_adopt(self, session: "DvrSession") -> str | None:
        """Play *session*, which server mode streams already: its local
        server, no second provider connection. The address mpv plays, or
        None to play as before."""
        pool = self._dvr_pool
        if pool is None or session.closed:
            return None
        try:
            pool.adopt(session)
            url = session.live_url()
            if not getattr(session, "source", ""):
                session.source = self._dvr_source()
        except Exception as e:
            log.warning("DVR: the server's channel not shared (%s) - playing as before", e)
            return None
        self._dvr = session
        self._dvr_private(session)
        self._dvr_origin = session.origin
        self._dvr_open_wall = None
        self._dvr_open_seq = None
        self._dvr_reopened = 0.0
        self._dvr_eof_since = None      # the channel before's wait is not this one's
        self._dvr_gave_up = False
        log.info("DVR: the server's connection for this channel, shared")
        return self._dvr_named(session, url)

    # -- private viewing ---------------------------------------------------------

    @staticmethod
    def _dvr_playing_private() -> bool:
        from ..core import privacy
        try:
            return bool(privacy.playing_private())
        except Exception as e:
            log.debug("DVR: private viewing not known: %s", e)
            return False

    @staticmethod
    def _dvr_private(session: "DvrSession") -> None:
        """A channel watched privately (core/privacy.py: asked of the
        playback, which play() was told of before it got here): its
        history goes when it is left, and never outlives the app."""
        from ..core import privacy
        try:
            if privacy.playing_private():
                session.mark_private()
        except Exception as e:
            log.debug("DVR: not marked private: %s", e)

    def dvr_mark_private(self) -> None:
        """Private viewing was turned on while a channel plays."""
        if self._dvr is not None:
            self._dvr.mark_private()

    def private_reopen_needed(self) -> bool:
        """Private viewing was turned on while a stream plays whose rewind
        buffer is on the disk (core/dvr_pool.on_disk_private): it must be
        opened again, so what follows is kept in memory or not at all. The
        player's own rewind is always in its memory."""
        pool = self._dvr_pool
        return self._dvr is not None and pool is not None and pool.on_disk_private()

    def dvr_forget_private(self) -> None:
        """Private viewing ended: the buffers of the channels left in it go."""
        if self._dvr_pool is not None:
            self._dvr_pool.forget_private()

    def dvr_pool_for_server(self, keep_seconds: float) -> "DvrPool":
        """The pool server mode reads its channels from: the player's own
        (made now, with the rewind buffer's space, when it has none), so a
        channel both watch has one connection."""
        # Watching through a home server asks with 0: never less than server
        # mode asked for.
        self._dvr_server_keep = max(self._dvr_server_keep, float(keep_seconds))
        if self._dvr_pool is None:
            minutes = self._live_rewind_minutes()
            self._dvr_pool = self._dvr_new_pool(max(keep_seconds, minutes * 60))
        return self._dvr_pool

    def _dvr_new_pool(self, keep_seconds: float) -> "DvrPool":
        from ..core.dvr_pool import DvrPool     # only when it is used
        pool = DvrPool(dvr_base(), keep_seconds, self._dvr_space_bytes(), memory=dvr_memory())
        # From the recording's or the cast's thread: a signal crosses to
        # the window's thread by itself.
        signal = getattr(self, "private_on_disk", None)
        if signal is not None:
            pool.on_private_disk = lambda _s: signal.emit()
        return pool

    def _end_dvr(self, *, stopped: bool = False) -> None:
        """Leave the session - its provider connection closes at once,
        before another channel may need the account's only one, unless a
        recording reads it. Keep history across zaps, not an explicit Stop."""
        session, self._dvr = self._dvr, None
        self._dvr_open_wall = None
        self._dvr_open_seq = None
        if session is None:
            return
        if self._dvr_pool is not None:
            self._dvr_pool.release(session, stopped=stopped)
        else:
            session.close()

    def _settings_dvr_on(self) -> bool:
        return own_buffer(self._settings)

    def dvr_shutdown(self) -> None:
        """The app ends: every buffer goes, recordings write what they hold
        first."""
        pool, self._dvr_pool = self._dvr_pool, None
        self._dvr = None
        if pool is not None:
            pool.close_all(wait=3.0)

    # -- recording from the buffer -----------------------------------------------

    def _dvr_record(self, path: str) -> bool:
        """Record what is on screen on, from the buffer: True when it does.
        It needs no connection of its own and goes on through a pause."""
        session = self._dvr
        if session is None:
            return False
        try:
            self._buffer_rec = session.record(path, self._dvr_wall_now())
        except Exception as e:
            log.warning("DVR: recording from the buffer failed (%s)", e)
            self._buffer_rec = None
            return False
        return True

    def take_buffer_recorder(self) -> "BufferRecorder | None":
        """The recording just started from the buffer, for its job to own."""
        rec, self._buffer_rec = self._buffer_rec, None
        return rec

    def _stop_buffer_record(self) -> None:
        rec, self._buffer_rec = self._buffer_rec, None
        if rec is not None:
            rec.stop()

    # -- time ------------------------------------------------------------------

    def _dvr_resolve_open(self) -> float | None:
        if self._dvr_open_wall is None and self._dvr is not None:
            server = self._dvr.server
            if server is None:
                return None
            self._dvr_open_wall = server.last_opened_t0
            # A live start: the server picked the segment, and the run it is
            # in is what an end of file goes on from. Without it the run was
            # found from a time - where it was opened plus mpv's position -
            # which a provider's bursts carry past the next run's start: no
            # run came after that one, and the picture stood still for good.
            if self._dvr_open_seq is None:
                self._dvr_open_seq = getattr(server, "last_opened", None)
        return self._dvr_open_wall

    def _dvr_pos(self, pos: float | None) -> float | None:
        """mpv's position in the session's time."""
        opened = self._dvr_resolve_open()
        if opened is None or pos is None:
            return None
        return opened - self._dvr_origin + float(pos)

    def _local_position(self) -> float:
        if self._dvr is None:
            return self.playback_position()
        return self._dvr_pos(self.playback_position()) or 0.0

    def _dvr_gaps(self, start: float, span: float) -> list[float]:
        """Where a run begins after a gap, as fractions of the row - the
        channel left and come back to, or a reconnect."""
        session = self._dvr
        if session is None or span <= 0:
            return []
        out = []
        for _run, t0, _t1 in session.runs()[1:]:
            f = (t0 - self._dvr_origin - start) / span
            if 0.0 < f < 1.0:
                out.append(round(f, 3))
        return out

    def _dvr_hover(self, start: float, span: float, frac: float) -> str | None:
        """The clock time under the pointer on the DVR row - and whether
        anything was kept there."""
        session = self._dvr
        if session is None or span <= 0:
            return None
        t = self._dvr_origin + start + frac * span
        label = time.strftime("%H:%M:%S", time.localtime(t))
        if not any(t0 - 1.0 <= t <= t1 + 1.0 for _r, t0, t1 in session.runs()):
            label += " · " + tr("dvr_gap")
        return label

    def _dvr_window(self) -> BufferWindow | None:
        span = self._dvr.span() if self._dvr is not None else None
        if span is None or self._dvr_resolve_open() is None:
            return None
        return BufferWindow(span[0] - self._dvr_origin,
                            span[1] - self._dvr_origin)

    # -- moving about ----------------------------------------------------------

    def _dvr_recording_in_player(self) -> bool:
        try:
            return bool(self.video.mpv["stream-record"])
        except Exception:
            return False

    def _dvr_seek(self, target: float, window: BufferWindow) -> None:
        """Go to *target* (session time): in what mpv holds, else from the
        store."""
        session, m = self._dvr, self.video.mpv
        if session is None or m is None:
            return
        wall = self._dvr_origin + window.clamp(target)
        opened = self._dvr_resolve_open()
        if opened is not None:
            local = wall - opened
            try:
                held = buffer_window(m.demuxer_cache_state, m.playback_time)
            except Exception:
                held = None
            if held is not None and held.start + 0.3 <= local <= held.end - 0.3:
                try:
                    m.command("seek", local, "absolute+exact")
                except Exception as e:
                    log.debug("DVR seek failed: %s", e)
                return
        if self._dvr_recording_in_player():
            return      # a recording made in the player keeps its stream
        seg = session.segment_at(wall)
        if seg is not None:
            self._dvr_open(seg)

    def _dvr_open(self, seg: "Segment") -> None:
        """Play the store from *seg* - the local server, not the provider."""
        session, m = self._dvr, self.video.mpv
        if session is None or m is None:
            return
        self._dvr_open_wall = seg.t0
        self._dvr_open_seq = seg.seq
        self._dvr_reopened = time.monotonic()
        self._dvr_eof_since = None
        self._eof_seen = False
        self._stall_since = 0.0
        url = session.url_for(seg)
        try:
            # The app's own file, said to the open guard: a libmpv without
            # playlist-path tells it by its address (media/open_guard.py).
            from . import open_guard
            open_guard.again(m, url)
        except Exception as e:
            log.debug("DVR: the open guard not told: %s", e)
        try:
            from .embedded import buffer_options, load_with_options
            from .players import begin_load
            begin_load(self.video)
            options = buffer_options(url)
            if options:
                if not load_with_options(m, url, options, plain=False):
                    raise RuntimeError("this libmpv could not reopen the local buffer privately")
                self._own_file_options = True
            else:
                m.play(url)
        except Exception as e:
            log.warning("DVR: reopening the buffer failed: %s", e)
            return
        if not self._user_paused:
            self._set_mpv("pause", False)
            QTimer.singleShot(300, lambda: (not self._user_paused
                                            and self._set_mpv("pause", False)))

    def _dvr_wall_now(self) -> float | None:
        opened = self._dvr_resolve_open()
        try:
            return None if opened is None else \
                opened + float(self.video.mpv.playback_time or 0.0)
        except Exception:
            return None

    def _dvr_on_eof(self) -> bool:
        """The local stream ended - a reconnect gap, or what it was reading
        was let go. Go on from what follows; True when handled."""
        session = self._dvr
        if session is None or self._dvr_recording_in_player() or self._dvr_gave_up:
            return False
        if time.monotonic() - self._dvr_reopened < 2.0:
            return True             # the reopen is on its way
        state = session.state
        if state in ("failed", "stopped"):
            # The app's own reconnect takes over - or, off, the picture
            # stays: a connection opened under it later (server mode's
            # pool, a device) is never played on by itself.
            self._dvr_gave_up = True
            return False
        at = self._dvr_wall_now()
        seq = self._dvr_open_seq
        seg = session.next_run_after(at if at is not None else 0.0, seq) \
            if (at is not None or seq is not None) else None
        if seg is None:
            # The next run has not begun yet: look again shortly - and never
            # for good: a picture that stood still at the end of a run
            # waited there until the person started the channel again.
            now = time.monotonic()
            if self._dvr_eof_since is None:
                self._dvr_eof_since = now
                log.info("DVR: at the end of a run - the next not there yet, "
                         "looking again")
            elif now - self._dvr_eof_since >= self.EOF_LIVE_AFTER:
                live = session.live_segment()
                played = session.run_of(seq)
                # Only a run after the one played: its own end again would
                # be played over and over while the next is on its way.
                if live is not None and (played is None or live.run != played):
                    log.info("DVR: no run after the one played - on at live "
                             "from segment %d", live.seq)
                    self._dvr_open(live)
                    return True
            # One look at a time, and of this end alone: looks piled up, and
            # one left from the channel before acted on the next.
            if getattr(self, "_dvr_eof_look", None) != (session, self._dvr_reopened):
                self._dvr_eof_look = look = (session, self._dvr_reopened)
                QTimer.singleShot(1000, lambda: self._dvr_eof_again(look))
            return True
        log.info("DVR: on from segment %d after the end of a run", seg.seq)
        self._dvr_open(seg)
        return True

    def _dvr_eof_again(self, look: tuple) -> None:
        """The look again at an end of file with no run after it yet - unless
        it is another channel's by now, or it was opened again since."""
        if getattr(self, "_dvr_eof_look", None) != look:
            return
        self._dvr_eof_look = None
        if self._dvr is None or (self._dvr, self._dvr_reopened) != look:
            return
        self._dvr_on_eof()

    def _dvr_on_stall(self) -> bool:
        """mpv sat starved: answer from the store, where it was. True when
        handled; False to let the app reconnect (its own connection gave up,
        or a recording in the player holds the stream)."""
        session = self._dvr
        if session is None or self._dvr_recording_in_player() or self._dvr_gave_up:
            return False
        if session.state in ("failed", "stopped"):
            # As at an end of the stream: the app's own reconnect takes over
            # - or, off, the picture stays, nothing opened under it played
            # on by itself (``_dvr_on_eof``).
            self._dvr_gave_up = True
            return False
        at = self._dvr_wall_now()
        seg = (session.segment_at(at) if at is not None else None) \
            or session.live_segment()
        if seg is not None:
            log.info("DVR: stalled - reopening the buffer at segment %d",
                     seg.seq)
            self._dvr_open(seg)
        return True
