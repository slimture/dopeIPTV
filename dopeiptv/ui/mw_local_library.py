"""Local files' library (MainWindow mixin): the library view's walk and
its pictures. A library root walked on the worker pool in slices of about
four seconds, each slice drawn as it comes (``_load_local_library``,
``_local_scan_step``): every file sorted into a series, a film, a
collection or an album (``_classify``), the result laid out in the list
(``_apply_library``) and kept on disk for the next start
(``_library_cache``, ``_save_library_cache``); the search through it
(``_local_deep_search``) and a series' episodes (``_local_open_series``).
Its pictures, each looked for on the pool: TMDB's posters by cleaned title
(``_local_resolve_posters``), a frame from a file TMDB does not know
(``_local_make_thumbs``), an album's cover from its folder, its tracks'
tags or the iTunes search (``_cover_in``, ``_embedded_cover``,
``_local_fetch_album_art``) and the music shelves' (``_local_find_shelf_art``).

The file-name helpers (``clean_title``, ``episode_info``) live here too:
ui/mw_local.py's folder listing uses them, and its ``_LocalFilesMixin``
has this as its base.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time

from ..core.audiotags import cover_bytes, read_tags
from ..core import cache_file, local_art, local_art_cache, offline, privacy
from ..core import local_listing as local_order
from ..core.local_watch import CAP as WATCH_CAP
from ..core.log import log
from ..core.workers import run_async
from ..i18n import tr
from .mw_local_nfo import _LocalNfoMixin, from_cache_row, nfo_map

# Everything after (and including) a year/quality/codec tag is release
# annotation, not title: "Movie.Name.2019.1080p.BluRay.x265-GRP" -> the
# title is what comes before the first tag.
_TAG = re.compile(
    r"(?ix)\b(19\d{2}|20\d{2}|2160p|1080p|720p|480p|4k|uhd|bluray|blu-ray"
    r"|bdrip|brrip|webrip|web-dl|webdl|hdtv|dvdrip|hdr(10)?|dv|x26[45]"
    r"|h\.?26[45]|hevc|avc|aac|ac3|eac3|dts|remux|proper|repack|extended"
    r"|unrated|swesub|multi(sub)?|nordic)\b.*$")


def clean_title(stem: str) -> tuple[str, str]:
    """("Movie Name", "2019") out of a release-style file name. The year is
    kept apart so a TMDB search can use it and the list can show it."""
    year = ""
    m = re.search(r"\b(19\d{2}|20\d{2})\b", stem)
    if m:
        year = m.group(1)
    t = _tidied(stem)
    return (t or stem, year)


def _tidied(text: str) -> str:
    """*text* without its release annotation, dots and underscores, or ""
    when nothing is left of it."""
    t = _TAG.sub("", text)
    t = re.sub(r"[._]+", " ", t)
    t = re.sub(r"\s{2,}", " ", t).strip(" -–")
    # The tag often sits inside brackets - "12 Years a Slave (2013)" cuts
    # to "12 Years a Slave (" - and TMDB does not match a dangling one.
    # Only the tail is trimmed: "(500) Days of Summer" keeps its own.
    return t.rstrip(" -–._([{")


# S01E02 / 1x02 style episode tags.
_EP = re.compile(r"(?i)\b[sS](\d{1,2})[eE](\d{1,3})\b|\b(\d{1,2})x(\d{2,3})\b")


def episode_info(stem: str) -> tuple[int, int, int, int] | None:
    """(season, episode, start, end) of the episode tag in *stem*, or None
    for something that doesn't look like an episode."""
    m = _EP.search(stem)
    if not m:
        return None
    if m.group(1) is not None:
        return int(m.group(1)), int(m.group(2)), m.start(), m.end()
    return int(m.group(3)), int(m.group(4)), m.start(), m.end()


#: A season's own folder - "Season 1", "S01", "Specials" - not the show's.
_SEASON_DIR = re.compile(r"(?i)^(season\s*\d+|s\d{1,2}|specials?|extras)$")


def episode_title(stem: str) -> str:
    """An episode's own title in its file name - what follows its tag
    ("30.Rock.S01E02.The.Aftermath" -> "The Aftermath"); "" for none."""
    se = episode_info(stem)
    return _tidied(stem[se[3]:]) if se else ""


def episode_words(stem: str, path: str = "") -> tuple[str, str] | None:
    """("30 Rock · S1 E1 · Pilot", "30 Rock") for an episode's file name -
    the show before its tag, the tag, the title after it - or None for a
    name with no episode tag. The show from its folders where the name
    holds none ("S01E01.Pilot.mkv" in "30 Rock/Season 1"). A name with a
    year before its tag - "30.Rock.(2006).S01E01.Pilot..." - is cut at the
    year by clean_title, so every episode read "30 Rock (2006)" (#67)."""
    se = episode_info(stem)
    if se is None:
        return None
    season, number, start, end = se
    show = _tidied(stem[:start])
    if not show and path:
        folder = os.path.dirname(path)
        if _SEASON_DIR.match(os.path.basename(folder)):
            folder = os.path.dirname(folder)
        show = clean_title(os.path.basename(folder))[0] if folder else ""
    title = _tidied(stem[end:])
    words = " · ".join(p for p in (show, f"S{season} E{number}", title) if p)
    return words, show


#: What the media managers (Kodi, Sonarr, Radarr, Jellyfin) put in a show's
#: or a film's folder: a folder holding one is a video's.
_VIDEO_NFO = frozenset({"tvshow.nfo", "movie.nfo", "season.nfo"})
#: Jellyfin's folder of a show's theme tunes.
_THEME_DIRS = frozenset({"theme-music", "theme music"})


def _theme_tune(name: str) -> bool:
    """A show's or a film's theme tune beside its videos (Kodi, Plex and
    Jellyfin play `theme.mp3`): no track of an album."""
    return os.path.splitext(os.path.basename(name))[0].lower() == "theme"


def _itunes_cover(url: str) -> bool:
    """Whether *url* is one of the iTunes search's album covers (its
    artwork is served from mzstatic.com): never a video's picture. A
    library cached before #67's fix kept such a cover on films and home
    videos - a poster's or a frame's place, since a row with a picture is
    never looked up again."""
    if not isinstance(url, str):
        return False
    scheme, sep, rest = url.partition("://")
    if not sep or scheme.lower() not in ("http", "https"):
        return False
    host = rest.split("/", 1)[0].split(":", 1)[0].lower()
    return host == "mzstatic.com" or host.endswith(".mzstatic.com")


def _merged(old: list, new: list, key) -> list:
    """*old* in its order with each item *new* has again (by *key*) in its
    place, then *new*'s own: a library walked again shown as it was, the
    walk's finds in it."""
    if not old:
        return list(new)
    got = {key(x): x for x in new}
    had = {key(x) for x in old}
    return [got.get(key(x), x) for x in old] + \
        [x for x in new if key(x) not in had]


def _str_map(value: object) -> dict[str, str]:
    """*value* as a map of text to text - what the library's cache file
    holds for its pictures, read as from outside: anything else left out."""
    if not isinstance(value, dict):
        return {}
    return {k: v for k, v in value.items()
            if isinstance(k, str) and isinstance(v, str) and k and v}


def _listing(d: str) -> list | None:
    """*d*'s entries in one read (os.scandir: a share tells most entries'
    kind with their names, so asking which are folders costs nothing more),
    or None when it cannot be read."""
    try:
        with os.scandir(d) as it:
            return list(it)
    except OSError:
        return None


def _is_dir(entry) -> bool:
    """Whether a listing's entry is a folder (False for none, or one that
    cannot be asked)."""
    if entry is None:
        return False
    try:
        return bool(entry.is_dir())
    except OSError:
        return False


def _top_folder(path: str, base: str) -> str | None:
    """The first folder of *path* under *base* (normalised; "" for *base*
    itself), None for a path outside it: what os.path.relpath's first part
    says, without its abspath and common prefix per row - a library's
    thousands of rows at every render."""
    if not base or not path:
        return None
    p = os.path.normpath(path)
    if p == base:
        return ""
    head = base if base.endswith(os.sep) else base + os.sep
    if not p.startswith(head):
        return None
    return p[len(head):].split(os.sep, 1)[0]


