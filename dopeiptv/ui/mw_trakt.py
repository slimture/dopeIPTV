"""Extracted from main_window.py (mixin); MainWindow inherits this.

Trakt's sign-in, its scrobbles, and the watched and watch-later sync - which
reads and writes every watch account signed in: Trakt, Simkl (mw_simkl.py)
or both. The stores' "Trakt" layer holds what those accounts say together.
"""

from __future__ import annotations

import hmac
import html
import secrets
import threading
import time
from ..core import offline, profiles
from ..core.log import log
from ..i18n import tr
from ..providers.metadata import PosterResolver
from ..providers.trakt import (
    ACTIVATE_URL, OAUTH_PORT, new_pkce_pair,
)
from .notices import hub_of
from .theme import P
from . import message_box
from .widgets import plain_text
from ..core.workers import run_async
from ..core.xdg import open_url
from PyQt6 import sip
from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtWidgets import (
    QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QListWidget, QPushButton, QTabWidget, QVBoxLayout)
from datetime import datetime


def _with_its_id(item: dict, kind: str) -> dict:
    """*item* with the id its own source has it under: another source's row
    in a list carries none of its own (mw_lists._own_source_rows)."""
    if "_sid" not in item:
        return item
    row = {k: v for k, v in item.items() if k not in ("_sid", "_trakt_only")}
    return {**row, "stream_id" if kind == "vod" else "series_id": item["_sid"]}


def _marks_changed(win) -> None:
    win.list_model.refresh_all()
    if getattr(getattr(win, "_smart_active", None), "status", ""):
        win._smart_marks_changed()


def _sync_ended(win) -> bool:
    """A watched sync's run ended (its worker said for whom): its profile
    may sync again. True when it was the profile in use's - the running
    flag goes, and the lists show what it brought."""
    ends = win.__dict__.get("_watched_sync_ends") or []
    pid = ends.pop(0) if ends else profiles.active_id()
    running = win.__dict__.get("_watched_sync_pids")
    if running is not None:
        running.discard(pid)
    if pid != profiles.active_id():
        return False
    win._watched_sync_running = False
    return True


def device_pages(data: dict) -> tuple[str, str]:
    """(address to show, page to open) from a device-code answer. Trakt
    called the address verification_url; its 2026 sign-in may answer the
    RFC 8628 way instead - verification_uri, and verification_uri_complete
    with the code already filled in."""
    show = (data.get("verification_url") or data.get("verification_uri")
            or ACTIVATE_URL)
    return show, data.get("verification_uri_complete") or show


