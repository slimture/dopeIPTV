"""A source's films and series as .strm files for Jellyfin, Emby and Kodi.

Each file holds one address: server mode's own for the title on this
computer (services/vod_serve.py), under the files' own key
(core/strm_served.py: never the playlist's token, kept in the manifest
for the next export) - never the provider's address with its login - so
the media server plays through dopeIPTV, and the account's connections are
counted as the app's own.

The folder picked gets, in the layout the media servers read::

    Movies/<Title (Year)>/<Title (Year)>.strm
    Shows/<Series (Year)>/Season 01/<Series (Year)> S01E05.strm

every name through core/recording.safe_filename. Only what the source's
lists show is written - never a title of a hidden or locked category, one
hidden by hand, or for adults unless server mode lets them out (server
mode's own rule, services/share.kept_out). Nothing is written outside the
folder: no link followed on the way down (each folder checked, every file
opened with O_NOFOLLOW), a name that would leave it refused. A file there
that the app did not write is left as it is (``skipped``).

What was written is kept in the folder's manifest (``MANIFEST``, per
source), so a second export brings it up to date: a file it wrote before
that is gone from the source's lists now is removed - and a folder it made
that is empty then - never anything else, nor one another source's export
there wrote too, nor a series whose episodes could not be read this time.

No Qt; the window runs ``Export.run`` on a worker of its own, cancelable.
"""
from __future__ import annotations

import json
import os
import re
import stat
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from .film_view import year_of
from .log import log
from .recording import safe_filename

#: The folder's own record of what was written in it.
MANIFEST = ".dopeiptv-strm.json"
MANIFEST_MAX = 16 << 20
MANIFEST_VERSION = 1
MOVIES, SHOWS = "Movies", "Shows"
#: A title's extension in its address: what a provider gives.
_EXT = re.compile(r"[A-Za-z0-9]{1,5}")
_ID = re.compile(r"[0-9A-Za-z_-]{1,40}")
#: A file's own words are read no further than this (is it the app's?).
_OWN_MAX = 4096
#: Between two series' episode lists asked of the provider: a calm pace.
SERIES_PAUSE_S = 0.1
_YEAR_END = re.compile(r"\s*[\[(]?\s*(?:19|20)\d{2}\s*[\])]?\s*$")


class Cancelled(Exception):
    """The person stopped the export."""


@dataclass
class Result:
    """What an export did."""
    written: int = 0
    unchanged: int = 0
    removed: int = 0
    skipped: int = 0
    failed_series: int = 0
    films: int = 0
    episodes: int = 0


@dataclass
class Plan:
    """The files to be there: relative path (parts) -> its address."""
    files: dict[tuple[str, ...], str] = field(default_factory=dict)
    #: Paths of the source's that stay as they were (a series not read).
    kept: set[tuple[str, ...]] = field(default_factory=set)

    def add(self, parts: tuple[str, ...], address: str) -> tuple[str, ...]:
        """*parts* for *address* - another title already there under that
        name: " (2)", " (3)" on its file and folder."""
        if parts not in self.files:
            self.files[parts] = address
            return parts
        stem, ext = os.path.splitext(parts[-1])
        for n in range(2, 100):
            alt = (*parts[:-2], f"{parts[-2]} ({n})", f"{stem} ({n}){ext}") \
                if parts[0] == MOVIES else (*parts[:-1], f"{stem} ({n}){ext}")
            if alt not in self.files:
                self.files[alt] = address
                return alt
        return parts


def _name(text: Any) -> str:
    return safe_filename(" ".join(str(text or "").split()))


def film_name(row: dict) -> str:
    """"Title (Year)" for a film row, safe for a file name."""
    title = " ".join(str(row.get("name") or row.get("title") or "").split())
    year = year_of(row)
    if year:
        title = _YEAR_END.sub("", title) or title
        title = f"{title} ({year})"
    return _name(title)


def series_name(row: dict) -> str:
    return film_name(row)


def ext_of(row: dict, default: str = "mp4") -> str:
    ext = str(row.get("container_extension") or "").strip().lower()
    return ext if _EXT.fullmatch(ext) else default


def _num(value: Any) -> int | None:
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return n if 0 <= n <= 9999 else None


