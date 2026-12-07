"""Local files' NFO files (MainWindow mixin, the base of
ui/mw_local_library.py's ``_LocalLibraryMixin``): what Kodi, Sonarr, Radarr
or Jellyfin wrote of a person's own film, show or episode beside it, read
by core/nfo.py, over the file name's guess.

Which NFO a row has is found by name in the folder's listing the window
read anyway (core/local_art.py ``Names.nfo_for`` / ``Names.show_nfo``:
``nfo_beside`` for the Folders view's rows, the library's walk for its
films, episodes and shows) - nothing more asked of the disk for it. The
file itself is read on the pictures' own pool (``_nfo_read``: at most
``core/nfo.NFO_MAX``, never through a link, a few at once, the top of the
list first), what it said kept between runs (``core/nfo.Cache``, its file
``local_nfo.json`` in the app's cache beside the pictures' - checked entry
by entry as it is read, written on the pool a moment after a change and as
the window closes, forgotten with the library's cache), shown at once the
next time and read again in the background once a run (``_local_find_nfo``).

On a row (``apply_nfo``): a film's title and year ("Alien (1979)"), what
TMDB is asked by, its plot (``_plot``: the detail column's), the ids its
poster is looked up by (``_tmdb``, ``_tmdb_kind``, ``_imdb``:
ui/mw_local_library.py's ``_poster_asks``); an episode's "Show · S1 E2 ·
Title" and plot - never an id: an episode's picture is its own or a frame;
a show's plot, year and ids, its name kept (the library's index is by it).
The file name's words are kept (``_guess``) and come back when the NFO says
nothing any more. A row whose NFO is still to be read waits for it before
TMDB is asked or a frame is made (``_nfo_waits``), so the guess is never
looked up for a title its NFO names otherwise. A broken or hostile NFO is
nothing: the guess stands.
"""
from __future__ import annotations

import os
import threading
import time

from ..core import nfo
from ..core.log import log
from ..core.workers import run_async

#: The row's fields an NFO may change, kept as the file name gave them.
GUESS_FIELDS = ("name", "_clean_title", "_year")
#: What an NFO put on a row, gone with it.
NFO_FIELDS = ("_plot", "_tmdb", "_tmdb_kind", "_imdb", "_nfo_title", "_nfo_v")


def nfo_beside(row: dict, here, video_exts: tuple[str, ...]) -> dict:
    """*row*'s NFO (``_nfo``) by its folder's names (*here*, a
    core/local_art.Names): a video's ``<file>.nfo``, a film's alone in its
    folder ``movie.nfo``. Nothing read."""
    path = row.get("_path")
    if here is None or row.get("_kind") != "local" or not isinstance(path, str) \
            or not path.lower().endswith(video_exts):
        return row
    name = here.nfo_for(os.path.basename(path), "_episode_of" in row, video_exts)
    if name:
        row["_nfo"] = os.path.join(os.path.dirname(path), name)
    return row


def nfo_path_ok(value: object, beside: str = "", under: str = "") -> bool:
    """Whether *value* is an NFO's path as the library's cache keeps it,
    read as from outside: a ".nfo" file's absolute path with no NUL, in the
    folder of *beside* (a video's path) or under the folder *under* (a
    library's root: a show's ``tvshow.nfo``)."""
    if not isinstance(value, str) or not value or len(value) > nfo.PATH_MAX \
            or "\x00" in value or not value.lower().endswith(".nfo") \
            or not os.path.isabs(value) or os.path.normpath(value) != value:
        return False
    if beside:
        return isinstance(beside, str) and os.path.dirname(value) == os.path.dirname(beside)
    if under:
        root = os.path.normpath(under)
        try:
            return os.path.commonpath([root, value]) == root and value != root
        except ValueError:
            return False
    return False


def role_of(row: dict) -> str:
    """What *row*'s NFO is by the row: a show's, an episode's or a film's."""
    if row.get("_kind") == "localseries":
        return nfo.SHOW
    return nfo.EPISODE if "_episode_of" in row else nfo.MOVIE


def apply_nfo(row: dict, info: nfo.Nfo | None, stamp: int = 0) -> bool:
    """*info* (what *row*'s NFO says, None for nothing) put on *row* over the
    file name's guess, kept in ``_guess``; True when anything it shows or is
    asked by changed. Idempotent."""
    before = tuple(row.get(k) for k in (*GUESS_FIELDS, *NFO_FIELDS))
    guess = row.get("_guess")
    if not isinstance(guess, dict):
        guess = row["_guess"] = {k: str(row.get(k) or "") for k in GUESS_FIELDS}
    for k in GUESS_FIELDS:
        row[k] = str(guess.get(k) or "")
    for k in NFO_FIELDS:
        row.pop(k, None)
    if info is not None:
        _put(row, info, guess)
        if stamp:
            row["_nfo_v"] = stamp
    return before != tuple(row.get(k) for k in (*GUESS_FIELDS, *NFO_FIELDS))


