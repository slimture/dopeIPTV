"""MainWindow mixin: the paired server's library in Local files (services/
server_library.py on the server; core/server_link.library here). While this
computer is paired with a server that may be watched through - not as a
child's device, never in a kids profile, which plays no local file
(mw_profiles' KIDS_NEVER) - and the server shares films or videos, Local
files has two libraries that never mix, as Music and Recordings have them
(ui/mw_music_server.py, ui/mw_rec_server.py): this computer's folders
(``OWN``) and the server's (``SERVER``), one shown at a time, picked under
LIBRARY in the left column - the server's with how much it shares
(``LIB_KEY`` the one shown last). Nothing is said of a server that never
answered or shares nothing.

The server's library has its films, its series and its other videos as
its categories (``cat_of``: ``ROOT`` and the kind; ``_hs_lib_at``: where in
it one stands - a series opens on its episodes, with a way back); its
header carries the server's pill and "plays through the home server". It is
asked, off the window's thread, as Local files shows (at most every
``LOOK_S``) and with Rescan; what it said last stays shown when it does not
answer. A file plays from the server through the app's own relay on
loopback (core/server_relay.py: pinned TLS, ``Range``), as the server's
recordings do: its resume point this profile's under the server's id and
the file's, nothing in History - the relay's address changes from run to
run. A poster comes from the server once, into the app's own cache, and is
shown from there (``_hs_lib_poster``). Everything the server says is plain
text.
"""
from __future__ import annotations

import hashlib
import os
import time
from typing import Any

from ..core.log import log
from ..core.workers import run_async
from ..i18n import tr

#: What the server's library's categories in Local files' column begin with.
ROOT = "__server_library__"
#: Its three categories.
FILMS, SERIES, VIDEOS = "films", "series", "videos"
#: Their words.
KIND_WORDS = {FILMS: "nav_movies", SERIES: "nav_series", VIDEOS: "hs_lib_videos"}
#: Posters fetched at most at once, and kept per run.
POSTERS_AT_ONCE = 4
#: The two libraries.
OWN, SERVER = "own", "server"
#: The library shown last (this computer's choice).
LIB_KEY = "local_library"
#: The server asked again at most this often as Local files shows (seconds).
LOOK_S = 30.0


def cat_of(kind: str) -> str:
    """The category of the server's library holding *kind*."""
    return f"{ROOT}:{kind}"


def kind_of(cat: Any) -> str:
    """The kind a category of the server's library holds ("" for another)."""
    if not isinstance(cat, str) or not cat.startswith(ROOT + ":"):
        return ""
    kind = cat[len(ROOT) + 1:]
    return kind if kind in KIND_WORDS else ""


def _sl() -> Any:
    from ..core import server_link
    return server_link


