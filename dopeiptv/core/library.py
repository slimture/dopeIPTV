"""A person's own video and music files sorted into a library, no Qt: what
Local files' library view shows (ui/mw_local_library.py) and what the home
server shares of its folders (services/server_library.py) - one walk, one
way of sorting.

* **The names** (``clean_title``, ``episode_info``, ``episode_title``,
  ``episode_words``, ``video_names``): a release-style file name read as a
  film's title and year, an episode's show, season, number and title.
* **The walk** (``new_walk``, ``walk_slice``): a folder and every folder
  under it, a slice at a time - a share's thousands of folders fill the
  view as they come -, hidden folders and a NAS's housekeeping
  (``SCAN_JUNK``) left out, at most ``DIRS_MAX`` folders and ``FILES_MAX``
  files; the pictures and NFO files beside the videos taken from the names
  the walk reads anyway (core/local_art.py, #67).
* **The sorting** (``classify``): music shelved by album - the folder that
  holds the tracks -, a file with an episode tag in its show's series, one
  with a year or a release tag a film, the rest a collection under its top
  folder, or a film of the folder itself.
* **A show's folder** (``_show_of``: core/local_art's ``Names.is_show``, or a
  folder named as the show its episodes are of): what else lies in it is the
  show's. A video with no episode tag is one of its extras (``extras``, by
  the show's name; a collection where no episode was found), and its music -
  the theme tune - makes no album (#92, #93).
"""
from __future__ import annotations

import os
import re
import time
from typing import Any

from . import local_art
from .local_watch import CAP as WATCH_CAP
from .names import film_year

VIDEO_EXTS = (".mkv", ".mp4", ".m4v", ".avi", ".mov", ".webm", ".ts",
              ".m2ts", ".mts", ".mpg", ".mpeg", ".wmv", ".flv", ".ogv",
              ".3gp", ".vob")
# Music plays through the very same player path - the picture just stays
# dark. Kept apart from VIDEO_EXTS: frame-grab thumbnails make no sense
# for audio.
# A file that is music but not on this list is treated as video all the
# way through: no visualiser, no tags in the panel, and - the reason
# this list grew - no place in the play queue, so it played once and
# went quiet. Everything here is something the app's own player plays:
# Monkey's Audio, WavPack, TTA, Musepack, DSD, Speex, AMR and bare DTS it
# does not, so they are not listed at all.
AUDIO_EXTS = (".mp3", ".flac", ".m4a", ".aac", ".ogg", ".oga", ".opus",
              ".wav", ".wma", ".aiff", ".aif", ".alac", ".mka", ".m4b",
              ".mp2", ".ac3")
MEDIA_EXTS = VIDEO_EXTS + AUDIO_EXTS
# NAS housekeeping dirs that hold thumbnails/recycled files by the
# thousand - walking them over SMB is pure cost.
SCAN_JUNK = frozenset({"@eadir", "#recycle", "$recycle.bin", "lost+found",
                       "system volume information", "@__thumb", ".appledouble"})
#: A walk stops after so many folders or files (``cut``).
DIRS_MAX = 50_000
FILES_MAX = 60_000
#: A slice of the walk, in seconds.
SLICE_S = 4.0

# Everything after (and including) a year/quality/codec tag is release
# annotation, not title: "Movie.Name.2019.1080p.BluRay.x265-GRP" -> the
# title is what comes before the first tag.
_TAGS = (
    r"2160p|1080p|720p|480p|4k|uhd|bluray|blu-ray"
    r"|bdrip|brrip|webrip|web-dl|webdl|hdtv|dvdrip|hdr(10)?|dv|x26[45]"
    r"|h\.?26[45]|hevc|avc|aac|ac3|eac3|dts|remux|proper|repack|extended"
    r"|unrated|swesub|multi(sub)?|nordic")
TAG = re.compile(rf"(?i)\b(19\d{{2}}|20\d{{2}}|{_TAGS})\b.*$")
#: The same without the years, which may be the title's own.
_RELEASE = re.compile(rf"(?i)\b({_TAGS})\b.*$")


def clean_title(stem: str) -> tuple[str, str]:
    """("Movie Name", "2019") out of a release-style file name. The year is
    kept apart so a TMDB search can use it and the list can show it."""
    tag = _RELEASE.search(stem)
    cut = tag.start() if tag else len(stem)
    m = film_year(stem, cut)
    if m is not None:
        t = tidied(stem[:min(m.start(), cut)], years=False)
        return (t or stem, m.group(1))
    return (tidied(stem[:cut], years=False) or stem, "")