def _put(row: dict, info: nfo.Nfo, guess: dict) -> None:
    title = info.title or info.original_title
    year = str(info.year) if info.year is not None else str(guess.get("_year") or "")
    if info.plot:
        row["_plot"] = info.plot
    if row.get("_kind") == "localseries":
        if title:
            row["_clean_title"] = row["_nfo_title"] = title
        row["_year"] = year
        _ids(row, info, "tv")
        return
    if "_episode_of" in row or info.kind == nfo.EPISODE:
        from .mw_local_library import episode_info
        stem = str(row.get("_filename") or "")
        se = episode_info(stem) if stem else None
        show = str(row.get("_episode_of") or "")
        words = nfo.episode_name(info, show, se[0] if se else None, se[1] if se else None)
        if words and (info.title or info.show or info.season is not None):
            row["name"] = words
        if info.title:
            row["_nfo_title"] = info.title
        return
    if title:
        row["_clean_title"] = row["_nfo_title"] = title
    clean = str(row.get("_clean_title") or "")
    row["_year"] = year
    if clean:
        row["name"] = f"{clean} ({year})" if year else clean
    _ids(row, info, "tv" if info.kind == nfo.SHOW else "vod")


def _ids(row: dict, info: nfo.Nfo, kind: str) -> None:
    if info.tmdb:
        row["_tmdb"] = info.tmdb
        row["_tmdb_kind"] = kind
    if info.imdb:
        row["_imdb"] = info.imdb
        row.setdefault("_tmdb_kind", kind)


def from_cache_row(row: dict) -> dict:
    """A film's row as the library's cache file kept it, read as from
    outside: the file name's words back, nothing an NFO put on it kept (it
    comes again from the NFO's own cache, checked there), its NFO's path
    only where it lies beside the film."""
    guess = row.pop("_guess", None)
    if isinstance(guess, dict):
        for k in GUESS_FIELDS:
            v = guess.get(k)
            if isinstance(v, str):
                row[k] = v
    for k in NFO_FIELDS:
        row.pop(k, None)
    if "_nfo" in row and not nfo_path_ok(row.get("_nfo"), beside=str(row.get("_path") or "")):
        row.pop("_nfo", None)
    return row


def nfo_map(value: object, *, beside: bool = False, under: str = "") -> dict[str, str]:
    """The library cache's map of a video's path (*beside*) or a show's name
    (*under*: its library's root) to its NFO's path, read as from outside."""
    if not isinstance(value, dict):
        return {}
    out: dict[str, str] = {}
    for k, v in value.items():
        if not isinstance(k, str) or not k or "\x00" in k:
            continue
        if beside and nfo_path_ok(v, beside=k):
            out[k] = v
        elif under and nfo_path_ok(v, under=under) \
                and os.path.basename(v).lower() == "tvshow.nfo":
            out[k] = v
    return out


