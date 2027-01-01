"""What the person has downloaded (core/downloads.py), as one more folder of
the home server's library, no Qt: films and series under the title, plot,
season and poster the app kept beside each file, where a shared folder is
sorted by its files' names. Off until turned on (``K_ON``), and "Also for
kids" (``K_KIDS``) off too - this computer's alone, as the library's other
settings. Listed, opened and played as any file of the library
(services/server_library.py); a device never starts a download.

A title in a category for adults, or in one the parental lock holds, is
never shared: a device has no PIN to give. The downloads are read again as
their folder or the locks change (``signature``)."""
from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

from ..core import downloads as dl
from ..core.num import number
from . import server_library as sl

K_ON = "nerd_server_library_downloads"
K_KIDS = "nerd_server_library_downloads_kids"
KIND = "downloads"


def _true(settings: Any, key: str) -> bool:
    try:
        return str(settings.value(key, "false") or "").lower() == "true"
    except Exception:  # noqa: BLE001 - settings that fail share nothing
        return False


def is_on(settings: Any) -> bool:
    return _true(settings, K_ON)


def shared(settings: Any) -> sl.Shared | None:
    """The downloads' folder as shared, None while it is not."""
    path = sl.clean_path(dl.folder_of(settings)) if is_on(settings) else None
    return sl.Shared(path, _true(settings, K_KIDS), KIND) if path else None


def locked(settings: Any, source: str) -> dict[str, frozenset[str]]:
    """The locked categories of *source*, per kind."""
    from ..core.stores import CategoryOverrides
    locks = CategoryOverrides(settings, f"category_overrides_{source}")
    return {m: ids for m in ("vod", "series") if (ids := locks.locked_ids(m))}


def signature(path: str, locks: list[Any]) -> tuple[Any, ...]:
    """What changes as a download comes or goes, or a category is locked."""
    times = []
    for d in (path, *(os.path.join(path, x) for x in (dl.MOVIES_DIR, dl.SERIES_DIR))):
        try:
            times.append(os.stat(d).st_mtime_ns)
            if d.endswith(dl.SERIES_DIR):
                with os.scandir(d) as entries:
                    times += sorted(e.stat(follow_symlinks=False).st_mtime_ns for e in entries)
        except OSError:
            times.append(0)
    return (path, *times, *locks)


def _kept_back(item: dl.Item, locks: Callable[[str], dict[str, Any]], shut: dict[str, Any]) -> bool:
    """Whether *item* is in a category for adults or a locked one - one that
    does not say its category too, while a category of its kind is locked."""
    from ..core.profiles import adult_category
    from ..core.stores import lock_hides
    info = item.info
    if adult_category(info.get("category_name"), info.get("series_category_name")):
        return True
    if dl.server_of(item.source):
        return False                        # another home server's file: no category
    if item.source not in shut:
        shut[item.source] = locks(item.source)
    if item.kind == "movie":
        row: dict[str, Any] = {"_kind": "movie", "category_id": info.get("category_id"),
                               "stream_id": item.stream_id}
    else:
        row = {"_kind": "episode", "_series_ctx": {
            "category_id": info.get("series_category_id") or info.get("category_id"),
            "series_id": item.series_id}}
    return lock_hides(row, shut[item.source], {}) is not False


def found(folder: sl.Folder, locks: Callable[[str], dict[str, Any]], ids: sl.LibIds) -> tuple[
        list[sl.Item], list[sl.Series], list[sl.Item], set[str]]:
    """The films and series downloaded, as the library lists them, no other
    videos, and the sources they are from. *locks*: a source's ``locked``."""
    from ..core import nfo
    films: list[sl.Item] = []
    shows: dict[str, sl.Series] = {}
    shut: dict[str, Any] = {}
    sources: set[str] = set()
    for it in dl.scan_folder(folder.path):
        sources.add(it.source)
        if os.path.splitext(it.path)[1].lower() not in sl.library.VIDEO_EXTS \
                or _kept_back(it, locks, shut):
            continue
        info = it.info
        rel = os.path.relpath(it.path, folder.path).replace(os.sep, "/")
        iid = ids.of("l_", folder.fid + "\0" + rel)
        plot = nfo.clean_plot(str(info.get("plot") or ""))[:sl.PLOT_MAX]
        added = int(it.added)
        if it.kind == "movie":
            films.append(sl.Item(iid, it.path, folder.fid, sl.FILM, sl._words(it.title),
                                 sl._year(str(info.get("year") or "")[:4]), picture=it.poster,
                                 size=it.size, added=added, plot=plot))
            continue
        name = sl._words(str(info.get("series_title") or "")) or sl._words(it.title)
        sid = ids.of("s_", "\0".join((folder.fid, it.source, it.series_id or name)))
        show = shows.get(sid)
        if show is None:
            show = shows[sid] = sl.Series(
                sid, folder.fid, name, picture=it.series_poster or it.poster,
                plot=nfo.clean_plot(str(info.get("series_plot") or ""))[:sl.PLOT_MAX],
                year=sl._year(str(info.get("series_year") or "")[:4]))
        season = int(number(info.get("season"), 0, lo=0, hi=9999) or 0)
        episode = int(number(info.get("episode"), 0, lo=0, hi=99999) or 0)
        title = sl._words(str(info.get("episode_title") or "")) or f"S{season} E{episode}"
        show.episodes.append(sl.Item(iid, it.path, folder.fid, sl.EPISODE, title, sid=sid,
                                     season=season, episode=episode, picture=it.poster,
                                     size=it.size, added=added, plot=plot))
    for show in shows.values():
        show.episodes.sort(key=lambda e: (e.season, e.episode, e.path))
    films.sort(key=lambda f: f.title.casefold())
    return films, sorted(shows.values(), key=lambda s: s.title.casefold()), [], sources
