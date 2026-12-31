"""TV mode's Library, no Qt (ui/tv_library.py draws it, ui/mw_tv_library.py
feeds it): which libraries and categories there are, and this computer's
films, series and other videos out of Local files' library.

Two libraries that never mix, as in the window's places: this computer's
(``HERE``) and the paired home server's (``SERVER``). This computer's has
films, series, other videos, music, recordings, downloads and radio; the
server's what it shares of them - films, series, other videos, music and
its recordings. A kids profile has this computer's downloads alone (Local
files, recordings and radio are never a kids profile's, the server's
library neither).

Local files' library is read as the window's Local files keeps it - its
copy per folder (ui/mw_local_library.py's ``_library_cache``) - and a folder
with no copy yet is walked here the same way (core/library.py), kept for
the session alone: nothing is written. What is read is read as from
outside: a copy can be old or changed by hand.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Callable

from .local_listing import natural

HERE = "here"
SERVER = "server"

FILMS = "films"
SERIES = "series"
VIDEOS = "videos"
MUSIC = "music"
RECORDINGS = "recordings"
DOWNLOADS = "downloads"
RADIO = "radio"

#: Every category in its order, and the words each goes by.
ORDER = (FILMS, SERIES, VIDEOS, MUSIC, RECORDINGS, DOWNLOADS, RADIO)
WORDS = {FILMS: "nav_movies", SERIES: "nav_series", VIDEOS: "hs_lib_videos",
         MUSIC: "nav_music", RECORDINGS: "nav_recordings", DOWNLOADS: "nav_downloads",
         RADIO: "nav_radio"}
#: What the server can share.
ON_SERVER = (FILMS, SERIES, VIDEOS, MUSIC, RECORDINGS)
#: What a kids profile has.
FOR_KIDS = (DOWNLOADS,)

#: The most rows a category lists.
ROWS_MAX = 5000


def categories(where: str, kids: bool = False, shared: Any = None) -> list[str]:
    """The categories of library *where* in their order: a kids profile's
    alone, the server's those it shares (*shared*, a collection of them;
    None - not known yet - every one it can)."""
    if where == SERVER:
        if kids:
            return []
        have = set(ON_SERVER if shared is None else shared)
        return [c for c in ON_SERVER if c in have]
    if kids:
        return list(FOR_KIDS)
    return list(ORDER)


@dataclass
class Videos:
    """This computer's films, series and other videos."""
    films: list[dict] = field(default_factory=list)
    series: dict[str, list[tuple[int, int, str, str]]] = field(default_factory=dict)
    videos: list[dict] = field(default_factory=list)
    show_art: dict[str, str] = field(default_factory=dict)
    file_art: dict[str, str] = field(default_factory=dict)

    def empty(self) -> bool:
        return not (self.films or self.series or self.videos)


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _number(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return max(0, min(value, 10_000))
    return 0


def _under(path: str, root: str) -> bool:
    """Whether *path* lies in *root* (a copy that names a file elsewhere is
    left out)."""
    if not path or not root or not os.path.isabs(path):
        return False
    root = os.path.normpath(root)
    path = os.path.normpath(path)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _library() -> Any:
    """core/library.py, imported as it is first needed: never at the start."""
    from . import library
    return library


def _film(row: Any, root: str) -> dict | None:
    if not isinstance(row, dict):
        return None
    path = _text(row.get("_path"))
    if not _under(path, root):
        return None
    stem = os.path.splitext(os.path.basename(path))[0]
    out = _library().video_row(path, stem)
    icon = _text(row.get("stream_icon"))
    if icon and _under(icon, root):
        out["stream_icon"] = icon
    for key in ("_tmdb", "_imdb", "_tmdb_kind"):
        if key in row:
            out[key] = row[key]
    return out


def from_entry(entry: Any, root: str) -> Videos:
    """Local files' copy of folder *root* as films, series and other videos
    - every field checked, a file outside the folder left out."""
    out = Videos()
    if not isinstance(entry, dict):
        return out
    for row in entry.get("movies") or []:
        film = _film(row, root)
        if film is None:
            continue
        if isinstance(row, dict) and row.get("_home"):
            out.videos.append(film)
        else:
            out.films.append(film)
    series = entry.get("series")
    for name, eps in (series.items() if isinstance(series, dict) else ()):
        if not isinstance(name, str) or not name or not isinstance(eps, list):
            continue
        kept = []
        for ep in eps:
            if isinstance(ep, (list, tuple)) and len(ep) >= 3 and _under(_text(ep[2]), root):
                stem = _text(ep[3]) if len(ep) > 3 else ""
                kept.append((_number(ep[0]), _number(ep[1]), ep[2],
                             stem or os.path.splitext(os.path.basename(ep[2]))[0]))
        if kept:
            out.series[name] = kept
    # A show's extras among the other videos: TV mode's page of a show holds
    # its episodes alone.
    grouped = [g for g in (entry.get("collections"), entry.get("extras")) if isinstance(g, dict)]
    for files in (f for g in grouped for f in g.values()):
        for p in files if isinstance(files, list) else ():
            if _under(_text(p), root):
                out.videos.append(_library().video_row(p, os.path.splitext(os.path.basename(p))[0]))
    art = entry.get("art")
    art = art if isinstance(art, dict) else {}
    for key, into in (("shows", out.show_art), ("files", out.file_art)):
        got = art.get(key)
        for k, v in (got.items() if isinstance(got, dict) else ()):
            if isinstance(k, str) and isinstance(v, str) and _under(v, root):
                into[k] = v
    return out


def walk(root: str, stop: Callable[[], bool] = lambda: False) -> dict[str, Any]:
    """Folder *root* walked as Local files walks it (core/library.py), to its
    end or its limits - a copy of the shape Local files keeps. *stop* asked
    between slices: a walk no longer wanted ends."""
    library = _library()
    state = library.new_walk(root)
    while not stop():
        finished, _cut = library.walk_slice(state, seconds=1.0)
        if finished:
            break
    return {"movies": state.get("movies") or [], "series": state.get("series") or {},
            "collections": state.get("collections") or {}, "extras": state.get("extras") or {},
            "art": {"files": state.get("fileart") or {}, "shows": state.get("showart") or {}}}


def merged(parts: list[Videos]) -> Videos:
    """Several folders' videos as one: a series in two folders one series,
    a file once, each list by name."""
    out = Videos()
    seen: set[str] = set()
    for part in parts:
        for kind in ("films", "videos"):
            into = getattr(out, kind)
            for row in getattr(part, kind):
                path = row.get("_path") or ""
                if path in seen:
                    continue
                seen.add(path)
                into.append(row)
        for name, eps in part.series.items():
            have = out.series.setdefault(name, [])
            known = {e[2] for e in have}
            have.extend(e for e in eps if e[2] not in known)
        out.show_art.update(part.show_art)
        out.file_art.update(part.file_art)
    out.films.sort(key=lambda r: natural(str(r.get("name") or "")))
    out.videos.sort(key=lambda r: natural(str(r.get("name") or "")))
    out.films = out.films[:ROWS_MAX]
    out.videos = out.videos[:ROWS_MAX]
    return out


def series_rows(videos: Videos) -> list[dict]:
    """The series as rows, by name: how many seasons and episodes each."""
    rows = []
    for name in sorted(videos.series, key=natural)[:ROWS_MAX]:
        eps = videos.series[name]
        seasons = len({e[0] for e in eps})
        rows.append({"name": name, "_series_title": name, "_kind": "localseries",
                     "_key": f"localseries::{name}", "_seasons": seasons, "_episodes": len(eps),
                     "stream_icon": videos.show_art.get(name, "")})
    return rows


def episode_rows(videos: Videos, name: str) -> list[dict]:
    """A series' episodes in their order, each a file's row named as Local
    files names it ("Show · S1 E2 · Title")."""
    eps = sorted(videos.series.get(name) or [], key=lambda e: (e[0], e[1], e[2]))
    rows = []
    for season, number, path, stem in eps:
        row = _library().video_row(path, stem)
        row["_season"], row["_episode"] = season, number
        pic = videos.file_art.get(path, "")
        if pic:
            row["stream_icon"] = pic
        rows.append(row)
    return rows