class _TraktMixin:
    """MainWindow mixin: Trakt sign-in, watched-history sync and the watchlist/history view."""

    # -- the watch accounts: Trakt, Simkl, both or none ------------------------

    def _watch_accounts(self) -> list:
        """The accounts that keep what is watched, signed in now."""
        out = []
        for name in ("trakt", "simkl"):
            acc = getattr(self, name, None)
            if acc is not None and acc.is_connected():
                out.append(acc)
        return out

    def _accounts_name(self) -> str:
        """"Trakt", "Simkl" or "Trakt + Simkl": the accounts signed in."""
        names = [n for n, attr in (("Trakt", "trakt"), ("Simkl", "simkl"))
                 if getattr(self, attr, None) is not None
                 and getattr(self, attr).is_connected()]
        return " + ".join(names)

    def _accounts_push(self, method: str, *args, accounts: list | None = None,
                       taken=None) -> None:
        """Tell every signed-in account the same change (a method of the
        account clients: add_movie_history, remove_show_watchlist, ...), on
        a daemon thread - killed at quit, so a request in flight never
        crashes teardown. *accounts*: those of the profile that asked (a
        late answer), else the profile in use's. *taken*: called on that
        thread once an account took it."""
        if accounts is None:
            accounts = self._watch_accounts()
        if not accounts or offline.on():
            return

        def job() -> None:
            took = False
            for acc in accounts:
                try:
                    getattr(acc, method)(*args)
                    took = True
                except Exception as e:
                    log.debug("%s: %s failed (%s)", type(acc).__name__,
                              method, type(e).__name__)
            if took and taken is not None:
                taken()
        threading.Thread(target=job, daemon=True).start()
    def _watch_accounts_start(self, kind: str, key, item) -> None:
        """Trakt and Simkl told what began to play - asked of this playback,
        not of the switch alone: one that began in private viewing stays
        untold when its stream starts again after the switch went off (a
        reconnect, the same title once more)."""
        from ..core import privacy
        if privacy.playback_private(kind, key) or offline.on():
            return                      # offline mode: nothing told (core/offline.py)
        # The playback it is, for Trakt's start: its answer to the lookup
        # comes later, and private viewing turned on meanwhile made this
        # playback private.
        self._watch_ident = (kind, key)
        try:
            if kind in ("movie", "episode"):
                self._trakt_start_for_item(kind, item)
                self._simkl_start_for_item(kind, item)
            elif kind == "local" and item is not None and not item.get("_no_scrobble"):
                # A local file scrobbles as a movie when Trakt can match the
                # cleaned title; an unmatched file just scrobbles nothing.
                local_movie = {"name": item.get("_clean_title") or item.get("name") or ""}
                self._trakt_start_for_item("movie", local_movie)
                self._simkl_start_for_item("movie", local_movie)
        finally:
            self._watch_ident = None

    def _trakt_start_for_item(self, kind: str, item) -> None:
        from ..core import privacy
        ident = getattr(self, "_watch_ident", None)
        turn = self._trakt_turn = getattr(self, "_trakt_turn", 0) + 1

        def still_wanted() -> bool:
            # Asked again once Trakt has answered the lookup: something else
            # may play by then.
            return turn == self._trakt_turn and not (
                privacy.playback_private(*ident) if ident is not None else privacy.private())

        # The account of the profile watching, whatever profile is in use by
        # the time the answer comes (core/profiles.py).
        trakt = self.trakt
        if not item or not trakt.is_connected() or privacy.private():
            return          # private viewing: Trakt is not told either
        if kind == "movie":
            title = item.get("name") or item.get("title") or ""
            if not title:
                return

            def job(title=title):
                movie = trakt.find_movie(title)
                if not movie or not still_wanted():
                    return None
                payload = {"movie": movie}
                trakt.scrobble_start(payload, 0.0)
                return payload

        elif kind == "episode":
            show_title = ((self.series_ctx or {}).get("name")
                          or (self.series_ctx or {}).get("title") or "")
            try:
                season = int(item.get("season"))
                episode = int(item.get("episode_num"))
            except (TypeError, ValueError):
                return
            if not show_title:
                return

            def job(show_title=show_title, season=season, episode=episode):
                ep = trakt.find_episode(show_title, season, episode)
                if not ep or not still_wanted():
                    return None
                payload = {"episode": ep}
                trakt.scrobble_start(payload, 0.0)
                return payload
        else:
            return

        def done(payload):
            if payload and trakt is self.trakt and still_wanted():
                self._trakt_active = {"payload": payload, "client": trakt}

        run_async(self.pool, job, done, lambda _e: None)

    def _watched_percent(self) -> float:
        """How much of what is reported has been watched: on the TV while a
        cast runs (mw_cast), else in the player."""
        cast = getattr(self, "_cast_watched", None)
        at = cast() if callable(cast) else None
        if at is not None:
            return max(0.0, min(100.0, at[0] / at[1] * 100)) if at[1] > 0 else 0.0
        return self.player.progress_percent() if self.player else 0.0

    def _trakt_stop_current(self) -> None:
        # A lookup under way was for what ends here.
        self._trakt_turn = getattr(self, "_trakt_turn", 0) + 1
        if not self._trakt_active:
            return
        active = self._trakt_active
        self._trakt_active = None
        if offline.on():
            return                      # offline mode: let go, never sent
        progress = self._watched_percent()
        trakt = active.get("client") or self.trakt

        def job(active=active, progress=progress):
            trakt.scrobble_stop(active["payload"], progress)

        run_async(self.pool, job, lambda _r: None, lambda _e: None)

    # -- trakt watched-history sync --------------------------------------------

    # Skip the auto-sync if we synced this recently (an hour) - avoids
    # hammering Trakt on every restart while still catching the "watched a
    # movie on the couch, opened dopeIPTV the same evening" case.
    _WATCHED_SYNC_TTL: int = 3600

    def _maybe_sync_watched(self, force: bool = False) -> None:
        if offline.on():
            return                      # offline mode: nothing asked (core/offline.py)
        accounts = self._watch_accounts()
        # One sync per profile at a time: _watched_sync_running is the
        # profile in use's (a switch sets it from the profiles' runs), so
        # one still running for the profile before does not hold this one's
        # back - its answer goes to that profile's own stores, below.
        pid = profiles.active_id()
        running = self.__dict__.setdefault("_watched_sync_pids", set())
        if not accounts or self._watched_sync_running:
            return
        if not force:
            age = int(datetime.now().timestamp()) - self.watched.last_sync_at
            if age < self._WATCHED_SYNC_TTL:
                return
        self._watched_sync_running = True
        running.add(pid)
        # Work the window does: a job, ended by the sync's end below.
        hub_of(self).start(tr("trakt_syncing"), key="watched_sync", kind="sync",
                           mine=force, timeout_ms=120_000)
        ends = self.__dict__.setdefault("_watched_sync_ends", [])
        # The profile's own stores, as they are now: a switch while this runs
        # leaves its answer with the profile it was asked for.
        mine = {"watched": self.watched, "watchlist": self.watchlist,
                "accounts": accounts, "trakt": getattr(self, "trakt", None),
                "favs": (getattr(self, "movie_favs", None),
                         getattr(self, "series_favs", None))}
        watched, watchlist = mine["watched"], mine["watchlist"]

        # Runs on a daemon thread rather than the QThreadPool: the two
        # Trakt endpoints are 30-45 s worst case, and if the user closes
        # the app while the request is in flight a pool worker touching
        # emit signals during Python teardown segfaults the process on
        # exit. Daemon threads are killed instantly on process end so
        # no callback ever fires into a torn-down interpreter.
        def worker() -> None:
            movie_titles: dict[int, str] = {}
            show_titles: dict[int, str] = {}
            movies: list[int] = []
            shows: dict[int, list[list[int]]] = {}
            wl_movies: list[int] = []
            wl_shows: list[int] = []
            unread: set[str] = set()
            try:
                # Every account signed in, together: what one of them says
                # is watched is watched. One that cannot be read leaves all
                # of it as it was - its titles would otherwise lose their
                # marks until the next sync.
                for acc in accounts:
                    movies += acc.watched_movies(movie_titles)
                    for tid, eps in acc.watched_shows(show_titles).items():
                        have = shows.setdefault(tid, [])
                        have += [e for e in eps if e not in have]
                    wl_movies += acc.watchlist_movies()
                    wl_shows += acc.watchlist_shows()
                    unread |= {k for k, n in getattr(acc, "left_out", {}).items() if n}
            except Exception:
                # Marshal back to the main thread just to flip the
                # running flag; QTimer.singleShot from a non-Qt thread
                # is safe as long as the target QObject lives there.
                ends.append(pid)
                QTimer.singleShot(0, self._on_watched_sync_failed)
                return
            mine["unread"] = unread
            try:
                # A list with rows nobody could read is not all of the
                # account's: a title it lacks may be one of them, and stays.
                if "watched_movies" in unread:
                    movies += watched.trakt_movies
                    movie_titles = {**watched.trakt_movie_titles, **movie_titles}
                if "watched_shows" in unread:
                    for tid, pairs in list(watched.trakt_episodes.items()):
                        have = shows.setdefault(tid, [])
                        have += [[s, e] for s, e in pairs if [s, e] not in have]
                    show_titles = {**watched.trakt_show_titles, **show_titles}
                if "watchlist_movies" in unread:
                    wl_movies += watchlist.trakt_movies
                if "watchlist_shows" in unread:
                    wl_shows += watchlist.trakt_shows
                watched.replace(movies, shows, movie_titles, show_titles)
                watchlist.replace(wl_movies, wl_shows)
                # Cross-device: anything the user marked 'seen (local)'
                # that has since resolved to a TMDB id but isn't on Trakt
                # yet gets pushed up now, then promoted into the Trakt
                # layer so it's never POSTed twice (which would add
                # duplicate watches).
                self._push_local_watched_to_trakt(mine)
            except Exception as e:
                # Without this the running flag stayed set and no sync ran
                # again until the app was restarted.
                log.warning("trakt: watched sync failed: %s", e)
                ends.append(pid)
                QTimer.singleShot(0, self._on_watched_sync_failed)
                return
            ends.append(pid)
            QTimer.singleShot(0, self._on_watched_sync_done)

        threading.Thread(target=worker, daemon=True).start()

    def _push_show(self, watched, tid: int, accounts: list | None = None) -> None:
        """A whole show to the accounts; *watched* has it as sent once one of
        them took it - until then the next sync sends it."""
        def taken() -> None:
            if tid in watched.pending_show_pushes():    # not unmarked meanwhile
                watched.mark_show_synced(tid)
        self._accounts_push("add_show_history", tid, accounts=accounts, taken=taken)

    def _push_to_accounts(self, method: str, *args, accounts=None) -> bool:
        """Runs on the sync worker thread: *method* on every signed-in
        account (of the profile the sync is for); True when at least one
        took it."""
        took = False
        if offline.on():
            return False
        for acc in (self._watch_accounts() if accounts is None else accounts):
            try:
                getattr(acc, method)(*args)
                took = True
            except Exception:
                continue
        return took

    def _push_local_watched_to_trakt(self, mine: dict | None = None) -> None:
        """Runs on the sync worker thread. Best-effort POST of local-only
        watched marks to the accounts (Trakt, Simkl); each accepted item is
        promoted to the Trakt layer so the next sync keeps it and we never
        double-post. *mine*: the profile's stores and accounts the sync
        started with, and the lists it could not read all of ("unread"):
        what those seem to lack may be there already - not sent."""
        mine = mine or {"watched": self.watched, "watchlist": self.watchlist,
                        "accounts": None, "trakt": self.trakt,
                        "favs": (getattr(self, "movie_favs", None),
                                 getattr(self, "series_favs", None))}
        watched, watchlist, accounts = mine["watched"], mine["watchlist"], mine["accounts"]
        unread = mine.get("unread") or ()
        movies, episodes = watched.pending_trakt_pushes()
        if "watched_movies" in unread:
            movies = []
        if "watched_shows" in unread:
            episodes = []
        for tid in movies:
            if self._push_to_accounts("add_movie_history", tid, accounts=accounts):
                watched.mark_movie_synced(tid)
        for show_id, season, episode in episodes:
            if self._push_to_accounts("add_episode_history", show_id, season,
                                      episode, accounts=accounts):
                watched.mark_episode_synced(show_id, season, episode)
        for show_id in watched.pending_show_pushes():
            if self._push_to_accounts("add_show_history", show_id, accounts=accounts):
                watched.mark_show_synced(show_id)
        wl_movies, wl_shows = watchlist.pending_trakt_pushes()
        if "watchlist_movies" in unread:
            wl_movies = []
        if "watchlist_shows" in unread:
            wl_shows = []
        for tid in wl_movies:
            if self._push_to_accounts("add_movie_watchlist", tid, accounts=accounts):
                watchlist.mark_movie_synced(tid)
        for tid in wl_shows:
            if self._push_to_accounts("add_show_watchlist", tid, accounts=accounts):
                watchlist.mark_show_synced(tid)
        # The favourites list is Trakt's own; Simkl has nothing like it.
        if mine["trakt"] is not None and mine["trakt"].is_connected():
            self._push_local_favorites_to_trakt(mine["trakt"], mine["favs"])

    def _push_local_favorites_to_trakt(self, trakt=None, stores=None) -> None:
        """Runs on the sync worker thread. Upload any movie/series
        favourite that carries a resolved tmdb id but isn't on the Trakt
        'dopeIPTV Favorites' list yet, so favourites are remembered
        across devices. Adds are idempotent, so re-runs are harmless."""
        trakt = trakt or self.trakt
        movie_favs, series_favs = stores or (self.movie_favs, self.series_favs)
        try:
            on_trakt = {"vod": set(trakt.favorite_movies()),
                        "series": set(trakt.favorite_shows())}
        except Exception:
            return
        unread = getattr(trakt, "left_out", {})
        for store, kind, what in ((movie_favs, "vod", "favorite_movies"),
                                  (series_favs, "series", "favorite_shows")):
            if store is None or unread.get(what):
                continue                # not all of the list: nothing sent
            for it in store.items():
                tid = it.get("_tmdb_id")
                if isinstance(tid, int) and tid not in on_trakt[kind]:
                    try:
                        trakt.add_favorite(tid, kind)
                    except Exception:
                        pass

    def _on_watched_sync_done(self) -> None:
        hub_of(self).end_key("watched_sync")
        if not _sync_ended(self):
            return      # the profile before's: its marks are in its own stores
        # Nudge the visible list so the newly-known 'seen' markers
        # paint without needing a category switch.
        _marks_changed(self)
        # The Watched list is built from the Trakt sets, so a fresh sync
        # means it needs rebuilding, not just repainting.
        if self.mode == "watched":
            self._load_items(self._watched_subcat)

    def _on_watched_sync_failed(self) -> None:
        hub_of(self).end_key("watched_sync")
        _sync_ended(self)

    # -- Watched (Sedda) list ------------------------------------------------

    def _reload_watched(self) -> None:
        if self.mode == "watched":
            self._load_items(self._watched_subcat)

    def _update_sync_btn(self) -> None:
        """Show the sidebar 'Sync now' button only in the Trakt-backed
        lists, and only when a Trakt account is connected."""
        cur = self.cat_list.currentItem()
        data = cur.data(Qt.ItemDataRole.UserRole) if cur else None
        show = ((self.mode == "watched" and bool(self._watch_accounts()))
                or (self.trakt.is_connected() and self.mode == "fav"
                    and isinstance(data, tuple) and data[0] == "trakt"))
        # Never on the collapsed icon rail - a red text button has no place
        # there, and it belongs to the expanded sidebar only.
        show = show and not getattr(self, "_sidebar_collapsed", False)
        self._sync_now_btn.setVisible(bool(show))

    def _sidebar_sync_now(self) -> None:
        # Force a Trakt pull (watched history + watchlist) and push any
        # local marks/favourites up; the Watched list rebuilds itself on
        # completion. In the Favorites -> Trakt view, also refetch that
        # list right away.
        self._maybe_sync_watched(force=True)
        if self.mode == "fav" and self._fav_section == "trakt":
            self._load_trakt_favorites()

    def _trakt_watched_item(self, tmdb_id: int, kind: str,
                            meta: dict | None) -> dict:
        """Build a list row for a Trakt-watched title. meta is the
        resolved {name, poster_url} or None while the tmdb-id lookup is
        still in flight (shows a placeholder that fills in on repaint)."""
        # Prefer the resolved TMDB name; fall back to the title Trakt gave us
        # (so rows are named even with no TMDB key), then a placeholder.
        name = ((meta or {}).get("name")
                or self.watched.trakt_title(tmdb_id, kind) or "…")
        poster = (meta or {}).get("poster_url")
        item = {"name": name, "_kind": kind, "_tmdb_id": tmdb_id,
                "_trakt_only": True}
        if poster:
            item["stream_icon"] = poster
        return item

    def _trakt_watched_items(self) -> list[dict]:
        """The whole Trakt watched history as list rows - movies plus one
        row per series. tmdb-ids are resolved to name + poster lazily via
        the resolver's by-id cache; unresolved rows trigger a background
        fetch and a debounced rebuild so they fill in as answers arrive."""
        def on_resolved(_meta):
            self._watched_refresh_timer.start(250)

        items: list[dict] = []
        for tid in sorted(self.watched.trakt_movies):
            meta = (self.tmdb.resolve_by_id(tid, "vod", on_resolved)
                    if self.tmdb else None)
            items.append(self._trakt_watched_item(tid, "vod", meta))
        # Shows Trakt has returned episodes for, PLUS whole-show marks we
        # pushed this session - the latter may not be reflected in the
        # /sync/watched pull yet (Trakt indexes with a short delay), so
        # include them so a just-synced series shows up immediately.
        show_ids = set(self.watched.trakt_episodes) | set(
            self.watched.synced_shows)
        for show_tid in sorted(show_ids):
            meta = (self.tmdb.resolve_by_id(show_tid, "series", on_resolved)
                    if self.tmdb else None)
            items.append(self._trakt_watched_item(show_tid, "series", meta))
        return items

    def _load_trakt_favorites(self) -> None:
        """Fetch the 'dopeIPTV Favorites' list ids from Trakt off the GUI
        thread, then build the rows (resolving names/posters by id)."""
        if not self.trakt.is_connected():
            return
        gen = self._load_gen

        def job():
            return (self.trakt.favorite_movies(), self.trakt.favorite_shows())

        def done(res):
            if (gen != self._load_gen or self.mode != "fav"
                    or self._fav_section != "trakt"):
                return
            self._fav_trakt_ids = (res[0] or [], res[1] or [])
            self._rebuild_fav_trakt()

        run_async(self.pool, job, done, lambda _e: None)

    def _rebuild_fav_trakt(self) -> None:
        if self.mode != "fav" or self._fav_section != "trakt":
            return
        movies, shows = self._fav_trakt_ids

        def on_resolved(_meta):
            self._fav_refresh_timer.start(250)

        movie_items = []
        for tid in movies:
            meta = (self.tmdb.resolve_by_id(tid, "vod", on_resolved)
                    if self.tmdb else None)
            movie_items.append(self._trakt_watched_item(tid, "vod", meta))
        series_items = []
        for tid in shows:
            meta = (self.tmdb.resolve_by_id(tid, "series", on_resolved)
                    if self.tmdb else None)
            series_items.append(self._trakt_watched_item(tid, "series", meta))
        # Split into Movies and Series under headers, like the other views.
        self._show_grouped(
            [("fav_movies", "vod", "vod", self._search_filter(movie_items)),
             ("fav_series", "series", "series",
              self._search_filter(series_items))],
            "fav")

    @staticmethod
    def _merge_watched(local: list[dict],
                       trakt: list[dict]) -> list[dict]:
        """Local snapshots first (they carry provider ids so they're
        playable), then Trakt-only rows whose tmdb-id isn't already
        covered by a local entry."""
        seen = {(x.get("_kind"), x.get("_tmdb_id"))
                for x in local if x.get("_tmdb_id") is not None}
        merged = list(local)
        for t in trakt:
            if (t.get("_kind"), t.get("_tmdb_id")) in seen:
                continue
            merged.append(t)
        return merged

    def is_movie_watched(self, item: dict) -> bool:
        if not item:
            return False
        if item.get("_played"):
            return True          # a media server says so (mw_media)
        if self.watched.is_movie_watched(self._tmdb_id_for_item(item, "vod")):
            return True
        sid = item.get("stream_id", item.get("_sid"))
        try:
            return self.watched.is_movie_watched_by_stream(int(sid), item.get("_source"))
        except (TypeError, ValueError):
            return False

    def show_watched_count(self, item: dict) -> int:
        if not item:
            return 0
        count = self.watched.show_watched_count(
            self._tmdb_id_for_item(item, "series"))
        if count > 0:
            return count
        if item.get("_played"):
            return 1             # a media server: every episode seen
        # Fall back to the stream-id local mark so a series marked
        # watched before TMDB resolved still shows a badge (count 1).
        sid = item.get("series_id") or item.get("stream_id") or item.get("_sid")
        try:
            if self.watched.is_series_watched_by_stream(int(sid), item.get("_source")):
                return 1
        except (TypeError, ValueError):
            pass
        return 0

    def _series_seen_whole(self, series: dict | None = None) -> bool:
        """Whether the series an episode belongs to (*series*, else the one
        in context) is marked watched as a whole - its own Mark as watched,
        by its id or as TMDB's whole show, or a media server's played
        series: then every episode of it counts as watched."""
        series = self.series_ctx if series is None else series
        if not isinstance(series, dict) or not series:
            return False
        if series.get("_played"):
            return True
        sid = series.get("series_id") or series.get("stream_id")
        try:
            if self.watched.is_series_watched_by_stream(int(sid)):
                return True
        except (TypeError, ValueError):
            pass
        tid = self._tmdb_id_for_item(series, "series")
        return isinstance(tid, int) and (tid in self.watched.local_shows
                                         or tid in self.watched.synced_shows)

    def is_episode_watched(self, item: dict) -> bool:
        if item and item.get("_played"):
            return True          # a media server says so (mw_media)
        if not item or not self.series_ctx:
            return False
        if self._series_seen_whole():
            return True
        if self.tmdb:
            show_title = (self.series_ctx.get("name")
                          or self.series_ctx.get("title") or "")
            show_id = self.tmdb.tmdb_id_for(show_title, "series")
            try:
                season = int(item.get("season"))
                episode = int(item.get("episode_num"))
                if self.watched.is_episode_watched(show_id, season, episode):
                    return True
            except (TypeError, ValueError):
                pass
        eid = item.get("id")
        try:
            return self.watched.is_episode_watched_by_stream(int(eid))
        except (TypeError, ValueError):
            return False

    def watched_source(self, item: dict, kind: str) -> str | None:
        """'trakt' if this row is watched according to Trakt, 'local' if
        it's only a local in-app mark, else None. Lets the delegate
        colour the badge differently so a Trakt-synced 'seen' reads
        distinctly from a local-only one."""
        if kind == "history":
            hk = item.get("_kind")
            kind = {"movie": "vod", "series": "series"}.get(hk, hk)
        if kind == "vod":
            if not self.is_movie_watched(item):
                return None
            tid = self._tmdb_id_for_item(item, "vod")
            if isinstance(tid, int) and tid in self.watched.trakt_movies:
                return "trakt"
            return "local"
        if kind == "series":
            tid = self._tmdb_id_for_item(item, "series")
            if isinstance(tid, int) and (
                    self.watched.trakt_episodes.get(tid)
                    or tid in self.watched.synced_shows):
                return "trakt"
            if self.show_watched_count(item) > 0:
                return "local"
            return None
        if kind == "episode":
            if not self.is_episode_watched(item):
                return None
            tid = self._show_tmdb_id_for_episode()
            try:
                pair = (int(item.get("season")), int(item.get("episode_num")))
            except (TypeError, ValueError):
                pair = None
            if (isinstance(tid, int) and pair is not None
                    and pair in (self.watched.trakt_episodes.get(tid) or set())):
                return "trakt"
            if isinstance(tid, int) and tid in self.watched.synced_shows \
                    and self._series_seen_whole():
                return "trakt"                  # the whole show, on Trakt too
            return "local"
        return None

    def is_favorite_item(self, item: dict, kind: str) -> bool:
        """Whether the row is a favourite (its gold star) - routed to the
        right store: channels, movies (stream_id) or series (series_id)."""
        if not item:
            return False
        if item.get("_xs"):
            # Another source's channel (Every source): its own source's star.
            return self._xs_is_favorite(item)
        if kind == "history":
            hk = item.get("_kind")
            kind = {"movie": "vod", "series": "series"}.get(hk, hk)
        if kind in ("live", "fav"):
            return self.favs.is_favorite(item.get("stream_id"))
        if kind == "vod":
            return self.movie_favs.is_favorite(item.get("stream_id"))
        if kind == "series":
            return self.series_favs.is_favorite(item.get("series_id"))
        if kind == "radio":
            return self.radio_favs.is_favorite(item.get("stationuuid"))
        if kind == "web":
            return self.web_favs.is_favorite(item.get("url"))
        return False

    def is_item_on_watchlist(self, item: dict, kind: str) -> bool:
        """Unified predicate the delegate calls once per paint - answers
        whether the given item is on the Watch Later list (its clock
        marker). Only movie/series rows can be on the list."""
        if kind == "vod":
            return self.is_on_watchlist(item, "vod")
        if kind == "series":
            return self.is_on_watchlist(item, "series")
        if kind == "history":
            hk = item.get("_kind")
            if hk == "movie":
                return self.is_on_watchlist(item, "vod")
            if hk == "series":
                return self.is_on_watchlist(item, "series")
        return False

    def _tmdb_id_for_item(self, item: dict, kind: str) -> int | None:
        if not item:
            return None
        # Snapshots (Watch Later / Watched / Trakt rows) already carry a
        # resolved tmdb id - trust it directly so mark/unmark and the
        # badges work even without a title-search cache hit.
        tid = item.get("_tmdb_id")
        if isinstance(tid, int):
            return tid
        if not self.tmdb:
            return None
        title = item.get("name") or item.get("title") or ""
        return self.tmdb.tmdb_id_for(title, kind)

    def _show_tmdb_id_for_episode(self) -> int | None:
        if not self.tmdb or not self.series_ctx:
            return None
        show_title = (self.series_ctx.get("name")
                      or self.series_ctx.get("title") or "")
        return self.tmdb.tmdb_id_for(show_title, "series")

    # -- mark-as-watched (local toggle + optional Trakt push) -----------------

    @staticmethod
    def _trakt_push(fn) -> None:
        """Fire a Trakt mutation on a daemon thread (killed instantly on
        quit, so a mid-flight request never crashes teardown)."""
        if offline.on():
            return                      # offline mode: nothing sent (core/offline.py)

        def job():
            try:
                fn()
            except Exception:
                pass
        threading.Thread(target=job, daemon=True).start()

    def _resolve_tmdb_id_async(self, item: dict, kind: str,
                               on_id) -> None:
        """Look a provider title up on TMDB (search -> id) off the GUI
        thread and hand the resolved id (or None) back on the main
        thread. Used by the '+Trakt' mark path when the poster hasn't
        resolved yet so choosing 'seen (Trakt)' still reaches Trakt."""
        title = item.get("name") or item.get("title") or ""
        if not title or not self.tmdb:
            on_id(None)
            return

        def job():
            cleaned, year = PosterResolver.clean_title(title)
            details = self.tmdb.client.fetch_details(
                cleaned or title, kind, year)
            return details.get("tmdb_id") if details else None

        run_async(self.pool, job, on_id, lambda _e: on_id(None))

    def _mark_movie_watched(self, item: dict,
                            push_to_trakt: bool) -> None:
        item = _with_its_id(item, "vod")
        self._ms_mark(item, True, "movie")
        tid = self._tmdb_id_for_item(item, "vod")
        if tid is not None:
            self.watched.mark_movie_local(tid)
        else:
            # Local mark works even before TMDB resolves - key on the
            # provider stream_id so the badge is immediate.
            sid = item.get("stream_id")
            try:
                self.watched.mark_movie_local_by_stream(int(sid), item.get("_source"))
            except (TypeError, ValueError):
                return
        self.watched.add_local_item(item, "vod", tid)
        # Watched: off Mine's queue (Watch later), if it is on it.
        getattr(self, "_mitt_watched", lambda *_a: None)(item, "vod")
        if push_to_trakt and self._watch_accounts():
            if tid is not None:
                self._accounts_push("add_movie_history", tid)
            elif self.tmdb is not None:
                # Not resolved yet - look the id up on demand, then
                # upgrade the local mark to tmdb-keyed and push: into the
                # marks and accounts of the profile marking it, whoever is
                # in use when the answer comes.
                watched, accounts = self.watched, self._watch_accounts()
                self._resolve_tmdb_id_async(
                    item, "vod",
                    lambda tid: self._on_movie_id_for_trakt(item, tid, watched, accounts))
            else:
                self._error(tr("mark_needs_tmdb"))
        _marks_changed(self)

    def _on_movie_id_for_trakt(self, item: dict, tid: int | None,
                               watched=None, accounts: list | None = None) -> None:
        if not isinstance(tid, int):
            self._error(tr("mark_needs_tmdb"))
            return
        if watched is None:
            watched = self.watched
        watched.mark_movie_local(tid)
        watched.add_local_item(item, "vod", tid)
        self._accounts_push("add_movie_history", tid, accounts=accounts)
        _marks_changed(self)

    def _unmark_movie_watched(self, item: dict,
                              push_to_trakt: bool) -> None:
        item = _with_its_id(item, "vod")
        self._ms_mark(item, False, "movie")
        tid = self._tmdb_id_for_item(item, "vod")
        if tid is not None:
            self.watched.unmark_movie(tid)
        sid = item.get("stream_id")
        try:
            self.watched.unmark_movie_by_stream(int(sid), item.get("_source"))
        except (TypeError, ValueError):
            pass
        self.watched.remove_local_item("vod", tid, item.get("stream_id"),
                                       item.get("_source"))
        if push_to_trakt and tid is not None:
            self._accounts_push("remove_movie_history", tid)
        _marks_changed(self)

    def _mark_episode_watched(self, item: dict,
                              push_to_trakt: bool) -> None:
        self._ms_mark(item, True, "episode")
        sid = self._show_tmdb_id_for_episode()
        try:
            season = int(item.get("season"))
            episode = int(item.get("episode_num"))
        except (TypeError, ValueError):
            season = episode = None
        if sid is not None and season is not None:
            self.watched.mark_episode_local(sid, season, episode)
        else:
            eid = item.get("id")
            try:
                self.watched.mark_episode_local_by_stream(int(eid), item.get("_source"))
            except (TypeError, ValueError):
                return
        # Watching an episode means the show belongs in the local
        # watched list - snapshot the series (one row per show).
        if self.series_ctx:
            series = ({**self.series_ctx, "_source": item["_source"]} if item.get("_source")
                      else self.series_ctx)
            self.watched.add_local_item(series, "series", sid)
        if (push_to_trakt and season is not None
                and self._watch_accounts()):
            if sid is not None:
                self._accounts_push("add_episode_history", sid, season, episode)
            elif self.tmdb is not None and self.series_ctx is not None:
                # The series and the profile asked for, kept to the answer.
                series, watched = self.series_ctx, self.watched
                accounts = self._watch_accounts()
                self._resolve_tmdb_id_async(
                    series, "series",
                    lambda tid, s=season, e=episode: self._on_show_id_for_trakt(
                        series, tid, s, e, watched, accounts))
            else:
                self._error(tr("mark_needs_tmdb"))
        _marks_changed(self)

    def _on_show_id_for_trakt(self, series_item: dict, tid: int | None,
                              season: int, episode: int, watched=None,
                              accounts: list | None = None) -> None:
        if not isinstance(tid, int):
            self._error(tr("mark_needs_tmdb"))
            return
        if watched is None:
            watched = self.watched
        watched.mark_episode_local(tid, season, episode)
        watched.add_local_item(series_item, "series", tid)
        self._accounts_push("add_episode_history", tid, season, episode, accounts=accounts)
        _marks_changed(self)

    def _unmark_episode_watched(self, item: dict,
                                push_to_trakt: bool) -> None:
        if self._series_seen_whole():
            self._series_whole_to_episodes(item)
        self._ms_mark(item, False, "episode")
        sid = self._show_tmdb_id_for_episode()
        try:
            season = int(item.get("season"))
            episode = int(item.get("episode_num"))
        except (TypeError, ValueError):
            season = episode = None
        if sid is not None and season is not None:
            self.watched.unmark_episode(sid, season, episode)
        eid = item.get("id")
        try:
            self.watched.unmark_episode_by_stream(int(eid))
        except (TypeError, ValueError):
            pass
        # Drop the series from the local watched list only once no
        # episodes remain watched and it isn't marked as a whole-show.
        if self.series_ctx:
            series_sid = (self.series_ctx.get("series_id")
                          or self.series_ctx.get("stream_id"))
            still_watched = (
                (isinstance(sid, int) and self.watched.show_watched_count(sid))
                or self.watched.is_series_watched_by_stream(
                    self._as_int(series_sid)))
            if not still_watched:
                self.watched.remove_local_item("series", sid, series_sid)
        if push_to_trakt and sid is not None and season is not None:
            self._accounts_push("remove_episode_history", sid, season, episode)
        _marks_changed(self)

    def _known_episodes(self, series: dict) -> list[dict]:
        """The episodes of *series* the window holds now, nothing asked of
        the provider: its page's, else its page's answer kept for a few
        minutes, else the list's when it shows that series' episodes."""
        sid = str(series.get("series_id") or series.get("stream_id") or "")
        if not sid:
            return []
        page_ctx = getattr(self, "_sp_ctx", None) or {}
        if str(page_ctx.get("series_id") or "") == sid and getattr(self, "_sp_seasons", None):
            return [e for s in self._sp_seasons for e in s.episodes]
        hit = (getattr(self, "_sp_cache", None) or {}).get((id(self.client), sid))
        if hit is not None:
            try:
                return list(self._episode_rows(hit[1], series))
            except Exception:
                log.debug("watched: episodes from the page's answer", exc_info=True)
        ctx = self.series_ctx or {}
        if str(ctx.get("series_id") or ctx.get("stream_id") or "") == sid:
            return [it for it in (getattr(self, "all_items", None) or [])
                    if isinstance(it, dict) and it.get("episode_num") is not None]
        return []

    def _series_whole_to_episodes(self, but: dict) -> None:
        """One episode unmarked of a series marked watched as a whole: the
        whole mark lifted and every other episode the window knows of
        marked on its own, so only that one goes back to unwatched."""
        series = self.series_ctx or {}
        key = str(but.get("id") or "")
        pair = (but.get("season"), but.get("episode_num"))
        others = [ep for ep in self._known_episodes(series)
                  if not (str(ep.get("id") or "") == key and key)
                  and not (key == "" and (ep.get("season"), ep.get("episode_num")) == pair)]
        tid = self._show_tmdb_id_for_episode()
        if not isinstance(tid, int):
            tid = self._tmdb_id_for_item(series, "series")
        pairs: list[tuple[int, int]] = []
        streams: list[int] = []
        for ep in others:
            try:
                p = (int(ep.get("season")), int(ep.get("episode_num")))
            except (TypeError, ValueError):
                p = None
            if isinstance(tid, int) and p is not None:
                pairs.append(p)
            else:
                try:
                    streams.append(int(ep.get("id")))
                except (TypeError, ValueError):
                    continue
        try:
            self.watched.unmark_series_by_stream(int(series.get("series_id")
                                                     or series.get("stream_id")))
        except (TypeError, ValueError):
            pass
        if isinstance(tid, int) and (tid in self.watched.local_shows
                                     or tid in self.watched.synced_shows):
            self.watched.unmark_show(tid)
        series.pop("_played", None)
        self.watched.mark_episodes_local(tid, pairs, streams)
        log.info("watched: one episode unmarked of a series seen whole - %d others "
                 "kept watched on their own", len(pairs) + len(streams))

    def _mark_series_watched(self, item: dict,
                             push_to_trakt: bool) -> None:
        """'Seen the whole show' toggle. Locally it's a stream-keyed
        flag; the +Trakt variant marks the entire show watched on Trakt
        (a show payload adds every aired episode)."""
        item = _with_its_id(item, "series")
        self._ms_mark(item, True, "series")
        sid = item.get("series_id") or item.get("stream_id")
        try:
            self.watched.mark_series_local_by_stream(int(sid), item.get("_source"))
        except (TypeError, ValueError):
            return
        tid = self._tmdb_id_for_item(item, "series")
        self.watched.add_local_item(item, "series", tid)
        getattr(self, "_mitt_watched", lambda *_a: None)(item, "series")   # the whole show
        if isinstance(tid, int):
            # Record the whole-show mark (tmdb-keyed) so the periodic sync
            # can push it to Trakt even if the user chose the local-only
            # variant; the +Trakt variant also pushes right away.
            self.watched.mark_show_local(tid)
            if push_to_trakt and self._watch_accounts():
                self._push_show(self.watched, tid)
        elif self.tmdb is not None:
            # No cached id yet - resolve it in the background so the show
            # can still reach Trakt (now if +Trakt, otherwise on the next
            # sync). Without a resolved id there's nothing Trakt can key
            # on, hence the mark_needs_tmdb notice only for the +Trakt
            # variant when we have no resolver at all.
            watched, accounts = self.watched, self._watch_accounts()
            self._resolve_tmdb_id_async(
                item, "series",
                lambda rid: self._on_series_id_resolved(item, rid,
                                                        push_to_trakt, watched, accounts))
        elif push_to_trakt:
            self._error(tr("mark_needs_tmdb"))
        _marks_changed(self)

    def _on_series_id_resolved(self, item: dict, tid: int | None,
                               push_to_trakt: bool, watched=None,
                               accounts: list | None = None) -> None:
        if not isinstance(tid, int):
            if push_to_trakt:
                self._error(tr("mark_needs_tmdb"))
            return
        if watched is None:
            watched = self.watched
        if accounts is None:
            accounts = self._watch_accounts()
        watched.mark_show_local(tid)
        watched.add_local_item(item, "series", tid)
        if push_to_trakt and accounts:
            self._push_show(watched, tid, accounts)
        _marks_changed(self)

    def _unmark_series_watched(self, item: dict,
                               push_to_trakt: bool) -> None:
        item = _with_its_id(item, "series")
        self._ms_mark(item, False, "series")
        sid = item.get("series_id") or item.get("stream_id")
        try:
            self.watched.unmark_series_by_stream(int(sid), item.get("_source"))
        except (TypeError, ValueError):
            pass
        # The whole series unwatched: its episodes' own marks too, those the
        # window knows of (TMDB-keyed ones go with the show below).
        ids = []
        for ep in self._known_episodes(item):
            try:
                ids.append(int(ep.get("id")))
            except (TypeError, ValueError):
                continue
        self.watched.unmark_episodes_by_stream(ids)
        # Also clear any TMDB-keyed per-episode marks + whole-show mark
        # for this show so the badge disappears immediately.
        tid = self._tmdb_id_for_item(item, "series")
        if isinstance(tid, int):
            for ep_set in (self.watched.trakt_episodes,
                           self.watched.local_episodes):
                ep_set.pop(tid, None)
            self.watched.unmark_show(tid)
            self.watched._save()
        self.watched.remove_local_item(
            "series", tid, item.get("series_id") or item.get("stream_id"), item.get("_source"))
        if push_to_trakt and isinstance(tid, int):
            self._accounts_push("remove_show_history", tid)
        _marks_changed(self)

    # -- Watch Later (local toggle + optional Trakt push) --------------------

    def is_on_watchlist(self, item: dict, kind: str) -> bool:
        tid = self._tmdb_id_for_item(item, kind)
        sid = (item.get("stream_id") if kind == "vod"
               else item.get("series_id"))
        if sid is None:
            sid = item.get("_sid")      # another source's row (_own_source_rows)
        try:
            sid_int = int(sid) if sid is not None else None
        except (TypeError, ValueError):
            sid_int = None
        if kind == "vod":
            return self.watchlist.has_movie(tid, sid_int, item.get("_source"))
        if kind == "series":
            return self.watchlist.has_show(tid, sid_int, item.get("_source"))
        return False

    def _add_watchlist(self, item: dict, kind: str,
                       push_to_trakt: bool) -> None:
        item = _with_its_id(item, kind)
        tid = self._tmdb_id_for_item(item, kind)
        if kind == "vod":
            self.watchlist.add_movie_local(item, tid)
            method = "add_movie_watchlist"
        else:
            self.watchlist.add_show_local(item, tid)
            method = "add_show_watchlist"
        self._refresh_nav_status()      # Watch later's count
        if push_to_trakt:
            if tid is None:
                self._error(tr("mark_needs_tmdb"))
            else:
                self._accounts_push(method, tid)

    def _remove_watchlist(self, item: dict, kind: str,
                          push_to_trakt: bool) -> None:
        tid = self._tmdb_id_for_item(item, kind)
        sid = (item.get("stream_id") if kind == "vod"
               else item.get("series_id"))
        if sid is None:
            sid = item.get("_sid")      # another source's row (_own_source_rows)
        try:
            sid_int = int(sid) if sid is not None else None
        except (TypeError, ValueError):
            sid_int = None
        if kind == "vod":
            self.watchlist.remove_movie(tid, sid_int, item.get("_source"))
            method = "remove_movie_watchlist"
        else:
            self.watchlist.remove_show(tid, sid_int, item.get("_source"))
            method = "remove_show_watchlist"
        self._refresh_nav_status()      # Watch later's count
        if push_to_trakt and tid is not None:
            self._accounts_push(method, tid)
        # If we're currently in the Watch Later view, drop the row.
        if self.mode == "watchlist":
            self._load_items(getattr(self, "_watchlist_subcat", None))

    def _trakt_browser_auth_dialog(self, parent) -> None:
        """Sign in to Trakt through the browser (OAuth authorization-code with
        a loopback redirect). Opens trakt.tv's approve page; because the
        browser already carries the user's Trakt session they just click
        'Yes' - no code, no password. A one-shot local server on OAUTH_PORT
        catches the redirect (for the bundled app, the project's site hands
        it on: see trakt.WEB_REDIRECT_URI) and we swap the code for tokens.
        Falls back to the device-code dialog for anyone who'd rather type a
        code."""
        if not self.trakt.client_id:
            message_box.information(parent, "Trakt", tr("msg_trakt_enter_creds"))
            return
        # The account of the profile signing in, whoever is in use by the
        # time the browser hands the code back (a switch from the phone).
        trakt, gen = self.trakt, getattr(self, "_profile_gen", 0)

        d = QDialog(parent)
        d.setWindowTitle(tr("trakt_connect_title"))
        d.setMinimumWidth(400)
        lay = QVBoxLayout(d)
        info = QLabel(tr("trakt_browser_opening"))
        info.setWordWrap(True)
        info.setStyleSheet("font-size:13px;")
        lay.addWidget(info)

        row = QHBoxLayout()
        code_btn = QPushButton(tr("trakt_use_code_instead"))
        row.addWidget(code_btn)
        row.addStretch(1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        row.addWidget(buttons)
        lay.addLayout(row)

        state = {"cancelled": False, "token": secrets.token_urlsafe(16)}
        # PKCE: the challenge goes out with the sign-in page, the verifier
        # stays here until the code comes back.
        verifier, challenge = new_pkce_pair()

        def cancel() -> None:
            state["cancelled"] = True
            d.reject()

        buttons.rejected.connect(cancel)

        def use_code() -> None:
            state["cancelled"] = True
            d.reject()
            self._trakt_device_auth_dialog(parent)

        code_btn.clicked.connect(use_code)

        def captured(params) -> None:
            if state["cancelled"]:
                return
            if not params:
                info.setText(tr("trakt_timed_out"))
                return
            if params.get("error"):
                info.setText(tr("trakt_denied"))
                return
            if not hmac.compare_digest(str(params.get("state") or "").encode("utf-8"),
                                       state["token"].encode("utf-8")):
                # Mismatched state: never trust the code (CSRF guard).
                info.setText(tr("trakt_login_failed", msg="state mismatch"))
                return
            info.setText(tr("trakt_finishing"))
            run_async(
                self.pool,
                lambda code=params.get("code", ""): trakt.exchange_code(
                    code, verifier),
                exchanged, exchange_failed)

        def capture_failed(msg) -> None:
            if not state["cancelled"]:
                info.setText(tr("trakt_port_busy", port=OAUTH_PORT))

        def exchanged(_data) -> None:
            if state["cancelled"]:
                return
            info.setText(tr("trakt_connected_excl"))
            # Signed in for the profile that asked; another in use by now
            # syncs at its own time, not with this account.
            if gen == getattr(self, "_profile_gen", 0):
                self._maybe_sync_watched(force=True)
            QTimer.singleShot(700, d.accept)

        def exchange_failed(msg) -> None:
            if not state["cancelled"]:
                info.setText(plain_text(tr("trakt_login_failed", msg=msg)))

        # However the dialog goes away - Cancel, Escape or the window's close
        # button - the listener must stop. Only Cancel used to say so, and
        # closing the window left it holding the port for three minutes: the
        # next attempt reported the port busy.
        d.finished.connect(lambda _r: state.__setitem__("cancelled", True))
        # Start the loopback listener first, then open the browser so the
        # server is already waiting when Trakt redirects back.
        from ..providers.oauth_loopback import capture_oauth_redirect
        run_async(
            self.pool,
            lambda: capture_oauth_redirect(
                OAUTH_PORT, timeout=180.0,
                should_cancel=lambda: state["cancelled"], state=state["token"]),
            captured, capture_failed)
        open_url(trakt.authorize_url(state["token"], challenge))
        d.exec()

    def _trakt_device_auth_dialog(self, parent) -> None:
        d = QDialog(parent)
        d.setWindowTitle(tr("trakt_connect_title"))
        d.setMinimumWidth(380)
        lay = QVBoxLayout(d)
        info = QLabel(tr("trakt_requesting_code"))
        info.setWordWrap(True)
        info.setStyleSheet("font-size:13px;")
        lay.addWidget(info)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.rejected.connect(d.reject)
        lay.addWidget(buttons)

        state = {"cancelled": False, "device_code": None,
                 "interval": 5, "expires_at": 0.0}
        # The account of the profile signing in (see the browser's).
        trakt = self.trakt

        def poll() -> None:
            if state["cancelled"] or not state["device_code"]:
                return
            if time.time() > state["expires_at"]:
                info.setText(tr("trakt_code_expired"))
                return
            run_async(self.pool,
                      lambda: trakt.poll_device_token(
                          state["device_code"]),
                      poll_done, poll_failed)

        def poll_done(data) -> None:
            if state["cancelled"]:
                return
            if data is None:
                QTimer.singleShot(state["interval"] * 1000, poll)
                return
            info.setText(tr("trakt_connected_excl"))
            QTimer.singleShot(700, d.accept)

        def poll_failed(msg) -> None:
            if not state["cancelled"]:
                info.setText(plain_text(tr("trakt_login_failed", msg=msg)))

        def started(data) -> None:
            if state["cancelled"]:
                return
            state["device_code"] = data["device_code"]
            state["interval"] = data.get("interval", 5)
            state["expires_at"] = time.time() + data.get("expires_in", 600)
            show, page = device_pages(data)
            info.setText(
                tr("trakt_enter_code", url=html.escape(str(show)),
                   code=html.escape(str(data['user_code']))))
            open_url(page)
            QTimer.singleShot(state["interval"] * 1000, poll)

        def start_failed(msg) -> None:
            if not state["cancelled"]:
                info.setText(plain_text(tr("trakt_could_not_start", msg=msg)))

        # Closed any way at all: stop polling (see the browser dialog).
        d.finished.connect(lambda _r: state.__setitem__("cancelled", True))
        run_async(self.pool, trakt.start_device_auth,
                  started, start_failed)
        d.exec()

    def _open_trakt_dialog(self, parent) -> None:
        if not self.trakt.is_connected():
            message_box.information(
                parent, "Trakt", tr("msg_connect_trakt_first"))
            return
        d = QDialog(parent)
        d.setWindowTitle(tr("trakt_watchlist_title"))
        d.setMinimumSize(480, 500)
        lay = QVBoxLayout(d)
        tw = QTabWidget()
        lay.addWidget(tw)
        wl_list = QListWidget()
        hist_list = QListWidget()
        wl_list.setAccessibleName(tr("trakt_tab_watchlist"))
        hist_list.setAccessibleName(tr("nav_history"))
        tw.addTab(wl_list, tr("trakt_tab_watchlist"))
        tw.addTab(hist_list, tr("nav_history"))
        status = QLabel(tr("common_loading"))
        status.setTextFormat(Qt.TextFormat.PlainText)      # the service's words
        status.setStyleSheet(f"color:{P['muted2']}; font-size:11px;")
        lay.addWidget(status)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(d.reject)
        buttons.accepted.connect(d.accept)
        lay.addWidget(buttons)

        def fmt_watchlist(e) -> str:
            for kind in ("movie", "show"):
                if e.get(kind):
                    x = e[kind]
                    return f"{x.get('title')} ({x.get('year') or '?'})"
            return "?"

        def fmt_history(e) -> str:
            watched = str(e.get("watched_at") or "")[:10]
            if e.get("movie"):
                m = e["movie"]
                return f"{watched}  {m.get('title')} ({m.get('year') or '?'})"
            if e.get("episode") and e.get("show"):
                ep, s = e["episode"], e["show"]
                return (f"{watched}  {s.get('title')} "
                        f"S{ep.get('season')}E{ep.get('number')} - "
                        f"{ep.get('title') or ''}")
            return watched or "?"

        # Opened from Settings, it goes with that window (deleted a while
        # after it closed): an answer after that has nowhere to go.
        def load_failed(msg) -> None:
            if sip.isdeleted(status):
                return
            status.setText(tr("trakt_load_failed", msg=msg))

        def load_history(items) -> None:
            if sip.isdeleted(hist_list) or sip.isdeleted(status):
                return
            hist_list.clear()
            for e in items:
                hist_list.addItem(fmt_history(e))
            status.setText("")

        def load_watchlist(items) -> None:
            if sip.isdeleted(wl_list):
                return
            wl_list.clear()
            for e in items:
                wl_list.addItem(fmt_watchlist(e))
            run_async(self.pool, lambda: self.trakt.history(50),
                      load_history, load_failed)

        run_async(self.pool, self.trakt.watchlist,
                  load_watchlist, load_failed)
        d.exec()