def episodes_of(info: Any) -> list[tuple[int, int, dict]]:
    """(season, episode, row) of each episode a series_info answer lists -
    one without a number left out, a season without one season 1."""
    seasons = info.get("episodes") if isinstance(info, dict) else None
    out: list[tuple[int, int, dict]] = []
    items: Iterable[tuple[Any, Any]]
    if isinstance(seasons, dict):
        items = seasons.items()
    elif isinstance(seasons, list):
        items = ((None, s) for s in seasons)
    else:
        return out
    for key, eps in items:
        for ep in eps if isinstance(eps, list) else []:
            if not isinstance(ep, dict) or not _ID.fullmatch(str(ep.get("id") or "")):
                continue
            season = _num(ep.get("season"))
            if season is None:
                season = _num(key) if key is not None else None
            number = _num(ep.get("episode_num"))
            if number is None:
                continue
            out.append((season if season is not None else 1, number, ep))
    return out


def film_parts(row: dict) -> tuple[str, ...]:
    name = film_name(row)
    return (MOVIES, name, f"{name}.strm")


def episode_parts(series: dict, season: int, number: int) -> tuple[str, ...]:
    name = series_name(series)
    return (SHOWS, name, f"Season {season:02d}", f"{name} S{season:02d}E{number:02d}.strm")


# -- the folder ------------------------------------------------------------------------------

def _safe_part(part: str) -> bool:
    return bool(part) and part not in (".", "..") and not any(c in part for c in "/\\\x00") \
        and part == part.strip()


def _rel(parts: tuple[str, ...]) -> str:
    return "/".join(parts)


def _parts_of(rel: Any) -> tuple[str, ...] | None:
    if not isinstance(rel, str) or len(rel) > 1024:
        return None
    parts = tuple(rel.split("/"))
    if not parts or not all(_safe_part(p) for p in parts) or parts[0] not in (MOVIES, SHOWS):
        return None
    return parts


