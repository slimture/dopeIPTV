"""MainWindow mixin: the paired server's library in Local files (services/
server_library.py on the server; core/server_link.library here). While this
computer is paired with a server that may be watched through - not as a
child's device, never in a kids profile, which plays no local file
(mw_profiles' KIDS_NEVER) - Local files' column has a row of it, "Home
server · <name>" (``ROOT``), after the folders and before "Add folder…". Picked,
it asks the server for what it shares, off the window's thread, and shows
its films, its series and its other videos as three folders (``_hs_lib_at``:
where in it one stands; the way back as a folder's); a series opens on its
episodes. A file plays from the server through the app's own relay on
loopback (core/server_relay.py: pinned TLS, ``Range``), as the server's
recordings do: its resume point this profile's under the server's id and
the file's, nothing in History - the relay's address changes from run to
run. A poster comes from the server once, into the app's own cache, and is
shown from there (``_hs_lib_poster``). Nothing of it is asked before the row
is picked; everything the server says is plain text.
"""
from __future__ import annotations

import hashlib
import os
from typing import Any

from ..core.log import log
from ..core.workers import run_async
from ..i18n import tr

#: The row of the server's library in Local files' column.
ROOT = "__server_library__"
#: Its three folders.
FILMS, SERIES, VIDEOS = "films", "series", "videos"
#: Posters fetched at most at once, and kept per run.
POSTERS_AT_ONCE = 4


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
        return getattr(self, "mode", "") == "local" and getattr(self, "_current_cat", None) == ROOT

    # -- what is shown ----------------------------------------------------------------------
    def _hs_lib_show(self) -> None:
        """Where one stands in the server's library, shown: what was last
        asked at once, asked again at its top."""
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
        if not self._hs_lib_at:
            self._hs_lib_ask(paired)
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
                return
            if answer[0] != "ok":
                if self._hs_lib_here():
                    from .mw_home_server import error_words
                    self._set_status(error_words(answer[1]), error=True)
                return
            self._hs_lib_got = (paired.sid, *answer[1])
            if self._hs_lib_here():
                self._hs_lib_paint()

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
        return {"name": name, "_kind": "srvlib", "_srvlib": it.id, "_srv_fmt": it.format,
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
    def _hs_lib_activate(self, it: dict, external: bool = False,
                         player: str | None = None) -> bool:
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
            self._hs_lib_play(it, external, player)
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
        if not self._hs_lib_here() or not self._hs_lib_at:
            return False
        at = self._hs_lib_at
        self._hs_lib_go(at[:1] if len(at) > 1 else ())
        return True

    def _hs_lib_back_sync(self) -> None:
        btn = getattr(self, "back_btn", None)
        if btn is None:
            return
        if self._hs_lib_at:
            btn.setText("<-  " + tr("btn_back"))
            btn.show()
        else:
            btn.hide()

    def _hs_lib_where(self) -> tuple[str, str | None]:
        """(the place's title, the way back's words or None at its top)."""
        top = self._hs_lib_row()
        name = top[0] if top else tr("nav_local")
        at = self._hs_lib_at
        if not at:
            return name, None
        if len(at) > 1:
            return f"{at[2] or tr('nav_series')} · {name}", tr("fp_back_to", name=tr("nav_series"))
        words = {FILMS: "nav_movies", SERIES: "nav_series", VIDEOS: "hs_lib_videos"}.get(at[0])
        return f"{tr(words or 'nav_local')} · {name}", tr("fp_back_to", name=name)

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
    def _hs_lib_play(self, it: dict, external: bool = False, player: str | None = None) -> None:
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
        if external or player == "vlc":
            if self._kids_may_play("local", it):
                from ..media.players import launch_player
                self._hs_relay_external = True
                launch_player(player or "mpv", url, title, self)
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
        from PyQt6.QtCore import Qt, QTimer
        played = self._hs_lib_played
        if not played or played[0] != str(key) or self._hs_lib_row() is None:
            return False
        if getattr(self, "_np_page_over", lambda: False)():
            self._pane_leave_pages()
        if self.mode != "local":
            self.switch_mode("local")
        elif getattr(self, "_place", "") != "local":
            self._place_entered("local")
        row = next((i for i in range(self.cat_list.count())
                    if self.cat_list.item(i).data(Qt.ItemDataRole.UserRole) == ROOT), -1)
        if row < 0:
            return False
        self._pending_jump_key = str(key)
        QTimer.singleShot(8000, self._clear_pending_jump)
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
        parts.append(tr("hs_rec_where"))
        return line_of(parts)