class _HomeLibraryMixin:
    """The server's library in Local files (the module's docstring)."""

    _hs_lib_at: tuple = ()
    #: The file played last and where in the library it was played from.
    _hs_lib_played: tuple = ()
    _hs_lib_got: Any = None
    _hs_lib_loading = False
    _hs_lib_eps: dict | None = None
    _hs_lib_asked = 0.0
    #: The library Local files shows, and whether one was picked since the
    #: window came up.
    _local_at = OWN
    _local_srv_picked = False

    # -- the row ----------------------------------------------------------------------------
    def _hs_lib_row(self) -> tuple[str, str] | None:
        """(its words, ROOT) while the paired server may be watched here."""
        paired = self._hs_paired() if hasattr(self, "_hs_paired") else None
        if paired is None or paired.kids or not paired.may("watch"):
            return None
        kids = getattr(self, "_hs_kids_here", None)
        if callable(kids) and kids():
            return None
        return f"{tr('hs_title')} · {paired.name}", ROOT

    def _hs_lib_here(self) -> bool:
        return getattr(self, "mode", "") == "local" and \
            bool(kind_of(getattr(self, "_current_cat", None)))

    # -- the two libraries ------------------------------------------------------------------
    def _local_srv_offered(self) -> bool:
        """Whether LIBRARY is in Local files' column: the server may be
        watched here, answered, and shares films or videos."""
        if self._hs_lib_row() is None:
            return False
        paired, got = self._hs_paired(), self._hs_lib_got
        return got is not None and got[0] == paired.sid and bool(got[1])

    def _local_server_shown(self) -> bool:
        return self._local_at == SERVER and self._local_srv_offered()

    def _hs_lib_kinds(self) -> list[tuple[str, int]]:
        """The server's categories that hold something, and how much."""
        got = self._hs_lib_got
        if got is None:
            return []
        _sid, _on, films, series, videos = got
        return [(k, n) for k, n in ((FILMS, len(films)), (SERIES, len(series)),
                                    (VIDEOS, len(videos))) if n]

    def _local_srv_wanted(self) -> bool:
        """The server's library was the one shown last, and none was picked
        since the window came up: it is shown again."""
        settings = getattr(self, "settings", None)
        last = str(settings.value(LIB_KEY, OWN) or OWN) if settings is not None else OWN
        return last == SERVER and not self._local_srv_picked

    def _local_library_pick(self, which: str, picked: bool = True) -> None:
        """This computer's folders or the server's library shown."""
        if which == SERVER and not self._local_srv_offered():
            which = OWN
        if picked:
            self._local_srv_picked = True
        if which == self._local_at:
            self._local_side_libs_refresh()
            return
        self._local_at = which
        settings = getattr(self, "settings", None)
        if settings is not None:
            settings.setValue(LIB_KEY, which)
        self._last_cat.pop("local", None)
        clear = getattr(self, "_local_clear_search", None)
        if callable(clear):
            clear()
        if getattr(self, "mode", "") == "local":
            self._load_categories()
            page = getattr(self, "_lp_page", None)
            if page is not None:
                page.scroll_to_top()

    def _local_side_lib_pick(self, item: Any) -> None:
        from PyQt6.QtCore import Qt
        if item is not None and getattr(self, "mode", "") == "local":
            self._local_library_pick(str(item.data(Qt.ItemDataRole.UserRole) or OWN))

    def _local_side_libs_refresh(self) -> None:
        """LIBRARY in the left column: in Local files while the server
        shares its films and videos, the server's with how much, the one
        shown picked - as Music's and Recordings'."""
        side = getattr(self, "_local_side_libs", None)
        if side is None:
            return
        offered = getattr(self, "mode", "") == "local" and self._local_srv_offered()
        self._local_side_lib_title.setVisible(offered)
        side.setVisible(offered)
        if not offered:
            return
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QListWidgetItem

        from .mw_music_server import COUNT_ROLE, _icon_of
        from .theme import P
        paired = self._hs_paired()
        n = sum(k[1] for k in self._hs_lib_kinds())
        rows = [(OWN, tr("set_card_this_computer"), None),
                (SERVER, f"{tr('hs_title')} · {paired.name}", n)]
        title = tr("local_place_library")
        signature = (tuple(rows), title, P["text2"], P["accent"])
        if self.__dict__.get("_local_side_libs_sig") != signature:
            self._local_side_libs_sig = signature
            self._local_side_lib_title.setText(title.upper())
            side.setAccessibleName(title)
            side.clear()
            for key, name, count in rows:
                icon = (self._action_pixmap("computer", 16, P["text2"]) if key == OWN
                        else self._action_pixmap("server", 16, P["accent"]))
                row = QListWidgetItem(name, side)
                row.setIcon(_icon_of(icon))
                row.setData(Qt.ItemDataRole.UserRole, key)
                row.setData(COUNT_ROLE, count)
                row.setData(Qt.ItemDataRole.AccessibleTextRole, name if count is None
                            else f"{name}, {tr('count_files', n=count)}")
            side.setFixedHeight(sum(side.sizeHintForRow(i) for i in range(side.count()))
                                + 2 * side.frameWidth() + 2)
        current = 1 if self._local_at == SERVER else 0
        if side.currentRow() != current:
            side.blockSignals(True)
            side.setCurrentRow(current)
            side.blockSignals(False)

    def _local_srv_look(self, force: bool = False) -> None:
        """The server's library asked on the pool - as Local files shows,
        at most every LOOK_S, and at once with Rescan."""
        paired = self._hs_paired() if hasattr(self, "_hs_paired") else None
        if paired is None or self._hs_lib_row() is None:
            if self._hs_lib_got is not None or self._local_at == SERVER:
                self._local_srv_gone()
            return
        if not force and time.monotonic() - self._hs_lib_asked < LOOK_S:
            return
        self._hs_lib_asked = time.monotonic()
        self._hs_lib_ask(paired)

    def _local_srv_gone(self) -> None:
        """No server's library to have (any more): what it said let go,
        this computer's folders shown."""
        shown = self._local_at == SERVER
        self._hs_lib_got = None
        self._hs_lib_at = ()
        self._hs_lib_eps = None
        self._hs_lib_asked = 0.0
        if shown:
            self._local_at = OWN
            self._last_cat.pop("local", None)
            if getattr(self, "mode", "") == "local":
                self._load_categories()
                return
        self._local_side_libs_refresh()

    def _local_srv_paired_changed(self) -> None:
        """(mw_home_server's _hs_set) Paired anew or forgotten: what was
        said of the server before let go, and asked again where it shows."""
        self._local_srv_gone()
        if getattr(self, "mode", "") == "local":
            self._local_srv_look(force=True)

    def _local_srv_took(self) -> None:
        """The server answered: LIBRARY and the column as it says - the
        server's library shown again where it was last, this computer's
        where the server shares nothing any more."""
        if getattr(self, "mode", "") != "local":
            return
        now = self._local_srv_offered()
        kinds = [k for k, _n in self._hs_lib_kinds()]
        if self._local_at == SERVER and not now:
            self._local_at = OWN
            self._last_cat.pop("local", None)
            self._load_categories()
        elif self._local_at == OWN and now and self._local_srv_wanted():
            self._local_library_pick(SERVER, picked=False)
        elif self._local_at == SERVER and kinds != self._hs_lib_kinds_seen:
            self._load_categories()         # a category came or went
        else:
            self._local_side_libs_refresh()
            if self._hs_lib_here():
                self._hs_lib_paint()
            elif getattr(self, "_lp_page", None) is not None:
                self._lp_head()             # "This computer" beside the count

    #: The server's categories as the column last listed them.
    _hs_lib_kinds_seen: list = []

    def _hs_lib_categories(self) -> list[tuple[str, str]]:
        """(words, category) of the server's library for Local files'
        column: its films, series and other videos that hold something."""
        self._hs_lib_kinds_seen = [k for k, _n in self._hs_lib_kinds()]
        return [(tr(KIND_WORDS[k]), cat_of(k)) for k in self._hs_lib_kinds_seen]

    def _hs_lib_enter(self, cat: str) -> None:
        """A category of the server's library picked: its films, series or
        videos - where one stood in it kept (a series' episodes)."""
        kind = kind_of(cat)
        at = self._hs_lib_at
        if not at or at[0] != kind:
            self._hs_lib_at = (kind,)
        self._hs_lib_show()

    # -- what is shown ----------------------------------------------------------------------
    def _hs_lib_show(self) -> None:
        """Where one stands in the server's library, shown: what was last
        asked at once, asked again where it is due."""
        paired = self._hs_paired()
        if paired is None or self._hs_lib_row() is None:
            self._render_rows([], "rec", tr("hs_lib_none"))
            return
        got = self._hs_lib_got
        if got is not None and got[0] != paired.sid:
            got = self._hs_lib_got = None
            self._hs_lib_at = ()
            self._hs_lib_eps = None
        self._hs_lib_paint()
        self._local_srv_look()
        self._hs_lib_back_sync()

    def _hs_lib_ask(self, paired: Any) -> None:
        if self._hs_lib_loading:
            return
        self._hs_lib_loading = True
        if self._hs_lib_got is None:
            self._set_status(tr("hs_lib_loading"))
        sl = _sl()

        def work() -> tuple[str, Any]:
            try:
                return "ok", sl.library(paired)
            except sl.LinkError as e:
                return "error", e.code

        def done(answer: tuple[str, Any]) -> None:
            self._hs_lib_loading = False
            if self._hs_paired() != paired or self._hs_lib_row() is None:
                # Another server's answer: the one paired now, whose ask
                # found this one under way, is asked itself.
                self._hs_lib_asked = 0.0
                if getattr(self, "mode", "") == "local":
                    self._local_srv_look()
                return
            if answer[0] != "ok":
                if self._hs_lib_here():
                    from .mw_home_server import error_words
                    self._set_status(error_words(answer[1]), error=True)
                return
            self._hs_lib_got = (paired.sid, *answer[1])
            self._local_srv_took()

        def failed(_m: str) -> None:
            self._hs_lib_loading = False
        run_async(self.pool, work, done, failed)

    def _hs_lib_rescan(self) -> bool:
        """Rescan (F5) on the server's library: what it shares asked again,
        the series open asked for its episodes again, the rows as they are
        meanwhile; False elsewhere."""
        if not self._hs_lib_here():
            return False
        paired = self._hs_paired()
        if paired is None:
            return True
        at = self._hs_lib_at
        if len(at) > 1 and at[0] == SERIES:
            self._hs_lib_episodes(at[1])     # the list as it is meanwhile
        self._hs_lib_asked = time.monotonic()
        self._hs_lib_ask(paired)
        return True

    def _hs_lib_paint(self) -> None:
        got = self._hs_lib_got
        at = self._hs_lib_at
        if got is None:
            self._render_rows([], "rec", tr("hs_lib_loading"))
            return
        sid, on, films, series, videos = got
        if not on:
            self._render_rows([], "rec", tr("hs_lib_off"))
            return
        if not at:
            rows = [self._hs_lib_folder(kind, n) for kind, n in
                    ((FILMS, len(films)), (SERIES, len(series)), (VIDEOS, len(videos))) if n]
            self.all_items = rows
            self._render_rows(rows, "rec", tr("hs_lib_empty"))
            self._set_list_status(tr("hs_lib_where", name=self._hs_paired().name))
            return
        if at[0] == FILMS:
            rows = [self._hs_lib_file(sid, it) for it in films]
        elif at[0] == VIDEOS:
            rows = [self._hs_lib_file(sid, it) for it in videos]
        elif at[0] == SERIES and len(at) == 1:
            rows = [self._hs_lib_show_row(sid, s) for s in series]
        else:
            eps = (self._hs_lib_eps or {}).get(at[1])
            if eps is None:
                self._render_rows([], "rec", tr("hs_lib_loading"))
                return
            rows = [self._hs_lib_file(sid, it, series=at[2]) for it in eps]
        self.all_items = rows
        self._apply_filter()

    def _hs_lib_folder(self, kind: str, n: int) -> dict:
        words = {FILMS: "nav_movies", SERIES: "nav_series", VIDEOS: "hs_lib_videos"}[kind]
        return {"name": tr(words), "_kind": "srvlibdir", "_srvlib_dir": kind,
                "_key": f"srvlib:{kind}", "_desc": str(n), "stream_icon": ""}

    def _hs_lib_file(self, sid: str, it: Any, series: str = "") -> dict:
        name = it.name
        if it.kind == "episode" and it.season and it.episode:
            name = tr("hs_lib_episode", season=it.season, episode=it.episode, title=it.name)
        # Its kind, series, season, number and own title: what a download
        # of it keeps in its sidecar (mw_downloads._dl_srv_queue).
        return {"name": name, "_kind": "srvlib", "_srvlib": it.id, "_srv_fmt": it.format,
                "_srv_kind": it.kind, "_srv_series": it.series, "_srv_season": it.season,
                "_srv_episode": it.episode, "_srv_title": it.name,
                "_key": f"srvlib:{sid}:{it.id}", "_size": it.size, "year": it.year,
                "_series_name": series, "_collection": it.collection,
                "added": str(it.added or ""), "_poster": "items" if it.poster else "",
                "stream_icon": self._hs_lib_poster_path(sid, "items", it.id)
                if it.poster else ""}

    def _hs_lib_show_row(self, sid: str, s: Any) -> dict:
        return {"name": s.name, "_kind": "srvlibseries", "_srvlib_series": s.id,
                "_key": f"srvlib:{sid}:{s.id}", "_desc": str(s.episodes),
                "added": str(s.added or ""), "_poster": "series" if s.poster else "",
                "stream_icon": self._hs_lib_poster_path(sid, "series", s.id)
                if s.poster else ""}

    # -- going in and out -------------------------------------------------------------------
    def _hs_lib_activate(self, it: dict, external: bool = False) -> bool:
        """A row of the server's library activated: a folder or a series
        opened, a file played. False for a row that is none of these."""
        kind = it.get("_kind")
        if kind == "srvlibdir":
            self._hs_lib_go((str(it.get("_srvlib_dir") or ""),))
        elif kind == "srvlibseries":
            sid = str(it.get("_srvlib_series") or "")
            self._hs_lib_go((SERIES, sid, str(it.get("name") or "")))
            self._hs_lib_episodes(sid)
        elif kind == "srvlib":
            self._hs_lib_play(it, external)
        else:
            return False
        return True

    def _hs_lib_go(self, at: tuple) -> None:
        self._hs_lib_at = at
        clear = getattr(self, "_local_clear_search", None)
        if callable(clear):
            clear()
        self._hs_lib_paint()
        self._hs_lib_back_sync()

    def _hs_lib_up(self) -> bool:
        """Back one level in the server's library; False outside it."""
        if not self._hs_lib_here() or len(self._hs_lib_at) < 2:
            return False
        self._hs_lib_go(self._hs_lib_at[:1])
        return True

    def _hs_lib_back_sync(self) -> None:
        btn = getattr(self, "back_btn", None)
        if btn is None:
            return
        if len(self._hs_lib_at) > 1:
            btn.setText("<-  " + tr("btn_back"))
            btn.show()
        else:
            btn.hide()

    def _hs_lib_where(self) -> tuple[str, str | None]:
        """(the place's title, the way back's words or None at its top) -
        the server's pill says whose library it is."""
        at = self._hs_lib_at
        if len(at) > 1:
            return at[2] or tr("nav_series"), tr("fp_back_to", name=tr("nav_series"))
        if at:
            return tr(KIND_WORDS.get(at[0], "nav_local")), None
        top = self._hs_lib_row()
        return (top[0] if top else tr("nav_local")), None

    def _local_srv_header(self, place: Any, count: str) -> str:
        """The header for the library shown: the server's pill and, with
        the count, that it plays through the server; this computer's named
        as such while there are two to choose from, else as it was."""
        from .list_place import line_of
        offered = self._local_srv_offered()
        place.set_libraries(offered)
        paired = self._hs_paired() if offered and self._hs_lib_here() else None
        if paired is None:
            place.set_origin("", None)
            return line_of([tr("set_card_this_computer"), count]) if offered else count
        place.set_origin(paired.name, self._hs_pill_icon,
                         tr("hs_stream_from", name=f"{tr('hs_title')} · {paired.name}"))
        return line_of([count, tr("music_srv_via")])

    def _hs_lib_episodes(self, sid: str) -> None:
        paired = self._hs_paired()
        if paired is None:
            return
        sl = _sl()

        def work() -> tuple[str, Any]:
            try:
                return "ok", sl.library_episodes(paired, sid)
            except sl.LinkError as e:
                return "error", e.code

        def done(answer: tuple[str, Any]) -> None:
            if self._hs_paired() != paired or self._hs_lib_row() is None:
                return
            if answer[0] != "ok":
                if self._hs_lib_here() and self._hs_lib_at[1:2] == (sid,):
                    from .mw_home_server import error_words
                    self._set_status(error_words(answer[1]), error=True)
                return
            eps = self._hs_lib_eps = dict(self._hs_lib_eps or {})
            eps[sid] = answer[1]
            at = self._hs_lib_at
            if self._hs_lib_here() and len(at) > 1 and at[1] == sid:
                self._hs_lib_paint()
        run_async(self.pool, work, done, lambda _m: None)

    # -- playing ----------------------------------------------------------------------------
    def _hs_lib_play(self, it: dict, external: bool = False) -> None:
        """A file of the server's library played from it through the relay,
        as the server's recordings play."""
        paired = self._hs_paired()
        lid = str(it.get("_srvlib") or "")
        if paired is None or not lid:
            return
        title = str(it.get("name") or "")
        series = str(it.get("_series_name") or "")
        if series:
            title = f"{series} · {title}"
        try:
            url = self._hs_relay_for(paired).library_url(lid, str(it.get("_srv_fmt") or ""))
        except OSError as e:
            log.info("home server: no relay for a library file (%s)", e)
            from .mw_home_server import error_words
            self._set_status(error_words(_sl().UNREACHABLE), error=True)
            return
        if external:
            key = str(it.get("_key") or "")
            at = self._ow_ask("recording", key, it) if self._kids_may_play("local", it) else None
            if at is not None:
                from ..media.players import launch_window
                self._hs_relay_external = True
                launch_window(url, title, self, outside=True, kind="recording", key=key, item=it, at=at)
            return
        self._hs_lib_played = (str(it.get("_key") or ""), self._hs_lib_at)
        self._start_playback(url, title, it.get("stream_icon") or None,
                             str(it.get("_key") or ""), "recording", record=False)
        self._hs_hold_relay()
        if hasattr(self, "_hs_media_started"):
            self._hs_media_started(paired, url, title)

    def _hs_lib_reveal(self, key: Any) -> bool:
        """(the jump to what plays, mw_pane_follow) The library's file that
        plays shown where it was played from - Local files, the server's
        row, its folder or its series' episodes - and picked there once its
        rows are in. False when it is no file of the library as it is
        offered now: nothing moves then."""
        from PyQt6.QtCore import Qt
        played = self._hs_lib_played
        if not played or played[0] != str(key) or self._hs_lib_row() is None:
            return False
        if getattr(self, "_np_page_over", lambda: False)():
            self._pane_leave_pages()
        if self.mode != "local":
            self.switch_mode("local")
        elif getattr(self, "_place", "") != "local":
            self._place_entered("local")
        if not played[1] or not self._local_srv_offered():
            return False
        self._local_library_pick(SERVER)
        want = cat_of(played[1][0])
        row = next((i for i in range(self.cat_list.count())
                    if self.cat_list.item(i).data(Qt.ItemDataRole.UserRole) == want), -1)
        if row < 0:
            return False
        self._pending_jump_key = str(key)
        self._pending_jump_expires()
        if self.cat_list.currentRow() != row:
            self.cat_list.setCurrentRow(row)
        if self._hs_lib_at != played[1] or not self._try_select_key(key):
            self._hs_lib_go(played[1])
        if self._try_select_key(key):
            self._pending_jump_key = None
        return True

    # -- posters ----------------------------------------------------------------------------
    def _hs_lib_poster_folder(self) -> str:
        """The app's own cache's folder of the server's posters - one the
        image loader reads pictures from (core/picture_files.trust)."""
        folder = self.__dict__.get("_hs_lib_posters_at")
        if folder is None:
            from ..core import app_folders, picture_files
            base = app_folders.cache()
            folder = os.path.join(base, "server-library-posters") if base else ""
            if folder:
                picture_files.trust("server-library", [folder])
            self._hs_lib_posters_at = folder
        return folder

    def _hs_lib_poster_path(self, sid: str, kind: str, ident: str) -> str:
        """Where the poster of *ident* is kept in the app's cache - shown
        from there once fetched (``_hs_lib_poster``); "" before."""
        folder = self._hs_lib_poster_folder()
        if not folder:
            return ""
        name = hashlib.sha256(f"{sid}:{kind}:{ident}".encode()).hexdigest()[:32] + ".jpg"
        path = os.path.join(folder, name)
        if os.path.isfile(path):
            return path
        self._hs_lib_poster(sid, kind, ident, path)
        return ""

    def _hs_lib_poster(self, sid: str, kind: str, ident: str, path: str) -> None:
        """The poster fetched from the server into *path*, off the window's
        thread, once a run; the rows drawn again once it is there."""
        asked = self.__dict__.setdefault("_hs_lib_posters_asked", set())
        if path in asked or len(asked) > 5000:
            return
        asked.add(path)
        paired = self._hs_paired()
        if paired is None or paired.sid != sid:
            return
        sl = _sl()
        folder = os.path.dirname(path)

        def work() -> bool:
            try:
                data = sl.library_poster(paired, kind, ident)
            except sl.LinkError:
                return False
            if not data or data[:3] != b"\xff\xd8\xff":
                return False
            try:
                os.makedirs(folder, mode=0o700, exist_ok=True)
                part = path + ".part"
                fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC
                             | getattr(os, "O_NOFOLLOW", 0), 0o600)
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
                os.replace(part, path)
            except OSError:
                return False
            return True

        def done(ok: bool) -> None:
            if ok and self._hs_lib_here():
                self._hs_lib_repaint_soon()
        run_async(self.pool, work, done, lambda _m: None)

    def _hs_lib_repaint_soon(self) -> None:
        if self.__dict__.get("_hs_lib_repaint_due"):
            return
        self._hs_lib_repaint_due = True
        from PyQt6.QtCore import QTimer

        def again() -> None:
            self._hs_lib_repaint_due = False
            if self._hs_lib_here():
                self._hs_lib_paint()
        QTimer.singleShot(400, again)

    def _hs_lib_count(self, n: int) -> str:
        """How many rows where one stands, in their own word: films, series,
        episodes, files; at the top who shares them."""
        at = self._hs_lib_at
        if not at:
            paired = self._hs_paired()
            return tr("hs_lib_where", name=paired.name) if paired is not None else ""
        if at[0] == FILMS:
            return tr("count_movies_one" if n == 1 else "count_movies", n=n)
        if at[0] == SERIES and len(at) == 1:
            return tr("count_series_one" if n == 1 else "count_series", n=n)
        if at[0] == SERIES:
            return tr("count_episodes", n=n)
        return tr("count_files", n=n)

    # -- a card -----------------------------------------------------------------------------
    def _hs_lib_line(self, it: dict) -> str | None:
        """A library row's muted line in Local files' place; None for a row
        that is not one."""
        from .mw_place_rec import size_text
        kind = it.get("_kind")
        if kind == "srvlibdir":
            try:
                n = int(it.get("_desc") or 0)
            except (TypeError, ValueError):
                return ""
            if it.get("_srvlib_dir") == FILMS:
                return tr("count_movies_one" if n == 1 else "count_movies", n=n)
            if it.get("_srvlib_dir") == SERIES:
                return tr("count_series_one" if n == 1 else "count_series", n=n)
            return tr("count_files", n=n)
        if kind == "srvlibseries":
            try:
                return tr("count_episodes", n=int(it.get("_desc") or 0))
            except (TypeError, ValueError):
                return ""
        if kind != "srvlib":
            return None
        from .list_place import line_of
        parts = [str(it.get("year") or ""), str(it.get("_collection") or "")]
        try:
            parts.append(size_text(int(it.get("_size") or 0)))
        except (TypeError, ValueError):
            pass
        return line_of(parts)       # "On the server": its library's header says it