def _raw_manifest(root: str) -> dict:
    """The folder's manifest as JSON - read as from outside: bounded, no
    link followed; {} for none or one damaged."""
    from . import safe_json
    try:
        fd = os.open(os.path.join(root, MANIFEST), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_BINARY", 0))
    except OSError:
        return {}
    try:
        with os.fdopen(fd, "rb") as fh:
            if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                return {}
            raw = fh.read(MANIFEST_MAX + 1)
    except OSError:
        return {}
    if len(raw) > MANIFEST_MAX:
        return {}
    try:
        data = safe_json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def read_export(root: str) -> tuple[str, str] | None:
    """(export id, key) the folder's files carry (core/strm_served.py), or
    None for a folder no export wrote or a manifest that says another
    shape of it."""
    from . import strm_served
    ex = _raw_manifest(root).get("export")
    if not isinstance(ex, dict):
        return None
    eid, key = ex.get("id"), ex.get("key")
    if (isinstance(eid, str) and re.fullmatch(r"[0-9a-f]{16}", eid)
            and strm_served.valid_key(key)):
        return eid, str(key)
    return None


def read_manifest(root: str) -> dict[str, dict[str, set[tuple[str, ...]]]]:
    """The folder's manifest: per source id, the files and folders written
    ({"files": {parts}, "dirs": {parts}}) - read as from outside: bounded,
    no link followed, each path checked; {} for none or one damaged."""
    data = _raw_manifest(root)
    sources = data.get("sources")
    out: dict[str, dict[str, set[tuple[str, ...]]]] = {}
    for pid, entry in (sources.items() if isinstance(sources, dict) else ()):
        if not isinstance(entry, dict) or not isinstance(pid, str) or len(pid) > 128:
            continue
        got: dict[str, set[tuple[str, ...]]] = {"files": set(), "dirs": set()}
        for key in ("files", "dirs"):
            listed = entry.get(key)
            for rel in listed if isinstance(listed, list) else []:
                parts = _parts_of(rel)
                if parts is not None and (key == "dirs" or parts[-1].endswith(".strm")):
                    got[key].add(parts)
        out[pid] = got
    return out


def _write_manifest(root: str, manifest: dict[str, dict[str, set[tuple[str, ...]]]],
                    export: tuple[str, str] | None = None) -> None:
    data: dict[str, Any] = {
        "app": "dopeIPTV", "version": MANIFEST_VERSION,
        "sources": {pid: {"files": sorted(_rel(p) for p in e["files"]),
                          "dirs": sorted(_rel(p) for p in e["dirs"])}
                    for pid, e in manifest.items()}}
    if export is not None:
        # The key the files carry: a later export takes it again while
        # its hash is kept (core/strm_served.py).
        data["export"] = {"id": export[0], "key": export[1]}
    body = json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8")
    path = os.path.join(root, MANIFEST)
    tmp = path + ".part"
    try:
        os.unlink(tmp)
    except OSError:
        pass
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
                 | getattr(os, "O_BINARY", 0), 0o644)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(body)
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class Folder:
    """The folder picked, written into safely: each folder on the way down
    a real folder of its own (no link), each file opened with O_NOFOLLOW."""

    def __init__(self, root: str) -> None:
        self.root = os.path.realpath(root)
        if not os.path.isdir(self.root):
            raise NotADirectoryError(root)

    def _dir(self, parts: tuple[str, ...], made: set[tuple[str, ...]]) -> str | None:
        """The folder *parts* below the root, made where missing (noted in
        *made*) - None where one on the way is a link or no folder."""
        here = self.root
        for i, part in enumerate(parts):
            if not _safe_part(part):
                return None
            here = os.path.join(here, part)
            try:
                st = os.lstat(here)
            except FileNotFoundError:
                try:
                    os.mkdir(here, 0o755)
                except FileExistsError:
                    pass
                made.add(parts[:i + 1])
                st = os.lstat(here)
            except OSError:
                return None
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
                return None
        return here

    def read_own(self, parts: tuple[str, ...]) -> str | None:
        """What file *parts* says (its first _OWN_MAX bytes), or None for
        none, a link or no file."""
        path = os.path.join(self.root, *parts)
        try:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                         | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0))
        except OSError:
            return None
        try:
            with os.fdopen(fd, "rb") as fh:
                if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                    return None
                return fh.read(_OWN_MAX).decode("utf-8", "replace")
        except OSError:
            return None

    def write(self, parts: tuple[str, ...], text: str,
              made: set[tuple[str, ...]]) -> bool:
        folder = self._dir(parts[:-1], made)
        if folder is None or not _safe_part(parts[-1]):
            return False
        path = os.path.join(folder, parts[-1])
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_BINARY", 0), 0o644)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        return True

    def inside(self, parts: tuple[str, ...]) -> str | None:
        """File or folder *parts*' path when everything on the way to it is
        a real folder of the root's - None otherwise."""
        here = self.root
        for part in parts[:-1]:
            if not _safe_part(part):
                return None
            here = os.path.join(here, part)
            try:
                st = os.lstat(here)
            except OSError:
                return None
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
                return None
        return os.path.join(here, parts[-1]) if _safe_part(parts[-1]) else None

    def remove_file(self, parts: tuple[str, ...]) -> bool:
        path = self.inside(parts)
        if path is None:
            return False
        try:
            st = os.lstat(path)
        except OSError:
            return False
        if not stat.S_ISREG(st.st_mode):
            return False
        try:
            os.unlink(path)
        except OSError:
            return False
        return True

    def remove_dir(self, parts: tuple[str, ...]) -> bool:
        path = self.inside(parts)
        if path is None:
            return False
        try:
            st = os.lstat(path)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
                return False
            os.rmdir(path)              # only an empty one
        except OSError:
            return False
        return True


# -- an export -----------------------------------------------------------------------------

#: (kind "m" or "e", title id, extension, series id) -> the title's address.
Address = Callable[[str, str, str, str], str]
#: Whether a row of mode "vod" or "series" is one the source's lists show.
Keep = Callable[[str, dict], bool]
#: (done, total, what) - the export's progress, from its worker.
Progress = Callable[[int, int, str], None]