def tidied(text: str, years: bool = True) -> str:
    """*text* without its release annotation - a year too, where *years* -,
    dots and underscores, or "" when nothing is left of it."""
    t = (TAG if years else _RELEASE).sub("", text)
    t = re.sub(r"[._]+", " ", t)
    t = re.sub(r"\s{2,}", " ", t).strip(" -–")
    # The tag often sits inside brackets - "12 Years a Slave (2013)" cuts
    # to "12 Years a Slave (" - and TMDB does not match a dangling one.
    # Only the tail is trimmed: "(500) Days of Summer" keeps its own.
    return t.rstrip(" -–._([{")


# S01E02 / S01.E02 / 1x02 style episode tags; a file of several episodes
# ("S01E01E02", "S01E01-E02") by its first.
EP = re.compile(r"(?i)\bs(\d{1,2})[ ._-]?e(\d{1,3})(?:-?e\d{1,3}){0,9}\b"
                r"|\b(\d{1,2})x(\d{2,3})\b")


def episode_info(stem: str) -> tuple[int, int, int, int] | None:
    """(season, episode, start, end) of the episode tag in *stem*, or None
    for something that doesn't look like an episode."""
    m = EP.search(stem)
    if not m:
        return None
    if m.group(1) is not None:
        return int(m.group(1)), int(m.group(2)), m.start(), m.end()
    return int(m.group(3)), int(m.group(4)), m.start(), m.end()


#: A season's own folder - "Season 1", "S01", "Specials" - not the show's.
SEASON_DIR = re.compile(r"(?i)^(season\s*\d+|s\d{1,2}|specials?|extras)$")


def episode_title(stem: str) -> str:
    """An episode's own title in its file name - what follows its tag
    ("30.Rock.S01E02.The.Aftermath" -> "The Aftermath"); "" for none."""
    se = episode_info(stem)
    return tidied(stem[se[3]:]) if se else ""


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
    show = tidied(stem[:start])
    if not show and path:
        folder = os.path.dirname(path)
        if SEASON_DIR.match(os.path.basename(folder)):
            folder = os.path.dirname(folder)
        show = clean_title(os.path.basename(folder))[0] if folder else ""
    title = tidied(stem[end:])
    words = " · ".join(p for p in (show, f"S{season} E{number}", title) if p)
    return words, show


def video_names(stem: str, p: str) -> dict[str, Any]:
    """What a video file's row is called and looked up by: a film its
    cleaned title and year; an episode "30 Rock · S1 E1 · Pilot" with its
    show kept apart (`_episode_of`) - never looked up on TMDB or scrobbled
    as a film under the show's name (the library's episodes are not either)."""
    ep = episode_words(stem, p)
    if ep is not None:
        words, show = ep
        return {"name": words, "_clean_title": "", "_year": "",
                "_episode_of": show, "_no_scrobble": True}
    title, year = clean_title(stem)
    return {"name": f"{title} ({year})" if year else title,
            "_clean_title": title, "_year": year}


def video_row(p: str, stem: str, size: int = 0, mtime: int = 0) -> dict[str, Any]:
    """A video file's row as the lists hold it."""
    return {"_kind": "local", **video_names(stem, p),
            "_cast_url": p, "_path": p, "_key": p, "_size": size,
            "added": str(mtime), "stream_icon": "", "_filename": stem}


# -- the walk -----------------------------------------------------------------------------------

def new_walk(root: str) -> dict[str, Any]:
    """The state of a walk of *root*, before its first slice."""
    return {"walker": os.walk(root), "series": {}, "collections": {},
            "movies": [], "albums": {}, "dirs": 0, "files": 0,
            "root": os.path.normpath(root), "t0": time.monotonic(),
            "dirlist": [], "showdirs": {}, "shownames": {}, "extras": {},
            "extras_wait": {}, "albums_wait": {}}


def top_folder(path: str, base: str) -> str | None:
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


def _covers(state: dict[str, Any]) -> dict[str, str]:
    """Each collection's picture: its own folder's before one from a folder
    inside it. By the folder's first part, not by how the path begins: on
    Windows the walk writes "T:/Show" where the root says "T:\\" (#93), and
    "Show" is not "Show 2"."""
    out: dict[str, str] = {}
    dirs = state.get("dircover") or {}
    for d in sorted(dirs, key=lambda d: (len(os.path.normpath(d).split(os.sep)), d)):
        top = top_folder(d, state["root"])
        if top and top in state["collections"]:
            out.setdefault(top, dirs[d])
    return out