class _LocalLibraryMixin(_LocalNfoMixin):
    """MainWindow mixin: the Local files library and its pictures; its NFO
    files are its base's (ui/mw_local_nfo.py)."""

    @staticmethod
    def _local_run(pool, job, done, fail) -> None:
        """*job* on *pool*, *done* or *fail* back on the window's thread - the
        NFO files' reads (ui/mw_local_nfo.py) through the library's own."""
        run_async(pool, job, done, fail)

    def _load_local_library(self, root: str, show_cache: bool = True,
                            quiet: bool = False) -> None:
        """The library, built progressively: the walk runs in ~4 s slices on
        the worker pool and every slice renders what has been found so far,
        so a big SMB share fills the view as it goes instead of all at the
        end. Bounded by directory/file caps rather than wall time - the
        slices make time limits unnecessary. *show_cache* False (Rescan):
        the list on screen is the library already, the walk's first slice
        renders over it. *quiet* (a change on disk, mw_local_watch): no
        notice and nothing laid out until the walk ends - then only what
        changed, the row chosen kept."""
        if getattr(self, "_local_scan_active", False) \
                and getattr(self, "_local_scan_root", None) == root:
            # This very root is mid-walk: show what it has and let it keep
            # going. Restarting on every category click threw the progress
            # away each time. A quiet walk asked for by the person says
            # what it does from now on.
            if quiet:
                return
            if getattr(self, "_local_scan_quiet", False):
                self._local_scan_quiet = False
                self._show_busy(tr("local_scanning"), kind="folder")
                self._local_pulse_start()
            if not getattr(self, "_local_series", None):
                self._apply_library(
                    getattr(self, "_local_series_index", {}),
                    getattr(self, "_local_movies_rows", []),
                    getattr(self, "_local_collection_index", {}))
                self._busy_say(self._local_scan_note())
            return
        self._local_scan_root = root
        self._local_scan_token = getattr(self, "_local_scan_token", 0) + 1
        token = self._local_scan_token
        cached = self._library_cache().get(root)
        if cached is not None and not (cached.get("series")
                                       or cached.get("movies")
                                       or cached.get("collections")
                                       or cached.get("albums")):
            cached = None
        if cached is not None:
            # Rows of its own: what is shown gets posters and art written
            # into it, and the cache kept in memory must stay as walked.
            cached = dict(cached)
            cached["movies"] = [from_cache_row(self._without_album_cover(dict(r)))
                                for r in cached.get("movies") or []
                                if isinstance(r, dict)]
        # The pictures beside its videos as the last walk found them (#67):
        # an episode's or a collection's file by its path, a series' by name;
        # their NFO files the same way (ui/mw_local_nfo.py).
        art = (cached or {}).get("art")
        art = art if isinstance(art, dict) else {}
        self._local_file_art = _str_map(art.get("files"))
        self._local_show_art = _str_map(art.get("shows"))
        self._local_file_nfo = nfo_map(art.get("nfo"), beside=True)
        self._local_show_nfo = nfo_map(art.get("shownfo"), under=root)
        if cached is not None:
            self._local_album_index = cached.get("albums") or {}
            self._local_cover_index = cached.get("covers") or {}
            if show_cache and not getattr(self, "_local_series", None):
                self._apply_library(cached.get("series") or {},
                                    cached.get("movies") or [],
                                    cached.get("collections") or {})
            # None for a root never walked: the monotonic clock starts near
            # zero at boot, so "0.0" read as "walked moments ago" on a
            # machine up less than two minutes (a CI runner) and skipped it.
            last = (getattr(self, "_local_scan_done", None) or {}).get(root)
            if last is not None and time.monotonic() - last < 120.0:
                return   # scanned moments ago: the cache render is current
        self._local_scan_active = True
        self._local_scan_quiet = quiet
        if not quiet:
            self._show_busy(tr("local_scanning"), kind="folder")
            self._local_pulse_start()
        log.info("library scan starting%s: %s", " (a change on disk)" if quiet else "",
                 root)
        state = {"walker": os.walk(root), "series": {}, "collections": {},
                 "movies": [], "albums": {}, "dirs": 0, "files": 0,
                 "root": os.path.normpath(root), "t0": time.monotonic(),
                 "dirlist": []}
        self._local_scan_step(root, state, token, cached)

    def _local_scan_step(self, root: str, state: dict, token: int,
                         cached: dict | None) -> None:
        def job():
            import time
            t0 = time.monotonic()
            walker = state["walker"]
            while time.monotonic() - t0 < 4.0:
                if state["dirs"] >= 50000 or state["files"] >= 20000:
                    return True, True          # done, and cut short
                try:
                    dirpath, dirnames, names = next(walker)
                except StopIteration:
                    state["dircover_map"] = dict(state.get("dircover", {}))
                    state["covers"] = {
                        name: cov for name in state["collections"]
                        for d, cov in state.get("dircover", {}).items()
                        if d.startswith(
                            os.path.join(state["root"], name))}
                    return True, False
                state["dirs"] += 1
                state["at"] = dirpath
                if len(state["dirlist"]) <= WATCH_CAP:
                    state["dirlist"].append(dirpath)    # what is watched after
                dirnames[:] = [d for d in dirnames
                               if not d.startswith(".")
                               and d.lower() not in self._SCAN_JUNK]
                # The pictures already here (core/local_art.py), from the
                # names the walk has read anyway: nothing more asked of the
                # disk for them (#67).
                here = local_art.Names(names)
                pic = here.folder()
                if pic:
                    state.setdefault("dircover", {})[dirpath] = \
                        os.path.join(dirpath, pic)
                show_nfo = here.show_nfo()
                if show_nfo:
                    state.setdefault("dirnfo", {})[dirpath] = \
                        os.path.join(dirpath, show_nfo)
                for n in sorted(names, key=str.lower):
                    if n.startswith(".") or not n.lower().endswith(
                            self.MEDIA_EXTS):
                        continue
                    state["files"] += 1
                    self._classify(state, os.path.join(dirpath, n), here)
            return False, False                # slice over, more to walk

        def done(result):
            if token != getattr(self, "_local_scan_token", 0):
                self._local_pulse_stop()
                return                  # a newer scan owns the state now
            if self.mode != "local":
                # Left the section mid-walk: the walk stops here, so say so.
                # Left marked active, the next visit took it for a walk still
                # running and never started one - the library stayed half
                # scanned for the rest of the session.
                self._local_pulse_stop()
                self._local_scan_active = False
                self._local_scan_state = None
                self._hide_busy()
                ended = getattr(self, "_lw_walk_ended", None)
                if callable(ended):
                    ended()
                return
            finished, cut = result
            quiet = getattr(self, "_local_scan_quiet", False)
            self._local_cover_index = state.get("covers", {})
            self._local_dircover = state.get("dircover_map",
                                             state.get("dircover", {}))
            series = state["series"]
            self._local_album_index = state.get("albums", {})
            # Drilled in - or the list is not this library's any more (the
            # Folders view, another root): the list is not ours to touch.
            drilled = (getattr(self, "_local_series", None)
                       or getattr(self, "_local_ctx", None)
                       or self._local_view() != "series"
                       or getattr(self, "_current_cat", None) != root)
            collections = state["collections"]
            movies = state["movies"]
            if not finished:
                # Mid-walk: render the UNION of the cached view and what the
                # walk has found so far. Rows the walk hasn't re-reached yet
                # stay (no vanishing), new files appear as they are found,
                # and files deleted on disk are dropped only when the walk
                # completes. Never re-render under a drilled-in user.
                if cached is not None:
                    # Each in the cached order, what the walk found in its
                    # place and the new after: a library that has not
                    # changed renders as it is shown - _apply_library then
                    # leaves it be - not reshuffled, nor its counts dropping
                    # and climbing back, at each slice.
                    ms = dict(cached.get("series") or {})
                    for name, eps in series.items():
                        ms[name] = _merged(ms.get(name) or [], eps,
                                           lambda e: e[2])
                    mc = dict(cached.get("collections") or {})
                    for name, paths in collections.items():
                        mc[name] = _merged(mc.get(name) or [], paths,
                                           lambda p: p)
                    mm = _merged(cached.get("movies") or [], movies,
                                 lambda r: r.get("_key"))
                    ma = dict(cached.get("albums") or {})
                    ma.update(state.get("albums", {}))
                    # The folders' covers are worked out as the walk ends:
                    # the cached ones meanwhile, not the folder glyph.
                    self._local_cover_index = dict(cached.get("covers") or {})
                    art = cached.get("art")
                    art = art if isinstance(art, dict) else {}
                    fa = _str_map(art.get("files"))
                    sa = _str_map(art.get("shows"))
                    fn = nfo_map(art.get("nfo"), beside=True)
                    sn = nfo_map(art.get("shownfo"), under=root)
                else:
                    ms, mc, mm = series, collections, movies
                    ma = state.get("albums", {})
                    fa, sa, fn, sn = {}, {}, {}, {}
                fa.update(state.get("fileart", {}))
                sa.update(state.get("showart", {}))
                fn.update(state.get("filenfo", {}))
                sn.update(state.get("shownfo", {}))
                self._local_file_art, self._local_show_art = fa, sa
                self._local_file_nfo, self._local_show_nfo = fn, sn
                self._local_series_index = ms
                self._local_collection_index = mc
                self._local_movies_rows = mm
                self._local_album_index = ma
                self._local_scan_state = state
                if quiet:
                    pass            # a change on disk: laid out once it ends
                elif not drilled:
                    self._apply_library(ms, mm, mc)
                else:
                    # Drilled in: the list is not ours to touch, but the
                    # progress note still is.
                    self._busy_say(self._local_scan_note(state))
                if not quiet:
                    self._show_busy(self._local_scan_note(state), kind="folder")
                # Persist the merged partial view every ~15 s, so quitting
                # or switching away mid-walk keeps everything found so far
                # instead of starting over from nothing.
                now = time.monotonic()
                if now - getattr(self, "_local_cache_saved", 0.0) > 15.0:
                    self._local_cache_saved = now
                    self._save_library_cache(root, series, movies,
                                             collections)
                self._local_scan_step(root, state, token, cached)
                return
            self._local_pulse_stop()
            self._local_scan_active = False
            self._local_scan_state = None
            if not quiet:
                self._hide_busy()
            # The shelves' covers are looked for once more, in the whole
            # library this time.
            self._local_shelf_art = {}
            done_at = dict(getattr(self, "_local_scan_done", {}))
            done_at[root] = time.monotonic()
            self._local_scan_done = done_at
            log.info("library scan %s: %d series, %d collections, "
                     "%d movies%s", root, len(series), len(collections),
                     len(movies),
                     " (walk cut short - dir/file cap hit)" if cut else "")
            had_art = (cached or {}).get("art")
            had_art = had_art if isinstance(had_art, dict) else {}
            self._local_file_art = state.get("fileart", {})
            self._local_show_art = state.get("showart", {})
            self._local_file_nfo = state.get("filenfo", {})
            self._local_show_nfo = state.get("shownfo", {})
            self._save_library_cache(root, series, movies, collections)
            self._local_series_index = series
            self._local_collection_index = collections
            # What is watched on disk: the folders this walk went through.
            walked = getattr(self, "_local_walk_done", None)
            if callable(walked):
                walked(root, state.get("dirlist") or [],
                       time.monotonic() - state.get("t0", time.monotonic()))
            if drilled:
                return     # drilled in: the fresh index serves the way back
            if cached is not None \
                    and cached.get("series") == series \
                    and cached.get("collections") == collections \
                    and cached.get("movies") == movies \
                    and _str_map(had_art.get("shows")) == self._local_show_art \
                    and nfo_map(had_art.get("shownfo"), under=root) == self._local_show_nfo:
                return     # nothing changed: the cache render stands
            key = self._local_current_key() if quiet else None
            self._apply_library(series, movies, collections)
            if key:
                self._local_select_key(key)

        def fail(e):
            if token == getattr(self, "_local_scan_token", 0):
                self._local_pulse_stop()
                self._local_scan_active = False
                self._hide_busy()
                log.warning("library scan FAILED for %s: %r", root, e)
                ended = getattr(self, "_lw_walk_ended", None)
                if callable(ended):
                    ended()
                if cached is None:
                    self._render_rows([], "rec", tr("local_empty"))

        run_async(self.pool, job, done, fail)

    def _classify(self, state: dict, p: str,
                  here: local_art.Names | None = None) -> None:
        """*p* sorted into an album, a series, a film or a collection;
        *here*, its folder's names, gives a video the picture beside it -
        a film's row carries it, an episode's or a collection's is kept by
        its path (``fileart``), a series takes its show folder's (#67)."""
        if p.lower().endswith(self.AUDIO_EXTS):
            # Music is shelved by ALBUM - the folder that directly holds
            # the tracks - not as thousands of loose files.
            d = os.path.dirname(p)
            a = state.setdefault("albums", {}).setdefault(
                d, {"n": 0, "root": False})
            a["n"] += 1
            a["root"] = (os.path.normpath(d) == state["root"])
            return
        stem = os.path.splitext(os.path.basename(p))[0]
        se = episode_info(stem)
        pic = nfo_at = ""
        if here is not None:
            name = here.for_video(os.path.basename(p), bool(se), self.VIDEO_EXTS)
            pic = os.path.join(os.path.dirname(p), name) if name else ""
            # Its NFO too, from the same names (ui/mw_local_nfo.py).
            name = here.nfo_for(os.path.basename(p), bool(se), self.VIDEO_EXTS)
            nfo_at = os.path.join(os.path.dirname(p), name) if name else ""
        if se:
            sname = clean_title(stem[:se[2]])[0].strip(" -–")
            if not sname:
                sname = os.path.basename(os.path.dirname(p))
            state["series"].setdefault(sname, []).append(
                [se[0], se[1], p, stem])
            if pic:
                state.setdefault("fileart", {})[p] = pic
            if nfo_at:
                state.setdefault("filenfo", {})[p] = nfo_at
            shows = state.setdefault("showart", {})
            if not shows.get(sname):
                # The show's folder is walked before its seasons'.
                cover = state.get("dircover", {}).get(local_art.show_folder(p))
                if cover:
                    shows[sname] = cover
            show_nfos = state.setdefault("shownfo", {})
            if sname not in show_nfos:
                found = state.get("dirnfo", {}).get(local_art.show_folder(p))
                if found:
                    show_nfos[sname] = found
            return
        rel = os.path.relpath(os.path.normpath(p), state["root"])
        parts = rel.split(os.sep)
        row = self._local_file_row(p, stem, stat=False)
        if row is None:
            return
        if pic:
            row["stream_icon"] = pic
        if nfo_at:
            row["_nfo"] = nfo_at
        anchored = bool(row.get("_year")) or bool(_TAG.search(stem))
        if anchored:
            state["movies"].append(row)
        elif len(parts) > 1:
            state["collections"].setdefault(parts[0], []).append(p)
            if pic:
                state.setdefault("fileart", {})[p] = pic
            if nfo_at:
                state.setdefault("filenfo", {})[p] = nfo_at
        else:
            row["_home"] = True       # rendered under its own header
            state["movies"].append(row)

    def _album_rows(self) -> list[dict]:
        """Music as ONE shelf per top-level folder that holds it - a row
        per album buried the list under every CD1/CD2 and every artist.
        Opening it browses the tree (artist -> album -> tracks)."""
        albums = getattr(self, "_local_album_index", {})
        if not albums:
            return []
        root = self._current_cat if isinstance(self._current_cat, str) else ""
        base = os.path.normpath(root) if root else ""
        shelves: dict[str, int] = {}
        for d, info in albums.items():
            n = info.get("n", 0) if isinstance(info, dict) else int(info or 0)
            top = _top_folder(d, base)
            if top is not None:
                shelves[top] = shelves.get(top, 0) + n
        # How much VIDEO each top-level folder holds, so a folder that is
        # mostly films with a stray track in it is not called music.
        vids: dict[str, int] = {}
        for r in (getattr(self, "_local_movies_rows", []) or []):
            top = _top_folder(r.get("_path") or "", base)
            if top:
                vids[top] = vids.get(top, 0) + 1
        for name, paths in (getattr(self, "_local_collection_index", {})
                            or {}).items():
            vids[name] = vids.get(name, 0) + len(paths)

        rows: list[dict] = []
        music_tops = []
        tile = self._folder_tile()
        known = self._local_shelf_memo()
        # A shelf looked for again (after a walk, on Rescan) keeps the cover
        # it shows until the new answer: no flash of the folder glyph.
        showing = {r.get("_path"): r.get("stream_icon")
                   for r in (getattr(self, "all_items", None) or [])
                   if r.get("_kind") == "localalbum"}
        pending: list[str] = []
        for top in sorted(shelves, key=str.lower):
            if not top:
                continue        # loose tracks in the root: not a shelf
            tracks = shelves[top]
            if vids.get(top, 0) > tracks:
                continue        # mostly video: it is not a music shelf
            music_tops.append(top)
            path = os.path.join(root, top)
            icon = known.get(path) if path in known else showing.get(path)
            row = {"name": top, "_kind": "localalbum", "_path": path,
                   "_key": f"localmusic::{top}",
                   "stream_icon": icon or tile,
                   "_desc": tr("local_tracks", n=tracks)}
            if path not in known:
                # Its cover is still being looked for: not one to ask
                # iTunes about meanwhile (_local_fetch_album_art).
                row["_shelf_pending"] = True
                pending.append(path)
            rows.append(row)
        self._local_music_tops = set(music_tops)
        if pending:
            self._local_find_shelf_art(pending)
        return [{"_header": tr("local_music")}] + rows if rows else []

    def _local_shelf_memo(self) -> dict[str, str]:
        """Each music shelf's cover as found ("" for none), for this walk:
        forgotten when a walk ends, on Rescan and with the library cache."""
        memo = getattr(self, "_local_shelf_art", None)
        if memo is None:
            memo = self._local_shelf_art = {}
        return memo

    def _local_find_shelf_art(self, paths: list[str]) -> None:
        """The music shelves' covers looked for on the pool - a folder
        listed per album, a track's embedded art read, each a round trip on
        a share: on the window's thread a big shelf with no art froze it for
        seconds at every slice of the library's walk. A shelf found with
        none is left to the online lookup, as before."""
        busy = getattr(self, "_local_shelf_busy", None)
        if busy is None:
            busy = self._local_shelf_busy = set()
        todo = [p for p in paths if p not in busy]
        if not todo or getattr(self, "pool", None) is None:
            return
        busy.update(todo)
        # Copies: the walk's next slice goes on adding to the index.
        albums = list(getattr(self, "_local_album_index", {}) or {})
        dircover = dict(getattr(self, "_local_dircover", {}) or {})

        def job():
            return {p: self._music_shelf_cover(p, albums, dircover)
                    for p in todo}

        def done(found):
            busy.difference_update(todo)
            found = found or {}
            self._local_shelf_memo().update(found)
            tile = self._folder_tile()
            hit = False
            none = []
            for r in self.all_items or []:
                p = r.get("_path")
                if r.get("_kind") != "localalbum" or p not in found \
                        or not r.pop("_shelf_pending", False):
                    continue
                if found[p] or r.get("stream_icon") != tile:
                    r["stream_icon"] = found[p] or tile
                    hit = True
                if not found[p]:
                    none.append(r)
            if hit:
                self.list_model.refresh_all()
            if none:
                self._local_fetch_album_art(none)

        def fail(e):
            busy.difference_update(todo)
            log.debug("music shelf art failed: %r", e)

        run_async(self.pool, job, done, fail)

    def _music_shelf_cover(self, top_path: str, albums=None,
                           dircover: dict | None = None) -> str:
        """Borrow an album cover from inside the shelf, so "Musik" shows
        real artwork instead of a blank folder. Reads the disk: on the pool
        (_local_find_shelf_art), with copies of the walk's index."""
        if albums is None:
            albums = list(getattr(self, "_local_album_index", {}) or {})
        if dircover is None:
            dircover = getattr(self, "_local_dircover", {}) or {}
        for d in sorted(albums, key=str.lower):
            if not os.path.normpath(d).startswith(os.path.normpath(top_path)):
                continue
            cov = dircover.get(d) or self._cover_in(d)
            if cov:
                return cov
        # Nothing indexed yet (a first visit renders before the walk has
        # got there): look down the tree ourselves.
        return self._cover_in(top_path, depth=2)

    def _embedded_cover(self, track: str) -> str:
        """Album art carried INSIDE the files - the usual case for a
        tagged library with no cover.jpg lying about. Extracted once per
        FOLDER into the image cache.

        Several tracks are tried before giving up: art often sits on the
        album's tracks but not on a stray intro or a hidden track, and
        asking only the first one marked whole albums artless."""
        d = os.path.dirname(track)
        try:
            import hashlib
            from ..core.workers import default_image_cache_dir
            tdir = default_image_cache_dir("thumbs")
            out = str(tdir / ("art-" + hashlib.sha1(
                d.encode("utf-8")).hexdigest() + ".img"))
            if os.path.isfile(out):
                return out if os.path.getsize(out) else ""
            data = cover_bytes(track)
            if not data:
                try:
                    names = sorted(os.listdir(d), key=str.lower)
                except OSError:
                    names = []
                tried = 0
                for n in names:
                    p = os.path.join(d, n)
                    if p == track or not n.lower().endswith(self.AUDIO_EXTS):
                        continue
                    data = cover_bytes(p)
                    tried += 1
                    if data or tried >= 5:
                        break
            os.makedirs(tdir, exist_ok=True)
            with open(out, "wb") as fh:
                fh.write(data or b"")     # empty marks "asked, none there"
            return out if data else ""
        except OSError as e:
            log.debug("embedded cover failed for %s: %s", track, e)
            return ""

    def _album_cover(self, d: str) -> str:
        return self._cover_in(d, depth=1)

    def _cover_in(self, d: str, depth: int = 0,
                  names: list[str] | None = None, is_dir=None) -> str:
        """Artwork for folder *d*: its own picture file (core/local_art.py:
        cover, folder, poster...), else the art embedded in a track inside
        it. An ARTIST folder holds no tracks of its own - only album folders
        - so with depth it borrows from the first album that has any, which
        is what left artist rows blank. *names*: *d*'s listing, read by the
        caller already; *is_dir*: which of them are folders, as that listing
        told it (each asked of the disk otherwise - a round trip on a share)."""
        if names is None:
            try:
                names = os.listdir(d)
            except OSError:
                return ""
        names = sorted(names, key=str.lower)
        lower = {n.lower(): n for n in names}
        own = local_art.Names(names).folder()
        if own:
            return os.path.join(d, own)
        # A show's or a film's folder: its theme tune's picture is not its
        # own, nor what a season's folders hold (_track_in).
        if any(n in lower for n in _VIDEO_NFO):
            return ""
        for n in names[:60]:
            if n.lower().endswith(self.AUDIO_EXTS) and not _theme_tune(n.lower()):
                art = self._embedded_cover(os.path.join(d, n))
                if art:
                    return art
                break            # this folder's tracks carry none
        if depth > 0:
            for n in names[:40]:
                sub = os.path.join(d, n)
                if n.startswith(".") or not (is_dir(n) if is_dir is not None
                                             else os.path.isdir(sub)):
                    continue
                art = self._cover_in(sub, depth - 1)
                if art:
                    return art
        return ""

    def _is_folder_tile(self, url: str) -> bool:
        """The drawn folder glyph is a placeholder, not artwork: a film
        folder wearing one must still be allowed to fetch its poster and
        paint over it, or every film in folder view stays a grey folder."""
        tile = self._folder_tile()
        return bool(tile) and url == tile

    def _folder_tile(self) -> str:
        """A drawn folder icon as an image file the row art loader can
        serve - the delegate otherwise painted its letter placeholder AND
        the name carried a folder emoji, which read as two ugly icons."""
        try:
            from ..core.workers import default_image_cache_dir
            from .theme import P
            color = P["text2"].lstrip("#")
            # Kept once made: asked per row (is this art or the glyph?), a
            # stat each, and a library has thousands of rows.
            memo = getattr(self, "_local_tile", None)
            if memo and memo[0] == color:
                return memo[1]
            path = default_image_cache_dir("thumbs") / f"folder-{color}.png"
            if not path.exists():
                os.makedirs(path.parent, exist_ok=True)
                self._action_pixmap("folder", 128, P["text2"]).save(
                    str(path), "PNG")
            self._local_tile = (color, str(path))
            return str(path)
        except Exception:
            return ""

    def _local_pulse_start(self) -> None:
        try:
            from PyQt6.QtCore import QTimer
            t = getattr(self, "_local_scan_pulse", None)
            if t is None:
                t = QTimer()
                t.setInterval(15000)
                t.timeout.connect(
                    lambda: self._show_busy(self._local_scan_note(), kind="folder"))
                self._local_scan_pulse = t
            t.start()
        except Exception:
            pass   # headless tests: no indicator, no harm

    def _local_pulse_stop(self) -> None:
        t = getattr(self, "_local_scan_pulse", None)
        if t is not None:
            t.stop()

    def _apply_library(self, series: dict, movies: list[dict],
                       collections: dict | None = None) -> None:
        self._local_series_index = series
        self._local_collection_index = collections or {}
        self._local_movies_rows = movies
        rows: list[dict] = []
        if series:
            rows.append({"_header": tr("nav_series")})
            # A show's own poster from its folder, where one lies there
            # (#67): TMDB is asked only about a series with none.
            shows = getattr(self, "_local_show_art", None) or {}
            show_nfos = getattr(self, "_local_show_nfo", None) or {}
            for name in sorted(series, key=str.lower):
                eps = series[name]
                seasons = {e[0] for e in eps}
                row = {"name": name, "_kind": "localseries",
                       "_series_title": name,
                       "_key": f"localseries::{name}",
                       "_clean_title": name, "_poster_kind": "tv",
                       "stream_icon": shows.get(name, ""),
                       "_desc": f"{len(seasons)} × {len(eps)}"}
                if show_nfos.get(name):
                    row["_nfo"] = show_nfos[name]
                rows.append(row)
        films = [m for m in movies if not m.get("_home")]
        home = [m for m in movies if m.get("_home")]
        covers = getattr(self, "_local_cover_index", {})
        root = self._current_cat if isinstance(self._current_cat, str) else ""
        # Folders first (music, then your own), then the cover art -
        # browsable structure at the top, posters below it.
        head: list[dict] = self._album_rows()
        music_tops = getattr(self, "_local_music_tops", set())
        collections = {k: v for k, v in (collections or {}).items()
                       if k not in music_tops}
        if collections:
            head.append({"_header": tr("local_collections")})
            for name in sorted(collections, key=str.lower):
                head.append({"name": name,
                             "_kind": "localcollection",
                             "_series_title": name,
                             "_path": os.path.join(root, name),
                             "_key": f"localcollection::{name}",
                             "stream_icon": covers.get(name)
                             or self._folder_tile(),
                             "_desc": str(len(collections[name]))})
        rows = head + rows
        if films:
            rows.append({"_header": tr("nav_movies")})
            rows += films
        if home:
            rows.append({"_header": tr("local_home_videos")})
            rows += home
        # What their NFO files said, as kept, on them first: a search
        # finds, and the order sorts, what the rows show - and a walk's fresh
        # rows read as the ones on screen.
        self._nfo_apply_known(rows)
        q = self._local_search_text()
        if q:
            # A search reaches INTO the shelves: the query may name an
            # artist or an album that lives inside "Musik", not the shelf
            # itself. Matching folders anywhere in the tree come back as
            # openable rows, matching files as playable ones.
            rows = ([r for r in rows if not r.get("_header")
                     and (q in str(r.get("name") or "").lower()
                          or q in str((r.get("_guess") or {}).get("name") or "").lower())]
                    + self._local_deep_search(q, collections))
            seen = set()
            rows = [r for r in rows
                    if not (r.get("_key") in seen or seen.add(r.get("_key")))]
        else:
            rows = [r for r in rows if r.get("_header")
                    or self._search_filter([r])]
            # In the order picked by what each row shows - an NFO's title,
            # not the file name it replaced; by name too.
            rows = local_order.order_rows(rows, self._local_order())
        # The same rows as on screen (a slice of a walk, Rescan, that found
        # nothing new): left as they are. A list with section headers is
        # laid out row by row - a library of 19,000 films took the window
        # 0.45 s each time, at every slice of a walk. What its NFO files
        # said since it was shown is on it already (_lib_sig_settle): the
        # next slice compares with that, laying it out again only where the
        # names they gave put it in another order.
        sig = self._local_lib_sig(rows)
        model = getattr(self, "list_model", None)
        shown = getattr(self, "_local_lib_shown", None)
        if shown is not None and getattr(self, "_local_lib_sig_stale", False):
            self._local_lib_sig_stale = False
            if self.all_items is shown[0]:
                shown = self._local_lib_shown = (shown[0], self._local_lib_sig(shown[0]))
        if (model is not None and shown is not None
                and self.all_items is shown[0] and sig == shown[1]
                and model.rowCount() == len(self.all_items)):
            if getattr(self, "_local_scan_active", False):
                self._set_status(self._local_scan_note())
            return
        # A row walked again keeps the picture it shows until its own is
        # found again: no flash of initials over a library walked anew.
        icons = {r.get("_key"): r.get("stream_icon")
                 for r in (getattr(self, "all_items", None) or [])
                 if isinstance(r, dict) and r.get("_key") and r.get("stream_icon")}
        if icons:
            for r in rows:
                if not r.get("stream_icon") and r.get("_key") in icons:
                    r["stream_icon"] = icons[r["_key"]]
        self._render_rows(rows, "rec", tr("local_empty"))
        self._local_lib_shown = (self.all_items, sig)
        if getattr(self, "_local_scan_active", False):
            self._busy_say(self._local_scan_note())
        self._local_find_nfo(rows)
        self._local_resolve_posters(
            [r for r in rows if r.get("_kind") in ("local", "localseries")])
        self._local_fetch_album_art(rows)

    def _local_lib_sig(self, rows: list[dict]) -> tuple:
        """What the library's list shows, to tell a list laid out again from
        the same one."""
        return (self._grid_on() if hasattr(self, "_grid_on") else None,
                [(r.get("_key"), r.get("name"), r.get("_desc"),
                  r.get("_header")) for r in rows])

    def _local_scan_note(self, state: dict | None = None) -> str:
        st = state if state is not None else getattr(
            self, "_local_scan_state", None)
        if not st:
            return tr("local_scanning")
        where = os.path.basename(
            (st.get("at") or "").rstrip(os.sep))
        if where:
            # Plain words: the folder it reads, and what it found so far.
            return (tr("notice_reading_folder", name=where) + " · "
                    + tr("notice_files", n=st.get("files", 0)))
        return tr("local_scanning_n", files=st.get("files", 0),
                  folders=st.get("dirs", 0))

    def _local_search_text(self) -> str:
        sb = getattr(self, "search", None)
        if sb is not None:
            try:
                return sb.text().strip().lower()
            except Exception:
                pass
        return (getattr(self, "search_text", "") or "").strip().lower()

    def _local_deep_search(self, q: str,
                           collections: dict | None) -> list[dict]:
        """Folder and file matches anywhere under the shelves, bounded."""
        dirs_seen: dict[str, str] = {}
        files: list[dict] = []
        # Albums are shelves too - "kanye" must find the album folder.
        for d in getattr(self, "_local_album_index", {}):
            name = os.path.basename(d.rstrip(os.sep))
            if q in name.lower() or q in d.lower():
                dirs_seen[d] = name
        for paths in (collections or {}).values():
            for p in paths:
                d = os.path.dirname(p)
                name = os.path.basename(d)
                if q in name.lower() and d not in dirs_seen:
                    dirs_seen[d] = name
                if q in os.path.basename(p).lower() and len(files) < 200:
                    row = self._local_file_row(p, stat=False)
                    if row:
                        at = (getattr(self, "_local_file_nfo", None) or {}).get(p)
                        if at and not p.lower().endswith(self.AUDIO_EXTS):
                            row["_nfo"] = at
                        files.append(row)
        dir_rows = [{"name": n, "_kind": "localdir", "_path": d,
                     "_key": d, "stream_icon": self._folder_tile()}
                    for d, n in sorted(dirs_seen.items(),
                                       key=lambda kv: kv[1].lower())[:100]]
        return dir_rows + files

    def _library_cache_path(self) -> str:
        from ..core.workers import default_image_cache_dir
        return str(default_image_cache_dir("meta") / "local_library.json")

    # Bumped whenever classification changes shape (collections went from
    # full paths to top-level shelves, movies stopped swallowing home
    # videos, ...) - an old cache would re-import rows filed under the old
    # rules forever, so it is discarded once instead.
    _LIB_CACHE_VER = 3

    def _library_cache(self) -> dict:
        """The cached libraries by folder. Read from the file once a
        session and kept as last written: a big library is megabytes of
        JSON, and parsing it holds the interpreter (whichever thread does
        it) for tens of ms - at every visit to the library, before. A copy
        of the roots: a writer adds its own to it."""
        mem = getattr(self, "_local_lib_mem", None)
        if mem is not None:
            return dict(mem)
        roots: dict = {}
        try:
            with open(self._library_cache_path(), encoding="utf-8") as fh:
                v = json.load(fh)
            if isinstance(v, dict) and v.get("_v") == self._LIB_CACHE_VER \
                    and isinstance(v.get("roots"), dict):
                roots = v["roots"]
        except (OSError, ValueError):
            pass
        self._local_lib_mem = roots
        return dict(roots)

    _LIB_CACHE_LOCK = threading.Lock()

    def _save_library_cache(self, root: str, series: dict,
                            movies: list[dict],
                            collections: dict | None = None) -> None:
        """The library as walked, kept for the next visit. Copied here -
        the walk's next slice goes on adding to the same lists - and written
        on the pool: read back, merged and dumped, a library of 20,000 files
        is megabytes of JSON, tens of ms on the window's thread every 15 s
        of a walk. Written in the order asked, an older copy never over a
        newer one."""
        entry = {"series": {k: list(v) for k, v in (series or {}).items()},
                 "movies": list(movies or []),
                 "collections": {k: list(v)
                                 for k, v in (collections or {}).items()},
                 "albums": {k: dict(v) if isinstance(v, dict) else v
                            for k, v in (getattr(self, "_local_album_index",
                                                 {}) or {}).items()},
                 "covers": dict(getattr(self, "_local_cover_index", {})
                                or {}),
                 # The pictures beside its videos (#67): paths under the
                 # person's own folder, as the walk found them.
                 "art": {"files": dict(getattr(self, "_local_file_art", None)
                                       or {}),
                         "shows": dict(getattr(self, "_local_show_art", None)
                                       or {}),
                         # Their NFO files' paths (ui/mw_local_nfo.py); what
                         # those said is kept in its own checked cache.
                         "nfo": dict(getattr(self, "_local_file_nfo", None)
                                     or {}),
                         "shownfo": dict(getattr(self, "_local_show_nfo", None)
                                         or {})}}
        seq = self._local_cache_seq = getattr(self, "_local_cache_seq", 0) + 1
        pool = getattr(self, "pool", None)
        if pool is None:
            self._write_library_cache(root, entry, seq)
            return
        run_async(pool, lambda: self._write_library_cache(root, entry, seq),
                  lambda _r: None,
                  lambda e: log.warning("library cache save failed: %r", e))

    def _write_library_cache(self, root: str, entry: dict, seq: int) -> None:
        with self._LIB_CACHE_LOCK:
            if seq < getattr(self, "_local_cache_written", 0) \
                    or seq <= getattr(self, "_local_cache_floor", 0):
                return          # a newer copy is there, or it was cleared
            try:
                cache = self._library_cache()
                cache[root] = entry
                # Only the latest handful of roots - this is a warm-start,
                # not a database.
                for k in list(cache)[:-8]:
                    cache.pop(k, None)
                path = self._library_cache_path()
                os.makedirs(os.path.dirname(path), exist_ok=True)
                # Beside it, then over it: the window reads the file while
                # this writes.
                part = f"{path}.{threading.get_ident()}.part"
                with open(part, "w", encoding="utf-8") as fh:
                    json.dump({"_v": self._LIB_CACHE_VER, "roots": cache}, fh)
                os.replace(part, path)
                self._local_cache_written = seq
                self._local_lib_mem = cache
            except OSError as e:
                log.warning("library cache save failed: %s", e)

    def _local_open_series(self, title: str, row: dict | None = None) -> None:
        if not title:
            return
        if (getattr(self, "_local_series_index", {}) or {}).get(title):
            # Its own page, over the library as it is (mw_series_page).
            self._open_local_series_page(title, row)
            return
        self._local_push_nav(f"localseries::{title}")
        self._local_clear_search()
        self._local_series = title
        self.back_btn.setText("<-  " + tr("btn_back"))
        self.back_btn.show()
        self._load_local_episodes()
        self._local_remember_place()

    def _load_local_episodes(self) -> None:
        coll = getattr(self, "_local_collection_index", {}).get(
            self._local_series or "")
        # The pictures the walk found beside the files (#67).
        file_art = getattr(self, "_local_file_art", None) or {}
        file_nfo = getattr(self, "_local_file_nfo", None) or {}
        if coll is not None:
            rows = []
            for p in sorted(coll, key=str.lower):
                row = self._local_file_row(p, stat=False)
                if row:
                    if file_art.get(p) and not row.get("stream_icon"):
                        row["stream_icon"] = file_art[p]
                    if file_nfo.get(p) and not row["_path"].lower().endswith(self.AUDIO_EXTS):
                        row["_nfo"] = file_nfo[p]
                    rows.append(row)
            self._nfo_apply_known(rows)
            rows = [r for r in rows if self._search_filter([r])]
            self._render_rows(rows, "rec", tr("local_empty"))
            self._local_find_nfo(rows)
            self._local_resolve_posters(rows)
            self._local_fetch_album_art(rows)
            return
        eps = getattr(self, "_local_series_index", {}).get(
            self._local_series or "", [])
        rows: list[dict] = []
        season_now = None
        for s_no, e_no, p, stem in sorted(eps):
            if s_no != season_now:
                season_now = s_no
                rows.append({"_header": tr("local_season", n=s_no)})
            row = self._local_file_row(p, stem, stat=False)
            if not row:
                continue
            se = episode_info(stem)
            label = clean_title(stem[se[3]:])[0] if se else ""
            row["name"] = f"E{e_no:02d}" + (f" · {label}" if label else "")
            # An episode must not scrobble as a movie under the show's name.
            row["_no_scrobble"] = True
            row["_clean_title"] = ""
            if file_art.get(p) and not row.get("stream_icon"):
                row["stream_icon"] = file_art[p]
            rows.append(row)
        rows = [r for r in rows if r.get("_header")
                or self._search_filter([r])]
        self._render_rows(rows, "rec", tr("local_empty"))

    # -- the pictures already on the disk (#67) -------------------------------

    #: Folders read at once for their pictures: a share answers each in a
    #: round trip, so a few on their way are several times quicker than one.
    ART_READERS = 6
    #: Folders and videos one job looks at before it hands on what it found.
    ART_CHUNK = 12
    #: How often what was found is shown while a big folder is looked through.
    ART_SHOW_MS = 300
    #: How long the file of what was found waits after a change to be written.
    ART_SAVE_MS = 4000

    _ART_SAVE_LOCK = threading.Lock()

    def _art_wanted(self, row: dict) -> bool:
        """Is *row* one to look for a picture of its own for: a folder or a
        video with none yet, not looked for since it was listed."""
        if row.get("_art_looked") or not row.get("_key") or not row.get("_path"):
            return False
        icon = row.get("stream_icon") or ""
        kind = row.get("_kind")
        if kind == "localdir":
            return not icon or self._is_folder_tile(icon)
        return (kind == "local" and not icon
                and str(row["_path"]).lower().endswith(self.VIDEO_EXTS))

    def _local_find_art(self, rows: list[dict]) -> None:
        """The pictures already on the disk for *rows* first (#67) - beside
        a video, in a folder, a season's in its show's folder, as Sonarr,
        Radarr, Kodi, Plex and Jellyfin leave them (core/local_art.py); a
        folder found to be a show's marked to be asked about as a show. What
        was found before is shown at once (core/local_art_cache.py, kept
        between runs) and looked at again in the background once a run; the
        rest is read on a pool of its own, a few folders at once, the top of
        the list first, and shown as it comes (``_art_read``). Then a music
        folder's album search, TMDB for what is still bare
        (``_local_resolve_posters``), then a frame. Nothing is asked of
        anyone about a row that has a picture of its own. Their NFO files
        are read first (ui/mw_local_nfo.py): TMDB waits for what they name."""
        want = [r for r in rows if self._art_wanted(r)]
        if not want or getattr(self, "pool", None) is None:
            self._local_find_nfo(rows)
            self._local_resolve_posters(rows)
            return
        cache = self._art_cache()
        now = time.monotonic()
        known: dict[str, local_art_cache.Found] = {}
        asks: list[tuple[str, str, str, str | None, bool]] = []
        for r in want:
            r["_art_looked"] = True       # one look per row listed
            episode = "_episode_of" in r
            ak = local_art_cache.key(r.get("_kind") or "", str(r["_path"]), episode)
            got = cache.get(ak)
            if got is not None:
                known[r["_key"]] = got
            else:
                r["_art_pending"] = True  # no frame for it before its look
            if got is None or cache.due(ak, now):
                asks.append((r["_key"], ak, str(r["_path"]), r.get("_kind"), episode))
        # Their NFO files before their pictures, once the rows still looked
        # at are marked so: what an NFO names waits for the picture beside it.
        self._local_find_nfo(rows)
        if known:
            self._disk_art_show([r for r in want if r["_key"] in known], known)
        if asks:
            self._art_read(asks)

    def _art_threads(self):
        """The pool the pictures are looked for on (``ART_READERS`` at once):
        never the shared one, which the lists and the guide wait on."""
        threads = getattr(self, "_local_art_threads", None)
        if threads is None:
            from PyQt6.QtCore import QThreadPool
            threads = self._local_art_threads = QThreadPool()
            threads.setMaxThreadCount(self.ART_READERS)
        return threads

    def _art_era_now(self, threads) -> tuple[int, int]:
        """The listing the pictures and the NFO files are read for now: a
        newer one lets go of what an older one queued and has not begun."""
        gen = self._load_gen
        token = getattr(self, "_local_list_token", 0)
        if getattr(self, "_local_art_era", None) != (gen, token):
            self._local_art_era = (gen, token)
            threads.clear()               # an older listing's, not begun yet
            self._local_art_shown, self._local_art_gone = {}, {}
            self._local_art_waiting = 0
            self._local_nfo_flight = {}   # what was queued for it is gone
        return gen, token

    def _art_read(self, asks: list[tuple[str, str, str, str | None, bool]]) -> None:
        """*asks* looked for on the disk, ``ART_CHUNK`` a job on the pictures'
        own pool, in the order the list shows them; what each job finds kept
        and shown (``_disk_art_came``). A newer listing lets go of what an
        older one still waits for."""
        threads = self._art_threads()
        gen, token = self._art_era_now(threads)
        place = {r.get("_key"): i for i, r in enumerate(self.all_items or [])
                 if isinstance(r, dict)}
        asks = sorted(asks, key=lambda a: place.get(a[0], len(place)))
        video_exts = self.VIDEO_EXTS

        def stale() -> bool:
            return gen != self._load_gen \
                or token != getattr(self, "_local_list_token", 0)

        chunks = [asks[at:at + self.ART_CHUNK] for at in range(0, len(asks), self.ART_CHUNK)]
        self._local_art_waiting = getattr(self, "_local_art_waiting", 0) + len(chunks)
        for chunk in chunks:
            run_async(threads,
                      lambda c=chunk: self._art_look(c, video_exts, stale),
                      lambda found, g=gen, t=token: self._disk_art_came(found, g, t),
                      lambda e, c=chunk, g=gen, t=token: self._art_failed(c, e, g, t))

    def _art_look(self, chunk: list[tuple[str, str, str, str | None, bool]],
                  video_exts: tuple[str, ...], stale) -> dict:
        """On the pictures' pool: what *chunk*'s rows have on the disk, by
        row key - each folder read once (``_listing``); none once the list
        it was asked for is gone (*stale*)."""
        listed: dict[str, list | None] = {}
        out: dict[str, tuple[str, local_art_cache.Found | None]] = {}
        for row_key, ak, path, kind, episode in chunk:
            if stale():
                break
            out[row_key] = (ak, self._art_one(path, kind, episode, video_exts, listed))
        return out

    def _art_one(self, path: str, kind: str | None, episode: bool,
                 video_exts: tuple[str, ...], listed: dict) -> local_art_cache.Found | None:
        """What a folder or a video has on the disk: a folder its own picture,
        a season's from its show's folder (else the show's own), else - with
        no video in it - as an album's (``_cover_in``); a video the picture
        beside it, a film alone in its folder the folder's. None when its
        folder could not be read (a share away for a moment): what was found
        before stays."""
        def entries_of(d: str) -> list | None:
            if d not in listed:
                listed[d] = _listing(d)
            return listed[d]

        if kind == "localdir":
            got = entries_of(path)
            if got is None:
                return None
            names = [e.name for e in got]
            here = local_art.Names(names)
            show = here.is_show()
            video = here.is_video_folder() or any(n.lower().endswith(video_exts) for n in names)
            picture = ""
            own = here.folder()
            if own:
                return local_art_cache.Found(os.path.join(path, own), show, video)
            base = path.rstrip(os.sep)
            season = local_art.season_number(os.path.basename(base))
            if season is not None:
                above = os.path.dirname(base)
                up_got = entries_of(above) if above and above != base else None
                up = local_art.Names([e.name for e in up_got]) if up_got is not None else None
                pic = (up.season(season) or up.folder()) if up is not None else None
                if pic:
                    picture = os.path.join(above, pic)
            elif not video:
                kinds = {e.name: e for e in got}
                picture = self._cover_in(path, depth=1, names=names,
                                         is_dir=lambda n: _is_dir(kinds.get(n))) or ""
            return local_art_cache.Found(picture, show, video)
        folder = os.path.dirname(path)
        got = entries_of(folder)
        if got is None:
            return None
        here = local_art.Names([e.name for e in got])
        pic = here.for_video(os.path.basename(path), episode, video_exts)
        return local_art_cache.Found(os.path.join(folder, pic) if pic else "")

    def _art_failed(self, chunk: list, err: object, gen: int, token: int) -> None:
        log.debug("local pictures not read: %r", err)
        keys = {a[0] for a in chunk}
        for r in self.all_items or ():
            if isinstance(r, dict) and r.get("_key") in keys:
                r.pop("_art_pending", None)
        self._disk_art_came({}, gen, token)

    def _disk_art_came(self, found: dict, gen: int, token: int) -> None:
        """A job's finds: kept (core/local_art_cache.py, written a moment
        later) and, where they are not what the row shows already, shown
        with the others that came meanwhile - at once when nothing more is
        on its way or ``ART_SHOW_MS`` has passed since the last time, else
        that long after it."""
        if gen != self._load_gen or token != getattr(self, "_local_list_token", 0):
            return
        self._local_art_waiting = max(0, getattr(self, "_local_art_waiting", 1) - 1)
        cache = self._art_cache()
        now = time.monotonic()
        pending = getattr(self, "_local_art_shown", None)
        if pending is None:
            pending = self._local_art_shown = {}
        gone = getattr(self, "_local_art_gone", None)
        if gone is None:
            gone = self._local_art_gone = {}
        changed = False
        for row_key, (ak, got) in found.items():
            if got is None:                 # not read: what was found stays
                pending.setdefault(row_key, None)
                continue
            old = cache.get(ak)
            if cache.put(ak, got, now):
                changed = True
                pending[row_key] = got
                if old is not None and old.picture and old.picture != got.picture:
                    gone[row_key] = old.picture    # shown, and no longer there
            else:
                pending.setdefault(row_key, None)   # as shown: only unmarked
        if changed:
            self._art_cache_save_soon()
        since = (now - getattr(self, "_local_art_last_show", 0.0)) * 1000
        if not self._local_art_waiting or since >= self.ART_SHOW_MS:
            self._disk_art_flush()
            return
        timer = getattr(self, "_local_art_show_timer", None)
        if timer is None:
            from PyQt6.QtCore import QTimer
            timer = self._local_art_show_timer = QTimer()
            timer.setSingleShot(True)
            timer.timeout.connect(self._disk_art_flush)
        if not timer.isActive():
            timer.start(max(1, int(self.ART_SHOW_MS - since)))

    def _disk_art_flush(self) -> None:
        self._local_art_last_show = time.monotonic()
        timer = getattr(self, "_local_art_show_timer", None)
        if timer is not None:
            timer.stop()
        pending = getattr(self, "_local_art_shown", None) or {}
        gone = getattr(self, "_local_art_gone", None) or {}
        self._local_art_shown, self._local_art_gone = {}, {}
        if not pending:
            return
        rows = [r for r in self.all_items or ()
                if isinstance(r, dict) and r.get("_key") in pending]
        for r in rows:
            if gone.get(r["_key"]) and r.get("stream_icon") == gone[r["_key"]]:
                r["stream_icon"] = ""        # its picture taken away since
        new = {k: v for k, v in pending.items() if v is not None}
        for r in rows:
            if r["_key"] not in new:
                r.pop("_art_pending", None)
        if new:
            self._disk_art_show([r for r in rows if r["_key"] in new], new)

    def _disk_art_show(self, rows: list[dict],
                       found: dict[str, local_art_cache.Found]) -> None:
        """*found* put on *rows* (``_apply_disk_art``), then for what is
        still bare a music folder's album search - never a folder with a
        video in it - and TMDB."""
        info: dict[str, dict] = {}
        for k, got in found.items():
            entry: dict = {"_video_dir": got.video}
            if got.picture:
                entry["stream_icon"] = got.picture
            if got.show:
                entry["_poster_kind"] = "tv"
            info[k] = entry
        self._apply_disk_art(rows, info)
        bare = [r for r in rows if r.get("_kind") == "localdir"
                and not r.get("_video_dir")
                and (not r.get("stream_icon") or self._is_folder_tile(r["stream_icon"]))]
        if bare:
            self._local_fetch_album_art(bare)
        self._local_resolve_posters(rows)

    def _apply_disk_art(self, rows: list[dict], found: dict[str, dict]) -> None:
        """What ``_art_one`` found put on *rows* and the list's own:
        one's own picture over a guess (TMDB's, the album search's), a
        folder with none its glyph, a show's folder's kind kept, a folder
        with a video in it marked so."""
        if not found:
            return
        folder = self._folder_tile()
        seen: set[int] = set()
        hit = False
        for r in [*rows, *(getattr(self, "all_items", None) or [])]:
            if not isinstance(r, dict) or id(r) in seen:
                continue
            seen.add(id(r))
            info = found.get(r.get("_key"))
            if info is None:
                continue
            r["_art_looked"] = True
            r.pop("_art_pending", None)
            if info.get("_poster_kind"):
                r["_poster_kind"] = info["_poster_kind"]
            if info.get("_video_dir"):
                r["_video_dir"] = True
            pic = info.get("stream_icon")
            if pic:
                if r.get("stream_icon") != pic:
                    r["stream_icon"] = pic
                    hit = True
            elif r.get("_kind") == "localdir" and not r.get("stream_icon"):
                r["stream_icon"] = folder
                hit = True
        model = getattr(self, "list_model", None)
        if hit and model is not None:
            model.refresh_all()

    # -- what was found, kept between runs --------------------------------------

    def _art_cache_path(self) -> str:
        from ..core.workers import default_image_cache_dir
        return str(default_image_cache_dir("meta") / "local_folder_art.json")

    def _art_cache(self) -> local_art_cache.Cache:
        """Which picture each folder and video has, as found: read from its
        file the first time it is asked for this run (at most
        ``local_art_cache.FILE_MAX``, checked entry by entry)."""
        cache = getattr(self, "_local_art_cache", None)
        if cache is None:
            cache = self._local_art_cache = local_art_cache.Cache()
            data = cache_file.read(self._art_cache_path(), local_art_cache.FILE_MAX)
            if data:
                cache.load(data)
            cache.dirty = False
        return cache

    def _art_cache_save_soon(self) -> None:
        timer = getattr(self, "_local_art_save_timer", None)
        if timer is None:
            from PyQt6.QtCore import QTimer
            timer = self._local_art_save_timer = QTimer()
            timer.setSingleShot(True)
            timer.setInterval(self.ART_SAVE_MS)
            timer.timeout.connect(self._art_cache_save)
        if not timer.isActive():
            timer.start()

    def _art_cache_save(self, now: bool = False) -> None:
        """What was found written to its file - on the pool, or *now* (the
        window closing) -, a copy made here and written in the order asked:
        an older one never over a newer one, nothing after it was cleared.
        Never raises: nothing a cache does may break the window's close
        (core/cache_file.py: no link followed, no pipe waited on)."""
        cache = getattr(self, "_local_art_cache", None)
        if cache is None or not cache.dirty:
            return
        cache.dirty = False
        entries = cache.snapshot()
        path = self._art_cache_path()
        seq = self._local_art_seq = getattr(self, "_local_art_seq", 0) + 1

        def write() -> None:
            text = local_art_cache.dumps(entries)
            with self._ART_SAVE_LOCK:
                if seq < getattr(self, "_local_art_written", 0) \
                        or seq <= getattr(self, "_local_art_floor", 0):
                    return
                cache_file.write(path, text)
                self._local_art_written = seq

        pool = getattr(self, "pool", None)
        if now or pool is None:
            try:
                write()
            except (OSError, ValueError) as e:
                log.debug("local pictures' cache not written: %r", e)
            return
        try:
            run_async(pool, write, lambda _r: None,
                      lambda e: log.debug("local pictures' cache not written: %r", e))
        except Exception as e:  # noqa: BLE001 - a timer's slot: never the app's end
            log.debug("local pictures' cache not written: %r", e)

    def _local_close_caches(self) -> None:
        """The window closing: what was found beside the videos and what
        their NFO files said written now - whatever goes wrong said in the
        log alone: nothing a cache does may break the window's close."""
        for save in (getattr(self, "_art_cache_save", None),
                     getattr(self, "_nfo_cache_save", None)):
            if save is None:
                continue
            try:
                save(now=True)
            except Exception:
                log.exception("Local files: a cache not written as the window closed")

    def _art_cache_clear(self) -> None:
        """What was found forgotten, its file too (Settings > Advanced's
        Clear library cache)."""
        cache = getattr(self, "_local_art_cache", None)
        if cache is not None:
            cache.clear()
            cache.dirty = False
        self._local_art_floor = getattr(self, "_local_art_seq", 0)
        try:
            os.unlink(self._art_cache_path())
        except OSError:
            pass

    def _art_recheck(self, folder: str) -> None:
        """Rescan: what is in *folder* looked at on the disk again now."""
        cache = getattr(self, "_local_art_cache", None)
        if cache is not None and folder:
            cache.recheck_under(folder)

    # -- TMDB artwork --------------------------------------------------------

    #: TMDB's answers for Local files' cards, by kind, words and year: a
    #: hit's poster address, a miss the day it was asked - asked again
    #: POSTER_MISS_DAYS later. v3 (#67): v2 kept shows' folders' film
    #: guesses ("Ben 10 (2016)" a 2009 film) and every miss for good.
    POSTER_KEY = "local_tmdb_posters_v3"
    POSTER_MISS_DAYS = 30

    def _local_poster_cache(self) -> dict:
        if not getattr(self, "_local_posters_old_gone", False):
            self._local_posters_old_gone = True
            for old in ("local_tmdb_posters", "local_tmdb_posters_v2"):
                self.settings.remove(old)
        try:
            v = json.loads(self.settings.value(self.POSTER_KEY, "") or "{}")
            return v if isinstance(v, dict) else {}
        except ValueError:
            return {}

    @classmethod
    def _poster_known(cls, value: object, today: int) -> str | None:
        """What the cache says of a title: its poster, "" for a miss asked
        within POSTER_MISS_DAYS, None - ask TMDB - for anything else."""
        if isinstance(value, str) and value:
            return value
        if isinstance(value, int) and not isinstance(value, bool) \
                and 0 <= today - value < cls.POSTER_MISS_DAYS:
            return ""
        return None

    def _poster_ask(self, row: dict) -> tuple[str, str, str] | None:
        """(words, year, kind) TMDB is asked by for *row*'s card, or None
        for one that is not asked: music, an episode (a frame of its own),
        a title of no letters, and a film with neither a year nor a release
        tag in its name - a guess that put films' posters on home videos. A
        show's folder (``_poster_kind`` "tv", core/local_art.py) is asked as
        a show, by its tidied name, with a year or without."""
        if (row.get("_path") or "").lower().endswith(self.AUDIO_EXTS) \
                or row.get("_album") or row.get("_artist"):
            return None
        if "_episode_of" in row:
            return None
        kind = row.get("_poster_kind") or "vod"
        name = str(row.get("name") or "")
        words = str(row.get("_clean_title") or "")
        if not words:
            words = clean_title(name)[0] if row.get("_kind") == "localdir" else name
        if not re.search(r"[A-Za-zÀ-ÿ]", words):
            return None
        year = str(row.get("_year") or "")
        if not (len(year) == 4 and year.isdigit()):
            year = ""
        if kind == "vod" and not year \
                and not _TAG.search(row.get("_filename") or name):
            return None
        return words, year, kind

    def _poster_asks(self, row: dict) -> list[tuple[str, str, object, str, str]]:
        """The ways *row*'s poster is asked of TMDB, in order, each (cache
        key, how, what, year, kind): by the TMDB id its NFO names
        (ui/mw_local_nfo.py) - the key and the id alone -, else by its IMDb
        id through TMDB's /find - the key and that id alone -, then by its
        words (``_poster_ask``). Never an episode's: its picture is its own
        or a frame. An id's key ("tmdb=vod:603", "imdb=vod:tt0133093") never
        meets a search's ("vod:Alien|1979")."""
        out: list[tuple[str, str, object, str, str]] = []
        if "_episode_of" not in row and not (row.get("_path") or "").lower().endswith(self.AUDIO_EXTS):
            kind = "tv" if row.get("_tmdb_kind") == "tv" else "vod"
            tid = row.get("_tmdb")
            if isinstance(tid, int) and not isinstance(tid, bool) and 0 < tid < 10 ** 10:
                out.append((f"tmdb={kind}:{tid}", "id", tid, "", kind))
            imdb = row.get("_imdb")
            if isinstance(imdb, str) and re.fullmatch(r"tt[0-9]{7,10}", imdb):
                out.append((f"imdb={kind}:{imdb}", "imdb", imdb, "", kind))
        ask = self._poster_ask(row)
        if ask is not None:
            t, y, k = ask
            out.append((f"{k}:{t}|{y}", "search", t, y, k))
        return out

    @staticmethod
    def _poster_names(row: dict) -> tuple[str, ...]:
        """Every name *row* goes by - its NFO's, the file name's, its show's
        (ui/mw_privacy.every_name) - each of which private viewing may hold
        (core/privacy.title_private)."""
        from .mw_privacy import every_name
        return every_name(row)

    @staticmethod
    def _tmdb_poster(url: object) -> bool:
        """Whether *url* is a poster TMDB's answer gave (its picture server)."""
        from ..providers.metadata import TmdbClient
        return isinstance(url, str) and url.startswith(TmdbClient.IMG_BASE)

    # One batch is a burst of TMDB round trips; 80 keeps the worker from
    # holding the pool for a minute at a time. Batches chain until the
    # shelf is done, so a 900-film folder is not "the first 80 only".
    _POSTER_BATCH = 80
    _POSTER_ROUNDS = 40

    def _local_resolve_posters(self, files: list[dict],
                               _round: int = 0) -> None:
        """Fill rows that have no picture of their own with TMDB's poster,
        resolved off the UI thread and kept in settings (``POSTER_KEY``): a
        film by its title, a show's folder or a series as a show, a year
        choosing among the hits - only one within a year of it (#67) - from
        the search's own answer (``TmdbClient.poster_by_search``: no details
        asked) - or, where its NFO names one, by its TMDB id or its IMDb id
        first (``_poster_asks``: the key and the id alone), the search after
        a miss. A miss is kept too and asked again POSTER_MISS_DAYS later.
        Nothing is asked while offline, nor about a title playing privately
        by any name it goes by (``_poster_names``) or by the words it would
        be asked by. What has a picture already - one of the person's own
        found beside it (``_local_find_art``) - is never asked about; TMDB's
        poster for the file name's guess is asked again once an NFO names
        the title. A row whose own picture or NFO is still being read waits
        for it.

        One batch at a time: rows asked for while one runs - the NFO files'
        as they come - wait for it and go with the next (``_poster_next``),
        so each batch reads what the one before it wrote, and one writes at
        a time."""
        tm = getattr(self.tmdb, "client", self.tmdb)
        if not files:
            return
        if tm is None:
            log.info("tmdb: no resolver (no API key configured) - "
                     "falling back to frame-grab thumbnails")
            self._local_make_thumbs(
                [r for r in files if not r.get("stream_icon")])
            return
        chain = getattr(self, "_local_poster_chain", None)
        if chain is None:
            chain = self._local_poster_chain = {"busy": False, "rows": {}}
        if chain["busy"]:
            for f in files:
                if isinstance(f, dict) and f.get("_key"):
                    chain["rows"][f["_key"]] = f
            return
        cache = self._local_poster_cache()
        today = int(time.time() // 86400)
        cand: list[dict] = []
        redo: set[str] = set()
        for f in files:
            if f.get("_art_pending") or self._nfo_waits(f):
                continue          # its own picture or its NFO still read
            icon = f.get("stream_icon")
            # TMDB's poster for the file name's guess, and its NFO names the
            # title now: asked again by what the NFO says.
            again = bool(icon) and self._tmdb_poster(icon) \
                and bool(f.get("_tmdb") or f.get("_imdb") or f.get("_nfo_title"))
            if icon and not self._is_folder_tile(icon) and not again:
                continue
            asks = self._poster_asks(f)
            if not asks:
                continue
            known = [self._poster_known(cache.get(a[0]), today) for a in asks]
            if all(k == "" for k in known):
                continue          # known miss must not hog the batch
            first = next((k for k in known if k != ""), None)
            if again:
                if first == icon:
                    continue      # the answer it shows already
                redo.add(f["_key"])
            names = self._poster_names(f) + tuple(
                str(a[2]) for a in asks if a[1] == "search")
            cand.append({"_key": f["_key"], "asks": asks, "names": names})
        if not cand:
            # Nothing to ask TMDB (a season's episodes, home videos): the
            # frames at once, as the lookups' end would give them - the
            # whole list's when a batch before handed them on (done).
            owed = chain.pop("frames", None) == (
                self._load_gen, getattr(self, "_local_list_token", 0))
            self._local_make_thumbs(
                [r for r in (self.all_items if owed else files) if r.get("_kind") == "local"
                 and not r.get("stream_icon")])
            return
        todo = cand[:self._POSTER_BATCH]
        more = len(cand) > len(todo)
        gen = self._load_gen
        token = getattr(self, "_local_list_token", 0)
        cleared = getattr(self, "_local_poster_cleared", 0)
        state: dict[str, bool] = {}
        chain["busy"] = True

        def ask(how: str, what: object, year: str, kind: str) -> str:
            if how == "id":
                return tm.poster_by_id(what, kind) or ""
            if how == "imdb":
                return tm.poster_by_imdb(what, kind) or ""
            return tm.poster_by_search(str(what), kind, year=int(year) if year else None,
                                       strict=bool(year)) or ""

        def job():
            out, changed, errors = {}, False, 0
            gone_offline = False
            for f in todo:
                url = None
                for ck, how, what, year, kind in f["asks"]:
                    got = self._poster_known(cache.get(ck), today)
                    if got is None:
                        if offline.on():
                            gone_offline = True
                            break  # nothing goes out offline, nothing kept
                        if any(privacy.title_private(n) for n in f["names"]):
                            break  # what plays privately is asked nothing
                        try:
                            got = ask(how, what, year, kind)
                        except Exception as e:
                            if not errors:
                                log.warning("tmdb lookup failed (%s): %r",
                                            privacy.for_log(f["names"][0] if f["names"] else ""), e)
                            errors += 1
                            break  # not cached: retried next visit
                        cache[ck] = got or today
                        changed = True
                    if got:
                        url = got
                        break
                if url:
                    out[f["_key"]] = url
                if gone_offline:
                    break
            if changed and cleared == getattr(self, "_local_poster_cleared", 0):
                self.settings.setValue(self.POSTER_KEY, json.dumps(cache))
            # Progress is either art to show or a miss written down -
            # both shrink the next round. A round with neither (every
            # lookup errored) must not chain, or a dead API key spins.
            state["progressed"] = bool(changed or out)
            log.info("tmdb posters: %d/%d resolved (%d errors, %d left)",
                     len(out), len(todo), errors, len(cand) - len(todo))
            return out

        def done(out):
            if gen != self._load_gen \
                    or token != getattr(self, "_local_list_token", 0):
                self._poster_next([], 0)          # what waited, if anything
                return
            hit = False
            for r in self.all_items:
                u = (out or {}).get(r.get("_key"))
                icon = r.get("stream_icon")
                if u and (not icon or self._is_folder_tile(icon)
                          or (r.get("_key") in redo and self._tmdb_poster(icon)
                              and icon != u)):
                    r["stream_icon"] = u
                    hit = True
            if hit:
                self.list_model.refresh_all()
            if more and state.get("progressed") \
                    and _round + 1 < self._POSTER_ROUNDS:
                # The rest of the shelf. Resolved rows now carry art and
                # misses are kept with their day, so each round starts from
                # a strictly smaller candidate set and this terminates.
                self._poster_next(files, _round + 1)
                return
            chain["frames"] = (gen, token)        # the frames once all is asked
            if self._poster_next([], 0):
                return
            chain.pop("frames", None)
            if more:
                log.info("tmdb posters: stopping with %d unresolved "
                         "(round %d, progressed=%s)",
                         len(cand) - len(todo), _round,
                         state.get("progressed"))
            # Whatever TMDB could not name gets a frame grab instead -
            # but only once the lookups are done, or we would spend
            # ffmpeg on files that were still queued for a poster.
            self._local_make_thumbs(
                [r for r in self.all_items
                 if r.get("_kind") == "local"
                 and not r.get("stream_icon")])

        run_async(self.pool, job, done, lambda _e: self._poster_next([], 0))

    def _poster_next(self, files: list[dict], _round: int) -> bool:
        """A batch ended: the next - the rows asked for meanwhile with
        *files* (the rest of this one, its next round); True when there is
        one."""
        chain = self._local_poster_chain
        chain["busy"] = False
        waiting = list(chain["rows"].values())
        chain["rows"] = {}
        if not waiting and not files:
            return False
        if waiting:
            keys = {f.get("_key") for f in waiting}
            files = [f for f in files if f.get("_key") not in keys] + waiting
            _round = 0                            # new rows, rounds of their own
        self._local_resolve_posters(files, _round)
        return True

    _THUMB_BATCH = 24
    _THUMB_ROUNDS = 40

    def _local_make_thumbs(self, rows: list[dict],
                           _round: int = 0) -> None:
        """A real thumbnail for a file TMDB knows nothing about: grab one
        frame with ffmpeg into the image cache and point the row at the
        file - the loader reads local paths directly. Bounded per batch and
        chained until the shelf is done, 30 s per file; a file ffmpeg can
        make nothing of is remembered so it is not tried again."""
        import hashlib
        import subprocess
        # The same lookup the cast bridge uses: the ffmpeg shipped inside a
        # frozen build first, then PATH and the usual install places. PATH
        # alone found nothing in the Windows and macOS bundles (and nothing
        # Homebrew-installed for an app launched from Finder), so those
        # never got a single thumbnail.
        from ..core.player_exec import NO_WINDOW
        from ..providers.cast_bridge import ffmpeg_path
        ff = ffmpeg_path()
        bad = getattr(self, "_local_thumb_fail", None)
        if bad is None:
            bad = self._local_thumb_fail = set()
        # Files a job is grabbing now: a list read in slices asks for its
        # rows' thumbnails at each, and one ffmpeg per file is enough.
        busy = getattr(self, "_local_thumb_busy", None)
        if busy is None:
            busy = self._local_thumb_busy = set()
        cand = [(r["_key"], r["_path"]) for r in rows
                if r.get("_path") and not r.get("stream_icon")
                and not r.get("_art_pending")     # its own picture still looked for
                and not self._nfo_waits(r)        # its NFO may name it to TMDB
                and r["_path"].lower().endswith(self.VIDEO_EXTS)
                and r["_path"] not in bad and r["_path"] not in busy]
        todo = cand[:self._THUMB_BATCH]
        more = len(cand) > len(todo)
        if not ff or not todo:
            return
        busy.update(p for _k, p in todo)
        from ..core.workers import default_image_cache_dir
        tdir = str(default_image_cache_dir("thumbs"))
        gen = self._load_gen
        token = getattr(self, "_local_list_token", 0)

        def job():
            os.makedirs(tdir, exist_ok=True)
            out = {}
            for key, path in todo:
                tp = os.path.join(
                    tdir,
                    hashlib.sha1(path.encode("utf-8")).hexdigest() + ".jpg")
                if not os.path.isfile(tp):
                    for ss in ("120", "1"):   # short clips: retry from start
                        try:
                            subprocess.run(
                                [ff, "-nostdin", "-v", "error", "-ss", ss,
                                 "-i", path, "-frames:v", "1",
                                 "-vf", "scale=480:-2", "-q:v", "4",
                                 "-y", tp],
                                timeout=30, check=True,
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                                creationflags=NO_WINDOW)
                        except Exception:
                            continue
                        # A seek past a short clip's end succeeds with no
                        # frame at all: from its start then.
                        if os.path.isfile(tp) and os.path.getsize(tp) > 0:
                            break
                if os.path.isfile(tp) and os.path.getsize(tp) > 0:
                    out[key] = tp
            return out

        def done(out):
            busy.difference_update(p for _k, p in todo)
            if gen != self._load_gen \
                    or token != getattr(self, "_local_list_token", 0):
                return
            out = out or {}
            # A file ffmpeg could not grab from stays iconless forever;
            # without remembering it, the next round would pick the same
            # 24 and never reach the rest of the folder.
            bad.update(p for k, p in todo if k not in out)
            hit = False
            for r in self.all_items:
                u = out.get(r.get("_key"))
                if u and not r.get("stream_icon"):
                    r["stream_icon"] = u
                    hit = True
            if hit:
                self.list_model.refresh_all()
            if more and _round + 1 < self._THUMB_ROUNDS:
                self._local_make_thumbs(rows, _round + 1)

        run_async(self.pool, job, done,
                  lambda _e: busy.difference_update(p for _k, p in todo))

    # -- album art from the internet -----------------------------------------

    def _music_art_cache(self) -> dict:
        try:
            v = json.loads(
                self.settings.value("music_art_v1", "") or "{}")
            return v if isinstance(v, dict) else {}
        except ValueError:
            return {}

    # How many entries of a folder, and of how many of its folders, are
    # read for a track - a share answers each in a round trip.
    _TRACK_LOOK = 40
    _DISC_LOOK = 4

    def _without_album_cover(self, row: dict) -> dict:
        """*row* without an album cover it should never have had: a video
        cached with one before #67's fix gets its poster or a frame again."""
        path = row.get("_path") or ""
        if not (isinstance(path, str) and path.lower().endswith(self.AUDIO_EXTS)) \
                and _itunes_cover(row.get("stream_icon") or ""):
            row["stream_icon"] = ""
        return row

    def _first_track(self, d: str) -> str | None:
        """A music file in *d* - or, for an album in disc folders ("CD1"),
        in one of its first folders - else None: a folder with a video in
        it (or in its first folder that has a file), or nothing playable,
        holds no album."""
        track, video, names = self._track_in(d)
        if track or video:
            return track
        looked = 0
        for n in names:
            if looked >= self._DISC_LOOK:
                break
            sub = os.path.join(d, n)
            if n.startswith(".") or n.lower() in _THEME_DIRS \
                    or not os.path.isdir(sub):
                continue
            looked += 1
            track, video, _names = self._track_in(sub)
            if track or video:
                return track          # a show's season: no album
        return None

    def _track_in(self, d: str) -> tuple[str | None, bool, list[str]]:
        """(a music file in *d* or None, whether a video is there, the
        names read): the first of its entries, in name order. A show's or
        a film's folder is a video's, whatever music it holds: its theme
        tune is no track (`theme.mp3`, _theme_tune), and the media
        managers' `tvshow.nfo` or `movie.nfo` say so (#67: 30 Rock's
        folder, its seasons in folders and its theme.mp3 at the top)."""
        try:
            entries = os.listdir(d)
        except OSError:
            return None, False, []
        names = sorted(entries, key=str.lower)[:self._TRACK_LOOK]
        if any(n.lower() in _VIDEO_NFO for n in entries):
            return None, True, names
        video = False
        for n in names:
            low = n.lower()
            if low.endswith(self.AUDIO_EXTS) and not _theme_tune(low):
                return os.path.join(d, n), video, names
            video = video or low.endswith(self.VIDEO_EXTS)
        return None, video, names

    def _album_id(self, d: str, music: bool = False) -> tuple[str, str]:
        """(artist, album) for a folder of music, from a track's tags -
        falling back to the folder name, which by convention is "Artist -
        Album". ("", "") for a folder with no music in it: a folder of
        videos is never named to the album search ("Season 2" or a show's
        name found an album's cover, #67). *music*: the folder is known to
        hold music (an album the library sorted, a track's own folder), so
        its name is its album even where no track can be read."""
        track = self._first_track(d)
        if track is None and not music:
            return "", ""
        if track is not None:
            t = read_tags(track)[0]
            a = t.get("albumartist") or t.get("artist") or ""
            b = t.get("album") or ""
            if a or b:
                return a, b
        base = os.path.basename(d.rstrip(os.sep))
        artist, _, album = base.partition(" - ")
        return (artist, album) if album else ("", base)

    _ART_BATCH = 40
    # Folders a job reads for their album's name at most - a known miss
    # costs that read too, and on a share each is a round trip.
    _ART_LOOK = 200
    _ART_ROUNDS = 40

    def _local_fetch_album_art(self, rows: list[dict], _round: int = 0,
                               _dirs: list[str] | None = None) -> None:
        """Cover art for albums that carry none of their own, looked up by
        artist and album on the iTunes search service - no API key, one
        request per album, and the answer (misses included) is remembered
        so the same album is never asked about twice. Batched and chained,
        so a big music shelf is not "the first forty albums only". Only for
        music - an album, a music file's folder, a folder a track is found
        in -, never a video's row or a folder of videos (#67: a show's
        folder named to the search took an album's cover).

        Here only the folders are gathered: naming an album lists its folder
        and reads a track's tags, a network round trip each on a share, and
        on the window's thread a search's hundreds of matches froze it for
        seconds. The job reads them, a known miss passed over there (it
        never takes a lookup's place in the batch), and the next round goes
        on from the folder the last one stopped at. What a folder came to
        is kept for the session (_local_art_memo): a row made again - the
        library's at every slice of its walk, a folder's rows read in slices
        - takes its art from there, and a folder is never read twice for it
        while a job for it is under way."""
        if self.settings.value("music_art_online", "true") != "true":
            return
        memo = self._local_art_memo()
        busy = getattr(self, "_local_art_busy", None)
        if busy is None:
            busy = self._local_art_busy = set()
        music = getattr(self, "_local_art_music", None)
        if music is None:
            music = self._local_art_music = set()
        if _dirs is None:
            _dirs = []
            seen: set[str] = set()
            known = False
            for r in rows:
                kind = r.get("_kind")
                if kind not in ("localalbum", "localdir", "local") \
                        or r.get("_shelf_pending"):
                    continue
                if kind == "local" and not (r.get("_path") or "").lower() \
                        .endswith(self.AUDIO_EXTS):
                    continue          # a video: its poster or a frame (#67)
                icon = r.get("stream_icon") or ""
                if icon and "/folder-" not in icon:
                    continue          # already has real art
                d = (r.get("_path") if kind != "local"
                     else os.path.dirname(r.get("_path") or ""))
                if not d:
                    continue
                if kind != "localdir":
                    music.add(d)      # an album, or a track's own folder
                if d in memo:
                    if memo[d]:
                        r["stream_icon"] = memo[d]
                        known = True
                    continue          # found before, or a known miss
                if d not in seen and d not in busy:
                    seen.add(d)
                    _dirs.append(d)
            if known and getattr(self, "list_model", None) is not None:
                self.list_model.refresh_all()
            busy.update(_dirs)
        if not _dirs or getattr(self, "pool", None) is None:
            busy.difference_update(_dirs)
            return
        dirs = _dirs
        albums = frozenset(d for d in dirs if d in music)
        cache = self._music_art_cache()
        gen = getattr(self, "_load_gen", 0)
        token = getattr(self, "_local_list_token", 0)
        state: dict = {}

        def job():
            import urllib.parse

            from ..core._lazy_requests import requests
            out, came, changed = {}, {}, False
            asked = failed = looked = 0
            for d in dirs:
                if asked >= self._ART_BATCH or looked >= self._ART_LOOK:
                    break
                looked += 1
                artist, album = self._album_id(d, d in albums)
                if not (artist or album):
                    came[d] = ""
                    continue
                ck = f"{artist}|{album}".lower()
                if ck in cache:
                    url = cache[ck]
                else:
                    asked += 1
                    q = urllib.parse.urlencode(
                        {"term": f"{artist} {album}".strip(),
                         "entity": "album", "limit": 1})
                    try:
                        # requests, not urllib: its certificates travel with
                        # the app (a bundled Python on macOS has none).
                        res = requests.get("https://itunes.apple.com/search?" + q,
                                           timeout=8).json()
                        hit = (res.get("results") or [None])[0] or {}
                        url = (hit.get("artworkUrl100") or "").replace(
                            "100x100bb", "600x600bb")
                    except Exception as e:
                        log.debug("album art lookup failed (%s): %s", ck, e)
                        failed += 1
                        continue          # not cached: asked again later
                    cache[ck] = url
                    changed = True
                came[d] = url
                if url:
                    out[d] = url
            if changed:
                self.settings.setValue("music_art_v1", json.dumps(cache))
            state["next"] = looked
            # Every lookup failed (no network, the service down): no next
            # round, or a dead connection is asked about the whole shelf.
            state["stuck"] = asked > 0 and failed == asked
            log.info("album art: %d resolved online (%d folders, %d asked)",
                     len(out), looked, asked)
            return out, came

        def done(result):
            out, came = result or ({}, {})
            memo.update(came)
            at = state.get("next", len(dirs))
            busy.difference_update(dirs[:at])
            rest = dirs[at:]
            if gen != getattr(self, "_load_gen", 0):
                busy.difference_update(rest)
                return
            hit = False
            # By folder, so the rows on screen now get it - whichever list
            # asked.
            for r in self.all_items if out else ():
                path = r.get("_path") or ""
                if r.get("_kind") == "local":
                    if not path.lower().endswith(self.AUDIO_EXTS):
                        continue      # a video beside the tracks: its own
                    path = os.path.dirname(path)
                url = out.get(path)
                icon = r.get("stream_icon") or ""
                if url and (not icon or "/folder-" in icon):
                    r["stream_icon"] = url
                    hit = True
            if hit:
                self.list_model.refresh_all()
            if rest and not state.get("stuck") \
                    and token == getattr(self, "_local_list_token", 0) \
                    and _round + 1 < self._ART_ROUNDS:
                self._local_fetch_album_art(rows, _round + 1, rest)
            else:
                busy.difference_update(rest)

        run_async(getattr(self, "pool", None), job, done,
                  lambda _e: busy.difference_update(dirs))

    def _local_art_memo(self) -> dict[str, str]:
        """Each folder's album art as the online lookup came to it ("" for
        none), for the session: forgotten with the poster cache."""
        memo = getattr(self, "_local_art_found", None)
        if memo is None:
            memo = self._local_art_found = {}
        return memo
