"""Local files' NFO files (MainWindow mixin, the base of
ui/mw_local_library.py's ``_LocalLibraryMixin``): what Kodi, Sonarr, Radarr
or Jellyfin wrote of a person's own film, show or episode beside it, read
by core/nfo.py, over the file name's guess.

Which NFO a row has is found by name in the folder's listing the window
read anyway (core/local_art.py ``Names.nfo_for`` / ``Names.show_nfo``:
``nfo_beside`` for the Folders view's rows and a search's matches, the
library's walk for its films, episodes and shows) - nothing more asked of
the disk for it. The file itself is read on the pictures' own pool
(``_nfo_read``: core/nfo.look - at most ``core/nfo.NFO_MAX``, never through
a link, a few at once, the top of the list first), what it said kept
between runs (``core/nfo.Cache``, its file ``local_nfo.json`` in the app's
cache beside the pictures' - read on the shared pool the first time it is
needed, checked entry by entry, written on the pool a moment after a change
and as the window closes, forgotten with the library's cache), shown at
once the next time and read again in the background once a run
(``_local_find_nfo``). What a read brings is put on the rows that show it
alone, found by an index of the list by NFO (``_nfo_rows_of``), and only
they are drawn again.

On a row (``apply_nfo``): a film's title and year ("Alien (1979)"), what
TMDB is asked by, its plot (``_plot``: the detail column's), the ids its
poster is looked up by (``_tmdb``, ``_tmdb_kind``, ``_imdb``:
ui/mw_local_library.py's ``_poster_asks``); an episode's "Show · S1 E2 ·
Title" and plot - never an id: an episode's picture is its own or a frame;
an episode's NFO beside a file named as a film makes its row an episode,
never asked of TMDB as a film; a show's plot, year and ids, its name kept
(the library's index is by it). The file name's words are kept
(``_guess``) and come back when the NFO says nothing any more. A row whose
NFO is still to be read - or whose kept ones are still on their way from
the file - waits for it before TMDB is asked or a frame is made
(``_nfo_waits``), so the guess is never looked up for a title its NFO names
otherwise; at most ``NFO_WAIT_S``: an NFO a share holds lets its rows go on
as rows without one, what it says put on them if it ever comes. A broken or
hostile NFO is nothing: the guess stands. An NFO that comes for what plays
privately adds its names to those nothing is asked about
(core/privacy.more_titles).
"""
from __future__ import annotations

import os
import threading
import time

from ..core import cache_file, nfo, privacy
from ..core.log import log
from ..core.workers import run_async

