"""TV mode's Library in the window (`_TvLibraryMixin`; ui/tv_library.py
draws it, core/tv_library.py says what is in it): each category read from
what the window's own places read - Local files' library, the Music
place's shelves, the recordings, the downloads, My stations, and the paired
server's library, music and recordings - and each title played through
the window's own path for it. Nothing here reads the disk or the network
on the window's thread, and nothing is kept but this session's copy of
this computer's videos.
"""

from __future__ import annotations

import os
import time
from typing import Any, Callable

from PyQt6 import sip
from PyQt6.QtCore import QTimer

from ..core.log import log
from ..core.workers import run_async
from ..i18n import tr

#: How long this computer's videos are kept before they are read again.
VIDEOS_FRESH_S = 300.0
#: How long the server's library answer is kept.
SERVER_FRESH_S = 30.0
#: How often, and how many times, a category still being read is asked again.
AGAIN_MS = 800
AGAIN_TIMES = 40

Done = Callable[..., None]


def _minutes(seconds: Any) -> str:
    try:
        s = int(float(seconds or 0))
    except (TypeError, ValueError):
        return ""
    return f"{s // 60}:{s % 60:02d}" if s > 0 else ""



def _tl() -> Any:
    """core/tv_library, loaded the first time the library is shown."""
    from ..core import tv_library
    return tv_library