def _settle(state: dict[str, Any]) -> None:
    """The walk's end: a show folder's other videos with no episode found to
    say which show are a collection, as any folder's; then the covers."""
    for waiting in state["extras_wait"].values():
        for p in waiting:
            top = top_folder(p, state["root"]) or ""
            state["collections"].setdefault(top, []).append(p)
    state["extras_wait"] = {}
    for tracks in state["albums_wait"].values():
        for d in tracks:
            _shelve(state, d)          # a podcast's "Season 1": no video there
    state["albums_wait"] = {}
    state["dircover_map"] = dict(state.get("dircover", {}))
    state["covers"] = _covers(state)


def _shelve(state: dict[str, Any], d: str) -> None:
    """A track more on folder *d*'s album."""
    a = state.setdefault("albums", {}).setdefault(d, {"n": 0, "root": False})
    a["n"] += 1
    a["root"] = (os.path.normpath(d) == state["root"])


def _letters(name: str) -> str:
    return "".join(c for c in name.casefold() if c.isalnum())


def _show_of(state: dict[str, Any], dirpath: str, dirnames: list[str],
             here_names: list[str], here: local_art.Names,
             video_exts: tuple[str, ...]) -> str:
    """The show's folder *dirpath* is, or is inside; "" for none. The walked
    root is none: a person's whole library may lie loose in it."""
    if os.path.normpath(dirpath) == state["root"]:
        return ""
    above = state["showdirs"].get(os.path.dirname(dirpath), "")
    if above:
        return above
    if here.is_show() or local_art.Names(dirnames).is_show():
        return dirpath
    # Its episodes loose in it ("30 Rock/30.Rock.S01E01.mkv"): the show's
    # when it is named so, and every episode in it is of that one show.
    own = _letters(clean_title(os.path.basename(dirpath))[0])
    shows = set()
    for n in here_names:
        if n.lower().endswith(video_exts) and not n.startswith("."):
            stem = os.path.splitext(n)[0]
            se = episode_info(stem)
            if se:
                shows.add(_letters(clean_title(stem[:se[2]])[0]) or own)
    return dirpath if own and shows == {own} else ""


def walk_slice(state: dict[str, Any], seconds: float = SLICE_S,
               junk: frozenset[str] | set[str] = SCAN_JUNK,
               media_exts: tuple[str, ...] = MEDIA_EXTS,
               video_exts: tuple[str, ...] = VIDEO_EXTS,
               audio_exts: tuple[str, ...] = AUDIO_EXTS,
               clock: Any = time.monotonic,
               server_limits: tuple[int, int] | None = None) -> tuple[bool, bool]:
    """One slice of the walk: (finished, cut short). Finished, the shows'
    and collections' covers are worked out (``dircover_map``, ``covers``)."""
    t0 = clock()
    walker = state["walker"]
    while clock() - t0 < seconds:
        if state["dirs"] >= DIRS_MAX or (server_limits is None and state["files"] >= FILES_MAX):
            _settle(state)
            return True, True          # done, and cut short
        try:
            dirpath, dirnames, names = next(walker)
        except StopIteration:
            _settle(state)
            return True, False
        state["dirs"] += 1
        state["at"] = dirpath
        if len(state["dirlist"]) <= WATCH_CAP:
            state["dirlist"].append(dirpath)    # what is watched after
        dirnames[:] = [d for d in dirnames
                       if not d.startswith(".") and d.lower() not in junk]
        # The pictures already here (core/local_art.py), from the names the
        # walk has read anyway: nothing more asked of the disk for them (#67).
        here = local_art.Names(names)
        pic = here.folder()
        if pic:
            state.setdefault("dircover", {})[dirpath] = os.path.join(dirpath, pic)
        show_nfo = here.show_nfo()
        if show_nfo:
            state.setdefault("dirnfo", {})[dirpath] = os.path.join(dirpath, show_nfo)
        show = _show_of(state, dirpath, dirnames, names, here, video_exts)
        if show:
            state["showdirs"][dirpath] = show
        for n in sorted(names, key=str.lower):
            if n.startswith(".") or not n.lower().endswith(media_exts):
                continue
            if server_limits is not None:
                # Check each entry, including a single large directory.
                # Continue looking for the other kind once one is full.
                videos, songs = server_limits
                audio = len(state.get("audio_paths", ()))
                if n.lower().endswith(audio_exts):
                    if audio >= songs:
                        state["music_limited"] = True
                        continue
                elif state["files"] - audio >= videos:
                    state["video_limited"] = True
                    continue
            state["files"] += 1
            classify(state, os.path.join(dirpath, n), here,
                     video_exts=video_exts, audio_exts=audio_exts)
    return False, False                # slice over, more to walk