class Export:
    """One export of source *pid*'s films and series from *client* into
    *root*: ``run`` on a worker; ``cancel`` from any thread."""

    def __init__(self, root: str, pid: str, client: Any, address: Address, keep: Keep,
                 films: bool = True, series: bool = True,
                 progress: Progress | None = None, pause: float = SERIES_PAUSE_S,
                 export: tuple[str, str] | None = None) -> None:
        self.root, self.pid, self.client = root, str(pid), client
        #: (export id, key) the files carry - kept in the manifest.
        self.export = export
        self.address, self.keep = address, keep
        self.films, self.series = films, series
        self.progress = progress or (lambda _d, _t, _w: None)
        self.pause = pause
        self._stop = threading.Event()

    def cancel(self) -> None:
        self._stop.set()

    def _check(self) -> None:
        if self._stop.is_set():
            raise Cancelled()

    def plan(self) -> tuple[Plan, int]:
        """What the source's lists say should be there, and how many series'
        episodes could not be read (their files are kept as they were)."""
        plan, failed = Plan(), 0
        if self.films:
            rows = [r for r in self.client.vod_streams(None) or [] if isinstance(r, dict)]
            for r in rows:
                fid = str(r.get("stream_id") or "")
                if _ID.fullmatch(fid) and self.keep("vod", r):
                    plan.add(film_parts(r), self.address("m", fid, ext_of(r), ""))
            self._check()
        if self.series:
            rows = [r for r in self.client.series_list(None) or [] if isinstance(r, dict)]
            rows = [r for r in rows if _ID.fullmatch(str(r.get("series_id") or ""))
                    and self.keep("series", r)]
            for i, r in enumerate(rows):
                self._check()
                self.progress(i, len(rows), str(r.get("name") or ""))
                sid = str(r["series_id"])
                try:
                    info = self.client.series_info(sid)
                except Exception as e:
                    log.info("strm: a series' episodes not read (%s)", type(e).__name__)
                    plan.kept.add((SHOWS, series_name(r)))
                    failed += 1
                    continue
                for season, number, ep in episodes_of(info):
                    plan.add(episode_parts(r, season, number),
                             self.address("e", str(ep["id"]), ext_of(ep), sid))
                if self.pause:
                    self._stop.wait(self.pause)
        return plan, failed

    def run(self) -> Result:
        folder = Folder(self.root)
        plan, failed = self.plan()
        self._check()
        manifest = read_manifest(folder.root)
        mine = manifest.get(self.pid, {"files": set(), "dirs": set()})
        others: set[tuple[str, ...]] = set()
        for pid, entry in manifest.items():
            if pid != self.pid:
                others |= entry["files"]
        out = Result(failed_series=failed)
        made: set[tuple[str, ...]] = set()
        written: set[tuple[str, ...]] = set()
        total = len(plan.files)
        for i, (parts, address) in enumerate(plan.files.items()):
            if i % 200 == 0:
                self._check()
                self.progress(i, total, "")
            text = address + "\n"
            there = folder.read_own(parts)
            if there is not None and parts not in mine["files"] and parts not in others \
                    and not _ours(there):
                out.skipped += 1            # a file the app did not write
                continue
            if there == text:
                out.unchanged += 1
                written.add(parts)
                continue
            try:
                if folder.write(parts, text, made):
                    out.written += 1
                    written.add(parts)
                else:
                    out.skipped += 1
            except OSError as e:
                log.info("strm: a file not written (%s)", type(e).__name__)
                out.skipped += 1
        out.films = sum(1 for p in written if p[0] == MOVIES)
        out.episodes = sum(1 for p in written if p[0] == SHOWS)
        # What it wrote before and the source no longer lists: gone - never
        # a file another source's export wrote too, nor a series not read.
        kept = {p for p in mine["files"] if any(p[:len(k)] == k for k in plan.kept)}
        for parts in sorted(mine["files"] - written - kept - others):
            if folder.remove_file(parts):
                out.removed += 1
        dirs = (mine["dirs"] | made)
        for parts in sorted(dirs, key=len, reverse=True):
            if not any(f[:len(parts)] == parts for f in written | kept | others):
                folder.remove_dir(parts)
        still = {d for d in dirs if folder.inside(d) and os.path.isdir(folder.inside(d) or "")}
        manifest[self.pid] = {"files": written | kept, "dirs": still}
        _write_manifest(folder.root, manifest, self.export)
        log.info("strm: %d written, %d as they were, %d removed, %d left alone, %d series not "
                 "read", out.written, out.unchanged, out.removed, out.skipped, failed)
        return out


def _ours(text: str) -> bool:
    """Whether a .strm file's words are one of the app's addresses (its
    manifest lost): server mode's /vod/ address under a token."""
    line = text.strip()
    return bool(re.fullmatch(r"https?://[^\s/]{1,300}/vod/[^\s?]{1,600}\?token=[A-Za-z0-9_%-]{8,200}",
                             line))