#: The row's fields an NFO may change, kept as the file name gave them.
GUESS_FIELDS = ("name", "_clean_title", "_year")
#: What an NFO put on a row, gone with it.
NFO_FIELDS = ("_plot", "_tmdb", "_tmdb_kind", "_imdb", "_nfo_title", "_nfo_v")
#: A row an episode's NFO made an episode (a file named as a film): what
#: goes with that once the NFO says otherwise.
_MADE_EPISODE = "_nfo_episode"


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
    watched = (*GUESS_FIELDS, *NFO_FIELDS, "_episode_of", _MADE_EPISODE)
    before = tuple(row.get(k) for k in watched)
    guess = row.get("_guess")
    if not isinstance(guess, dict):
        guess = row["_guess"] = {k: str(row.get(k) or "") for k in GUESS_FIELDS}
    for k in GUESS_FIELDS:
        row[k] = str(guess.get(k) or "")
    for k in NFO_FIELDS:
        row.pop(k, None)
    if row.pop(_MADE_EPISODE, None):
        row.pop("_episode_of", None)
        row.pop("_no_scrobble", None)
    if info is not None:
        _put(row, info, guess)
        if stamp:
            row["_nfo_v"] = stamp
    return before != tuple(row.get(k) for k in watched)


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
        from .mw_local_library import episode_info, episode_title
        if "_episode_of" not in row:
            # An episode's NFO beside a file named as a film ("Show.2024.05.01"):
            # an episode now - never asked of TMDB, nor scrobbled, as a film;
            # its show what the detail column asks TMDB about (as an episode's).
            row["_episode_of"] = info.show
            row["_no_scrobble"] = True
            row[_MADE_EPISODE] = True
            row["_clean_title"] = ""
            row["_year"] = ""
        stem = str(row.get("_filename") or "")
        se = episode_info(stem) if stem else None
        show = str(row.get("_episode_of") or "")
        words = nfo.episode_name(info, show, se[0] if se else None, se[1] if se else None,
                                 episode_title(stem) if stem else "")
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
    if row.pop(_MADE_EPISODE, None):
        row.pop("_episode_of", None)
        row.pop("_no_scrobble", None)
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
    #: How long a row waits for its NFO before TMDB and a frame go on
    #: without it (a share that does not answer).
    NFO_WAIT_S = 15.0
    #: Callers waiting for the kept NFO files to come from their file.
    NFO_LATER_MAX = 16

    _NFO_SAVE_LOCK = threading.Lock()

    @staticmethod
    def _local_run(pool, job, done, fail) -> None:
        """*job* on *pool*, *done* or *fail* back on the window's thread: the
        library's own runner (ui/mw_local_library.py) where it is mixed in."""
        run_async(pool, job, done, fail)

    # -- on the rows -------------------------------------------------------------

    def _nfo_apply_known(self, rows: list[dict]) -> list[dict]:
        """What *rows*' NFO files said, as kept, put on them at once - no
        disk; the rows that changed. A row that plays privately has the
        names its NFO gave it added to those nothing is asked about
        (core/privacy.more_titles) - whenever it comes."""
        rows = [r for r in rows if isinstance(r, dict) and isinstance(r.get("_nfo"), str)]
        if not rows:
            return []                     # nothing to read the kept ones for
        cache = self._nfo_cache()
        hit: list[dict] = []
        for r in rows:
            path = r.get("_nfo")
            if not isinstance(path, str) or not cache.knows(path):
                continue
            stamp = cache.stamp(path)
            if r.get("_nfo_v") == stamp and stamp:
                continue                  # what it says is on it already
            if apply_nfo(r, cache.get(path), stamp):
                hit.append(r)
        if hit:
            from .mw_privacy import every_name
            for r in hit:
                privacy.more_titles(r.get("_key"), *every_name(r, folder=True))
        return hit

    def _local_find_nfo(self, rows: list[dict]) -> None:
        """*rows*' NFO files: what was read before put on them at once, the
        rest - and what was read in an earlier run, once in this one - read
        on the pictures' pool (``_nfo_read``). Before the kept ones came from
        their file: once they have."""
        rows = [r for r in rows if isinstance(r, dict) and isinstance(r.get("_nfo"), str)]
        if not rows:
            return
        self._local_nfo_index = None      # the list may hold other rows now
        if not self._nfo_ready():
            # Once the kept ones came: what they say on the rows, and their
            # posters asked for - they waited for it (_nfo_waits).
            era = (getattr(self, "_load_gen", 0), getattr(self, "_local_list_token", 0))

            def then() -> None:
                self._local_find_nfo(rows)
                if era == (getattr(self, "_load_gen", 0), getattr(self, "_local_list_token", 0)):
                    self._nfo_resolve(rows)
            self._nfo_later(then)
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
        """Whether TMDB and a frame wait for *row*'s NFO: the kept ones still
        on their way from their file, or its own read for the first time -
        for at most ``NFO_WAIT_S``."""
        path = row.get("_nfo")
        if not isinstance(path, str):
            return False
        if not self._nfo_ready():
            return True
        at = self._nfo_in_flight().get(path)
        if at is None or time.monotonic() - at[1] >= self.NFO_WAIT_S:
            return False
        return not self._nfo_cache().knows(path)

    def _nfo_in_flight(self) -> dict[str, tuple[str, float]]:
        """The NFO files being read: what each is and since when."""
        flight = getattr(self, "_local_nfo_flight", None)
        if flight is None:
            flight = self._local_nfo_flight = {}
        return flight

    def _nfo_read(self, asks: dict[str, str]) -> None:
        """*asks* (an NFO's path and what it is) read on the pictures' pool,
        ``NFO_CHUNK`` a job, in the order the list shows them; what they
        said kept and put on the rows (``_nfo_came``)."""
        if not self._nfo_ready():
            self._nfo_later(lambda: self._nfo_read(asks))
            return
        threads = self._art_threads()
        self._art_era_now(threads)
        flight = self._nfo_in_flight()
        place = self._nfo_index()
        todo = sorted(asks.items(), key=lambda a: (place.get(a[0]) or [len(place)])[0])
        now = time.monotonic()
        for path, role in todo:
            flight[path] = (role, now)
        for at in range(0, len(todo), self.NFO_CHUNK):
            chunk = todo[at:at + self.NFO_CHUNK]
            self._local_run(threads, lambda c=chunk: self._nfo_look(c),
                            self._nfo_came,
                            lambda e, c=chunk: self._nfo_failed(c, e))
        if any(path in flight for path, _r in todo):
            self._nfo_wait_watch()        # a share that does not answer

    @staticmethod
    def _nfo_look(chunk: list[tuple[str, str]]) -> dict[str, tuple[bool, nfo.Nfo | None]]:
        """On the pictures' pool: each NFO looked at (core/nfo.look) - read
        and what it says; nothing there any more (gone, a link, too large):
        nothing; a share that does not answer: not read, what it said kept."""
        out: dict[str, tuple[bool, nfo.Nfo | None]] = {}
        for path, role in chunk:
            state, data = nfo.look(path)
            if state == nfo.AWAY:
                out[path] = (False, None)
            else:
                out[path] = (True, nfo.parse(data, role) if data else None)
        return out

    def _nfo_failed(self, chunk: list[tuple[str, str]], err: object) -> None:
        log.debug("local NFO files not read: %r", err)
        self._nfo_came({path: (False, None) for path, _r in chunk})

    def _nfo_came(self, found: dict[str, tuple[bool, nfo.Nfo | None]]) -> None:
        """A job's NFO files: kept, put on the rows that show them - those
        alone, by the index (``_nfo_rows_of``), drawn again -, and those
        rows' posters asked for (ui/mw_local_library.py) - TMDB by the title
        or the id the NFO names - then a frame. One that could not be
        reached keeps what it said before. Nothing here looks through the
        list: a chunk costs the same in a library of any size."""
        cache = self._nfo_cache()
        flight = self._nfo_in_flight()
        late = self._nfo_set("_local_nfo_late")
        now = time.monotonic()
        changed: set[str] = set()
        came: set[str] = set()
        for path, (read, info) in (found or {}).items():
            flight.pop(path, None)
            late.discard(path)
            came.add(path)
            if not read:
                cache.checked(path, now)    # not again at every slice
            elif cache.put(path, info, now):
                changed.add(path)
        if changed:
            self._nfo_cache_save_soon()
        found_rows = self._nfo_rows_of(came)
        rows = [r for _i, r in found_rows]
        hit = self._nfo_apply_known(rows)
        if hit:
            ids = {id(r) for r in hit}
            self._nfo_repaint([i for i, r in found_rows if id(r) in ids])
            self._lib_sig_settle()
        # The open series page's cards: those its NFO files came for, kept
        # or changed - a page opened before the kept ones came has them now.
        self._sp_nfo_came(came)
        self._nfo_resolve(rows)

    def _nfo_set(self, name: str) -> set[str]:
        got = getattr(self, name, None)
        if got is None:
            got = set()
            setattr(self, name, got)
        return got

    def _nfo_resolve(self, rows: list[dict]) -> None:
        if rows:
            resolve = getattr(self, "_local_resolve_posters", None)
            if callable(resolve):
                resolve([r for r in rows if r.get("_kind") in ("local", "localseries")])

    def _nfo_index(self) -> dict[str, list[int]]:
        """The list's rows by their NFO's path (their places in it), made
        again only once the list is another or another length."""
        items = getattr(self, "all_items", None) or []
        idx = getattr(self, "_local_nfo_index", None)
        if idx is None or idx[0] is not items or idx[1] != len(items):
            by: dict[str, list[int]] = {}
            for i, r in enumerate(items):
                p = r.get("_nfo") if isinstance(r, dict) else None
                if isinstance(p, str):
                    by.setdefault(p, []).append(i)
            idx = self._local_nfo_index = (items, len(items), by)
        return idx[2]

    def _nfo_rows_of(self, paths: set[str]) -> list[tuple[int, dict]]:
        """The rows of the list that show *paths*' NFO files, with their
        places: by the index, made again once where a row moved."""
        for again in (False, True):
            if again:
                self._local_nfo_index = None
            place = self._nfo_index()
            items = self._local_nfo_index[0]
            out: list[tuple[int, dict]] = []
            moved = False
            for p in paths:
                for i in place.get(p, ()):
                    r = items[i] if i < len(items) else None
                    if isinstance(r, dict) and r.get("_nfo") == p:
                        out.append((i, r))
                    else:
                        moved = True
            if not moved:
                break
        return out

    def _nfo_repaint(self, places: list[int] | None = None) -> None:
        """The rows at *places* drawn again (all of them for None)."""
        model = getattr(self, "list_model", None)
        if model is None:
            return
        some = getattr(model, "refresh_rows", None)
        if places is not None and callable(some):
            some(places)
        else:
            model.refresh_all()

    def _lib_sig_settle(self) -> None:
        """The library as shown took the names its NFO files gave: its
        signature worked out again as the next slice of a walk compares
        with it (ui/mw_local_library.py ``_apply_library``) - a walk that
        finds nothing new leaves it be - not at every chunk."""
        self._local_lib_sig_stale = True

    def _nfo_wait_watch(self) -> None:
        """A look once the first NFO being read has waited ``NFO_WAIT_S``
        (``_nfo_overdue``)."""
        timer = getattr(self, "_local_nfo_wait_timer", None)
        if timer is None:
            from PyQt6.QtCore import QTimer
            timer = self._local_nfo_wait_timer = QTimer()
            timer.setSingleShot(True)
            timer.timeout.connect(self._nfo_overdue)
        if not timer.isActive():
            timer.start(int(self.NFO_WAIT_S * 1000) + 50)

    def _nfo_overdue(self) -> None:
        """The NFO files read for ``NFO_WAIT_S`` and more - a share that does
        not answer: their rows go on without them (TMDB, a frame); what
        they say put on them if they ever come."""
        flight = self._nfo_in_flight()
        late = self._nfo_set("_local_nfo_late")
        now = time.monotonic()
        overdue = {p for p, (_r, t0) in flight.items()
                   if p not in late and now - t0 >= self.NFO_WAIT_S}
        if overdue:
            late |= overdue
            log.debug("local NFO files: %d not read in %.0f s, their rows go on",
                      len(overdue), self.NFO_WAIT_S)
            self._nfo_resolve([r for _i, r in self._nfo_rows_of(overdue)])
        if any(p not in late for p in flight):
            self._nfo_wait_watch()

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
        """What each NFO file said, as known now: empty until its file was
        read on the pool (``_nfo_load``, started here the first time),
        never on the window's thread."""
        if getattr(self, "_local_nfo_cache", None) is None:
            self._local_nfo_cache = nfo.Cache()
        if not getattr(self, "_local_nfo_loaded", False):
            self._nfo_load()
        return self._local_nfo_cache

    def _nfo_ready(self) -> bool:
        """Whether what the NFO files said in an earlier run came from its
        file (``_nfo_load``)."""
        self._nfo_cache()
        return bool(getattr(self, "_local_nfo_loaded", False))

    def _nfo_later(self, then) -> None:
        """*then* once the kept NFO files came from their file - the newest
        ``NFO_LATER_MAX`` of them."""
        later = getattr(self, "_local_nfo_later", None)
        if later is None:
            later = self._local_nfo_later = []
        later.append(then)
        del later[:-self.NFO_LATER_MAX]

    def _nfo_load(self) -> None:
        """The file of what the NFO files said read on the shared pool (at
        most ``nfo.CACHE_FILE_MAX``, never through a link, every entry
        checked as an NFO's own fields are), then taken in; what waited for
        it carried on."""
        if getattr(self, "_local_nfo_loading", False):
            return
        self._local_nfo_loading = True
        path = self._nfo_cache_path()
        cleared = getattr(self, "_local_nfo_cleared", 0)

        def job() -> nfo.Cache:
            kept = nfo.Cache()
            data = cache_file.read(path, nfo.CACHE_FILE_MAX)
            if data:
                kept.load(data)
            kept.dirty = False
            return kept

        def done(kept: nfo.Cache | None) -> None:
            if getattr(self, "_local_nfo_loaded", False):
                return
            self._local_nfo_loading = False
            self._local_nfo_loaded = True
            if kept is not None and cleared == getattr(self, "_local_nfo_cleared", 0):
                live = self._local_nfo_cache
                if live is None or live.fresh():
                    self._local_nfo_cache = kept
                else:
                    live.absorb(kept)
            later = getattr(self, "_local_nfo_later", None) or []
            self._local_nfo_later = []
            for then in later:
                try:
                    then()
                except Exception:
                    log.exception("local NFO files: carrying on after the cache")

        def fail(e: object) -> None:
            log.debug("local NFO cache not read: %r", e)
            done(None)

        # The shared pool: the pictures' own lets go of what a listing queued
        # once another comes (_art_era_now), and this must come back.
        pool = getattr(self, "pool", None)
        if pool is None:
            try:
                done(job())
            except Exception as e:
                fail(e)
            return
        self._local_run(pool, job, done, fail)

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
        """What the NFO files said written to its file (core/cache_file: no
        link followed, whole or not at all) - on the pool, or *now* (the
        window closing) -, an older copy never over a newer one, nothing
        after it was cleared. Never raises: nothing a cache does may stop
        the window closing."""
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
                cache_file.write(path, text)
                self._local_nfo_written = seq

        pool = getattr(self, "pool", None)
        if now or pool is None:
            try:
                write()
            except (OSError, ValueError) as e:
                log.debug("local NFO cache not written: %r", e)
            return
        try:
            self._local_run(pool, write, lambda _r: None,
                            lambda e: log.debug("local NFO cache not written: %r", e))
        except Exception as e:  # noqa: BLE001 - a timer's slot: never the app's end
            log.debug("local NFO cache not written: %r", e)

    def _nfo_cache_clear(self) -> None:
        """What the NFO files said forgotten, its file too (Settings >
        Advanced's Clear library cache)."""
        cache = getattr(self, "_local_nfo_cache", None)
        if cache is not None:
            cache.clear()
            cache.dirty = False
        self._local_nfo_floor = getattr(self, "_local_nfo_seq", 0)
        self._local_nfo_cleared = getattr(self, "_local_nfo_cleared", 0) + 1
        try:
            os.unlink(self._nfo_cache_path())
        except OSError:
            pass

    def _nfo_recheck(self, folder: str) -> None:
        """Rescan: the NFO files in *folder* read again now."""
        cache = getattr(self, "_local_nfo_cache", None)
        if cache is not None and folder:
            cache.recheck_under(folder)