#: Jellyfin's folder of a show's theme tunes.
THEME_DIRS = frozenset({"theme-music", "theme music"})


def theme_tune(p: str, here: local_art.Names | None = None,
               video_exts: tuple[str, ...] = VIDEO_EXTS) -> bool:
    """Is the music file *p* what a media manager put beside a film: in a
    folder of theme tunes, or `theme.mp3` beside a video or its NFO."""
    d, name = os.path.split(p)
    if os.path.basename(d).lower() in THEME_DIRS:
        return True
    return (os.path.splitext(name)[0].lower() == "theme" and here is not None
            and (here.is_video_folder() or here.has_video(video_exts)))


def classify(state: dict[str, Any], p: str, here: local_art.Names | None = None,
             video_exts: tuple[str, ...] = VIDEO_EXTS,
             audio_exts: tuple[str, ...] = AUDIO_EXTS) -> None:
    """*p* sorted into an album, a series, a film or a collection; *here*,
    its folder's names, gives a video the picture beside it - a film's row
    carries it, an episode's or a collection's is kept by its path
    (``fileart``), a series takes its show folder's (#67)."""
    if p.lower().endswith(audio_exts):
        if "audio_paths" in state:
            state["audio_paths"].append(p)
        d = os.path.dirname(p)
        if theme_tune(p, here, video_exts):
            return                     # a show's or a film's own: no album
        show = state.get("showdirs", {}).get(d)
        if show:
            # A show's soundtrack is no shelf of music: known for one once
            # an episode is found there.
            if show not in state["shownames"]:
                state["albums_wait"].setdefault(show, []).append(d)
            return
        # Music is shelved by ALBUM - the folder that directly holds the
        # tracks - not as thousands of loose files.
        _shelve(state, d)
        return
    stem = os.path.splitext(os.path.basename(p))[0]
    se = episode_info(stem)
    show_dir = state.get("showdirs", {}).get(os.path.dirname(p), "")
    pic = nfo_at = ""
    if here is not None:
        name = here.for_video(os.path.basename(p), bool(se), video_exts)
        pic = os.path.join(os.path.dirname(p), name) if name else ""
        # Its NFO too, from the same names (ui/mw_local_nfo.py).
        name = here.nfo_for(os.path.basename(p), bool(se), video_exts)
        nfo_at = os.path.join(os.path.dirname(p), name) if name else ""
    if se:
        sname = clean_title(stem[:se[2]])[0].strip(" -–")
        if not sname:
            sname = os.path.basename(os.path.dirname(p))
        state["series"].setdefault(sname, []).append([se[0], se[1], p, stem])
        if show_dir and show_dir not in state["shownames"]:
            # What lay in the show's folder waited for its name.
            state["shownames"][show_dir] = sname
            state["albums_wait"].pop(show_dir, None)
            waiting = state["extras_wait"].pop(show_dir, None)
            if waiting:
                state["extras"].setdefault(sname, []).extend(waiting)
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
    row = video_row(p, stem)
    if show_dir and (not row.get("_year") or _letters(row["_clean_title"]) == _letters(
            clean_title(os.path.basename(show_dir))[0])):
        # A film of its own in a show's folder stays a film.
        sname = state["shownames"].get(show_dir)
        if sname:
            state["extras"].setdefault(sname, []).append(p)
        else:
            state["extras_wait"].setdefault(show_dir, []).append(p)
        if pic:
            state.setdefault("fileart", {})[p] = pic
        if nfo_at:
            state.setdefault("filenfo", {})[p] = nfo_at
        return
    rel = os.path.relpath(os.path.normpath(p), state["root"])
    parts = rel.split(os.sep)
    if pic:
        row["stream_icon"] = pic
    if nfo_at:
        row["_nfo"] = nfo_at
    anchored = bool(row.get("_year")) or bool(TAG.search(stem))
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