class _TvLibraryMixin:
    """TV mode's Library (the module's docstring)."""

    _tvl_videos: Any = None
    _tvl_videos_at = 0.0
    _tvl_videos_roots: tuple = ()
    _tvl_videos_reading = False
    _tvl_srv_lib: Any = None
    _tvl_srv_lib_at = 0.0
    _tvl_srv_lib_reading = False

    # -- what there is ----------------------------------------------------------------------
    def _tvl_kids(self) -> bool:
        kids = getattr(self, "_profile_kids", None)
        return bool(kids()) if callable(kids) else False

    def _tvl_paired(self) -> Any:
        """The paired server whose library this computer may have, else None
        (a child's device, a kids profile, one that may not watch)."""
        row = getattr(self, "_hs_lib_row", None)
        if not callable(row) or row() is None or self._tvl_kids():
            return None
        return self._hs_paired()

    def _tvl_server(self) -> str:
        """The server's library's words while it may be had, else ""."""
        return tr("hs_title") if self._tvl_paired() is not None else ""

    def _tvl_server_changed(self) -> None:
        """Another server paired, none any more, or other rights there
        (mw_home_server): TV mode's Library told, if it was ever opened."""
        page = getattr(self, "_tv_page", None)
        if page is None or sip.isdeleted(page):
            return
        screen = page.screens.get("library")
        if screen is not None:
            screen.server_changed()

    def _tvl_categories(self, where: str) -> list[str]:
        if where == _tl().SERVER and self._tvl_paired() is None:
            return []
        return _tl().categories(where, self._tvl_kids())

    # -- reading ----------------------------------------------------------------------------
    def _tvl_rows(self, where: str, cat: str, opened: dict | None, done: Done) -> None:
        """*cat*'s rows in library *where* (a series' or an album's when
        *opened*), handed to *done* (rows, the word for none) - again as
        they come in, for what is still being read."""
        try:
            if where == _tl().SERVER:
                self._tvl_server_rows(cat, opened, done)
            else:
                self._tvl_here_rows(cat, opened, done)
        except Exception:
            log.exception("tv: the library's %s was not read", cat)
            done([], tr("tv_nothing_here"))

    def _tvl_again(self, ready: Callable[[], bool], then: Callable[[], None],
                   times: int = AGAIN_TIMES) -> None:
        """*then* once *ready* says so, looked at every AGAIN_MS a while."""
        if ready():
            then()
            return
        if times <= 0:
            return
        QTimer.singleShot(AGAIN_MS, lambda: self._tvl_again(ready, then, times - 1))

    def _tvl_here_rows(self, cat: str, opened: dict | None, done: Done) -> None:
        kids = self._tvl_kids()
        if cat == _tl().DOWNLOADS:
            done(self._tvl_downloads(opened), "")
            return
        if kids:
            done([], "")
            return
        if cat in (_tl().FILMS, _tl().SERIES, _tl().VIDEOS):
            self._tvl_videos_rows(cat, opened, done)
        elif cat == _tl().MUSIC:
            self._tvl_music_rows(_tl().HERE, opened, done)
        elif cat == _tl().RECORDINGS:
            self._tvl_recordings(done)
        elif cat == _tl().RADIO:
            done(self._tvl_radio(), tr("tvl_no_stations"))
        else:
            done([], "")

    # -- this computer's videos -------------------------------------------------------------
    def _tvl_roots(self) -> tuple[str, ...]:
        dirs = getattr(self, "_local_dirs", None)
        return tuple(dirs()) if callable(dirs) else ()

    def _tvl_read_videos(self) -> None:
        """Local files' library, every folder of it, read on the pool: its
        copy where Local files kept one, else the folder walked."""
        if self._tvl_videos_reading:
            return
        roots = self._tvl_roots()
        self._tvl_videos_reading = True
        cache_of = getattr(self, "_library_cache", None)

        def work() -> Any:
            cache = cache_of() if callable(cache_of) else {}
            parts = []
            for root in roots:
                if not os.path.isdir(root):
                    continue
                entry = cache.get(root)
                if not isinstance(entry, dict):
                    entry = _tl().walk(root, stop=lambda: self._tvl_roots() != roots)
                parts.append(_tl().from_entry(entry, root))
            return _tl().merged(parts)

        def took(videos: Any) -> None:
            self._tvl_videos_reading = False
            self._tvl_videos = videos
            self._tvl_videos_at = time.monotonic()
            self._tvl_videos_roots = roots

        def failed(e: Any) -> None:
            self._tvl_videos_reading = False
            log.info("tv: this computer's library was not read: %s", e)
            if self._tvl_videos is None:
                self._tvl_videos = _tl().Videos()
                self._tvl_videos_roots = roots

        run_async(self.pool, work, took, failed)

    def _tvl_videos_rows(self, cat: str, opened: dict | None, done: Done) -> None:
        roots = self._tvl_roots()
        if not roots:
            done([], tr("tvl_no_folders"))
            return
        stale = (self._tvl_videos is None or self._tvl_videos_roots != roots
                 or time.monotonic() - self._tvl_videos_at > VIDEOS_FRESH_S)
        if stale:
            self._tvl_read_videos()

        def ready() -> bool:
            return self._tvl_videos is not None and self._tvl_videos_roots == roots

        def show() -> None:
            done(self._tvl_videos_of(cat, opened), "")

        if ready():
            show()
        else:
            done([], tr("local_scanning"))
        if stale:
            self._tvl_again(lambda: ready() and not self._tvl_videos_reading, show)

    def _tvl_poster(self, row: dict) -> str:
        """A local film's poster: its own beside it, else TMDB's as Local
        files found it - never asked here."""
        if row.get("stream_icon"):
            return str(row["stream_icon"])
        asks = getattr(self, "_poster_asks", None)
        cache = getattr(self, "_local_poster_cache", None)
        known = getattr(self, "_poster_known", None)
        if not (callable(asks) and callable(cache) and callable(known)):
            return ""
        kept = self.__dict__.get("_tvl_posters")
        if kept is None:
            kept = self._tvl_posters = cache()
        today = int(time.time() // 86400)
        for key, *_rest in asks(row):
            got = known(kept.get(key), today)
            if got:
                return str(got)
        return ""

    def _tvl_videos_of(self, cat: str, opened: dict | None) -> list[dict]:
        videos = self._tvl_videos or _tl().Videos()
        self.__dict__.pop("_tvl_posters", None)
        if cat == _tl().SERIES:
            if opened is not None:
                name = str(opened.get("_series_title") or "")
                rows = _tl().episode_rows(videos, name)
                for r in rows:
                    r["_sub"] = ""
                    words = str(r.get("name") or "")
                    if words.startswith(f"{name} · "):
                        r["name"] = words[len(name) + 3:]
                return rows
            rows = _tl().series_rows(videos)
            for r in rows:
                r["_open"] = True
                r["stream_icon"] = r.get("stream_icon") or self._tvl_poster(
                    {**r, "_poster_kind": "tv", "_clean_title": r["name"]})
            return rows
        rows = [dict(r) for r in (videos.films if cat == _tl().FILMS else videos.videos)]
        if cat == _tl().FILMS:
            for r in rows:
                r["stream_icon"] = self._tvl_poster(r)
        return rows

    # -- music ------------------------------------------------------------------------------
    def _tvl_shelf(self, where: str) -> Any:
        from .mw_music import OWN, SERVER
        ready = getattr(self, "_mu_ready", None)
        if callable(ready):
            ready()
        return self._mu_shelf(SERVER if where == _tl().SERVER else OWN)

    def _tvl_music_rows(self, where: str, opened: dict | None, done: Done) -> None:
        if where == _tl().SERVER:
            self._mu_srv_look()
            state = getattr(self, "_mu_srv_state", None)
            if state is not None and not self._tvl_shelf(where).tracks:
                self._mu_srv_fresh()
        else:
            self._tvl_shelf(where)
            self._mu_look()

        def ready() -> bool:
            return bool(self._tvl_shelf(where).tracks)

        def show() -> None:
            done(self._tvl_albums(where, opened), "")

        if ready():
            show()
            return
        done([], tr("local_scanning") if where == _tl().HERE else tr("hs_lib_loading"))

        def ready_or_gone() -> bool:
            if ready():
                return True
            if where == _tl().SERVER:
                if getattr(self, "_mu_srv_state", None) is not None \
                        and not getattr(self, "_mu_srv_loading", False):
                    self._mu_srv_fresh()
                return False
            return not getattr(self, "_mu_loading", False) and getattr(self, "_mu_loaded", False) \
                and (self._mu_scan is None or self._mu_scan.done)

        self._tvl_again(ready_or_gone, show)

    def _tvl_albums(self, where: str, opened: dict | None) -> list[dict]:
        shelf = self._tvl_shelf(where)
        lib = shelf.lib
        if lib is None:
            return []
        if opened is not None:
            album = lib.by_key.get(str(opened.get("_album") or ""))
            if album is None:
                return []
            return [{"name": t.title or os.path.basename(t.path), "_track": i,
                     "_album": album.key, "_sub": " · ".join(
                         x for x in (t.artist or album.artist, _minutes(t.length)) if x)}
                    for i, t in enumerate(album.tracks)]
        rows = []
        for a in lib.albums[:_tl().ROWS_MAX]:
            cover = a.cover or shelf.inner.get(a.key, "")
            if not cover and where == _tl().SERVER:
                cover = self._mu_srv_cover_kept(a, shelf)
                if not cover:
                    self._mu_srv_cover(a, shelf)
            rows.append({"name": a.title or tr("tv_nothing_here"), "_album": a.key,
                         "_open": True, "stream_icon": cover,
                         "_sub": a.artist})
        return rows

    # -- recordings, downloads, radio -------------------------------------------------------
    def _tvl_recordings(self, done: Done) -> None:
        rec = getattr(self, "rec", None)
        if rec is None:
            done([], "")
            return

        def work() -> list[dict]:
            rows = rec.files()[:_tl().ROWS_MAX]
            for r in rows:
                when = ""
                try:
                    start = float(r.get("_start") or r.get("added") or 0)
                    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(start)) if start else ""
                except (TypeError, ValueError, OverflowError, OSError):
                    pass
                r["_sub"] = " · ".join(x for x in (str(r.get("_channel") or ""), when) if x)
            return rows

        run_async(self.pool, work, lambda rows: done(rows, ""),
                  lambda _e: done([], ""))

    def _tvl_downloads(self, opened: dict | None) -> list[dict]:
        from ..core import downloads as dl
        if getattr(self, "downloads", None) is None:
            return []
        if opened is not None:
            src, key = opened.get("_dl_series") or ("", "")
            eps = self._dl_episodes_of(src, key)
            return [{"name": self._dl_episode_title(i), "_dl": i,
                     "stream_icon": dl.as_row(i).get("stream_icon") or ""} for i in eps]
        rows: list[dict] = []
        groups: dict[tuple[str, str], list] = {}
        for i in self._dl_visible():
            if i.kind == "episode":
                groups.setdefault((i.source, self._dl_series_key(i)), []).append(i)
            elif i.kind == "movie":
                rows.append({"name": i.title, "_dl": i,
                             "stream_icon": dl.as_row(i).get("stream_icon") or ""})
        for (src, key), eps in groups.items():
            first = eps[0]
            rows.append({"name": str(first.info.get("series_title") or first.title),
                         "_dl_series": (src, key), "_open": True,
                         "stream_icon": str(dl.series_row(first).get("stream_icon") or "")})
        rows.sort(key=lambda r: str(r["name"]).casefold())
        return rows

    def _tvl_radio(self) -> list[dict]:
        from .mw_radio import station_sub
        favs = getattr(self, "radio_favs", None)
        if favs is None:
            return []
        shut = self._fav_shut() if hasattr(self, "_fav_shut") else None
        rows = []
        for st in favs.items(None, exclude_groups=shut):
            if not (st.get("url") or st.get("_url")):
                continue
            rows.append({**st, "_sub": station_sub(st),
                         "stream_icon": st.get("favicon") or st.get("stream_icon") or ""})
        return rows

    # -- the server's -----------------------------------------------------------------------
    def _tvl_server_rows(self, cat: str, opened: dict | None, done: Done) -> None:
        paired = self._tvl_paired()
        if paired is None:
            done([], tr("hs_lib_none"))
            return
        if cat == _tl().MUSIC:
            self._tvl_music_rows(_tl().SERVER, opened, done)
        elif cat == _tl().RECORDINGS:
            self._tvl_srv_recordings(done)
        elif cat in (_tl().FILMS, _tl().SERIES, _tl().VIDEOS):
            if cat == _tl().SERIES and opened is not None:
                self._tvl_srv_episodes(opened, done)
            else:
                self._tvl_srv_library(cat, done)
        else:
            done([], "")

    def _tvl_srv_library(self, cat: str, done: Done) -> None:
        paired = self._hs_paired()
        got = self._tvl_srv_lib
        stale = (got is None or got[0] != paired.sid
                 or time.monotonic() - self._tvl_srv_lib_at > SERVER_FRESH_S)
        if stale and not self._tvl_srv_lib_reading:
            self._tvl_srv_lib_reading = True
            from ..core import server_link as sl

            def work() -> tuple[str, Any]:
                try:
                    return "ok", sl.library(paired)
                except sl.LinkError as e:
                    return "error", e.code

            def took(answer: tuple[str, Any]) -> None:
                self._tvl_srv_lib_reading = False
                self._tvl_srv_lib_at = time.monotonic()
                if answer[0] == "ok":
                    self._tvl_srv_lib = (paired.sid, *answer[1])
                elif self._tvl_srv_lib is None or self._tvl_srv_lib[0] != paired.sid:
                    self._tvl_srv_lib = (paired.sid, False, [], [], [])

            run_async(self.pool, work, took, lambda _m: took(("error", "")))

        def ready() -> bool:
            have = self._tvl_srv_lib
            return have is not None and have[0] == paired.sid

        def show() -> None:
            sid, _on, films, series, videos = self._tvl_srv_lib
            if cat == _tl().SERIES:
                rows = [{**self._hs_lib_show_row(sid, s), "_open": True} for s in series]
            else:
                rows = [self._hs_lib_file(sid, it) for it in (films if cat == _tl().FILMS else videos)]
            done(rows[:_tl().ROWS_MAX], tr("hs_lib_empty"))

        if ready():
            show()
            if not stale:
                return
        else:
            done([], tr("hs_lib_loading"))
        self._tvl_again(lambda: ready() and not self._tvl_srv_lib_reading, show)

    def _tvl_srv_episodes(self, opened: dict, done: Done) -> None:
        paired = self._hs_paired()
        sid = str(opened.get("_srvlib_series") or "")
        name = str(opened.get("name") or "")
        from ..core import server_link as sl

        def work() -> list:
            return list(sl.library_episodes(paired, sid) or [])

        def took(eps: list) -> None:
            done([self._hs_lib_file(paired.sid, it, name) for it in eps], tr("tv_nothing_here"))

        done([], tr("hs_lib_loading"))
        run_async(self.pool, work, took, lambda _m: done([], tr("tv_nothing_here")))

    def _tvl_srv_recordings(self, done: Done) -> None:
        self._rec_srv_look(force=True)
        paired = self._hs_paired()

        def ready() -> bool:
            have = getattr(self, "_rec_srv", None)
            return have is not None and have[0] == paired.sid

        def show() -> None:
            rows = self._rec_srv_rows(self._rec_srv[1])
            for r in rows:
                when = ""
                try:
                    start = float(r.get("_start") or 0)
                    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(start)) if start else ""
                except (TypeError, ValueError, OverflowError, OSError):
                    pass
                r["_sub"] = " · ".join(x for x in (str(r.get("_channel") or ""), when) if x)
            done(rows[:_tl().ROWS_MAX], "")

        if ready():
            show()
        else:
            done([], tr("hs_lib_loading"))
        self._tvl_again(lambda: ready() and not getattr(self, "_rec_srv_asking", False), show)

    # -- playing ----------------------------------------------------------------------------
    def _tvl_play(self, where: str, cat: str, row: dict, rows: list[dict],
                  opened: dict | None) -> None:
        """*row* of *cat* played through the window's own path for it."""
        try:
            if cat == _tl().MUSIC:
                self._tvl_play_song(where, row)
            elif where == _tl().SERVER:
                if cat == _tl().RECORDINGS:
                    self._hs_rec_play(row)
                else:
                    self._hs_lib_play(row)
            elif cat == _tl().DOWNLOADS:
                item = row.get("_dl")
                if item is not None:
                    self._dl_play(item)
            elif cat == _tl().RADIO:
                self._radio_play(row)
            elif cat == _tl().RECORDINGS:
                self._tvl_play_file(str(row.get("_path") or ""), str(row.get("name") or ""),
                                    "recording")
            else:
                path = str(row.get("_path") or "")
                queue = [str(r.get("_path") or "") for r in rows] \
                    if cat == _tl().SERIES and opened is not None else [path]
                self._pb_play_local(path, [p for p in queue if p])
        except ValueError:
            self._show_toast(tr("tv_nothing_here"), 3000)
        except Exception:
            log.exception("tv: the library's %s did not play", cat)

    def _tvl_play_song(self, where: str, row: dict) -> None:
        lib = self._tvl_shelf(where).lib
        album = lib.by_key.get(str(row.get("_album") or "")) if lib is not None else None
        if album is None:
            return
        self._mu_play(list(album.tracks), int(row.get("_track") or 0))

    def _tvl_play_file(self, path: str, title: str, kind: str) -> None:
        if not path or not os.path.isfile(path):
            raise ValueError("no such file")
        self._start_at_once(path, kind)
        try:
            self._start_playback(path, title or os.path.basename(path), None, path, kind,
                                 record=False)
        finally:
            self._sp_start_once = None