class _LocalNfoMixin:
    """MainWindow mixin: Local files' NFO files (see the module)."""

    #: How long the file of what the NFO files said waits after a change.
    NFO_SAVE_MS = 4000
    #: NFO files one job reads before it hands on what they said.
    NFO_CHUNK = 12

    _NFO_SAVE_LOCK = threading.Lock()

    @staticmethod
    def _local_run(pool, job, done, fail) -> None:
        """*job* on *pool*, *done* or *fail* back on the window's thread: the
        library's own runner (ui/mw_local_library.py) where it is mixed in."""
        run_async(pool, job, done, fail)

    # -- on the rows -------------------------------------------------------------

    def _nfo_apply_known(self, rows: list[dict]) -> bool:
        """What *rows*' NFO files said, as kept, put on them at once - no
        disk; True when a row changed."""
        cache = self._nfo_cache()
        hit = False
        for r in rows:
            path = r.get("_nfo") if isinstance(r, dict) else None
            if not isinstance(path, str) or not cache.knows(path):
                continue
            stamp = cache.stamp(path)
            if r.get("_nfo_v") == stamp and stamp:
                continue                  # what it says is on it already
            if apply_nfo(r, cache.get(path), stamp):
                hit = True
        return hit

    def _local_find_nfo(self, rows: list[dict]) -> None:
        """*rows*' NFO files: what was read before put on them at once, the
        rest - and what was read in an earlier run, once in this one - read
        on the pictures' pool (``_nfo_read``)."""
        rows = [r for r in rows if isinstance(r, dict) and isinstance(r.get("_nfo"), str)]
        if not rows:
            return
        if self._nfo_apply_known(rows):
            self._nfo_repaint()
        cache = self._nfo_cache()
        flight = self._nfo_in_flight()
        now = time.monotonic()
        asks: dict[str, str] = {}
        for r in rows:
            path = r["_nfo"]
            if path in flight or path in asks:
                continue
            if cache.due(path, now):        # never this run, or long ago
                asks[path] = role_of(r)
        if asks and getattr(self, "pool", None) is not None:
            self._nfo_read(asks)

    def _nfo_waits(self, row: dict) -> bool:
        """Whether *row*'s NFO is still to be read for the first time: TMDB
        and a frame wait for it."""
        path = row.get("_nfo")
        return isinstance(path, str) and path in self._nfo_in_flight() \
            and not self._nfo_cache().knows(path)

    def _nfo_in_flight(self) -> dict[str, str]:
        flight = getattr(self, "_local_nfo_flight", None)
        if flight is None:
            flight = self._local_nfo_flight = {}
        return flight

    def _nfo_read(self, asks: dict[str, str]) -> None:
        """*asks* (an NFO's path and what it is) read on the pictures' pool,
        ``NFO_CHUNK`` a job, in the order the list shows them; what they
        said kept and put on the rows (``_nfo_came``)."""
        threads = self._art_threads()
        self._art_era_now(threads)
        flight = self._nfo_in_flight()
        place: dict[str, int] = {}
        for i, r in enumerate(getattr(self, "all_items", None) or []):
            if isinstance(r, dict) and isinstance(r.get("_nfo"), str):
                place.setdefault(r["_nfo"], i)
        todo = sorted(asks.items(), key=lambda a: place.get(a[0], len(place)))
        for path, _role in todo:
            flight[path] = _role
        for at in range(0, len(todo), self.NFO_CHUNK):
            chunk = todo[at:at + self.NFO_CHUNK]
            self._local_run(threads, lambda c=chunk: self._nfo_look(c),
                            self._nfo_came,
                            lambda e, c=chunk: self._nfo_failed(c, e))

    @staticmethod
    def _nfo_look(chunk: list[tuple[str, str]]) -> dict[str, tuple[bool, nfo.Nfo | None]]:
        """On the pictures' pool: each NFO read (whether it could be) and
        what it says."""
        out: dict[str, tuple[bool, nfo.Nfo | None]] = {}
        for path, role in chunk:
            data = nfo.read(path)
            out[path] = (data is not None, nfo.parse(data, role) if data else None)
        return out

    def _nfo_failed(self, chunk: list[tuple[str, str]], err: object) -> None:
        log.debug("local NFO files not read: %r", err)
        self._nfo_came({path: (False, None) for path, _r in chunk})

    def _nfo_came(self, found: dict[str, tuple[bool, nfo.Nfo | None]]) -> None:
        """A job's NFO files: kept, put on the rows that show them, and
        those rows' posters asked for (ui/mw_local_library.py) - TMDB by the
        title or the id the NFO names - then a frame. One that could not be
        read (gone, a share away, a link) keeps what it said before."""
        cache = self._nfo_cache()
        flight = self._nfo_in_flight()
        now = time.monotonic()
        changed: set[str] = set()
        came: set[str] = set()
        for path, (read, info) in (found or {}).items():
            flight.pop(path, None)
            came.add(path)
            if not read:
                cache.checked(path, now)    # not again at every slice
            elif cache.put(path, info, now):
                changed.add(path)
        if changed:
            self._nfo_cache_save_soon()
        rows = [r for r in getattr(self, "all_items", None) or []
                if isinstance(r, dict) and r.get("_nfo") in came]
        if self._nfo_apply_known(rows):
            self._nfo_repaint()
            self._lib_sig_settle()
        if changed:
            self._sp_nfo_came(changed)
        if rows:
            resolve = getattr(self, "_local_resolve_posters", None)
            if callable(resolve):
                resolve([r for r in rows if r.get("_kind") in ("local", "localseries")])

    def _nfo_repaint(self) -> None:
        model = getattr(self, "list_model", None)
        if model is not None:
            model.refresh_all()

    def _lib_sig_settle(self) -> None:
        """The library as shown takes the names its NFO files gave: the next
        slice of a walk that finds nothing new leaves it be."""
        shown = getattr(self, "_local_lib_shown", None)
        sig_of = getattr(self, "_local_lib_sig", None)
        if shown is not None and callable(sig_of) and self.all_items is shown[0]:
            self._local_lib_shown = (shown[0], sig_of(shown[0]))

    def _sp_nfo_came(self, paths: set[str]) -> None:
        """A local series' page open while its episodes' NFO files came:
        their titles and plots on its cards, where they are."""
        if getattr(self, "_sp_local", None) is None or getattr(self, "_series_page", None) is None:
            return
        cache = self._nfo_cache()
        eps = [e for s in getattr(self, "_sp_seasons", None) or [] for e in s.episodes
               if isinstance(e, dict) and e.get("_nfo") in paths]
        if not eps:
            return
        for e in eps:
            self._sp_episode_nfo(e, cache.get(e["_nfo"]))
        self._sp_label_episodes(eps)
        page = self._series_page
        try:
            page.view.viewport().update()
        except (AttributeError, RuntimeError):
            pass

    @staticmethod
    def _sp_episode_nfo(ep: dict, info: nfo.Nfo | None) -> None:
        """An episode's card on a local series' page: its NFO's title and
        plot over the file name's."""
        guess = ep.get("_sp_guess")
        if not isinstance(guess, dict):
            guess = ep["_sp_guess"] = {"title": str(ep.get("title") or ""),
                                       "name": str(ep.get("name") or "")}
        ep["title"], ep["name"] = guess["title"], guess["name"]
        ep.pop("plot", None)
        if info is None:
            return
        if info.title:
            ep["title"] = info.title
            n = ep.get("episode_num")
            ep["name"] = (f"E{n:02d} · {info.title}" if isinstance(n, int) else info.title)
        if info.plot:
            ep["plot"] = info.plot

    # -- kept between runs -------------------------------------------------------

    def _nfo_cache_path(self) -> str:
        from ..core.workers import default_image_cache_dir
        return str(default_image_cache_dir("meta") / "local_nfo.json")

    def _nfo_cache(self) -> nfo.Cache:
        """What each NFO file said: read from its file the first time it is
        asked for this run (at most ``nfo.CACHE_FILE_MAX``, every entry
        checked as an NFO's own fields are)."""
        cache = getattr(self, "_local_nfo_cache", None)
        if cache is None:
            cache = self._local_nfo_cache = nfo.Cache()
            try:
                with open(self._nfo_cache_path(), "rb") as fh:
                    cache.load(fh.read(nfo.CACHE_FILE_MAX + 1))
            except OSError:
                pass
            cache.dirty = False
        return cache

    def _nfo_cache_save_soon(self) -> None:
        timer = getattr(self, "_local_nfo_save_timer", None)
        if timer is None:
            from PyQt6.QtCore import QTimer
            timer = self._local_nfo_save_timer = QTimer()
            timer.setSingleShot(True)
            timer.setInterval(self.NFO_SAVE_MS)
            timer.timeout.connect(self._nfo_cache_save)
        if not timer.isActive():
            timer.start()

    def _nfo_cache_save(self, now: bool = False) -> None:
        """What the NFO files said written to its file - on the pool, or
        *now* (the window closing) -, an older copy never over a newer one,
        nothing after it was cleared."""
        cache = getattr(self, "_local_nfo_cache", None)
        if cache is None or not cache.dirty:
            return
        cache.dirty = False
        entries = cache.snapshot()
        path = self._nfo_cache_path()
        seq = self._local_nfo_seq = getattr(self, "_local_nfo_seq", 0) + 1

        def write() -> None:
            text = nfo.dumps(entries)
            with self._NFO_SAVE_LOCK:
                if seq < getattr(self, "_local_nfo_written", 0) \
                        or seq <= getattr(self, "_local_nfo_floor", 0):
                    return
                os.makedirs(os.path.dirname(path), exist_ok=True)
                part = f"{path}.{threading.get_ident()}.part"
                with open(part, "w", encoding="utf-8") as fh:
                    fh.write(text)
                os.replace(part, path)
                self._local_nfo_written = seq

        pool = getattr(self, "pool", None)
        if now or pool is None:
            try:
                write()
            except OSError as e:
                log.debug("local NFO cache not written: %r", e)
            return
        self._local_run(pool, write, lambda _r: None,
                        lambda e: log.debug("local NFO cache not written: %r", e))

    def _nfo_cache_clear(self) -> None:
        """What the NFO files said forgotten, its file too (Settings >
        Advanced's Clear library cache)."""
        cache = getattr(self, "_local_nfo_cache", None)
        if cache is not None:
            cache.clear()
            cache.dirty = False
        self._local_nfo_floor = getattr(self, "_local_nfo_seq", 0)
        try:
            os.unlink(self._nfo_cache_path())
        except OSError:
            pass

    def _nfo_recheck(self, folder: str) -> None:
        """Rescan: the NFO files in *folder* read again now."""
        cache = getattr(self, "_local_nfo_cache", None)
        if cache is not None and folder:
            cache.recheck_under(folder)
