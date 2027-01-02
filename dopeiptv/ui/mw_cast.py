"""MainWindow mixin: casting - a Chromecast, a DLNA TV or a Kodi plays what
the window would.

The cast dialog; the card in the video's place while a cast runs
(ui/cast_card.py: pause, skips, volume, tracks, quality, the timeshift menu
and the progress timeline - its state and the recovery of a stuck cast in
ui/mw_cast_watch.py); a live
channel handed over from the provider's archive at the moment it was
paused; and the position a film reached on the TV, kept for resume. The
devices themselves are providers/casting.py's CastHub. Kept out of
main_window.py to keep that file lean.

Zapping while casting: a live channel picked while a cast runs - from the
list, the guide, a number, channel up/down, the phone, Home Assistant, the
media keys - goes to the same receiver, not to the player (_cast_zap,
asked by the playback path after its checks). One at a time: a channel
picked while the last is still on its way waits, and only the newest goes.
A film or an episode picked while a cast runs goes there too
(_cast_title): with its resume point, its remembered sound track (and
subtitle, where the converter carries one), its scrobbles and reports; at
an episode's end the next one follows on the TV. Only Stop casting ends the
cast.

The archive and the rewind buffer reach a TV in pieces: a cast_feed.Feed
reads them here into one converter run, so the TV plays one growing
playlist (_cast_from_moment) and a move within what is written is a seek
there, not a new stream. The buffer's loopback address never leaves this
computer.

Going back during a live cast (the strip's timeshift menu, its timeline):
a moment the rewind buffer still holds comes out of it, earlier ones out of
the provider's archive where the channel has one. By default the buffer is
kept only while a feed reads it (a cast started behind live) - it is then
the cast's one connection. Kept recording beside a live cast is a second
connection, so only with Settings > Casting's "Keep the rewind buffer while
casting" on, and asked first over a full or unknown limit. Only a receiver
fed through a converter here can take the buffer - a DLNA TV or a Kodi gets
the archive alone.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime
from functools import partial
from typing import Any

from PyQt6.QtCore import QEventLoop, QTimer
from PyQt6.QtWidgets import QDialog, QMenu, QPushButton

from ..core import connections, privacy, stream_address
from ..core.log import log
from ..core.privacy import for_log
from ..core.workers import run_async
from ..i18n import LocalizedError, tr
from ..media.tracks import shown_title
from ..providers import cast_feed
from . import playing_source
from .cast_dialog import CastDialog, last_device, last_first
from .mw_cast_moment import _CastMomentMixin
from .mw_privacy import note_titles
from .cast_add_dialogs import _AddressDialog, _KodiAddDialog
from .theme import P
from .widgets import submenu

#: What plays (the last playback's kind) as the row kind the cast window goes
#: by (cast_playing): what plays, not the place shown.
_CAST_ROW_KIND = {"live": "live", "movie": "vod", "vod": "vod", "episode": "episode",
                  "recording": "recording", "rec": "recording", "local": "local"}


def _live_cast_address(win, sid) -> str:
    """A live channel's address for a cast: its HLS, or what a box that
    transcodes gives for a cast (ui/mw_box.py)."""
    play = getattr(win, "_live_play_url", None)
    return play(sid, "m3u8", "cast") if play is not None else win.client.live_url(sid, "m3u8")


def _live_hls(win, sid) -> str:
    return win.client.live_url(sid, "m3u8")


#: The devices the short list of "Cast to TV..." shows at most.
QUICK_MAX = 8


class _CastMixin(_CastMomentMixin):
    """MainWindow mixin: casting to a Chromecast or a DLNA TV."""

    def _cast_source_of(self, source_id: str | None = None) -> str:
        """The source (id) a cast is from - whose account its connection
        is: *source_id* when given (what plays, started from another
        source), else the one in use."""
        if source_id:
            return str(source_id)
        active = getattr(self, "_conn_source", None)
        return str(active() or "") if callable(active) else ""

    def _cast_names(self, live: bool) -> list[str]:
        """The devices the short list offers: those the last search found
        and an Apple TV on a Mac, the one cast to last on top."""
        names = [n for n in str(self.settings.value("cast_devices", "") or "").split("\n") if n]
        for rx in getattr(self.cast, "added", None) or ():
            own = str(getattr(rx, "OFFERED", "") or "")
            if own and own not in names:
                names.append(own)
        last, sound = last_device(self.settings, live), self._cast_speakers()
        names.sort(key=lambda n: n in sound)        # a speaker shows no picture: last
        return last_first(names, last)[:QUICK_MAX]

    def _cast_speakers(self) -> set[str]:
        return {n for n in str(self.settings.value("cast_speakers", "") or "").split("\n") if n}

    def _cast_device_kind(self, name: str) -> str:
        own = {str(getattr(rx, "OFFERED", "") or "") for rx in getattr(self.cast, "added", None) or ()}
        return "airplay" if name in own else "speaker" if name in self._cast_speakers() else "screen"

    def _cast_pick(self, it, source_id: str | None = None) -> None:
        """"Cast to TV..." - a short list of the devices, one click and it
        plays there, with the sound and subtitle the cast window would have
        opened on; that window is its last row's, and the way for the title a
        TV shows already."""
        from .cast_quick import CastList
        ctx = self._cast_ctx or {}
        kind = it.get("_kind")
        if (getattr(self.cast, "active", None) is not None and ctx.get("key") is not None
                and ctx.get("key") == self._item_key(it)):
            self._open_cast_dialog(it, source_id)
            return
        live = kind == "live" if kind else self._content_kind() in ("live", "fav")
        while True:
            got = CastList(self, partial(self._cast_names, live), self._cast_device_kind,
                           lambda: self.cast.scan(), self._cast_found).choose()
            if got != CastList.ADD:
                break
            label = self.add_cast_device(self)
            if label:
                names = str(self.settings.value("cast_devices", "") or "").split("\n")
                if label not in names:
                    self.settings.setValue("cast_devices", "\n".join(n for n in [*names, label] if n))
        if got:
            self._open_cast_dialog(it, source_id, quick="" if got == CastList.MORE else got)

    def _cast_found(self, names: list[str]) -> None:
        """What a search found, kept for the next list."""
        self.settings.setValue("cast_devices", "\n".join(names))
        speakers = getattr(self.cast, "speakers", None)
        if callable(speakers):
            self.settings.setValue("cast_speakers", "\n".join(sorted(speakers())))

    def _open_cast_dialog(self, it, source_id: str | None = None, quick: str = "") -> None:
        # source_id: the source *it* is from when not the one in use (what
        # plays, cast_playing) - the account the cast is counted on.
        # Already casting this very title? Then this is not a new cast - it is
        # someone coming back to change the device or a track. Reopen the
        # panel on the running session: no question about resuming (that was
        # answered when it started) and nothing touched if it is closed again.
        ctx = self._cast_ctx or {}
        if (getattr(self.cast, "active", None) is not None
                and ctx.get("key") is not None
                and ctx.get("key") == self._item_key(it)):
            self.manage_cast()
            return
        if self._cast_refused_row(it):
            return
        # A recording of the home server plays through the loopback relay
        # (mw_home_server): no TV can open that address.
        srv = getattr(self, "_hs_cast_refused", None)
        if callable(srv) and srv(it):
            return
        row_kind = it.get("_kind")
        if row_kind:
            live = row_kind == "live"
        else:
            live = (self._content_kind() in ("live", "fav")
                    or (self.mode == "fav" and self._fav_section == "chan"))
        # A channel watched through the paired home server goes to the TV
        # on the server's connection to it - a device that only watches
        # too (mw_home_cast).
        via = getattr(self, "_hs_cast_via", None)
        if live and callable(via) and via(it, source_id):
            return
        # A film or an episode the same way: a file session of the server's.
        titled = getattr(self, "_hs_cast_title_plan", None)
        server = (titled(it, self._play_kind_for(it), source_id)
                  if not live and callable(titled) else None)
        viewer = getattr(self, "_hsw_viewer_direct", None)
        if (server is None and viewer
                and (it.get("stream_id") is not None or row_kind in ("live", "movie", "episode", "vod"))
                and viewer(source_id or self._conn_source())):
            self._show_toast(tr("hs_err_scope"), 6000)
            return
        sid = it.get("stream_id")
        # A media server opens the channel to give its address, a portal asks
        # create_link: off the window's thread first, as the player's.
        later = getattr(self, "_links_later", None)
        if live and sid is not None and later is not None and later(
                partial(_live_cast_address, self, sid),
                partial(self._open_cast_dialog, it, source_id, quick), key="cast"):
            return
        if (not live and later is not None and row_kind != "radio" and not it.get("_cast_url")
                and getattr(self.client, "slow_links", False)):
            series = self.series_ctx        # a series' page sets it for the moment

            def again() -> None:
                saved, self.series_ctx = self.series_ctx, series
                try:
                    self._open_cast_dialog(it, source_id, quick)
                finally:
                    self.series_ctx = saved
            if later(partial(self._stream_for, it), again, key="cast"):
                return
        src = self._cast_source_of(source_id)
        url, title = self._stream_for(it)
        if not url:
            url = it.get("_url")
            if url and it.get("stream_id") is not None:
                # A source's row (one kept in History too): its address is
                # the source's word, judged as the client judges it - never
                # the raw line once the client has refused it.
                judge = getattr(self.client, "played_from_source", None)
                same = not source_id or str(source_id) == self._cast_source_of()
                url = judge(url) if (judge is not None and same) \
                    else stream_address.played(url, True, "cast")
            title = it.get("name") or it.get("title") or "dopeIPTV"
        radio = row_kind == "radio"
        if radio:
            # A station of radio-browser.info's: no source's - its own
            # address, judged as one from the internet, and said to be sound
            # to a renderer that cannot tell from the address (a DLNA
            # amplifier refuses what it is told is video).
            url = stream_address.played(str(it.get("url") or ""), True, "cast", internet=True)
            title = it.get("name") or "dopeIPTV"
            if url:
                from ..providers import dlna
                dlna.note_mime(url, dlna.station_mime(it.get("codec"), it.get("hls"), url))
        # A live channel has to go as HLS: the receiver cannot decode a raw
        # MPEG transport stream at all, whatever we label it. Every section
        # can show a live row - Channels, Favorites, History, Home - so the
        # rule belongs here and not inside one section's branch. History used
        # to hand over its stored .ts address verbatim, which is why casting
        # worked from the channel list and never from History.
        # The ROW decides, and only when it says nothing does the section get
        # a vote. Letting the section decide made a favourite film into a
        # channel: a movie row in Favorites was handed a /live/ address built
        # from its own id, which the panel answers with a 4XX - to the
        # receiver, to the converter, to everything.
        # Two addresses for the same channel. HLS is the one a Chromecast can
        # take directly; the plain stream is the one the player is watching -
        # and some channels are not served as HLS at all, which is a 4XX to
        # everything that asks. The converter reads that one, since it has
        # no trouble with a transport stream and the receiver never sees it.
        source = url
        if live and sid is not None:
            url = _live_cast_address(self, sid)
        elif row_kind in ("movie", "vod") and sid is not None:
            # Build the film's own address rather than trust what the section
            # produced. In the Favorites channel folders _stream_for answers
            # for the section, not the row, so a favourite film came back with
            # a /live/ address built from its id - which the panel refuses.
            url = source = self.client.vod_url(
                sid, it.get("container_extension"))
        # A row built from nothing but the address on screen (a play from
        # Home, a resumed title) says so, and that address is used as it is -
        # there is no provider id to build anything else from.
        if it.get("_cast_url"):
            url = source = it["_cast_url"]
        if not url:
            return
        # The way in every stream takes: Nerd's VPN guard, and the account's
        # connections - the TV, Kodi or the converter here holds one.
        # A station is on no account and takes no source's headers.
        # Through the home server none of it: the provider is the server's.
        if server is None and (self._vpn_guard_blocks(source) or not radio and (
                not self._cast_pin_ok(url, source, source_id=src)
                or not self._conn_ok_cast(source, source_id=src))):
            return
        # Remember what is being cast, not just where to. Pausing a live
        # channel is answered from the provider's archive, and that needs the
        # channel's own id long after this dialog is gone.
        # A film or an episode picks up where you left off, exactly as it
        # does here - the same stored point, and the same question about it.
        rkind = self._CAST_RESUME_KIND.get(
            it.get("_kind") or self._content_kind())
        key = self._item_key(it)
        # Where the film actually is, which is the player when the player is
        # the one playing it. The stored point is only written when playback
        # switches or stops, so casting a film you are 22 minutes into asked
        # a store that knew nothing yet and offered to start it over.
        # Only where there is something to resume. A live channel has no
        # point to come back to - what a timeshift channel is a few minutes
        # into is this session, not a place in a title - and being asked
        # whether to carry on from 23 minutes in before casting the news was
        # a question about nothing.
        start = 0.0
        from ..services.resume import is_song
        if is_song(rkind, key):
            # A handover continues the song without a resume question.
            start = self._playing_position(it)
        elif rkind:
            here = self._playing_position(it)
            asked = (self._ask_resume(here) if here > 60
                     else self._resume_offset(key, rkind))
            if asked is None:
                return              # the resume question cancelled: nothing cast
            start = asked
        began = time.monotonic()
        self._cast_route_from(src, outside=radio or server is not None
                              or bool(it.get("_outside")))
        # A channel watched from the rewind buffer, behind live: the TV
        # carries on from there, out of the buffer (held streaming while
        # the cast reads it) - the player stops before the cast starts.
        old = self._cast_ctx
        if not getattr(self, "_cast_device", None):
            self._cast_drop_feed()
            self._cast_release_buffer()
        feed = self._cast_buffer_feed(it) if live else None
        # An encrypted channel: from the buffer the app decrypts it into,
        # at live when the player is not behind - nothing else of it reaches
        # a TV (core/decrypt_here.py).
        clearkey = live and self._cast_decrypted(it)
        if clearkey and feed is None:
            feed = self._cast_clearkey_feed(it)
            if feed is None:
                self._show_toast(tr("cast_err_clearkey"), 6000)
                return
        # Asked for in Settings > Casting: the buffer goes on recording while
        # the TV plays live, so the strip can go back in it - held before the
        # player stops (which would freeze it). A second connection, so
        # never by itself.
        buffer, hold = (self._cast_keep_buffer(it, feed, source, src) if live
                        else (None, None))
        play_kind = row_kind if row_kind in ("radio", "local") else self._play_kind_for(it)
        # What this window would cast - not what the TV shows until it is
        # sent (_cast_take): a cast running meanwhile keeps its own.
        ctx = {
            "outside": radio or server is not None or bool(it.get("_outside")),
            # Whose account the TV's connection is on (mw_connections).
            "source_id": src,
            "sid": it.get("stream_id") if live else None,
            # Not a portal's: it is asked for by programme, which only the
            # player does (mw_portal_archive).
            "archive": bool(live and it.get("stream_id") is not None
                            and it.get("tv_archive")
                            and not getattr(self.client,
                                            "archive_by_programme", False)),
            "title": title,
            "group": self._RESUME_GROUP.get(rkind or ""),
            "key": key,
            "item": it,
            # The profile's own Continue watching, kept past a switch: where
            # the TV got to belongs to whoever started the cast - and its
            # History, written when the receiver says it plays.
            "resume": getattr(self, "resume", None),
            "history": getattr(self, "history", None),
            # An episode's series, for its History row: the receiver says it
            # plays after the dialog, when a series' page set it only for
            # the moment (mw_series_page).
            "series_ctx": (self.series_ctx
                           if play_kind == "episode" else None),
            # For History: the row's own kind and address, kept apart from
            # the address currently on the receiver, which an archive resume
            # or a track change replaces.
            "kind": play_kind,
            "row_url": url,
            "row_source": source,
            "play_url": url,
            "feed": feed,
            "archive_from": (datetime.fromtimestamp(feed.first_wall)
                             if feed is not None else None),
            "buffer": buffer,
            "buffer_hold": hold,
        }
        if play_kind == "episode" and self.series_ctx:
            # The queue the next episode comes from, as a local start keeps.
            queue = [e for e in (self.all_items or []) if not e.get("_header")]
            at = next((i for i, e in enumerate(queue)
                       if e is it or self._item_key(e) == key), -1)
            if at >= 0:
                ctx.update(ep_queue=queue, ep_index=at)
        if server is not None:
            # Its address comes as the server casts it (mw_home_cast).
            ctx.update(server=server, row_url="", row_source="")
            url = source = ""
        codecs = self._local_codecs()
        readied = time.monotonic()
        window = CastDialog(self, url, title, codecs,
                   self._local_audio_index(), start,
                   self._local_tracks(it),
                   probe=(not clearkey and server is None
                          and not self._busy_elsewhere(it)), source=source,
                   live=play_kind == "live", ctx=ctx, **({"quick": quick} if quick else {}))
        if quick:
            window.finished.connect(lambda _r: self._cast_window_closed(ctx, old))
            window.go()
            return
        QTimer.singleShot(0, lambda made=time.monotonic(): log.debug(
            "cast window: shown - %d ms to ready the stream, %d to make it, %d to show it",
            (readied - began) * 1000, (made - readied) * 1000, (time.monotonic() - made) * 1000))
        window.exec()
        self._cast_window_closed(ctx, old)

    def _cast_window_closed(self, ctx: dict, old: dict | None) -> None:
        """The cast window for *ctx* closed. Nothing cast from it: its pieces
        and its buffer are let go, and the cast that runs (*old*) goes on as
        it was, on its own source's way out."""
        if self._cast_ctx is ctx and (getattr(self, "_cast_device", None)
                                      or getattr(self, "_cast_inflight", 0)):
            return
        self._cast_drop_feed(ending=True, ctx=ctx)
        self._cast_release_buffer(ctx)
        if self._cast_ctx is old and old and getattr(self, "_cast_device", None):
            self._cast_route_from(str(old.get("source_id") or ""),
                                  outside=bool(old.get("outside") or old.get("server")))

    # -- a cast on its way ---------------------------------------------------------

    def _cast_turn(self) -> int:
        """A cast is sent now: its number, for ``_cast_went`` when it answers.
        Whatever was on its way before it is no longer wanted."""
        self._cast_zap_gen += 1
        return self._cast_zap_gen

    def _cast_went(self, gen: int) -> bool:
        """Whether the cast sent as *gen* is still wanted when it answers. One
        stopped meanwhile, or that something played here took the place of,
        shows nothing - and the TV stops, unless another cast is on its way."""
        if gen == self._cast_zap_gen:
            return True
        cc = getattr(self, "cast", None)
        if (not getattr(self, "_cast_device", None) and not getattr(self, "_cast_inflight", 0)
                and not self._cast_zap_busy and getattr(cc, "active", None) is not None):
            self._cast_tell_stop(cc)
        return False

    def _cast_tell_stop(self, cc) -> None:
        """The receiver told to stop, on a thread of its own; what plays here
        next waits for its answer (_cast_let_go)."""
        self._cast_letting_go = done = threading.Event()

        def stop() -> None:
            try:
                cc.stop()
            finally:
                done.set()

        threading.Thread(target=stop, daemon=True).start()

    def _cast_on_way(self) -> bool:
        """A cast is on its way to a receiver, or - called off - still being
        undone: it may hold the account's connection already."""
        starting = getattr(getattr(self, "cast", None), "starting", None)
        return bool(getattr(self, "_cast_inflight", 0) or self._cast_zap_busy
                    or (callable(starting) and starting()))

    def _cast_gone(self) -> bool:
        """Nothing of a cast is left that could hold the stream."""
        done = self._cast_letting_go
        return (done is None or done.is_set()) and not self._cast_on_way()

    def _cast_going(self, on: bool) -> None:
        """A cast call on its way (*on*), or back: counted, so the watchdog
        judges nothing meanwhile (mw_cast_watch)."""
        self._cast_inflight = max(0, getattr(self, "_cast_inflight", 0) + (1 if on else -1))

    def _cast_take(self, ctx: dict) -> dict | None:
        """The cast window's *ctx* is sent now: what the TV showed is left as
        a zap leaves it - its point kept, its reports ended. Returns what it
        was, for ``_cast_give_back``."""
        old = self._cast_ctx
        if old is ctx:
            return None
        if getattr(self, "_cast_device", None):
            self._save_cast_position()
            self._cast_release_buffer()
        self._trakt_stop_current()
        self._simkl_stop_current()
        self._ms_leave()
        ctx["_going"] = True            # the TV does not show it yet
        self._cast_ctx = ctx
        return old

    def _cast_give_back(self, old: dict) -> None:
        """The cast window's cast never reached the TV, which still shows
        *old*: that is what the window goes on with."""
        self._cast_ctx = old
        self._cast_route_from(str(old.get("source_id") or ""),
                              outside=bool(old.get("outside") or old.get("server")))
        self._cast_told(old, at=float(self.cast.position() or 0.0))

    def _cast_took(self, ctx: dict, start: float = 0.0) -> None:
        """The cast window's cast is on the TV: a film or an episode is what
        was played last, so the next episode is its own, and it is reported
        as watched, as one picked while a cast runs is (_cast_title)."""
        if not ctx.pop("_going", False):
            return
        kind, key = ctx.get("kind"), ctx.get("key")
        last = getattr(self, "_last_playback", None) or {}
        if kind in ("movie", "episode") and key is not None \
                and (last.get("key"), last.get("kind")) != (key, kind):
            item = ctx.get("item") or {}
            self._last_playback = {
                "url": ctx.get("play_url") or "", "title": ctx.get("title") or "",
                "icon_url": item.get("stream_icon") or item.get("cover"), "key": key,
                "kind": kind, "item": item, "series_ctx": ctx.get("series_ctx")}
            playing_source.keep(self, str(ctx.get("source_id") or ""))
            if kind == "episode":
                self._last_playback["ep_queue"] = ctx.get("ep_queue") or []
                self._last_playback["ep_index"] = ctx.get("ep_index", -1)
                self._ep_queue_fill()
        self._cast_told(ctx, at=start)

    def _cast_told(self, ctx: dict, at: float = 0.0) -> None:
        """The watch accounts and a media server told what the TV plays."""
        kind, key, item = ctx.get("kind"), ctx.get("key"), ctx.get("item")
        if kind not in ("movie", "episode", "local"):
            return
        saved = self.series_ctx
        self.series_ctx = ctx.get("series_ctx") or saved
        try:
            self._watch_accounts_start(kind, key, item)
            self._ms_started(ctx.get("play_url") or "", key, kind, item, at, cast=True)
        finally:
            self.series_ctx = saved

    def _cast_arrived(self) -> bool:
        """The TV shows what the cast's context says - not still what it
        showed before."""
        ctx = getattr(self, "_cast_ctx", None) or {}
        return not (self._cast_zap_busy or ctx.get("_zap_pending") or ctx.get("_going"))

    def _cast_length(self) -> float:
        """The length of the title on the TV: what it was sent with, else what
        the TV itself says (a DLNA TV, a Kodi: nothing is looked into before
        those play). 0 for a channel or a station."""
        ctx = getattr(self, "_cast_ctx", None) or {}
        known = float(getattr(self.cast, "duration", 0.0) or 0.0)
        if known > 0 or ctx.get("sid") is not None \
                or ctx.get("kind") not in ("movie", "episode", "recording", "local"):
            return known
        length = getattr(self.cast, "length", None)
        return float(length() or 0.0) if callable(length) else 0.0

    def _cast_watched(self) -> tuple[float, float] | None:
        """(position, length) of the title on the TV, for what is reported of
        it; None while nothing is cast (the player's then)."""
        if not getattr(self, "_cast_device", None):
            return None
        if not self._cast_arrived():
            return 0.0, 0.0
        try:
            return float(self.cast.position() or 0.0), self._cast_length()
        except Exception:
            return 0.0, 0.0

    def _cast_playlist(self, source_id: str = "") -> dict | None:
        """The source (its entry) a cast's stream is from: *source_id*'s -
        what plays from another source than the one in use (started before
        a switch, by failover or from the Search page) - else the one in
        use."""
        store = getattr(self, "playlist_store", None)
        if store is None:
            return None
        get = getattr(store, "get", None)
        if source_id and callable(get):
            try:
                pl = get(source_id)
            except Exception:
                pl = None
            if pl:
                return pl
        active = getattr(store, "active", None)
        return active() if callable(active) else None

    def _cast_route_from(self, source_id: str = "", outside: bool = False) -> None:
        """A cast starts from *source_id* (the one in use when ""): Kodi and
        an Apple TV take that source's user agent, headers and proxy (core/
        nerd.py), not the one in use's - and no source's for an address
        from *outside* its lists (mw_commands._from_outside)."""
        from ..core import nerd
        nerd.set_cast_source(self._cast_playlist(source_id), outside=outside)

    def _cast_pin_ok(self, *urls: str, source_id: str = "") -> bool:
        """Nerd: the source trusts one certificate for its server. A TV,
        Kodi or an Apple TV fetches the stream itself, so the pin cannot
        protect a cast: asked first, and "Cast anyway" holds for that source
        until the app closes (never stored). The pin of the source the
        stream is from (*source_id*, else the one in use) - not the one in
        use after a switch."""
        from ..core import cert_pin, nerd
        if not nerd.current().on:
            return True             # the pin is in force only with Nerd on
        pl = self._cast_playlist(source_id) or {}
        hit = cert_pin.covers(pl.get("options"), *urls)
        if hit is None:
            return True
        allowed = getattr(self, "_cast_pin_allowed", None)
        if allowed is None:
            allowed = self._cast_pin_allowed = set()
        sid = str(pl.get("id") or "")
        if sid in allowed:
            return True
        host, port = hit
        server = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
        idx = self._choice_dialog(
            tr("cast_pin_title"),
            tr("cast_pin_body", name=str(pl.get("name") or ""), server=server),
            [(tr("cast_pin_anyway"), "normal"), (tr("common_cancel"), "primary")])
        log.info("cast: the source's trusted certificate cannot cover a cast - %s",
                 "cast anyway" if idx == 0 else "not cast")
        if idx != 0:
            return False
        allowed.add(sid)
        return True

    def _kodi_plain_ask(self, name: str, address: str = "") -> str:
        """A Kodi's login about to go over plain http, the person not asked
        yet for it (providers/kodi.py ``asks_first``; *address* for one not
        kept yet - "Add Kodi…"): asked first, once per Kodi, nothing sent
        before the answer - through _choice_dialog, so a cast started from
        the phone or in TV mode is asked there. "send" (Send anyway - kept
        with that Kodi), "https" (the same Kodi over https, for the caller
        to try first: ``KodiManager.use_https``) or "" (Cancel, the default,
        or no answer). "send" for a Kodi that needs no question."""
        kodi = getattr(getattr(self, "cast", None), "kodi", None)
        dev = None
        if not address:
            asks = getattr(kodi, "asks_first", None)
            if not callable(asks) or not asks(name):
                return "send"
            dev = kodi.device(name)
            address = dev.address if dev is not None else ""
        idx = self._choice_dialog(
            tr("kodi_plain_title"),
            tr("kodi_plain_body", name=getattr(dev, "name", "") or name, address=address),
            [(tr("kodi_plain_send"), "normal"), (tr("kodi_plain_https"), "normal"),
             (tr("common_cancel"), "primary")])
        log.info("kodi: its login over plain http - %s",
                 {0: "send anyway", 1: "https"}.get(idx if idx is not None else -1, "not sent"))
        if idx == 0:
            if dev is not None:
                kodi.allow_plain(name)
            return "send"
        return "https" if idx == 1 else ""

    def _cast_kodi_https(self, device: str) -> None:
        """(worker) The "Use HTTPS" answer: *device* tried over https before
        anything else is sent to it (LocalizedError when it does not
        answer so)."""
        kodi = getattr(self.cast, "kodi", None)
        if kodi is not None:
            kodi.use_https(device)

    # The list vocabulary and the resume store's do not match: a movie row is
    # "vod" in one and "movie" in the other, and History rows carry their own.
    _CAST_RESUME_KIND = {"vod": "movie", "movie": "movie",
                         "episode": "episode",
                         "rec": "recording", "recording": "recording",
                         "local": "local"}
    _RESUME_GROUP = {"movie": "vod", "episode": "episode", "recording": "rec",
                     "local": "local"}
    #: A cast's play kind as the lists' group of what plays (the player's).
    _CAST_GROUP_OF = {"live": "live", "movie": "vod", "episode": "episode",
                      "recording": "rec", "local": "local", "radio": "radio",
                      "web": "web"}

    def _busy_elsewhere(self, it) -> bool:
        """Is the app holding a provider connection for something else?

        Listing tracks with a look into it opens the stream again, and one of these
        accounts allows a single connection at a time. While the player has
        one for another title, that probe cannot succeed and asking anyway
        just spends the seconds the panel then keeps counting.
        """
        p = getattr(self, "player", None)
        if p is None or not getattr(p, "current_url", None):
            return False
        return self._item_key(it) != self._playing_key

    def _cast_refused_row(self, it, url: str = "") -> bool:
        """A channel no TV can be handed - protected by a DRM nothing here
        opens (core/playlist_extras.py), or encrypted with a key from the
        playlist (ClearKey) and not playing here from the rewind buffer the
        app decrypts it into (core/decrypt_here.py: cast from there to a
        Chromecast, _cast_clearkey_feed) - said, and not cast."""
        from ..core import stream_extras
        extras = stream_extras.of(url) if url else None
        drm = (extras.protected if extras is not None else "") or str((it or {}).get("drm") or "")
        clearkey = bool((extras is not None and extras.clearkey) or (it or {}).get("clearkey"))
        if not drm and not clearkey:
            return False
        if not drm and self._cast_decrypted(it):
            return False
        self._show_toast(tr("diag_protected", drm=drm) if drm else tr("cast_err_clearkey"), 6000)
        return True

    def _cast_decrypted(self, it) -> bool:
        """Whether *it* plays here from the rewind buffer the app
        decrypts an encrypted channel into - the one way such a
        channel reaches a TV."""
        session = self._playing_buffer(it)
        if session is None:
            return False
        from ..core import decrypt_here
        return decrypt_here.ready(str(getattr(session, "url", "") or ""))

    def _cast_clearkey_feed(self, it):
        """An encrypted channel playing from its decrypted buffer, as a
        cast's pieces from its live edge on (Chromecast's converter reads
        them): the buffer held streaming while the cast reads it - the
        channel's one connection, the player's no more. None when there is
        nothing in it yet."""
        session = self._playing_buffer(it)
        seg = session.live_segment() if session is not None else None
        if seg is None:
            return None
        return self._buffer_feed(session, float(seg.t0))

    def cast_playing(self) -> None:
        """Send what the player is showing to a Chromecast.

        The same dialog the list's right-click opens, on the row that is
        playing - so you can start watching here and move it to the TV
        without hunting for where the channel was in the list.
        """
        p = getattr(self, "player", None)
        if (p is None or not getattr(p, "current_url", None)
                or getattr(self, "_playing_group", None) == "virtual"):
            return
        # From the pop-out: the player home first. The cast window belongs
        # to the main window - opened over a pop-out, the main window came
        # up with it and buried the picture, and once the cast ran the
        # pop-out stood behind it empty until the window was switched to.
        leave = getattr(self, "_exit_popout_if_active", None)
        if callable(leave):
            leave()
        it = getattr(self, "_playing_item", None)
        last = getattr(self, "_last_playback", None) or {}
        if last.get("kind") == "local" and last.get("url") == p.current_url:
            # Music queue rows have _path, not a provider id or _url.
            # Only hand over the file actually playing, never a path from
            # a selected row or the active provider's request headers.
            import os
            path = p.current_url
            if os.path.isabs(path) and os.path.isfile(path):
                row = last.get("item") or {}
                self._cast_pick(dict(row, _kind="local", _key=path,
                                     _url=path, _cast_url=path, _outside=True,
                                     name=last.get("title") or os.path.basename(path)))
                return
        # An episode's address is built with its series, which a series'
        # page sets only for the moment it starts the episode: the series
        # it plays with comes along here, or the cast window never opened.
        series = last.get("series_ctx") if last.get("kind") == "episode" else None
        if not it:
            it = last.get("item")
        # The source it plays from - not the one in use when it was started
        # before a switch, by failover or from the Search page.
        mine = getattr(self, "_conn_player_source", None)
        src = str(mine() or "") if callable(mine) else ""
        if it and src and src != self._cast_source_of():
            # Its row would be built into an address by the source in use
            # (another channel of the same number): it goes by the address it
            # plays from, as failover's channel does.
            it = None
        if not it:
            # Not every way into the player leaves the row behind - a play
            # from Home, a resumed title. The address on screen is enough to
            # cast, and having the entry disappear for those would be the
            # wrong half of the feature.
            it = {"name": getattr(self, "_detail_name", "") or "dopeIPTV",
                  "_url": p.current_url, "_cast_url": p.current_url}
            # An address opened by hand, from outside the source: on the TV
            # with none of its Nerd settings either, as in the player.
            if not last.get("own_buffer", True) and last.get("url") == p.current_url:
                it["_outside"] = self._from_outside(p.current_url)
        elif last.get("kind") == "episode" and not (series and it.get("id") is not None) \
                and not it.get("_url") and not it.get("_cast_url"):
            # An episode with no id to build its address from (History's,
            # a resumed one): the address it plays from, as above.
            it = dict(it, _url=last.get("url") or p.current_url)
        # What plays decides how it goes to the TV, never the place the
        # window shows: a channel played on while Series was open went as
        # an episode - no address - and the cast window never opened; a film
        # playing while TV was open was given a channel's address.
        row_kind = _CAST_ROW_KIND.get(str(last.get("kind") or ""))
        if row_kind and not it.get("_kind"):
            it = dict(it, _kind=row_kind)
        if series and not self.series_ctx:
            saved = self.series_ctx
            self.series_ctx = series
            try:
                self._cast_pick(it, src or None)
            finally:
                self.series_ctx = saved
            return
        self._cast_pick(it, src or None)

    def can_cast_playing(self) -> bool:
        p = getattr(self, "player", None)
        return bool(p is not None and getattr(p, "current_url", None)
                    and getattr(self, "_playing_group", None) != "virtual")

    def _playing_position(self, it) -> float:
        """How far into *it* the app itself has got, or 0 when it is not the
        thing playing (or has no length, as live has none)."""
        p = getattr(self, "player", None)
        if (p is None or self._playing_key is None
                or self._item_key(it) != self._playing_key):
            return 0.0
        try:
            return p.playback_position() if p.playback_duration() > 1 else 0.0
        except Exception:
            return 0.0

    def _local_tracks(self, it) -> dict:
        """The tracks the player can already see, in the shape a look into the
        stream would give (cast_player.look).

        A look means opening the stream a second time, and these
        accounts are sold with one connection: the probe's session was still
        counted when the cast went for the same stream, and the panel answered
        the converter with a 4XX. The player is playing the very thing being cast and
        has the whole track list in memory - free, instant, and correct.

        Only when it IS the same thing: this returns nothing for any other row
        and a look answers for those instead.
        """
        if self._playing_key is None or self._item_key(it) != self._playing_key:
            return {}
        m = getattr(getattr(getattr(self, "player", None), "video", None),
                    "mpv", None)
        if m is None:
            return {}
        from ..providers import cast_player
        out = cast_player.empty()
        try:
            # How long the film is. The player knows, and without it the cast strip
            # has nothing to measure a position against - so a film handed
            # over from the player, which is the ordinary way of casting one,
            # arrived at the TV with no way to move within it.
            #
            # A broadcast has no length, whatever the player answers: for a live HLS
            # stream that number is the seekable window, a minute or so of
            # buffer, and putting a position bar on THAT turns the strip into
            # a buffer gauge for a channel whose way back is the archive.
            if self._play_kind_for(it) != "live":
                out["duration"] = float(getattr(m, "duration", 0) or 0.0)
            for t in (m.track_list or []):
                kind = t.get("type")
                if kind == "video" and not out["height"]:
                    out["height"] = int(t.get("demux-h") or 0)
                    out["fps"] = float(t.get("demux-fps") or 0.0)
                    if not out["height"]:
                        # The track list fills demux-h in when the demuxer
                        # gets round to it, and on a live stream that can be
                        # after the cast has already been asked for. The player's own
                        # properties know as soon as the first frame is
                        # decoded, which is always sooner.
                        out["height"] = int(getattr(m, "height", 0) or 0)
                        out["fps"] = float(
                            getattr(m, "container_fps", 0) or 0.0)
                if kind not in ("audio", "sub") or t.get("external"):
                    continue            # one from a file of its own is not in the stream
                key = "audio" if kind == "audio" else "subtitle"
                out[key].append({
                    "index": len(out[key]),
                    "codec": t.get("codec") or "?",
                    "lang": (t.get("lang") or "").strip(),
                    # As the menus show it: never an external track's
                    # address (a web page's sound holds the person's IP).
                    "title": shown_title(t).strip(),
                    "default": bool(t.get("default")),
                    "described": bool(t.get("visual-impaired")),
                    "forced": bool(t.get("forced")),
                })
            cast_player.number_texts(out["subtitle"])
        except Exception as e:
            log.debug("cast: could not read the local tracks (%s)", e)
            return {}
        log.info("cast: %d audio and %d subtitle track(s), from the player",
                 len(out["audio"]), len(out["subtitle"]))
        return out

    def _local_audio_index(self) -> int:
        """Which audio track the app itself is playing, counted the way
        a look into the stream counts them.

        If you switched to the Swedish track here, that is the one you meant
        to send to the TV - the cast dialog opens on it rather than on
        whatever the stream calls its default. Zero means the default, and
        the default is what keeps a cast native.
        """
        m = getattr(getattr(getattr(self, "player", None), "video", None),
                    "mpv", None)
        if m is None:
            return 0
        try:
            audio = [t for t in (m.track_list or []) if t.get("type") == "audio"]
            for i, t in enumerate(audio):
                if t.get("selected"):
                    return i
        except Exception as e:
            log.debug("cast: could not read the local audio track (%s)", e)
        return 0

    def _local_codecs(self) -> list[str]:
        """Write down what the stream actually is, while we still know.

        A Chromecast refuses a stream it cannot decode without ever saying
        which part it choked on, and an HLS media playlist carries no codec
        information at all - the segments are just paths. The one place the
        answer exists is the player, which may be decoding the very same stream right
        now, so ask it before handing the channel to a TV. HEVC video or AC-3
        audio on an older receiver is a refusal no address can fix.
        """
        m = getattr(getattr(getattr(self, "player", None), "video", None),
                    "mpv", None)
        if m is None:
            return []
        found = []
        try:
            for t in (m.track_list or []):
                if t.get("selected") and t.get("type") in ("video", "audio"):
                    codec = t.get("codec") or "?"
                    log.info("cast: what is playing here - %s %s",
                             t.get("type"), codec)
                    found.append(codec)
        except Exception as e:
            log.debug("cast: could not read the local codecs (%s)", e)
        return found

    def _stop_cast_for_local_playback(self) -> None:
        """End a running cast when something starts playing in the app.

        Casting is a handover: the stream goes to the TV and local playback
        stops. Starting a video here is the same handover in reverse, so the
        cast has to end - otherwise the account holds two connections at once
        and on a tight limit the new stream is simply refused, which looks
        like the app failing to play anything after a cast. The playback path
        waited for the TV just before this (_cast_let_go).
        """
        self._end_cast("local playback took over")

    #: The longest a play here waits for the TV to let go of the stream.
    CAST_LET_GO_S = 4.0
    _cast_letting_go: threading.Event | None = None    # set once the TV was told and answered
    _cast_wait_turn = 0         # the newest play that asked
    _cast_waiting = 0           # plays waiting now

    def _cast_let_go(self, url: str, kind: str, title: str = "", icon="") -> bool:
        """(the playback path, just before what plays is left) A running
        cast ended - or one still starting called off -, and the TV's answer
        that it stopped, or that nothing was started, waited for before
        *url* is opened here: the account's one connection may still be the
        TV's. The window goes on meanwhile - the TV is told on a thread of
        its own, this waits in an event loop, as the resume question just
        before it does - and after CAST_LET_GO_S it starts anyway. False:
        something else was asked for meanwhile (another play, Stop, a cast,
        another source), so this one is not to start. A file, a station, a
        podcast or a web page takes nothing of the account and never waits."""
        self._cast_wait_turn = turn = self._cast_wait_turn + 1
        self._end_cast("local playback took over")
        if (self._cast_gone() or not connections.is_network(url)
                or kind in ("local", "radio", "podcast", "web")):
            return True

        def stamp() -> tuple:
            return (self._cast_wait_turn, getattr(self, "_diag_gen", 0),
                    (getattr(self, "_link_gens", None) or {}).get("play"),
                    id(getattr(self, "client", None)), getattr(self, "_cast_device", None))

        asked = stamp()
        player = getattr(self, "player", None)
        if player is not None:
            try:
                player.show_waiting(title, False, self._loading_picture(icon))
            except Exception as e:  # noqa: BLE001 - only a picture
                log.debug("cast: no loading indicator while the TV stops: %s", e)
        loop, tick = QEventLoop(), QTimer()
        until = time.monotonic() + self.CAST_LET_GO_S
        tick.timeout.connect(lambda: loop.quit() if (
            self._cast_gone() or stamp() != asked or time.monotonic() >= until) else None)
        tick.start(30)
        self._cast_waiting += 1
        try:
            loop.exec()
        finally:
            tick.stop()
            self._cast_waiting -= 1
        if stamp() == asked:
            if not self._cast_gone():
                log.info("cast: the TV has not said it stopped after %.0f s - playing here anyway",
                         self.CAST_LET_GO_S)
            return True
        log.info("cast: something else was asked for while the TV stopped - not started")
        if (turn == self._cast_wait_turn and player is not None
                and getattr(player, "_ld_waiting", False)):
            player.hide_loading()
        return False

    # -- zapping while casting -------------------------------------------------

    _cast_zap_busy = False
    _cast_zap_sent: int | None = None   # the cast's generation it went in
    _cast_zap_gen = 0                   # one up as a cast ends
    _cast_hooked = False

    def _cast_runs(self) -> bool:
        """A cast is on a receiver now - not one that ended on the device
        itself (a Kodi's own remote)."""
        cc = getattr(self, "cast", None)
        if (not getattr(self, "_cast_device", None) or cc is None
                or getattr(cc, "active", None) is None):
            return False
        ended = getattr(cc, "ended_elsewhere", None)
        return not (callable(ended) and ended())

    def _cast_live_item(self) -> dict | None:
        """The channel a running cast shows, or None (nothing cast, or a
        film): what channel up/down and a typed number go on from."""
        ctx = getattr(self, "_cast_ctx", None) or {}
        if ctx.get("sid") is None or not self._cast_runs():
            return None
        return ctx.get("item") or None

    def _cast_media(self) -> dict[str, Any] | None:
        """A running cast as the media controls, the phone remote and the
        remote API see what plays (mw_mpris): None while nothing is cast.
        Nothing is asked of the receiver but what the strip's own tick asks
        (its position); its volume is the one last read or set."""
        if not self._cast_runs():
            return None
        ctx = getattr(self, "_cast_ctx", None) or {}
        live = ctx.get("sid") is not None
        last = getattr(self, "_last_playback", None) or {}
        dur = 0.0 if live else self._cast_length()
        pos = 0.0
        if dur > 0:
            try:
                pos = max(0.0, min(float(self.cast.position() or 0.0), dur))
            except Exception:
                pos = 0.0
        airplay = self._cast_on_airplay()
        return {
            "device": str(self._cast_device or ""),
            "title": ctx.get("title") or last.get("title") or "",
            "kind": ctx.get("kind") or ("live" if live else last.get("kind") or ""),
            "item": ctx.get("item") or {},
            "key": ctx.get("key"),
            "icon_url": last.get("icon_url"),
            "series_ctx": ctx.get("series_ctx") or last.get("series_ctx"),
            "paused": getattr(self, "_cast_paused_at", None) is not None,
            # As the strip's pause button: a film holds its place on the
            # receiver, a broadcast only while the converter records it.
            "can_pause": not live or bool(self.cast.bridged()),
            "length": dur, "position": pos,
            # An Apple TV's volume is its own remote's (_show_cast_volume).
            "has_volume": not airplay,
            "volume": int(getattr(self, "_cast_level", 50) or 0) / 100.0,
            "muted": bool(getattr(self, "_cast_muted", False)) and not airplay,
        }

    #: How long after a cast began a pause from the system is not a person's.
    CAST_BEGINS_S = 5.0

    def cast_just_began(self) -> bool:
        """A title is on its way to the TV, or came there a moment ago
        (services/media_session: the system's own pause)."""
        if not getattr(self, "_cast_device", None):
            return False
        return bool(getattr(self, "_cast_inflight", 0)) or \
            time.monotonic() - getattr(self, "_cast_shown_at", 0.0) < self.CAST_BEGINS_S

    def _cast_command(self, name: str, arg: Any, cast: dict[str, Any]) -> bool:
        """What a media key, the phone remote or the remote API asks of a
        running cast, done as the strip's own buttons do it - never by
        starting the player here (that would be a second connection to the
        account). False for what a cast cannot do."""
        if name in ("playpause", "play", "pause"):
            if not cast["can_pause"]:
                return False
            if (name == "play" and not cast["paused"]) or (name == "pause" and cast["paused"]):
                return True
            self._toggle_cast_pause()
            return True
        if name == "stop":
            self._end_cast("stopped from a remote")
            return True
        if name in ("seek", "set_position"):
            dur = cast["length"]
            if dur <= 0:
                return False
            to = cast["position"] + float(arg or 0.0) if name == "seek" else float(arg or 0.0)
            self._cast_seek(max(0.0, min(dur, to)))
            return True
        if name in ("volume", "mute"):
            if not cast["has_volume"]:
                return False
            if name == "mute":
                self._toggle_cast_mute()
                return True
            level = max(0.0, min(1.0, float(arg or 0.0)))
            self._cast_volume(level)
            slider = getattr(self, "cast_bar_vol", None)
            if slider is not None:
                slider.blockSignals(True)
                slider.setValue(int(round(level * 100)))
                slider.blockSignals(False)
            return True
        return False

    def _cast_zap(self, url: str, title: str, icon_url, key, kind: str,
                  item, catchup: bool) -> bool:
        """A live channel picked while a cast runs: sent to the same
        receiver, the player left as it is. True when it was taken (sent,
        or refused by a check the user answered); False for the player.

        Asked by the playback path after its own checks (a recording, the
        VPN guard); a cast's own come here: the source's trusted
        certificate and the account's connections."""
        via = getattr(self, "_hs_cast_zap", None)
        if (kind == "live" and not catchup and item and item.get("stream_id") is not None
                and self._cast_runs() and callable(via)):
            took = via(url, title, icon_url, key, item)
            if took is not None:
                return bool(took)
        if kind in ("movie", "episode") and not catchup and item \
                and self._cast_runs():
            titled = getattr(self, "_hs_cast_title_plan", None)
            # The next episode of what the TV plays: its source's, switched
            # away from or not (playing_source).
            origin = playing_source.source_for(self, item)
            server = (titled(item, kind, *([origin] if origin else [])) if callable(titled) else None)
            if server is not None:
                return self._cast_title(url, title, icon_url, key, kind, item, server)
        viewer = getattr(self, "_hsw_viewer_direct", None)
        if (viewer and kind in ("live", "movie", "episode") and self._cast_runs()
                and viewer(playing_source.source_for(self, item) or self._conn_source())):
            self._show_toast(tr("hs_err_scope"), 6000)
            return True
        if kind in ("movie", "episode") and not catchup and item \
                and self._cast_runs():
            return self._cast_title(url, title, icon_url, key, kind, item)
        if (kind != "live" or catchup or not item
                or item.get("stream_id") is None or not self._cast_runs()):
            return False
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
        sid = item.get("stream_id")
        # The same two addresses the cast dialog takes: HLS for a receiver
        # that fetches it itself, the plain stream for the converter and
        # for a TV or Kodi, which play it as it is.
        waits = getattr(self, "_link_waits", None)
        try:
            if waits is not None and waits(partial(_live_hls, self, sid)) is not None:
                # Slow to get - a media server would open the channel once
                # more, a portal ask create_link - and theirs is the same
                # address whatever the format: the one the play path got.
                hls = url
            else:
                hls = self.client.live_url(sid, "m3u8") or url
        except Exception as e:
            log.debug("cast: no HLS address for the channel (%s)", e)
            hls = url
        # A row of the lists: the source in use's (another source's channel
        # has no row here, and plays in the player).
        src = self._cast_source_of()
        if (not self._cast_pin_ok(hls, url, source_id=src)
                or not self._conn_ok_cast(url, source_id=src)):
            return True
        kodi = self._kodi_plain_ask(device) if self._cast_is_kodi(device) else "send"
        if not kodi:
            return True                 # its login not sent: the TV left as it is
        self._cast_route_from(src)
        # The one on the TV ends as it would here: a film keeps its point,
        # its scrobbles end, failover may try again.
        self._save_cast_position()
        self._failover_leave(url, key)
        self._trakt_stop_current()
        self._simkl_stop_current()
        self._ms_leave()
        if old.get("sid") is not None and old.get("item"):
            self._prev_live_item = old["item"]
            self._prev_live_from = (old["item"], str(old.get("source_id") or ""), None, old.get("title"))
        self._cast_drop_feed()
        self._cast_release_buffer()         # the last channel's buffer
        self._cast_ctx = {
            "source_id": src,
            "sid": sid,
            "archive": bool(item.get("tv_archive")
                            and not getattr(self.client,
                                            "archive_by_programme", False)),
            "title": title, "group": None, "key": key, "item": item,
            "history": getattr(self, "history", None),
            "kind": "live", "row_url": hls, "row_source": url,
            "url": hls, "source": url, "codecs": [], "height": 0, "fps": 0.0,
            "audio": None, "subs": None, "duration": 0.0, "tracks": {},
            "_zap_pending": True,       # picked, not sent yet
            "_kodi_https": kodi == "https",
        }
        # Play after Stop, the media keys and the phone go on from here.
        self._last_playback = {"url": url, "title": title,
                               "icon_url": icon_url, "key": key,
                               "kind": "live", "item": item,
                               "series_ctx": None}
        playing_source.keep(self, src)
        log.info("cast: zapping %s to %s", device, for_log(title))
        self._set_status(tr("cast_starting", name=device))
        # The strip says the new channel at once: History, the reporters.
        self.show_cast_strip(device, title)
        self._cast_zap_send()
        return True

    def _cast_title(self, url: str, title: str, icon_url, key, kind: str,
                    item, server: Any = None) -> bool:
        """A film or an episode picked while a cast runs: to the same
        receiver, from its resume point, as a local start would - the
        scrobbles, a media server's report, History, the episode queue.
        *server*: through the paired home server (mw_home_cast's
        TitlePlan) - its address comes as the server casts it."""
        timer = getattr(self, "_preview_timer", None)
        if timer is not None:
            timer.stop()
        device = self._cast_device
        origin = playing_source.source_for(self, item)
        src = self._cast_source_of(origin)
        if server is None and (not self._cast_pin_ok(url, source_id=src)
                               or not self._conn_ok_cast(url, source_id=src)):
            return True
        old = self._cast_ctx or {}
        if old.get("key") == key and old.get("kind") == kind:
            log.info("cast: that title is on %s already", device)
            return True
        kodi = self._kodi_plain_ask(device) if self._cast_is_kodi(device) else "send"
        if not kodi:
            return True                 # its login not sent: the TV left as it is
        # Where it starts asked before the one on the TV is left: Cancel
        # leaves the TV as it is.
        start = self._resume_offset(key, kind, item)
        if start is None:
            return True
        self._cast_route_from(src, outside=server is not None)
        self._save_cast_position()
        self._failover_leave(url, key)
        self._trakt_stop_current()
        self._simkl_stop_current()
        self._ms_leave()
        if old.get("sid") is not None and old.get("item"):
            self._prev_live_item = old["item"]
            self._prev_live_from = (old["item"], str(old.get("source_id") or ""), None, old.get("title"))
        self._cast_drop_feed()
        self._cast_release_buffer()
        rkind = self._CAST_RESUME_KIND.get(kind)
        audio, subs = self._cast_title_tracks(kind, key, device)
        self._cast_ctx = {
            "source_id": src,
            "sid": None, "archive": False, "title": title,
            "group": self._RESUME_GROUP.get(rkind or ""), "key": key,
            "resume": old.get("resume") if origin else getattr(self, "resume", None),
            "history": old.get("history") if origin else getattr(self, "history", None),
            "series_ctx": self.series_ctx if kind == "episode" else None,
            "item": item, "kind": kind, "row_url": url, "row_source": url,
            "url": url, "source": url, "codecs": [], "height": 0, "fps": 0.0,
            "audio": audio, "subs": subs, "duration": 0.0, "tracks": {},
            "start": float(start or 0.0),
            "_zap_pending": True,
            "_kodi_https": kodi == "https",
        }
        if server is not None:
            self._cast_ctx.update(server=server, url="", source="", row_url="", row_source="")
        self._last_playback = {"url": url, "title": title,
                               "icon_url": icon_url, "key": key,
                               "kind": kind, "item": item,
                               "series_ctx": (self.series_ctx
                                              if kind == "episode" else None)}
        playing_source.keep(self, src)
        if kind == "episode":
            # The queue the next episode comes from, as a local start keeps.
            queue = getattr(self, "_ep_queue_override", None)
            idx = getattr(self, "_ep_index_override", -1)
            self._ep_queue_override, self._ep_index_override = None, -1
            if queue is None and self.series_ctx:
                queue = [e for e in (self.all_items or [])
                         if not e.get("_header")]
                idx = next((i for i, e in enumerate(queue)
                            if e is item or self._item_key(e) == key), -1)
            self._last_playback["ep_queue"] = queue or []
            self._last_playback["ep_index"] = idx
        # Asked of this playback, as a start here is: a title that began
        # in private viewing is not told when it is sent again after it.
        self._watch_accounts_start(kind, key, item)
        self._ms_started(url, key, kind, item, float(start or 0.0), cast=True)
        log.info("cast: %s to %s, from %d s", for_log(title), device,
                 int(start or 0))
        self._set_status(tr("cast_starting", name=device))
        self.show_cast_strip(device, title)
        self._cast_zap_send()
        return True

    def _cast_title_tracks(self, kind: str, key, device) -> tuple:
        """The sound track (and subtitle) remembered for this title, as
        the cast takes them: a Chromecast or an Apple TV through the
        converter, a TV or a Kodi neither (it plays the stream as it is).
        The default sound track is no choice - it keeps a cast
        native."""
        if self._cast_plays_as_is(device):
            return None, None
        pref = self._cast_title_pref(kind, key)
        aid, sid = pref.get("aid"), pref.get("sid")
        audio = ({"index": int(aid) - 1}
                 if isinstance(aid, int) and int(aid) > 1 else None)
        subs = ({"index": int(sid) - 1}
                if isinstance(sid, int) and int(sid) > 0 else None)
        return audio, subs

    def _cast_title_pref(self, kind, key) -> dict:
        """The tracks picked for a title, or for its series: aid and sid as
        the player's menu files them (main_window._on_track_selected)."""
        from .mw_subtitles import title_preference
        prefs = self._track_prefs()
        source = self._cast_source_of()
        pref = title_preference(self, prefs, kind, key, source)
        if not isinstance(pref, dict) and kind == "episode":
            sid = (self.series_ctx or {}).get("series_id")
            if sid is not None:
                pref = title_preference(self, prefs, "series", sid, source)
        return pref if isinstance(pref, dict) else {}

    def _cast_zap_send(self) -> None:
        """Send the channel the cast should show, unless one is on its way:
        then the newest goes once that one is in (two at once would race
        on the receiver, its converter and the account's one connection)."""
        if self._cast_zap_busy:
            return
        ctx, device = self._cast_ctx or {}, self._cast_device
        # Through the home server the address comes as the server casts it.
        if not device or not ctx.pop("_zap_pending", False) \
                or not (ctx.get("url") or ctx.get("server") is not None):
            return
        self._cast_zap_busy = True
        self._cast_zap_sent = self._cast_zap_gen
        # A converter feeding the old channel lets go of its connection
        # first, and the provider is given a moment to notice.
        settle = bool(self.cast.bridged())
        run_async(self.pool, self._cast_zap_work, self._cast_zap_done,
                  self._cast_zap_failed, device, ctx, self._cast_quality(),
                  settle, self._cast_zap_gen)

    def _cast_zap_work(self, device: str, ctx: dict, quality: str,
                       settle: bool, gen: int) -> int:
        """Off the window's thread: the receiver's own cast call, to the
        device it is on (AirPlay swaps the item in the player it has)."""
        if gen != self._cast_zap_gen:
            raise LocalizedError("cast_stopped")
        if ctx.get("server") is not None:
            # On the home server's connection to the channel or the title,
            # in place of the server's cast the TV reads (mw_home_cast).
            self._hs_cast_zap_open(device, ctx, gen)
            settle = False
        else:
            drop = getattr(self, "_hs_cast_drop", None)
            if callable(drop):
                drop()          # the server's cast the TV read, gone first
        if ctx.pop("_kodi_https", False):
            self._cast_kodi_https(device)       # "Use HTTPS": tried first
        audio, subs = ctx.get("audio"), ctx.get("subs")
        duration = float(ctx.get("duration") or 0.0)
        if ctx.get("kind") in ("movie", "episode") \
                and not self._cast_on_airplay() \
                and not self._cast_plays_as_is(device):
            # A Chromecast is told the film's length (it is what lets the
            # strip move within it), and a remembered subtitle needs its
            # kind - from one look into the stream, once the converter of
            # the last one has let go of the account's connection.
            if settle:
                self.cast.bridge.stop()
                time.sleep(1.5)
                settle = False
            from ..providers import cast_picture
            from ..providers.cast_bridge import BITMAP_SUBS, probe_tracks
            try:
                found = probe_tracks(ctx.get("source") or ctx["url"]) or {}
            except Exception as e:
                log.info("cast: could not look into the title (%s)", e)
                found = {}
            duration = float(found.get("duration") or duration or 0.0)
            ctx["duration"] = duration
            ctx["tracks"] = {"audio": found.get("audio") or [],
                             "subtitle": found.get("subtitle") or []}
            def listed(kind, track):
                return next((t for t in found.get(kind) or []
                             if t.get("index") == track.get("index")), None) if track else None

            if subs is not None:
                subs = listed("subtitle", subs)
                if subs is not None and subs.get("codec") in BITMAP_SUBS and not cast_picture.ready():
                    # Remembered, not asked for now: no reason to refuse the film.
                    log.info("cast: the remembered subtitle is a picture - left out")
                    subs = None
                ctx["subs"] = subs
            audio = ctx["audio"] = listed("audio", audio) or audio
            if audio is None or subs is None:
                first = self._cast_begins_with(ctx, found)
                audio, subs = audio or first[0], subs or first[1]
                ctx.update(audio=audio, subs=subs)
        elif self._cast_on_airplay() and ctx.get("kind") in ("movie", "episode"):
            # Chosen by its receiver's own look into the title: the account
            # has one connection, and the film's kind is needed there too.
            subs = {"index": None, "choose": lambda found: self._cast_begins_with(ctx, found)}
        if gen != self._cast_zap_gen:
            raise LocalizedError("cast_stopped")
        self.cast.cast(device, ctx["url"], ctx.get("title") or "dopeIPTV",
                       [], audio, subs, float(ctx.get("start") or 0.0),
                       duration, settle, ctx.get("source"),
                       quality, 0, 0.0, dvr=bool(ctx.get("archive")))
        carried = getattr(self.cast, "carried", None)
        if self._cast_on_airplay() and callable(carried):
            # Its receiver looks into the stream itself: what it found is
            # what the strip's menu offers.
            got = carried()
            if got:
                ctx["subs"] = got.get("subs")
                ctx["audio"] = got.get("audio") or ctx.get("audio")
                ctx["tracks"] = got.get("tracks") or ctx.get("tracks") or {}
        return gen

    def _cast_zap_next(self) -> int:
        """After one went: when it was sent (the cast's generation), and
        the channel picked meanwhile, if any, on its way now."""
        gen = -1 if self._cast_zap_sent is None else self._cast_zap_sent
        self._cast_zap_busy, self._cast_zap_sent = False, None
        self._cast_zap_send()
        return gen

    def _cast_zap_done(self, _gen) -> None:
        gen = self._cast_zap_next()
        if self._cast_zap_busy:
            return                      # a newer channel is on its way
        if gen == self._cast_zap_gen and self._cast_device:
            device, ctx = self._cast_device, self._cast_ctx or {}
            self._set_status(tr("cast_casting_to", name=device))
            self.show_cast_strip(device, ctx.get("title") or "")
            return
        self._cast_went(gen)            # stopped while it was on its way

    def _cast_zap_failed(self, msg: str) -> None:
        gen = self._cast_zap_next()
        if self._cast_zap_busy or not self._cast_device \
                or gen != self._cast_zap_gen:
            return
        self._error(tr("cast_failed", msg=msg))
        if getattr(self.cast, "active", None) is None:
            self.show_cast_strip(None)          # the receiver let go of it

    def _cast_began(self, ctx: dict) -> None:
        """What a cast shows is what is watched: the reporters (events,
        Discord) hear of it as of a play here, so a zap on the cast moves
        them on as a local zap does. Statistics count the player only."""
        key, kind = ctx.get("key"), ctx.get("kind")
        if key is None or not kind:
            return
        privacy.playback_started(kind, key)
        note_titles(ctx)
        self._cast_hooked = True
        title, item = ctx.get("title") or "", ctx.get("item")
        for name in ("_events_started", "_discord_started"):
            hook = getattr(self, name, None)
            if callable(hook):
                hook(key, title, item, kind, False)

    def _cast_hooks_end(self) -> None:
        if not self._cast_hooked:
            return
        self._cast_hooked = False
        privacy.playback_stopped()
        for name in ("_events_stopped", "_discord_stopped"):
            hook = getattr(self, name, None)
            if callable(hook):
                hook()

    def show_cast_strip(self, device: str | None, title: str = "") -> None:
        """Show - or take down - the "Casting to X" strip above the player.

        Casting stops local playback (the receiver pulls the stream itself),
        so the player pane goes black and without this nothing anywhere says
        that anything is happening at all. The cast dialog calls it when a
        cast starts, fails or is stopped.
        """
        self._cast_device = device
        self._cast_shown_at = time.monotonic()
        ctx = getattr(self, "_cast_ctx", None) or {}
        if not device:
            # The cast is over: a channel still on its way is not sent, and
            # whoever heard of it hears it stopped.
            self._cast_zap_gen += 1
            self._cast_hooks_end()
            self._cast_drop_feed(ending=True)
            self._cast_release_buffer()
            end = getattr(self, "_hs_cast_end", None)
            if callable(end):
                end()                   # the home server's cast, if any
        elif not self._cast_takes_feed(device) or self._cast_on_airplay():
            # A TV or a Kodi took the address as it is: no pieces read here,
            # and the rewind buffer (this computer's loopback) is no use to it.
            # An Apple TV plays the channel live (_cast_can_go_back).
            # What it reads of the buffer is live (_cast_reserve_feed).
            if ctx.get("feed") is not None and not getattr(ctx["feed"], "live", False):
                self._cast_drop_feed(ending=True)
                ctx["archive_from"] = None
            self._cast_release_buffer(ctx)
        elif ctx.get("buffer") is not None and not self._cast_converts():
            # No converter here: the buffer kept beside the cast cannot reach it.
            self._cast_release_buffer(ctx)
        self._cast_key = ctx.get("key") if device else None
        self._cast_group = ctx.get("group") if device else None
        if self._cast_group is None and device:
            # A live channel has no resume group, but it still has a row -
            # and a station its own.
            self._cast_group = ("live" if ctx.get("sid") is not None
                                else self._CAST_GROUP_OF.get(ctx.get("kind") or ""))
            self._cast_key = ctx.get("key")
        for name in ("listw", "grid"):
            view = getattr(self, name, None)
            try:
                view.viewport().update()
            except AttributeError:
                pass
        # Every list and place marks what the TV plays, as "On TV".
        marks = getattr(self, "_cast_marks_changed", None)
        if callable(marks):
            marks()
        bar = getattr(self, "cast_bar", None)
        if bar is None:
            return
        # Shown only where pausing works. A film the receiver fetched itself
        # holds its place; a broadcast can be held only while the converter
        # is recording it. A channel that ended up going straight to the
        # receiver has neither, and a button that cannot do what it says is
        # worse than no button.
        self.cast_bar_pause.setVisible(
            bool(device) and (not ctx.get("sid") or self.cast.bridged()))
        self.cast_bar_ts.setVisible(bool(device) and self._cast_can_go_back())
        airplay_btn = getattr(self, "cast_bar_airplay", None)
        if airplay_btn is not None:
            airplay_btn.setVisible(bool(device) and self._cast_on_airplay())
        self._cast_tracks_shown(device)
        if not device:
            self._cast_tick.stop()
            bar.hide()
            return
        skips = getattr(self, "_cast_skips_shown", None)
        if callable(skips):
            skips()
        # A different thing is being cast now: how far behind live the last
        # one was is not about this one. Left standing, a channel paused for
        # ten minutes made the next cast open ten minutes behind itself.
        #
        # Marked in the context rather than reset on every call, because this
        # runs again for a track change and for going back to live - and both
        # of those are in the middle of managing this very counter. Only
        # starting something new builds a new context, so the mark is gone.
        if not ctx.get("_counted"):
            ctx["_counted"] = True
            self._cast_behind = 0.0
            self._cast_paused_at = self._cast_sought_at = None
            self._cast_began(ctx)
        self.cast_bar_pause.set_glyph(
            "play" if getattr(self, "_cast_paused_at", None) is not None else "pause")
        # The player pane goes with it. Casting stops local playback - the
        # receiver pulls the stream itself, and on a one-connection account
        # two readers is one too many - so what is left behind is a black
        # rectangle with a toolbar under it that controls nothing. The strip
        # above it is what is playing now.
        #
        # Not shown again from here: when the cast ends nothing is playing
        # locally either, and every path that starts playback shows the
        # player itself.
        pl = getattr(self, "player", None)
        # Its card is in the main window: a pop-out (a cast started from a
        # list while it was out) is not left standing empty over it.
        leave = getattr(self, "_exit_popout_if_active", None)
        if callable(leave):
            leave()
        if pl is not None and pl.isVisible():
            pl.hide()
        self._record_cast_history()
        self.cast_bar_title.setText(title or "")
        self.cast_bar_title.setVisible(bool(title))
        # The picture, what is on, the TV's name (mw_cast_watch).
        fill = getattr(self, "_cast_card_fill", None)
        if callable(fill):
            fill(title)
        self._show_cast_progress()
        self._show_cast_label()
        self._show_cast_volume()
        bar.show()
        sync = getattr(bar, "sync", None)
        if callable(sync):
            sync()

    def _show_cast_label(self) -> None:
        """Which TV it plays on, on the card - and how it goes there: the
        receiver's state, an Apple TV still to be picked (mw_cast_watch)."""
        device = self._cast_device
        if not device:
            return
        self.cast_bar_lbl.setText(device)
        state = getattr(self, "_cast_card_state", None)
        if callable(state):
            state()

    def _cast_airplay_window(self) -> None:
        """The strip's AirPlay button: the AirPlay window back."""
        show = getattr(self, "_airplay_show_window", None)
        if callable(show):
            show()

    def _history_extra(self, kind: str, item, title: str,
                       series: dict | None = None) -> dict | None:
        """What a History row needs beyond its address, for this kind.

        For a live channel, its stream_id and archive depth, so a later replay
        from History still has timeshift and catch-up available - and, as
        for a film, its category: the parental lock leaves a locked one's
        row out wherever History is shown (the lists' rule, _lock_filter).

        For an episode, its series - so a replay from History (or Home's
        Recently viewed) resumes as an EPISODE, lands in the series' episode
        list and resolves the series' poster. Without it the row degraded to a
        context-less "movie": restarted from zero, duplicated in History (the
        kind mismatch broke the dedup) and posterless. Same slim snapshot the
        resume store keeps.
        """
        if kind == "live" and item is not None:
            return {"stream_id": item.get("stream_id"),
                    "num": item.get("num"),
                    "category_id": item.get("category_id"),
                    "tv_archive": item.get("tv_archive"),
                    "tv_archive_duration": item.get("tv_archive_duration")}
        if kind == "movie" and item is not None:
            return {"category_id": item.get("category_id")}
        if kind == "local" and item is not None:
            return {k: item.get(k)
                    for k in ("_year", "_filename", "_clean_title", "_path")
                    if item.get(k)}
        if kind != "episode":
            return None
        # *series*: the episode's own, kept with it (a cast's); else the
        # one it plays under now.
        sctx = (series if series is not None else self.series_ctx) or {}
        if sctx.get("series_id") is None:
            return None
        slim = {k: sctx.get(k)
                for k in ("series_id", "name", "title", "cover",
                          "stream_icon", "category_id", "_tmdb_id")
                if sctx.get(k) is not None}
        sname = sctx.get("name") or sctx.get("title")
        extra = {"_series_ctx": slim, "_series_title": sname}
        # Store the row as "Series · S1 E2 · Title" so History and Mine say
        # WHICH show the episode belongs to - a bare "S01 E01" told the user
        # nothing - and the series once: the episode's words as the window's
        # title has them (_episode_words), never the provider's "Show -
        # S01E02" or a Continue watching row's "Show · " again after it.
        if sname:
            try:
                _series, label = self._episode_words(title, item, sctx)
            except Exception:
                from ..core.series_view import without_series
                label = without_series(title, str(sname))
            extra["name"] = f"{sname} · {label}" if label else str(sname)
        return extra

    def _record_cast_history(self) -> None:
        """A cast is a play, and belongs in History like any other.

        Nothing else recorded it. Every other route into playback goes through
        _start_playback, which a cast deliberately does not - the stream never
        touches this machine - so an evening's television watched on the TV
        left no trace at all, and could not be picked up again from History
        the way anything played here can.
        """
        ctx = getattr(self, "_cast_ctx", None) or {}
        it = ctx.get("item") or {}
        # The row's own address, not the one currently on the receiver: an
        # archive resume replaces that with a timeshift URL good for minutes.
        url, key, kind = ctx.get("row_url"), ctx.get("key"), ctx.get("kind")
        if not url or key is None or not kind:
            return
        # The History of the profile that started the cast: the receiver
        # says it plays a few seconds on, perhaps after a switch.
        store = ctx.get("history")
        if store is None:
            store = self.history
        store.add(url, ctx.get("title") or "",
                         it.get("stream_icon") or it.get("cover"), key, kind,
                         extra=self._history_extra(kind, it,
                                                   ctx.get("title") or "",
                                                   ctx.get("series_ctx")))

    def manage_cast(self) -> None:
        """Reopen the cast panel on the session that is already running.

        Same dialog, but it starts nothing and changes nothing by itself:
        the device list is the remembered one (discovery disconnects every
        device to start again, which is the last thing a running cast needs),
        the tracks are the ones playing, and casting from here picks up where
        the TV has got to rather than at the beginning.
        """
        ctx = self._cast_ctx or {}
        if not ctx.get("url"):
            # Nothing recorded to reopen on. Better the ordinary panel than
            # one that would cast an empty address.
            log.info("cast: no address recorded for the running cast")
            return
        url, source = ctx.get("url") or "", ctx.get("source")
        if cast_feed.is_loopback(url) or cast_feed.is_loopback(source or ""):
            # A cast out of the rewind buffer: its pieces are the feed's, and
            # another device picked here is given the channel's own address,
            # never this computer's loopback one.
            url = ctx.get("row_url") or url
            source = ctx.get("row_source") or url
        CastDialog(self, url, ctx.get("title") or "",
                   self._local_codecs(), 0, self.cast.position(),
                   ctx.get("tracks") or {}, probe=False,
                   source=source, managing=True,
                   chosen=(ctx.get("audio"), ctx.get("subs")),
                   live=ctx.get("kind") == "live").exec()

    def _cast_on_airplay(self) -> bool:
        is_airplay = getattr(getattr(self, "cast", None), "is_airplay", None)
        return bool(callable(is_airplay)
                    and is_airplay(getattr(self, "_cast_device", None)))

    def _cast_volume(self, level: float) -> None:
        """Set the TV's volume. Off the UI thread: it is a message to a device
        on the network, and nothing here should wait for it. Not AirPlay's:
        the Apple TV's remote sets its volume (_show_cast_volume)."""
        if getattr(self.cast, "active", None) is None or self._cast_on_airplay():
            return
        self._cast_level = int(round(level * 100))
        if getattr(self, "_cast_muted", False) and level > 0:
            # Reaching for the volume while it is muted means you want to
            # hear it - leaving the mute on would make the slider do nothing.
            self._toggle_cast_mute()
        threading.Thread(target=self.cast.set_volume, args=(level,),
                         daemon=True).start()

    def _toggle_cast_mute(self) -> None:
        """Silence the TV, and say so on the slider.

        A slider still sitting at half while nothing comes out of the
        television is the control disagreeing with itself. It goes to zero
        with the mute and comes back to where it was when the sound does -
        the level itself is never changed, so unmuting needs no guess.
        """
        if getattr(self.cast, "active", None) is None or self._cast_on_airplay():
            return
        self._cast_muted = not getattr(self, "_cast_muted", False)
        if self._cast_muted:
            self._cast_level = self.cast_bar_vol.value()
        self.cast_bar_mute.set_glyph("muted" if self._cast_muted else "volume")
        # Without the guard the move would be read as someone setting the
        # volume to zero, which is a different thing and would lose the level.
        self.cast_bar_vol.blockSignals(True)
        self.cast_bar_vol.setValue(
            0 if self._cast_muted else getattr(self, "_cast_level", 50))
        self.cast_bar_vol.blockSignals(False)
        threading.Thread(target=self.cast.set_muted,
                         args=(self._cast_muted,), daemon=True).start()

    def _show_cast_volume(self) -> None:
        """Put the TV's own level on the slider, so it starts where the
        television actually is rather than where the app guessed.

        Not for AirPlay: AVPlayer's volume does nothing while the Apple TV
        plays the video - its own remote (or the TV) sets it - so the
        slider and the mute are not shown for it."""
        airplay = self._cast_on_airplay()
        self.cast_bar_vol.setVisible(not airplay)
        self.cast_bar_mute.setVisible(not airplay)
        if airplay:
            return
        try:
            level, muted = self.cast.volume()
        except Exception:
            return
        self._cast_muted = muted
        self._cast_level = int(round(level * 100))
        self.cast_bar_vol.blockSignals(True)
        self.cast_bar_vol.setValue(0 if muted else self._cast_level)
        self.cast_bar_vol.blockSignals(False)
        self.cast_bar_mute.set_glyph("muted" if muted else "volume")

    def _cast_tracks_menu(self) -> None:
        """Offer another audio track or subtitle while the cast runs.

        There is no switching a track in place - the stream is built again,
        from where the TV has got to, which is the difference between
        changing the subtitles and starting the film over.

        Every subtitle in the stream is offered: a text subtitle travels
        beside the picture as WebVTT.
        """
        ctx = self._cast_ctx or {}
        tracks = ctx.get("tracks") or {}
        audio = tracks.get("audio") or []
        subs = tracks.get("subtitle") or []
        # Kept for the test that opens this menu: how many subtitles were
        # actually offered, which is the thing that used to be filtered.
        self._last_menu_subs = len(subs)
        menu = QMenu(self)
        menu.addAction(tr("cast_title"), self.manage_cast)
        is_airplay = getattr(self.cast, "is_airplay", None)
        airplay = bool(callable(is_airplay) and is_airplay(self._cast_device))
        if airplay:
            # Closed, the AirPlay window (Apple's button) is one click
            # from here - the cast dialog closes as AirPlay starts.
            show = getattr(self, "_airplay_show_window", None)
            if callable(show):
                menu.addAction(tr("airplay_button"), show)
        elif self._cast_plays_as_is(self._cast_device):
            # A TV or a Kodi plays the stream as it is. Tracks and the
            # picture setting are the converter's.
            note = menu.addAction(tr("cast_kodi_note") if self._cast_is_kodi(self._cast_device)
                                  else tr("cast_dlna_note"))
            note.setEnabled(False)
            menu.exec(self.cast_bar_tracks.mapToGlobal(
                self.cast_bar_tracks.rect().bottomLeft()))
            return
        if not airplay or audio or subs:
            menu.addSeparator()
        cur_a = (ctx.get("audio") or {}).get("index")
        cur_s = (ctx.get("subs") or {}).get("index")

        def entry(parent, label, checked, chooser):
            act = parent.addAction(label)
            act.setCheckable(True)
            act.setChecked(checked)
            act.triggered.connect(chooser)

        if audio:
            am = submenu(menu, tr("cast_audio"))
            entry(am, tr("cast_track_default"), cur_a is None,
                  lambda: self._recast_with(None, ctx.get("subs")))
            for t in audio:
                entry(am, self._track_label(t), t["index"] == cur_a,
                      lambda _c=False, t=t: self._recast_with(t,
                                                              ctx.get("subs")))
        if subs:
            sm = submenu(menu, tr("cast_subtitles"))
            entry(sm, tr("cast_subs_off"), cur_s is None,
                  lambda: self._cast_subs_picked(None))
            for t in subs:
                entry(sm, self._track_label(t), t["index"] == cur_s,
                      lambda _c=False, t=t: self._cast_subs_picked(t))
        if airplay:
            # The Apple TV takes 4K and 60 frames: no picture setting.
            menu.exec(self.cast_bar_tracks.mapToGlobal(
                self.cast_bar_tracks.rect().bottomLeft()))
            return
        # The picture setting belongs here too. It is remembered per device,
        # so a channel that did need scaling leaves it set for everything
        # after it - and having to reopen the panel to put it back would be
        # the wrong place to keep it.
        current = self._cast_quality()
        # What the setting is doing to THIS stream. It is a ceiling, so an SD
        # or HD channel passes untouched while the ceiling still reads 720p -
        # and a menu that only shows the setting looks like it is scaling
        # everything.
        older = menu.addAction(
            tr("cast_older_device", name=self._cast_device or ""))
        older.setCheckable(True)
        older.setChecked(current != "original")
        older.triggered.connect(
            lambda on: self._set_cast_quality("older" if on else "original"))
        height = ctx.get("height") or 0
        fps = ctx.get("fps") or 0.0
        if height:
            from ..providers.chromecast import ChromecastManager as _CM
            adapted = _CM._needed_quality(current, height, fps) != "original"
            now = f"{height}p{fps:g}" if fps else f"{height}p"
            shown = menu.addAction(
                f"{now} → {_CM.quality_label(current, height, fps)}"
                if adapted else now)
            shown.setEnabled(False)
        menu.exec(self.cast_bar_tracks.mapToGlobal(
            self.cast_bar_tracks.rect().bottomLeft()))

    def _cast_send(self, work, done, failed) -> None:
        """*work* (a receiver's cast call) on the pool, counted as on its way
        while it runs: the watchdog judges nothing meanwhile (mw_cast_watch),
        and a stuck cast is never sent again beside it."""
        self._cast_going(True)
        self._cast_room_set()
        gen = self._cast_zap_gen
        ctx = getattr(self, "_cast_ctx", None)
        watch = getattr(self, "_cast_watch", None)
        if callable(watch):
            watch().new_stream()                # it has its time to start

        def wanted():
            if gen != self._cast_zap_gen:
                raise LocalizedError("cast_stopped")
            return work()

        def over(fn, ok, *a):
            self._cast_going(False)
            if not (self._cast_went(gen) if ok else gen == self._cast_zap_gen):
                return              # stopped, or something else is cast now
            if ok and isinstance(ctx, dict):
                ctx.pop("_recovering", None)      # it went: the watchdog judges it
            fn(*a)
            self._cast_private_again(ctx)
        run_async(self.pool, wanted, partial(over, done, True), partial(over, failed, False))

    def _cast_private_again(self, ctx) -> None:
        """Private viewing began while *ctx* was on its way: what it started
        is looked at now (_cast_private_on)."""
        if isinstance(ctx, dict) and ctx.pop("_private_check", False) \
                and not getattr(self, "_cast_inflight", 0):
            again = getattr(self, "_cast_private_on", None)
            if callable(again):
                again()

    def _cast_send_failed(self, msg: str) -> None:
        """A cast call that did not go: said - or, a stuck cast sent again,
        the watchdog's to answer (mw_cast_watch)."""
        again = getattr(self, "_cast_recover_failed", None)
        if callable(again) and again(msg):
            return
        if msg == tr("cast_stopped"):
            # A newer send took its place (Live while a seek was on its
            # way): nothing failed, the newer one is what the TV gets.
            log.info("cast: a send was replaced by a newer one")
            return
        (self._cast_ctx or {}).pop("_moving", None)
        self._error(tr("cast_failed", msg=msg))

    #: A title that stops this far from its end - and more than a twentieth
    #: of it - was not played out, when the converter broke off.
    CAST_SHORT_S = 120.0
    #: A TV that says nothing of the title for so long has left it.
    CAST_LEFT_S = 6.0

    def _cast_note_playing(self) -> None:
        """What the TV will not say afterwards: that it played, and how far."""
        ctx = self._cast_ctx or {}
        if (str(getattr(self.cast, "state", "") or "").startswith("PLAYING")
                and self._cast_arrived() and not getattr(self, "_cast_inflight", 0)):
            ctx["_has_played"], ctx["_tv_at"] = True, float(self.cast.position() or 0.0)
            ctx.pop("_broke", None)

    def _cast_broke_off(self) -> bool:
        """The TV played what there was of a title and says it is over, but
        the converter had broken off - the provider's connection lost, the
        disk or the room in memory full - far from the title's end: sent
        again from there as a stuck cast is (mw_cast_watch), its point kept.
        A length alone says nothing, the providers' are often wrong."""
        ctx = self._cast_ctx or {}
        if (not self._cast_device or ctx.get("sid") is not None
                or ctx.get("kind") in (None, "live", "radio")
                or not str(getattr(self.cast, "state", "") or "").startswith("IDLE/FINISHED")
                or not self._cast_arrived()):
            return False
        at, length = float(ctx.get("_tv_at") or 0.0), self._cast_length()
        if not ctx.get("_broke"):
            asked = getattr(self.cast.bridge, "broke_off", None) if self.cast.bridged() else None
            why = asked() if callable(asked) else ""
            if not why or length <= 0 or length - at <= max(self.CAST_SHORT_S, length / 20):
                return False
            ctx["_broke"] = True
            log.info("cast: the title stopped at %d s of %d, before its end (%s)", at, length, why)
            self._save_cast_position(at)
        watch = self._cast_watch()
        if watch.failed or self._cast_busy():
            return True
        if watch.tries >= watch.tries_max:
            watch.failed = True
            self._cast_gave_up(tr("cast_note_failed"))
            return True
        watch.tries += 1
        self._cast_recover(watch)
        return True

    def _cast_title_ended(self) -> bool:
        """An episode the receiver played to its end: its point and its
        scrobble end as at the player's end, and the next episode follows
        on the TV. True when that is under way."""
        ctx = self._cast_ctx or {}
        if (ctx.get("kind") == "episode" and ctx.get("_ended") and self._cast_device
                and "play" in (getattr(self, "_links_waiting", None) or {})):
            return True                 # the next one's address is on its way
        if (ctx.get("kind") != "episode" or ctx.get("_ended")
                or not self._cast_device
                or not str(getattr(self.cast, "state", "")
                           ).startswith("IDLE/FINISHED")
                or not self._cast_arrived()):
            return False
        ctx["_ended"] = True
        log.info("cast: the episode played to its end on %s",
                 self._cast_device)
        self._save_cast_position()
        self._trakt_stop_current()
        self._simkl_stop_current()
        self._ms_leave(ended=True)
        if not (self._autoplay_next_episode() and self._has_next_episode()):
            return False
        return bool(self._advance_to_next_episode())

    def _cast_tracks_shown(self, device: str | None) -> None:
        """Tracks and picture are the converter's: on a DLNA TV or a Kodi -
        and on an Apple TV with no track to choose - the button's menu held
        only the cast window, which has its own button beside it."""
        button = getattr(self, "cast_bar_tracks", None)
        if button is None:
            return
        held = (getattr(self, "_cast_ctx", None) or {}).get("tracks") or {}
        choice = bool(held.get("subtitle")) or len(held.get("audio") or []) > 1
        button.setVisible(bool(device) and (choice or not self._cast_on_airplay())
                          and not self._cast_plays_as_is(device))

    def _cast_plays_as_is(self, name: str | None) -> bool:
        """A DLNA TV or a Kodi: it plays the stream as it is."""
        as_is = (getattr(self.cast, "plays_as_is", None)
                 or getattr(self.cast, "is_dlna", None))
        return bool(callable(as_is) and as_is(name))

    def _cast_is_kodi(self, name: str | None) -> bool:
        is_kodi = getattr(self.cast, "is_kodi", None)
        return bool(callable(is_kodi) and is_kodi(name))

    def _cast_ended_there(self) -> bool:
        """The cast ended on the device itself - a Kodi stopped with its own
        remote, or playing something else now: the strip comes down, and
        the device is left alone (a stop would end what it plays now)."""
        ended = getattr(self.cast, "ended_elsewhere", None)
        played = getattr(self.cast, "played_out", None)
        if not self._cast_device or not self._cast_arrived():
            return False
        if callable(played) and played():
            # Played to its end on a Kodi: an episode's next one follows
            # (_cast_title_ended); of anything else this is the end.
            if (self._cast_ctx or {}).get("kind") == "episode":
                return False
            self.cast.leave()
        elif not (callable(ended) and ended()):
            return False
        log.info("cast: %s stopped by itself", self._cast_device)
        self._save_cast_position()
        self._cast_reports_end()
        self.show_cast_strip(None)
        return True

    def _cast_stopped_there(self) -> bool:
        """A title stopped on the TV with its own remote, before its end: a
        DLNA TV that stopped short of it (IDLE/STOPPED), a Chromecast told to
        stop by somebody else (IDLE/CANCELLED) or whose app was left - it
        says nothing of the title then. It ends the cast as Stop
        here does - how far it got kept, no next episode. A channel's card
        stays: its end and a dropped stream look the same."""
        ctx = self._cast_ctx or {}
        state = str(getattr(self.cast, "state", "") or "").upper()
        if state.startswith("PLAYING"):
            ctx["_has_played"] = True
        left = False
        there = getattr(self.cast, "connected", None)
        if state.startswith("UNKNOWN") and ctx.get("_has_played") and callable(there) and there() \
                and not getattr(self, "_cast_inflight", 0):
            left = time.monotonic() - ctx.setdefault("_left_since", time.monotonic()) >= self.CAST_LEFT_S
        else:
            ctx.pop("_left_since", None)
        if (not self._cast_device or ctx.get("sid") is not None
                or ctx.get("kind") in (None, "live", "radio")
                or not (left or state == "IDLE/STOPPED"
                        or state == "IDLE/CANCELLED" and ctx.get("_has_played"))
                or getattr(self, "_cast_zap_busy", False)
                or getattr(self, "_cast_inflight", 0)):
            return False
        self._end_cast("stopped on the device itself", *((ctx.get("_tv_at"),) if left else ()))
        return True

    def _show_cast_progress(self) -> None:
        """The cast's tick (and the card shown again): where the TV is, then
        how it goes - its state, a stall, the rows that show
        (mw_cast_watch)."""
        self._show_cast_position()
        after = getattr(self, "_cast_card_tick", None)
        if callable(after) and getattr(self, "_cast_device", None):
            after()

    def _show_cast_position(self) -> None:
        """Put the receiver's own position on the card.

        Hidden for a broadcast: there is no end to measure against, so a bar
        showing how far through it you are would be showing nothing.
        """
        bar = getattr(self, "cast_bar_seek", None)
        if bar is None:
            return
        if self._cast_ended_there():
            return
        lost = getattr(self.cast, "lost_subtitle", None)
        if callable(lost) and lost():
            ctx = self._cast_ctx or {}
            self._recast_with(ctx.get("audio"), ctx.get("subs"))
            return
        ts = getattr(self, "cast_bar_ts", None)
        if ts is not None:
            # The rewind buffer can come and go while the cast runs (the
            # pool lets one go for space), and the menu goes with it.
            ts.setVisible(bool(self._cast_device) and self._cast_can_go_back())
        span = self._cast_timeline()
        dur = self._cast_length()
        # A broadcast the converter is recording can be held even with no
        # catch-up behind it, and then there is no timeline to scrub - but
        # how far behind live it is still matters, and while it is paused
        # that counter is the only thing saying so.
        held = bool(self._cast_device) and dur <= 0 and self.cast.bridged()
        on = bool(self._cast_device) and (span is not None or dur > 0)
        bar.setVisible(on)
        self.cast_bar_time.setVisible(on or held)
        # The ticker runs for the whole of a cast, not only where there is a
        # bar to move: a timeshifted channel has no length, and is exactly
        # the thing that needs watching for the end of its playlist.
        if not self._cast_device:
            self._cast_tick.stop()
            bar.set_segments([])
            return
        if not self._cast_tick.isActive():
            self._cast_tick.start()
        self._show_cast_label()
        self._cast_note_playing()
        if self._cast_broke_off() or self._cast_title_ended() or self._cast_stopped_there():
            return
        self._cast_continue_archive()
        if span is not None:
            self._show_cast_timeline(*span)
            return
        # Not a broadcast, so nothing on the groove. The programme blocks were
        # only ever cleared when the cast ENDED, so casting a film straight
        # after a timeshifted channel left last night's evening drawn along a
        # bar that is now measuring a film.
        bar.set_segments([])
        if held:
            self._show_cast_edge(self._cast_moment().timestamp(), time.time())
            return
        self.cast_bar_live.setVisible(False)
        if not on:
            return
        pos = min(float(self.cast.position() or 0.0), dur)
        # Not while it is being dragged: the handle belongs to the hand
        # holding it until it is let go.
        # (dragging, not isSliderDown: the bar takes the mouse itself.) What
        # is said then is where it would land.
        if bar.dragging:
            pos = bar.value() / 1000 * dur
        else:
            bar.setValue(int(pos / dur * 1000))
        self.cast_bar_time.setStyleSheet("")
        self.cast_bar_time.setText(
            f"{self._fmt_hms(pos)} / {self._fmt_hms(dur)}")

    # How much of a channel's archive the strip's bar spans. The archive
    # itself can be a week deep, and a week across two hundred pixels is a
    # bar where every click is half an hour out. Longer jumps are what the
    # menu's "go back a day" is for; this is for finding your way around the
    # evening.
    CAST_TIMELINE_MIN = 360

    def _cast_timeline(self) -> tuple[float, float] | None:
        """The stretch of broadcast the bar spans, as (start, span) seconds -
        or None when what is playing is not a broadcast: the archive's depth
        and what the rewind buffer holds, whichever reaches further back."""
        ctx = self._cast_ctx or {}
        if not getattr(self, "_cast_device", None) or self._cast_on_airplay():
            return None
        now = time.time()
        widths = []
        if ctx.get("archive"):
            try:
                depth = self._effective_ts_minutes(ctx.get("item") or {}) or 0
            except Exception:
                depth = 0
            depth = min(depth, self.CAST_TIMELINE_MIN)
            if depth > 0:
                widths.append(depth * 60.0)
        held = (self._cast_buffer_span() if ctx.get("sid") is not None
                else None)
        if held is not None:
            widths.append(min(now - held[0], self.CAST_TIMELINE_MIN * 60.0))
        width = max(widths, default=0.0)
        if width < 1.0:
            return None
        return now - width, width

    def _cast_time_at(self, frac: float) -> str:
        """What is at *frac* of the way along the bar.

        A film says how far in it is. A broadcast says the time of day, and
        what was on then - which is the whole point of a timeshift bar, and
        is answered before you click rather than after.
        """
        span = self._cast_timeline()
        if span is not None:
            start, width = span
            when = start + frac * width
            label = time.strftime("%H:%M", time.localtime(when))
            prog = self._cast_programme_at(when)
            return f"{label} · {prog}" if prog else label
        dur = self._cast_length()
        return self._fmt_hms(frac * dur) if dur > 0 else ""

    def _cast_programme_at(self, when: float) -> str:
        ctx = self._cast_ctx or {}
        item = ctx.get("item")
        if item is None:
            return ""
        for p in self.xmltv.programmes_in(item, when - 1, when + 1) or []:
            if p["start_timestamp"] <= when < p["stop_timestamp"]:
                return p.get("title") or ""
        return ""

    def _show_cast_timeline(self, start: float, span: float) -> None:
        """The archive, drawn as the evening it is.

        A broadcast has no length to run a position bar against, so the strip
        used to show nothing for the very channels that can be moved around
        in most freely. What it spans instead is time itself: programme
        boundaries along the groove, the moment being shown as the handle,
        and how far behind live that is - which is also what says, without a
        word, that a channel is paused.
        """
        at = self._cast_moment().timestamp()
        now = time.time()
        segs = []
        for p in self.xmltv.programmes_in(
                self._cast_ctx.get("item") or {}, start, now) or []:
            a = max(0.0, (p["start_timestamp"] - start) / span)
            b = min(1.0, (p["stop_timestamp"] - start) / span)
            label = "%s–%s" % (
                time.strftime("%H:%M", time.localtime(p["start_timestamp"])),
                time.strftime("%H:%M", time.localtime(p["stop_timestamp"])))
            segs.append((a, b, p.get("title") or "", label))
        self.cast_bar_seek.set_segments(segs)
        if not self.cast_bar_seek.dragging:
            frac = max(0.0, min(1.0, (at - start) / span))
            self.cast_bar_seek.setValue(int(frac * 1000))
        self._show_cast_edge(at, now)

    def _show_cast_edge(self, at: float, now: float) -> None:
        """How far behind the broadcast the picture is, in the words the
        player already uses for it: a white dot at the live edge, a red
        counter behind it, and the red button back.

        Anything else asked the user to learn a second vocabulary for the
        same thing - and a grey "LIVE" that stayed put whether or not it was
        true taught them nothing at all.
        """
        behind = max(0.0, now - at)
        paused = getattr(self, "_cast_paused_at", None) is not None
        live = not paused and behind < 5
        held = "⏸ " if paused else ""
        if live:
            edge = "● " + tr("mv_live")
        elif paused and behind < 1:
            edge = "⏸ " + tr("player_paused")
        elif behind < 60:
            edge = f"{held}−{int(behind)}s"
        else:
            edge = f"{held}−{self._fmt_hms(behind)}"
        prog = self._cast_programme_at(at)
        self.cast_bar_time.setText(f"{edge} · {prog}" if prog else edge)
        # The card's own colours at the live edge; behind it the recording
        # red the player says it in.
        self.cast_bar_time.setStyleSheet(
            "" if live else f"color:{P['rec']}; font-weight:600;")
        self.cast_bar_live.setVisible(not live)

    def _cast_seek_released(self) -> None:
        span = self._cast_timeline()
        if span is not None:
            start, width = span
            at = start + self.cast_bar_seek.value() / 1000 * width
            self._cast_to_moment(datetime.fromtimestamp(at))
            return
        dur = self._cast_length()
        if dur > 0:
            self._cast_seek(self.cast_bar_seek.value() / 1000 * dur)

    def _cast_seek(self, to: float) -> None:
        """Move to *to* seconds into what is playing on the TV.

        A file the receiver fetched itself it can seek on its own. What the
        converter serves it cannot: that is a pipe with no length and no
        index, so moving inside it means building the stream again from the
        new point - which is what the converter is already good at, and the
        same thing changing a subtitle does.
        """
        log.info("cast: moving to %s", self._fmt_hms(to))
        ctx = self._cast_ctx or {}
        # A playlist can be seeked where a single long response cannot: every
        # segment is still there and named, so the receiver jumps within it
        # by itself. Rebuilding the stream for that started the film over,
        # which is what dragging the bar appeared to do.
        # A playlist can be seeked, but only into what has been made. The
        # converter runs a little ahead of the picture and no further, so a
        # jump forward lands at the end of what exists - which on the
        # television looks like it moved on by a minute and stopped. Going
        # BACK is free, because those segments are all still there.
        playlist = getattr(getattr(self.cast, "bridge", None), "hls", False)
        # And a playlist begun part way into the film holds nothing before
        # that.
        if playlist:
            first, last = self.cast.holds()
            if not first <= to <= last:
                playlist = False        # rebuild from there instead
        if self.cast.bridged() and not playlist:
            self._recast_with(ctx.get("audio"), ctx.get("subs"), start=to)
        else:
            # A Chromecast plays on from there; another kind may stay paused,
            # and what it does then is seen (mw_cast_watch._cast_seek_seen).
            if getattr(self.cast, "seek_plays", lambda: False)():
                self._cast_plays_on()
            elif getattr(self, "_cast_paused_at", None) is not None:
                self._cast_sought_at = time.monotonic()
            threading.Thread(target=lambda: self.cast.seek(to),
                             daemon=True).start()

    def _cast_quality_key(self) -> str:
        return f"cast_quality_{self._cast_device or ''}"

    def _cast_quality(self) -> str:
        # Through the normaliser: a device set before the question became one
        # checkbox is still remembered as "720p30", which is no longer an
        # answer that exists.
        from ..providers.cast_bridge import normalise_quality
        return normalise_quality(
            str(self.settings.value(self._cast_quality_key(), "original")
                or "original"))

    def _set_cast_quality(self, key: str) -> None:
        """Change what this device is allowed, and show it straight away."""
        if key == self._cast_quality():
            return
        self.settings.setValue(self._cast_quality_key(), key)
        log.info("cast: %s is now set to %s", self._cast_device, key)
        ctx = self._cast_ctx or {}
        self._recast_with(ctx.get("audio"), ctx.get("subs"))

    @staticmethod
    def _track_label(t: dict) -> str:
        bits = [b for b in (t.get("lang"), t.get("title")) if b]
        bits.append(t.get("codec") or "?")
        return " · ".join(bits)

    def _cast_private_on(self) -> None:
        """Private viewing turned on during a cast whose converter works on
        the disk (providers/cast_bridge, airplay_bridge): sent again the way
        a stuck cast is - the converter's run before goes first, and the new
        one keeps its work in memory out of a disk's reach, or refuses and
        the send says why (cast_err_private_memory). A cast the TV fetches
        itself writes nothing here and goes on as it is."""
        if not getattr(self, "_cast_device", None):
            return
        ctx = getattr(self, "_cast_ctx", None)
        if not isinstance(ctx, dict):
            return
        if self._cast_busy():
            # A send on its way may start a run on the disk: the converter's
            # own watch ends it within a second (cast_bridge._watch), and
            # this is asked again as soon as the send is done (_cast_send).
            ctx["_private_check"] = True
            return
        bridge = getattr(getattr(self, "cast", None), "bridge", None)
        on_disk = getattr(bridge, "on_disk", None)
        try:
            disk = bool(callable(on_disk) and on_disk()) or bool(getattr(bridge, "private_stopped", False))
        except Exception:
            log.debug("cast: the converter's folder not known", exc_info=True)
            return
        if not disk:
            return
        log.info("private viewing: the cast's converter worked on the disk - sent again")
        self._cast_restart(ctx)
        # A refusal is said, never tried again by the watchdog.
        ctx.pop("_recovering", None)

    def _cast_subs_picked(self, track) -> None:
        """A subtitle picked for the TV, or None for none: this cast's from
        now on, and its language the next one's."""
        ctx = self._cast_ctx or {}
        self._cast_remember_subs(ctx, track)
        show = getattr(self.cast, "show_subtitle", None)
        if callable(show) and show(track):
            log.info("cast: another subtitle, the picture plays on")
            ctx["subs"] = track
            return
        self._recast_with(ctx.get("audio"), track)

    def _cast_remember_subs(self, ctx: dict, track) -> None:
        if ctx.get("kind") in ("movie", "episode") and not privacy.playback_private(
                ctx.get("kind"), ctx.get("key")):
            from ..providers import cast_choice
            cast_choice.remember(self.settings, track)

    def _cast_begins_with(self, ctx: dict | None, found: dict) -> tuple:
        """The sound and the subtitle a film goes to the TV with when none
        was picked in the cast window: those remembered for the title, else
        the person's languages (providers/cast_choice.py)."""
        from ..providers import cast_choice
        ctx = ctx or {}
        if ctx.get("kind") not in ("movie", "episode"):
            return None, None
        audio, subs = found.get("audio") or [], found.get("subtitle") or []
        kept = self._cast_title_pref(ctx.get("kind"), ctx.get("key"))

        def own(tracks, name):
            tid = kept.get(name)
            return next((t for t in tracks if isinstance(tid, int) and t.get("index") == tid - 1), None)

        sound = own(audio, "aid") if "aid" in kept else cast_choice.sound(self.settings, audio)
        if kept.get("sid") in ("no", 0, False):
            return sound, None              # turned off for this very title
        return sound, own(subs, "sid") or cast_choice.subtitle(self.settings, subs)

    def _recast_with(self, audio, subs, start: float | None = None,
                     settle: bool = False) -> None:
        """Cast the same title again with different tracks, from where the TV
        is now - or from *start*, when it is being moved somewhere else.
        *settle*: the converter of the stream on the TV goes first, and the
        provider is given a moment (a stuck cast sent again)."""
        ctx, device = self._cast_ctx or {}, self._cast_device
        url = ctx.get("url")
        if not device or not url:
            return
        more: dict = {}
        at = self.cast.position() if start is None else start
        ctx.update(audio=audio, subs=subs)
        feed = self._cast_feed()
        if feed is not None and getattr(feed, "live", False):
            # At live from the rewind buffer: from there again with another
            # sound; a subtitle is in the provider's own stream alone, which
            # is asked for once the buffer has let go of the connection.
            new = self._cast_reserve_feed(ctx, subs)
            self._cast_drop_feed()
            ctx["feed"], settle, more = new, settle or new is None, {"feed": new} if new is not None else {}
        elif feed is not None:
            # The pieces again, from the moment on the TV, with the track.
            when = self._cast_moment()
            self._cast_plays_on()
            self._cast_from_moment(when)
            return
        # Sent again it plays, whatever it was before.
        self._cast_plays_on()
        log.info("cast: switching tracks and picking up at %d s", at)
        title = ctx.get("title") or "dopeIPTV"
        self._cast_send(
            lambda: self.cast.cast(device, url, title, self._local_codecs(),
                                   audio, subs, at,
                                   ctx.get("duration") or 0.0,
                                   settle, ctx.get("source"),
                                   self._cast_quality(),
                                   ctx.get("height") or 0,
                                   ctx.get("fps") or 0.0,
                                   # A channel with an archive stays
                                   # recorded here. Changing the audio track
                                   # is no reason to lose the pause button.
                                   dvr=bool(ctx.get("archive")), **more),
            lambda _n: self.show_cast_strip(device, title),
            self._cast_send_failed)

    def _cast_plays_on(self) -> None:
        """A paused cast plays again: the button and the card say so."""
        if getattr(self, "_cast_paused_at", None) is None:
            return
        # However long that was, the picture is now that much further
        # behind the broadcast, and stays there.
        self._cast_behind = getattr(self, "_cast_behind", 0.0) + (
            datetime.now() - self._cast_paused_at).total_seconds()
        self._cast_paused_at = self._cast_sought_at = None
        self.cast_bar_pause.set_glyph("pause")
        getattr(self, "_cast_card_state", lambda: None)()

    def _toggle_cast_pause(self) -> None:
        """Hold the picture on the TV, and let it go again.

        One mechanism, for a film and for a broadcast alike: the receiver
        stops, and whatever is feeding it waits. A film the receiver fetched
        itself holds its own place. A broadcast is coming through the
        converter, which goes on recording into its spool while the
        television sits still - so play carries on at the very next frame.

        Nothing is asked of the provider either way. Buying the missing
        minutes back from its catch-up afterwards is what eight rounds of
        this foundered on, and the button is not offered at all where that
        would be the only way to answer it.
        """
        if self._cast_paused_at is not None:
            self._cast_plays_on()
            threading.Thread(target=self.cast.resume, daemon=True).start()
            return
        self._cast_paused_at, self._cast_sought_at = datetime.now(), None
        self.cast_bar_pause.set_glyph("play")
        getattr(self, "_cast_card_state", lambda: None)()
        self._cast_room_set()
        threading.Thread(target=self.cast.pause, daemon=True).start()

    def _cast_room_set(self) -> None:
        """However much room the user has allowed for a pause: said to the
        converters as a cast is sent, paused, or the setting changed."""
        set_room = getattr(self.cast, "set_room", None)
        if callable(set_room):
            set_room(self.settings.value("cast_pause_gb", 4.5))

    def _save_cast_position(self, at: float | None = None) -> None:
        """Keep the point the TV reached (*at*, where it says nothing of it
        any more), so it resumes there next time.

        The receiver is the only thing that knows where the film has got to,
        and it stops knowing the moment the cast ends - so this has to happen
        before anything is torn down.
        """
        ctx = getattr(self, "_cast_ctx", None) or {}
        group, key = ctx.get("group"), ctx.get("key")
        if not group or key is None:
            return
        if not self._cast_arrived():
            return              # where the TV is says nothing of this one yet
        pos, dur = self.cast.position() if at is None else at, self._cast_length()
        # Under a minute in, the store treats a position as "at the start" and
        # DROPS whatever was saved before. A cast that had barely begun would
        # therefore wipe the resume point the film already had - so a position
        # too small to be worth keeping is a reason to leave the store alone,
        # not to write to it.
        if pos <= 60 or dur <= 0:
            return
        if privacy.playback_private(ctx.get("kind") or "", key):
            return      # private at some point: private to its end (core/privacy)
        log.info("cast: keeping the position, %d s into %d", pos, dur)
        store = ctx.get("resume")
        if store is None:
            store = self.resume
        store.record(group, key, pos, dur, item=ctx.get("item"))

    def _end_cast(self, why: str, at: float | None = None) -> None:
        """Stop a running cast and take the strip down; *at*: how far it got,
        where the TV does not say any more.

        Stopping talks to the receiver over the network, so it runs off the UI
        thread: nothing here - least of all starting playback - may wait for a
        TV to answer.
        """
        cc = getattr(self, "cast", None)
        if cc is not None and getattr(cc, "active", None) is not None:
            self._save_cast_position(*(() if at is None else (at,)))
        if getattr(self, "_cast_device", None):
            self._cast_reports_end()
        # One still on its way ends too: it would come up over whatever is
        # asked for now, and play on with nothing here to stop it.
        going = bool(getattr(self, "_cast_inflight", 0) or self._cast_zap_busy)
        self.show_cast_strip(None)
        cancel = getattr(cc, "cancel", None)
        if going and callable(cancel):
            log.info("cast: not wanted any more while it was starting - %s", why)
            cancel()
        if cc is None or getattr(cc, "active", None) is None:
            return
        log.info("cast: stopping - %s", why)
        self._cast_tell_stop(cc)

    def _cast_reports_end(self) -> None:
        """The watch accounts and a media server told where the TV got to."""
        self._trakt_stop_current()
        self._simkl_stop_current()
        self._ms_leave()

    def add_kodi(self, parent, current: str | None = None) -> str | None:
        """The cast panel's "Add Kodi…": a Kodi's address and its web
        server's login, checked before it is kept. Opened on a listed Kodi,
        it changes that one (or forgets it). Returns the name it now has in
        the device list, "" when it was forgotten, None when nothing changed."""
        kodi = getattr(self.cast, "kodi", None)
        if kodi is None:
            return None
        # Its login over plain http is asked about before it is first sent.
        d = _KodiAddDialog(parent, kodi, current, self.pool,
                           ask=lambda address: self._kodi_plain_ask("Kodi", address))
        if d.exec() != QDialog.DialogCode.Accepted:
            return None
        return d.result_label

    def add_cast_device(self, parent, current: str | None = None) -> str | None:
        """The cast panel's "Add a device by address…": a Chromecast, a TV
        or a Kodi the search does not reach (another part of a network split
        in VLANs), found out at its address before it is kept. Opened on one
        added that way, it can forget it. The name it has in the device list,
        "" when it was forgotten, None when nothing changed."""
        hub = getattr(self, "cast", None)
        if hub is None or not callable(getattr(hub, "add_by_address", None)):
            return None
        d = _AddressDialog(parent, hub, current, self.pool)
        if d.exec() != QDialog.DialogCode.Accepted:
            return None
        return d.result_label

    def _cast_added_card(self, c, nerd_link) -> None:
        """Settings > Casting: the devices added by address - Chromecasts
        and TVs (cast_added_devices) and Kodis (kodi_devices) - each with
        Remove; and, while Nerd is on, the way to the other networks it
        searches. Adding is in the cast window, where the device is tried."""
        from ..providers import kodi as kodi_mod
        hub = getattr(self, "cast", None)
        kinds = {"chromecast": "Chromecast", "dlna": tr("cast_addr_kind_dlna")}
        rows: list[tuple[str, str, str, str]] = []
        stored = getattr(hub, "stored", None)
        for d in (stored() if callable(stored) else []):
            rows.append((d.name, f"{kinds.get(d.kind, d.kind)} · {d.address}", "cast", d.key))
        for k in kodi_mod.load_devices(self.settings):
            rows.append((k.name, f"Kodi · {k.address}", "kodi", k.address))
        gone: set[str] = set()
        none = c.note(tr("set_cast_added_none"))
        none_row = c.rows[-1][0]
        c.shown_if(none_row, lambda: len(gone) == len(rows))

        def forget(kind: str, key: str) -> None:
            if kind == "cast" and hub is not None:
                hub.forget_added(key)
            elif kind == "kodi":
                mgr = getattr(hub, "kodi", None)
                label = next((n for n, d in (getattr(mgr, "devices", None) or {}).items()
                              if d.address == key), None)
                if mgr is not None and label is not None:
                    mgr.forget(label)
                else:
                    kodi_mod.save_devices(self.settings, [
                        d for d in kodi_mod.load_devices(self.settings) if d.address != key])
            gone.add(kind + ":" + key)
            c.refresh()
        for name, hint, kind, key in rows:
            btn = QPushButton(tr("cast_addr_remove"))
            btn.clicked.connect(lambda _c=False, kind=kind, key=key: forget(kind, key))
            row = c.row(name, btn, hint, search=f"{hint} {tr('cast_add_by_address')}")
            c.shown_if(row, lambda kind=kind, key=key: kind + ":" + key not in gone)
        none.setWordWrap(True)
        nerd_link(c, "set_link_cast_net", [tr("nerd_card_lan")], "net")

    def stop_local_playback_for_cast(self) -> bool:
        """Free the local stream when a cast starts. The Chromecast pulls the
        URL itself (one connection from the device), so on a single-connection
        account leaving the embedded player running too would be a second
        connection the provider refuses. Called by the cast dialog on a
        successful cast. Returns whether anything was actually stopped, so
        the caller can let the provider notice before asking for the stream
        again - these panels keep counting a session for a few seconds after
        the socket closes."""
        p = getattr(self, "player", None)
        if p is not None and getattr(p, "current_url", None):
            try:
                # A channel read through the paired home server: let go
                # there at once, not after its grace (mw_home_watch).
                hand = getattr(self, "_hsw_hand_over", None)
                # Music beside it stays beside it (mw_side_music).
                moving = getattr(self, "_sm_stop_moving", None)
                stop = partial(moving, p.stop) if callable(moving) else p.stop
                if callable(hand):
                    hand(stop)
                else:
                    stop()
                return True
            except Exception:
                pass
        return False
