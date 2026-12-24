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
"""
from __future__ import annotations

import os
import re
import time
from typing import Any

from . import local_art
from .local_watch import CAP as WATCH_CAP

VIDEO_EXTS = (".mkv", ".mp4", ".m4v", ".avi", ".mov", ".webm", ".ts",
              ".m2ts", ".mts", ".mpg", ".mpeg", ".wmv", ".flv", ".ogv",
              ".3gp", ".vob")
# Music plays through the very same mpv path - the picture just stays
# dark. Kept apart from VIDEO_EXTS: frame-grab thumbnails make no sense
# for audio.
# A file that is music but not on this list is treated as video all the
# way through: no visualiser, no tags in the panel, and - the reason
# this list grew - no place in the play queue, so it played once and
# went quiet. Everything here is something mpv decodes as audio.
AUDIO_EXTS = (".mp3", ".flac", ".m4a", ".aac", ".ogg", ".oga", ".opus",
              ".wav", ".wma", ".aiff", ".aif", ".alac", ".ape", ".wv",
              ".dsf", ".dff", ".mpc", ".mka", ".m4b", ".mp2", ".ac3",
              ".dts", ".amr", ".spx", ".tta")
MEDIA_EXTS = VIDEO_EXTS + AUDIO_EXTS
# NAS housekeeping dirs that hold thumbnails/recycled files by the
# thousand - walking them over SMB is pure cost.
SCAN_JUNK = frozenset({"@eadir", "#recycle", "$recycle.bin", "lost+found",
                       "system volume information", "@__thumb", ".appledouble"})
#: A walk stops after so many folders or files (``cut``).
DIRS_MAX = 50_000
FILES_MAX = 20_000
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
_YEAR = re.compile(r"\b(19\d{2}|20\d{2})\b")


def clean_title(stem: str) -> tuple[str, str]:
    """("Movie Name", "2019") out of a release-style file name. The year is
    kept apart so a TMDB search can use it and the list can show it."""
    tag = _RELEASE.search(stem)
    cut = tag.start() if tag else len(stem)
    m = _year_in(stem, cut)
    if m is not None:
        t = tidied(stem[:min(m.start(), cut)], years=False)
        return (t or stem, m.group(1))
    return (tidied(stem[:cut], years=False) or stem, "")


def _year_in(stem: str, cut: int) -> re.Match[str] | None:
    """The film's year in *stem*, whose release tags begin at *cut*: one in
    brackets, else the last number like a year - "Blade Runner 2049 (2017)",
    "1917.2019.1080p". One the title begins with is the title's own
    ("2001 A Space Odyssey", "1917"), unless it is set apart ("1999 - Fight
    Club"); one still to come is no film's yet."""
    latest = time.localtime().tm_year + 1
    found = [m for m in _YEAR.finditer(stem) if int(m.group(1)) <= latest]
    for m in found:
        if stem[:m.start()].strip(" ._-") and stem[m.start() - 1] in "([" \
                and stem[m.end():m.end() + 1] in (")", "]"):
            return m
    early = [m for m in found if m.start() < cut] or found
    if not early:
        return None
    last = early[-1]
    if stem[:last.start()].strip(" ._-") not in ("", "(", "["):
        return last
    return last if re.match(r"[)\]]|\s+[-–]\s", stem[last.end():]) else None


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


# S01E02 / 1x02 style episode tags.
EP = re.compile(r"(?i)\b[sS](\d{1,2})[eE](\d{1,3})\b|\b(\d{1,2})x(\d{2,3})\b")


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
            "dirlist": []}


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
            return True, True          # done, and cut short
        try:
            dirpath, dirnames, names = next(walker)
        except StopIteration:
            state["dircover_map"] = dict(state.get("dircover", {}))
            state["covers"] = {
                name: cov for name in state["collections"]
                for d, cov in state.get("dircover", {}).items()
                if d.startswith(os.path.join(state["root"], name))}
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
        # Music is shelved by ALBUM - the folder that directly holds the
        # tracks - not as thousands of loose files.
        d = os.path.dirname(p)
        a = state.setdefault("albums", {}).setdefault(d, {"n": 0, "root": False})
        a["n"] += 1
        a["root"] = (os.path.normpath(d) == state["root"])
        return
    stem = os.path.splitext(os.path.basename(p))[0]
    se = episode_info(stem)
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
    row = video_row(p, stem)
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
