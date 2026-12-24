"""The paired server in the idle player and the source menu, joining live TV and changing
the server window's channel. All requests go through the paired TLS link.
Only Join follows changes, and only while that same play still owns the
player. A follower never starts a new provider stream.
"""
from __future__ import annotations

import re
import time
from typing import Any, Callable

from PyQt6 import sip
from PyQt6.QtCore import QTimer

from ..core.log import log
from ..i18n import tr
from .mw_home_controls import _HomeControlsMixin


def _dead(p: Any) -> bool:
    """Whether the server no longer takes the pairing *p* (server_link.dead)."""
    if p is None:
        return False
    from ..core import server_link
    return server_link.dead(p)


#: How long an idle-looking window that would not take a Play is left
#: alone for its source while it stays as it was (its version): what it
#: plays is not this device's to see, or its lists show another source.
WINDOW_AGAIN_S = 120.0

#: How long the picture's corner says that the server changed what it plays
#: under this computer's follow, and how long after this computer's own
#: Play on the server computer the change it made is not said again there.
SWITCHED_MS = 4000
OWN_SAID_S = 10.0
#: A joined film's own last seconds: the server's window idle within
#: them reached the end a moment before this computer, it was not stopped.
ENDING_S = 30.0
#: How far short of the place asked a joined film's own seek must land
#: before the reason is said - a step within what it holds says nothing.
SEEK_SHORT_S = 3.0
#: A channel of the server's window that gave no picture here (its
#: provider sent the server none) is joined again by itself no sooner than
#: this after the try - the server's own Retry-After.
DOWN_RETRY_S = 10.0
#: The paired server reached by no way at all - nothing connected, a server
#: switched off or out of reach from away: for so long after, a play here
#: does not wait for it again - it starts at once and the server is asked
#: behind it (``_hs_check_account``). Each such ask, and the activity poll,
#: says it again; any answer forgets it.
UNMADE_S = 120.0
#: A reconnect whose account check got no answer is asked again, this often
#: and this many times (two minutes): a server that restarts is back by then.
ACCOUNT_AGAIN_MS = 5_000
ACCOUNT_TRIES = 24
#: How long a play's account check waits for a server that is there and busy.
ACCOUNT_PATIENT_S = 12.0
#: Past UNMADE_S, while no way reached the server the last time it was
#: asked: a play waits this long for its answer at most, then plays here as
#: the answer "no way" would have had it - the ask going on behind it.
ACCOUNT_QUICK_MS = 3000
#: The server's window changed to what this computer picked: its loading
#: indicator left to the join or play that comes next, which takes it over
#: or puts up its own - gone after this long if neither did.
SWITCH_WAIT_MS = 8000


def _same_title(a: Any, b: Any) -> bool:
    """Two rows of the server's window that are one film or episode - a
    provider's title in another buffer of its own is still that title."""
    if a.media != b.media:
        return False
    if a.media_id or b.media_id:
        return ((a.media_source, a.media_id, a.series_id)
                == (b.media_source, b.media_id, b.series_id))
    return (a.name, a.programme) == (b.name, b.programme)


def _viewers(ch: Any, *, standalone: bool = False) -> str:
    names = list(ch.devices)
    if ch.shared:
        server = tr("hsw_h_server")
        names.append(server.capitalize() if standalone and not names else server)
    if ch.viewers > len(ch.devices):
        names.append(tr("hsw_h_taken"))
    return tr("onb_list_sep").join(names)


def _broadcasts(st: Any) -> tuple:
    return tuple(ch for ch in st.channels if ch.name and ch.stream and not ch.private
                 and (ch.viewers or ch.shared)) if st else ()


def watching_words(ch: Any) -> str:
    if ch.private:
        return tr("hs_status_private")
    who = _viewers(ch)
    return tr("hsw_h_channel", device=who, channel=ch.name) if ch.name else who


def _menu_text(text: str) -> str:
    return text.replace("&", "&&")


class _HomeActivityMixin(_HomeControlsMixin):
    _hs_card: Any = None
    #: (source, stream, name) of the broadcast whose logo the card was last
    #: asked for - asked once a broadcast, not every refresh.
    _hs_card_logo_key: tuple | None = None
    _hs_activity_timer: QTimer | None = None
    _hs_activity_rows: tuple = ()
    _hs_activity_index = 0
    _hs_activity_busy = False
    _hs_activity_online = False
    _hs_window_idle = False
    #: (the pairing, the source, the window's version, until when): an idle
    #: start it refused - ordinary Play is this computer's own meanwhile.
    _hs_window_busy: tuple = ()
    _hs_own_said = 0.0          # when this computer's own change there was last said
    _hs_accounts: tuple | None = None
    _hs_account_pending: tuple | None = None
    _hs_account_tries = 0       # a reconnect's asks in a row that got no answer
    _hs_live_link: tuple | None = None      # the play mapped to its account there
    #: When the last ask of the paired server found no way to it at all (the
    #: account check's, the activity poll's), on time.monotonic(); None once
    #: it answered (``_hs_reached``).
    _hs_unmade_at: float | None = None
    _hs_activity_context: tuple = ()
    _hs_hidden_player = False
    _hs_changing_player = False

    _hs_follow_timer: QTimer | None = None
    _hs_follow_busy = False
    _hs_follow_context: tuple = ()
    _hs_movie_follow: tuple = ()
    _hs_movie_failed = False
    _hs_seek_busy = False
    #: (the joined film's address, seconds): the place asked while a seek
    #: was on its way to the server - the newest alone is sent after it.
    _hs_seek_next: tuple = ()
    #: The pairing whose server knows no seek (an older one): not asked again.
    _hs_seek_none: Any = None
    _hs_menu_play: tuple = ()
    _hs_here_item: dict | None = None

    def _hs_activity_allowed(self, p: Any) -> bool:
        return bool(p and p.may("watch") and not p.kids and not self._profile_locked()
                    and self._hsw_titles_ok())

    def _hs_account_key(self, p: Any, local: str) -> tuple | None:
        from ..core import connections, server_link as sl
        store = getattr(self, "playlist_store", None)
        if (not local or not store or not p or not p.may("watch")
                or (p.may("control") and not sl.watch_here(self.settings)) or self._offline()):
            return None
        tag = connections.account_tag(store.get(local), p.token)
        return (p, self._hsw_stamp()[1:], local, tag) if tag else None

    def _hs_reached(self, err: Any = None) -> None:
        """What an ask of the paired server found of the way to it: no way
        at all (*err* a LinkError UNREACHABLE whose connection was never
        made) remembered for UNMADE_S; an answer (*err* None) or anything
        it said back forgets it. Any other failure leaves it as it was."""
        from ..core import server_link as sl
        if err is None:
            self._hs_unmade_at = None
            self._hs_keep_moved()
        elif isinstance(err, sl.LinkError):
            if err.code == sl.UNREACHABLE and err.detail == sl.UNMADE:
                self._hs_unmade_at = time.monotonic()
            elif err.detail != sl.UNMADE:
                self._hs_unmade_at = None

    @staticmethod
    def _hs_failed_words(err: Any = None, other: str = "hs_screen_failed") -> str:
        """What a command the server did not carry out is said as: to pair
        again where that is what helps (mw_home_server.pair_again_words),
        else the string *other*."""
        from .mw_home_server import pair_again_words
        return pair_again_words(err) or tr(other)

    def _hs_unmade_fresh(self) -> bool:
        at = self._hs_unmade_at
        return at is not None and time.monotonic() - at <= UNMADE_S

    def _hs_check_account(self, p: Any, resume: Callable[[], None] | None = None,
                          unavailable: Callable[[], None] | None = None,
                          title: str | None = None, reconnect: bool = False,
                          icon: str = "") -> bool:
        """Resolve separately added playlists before treating a matching
        channel as a shared account. A late reply cannot change another play.
        A play waiting for the answer (*resume*) shows the loading indicator
        meanwhile under *title* with the picture at *icon* (None: the list's
        preview, nothing shown).
        *unavailable* plays here where no way reaches the server: at once
        while it did not answer of late (UNMADE_S), after ACCOUNT_QUICK_MS
        at most while it did not answer the last time - a server switched
        off, or one out of reach from away, is not waited for at every
        channel."""
        from ..core import server_link as sl
        local = self._conn_source()
        key = self._hs_account_key(p, local)
        cache = self._hs_accounts
        if not key or (cache and cache[0] == key and time.monotonic() < cache[1]):
            return False
        if not resume and key == self._hs_account_pending:
            return False
        unmade = sl.LinkError(sl.UNREACHABLE, detail=sl.UNMADE)
        if (resume and unavailable and self._hs_unmade_fresh()
                and self._hs_can_play_off_server(p, unmade)):
            # No way reached the server a moment ago: played here at once, as
            # its answer would have had it - and asked again behind it, so a
            # server that is back is known by the next play.
            log.info("home server: no way to it of late - played here at once, asked behind it")
            self._hs_check_account(p)
            unavailable()
            return True
        quick = bool(resume and unavailable and self._hs_unmade_at is not None)
        if resume:
            menu = self._hs_menu_play
            active = menu and menu[:2] == (p, self._hsw_stamp())
            self._hsw_gen += 1
            if active:
                self._hs_menu_play = (p, self._hsw_stamp(), *menu[2:])
            # Refreshing a login must not drop a joined movie just because
            # the next click came after the account cache expired.
            if self._hs_movie_follow and self._hs_media_current():
                self._hs_movie_follow = (p, self._hsw_stamp(), *self._hs_movie_follow[2:])
        self._hs_account_pending = key
        stamp = self._hsw_stamp()
        shown = bool(resume and title is not None)
        if shown:
            self._hsw_wait_title(str(title), reconnect, stamp, icon)
        over = [False]          # the play went on without the answer

        if not reconnect:
            self._hs_account_tries = 0

        def again() -> None:
            if (resume and self._hsw_same(stamp) and self._conn_source() == local
                    and self._stoppable()):
                go_on()

        def go_on() -> None:
            if reconnect:
                # Still the app's reconnect: it asks no question.
                self._reconnect_key = getattr(self, "_playing_key", None)
            if resume:
                resume()

        def done(result: Any, err: Any = None) -> None:
            self._hs_reached(None if result is not None else err)
            if result is not None:
                self._hs_account_tries = 0
            if self._hs_account_pending is key:
                self._hs_account_pending = None
            try:
                if over[0]:
                    return              # played here already: only the way to it noted
                over[0] = True
                if (not self._hsw_same(stamp) or self._conn_source() != local
                        or self._hs_account_key(self._hs_paired(), local) != key):
                    return
                if result is None:
                    if unavailable and self._hs_can_play_off_server(p, err):
                        unavailable()
                    elif resume and reconnect and getattr(err, "code", "") == sl.GONE:
                        self._hsw_reconnect_over(self._hs_failed_words(err))
                    elif resume and reconnect and getattr(err, "code", "") in (
                            sl.UNREACHABLE, sl.BUSY) and self._hs_account_tries < ACCOUNT_TRIES:
                        # The server is on its way back up, or its computer
                        # busy: the channel is asked for again, as a held
                        # reconnect is - never left standing.
                        self._hs_account_tries += 1
                        self._set_status(tr("hsw_unanswered_status"), error=True)
                        QTimer.singleShot(ACCOUNT_AGAIN_MS, again)
                    elif resume:
                        self._hsw_say(self._hs_failed_words(
                            err, "hsw_unanswered_status" if getattr(err, "code", "")
                            in (sl.UNREACHABLE, sl.BUSY) else "hsw_not_played"), False)
                    return
                self._hs_accounts = (key, time.monotonic() + 60, *result)
                if self._hs_activity_context:
                    self._hs_activity_draw()
                go_on()
            finally:
                if shown:
                    # Nothing took the indicator over (a play, another wait): gone.
                    self._hsw_wait_hide(stamp)

        if quick and unavailable is not None:
            go_here = unavailable

            def no_answer() -> None:
                if over[0] or not self._hsw_same(stamp) or self._conn_source() != local:
                    return
                if not self._hs_can_play_off_server(p, unmade):
                    return              # its answer waited for, as ever
                over[0] = True
                log.info("home server: no answer within %d ms, none the last time either - "
                         "played here, asked on behind it", ACCOUNT_QUICK_MS)
                go_here()

            QTimer.singleShot(ACCOUNT_QUICK_MS, no_answer)
        def ask() -> Any:
            """A server that is there and busy waited for a while."""
            until = time.monotonic() + ACCOUNT_PATIENT_S
            while True:
                try:
                    return sl.match_live_account(p, key[-1])
                except sl.LinkError as e:
                    busy = e.code == sl.BUSY or (e.code == sl.UNREACHABLE and e.detail == sl.SILENT)
                    if (not resume or not busy or time.monotonic() >= until
                            or self._hsw_gen != stamp[0]):
                        raise
                time.sleep(0.7)
        self._hsw_job(ask, done, lambda e: done(None, e))
        return True

    def _hs_can_play_off_server(self, p: Any, err: Any) -> bool:
        """Only when no route connected and nothing of the server's plays
        or is on its way here - a channel picked, the app's own reconnect of
        what played here, the archive, the list's preview. A lost reply, an
        active stream of the server's or a denied request cannot qualify."""
        from ..core import server_link as sl
        if isinstance(err, sl.LinkError) and err.gone:
            # Its program is not running: nothing of it plays here either,
            # whatever was on the screen when it went.
            return bool(self._hs_activity_allowed(p)
                        and not self._offline())
        return bool(isinstance(err, sl.LinkError) and err.code == sl.UNREACHABLE
                    and err.detail == sl.UNMADE and self._hs_activity_allowed(p)
                    and not self._hsw_cur and not self._hs_movie_follow and not self._hs_menu_play
                    and not self._hs_wait_host and not self._hs_activity_rows
                    # One it was never told of (sid "") is nothing of its.
                    and not (self._hsw_direct and self._hsw_direct.sid)
                    and not self._hs_switch_pending()
                    and not self._hs_screen_busy and not self._offline())

    def _hs_account_sources(self, local: str) -> tuple[set, set]:
        cache = self._hs_accounts
        if cache and cache[0] == self._hs_account_key(self._hs_paired(), local):
            return cache[2], cache[3]
        return set(), set()

    def _hs_live_source(self, local: str) -> str:
        """Map playback to the server's account ID only for this client
        and profile. Never rewrite a playlist, recording or account login."""
        known, matches = self._hs_account_sources(local)
        link = getattr(self, "_hs_live_link", None)
        if link and link[:3] != (self._hs_paired(), self._hsw_stamp()[1:], local):
            link = None
        if matches:
            if link and link[3] in matches:
                return link[3]
            if local in matches:
                return local
            return next((row.source for row in self._hs_activity_rows
                         if row.source in matches and row.follow == "host"), min(matches))
        if local in known:
            return ""
        if link:
            return local if link[3] in known else link[3]
        return local

    def _hs_join_source(self, p: Any) -> str:
        from ..core import server_link as sl
        if not (self._hs_activity_allowed(p) and self.player
                and (sl.watch_here(self.settings) or not p.may("control"))):
            return ""
        source = self._hs_live_source(self._conn_source())
        return source if source in self._hs_served() else ""

    def _hs_can_join(self, p: Any, ch: Any, *, watch: bool | None = None) -> bool:
        from ..core import server_link as sl
        if getattr(ch, "media", ""):
            return bool(self._hs_activity_allowed(p) and self.player and not self._offline()
                        and not ch.private and ch.joinable and ch.stream and ch.fmt)
        if (not self._hs_activity_allowed(p) or self.player is None or self._offline()
                or (p.may("control") and not (sl.watch_here(self.settings) if watch is None else watch))
                or ch.private or not ch.joinable or not ch.stream or not ch.source):
            return False
        local = self._conn_source()
        served = self._hs_served()
        known, matches = self._hs_account_sources(local)
        if ch.source in known:
            return ch.source in matches and ch.source in served
        return bool(local and ch.source in served and (local == ch.source or local not in served))

    def _hs_match_live(self, p: Any, ch: Any, rows: dict) -> bool:
        """A separately added copy can have a different local source ID.
        For an explicit join, require both the visible stream ID and title.
        The server still checks the exact broadcast under its stream lock."""
        from ..core import server_link as sl
        local = self._conn_source()
        row = rows.get(ch.stream)
        if not row or not self._hs_can_join(p, ch):
            return False
        if local != ch.source:
            name = sl.text(row.get("name"))
            if not name or name.casefold() != ch.name.casefold():
                return False
        return True

    def _hs_say_switched(self, p: Any, row: Any, name: str) -> None:
        """The server changed what it plays under this computer's follow:
        said where a typed channel number shows - the picture's corner, in
        full screen and the pop-out too; a note where no picture is up -,
        in the words the card has for it. Never for the change this
        computer just asked for itself (the menu's Play on the server
        computer says its own), nor over a number being typed."""
        if not name or getattr(self, "_chan_buffer", ""):
            return
        menu = self._hs_menu_play
        if menu and menu[0] == p and time.monotonic() - self._hs_own_said < OWN_SAID_S:
            media, stream, series = menu[3]
            if row.media:
                own = row.media == media and (row.media_id == stream
                                              or bool(series and row.series_id == series))
            else:
                own = not media and (row.source, row.stream) == (menu[2], stream)
            if own:
                return
        self._chan_entry_show(tr("hsw_h_channel", device=p.name, channel=name), SWITCHED_MS)

    def _hs_join_channel(self, p: Any, ch: Any, current: Callable[[], bool],
                         before: Callable[[], None] | None = None, *, automatic: bool = False,
                         after_join: str = "", switched: bool = False) -> None:
        """Resolve again through this profile's visible rows after every change.
        *switched*: the server's window changed to it under a follow - said
        as it is played (``_hs_say_switched``)."""
        if getattr(ch, "media", ""):
            if not automatic and not after_join and self._hs_can_join(p, ch):
                self._hs_join_media(p, ch, current, before)
            return
        if ch.private or not ch.joinable or not ch.source or not ch.stream:
            return

        def found(rows: dict) -> None:
            if not current() or self._hs_paired() != p:
                return
            row = rows.get(ch.stream)
            if not self._hs_match_live(p, ch, rows):
                if automatic:
                    self._hs_follow_stop()
                self._hsw_wait_hide()
                self._show_toast(tr("hsw_not_played"), 5000)
                return
            self._hs_live_link = (p, self._hsw_stamp()[1:], self._conn_source(), ch.source)
            if before is not None:
                before()
            item = dict(row, _hs_join=(p.sid, ch.source, ch.stream))
            if ch.follow:
                item["_hs_follow"] = ch.follow
            # Match the exact local action. A playlist row, history entry
            # or reconnect cannot grant permission to control the host.
            self._hs_next_action = (item, p, self._hsw_stamp()[1:], after_join) if after_join else None
            if switched:
                self._hs_say_switched(p, ch, str(row.get("name") or ""))
            self.play_live_channel(item)
        self._hsw_shown(self._conn_source(), found)

    def _hs_join_media(self, p: Any, ch: Any, current: Callable[[], bool],
                       before: Callable[[], None] | None) -> None:
        """Only the current window's buffer or an authorised library file.
        Ask again for the position before starting, including from Settings."""
        from ..core import server_link as sl
        stamp = self._hsw_stamp()

        def done(st: Any) -> None:
            if not self._hsw_same(stamp) or self._hs_paired() != p or not current():
                return
            row = next((r for r in st.channels if r.media == ch.media
                        and r.stream == ch.stream and r.fmt == ch.fmt), None) if st else None
            if row is None or not self._hs_can_join(p, row):
                self._show_toast(tr("hsw_not_played"), 5000)
                return
            self._hs_play_media(p, row, before)

        self._hsw_job(lambda: sl.activity(p), done, lambda _e: done(None))

    def _hs_play_media(self, p: Any, row: Any, before: Callable[[], None] | None = None, *,
                       switched: bool = False) -> None:
        """A fresh, authorised snapshot. Never open a provider URL here.
        *switched*: as ``_hs_join_channel``'s."""
        try:
            relay = self._hs_relay_for(p)
            url = (relay.library_url if row.stream.startswith("l_") else relay.url)(row.stream, row.fmt)
            if row.fmt == "mkv" and row.stream.startswith("m_") and row.indexed:
                url += "?indexed=1"
        except OSError:
            self._hs_follow_stop()
            self._show_toast(tr("hsw_not_played"), 5000)
            return
        if before is not None:
            before()
        name = " · ".join(filter(None, (row.name, row.programme)))
        if switched:
            self._hs_say_switched(p, row, name)
        self._start_playback(url, name, None, None, "recording", record=False,
                             start_at=row.position, to_cast=False)
        self._hs_hold_relay()
        if self.player and self.player.current_url == url:
            self._hs_follow_stop()
            self._hs_movie_follow = (p, self._hsw_stamp(), url, row)
            self.player.joined_seek_hook = self._hs_movie_seek
            if row.media_id:
                self._hs_check_account(p)
            self._hs_follow_poll()
        self._hs_media_started(p, url, name, row)

    def _hs_movie_save(self) -> None:
        """Only a matching Xtream account owns these catalogue ids. Never
        store the short-lived relay URL or change the server's playhead."""
        from ..core import privacy
        p, stamp, url, row = self._hs_movie_follow
        if (not row.media_id or not self.player or self.player.current_url != url
                or stamp[1:] != self._hsw_stamp()[1:] or self._hs_paired() != p
                or privacy.playback_private("recording", None)
                or row.media_source not in self._hs_account_sources(self._conn_source())[1]):
            return
        pos, duration = self.player.playback_position(), self.player.playback_duration()
        if not (duration > 0 and 0 < pos <= duration):
            return
        episode = row.media == "episode"
        item = {"id" if episode else "stream_id": row.media_id,
                "container_extension": row.fmt, "name": row.programme or row.name}
        ctx = {"name": row.name, "series_id": row.series_id} if episode else None
        self.resume.record("episode" if episode else "vod", row.media_id,
                           pos, duration, item=item, series_ctx=ctx)

    def _hs_movie_seek(self, seconds: float, held: Any) -> bool:
        """(the player's ``joined_seek_hook``) A seek in the film or episode
        joined from the server's window. Its copy here holds only what the
        window read, so with control the window's own player is moved -
        everyone following follows it, this computer too (True: the player
        waits for that seek). Without control, or with a server that knows
        no seek, the player moves within what it holds (False) and a seek
        that lands short says why, where a typed channel number shows."""
        follow, p = self._hs_movie_follow, self.player
        if not follow or p is None or p.current_url != follow[2] or not self._hs_media_current():
            return False
        paired, row = follow[0], follow[3]
        if (paired.may("control") and not paired.kids and row.stream.startswith("m_")
                and paired != self._hs_seek_none and not self._offline()):
            self._hs_seek_send(follow[2], seconds)
            return True
        if held is None or abs(held.clamp(seconds) - seconds) > SEEK_SHORT_S:
            self._hs_seek_say_short(paired)
        return False

    def _hs_seek_say_short(self, paired: Any) -> None:
        if not getattr(self, "_chan_buffer", ""):
            self._chan_entry_show(tr("hs_seek_server", name=paired.name), SWITCHED_MS)

    def _hs_seek_send(self, url: str, seconds: float, say: bool = True) -> None:
        """One seek at a time on its way to the server; a place asked
        meanwhile waits, the newest alone. The place asked for shows in the
        picture's corner, once, as a typed channel number does."""
        from ..core import server_link as sl
        from ..media.seek_slider import _format_time
        follow = self._hs_movie_follow
        if not follow or follow[2] != url:
            return
        if say and not getattr(self, "_chan_buffer", ""):
            self._chan_entry_show(_format_time(seconds), SWITCHED_MS)
        if self._hs_seek_busy:
            self._hs_seek_next = (url, seconds)
            return
        self._hs_seek_busy = True
        paired, ident = follow[0], follow[3].stream

        def after() -> None:
            self._hs_seek_busy = False
            waiting, self._hs_seek_next = self._hs_seek_next, ()
            if waiting:
                self._hs_seek_send(*waiting, say=False)

        def failed(error: Any) -> None:
            code = getattr(error, "code", "")
            log.info("home server: the film was not moved there (%s)", code or type(error).__name__)
            if code == sl.NOT_FOUND:
                self._hs_seek_none = paired
            now, p = self._hs_movie_follow, self.player
            if (code != sl.CONFLICT and not self._hs_seek_next and now and now[2] == url
                    and p is not None and p.current_url == url):
                # The server did not take it: within what this copy holds.
                went = p.seek_joined_here(seconds)
                if went is None or abs(went - seconds) > SEEK_SHORT_S:
                    self._hs_seek_say_short(paired)
            after()

        self._hsw_job(lambda: sl.seek_on_host(paired, ident, seconds), lambda _got: after(), failed)

    def _hs_movie_ending(self) -> bool:
        """The joined film or episode is in its own last ``ENDING_S``, or
        held on its last frame: the server's window reaching the end a
        moment before this computer does is no Stop. The picture is left to
        end by itself - its watched mark with it - and the follow is kept
        for what the server plays next."""
        p = self.player
        if p is None:
            return False
        if getattr(p, "_eof_seen", False):
            return True
        try:
            pos, length = float(p.playback_position()), float(p.playback_duration())
        except (TypeError, ValueError):
            return False
        return length > 0 and 0 <= length - pos <= ENDING_S

    def _hs_movie_check(self) -> None:
        """Follow a change of provider buffer or an explicit seek, never clock drift.
        A late answer must not take over a different play, even of the same URL."""
        from ..core import server_link as sl
        follow = self._hs_movie_follow
        p, stamp, url, previous = follow

        def current() -> bool:
            return bool(self._hsw_same(stamp) and follow is self._hs_movie_follow
                        and self.player and self.player.current_url == url
                        and self._hs_paired() == p and self._hs_activity_allowed(p))

        if not current():
            self._hs_follow_stop()
            return
        if self._hs_follow_busy or self._hs_screen_busy or self._offline():
            return

        def done(row: Any) -> None:
            self._hs_follow_busy = False
            if not current() or self._hs_screen_busy:
                return
            if row is None:
                if self._hs_movie_ending():
                    return      # its own last seconds: left to end by itself
                self._hs_wait_after_stop(p)
                return
            if self._hs_movie_failed and row.stream == previous.stream:
                # The host still has the failed buffer. Offer a fresh Join
                # without looping or testing an unrelated provider URL.
                self._hsw_back_to_activity()
                return
            if not self._hs_can_join(p, row):
                return
            if not row.media:
                self._hs_join_channel(p, row, current, automatic=True, switched=True)
            elif row.stream != previous.stream:
                self._hs_play_media(p, row, switched=not _same_title(row, previous))
            elif row.seek > previous.seek and row.fmt == previous.fmt:
                self._hs_movie_follow = (p, stamp, url, row)
                self.player.follow_movie_seek(row.position)

        self._hs_follow_busy = True
        self._hsw_job(lambda: sl.host_playback(p), done, self._hs_follow_unavailable)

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

    def _hs_activity_sync(self) -> None:
        """Keep the server visible while browsing TV, films or series over local playback."""
        if self._hs_changing_player or not hasattr(self, "_det") or sip.isdeleted(self):
            return
        if self._hs_media_context:
            self._hs_media_sync()
        p = self._hs_paired()
        if p is None and self._hs_card is None:
            return
        if self._hs_card is None:
            from .mw_home_server import _HsShown
            from .server_activity import ServerActivity
            card = self._hs_card = ServerActivity(self._det)
            card.set_icon(self._hs_pill_icon)
            self._det.layout().insertWidget(1, card)   # immediately before the docked player
            card.step.connect(self._hs_activity_step)
            card.join.clicked.connect(self._hs_activity_join)
            card.stop.triggered.connect(self._hs_activity_stop)
            card.here.triggered.connect(lambda: self._hs_activity_join(only_here=True))
            timer = self._hs_activity_timer = QTimer(self)
            timer.setInterval(1000)
            timer.timeout.connect(self._hs_activity_refresh)
            _HsShown(self._det, self._hs_activity_sync, self._hs_activity_clear)
            _HsShown(self.cast_bar, self._hs_activity_clear, self._hs_activity_sync)
            if self.player is not None:
                # Show precedes play(). Do not hide the newly shown player
                # again based on its old empty URL. _play_open syncs once
                # it knows whether the player accepted the new stream.
                _HsShown(self.player, self._hs_activity_clear, self._hs_activity_sync)
                # stopped is emitted while current_url still names the old play.
                self.player.stopped.connect(self._hs_activity_later)
                self.player.finished.connect(self._hs_activity_later)
        if not self._hs_activity_wanted(p):
            self._hs_activity_clear()
            return
        context = (p, self._hsw_stamp()[1:])
        if self._hs_activity_context != context:
            self._hs_activity_context = context
            self._hs_activity_rows = ()
            self._hs_activity_online = self._hs_window_idle = False
            self._hs_activity_index = 0
            self._hs_card.clear()
            self._hs_card_logo_key = None
            self._hs_activity_timer.start()
            self._hs_activity_later()
        else:
            self._hs_activity_draw()

    def _hs_activity_later(self) -> None:
        QTimer.singleShot(0, self._hs_activity_refresh)

    def _hs_activity_wanted(self, p: Any) -> bool:
        if self._hs_wait_host or _dead(p):
            return False
        # A joined broadcast has the server's pill in its picture. Independent plays
        # must leave the host visible when browsing any provider section.
        following = ((self._hs_media_current() and self._hs_media_context[4])
                     or (self._hsw_cur and self._hsw_cur.follow == "host" and self._hsw_owns_player()))
        browsing = self._place in ("tv", "films", "series") and not following
        return bool(self._det.isVisible() and self.cast_bar.isHidden()
                    and (self.player is None or ((not self.player.current_url or browsing)
                         and self.player.parentWidget() is self._det
                         and not self.player._fs_ui and not self.player._popout_mode))
                    and self._hs_activity_allowed(p) and not self._offline())

    def _hs_activity_clear(self) -> None:
        if self._hs_card is None or self._hs_changing_player:
            return
        self._hs_activity_context = ()
        self._hs_activity_timer.stop()
        self._hs_activity_rows = ()
        self._hs_activity_online = self._hs_window_idle = False
        self._hs_activity_draw()

    def _hs_activity_refresh(self) -> None:
        from ..core import server_link as sl
        p = self._hs_paired()
        if not self._hs_activity_wanted(p):
            self._hs_activity_clear()
            return
        if self._hs_activity_context != (p, self._hsw_stamp()[1:]):
            self._hs_activity_sync()
            return
        if self._hs_activity_busy or self.isMinimized():
            return
        context = self._hs_activity_context

        def done(st: Any) -> None:
            self._hs_activity_busy = False
            if st is not None:
                self._hs_reached()
            if context is not self._hs_activity_context:
                return
            if (self._hs_paired() != p or context[1] != self._hsw_stamp()[1:]
                    or not self._hs_activity_wanted(p)):
                self._hs_activity_sync()
                return
            rows = _broadcasts(st)
            old = self._hs_activity_rows
            if old:
                selected = old[self._hs_activity_index]
                # "live" is shared by every unlabelled broadcast.
                by_id = selected.follow not in ("", "live")
                self._hs_activity_index = next((i for i, row in enumerate(rows)
                    if row.source == selected.source and (row.follow == selected.follow
                    if by_id else row.stream == selected.stream)), 0)
            else:
                self._hs_activity_index = 0
            self._hs_activity_rows = rows
            self._hs_activity_online = st is not None
            self._hs_window_idle = bool(st and st.window_idle)
            if st is not None:
                self._hs_sources_soon()
                self._hs_learn_soon(p)
                self._hs_check_account(p)
            self._hs_activity_draw()

        def failed(err: Any) -> None:
            self._hs_reached(err)       # no way to it: a play does not wait for it
            done(None)

        self._hs_activity_busy = True
        self._hsw_job(lambda: sl.activity(p), done, failed)

    def _hs_player_visible(self, visible: bool) -> None:
        """Our own Show/Hide events are not the start or end of playback."""
        self._hs_changing_player = True
        try:
            self.player.setVisible(visible)
        finally:
            self._hs_changing_player = False

    def _hs_activity_draw(self) -> None:
        from .theme import P
        card, rows = self._hs_card, self._hs_activity_rows
        # Activity includes our own relay session, even when the server
        # window is idle. Filter on every draw, including cached replies
        # from before Play or Join. Other accounts can reuse a channel ID.
        live = self._hsw_cur
        if rows and live and self._hsw_owns_player():
            selected = rows[self._hs_activity_index]
            rows = tuple(ch for ch in rows if ch.media or
                         (ch.source, ch.stream) != (live.source, live.stream))
            self._hs_activity_rows = rows
            self._hs_activity_index = rows.index(selected) if selected in rows else 0
        if not rows and (not self._hs_activity_online or (self.player and self.player.current_url)):
            card.clear()
            self._hs_card_logo_key = None
            if self._hs_hidden_player:
                self._hs_hidden_player = False
                if (self.player is not None and self.player.isHidden()
                        and self.cast_bar.isHidden() and self.player.parentWidget() is self._det
                        and not self.player._fs_ui and not self.player._popout_mode):
                    self._hs_player_visible(True)
            return
        p = self._hs_paired()
        if self.player is not None and not self.player.current_url and not self.player.isHidden():
            self._hs_hidden_player = True
            self._hs_player_visible(False)
        # Where the picture would be, as tall as it: nothing below moves
        # much when Join puts the player there. Over a player that plays
        # something of this computer's own, one row.
        playing = bool(self.player is not None and self.player.current_url)
        tall = 0
        if self.player is not None and not playing:
            tall = int(getattr(self.player, "_docked_video_height",
                               self.player.VIDEO_BOX_HEIGHT) or 0)
        if not rows:
            card.show_idle(p.name, tall)
            return
        index = self._hs_activity_index
        ch = rows[index]
        can_join = self._hs_can_join(p, ch)
        card.show_channel(p.name, ch.name, ch.programme, _viewers(ch, standalone=True),
                          index, len(rows), can_join, self._action_pixmap("tv", 16, P["text2"]),
                          row=playing, tall=tall,
                          media=getattr(ch, "media", ""),
                          can_stop=bool(p.may("control") and not ch.private and ch.version
                                        and (ch.follow == "host" or (ch.media and ch.joinable))),
                          can_move=can_join and ch.follow == "host" and p.may("control"),
                          unshared=ch.follow == "host" and not ch.joinable)
        if not playing:
            self._hs_card_logo(ch)

    def _hs_card_logo(self, ch: Any) -> None:
        """The broadcast's logo on the card, as this computer's lists have
        it: one the logo loader holds in memory, or decodes from its copy on
        disk - never fetched for the card (a film's or episode's: none)."""
        key = (ch.source, ch.stream, ch.name)
        loader = getattr(self, "logos", None)
        if self._hs_card is None or loader is None or self._hs_card_logo_key == key:
            return
        self._hs_card_logo_key = key
        from ..core import picture_files

        def put(pm: Any) -> None:
            card = self._hs_card
            if self._hs_card_logo_key == key and card is not None and not sip.isdeleted(card):
                card.set_logo(ch.name, pm)

        def url_in(url: str) -> None:
            if self._hs_card_logo_key != key:
                return
            pm = loader.cache.get(url)
            if pm is not None and not pm.isNull():
                put(pm)
            elif picture_files.local_path(url) is not None or loader.disk_file(url) is not None:
                loader.get(url, put)

        self._hs_tv_logo(ch, url_in)

    def _hs_activity_stop(self) -> None:
        p = self._hs_paired()
        if not self._hs_activity_rows or not self._hs_activity_wanted(p):
            return
        row = self._hs_activity_rows[self._hs_activity_index]

        def current() -> bool:
            if not self._hs_activity_rows or not self._hs_activity_wanted(p):
                return False
            now = self._hs_activity_rows[self._hs_activity_index]
            return ((now.source, now.stream, now.version) == (row.source, row.stream, row.version)
                    and not now.private)

        self._hs_stop_target(p, row, current)

    def _hs_activity_step(self, by: int) -> None:
        if self._hs_activity_rows:
            self._hs_activity_index = (self._hs_activity_index + by) % len(self._hs_activity_rows)
            self._hs_activity_draw()

    def _hs_activity_join(self, *, only_here: bool = False) -> None:
        p = self._hs_paired()
        if not self._hs_activity_rows or not self._hs_activity_wanted(p):
            return
        ch = self._hs_activity_rows[self._hs_activity_index]
        stamp = self._hsw_stamp()

        def current() -> bool:
            return (self._hsw_same(stamp) and self._hs_activity_wanted(p)
                    and bool(self._hs_activity_rows) and same_broadcast(self._hs_activity_rows[self._hs_activity_index]))

        def same_broadcast(row: Any) -> bool:
            # A status refresh can change the programme or viewer list
            # while the local rows load. Only the broadcast must match.
            return (row.joinable and not row.private and
                    (row.source, row.stream, row.follow, row.name) == (ch.source, ch.stream, ch.follow, ch.name))

        if only_here and (ch.follow != "host" or not p.may("control")):
            return
        self._hs_join_channel(p, ch, current, after_join="solo" if only_here else "")

    def _hs_activity_menu(self, menu: Any) -> None:
        """One server entry in Me. Its submenu works during local playback too."""
        p = self._hs_paired()
        if p is None or self._hs_kids_here():
            return
        from PyQt6.QtGui import QIcon
        from ..core import server_link as sl
        from .theme import P
        name = _menu_text(p.name)
        icon = self._nav_icon("server", 16)
        on = self._action_pixmap("server", 16, P["on_accent"])
        for mode in (QIcon.Mode.Active, QIcon.Mode.Selected):
            icon.addPixmap(on, mode)
        # The menu reserves a column for checkmarks. Inset the server
        # glyph into the gap next to its label, keeping those marks still.
        # Qt mirrors this relative offset for right-to-left menus.
        menu.setStyleSheet("QMenu::icon { position: relative; left: 8px; }")
        sub = menu.addMenu(icon, f"{tr('hs_title')} · {name}")
        menu.addSeparator()

        def settings() -> None:
            self.open_settings(at_page="home_server")

        def fill(rows: tuple, *, online: bool = False) -> None:
            sub.clear()
            if online and not rows:
                sub.addAction(tr("toast_nothing_playing")).setEnabled(False)
            for ch in rows:
                live = self._hsw_cur
                here = ((live and self._hsw_owns_player()
                         and (ch.source, ch.stream) == (live.source, live.stream))
                        or (self._hs_movie_follow and self._hs_media_current()
                            and self._hs_movie_follow[3].stream == ch.stream))
                join = not here and self._hs_can_join(p, ch)
                words = _menu_text(f"{ch.name} · {_viewers(ch)}")
                if join:
                    sub.addAction(f"{tr('together_join')} · {words}",
                                  lambda _checked=False, ch=ch: self._hs_join_channel(p, ch, lambda: True))
                else:
                    sub.addAction(words, settings)
            if rows or online:
                sub.addSeparator()
            sub.addAction(tr("btn_settings"), settings)

        def ask() -> None:
            if not self._hs_activity_allowed(p) or self._offline():
                fill(())
                return
            if self._hs_activity_rows:
                fill(self._hs_activity_rows)
                return

            def done(st: Any) -> None:
                if (not sip.isdeleted(sub) and sub.isVisible() and self._hs_paired() == p
                        and self._hs_activity_allowed(p) and not self._offline()):
                    fill(_broadcasts(st), online=st is not None)

            def failed(err: Any) -> None:
                # It does not answer: where this computer can wake it, offered
                # here (ui/mw_home_wake.py).
                if (sip.isdeleted(sub) or not sub.isVisible() or self._hs_paired() != p
                        or getattr(err, "code", "") != sl.UNREACHABLE
                        or not self._hs_wake_known(p)):
                    return
                sub.clear()
                sub.addAction(tr("hs_wake"), lambda _checked=False: self._hs_wake(p))
                sub.addSeparator()
                sub.addAction(tr("btn_settings"), settings)
            self._hsw_job(lambda: sl.watching(p), done, failed)

        fill(())
        sub.aboutToShow.connect(ask)

    def _hs_follow_stop(self) -> None:
        if self._hsw_cur:
            self._hsw_cur.control = False
        self._hs_controls_clear()
        self._hs_follow_context = ()
        self._hs_movie_follow = ()
        self._hs_movie_failed = False
        self._hs_media_clear()
        if self._hs_follow_timer is not None:
            self._hs_follow_timer.stop()

    def _hs_follow_start(self, live: Any) -> None:
        self._hs_follow_stop()
        self._hs_down = ()      # joined: nothing is waited for any more
        if live.follow in ("", "live") or live.private:
            return
        self._hs_follow_context = self._hsw_stamp()[1:]  # source client and profile
        self._hs_follow_poll()

    def _hs_follow_poll(self) -> None:
        if self._hs_follow_timer is None:
            timer = self._hs_follow_timer = QTimer(self)
            timer.setInterval(1000)
            timer.timeout.connect(self._hs_follow_check)
        self._hs_follow_timer.start()

    def _hs_follow_unavailable(self, _error: Any) -> None:
        self._hs_follow_busy = False

    def _hs_retry_host(self, live: Any, delay: int) -> None:
        """A delayed EOF belongs only to the session that reported it."""
        stamp = self._hsw_stamp()

        def retry() -> None:
            if self._hsw_same(stamp) and self._hsw_cur is live and live.follow == "host":
                self._retry_last_stream()

        QTimer.singleShot(delay, retry)

    def _hs_wait_after_stop(self, p: Any, down: tuple = (), retry_s: float = 0.0) -> None:
        """Only a host stop keeps the decision to follow. Leave the old
        buffer before waiting so the account is free for the next channel.
        Stop's own housekeeping with it - a recording riding the player
        ended, the screen let sleep - but the pop-out kept for what the
        server plays next. *down*: (source, stream, name) of the channel
        the window waits for (``_hs_wait_down``), joined again by itself
        no sooner than *retry_s* from now."""
        self.player.stop()
        self.rec.finish_all_inplayer("playback stopped")
        self._release_wake()
        if self._hs_paired() != p or not self._hs_activity_allowed(p) or self.player.current_url:
            return
        stamp = self._hsw_stamp()
        self._hs_wait_host = (p, stamp)
        self._hs_down = (p, stamp[1:], *down, time.monotonic() + retry_s) if down else ()
        self._hs_media_sync()
        self._hs_activity_sync()
        self._hs_follow_poll()

    def _hs_wait_down(self, p: Any, source: str, stream: str, name: str,
                      retry_s: float | None = None) -> None:
        """The channel the server's window went to - this computer's own
        zap, or the window's change under a follow - gives no picture there:
        its provider sends the server none. Never the end of zapping: waited
        for as a host stop is, its name said in the picture, joined by
        itself once the server has its picture (or plays something else),
        and the channel up and down go on from it (``_hs_zap_anchor``).
        *retry_s*: joined again no sooner than this - DOWN_RETRY_S after a
        try that got no picture."""
        log.info("home server: the server's channel gives no picture - waited for")
        self._hs_wait_after_stop(p, (str(source), str(stream), str(name or "")),
                                 DOWN_RETRY_S if retry_s is None else retry_s)

    def _hs_down_now(self) -> tuple:
        """The channel waited for (``_hs_wait_down``), as long as it is
        this source's, profile's and pairing's: (paired, stamp, source,
        stream, name, retry at) - () else."""
        down = self._hs_down
        if not down or down[1] != self._hsw_stamp()[1:] or self._hs_paired() != down[0]:
            return ()
        return down

    def _hs_zap_anchor(self) -> str | None:
        """The channel the channel up and down go on from while nothing
        plays here: the one the server's window gave no picture for (its
        stream id), its automatic try again included - None else."""
        down = self._hs_down_now()
        if not down or self._media_active():
            return None
        return down[3]

    def _hs_down_moved(self, item: Any) -> None:
        """A channel up or down from the channel waited for went to *item*:
        the next press goes on from there, whatever its server answers."""
        down = self._hs_down_now()
        if (down and isinstance(item, dict) and item.get("stream_id") is not None
                and not item.get("_header") and self._hs_zap_anchor() is not None):
            self._hs_down = (*down[:3], str(item["stream_id"]), str(item.get("name") or ""),
                             down[5])

    def _hs_wait_check(self) -> None:
        from ..core import server_link as sl
        waiting = self._hs_wait_host
        p, stamp = waiting

        def current() -> bool:
            return (self._hsw_same(stamp) and waiting is self._hs_wait_host
                    and self._hs_paired() == p and self._hs_activity_allowed(p)
                    and self.player is not None and not self.player.current_url)

        def done(row: Any) -> None:
            self._hs_follow_busy = False
            if current() and row and self._hs_can_join(p, row):
                down = self._hs_down_now()
                if (down and not row.media and (row.source, row.stream) == down[2:4]
                        and time.monotonic() < down[5]):
                    return      # tried a moment ago: asked again after DOWN_RETRY_S
                if row.media:
                    self._hs_play_media(p, row)
                else:
                    self._hs_join_channel(p, row, current, automatic=True)

        if not current():
            self._hs_follow_stop()
            self._hs_activity_sync()
        elif not self._offline() and not self._hs_follow_busy:
            self._hs_follow_busy = True
            self._hsw_job(lambda: sl.host_playback(p), done, self._hs_follow_unavailable)

    def _hs_follow_check(self) -> None:
        """Only the chosen broadcast, never a guess based on a device name."""
        from ..core import server_link as sl
        if self._hs_switch_pending():
            return
        if _dead(self._hs_paired()):
            self._hs_follow_stop()          # nothing to follow until it is paired again
            self._hs_activity_sync()
            return
        if self._hs_wait_host:
            self._hs_wait_check()
            return
        if self._hs_movie_follow:
            self._hs_movie_check()
            return
        live, p = self._hsw_cur, self._hs_paired()
        if (not live or not live.follow or self._hs_follow_context != self._hsw_stamp()[1:]
                or not p or self._hs_join_source(p) != live.source
                or live.private or not self._hsw_owns_player()):
            self._hs_follow_stop()
            return
        if (self._hs_follow_busy or self._hs_screen_busy or self._hsw_changing_shared()
                or self._hsw_read_by_recording(live)):
            return
        stamp = self._hsw_stamp()

        def current() -> bool:
            return (self._hsw_same(stamp) and self._hs_follow_context == stamp[1:]
                    and live is self._hsw_cur and self._hsw_owns_player()
                    and not self._hs_screen_busy and not self._hsw_changing_shared()
                    and not self._hsw_read_by_recording(live))

        def check() -> Any:
            if live.follow == "host":
                return sl.host_playback(p)
            return next((ch for ch in sl.status(p).channels
                         if ch.follow == live.follow and not ch.private), None)

        def done(ch: Any) -> None:
            self._hs_follow_busy = False
            if not current() or p != self._hs_paired():
                return
            if live.follow == "host":
                if ch is None:
                    self._hs_wait_after_stop(p)
                    return
                if ch.media:
                    if self._hs_can_join(p, ch):
                        self._hs_play_media(p, ch, switched=True)
                    return
            if live.follow == "host" and p.may("control"):
                before = live.solo, live.control
                live.solo = False
                if (ch.source, ch.stream) != (live.source, live.stream):
                    live.control = False
                if before != (live.solo, live.control):
                    self._hs_controls_draw(live)
            if (ch and ch.source == live.source and ch.joinable
                    and (ch.stream != live.stream or (live.follow == "host" and live.follow_retry))):
                switched = live.follow == "host" and ch.stream != live.stream
                live.follow_retry = False
                self._hs_join_channel(p, ch, current, automatic=True, switched=switched)

        def failed(_err: Any) -> None:
            self._hs_follow_busy = False

        self._hs_follow_busy = True
        self._hsw_job(check, done, failed)

    def _hs_switch_playback(self, plan: Any, normal: Callable[[], None]) -> bool:
        """Resolve ordinary Play against the paired window before allocating
        a session. Capacity is relevant only to independent playback."""
        from ..core import privacy, server_link as sl, server_watch as sw
        p = self._hs_paired()
        if (not p or plan.join or plan.private or not (plan.live or plan.file_id)
                or not self._hs_activity_allowed(p)):
            return False
        movie, live = self._hs_movie_follow, self._hsw_cur
        origin = movie[3] if movie and self._hs_media_current() else None
        controls = p.may("control")
        if controls and (not sl.watch_here(self.settings) or plan.only_here):
            return False
        local = self._conn_source()
        if self._hsw_source_of(plan.key, None)[0] != local:
            return False
        menu = self._hs_menu_play
        if menu and menu[:3] != (p, self._hsw_stamp(), plan.source):
            menu = ()
        following = bool(live and live.source == plan.source and live.follow == "host")
        if live and live.source == plan.source and self._hsw_read_by_recording(live):
            if not plan.quiet:
                self._hsw_say(tr("hsw_not_played"), False)
            return True
        if not menu and origin:
            if origin.media_source != plan.source or not origin.media_id:
                return False
        elif not menu and following:
            if not self._hsw_owns_player() or self._hs_follow_context != self._hsw_stamp()[1:]:
                if not plan.quiet:
                    self._hsw_say(tr("hsw_not_played"), False)
                return True
        elif not menu:
            # A matching name or a channel number on a different login
            # must never authorise changing another household's player.
            if (plan.source not in self._hs_account_sources(local)[1]
                    and not (local == plan.source and self.playlist_store.get(local))):
                return False
        if plan.quiet or self._hs_screen_busy:
            return True

        self._hsw_gen += 1
        stamp = self._hsw_stamp()
        self._hs_switch_stamp = stamp
        if origin:
            # Supersede in-flight follow reads but keep following the
            # original movie if the change is cancelled or refused.
            self._hs_movie_follow = (p, stamp, movie[2], origin)
        # The loading indicator while the window changes - as a channel
        # opened here shows it, with its logo where the window holds it.
        def wait() -> None:
            self._hsw_wait_title(plan.title, False, stamp, plan.icon)
        wait()

        def current() -> bool:
            return bool(self._hsw_same(stamp) and self._hs_paired() == p
                        and self._conn_source() == local and self._hs_live_source(local) == plan.source
                        and self._hs_activity_allowed(p) and not self._offline()
                        and (not controls or sl.watch_here(self.settings))
                        and not privacy.playback_private(plan.kind, plan.key))

        def finish(going_on: bool = False) -> None:
            """The switch over - its indicator gone, or with *going_on*
            left to what plays it next (a join, a play here: each takes it
            over or puts up its own), gone after SWITCH_WAIT_MS at most
            if nothing did."""
            if self._hs_switch_stamp == stamp:
                self._hs_switch_stamp = None
            if going_on:
                QTimer.singleShot(SWITCH_WAIT_MS, lambda: self._hsw_wait_hide(stamp))
            else:
                self._hsw_wait_hide(stamp)

        def failed(err: Any = None) -> None:
            finish()
            if current():
                self._show_toast(self._hs_failed_words(err), 5000)

        def changed(ch: Any, remaining: int = 20) -> None:
            if not current():
                finish()
                return
            if ch and not ch.private and self._hs_can_join(p, ch):
                if (plan.live and ch.follow == "host" and ch.source == plan.source
                        and ch.stream == plan.stream):
                    finish(going_on=True)
                    self._hs_join_channel(p, ch, current, after_join="control")
                    return
                if (plan.file_id and ch.media_source == plan.source and ch.media_id == plan.file_id
                        and ch.series_id == plan.series_id and ch.media == target_kind):
                    finish(going_on=True)
                    self._hs_play_media(p, ch)
                    return
            if not remaining:
                if plan.live and answered[0] and (ch is None or (
                        not ch.media and ch.follow == "host" and not ch.joinable
                        and (ch.source, ch.stream) == (plan.source, plan.stream))):
                    # The window took the channel and has no picture of it
                    # to share - its provider sends none, or it stopped
                    # for want of one: waited for, the zapping going on.
                    finish()
                    self._hs_wait_down(p, plan.source, plan.stream, plan.title, 0.0)
                    return
                failed()
                return
            # New playback can precede its shared DVR or movie buffer.
            # Poll the window only. A timeout must not replay the command.
            def retry() -> None:
                if not current():
                    finish()
                    return
                def missed(err: Any) -> None:
                    if getattr(err, "code", "") in (sl.UNREACHABLE, sl.BUSY):
                        answered[0] = False
                        changed(None, remaining - 1)
                    else:
                        failed()

                def read(row: Any) -> None:
                    answered[0] = True
                    changed(row, remaining - 1)

                self._hsw_gate_job(lambda: sl.host_playback(p), read, missed)
            QTimer.singleShot(350, retry)

        target_kind = "" if plan.live else "episode" if plan.series_id else "film"
        target = plan.stream if plan.live else plan.file_id
        answered = [False]      # the window's last read answered (a row or nothing)

        def send(host: Any) -> None:
            if not current():
                finish()
                return
            if not controls:
                finish()
                self._hsw_say(tr("hs_join_only"), False)
                return
            self._hs_change_host(p, plan.source, target, current, changed, idle=host is None,
                                 media=target_kind, series=plan.series_id,
                                 version=host.version if host else 0, cancelled=finish,
                                 elsewhere=elsewhere if host is None and not menu else None,
                                 waiting=wait)

        def checked(host: Any, remaining: int = 8) -> None:
            if not current():
                finish()
                return
            if menu:
                if (remaining and menu[3][0] and not menu[4]
                        and (not host or (host.media == menu[3][0] and not host.media_id))):
                    # The window accepted Play but has not published the
                    # new buffer yet. Wait for its identity before acting.
                    def reread() -> None:
                        if current():
                            self._hsw_gate_job(lambda: sl.host_playback(p),
                                               lambda row: checked(row, remaining - 1), failed)
                        else:
                            finish()
                    QTimer.singleShot(250, reread)
                    return
                if (not host or not host.version or host.private
                        or (host.media_source or host.source) != plan.source
                        or (host.media, host.media_id or host.stream, host.series_id) != menu[3]
                        or (menu[4] and host.stream != menu[4])):
                    self._hs_menu_play = ()
                    failed()
                    return
            elif origin:
                if (not host or not host.version or host.stream != origin.stream
                        or host.media_source != plan.source or host.private):
                    failed()
                    return
            elif following:
                if (not host or not host.version or host.follow != "host"
                        or (host.source, host.stream) != (live.source, live.stream)):
                    failed()
                    return
            elif not host.version or host.private:
                failed()
                return
            if ((plan.live and host.stream == target and not host.media)
                    or (plan.file_id and host.media == target_kind and host.media_id == target
                        and host.series_id == plan.series_id)):
                if (origin and origin.stream == host.stream) or (following and not host.media
                        and host.stream == live.stream and self._hsw_owns_player()):
                    finish()
                    return
                changed(host)
                return
            send(host)

        def start_idle() -> None:
            # Give up this client's previous independent slot before the
            # window opens a new stream. Never release another viewer's.
            file = self._hsw_direct
            own = live if live and live.source == plan.source and self._hsw_owns_player() else None
            if not own and file and file.file and file.source == plan.source and self._hs_media_current():
                own = file
            if not own:
                send(None)
                return

            def released(ok: bool) -> None:
                if not ok or not current() or (own is not self._hsw_cur and own is not self._hsw_direct):
                    failed()
                    return
                if own is self._hsw_direct:
                    self._hsw_direct = None
                gave_up[0] = self.player.current_url
                send(None)
            self._hsw_gate_job(lambda: sw.end(p, own.sid, at_once=True), released, failed)

        def verify(host: Any, *, idle: bool = False) -> None:
            if not current():
                finish()
                return
            def ready() -> None:
                if idle:
                    start_idle()
                else:
                    checked(host)
            if not plan.live:
                ready()
                return

            def shown(rows: dict) -> None:
                if plan.stream not in rows:
                    failed()
                else:
                    ready()
            self._hsw_shown(local, shown)

        seen = [0]              # the window's version as last read
        gave_up: list = [None]  # what the player read of a session ended for the window's start

        def independent(window_idle: bool = False) -> None:
            # A channel's gate puts up its own indicator at once; a film's
            # may ask first, so its indicator goes now.
            finish(going_on=bool(plan.live))
            if gave_up[0] and self.player is not None and self.player.current_url == gave_up[0]:
                # Its own session was ended for a start the window then did
                # not take: what the player still reads of it is at its end.
                # Stopped first, so that end is never taken for a drop and
                # the old channel asked for again beside the new one.
                self._hsw_stop_first(plan)
            if plan.live:
                plan.window_idle = window_idle
                self._hsw_live_gate(plan, normal, False)
            else:
                self._hsw_title_gate(plan, normal, False)

        def elsewhere(code: str) -> None:
            """An idle-looking window would not take it: what it plays is
            not this device's to see (its own file, music, a private
            title), or its lists show another source. There is no window
            to control for this play (docs/design/server-api.md 9.4,
            Ordinary Play 4): a session of this computer's own, and the
            window left alone for a while as long as it stays as it is."""
            if not current():
                finish()
                return
            if code == "other_source":
                if seen[0]:
                    self._hs_window_busy = (p, plan.source, seen[0],
                                            time.monotonic() + WINDOW_AGAIN_S)
                independent()
                return
            # It may have begun a channel of this account this very moment:
            # read again, and follow or change that one as ever.
            self._hsw_gate_job(lambda: sl.activity(p), lambda st: status(st, refused=True),
                               failed)

        def status(st: Any, remaining: int = 8, refused: bool = False) -> None:
            if not current():
                finish()
                return
            if st is None:
                failed()
                return
            seen[0] = st.window_version
            # Only the host window is a control target. A relay session
            # (even our own) does not give the server a picture.
            host = next((row for row in st.channels if row.follow == "host" or row.media), None)
            if host and host.media and not host.media_source and not host.stream.startswith("l_"):
                # Until the first buffered byte we cannot distinguish a
                # different account from a movie still opening on ours.
                if not remaining:
                    failed()
                    return

                def reread() -> None:
                    if current():
                        self._hsw_gate_job(lambda: sl.activity(p),
                                           lambda s: status(s, remaining - 1, refused), failed)
                    else:
                        finish()
                QTimer.singleShot(250, reread)
                return
            if host and not menu and not origin and not following:
                source = host.media_source or host.source
                if source != plan.source and source in self._hs_account_sources(local)[1]:
                    # The same login can have more than one server source ID.
                    self._hs_live_link = (p, self._hsw_stamp()[1:], local, source)
                    plan.source = source
            if host and (host.media_source or host.source) == plan.source:
                verify(host)
                return
            if not host and st.window_idle and controls:
                if refused and st.window_version:
                    self._hs_window_busy = (p, plan.source, st.window_version,
                                            time.monotonic() + WINDOW_AGAIN_S)
                busy = self._hs_window_busy
                known = bool(st.window_version and busy and time.monotonic() < busy[3]
                             and busy[:3] == (p, plan.source, st.window_version))
                if not refused and not known:
                    verify(None, idle=True)
                    return
                # Not idle after all, whatever it shows this device: no
                # "only here" of a window that could take the picture.
                independent()
                return
            independent(st.window_idle)

        if menu or origin or following:
            self._hsw_gate_job(lambda: sl.host_playback(p), verify, failed)
        else:
            def unavailable(err: Any) -> None:
                finish(going_on=True)
                if current() and self._hs_can_play_off_server(p, err) and self._hsw_room(plan) is not False:
                    self._hsw_play_here(plan, normal)
                else:
                    failed(err)
            self._hsw_gate_job(lambda: sl.activity(p), status, unavailable)
        return True

    def _hs_switch_offer(self, plan: Any, shown: dict, normal: Callable[[], None], *,
                         include_media: bool = False) -> None:
        """Only offer to retune the actual hosting window on a one-slot account.
        A holder's display name is never authority to control that window."""
        from ..core import privacy, server_link as sl, server_watch as sw
        p, stamp = self._hs_paired(), self._hsw_stamp()
        local = self._conn_source()

        def current() -> bool:
            cur = self._hsw_cur
            return bool(self._hsw_same(stamp) and p and p == self._hs_paired()
                        and self._conn_source() == local and self._hs_activity_allowed(p)
                        and sl.watch_here(self.settings) and not self._offline()
                        and not privacy.playback_private("live", plan.key)
                        and not (cur and self._hsw_read_by_recording(cur)))

        if not plan.live or plan.join or plan.private or plan.quiet:
            normal()
            return
        if not current() or plan.stream not in shown:
            if self._hs_live_source(local) == plan.source:
                normal()
            else:
                self._show_toast(tr("hsw_not_played"), 5000)
            return
        one = self._conn_cap(self._conn_account(local)) == 1

        def look() -> tuple[bool, Any]:
            if not one:
                count = sw.counts(p).of(plan.source)
                if not count or count.limit is None:
                    raise sl.LinkError(sl.BAD_ANSWER)
                if count.limit != 1:
                    return False, None
            return True, sl.host_playback(p) if include_media else sl.host_channel(p)

        remember = False

        def remember_choice() -> None:
            nonlocal remember
            remember = True

        def finish() -> None:
            if self._hs_switch_stamp == stamp:
                self._hs_switch_stamp = None

        def offer(result: tuple[bool, Any]) -> None:
            if not current():
                return
            single, host = result
            self._hsw_answered()
            if not single:
                normal()
                return
            movie = bool(include_media and host and host.media and host.version and host.media_id
                         and host.media_source == plan.source and p.may("control") and self._hs_can_join(p, host))
            if not movie and (not host or host.source != plan.source or not self._hs_match_live(p, host, shown)):
                if self._hs_live_source(local) == plan.source:
                    normal()
                else:
                    self._show_toast(tr("hsw_not_played"), 5000)
                return
            if not movie and host.stream == plan.stream:
                self._hs_join_channel(p, host, current)
                return
            if not p.may("control"):
                idx = self._choice_dialog(tr("hsw_full_title"),
                                          tr("hsw_full_body", who=watching_words(host)),
                                          [(tr("hsw_join", channel=host.name), "primary"),
                                           (tr("common_cancel"), "normal")], stay=current)
                if idx == 0 and current():
                    self._hs_join_channel(p, host, current)
                return
            live = self._hsw_cur
            if (live and live.control and live.follow == "host" and live.source == host.source
                    and live.stream == host.stream and self._hsw_owns_player()
                    and self._hs_follow_context == stamp[1:]):
                remember_choice()
            else:
                idx = self._choice_dialog(
                    tr("hsw_full_title"), tr("hs_switch_body", channel=host.name, target=plan.title),
                    [(tr("common_cancel"), "normal"), (tr("hs_switch_server"), "primary")],
                    stay=current, session_check=(tr("hs_session"), remember_choice))
                if idx != 1:
                    return
            if current():
                self._hs_switch_stamp = stamp
                self._hs_change_host(p, plan.source, plan.stream, current, changed, previous=host,
                                     cancelled=finish)

        def changed(ch: Any, remaining: int = 6) -> None:
            if not current():
                finish()
                return
            if (ch and ch.source == plan.source and ch.stream == plan.stream
                    and ch.follow == "host" and ch.joinable):
                finish()
                self._hs_join_channel(p, ch, current, after_join="control" if remember else "")
            elif remaining:
                # The window may still be opening its shared rewind buffer.
                def retry() -> None:
                    if not current():
                        finish()
                        return
                    def missed(e: Any) -> None:
                        changed(None, remaining - 1 if getattr(e, "code", "") in (sl.UNREACHABLE, sl.BUSY) else 0)
                    self._hsw_gate_job(lambda: sl.host_channel(p), lambda c: changed(c, remaining - 1), missed)
                QTimer.singleShot(350, retry)
            else:
                finish()
                self._show_toast(tr("hsw_not_played"), 5000)

        def failed(err: Any) -> None:
            if current():
                # Never turn a failed check into a second direct connection.
                self._show_toast(self._hs_failed_words(err, "hsw_not_played"), 5000)

        def retry(err: Any) -> None:
            if current() and getattr(err, "code", "") in (sl.UNREACHABLE, sl.BUSY):
                self._hsw_gate_job(look, offer, failed)
            else:
                failed(err)
        self._hsw_gate_job(look, offer, retry)

    def _hs_host_action(self, menu: Any, row: dict, kind: str = "live", ctx: Any = None) -> None:
        """One Play / Stop action in all three provider menus. A series
        resolves its next episode off the GUI thread before enabling Play."""
        from ..core import privacy, series_view as sv, server_link as sl
        p = self._hs_paired()
        if not (p and p.may("control") and self._hs_activity_allowed(p)):
            return
        local = self._conn_source()
        source = self._hs_live_source(local)
        if not source or source not in (self._hs_served() | self._hs_account_sources(local)[1]):
            return
        media = "" if kind == "live" else "film" if kind == "movie" else "episode"
        series = str((ctx or row).get("series_id") or "") if media == "episode" else ""
        stream = str(row.get("id" if media == "episode" else "stream_id") or "")
        if media == "episode" and not series or kind != "series" and not stream:
            return
        stamp = self._hsw_stamp()[1:]
        selected = row

        def valid() -> bool:
            return (self._hs_paired() == p and self._hs_activity_allowed(p) and not self._offline()
                    and self._hsw_stamp()[1:] == stamp and self._conn_source() == local
                    and self._hs_live_source(local) == source
                    and not privacy.playback_private("episode" if series else kind, self._item_key(selected)))

        if not valid():
            return

        def changed(result: Any) -> None:
            # A successful reply may arrive before the first buffered byte.
            # Keep the requested catalogue IDs, never a provider address.
            buffer = result.stream if media and matches(result) else ""
            self._hs_menu_play = (p, self._hsw_stamp(), source, (media, stream, series), buffer)
            self._hs_own_said = time.monotonic()
            self._show_toast(tr("hsw_h_channel", device=p.name,
                                channel=str(selected.get("name") or selected.get("title") or stream)), 3500)
            self._hs_follow_check()
            self._hs_activity_later()

        def matches(ch: Any) -> bool:
            if not ch or ch.private:
                return False
            if media:
                return bool(ch.joinable and ch.version and ch.media == media and ch.media_source == source
                            and (ch.series_id == series if kind == "series" else
                                 ch.media_id == stream and ch.series_id == series))
            return bool(ch.follow == "host" and (ch.source, ch.stream) == (source, stream))

        def label(ch: Any) -> str:
            if matches(ch):
                return tr("hs_stop_server")
            text = tr("hs_play_on_server")
            if kind == "series" and stream:
                text += " · " + str(selected.get("name") or selected.get("title") or stream).replace("&", "&&")
            return text

        current = self._hs_media_context[4] if media and self._hs_media_current() else self._hs_live_target(p)
        target = next((ch for ch in self._hs_activity_rows if matches(ch)), current)
        act = menu.addAction(label(target))

        def trigger() -> None:
            if not valid():
                return
            if matches(target):
                self._hs_stop_target(p, target, valid)
            elif stream:
                command = self._hsw_stamp()

                def ok() -> bool:
                    return valid() and self._hsw_same(command)

                def busy(code: str) -> None:
                    """Nothing this computer is shown plays there, yet the
                    window is not idle: it plays what this device is told
                    nothing of (its own file, music, a private title). Asked
                    first - Cancel what Enter answers -, then sent for the
                    window as it was when asked, so nothing begun there
                    meanwhile is replaced unseen."""
                    if not ok():
                        return
                    if code != "conflict":
                        self._show_toast(self._hs_failed_words(code), 5000)
                        return

                    def seen(st: Any) -> None:
                        if not ok():
                            return
                        version = st.window_version if st else 0
                        if not version:
                            self._show_toast(tr("hs_screen_failed"), 5000)
                            return
                        shown = any(row.follow == "host" or row.media for row in st.channels)
                        if not shown:
                            name = str(selected.get("name") or selected.get("title") or stream)
                            i = self._choice_dialog(
                                tr("hs_play_on_server"), tr("hs_busy_body", target=name),
                                [(tr("common_cancel"), "normal"),
                                 (tr("hs_play_on_server"), "primary")], stay=ok)
                            if i != 1 or not ok():
                                return
                        self._hs_change_host(p, source, stream, ok, changed, media=media,
                                             series=series, version=version)

                    self._hsw_gate_job(lambda: sl.activity(p), seen, lambda _e: seen(None))

                if target:
                    self._hs_change_host(p, source, stream, ok, changed, media=media,
                                         series=series, version=target.version)
                else:
                    self._hs_change_host(p, source, stream, ok, changed, idle=True, media=media,
                                         series=series, elsewhere=busy)

        def read() -> None:
            if matches(target) or not valid():
                return
            act.setEnabled(False)
            client = self.client

            def lookup() -> tuple:
                ch = sl.host_playback(p) if media else sl.host_channel(p)
                if kind != "series" or matches(ch):
                    return ch, []
                info = client.series_info(series) or {}
                return ch, sv.flow(sv.seasons(info.get("episodes")))

            def ready(result: tuple) -> None:
                nonlocal target, stream, selected
                if sip.isdeleted(act) or sip.isdeleted(self) or not valid():
                    return
                target, episodes = result
                if kind == "series" and not matches(target):
                    states = {id(ep): self._sp_episode_progress(ep, row) for ep in episodes}
                    nxt = sv.next_up(episodes, lambda e: states[id(e)][0], lambda e: states[id(e)][1])
                    if not nxt.episode:
                        return
                    selected = nxt.episode
                    stream = str(selected.get("id") or "")
                act.setText(label(target))
                act.setEnabled(valid() and (matches(target) or bool(stream)))

            self._hsw_job(lookup, ready, lambda _: None)

        act.triggered.connect(trigger)
        if kind != "series" and sl.watch_here(self.settings):
            def here() -> None:
                if not valid():
                    return
                # Only this exact action can request an independent
                # stream. A provider field or a history row cannot.
                item = dict(row)
                self._hs_here_item = item
                if kind == "live":
                    self.play_live_channel(item)
                elif kind == "episode":
                    item["_series_ctx"] = ctx
                    self._play_continue_episode(item)
                else:
                    self.play_item(item, "mpv")
            menu.addAction(tr("hs_here"), here)
        menu.aboutToShow.connect(read)

    def _hs_change_host(self, p: Any, source: str, stream: str, valid: Callable[[], bool],
                        changed: Callable[[Any], None], previous: Any = None, *, idle: bool = False,
                        media: str = "", series: str = "", version: int = 0,
                        cancelled: Callable[[], None] | None = None,
                        elsewhere: Callable[[str], None] | None = None,
                        waiting: Callable[[], None] | None = None) -> None:
        """Send a confirmed command, relaying any further questions the
        host asks. A stale prompt cannot change a different broadcast.
        *elsewhere*: for an idle start the window would not take - it is
        not idle after all (``conflict``), or its lists show another source
        (``other_source``) - handed the API's code in place of *cancelled*
        and the words; any other refusal is said in the app's own words,
        the window's own only where it gave them (``refused``). A question
        is never asked under a loading indicator: it goes first, *waiting*
        puts it back once the answer goes ahead."""
        from ..core import server_link as sl

        def send(answers: list[dict]) -> None:
            if not valid():
                if cancelled:
                    cancelled()
                return

            def failed(e: Any) -> None:
                if not valid():
                    if cancelled:
                        cancelled()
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
                        self._hsw_wait_hide()
                        i = self._choice_dialog(sl.text(q.get("title")), sl.text(q.get("text"), 1000), opts)
                        if i is not None and 0 <= i < len(opts):
                            if waiting is not None and valid():
                                waiting()
                            send([*answers, {"q": q["q"], "i": i}])
                        elif cancelled:
                            cancelled()
                        return
                code = err.get("code")
                if elsewhere and idle and code in ("conflict", "other_source"):
                    elsewhere(code)
                    return
                if cancelled:
                    cancelled()
                words = ""
                if code == "refused":
                    words = sl.text(err.get("message"), 300)    # the window's own
                elif getattr(e, "code", "") in (sl.SCOPE, sl.KIDS):
                    # No longer this computer's to do: what it may is asked again now.
                    words = tr("hs_err_scope")
                    self._hs_sources_soon(force=True)
                self._show_toast(words or self._hs_failed_words(e), 5000)

            def done(result: Any) -> None:
                if valid():
                    changed(result)
                elif cancelled:
                    cancelled()

            def post(old: Any = None) -> None:
                if not valid():
                    if cancelled:
                        cancelled()
                    return
                if previous and (not old or (old.media_source if old.media else old.source) != source
                                 or old.stream != previous.stream or old.private
                                 or old.version != previous.version or not old.joinable):
                    failed(sl.LinkError(sl.CONFLICT))
                    return
                guard = {"version": old.version} if old and old.version else ({"idle": True} if idle else {})

                if version:
                    guard["version"] = version
                if media:
                    guard.update(media=media, series=series)

                def uncertain(e: Any) -> None:
                    # The command may already have taken effect. Never send
                    # it twice. Resolve the requested broadcast by reading
                    # the window, with the usual source and profile checks.
                    # BUSY: its window had no time to answer - a server
                    # window behind another program's, on some desktops.
                    if ((previous or self._hs_switch_pending()) and valid()
                            and getattr(e, "code", "") in (sl.UNREACHABLE, sl.BUSY)):
                        changed(None)
                    else:
                        failed(e)

                self._hsw_gate_job(lambda: sl.play_on_host(p, source, stream, answers, **guard),
                                   done, uncertain)

            if previous:
                read = sl.host_playback if previous.media else sl.host_channel

                def look(tries: int) -> None:
                    # Only a read, so a window too busy to answer is asked again.
                    def missed(e: Any) -> None:
                        if tries and valid() and getattr(e, "code", "") == sl.BUSY:
                            QTimer.singleShot(350, lambda: look(tries - 1))
                        else:
                            failed(e)
                    self._hsw_gate_job(lambda: read(p), post, missed)
                look(3)
            else:
                post()

        send([])
