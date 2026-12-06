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
opened with O_NOFOLLOW), a name that would leave it refused; each file
written beside its place and moved onto it, whole or not at all. A file
there that the app did not write is left as it is (``skipped``) - whatever
the manifest says of it: only a file that holds one of the app's addresses
is written over or removed.

What was written is kept in the folder's manifest (``MANIFEST``, per
source: each file's title - a film's id, a series' episode's - and its
extension), so a second export brings it up to date: a file it wrote before
that is gone from the source's lists now is removed - and a folder it made
that is empty then - never anything else, nor one another source's export
there wrote too, nor a series whose episodes could not be read this time.
A list that comes back empty changes nothing (a provider's hiccup, not
every title gone), and so does a listed series that says no episode.

Films are written at once; an export stopped while it wrote them (Cancel,
the app closed) says so in the manifest (``Kept.films_pending``), and the
next one finishes them whether Movies is ticked or not. Series go by the categories ticked, one series'
episode list asked of the provider every ``SERIES_PAUSE_S`` - never two
requests at a time -, the round noted in the manifest as it goes (``Round``:
its categories, the series done, whether it is complete), so a later export
- or the app's next start - carries on where it stopped. Series of a
category no longer ticked are removed once a round ends; none ticked
leaves the series as they are (or carries an unfinished round on), as
Movies unticked leaves the films. Every file the manifest keeps is given
the current address (``stamp``): a new key or server address reaches the
series not asked again too.

No Qt; the window runs ``Export.run`` on a worker of its own, cancelable.
"""
from __future__ import annotations

import errno
import json
import os
import re
import secrets
import stat
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from .film_view import year_of
from .log import log
from .recording import safe_filename

#: The folder's own record of what was written in it.
MANIFEST = ".dopeiptv-strm.json"
MANIFEST_MAX = 64 << 20
MANIFEST_VERSION = 2
MOVIES, SHOWS = "Movies", "Shows"
#: A title's extension in its address: what a provider gives.
_EXT = re.compile(r"[A-Za-z0-9]{1,5}")
_ID = re.compile(r"[0-9A-Za-z_-]{1,40}")
#: A file's own words are read no further than this (is it the app's?).
_OWN_MAX = 4096
#: Between two series' episode lists asked of the provider: a calm pace.
SERIES_PAUSE_S = 2.0
#: How often the manifest is written while a round of series goes on.
SAVE_EVERY_S = 30.0
_YEAR_END = re.compile(r"\s*[\[(]?\s*(?:19|20)\d{2}\s*[\])]?\s*$")


class Cancelled(Exception):
    """The person stopped the export."""


Parts = tuple[str, ...]
#: Who a file is: ("m", film id), ("e", series id, episode id), ("o", source).
Owner = tuple[str, ...]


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
    #: The series round: how many of its series are done, of how many; None
    #: where there was none.
    series_done: int = 0
    series_total: int = 0
    complete: bool | None = None


@dataclass
class Round:
    """A round of series: the categories ticked, the series done so far."""
    cats: list[str]
    done: set[str] = field(default_factory=set)
    complete: bool = False


@dataclass
class Kept:
    """What an export of one source wrote in the folder."""
    #: parts -> (film id, extension); an id "" where an older manifest
    #: did not say (removed in time, never written again).
    films: dict[Parts, tuple[str, str]] = field(default_factory=dict)
    #: series id -> parts -> (episode id, extension).
    series: dict[str, dict[Parts, tuple[str, str]]] = field(default_factory=dict)
    dirs: set[Parts] = field(default_factory=set)
    round: Round | None = None
    #: The films were being written when the export stopped (Cancel, the
    #: app closed): the next export finishes them, Movies ticked or not.
    films_pending: bool = False
    #: The address the files were last written with (``Export.stamp``).
    stamp: str = ""

    def files(self) -> set[Parts]:
        out = set(self.films)
        for got in self.series.values():
            out |= set(got)
        return out

    def titles(self) -> set[tuple[str, ...]]:
        """The titles its files point at: ("m", film id), ("e", series id,
        episode id)."""
        out: set[tuple[str, ...]] = {("m", fid) for fid, _e in self.films.values() if fid}
        for sid, got in self.series.items():
            if sid:
                out |= {("e", sid, eid) for eid, _e in got.values() if eid}
        return out


class Names:
    """Which title each file name is, so two never share one: another
    title already there under a name gets " (2)", " (3)" on its file and,
    for a film, its folder."""

    def __init__(self) -> None:
        self.owner: dict[Parts, Owner] = {}

    def claim(self, parts: Parts, who: Owner) -> Parts | None:
        if self.owner.get(parts, who) == who:
            self.owner[parts] = who
            return parts
        stem, ext = os.path.splitext(parts[-1])
        for n in range(2, 100):
            alt = (*parts[:-2], f"{parts[-2]} ({n})", f"{stem} ({n}){ext}") \
                if parts[0] == MOVIES else (*parts[:-1], f"{stem} ({n}){ext}")
            if self.owner.get(alt, who) == who:
                self.owner[alt] = who
                return alt
        return None

    def release(self, parts: Iterable[Parts]) -> None:
        for p in parts:
            self.owner.pop(p, None)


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
    # No ":" either - Windows reads "C:x" as another drive's path and
    # "a.strm:s" as a stream of a file - nor a control character: no name
    # the export makes has one (core/recording.safe_filename).
    return bool(part) and part not in (".", "..") and part == part.strip() \
        and not any(c in '/\\:' or ord(c) < 32 or ord(c) == 127 for c in part)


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


def _title_of(value: Any) -> tuple[str, str]:
    """(id, extension) a manifest says of a file - ("", "") for none or
    another shape."""
    if isinstance(value, list) and len(value) == 2 and all(isinstance(v, str) for v in value) \
            and _ID.fullmatch(value[0]) and _EXT.fullmatch(value[1]):
        return value[0], value[1]
    return "", ""


def _ids(value: Any, most: int = 1_000_000) -> list[str]:
    out = [v for v in value if isinstance(v, str) and _ID.fullmatch(v)] \
        if isinstance(value, list) else []
    return out[:most]


def read_state(root: str) -> dict[str, Kept]:
    """The folder's manifest: what each source's export wrote - read as
    from outside: bounded, no link followed, each path and id checked; {}
    for none or one damaged. An older manifest's bare list of files is read
    as titles it does not name (removed in time, never written again)."""
    data = _raw_manifest(root)
    sources = data.get("sources")
    out: dict[str, Kept] = {}
    for pid, entry in (sources.items() if isinstance(sources, dict) else ()):
        if not isinstance(entry, dict) or not isinstance(pid, str) or not 0 < len(pid) <= 128:
            continue
        k = Kept()
        films = entry.get("films")
        for rel, title in (films.items() if isinstance(films, dict) else ()):
            parts = _parts_of(rel)
            if parts is not None and parts[0] == MOVIES and parts[-1].endswith(".strm"):
                k.films[parts] = _title_of(title)
        series = entry.get("series")
        for sid, got in (series.items() if isinstance(series, dict) else ()):
            if not (isinstance(sid, str) and _ID.fullmatch(sid)) or not isinstance(got, dict):
                continue
            for rel, title in got.items():
                parts = _parts_of(rel)
                if parts is not None and parts[0] == SHOWS and parts[-1].endswith(".strm"):
                    k.series.setdefault(sid, {})[parts] = _title_of(title)
        listed = entry.get("files")             # an older manifest's
        for rel in listed if isinstance(listed, list) else []:
            parts = _parts_of(rel)
            if parts is None or not parts[-1].endswith(".strm") or parts in k.files():
                continue
            if parts[0] == MOVIES:
                k.films[parts] = ("", "")
            else:
                k.series.setdefault("", {})[parts] = ("", "")
        dirs = entry.get("dirs")
        for rel in dirs if isinstance(dirs, list) else []:
            parts = _parts_of(rel)
            if parts is not None:
                k.dirs.add(parts)
        rnd = entry.get("round")
        if isinstance(rnd, dict):
            cats = _ids(rnd.get("cats"), 10_000)
            if cats:
                k.round = Round(cats=cats, done=set(_ids(rnd.get("done"))),
                                complete=rnd.get("complete") is True)
        k.films_pending = entry.get("films_pending") is True
        stamp = entry.get("stamp")
        k.stamp = stamp if isinstance(stamp, str) and len(stamp) <= 2048 else ""
        out[pid] = k
    return out


def read_manifest(root: str) -> dict[str, dict[str, set[Parts]]]:
    """Per source id the files and folders the folder's manifest names
    ({"files": {parts}, "dirs": {parts}}) - ``read_state`` in short."""
    return {pid: {"files": k.files(), "dirs": set(k.dirs)} for pid, k in read_state(root).items()}


def _write_manifest(root: str, state: dict[str, Kept],
                    export: tuple[str, str] | None = None) -> None:
    sources: dict[str, Any] = {}
    for pid, k in state.items():
        entry: dict[str, Any] = {
            "films": {_rel(p): list(t) for p, t in sorted(k.films.items())},
            "series": {sid: {_rel(p): list(t) for p, t in sorted(got.items())}
                       for sid, got in sorted(k.series.items()) if got},
            "dirs": sorted(_rel(p) for p in k.dirs),
            "stamp": k.stamp}
        if k.films_pending:
            entry["films_pending"] = True
        if k.round is not None:
            entry["round"] = {"cats": list(k.round.cats), "done": sorted(k.round.done),
                              "complete": k.round.complete}
        sources[pid] = entry
    data: dict[str, Any] = {"app": "dopeIPTV", "version": MANIFEST_VERSION, "sources": sources}
    if export is not None:
        # The key the files carry: a later export takes it again while
        # its hash is kept (core/strm_served.py).
        data["export"] = {"id": export[0], "key": export[1]}
    body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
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


def round_of(root: str, pid: str) -> Round | None:
    """Source *pid*'s round of series in the folder, as its manifest says."""
    k = read_state(root).get(str(pid))
    return k.round if k is not None else None


def unfinished(root: str, pid: str) -> bool:
    """Whether source *pid*'s export into the folder stopped part way: its
    films still being written, or a round of series not complete - what the
    app's next start carries on."""
    k = read_state(root).get(str(pid))
    if k is None:
        return False
    return k.films_pending or (k.round is not None and not k.round.complete)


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
        try:
            if not stat.S_ISREG(os.lstat(path).st_mode):
                raise OSError(errno.EEXIST, "not a file of its own", path)
        except FileNotFoundError:
            pass
        # Whole or not at all: written beside its place and moved onto it,
        # so a media server reading the folder never finds half a file.
        tmp = os.path.join(folder, f".dopeiptv-{secrets.token_hex(6)}.part")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_BINARY", 0), 0o644)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
            os.replace(tmp, path)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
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
    *root*: ``run`` on a worker; ``cancel`` from any thread.

    *films*: write the films the lists show (False: leave them as they
    are - but finish them where an export before stopped while writing them). *cats*: the series categories ticked - a round over their series
    (an unfinished round over the same ones carried on); none: an unfinished
    round carried on, else the series left as they are. *wait* is how the
    pause between two series is waited (the tests' seam). *known*: the
    titles of this source the app's own record says its exports wrote here
    (core/strm_served.known) - what the manifest names beyond them is not
    kept (the manifest lies in the folder and may only narrow the record;
    None: no record to go by). *saved* is told the titles the export holds
    now - what it wrote and what it kept - before each write of the
    manifest."""

    def __init__(self, root: str, pid: str, client: Any, address: Address, keep: Keep,
                 films: bool = True, cats: Iterable[str] | None = None,
                 progress: Progress | None = None, pause: float | None = None,
                 export: tuple[str, str] | None = None,
                 wait: Callable[[float], Any] | None = None,
                 saved: Callable[[set[tuple[str, ...]]], None] | None = None,
                 known: Iterable[tuple[str, ...]] | None = None) -> None:
        self.root, self.pid, self.client = root, str(pid), client
        #: (export id, key) the files carry - kept in the manifest.
        self.export = export
        self.address, self.keep = address, keep
        self.films = films
        self.cats = sorted({str(c) for c in cats or () if _ID.fullmatch(str(c))})
        self.progress = progress or (lambda _d, _t, _w: None)
        self.pause = SERIES_PAUSE_S if pause is None else pause
        self.saved = saved
        self.known = None if known is None else set(known)
        self._stop = threading.Event()
        self._wait = wait or self._stop.wait
        self.result = Result()

    def cancel(self) -> None:
        self._stop.set()

    def _check(self) -> None:
        if self._stop.is_set():
            raise Cancelled()

    @property
    def stamp(self) -> str:
        """What the files' addresses are made of now (the key, the server's
        address): another one and every file kept is written again."""
        return self.address("e", "0", "mp4", "0")

    # -- the steps --------------------------------------------------------------------------

    def run(self) -> Result:
        self._check()
        folder = Folder(self.root)
        state = read_state(folder.root)
        mine = state.setdefault(self.pid, Kept())
        self._only_known(mine)
        self._folder, self._state, self._mine = folder, state, mine
        self._names = Names()
        self._others: set[Parts] = set()
        for pid, k in state.items():
            for parts, (fid, _e) in k.films.items():
                self._names.owner[parts] = ("m", fid) if pid == self.pid else ("o", pid)
            for sid, got in k.series.items():
                if pid == self.pid and not sid:
                    continue                # an older manifest's: the series read again takes it
                for parts, (eid, _e) in got.items():
                    self._names.owner[parts] = ("e", sid, eid) if pid == self.pid else ("o", pid)
            if pid != self.pid:
                self._others |= k.files()
        self._before = mine.files()
        self._made: set[Parts] = set()
        self._films_current = False
        out = self.result = Result()
        try:
            if self.films or mine.films_pending:
                self._films()
            self._readdress()
            self._save()
            self._series()
        except Cancelled:
            self._save()
            raise
        self._save()
        log.info("strm: %d written, %d as they were, %d removed, %d left alone, %d series not "
                 "read", out.written, out.unchanged, out.removed, out.skipped, out.failed_series)
        return out

    def _only_known(self, mine: Kept) -> None:
        """What the manifest names that the app's record does not hold is
        not kept: never written again, never told as held. Its file stays
        where it is - under no title the server opens."""
        known = self.known
        if known is None:
            return
        dropped = 0
        for parts, (fid, _e) in list(mine.films.items()):
            if fid and ("m", fid) not in known:
                del mine.films[parts]
                dropped += 1
        for sid, got in list(mine.series.items()):
            for parts, (eid, _e) in list(got.items()):
                if sid and eid and ("e", sid, eid) not in known:
                    del got[parts]
                    dropped += 1
            if not got:
                del mine.series[sid]
        if dropped:
            log.info("strm: %d file(s) the folder's manifest names are not in the app's own "
                     "record - not kept", dropped)

    def _put(self, parts: Parts, address: str) -> bool:
        """File *parts* holding *address* - never over a file the app did
        not write."""
        out, text = self.result, address + "\n"
        there = self._folder.read_own(parts)
        if there is not None and not self._mine_to_change(parts, there):
            out.skipped += 1                # a file the app did not write
            return False
        if there == text:
            out.unchanged += 1
            return True
        try:
            if self._folder.write(parts, text, self._made):
                out.written += 1
                return True
        except OSError as e:
            log.info("strm: a file not written (%s)", type(e).__name__)
        out.skipped += 1
        return False

    def _mine_to_change(self, parts: Parts, there: str) -> bool:
        """Whether file *parts*, holding *there*, is one the export may
        write over or remove: one of the app's addresses, or an empty file
        the manifest names. The manifest alone never says so - it lies in
        the folder, and is read as from outside."""
        if _ours(there):
            return True
        return not there.strip() and (parts in self._before or parts in self._others)

    def _remove(self, parts: Iterable[Parts]) -> None:
        """Files the export wrote that are no longer its titles - never one
        another source's export wrote too, nor one that holds something
        else than an address of the app's."""
        for p in sorted(parts):
            self._names.release([p])
            if p in self._others:
                continue
            there = self._folder.read_own(p)
            if there is not None and not self._mine_to_change(p, there):
                continue
            if self._folder.remove_file(p):
                self.result.removed += 1

    def _films(self) -> None:
        mine = self._mine
        was, mine.films_pending = mine.films_pending, True
        rows = [r for r in self.client.vod_streams(None) or [] if isinstance(r, dict)]
        self._check()
        if not rows:
            log.info("strm: the source listed no film - the films stay as they are")
            mine.films_pending = was
            return
        self._names.release(mine.films)
        got: dict[Parts, tuple[str, str]] = {}
        try:
            for i, r in enumerate(rows):
                if i % 200 == 0:
                    self._check()
                    self.progress(i, len(rows), "")
                fid = str(r.get("stream_id") or "")
                if not _ID.fullmatch(fid) or not self.keep("vod", r):
                    continue
                ext = ext_of(r)
                parts = self._names.claim(film_parts(r), ("m", fid))
                if parts is not None and self._put(parts, self.address("m", fid, ext, "")):
                    got[parts] = (fid, ext)
                elif parts is not None:
                    self._names.release([parts])
        except Cancelled:
            mine.films.update(got)          # what it wrote kept in mind
            raise
        self._remove(set(mine.films) - set(got))
        mine.films = got
        mine.films_pending = False
        self._films_current = True

    def _readdress(self) -> None:
        """Every file kept given the current address, where the address
        changed since (a new key, another server address): the series' and,
        where they were not just written, the films'."""
        mine, stamp = self._mine, self.stamp
        if mine.stamp == stamp:
            return
        if not self._films_current:
            for i, (parts, (fid, ext)) in enumerate(mine.films.items()):
                if i % 200 == 0:
                    self._check()
                if fid:
                    self._put(parts, self.address("m", fid, ext, ""))
        for sid, got in mine.series.items():
            self._check()
            for parts, (eid, ext) in got.items():
                if sid and eid:
                    self._put(parts, self.address("e", eid, ext, sid))
        mine.stamp = stamp

    def _round(self) -> Round | None:
        old = self._mine.round
        unfinished = old is not None and not old.complete
        if self.cats:
            if unfinished and old is not None and old.cats == self.cats:
                return old
            return Round(cats=list(self.cats), done=set(old.done) if unfinished and old else set())
        return old if unfinished else None

    def _series(self) -> None:
        rnd = self._round()
        if rnd is None:
            return
        out, mine = self.result, self._mine
        listed = [r for r in self.client.series_list(None) or [] if isinstance(r, dict)]
        self._check()
        if not listed:
            log.info("strm: the source listed no series - the series stay as they are")
            return
        cats = set(rnd.cats)
        rows = [r for r in listed if _ID.fullmatch(str(r.get("series_id") or ""))
                and str(r.get("category_id")) in cats and self.keep("series", r)]
        ids = {str(r["series_id"]) for r in rows}
        rnd.done &= ids
        mine.round = rnd
        out.series_total, out.complete = len(ids), False
        last = time.monotonic()
        for r in rows:
            sid = str(r["series_id"])
            if sid in rnd.done:
                continue
            self._check()
            out.series_done = len(rnd.done)
            self.progress(out.series_done, out.series_total, str(r.get("name") or ""))
            if self.pause:
                self._wait(self.pause)
                self._check()
            try:
                info = self.client.series_info(sid)
            except Exception as e:
                # Kept as it was; asked again in the next round.
                log.info("strm: a series' episodes not read (%s)", type(e).__name__)
                out.failed_series += 1
                rnd.done.add(sid)
                continue
            self._one_series(sid, r, info)
            rnd.done.add(sid)
            out.series_done = len(rnd.done)
            if time.monotonic() - last >= SAVE_EVERY_S:
                self._save()
                last = time.monotonic()
        # The round is done: the series no longer in it go.
        rnd.complete, out.complete = True, True
        out.series_done = len(rnd.done)
        for sid in [s for s in mine.series if s not in ids]:
            self._remove(mine.series.pop(sid))

    def _one_series(self, sid: str, row: dict, info: Any) -> None:
        mine = self._mine
        before = mine.series.get(sid, {})
        episodes = episodes_of(info)
        if before and not episodes:
            # A panel answers a hiccup with [] too: a series still listed
            # that says no episode keeps its files, as one not read does.
            log.info("strm: a series listed no episode - its files stay as they are")
            self.result.failed_series += 1
            return
        self._names.release(before)
        got: dict[Parts, tuple[str, str]] = {}
        for season, number, ep in episodes:
            eid, ext = str(ep["id"]), ext_of(ep)
            parts = self._names.claim(episode_parts(row, season, number), ("e", sid, eid))
            if parts is not None and self._put(parts, self.address("e", eid, ext, sid)):
                got[parts] = (eid, ext)
            elif parts is not None:
                self._names.release([parts])
        self._remove(set(before) - set(got))
        older = mine.series.get("") or {}
        for parts in got:
            older.pop(parts, None)          # an older manifest's file, the series' own now
        if got:
            mine.series[sid] = got
        else:
            mine.series.pop(sid, None)

    def _tidy(self) -> None:
        """Every folder it made that holds none of its files - nor another
        source's - removed when empty; those still there kept in mind."""
        folder, mine = self._folder, self._mine
        holding = {f[:i] for f in mine.files() | self._others for i in range(1, len(f))}
        dirs = mine.dirs | self._made
        for parts in sorted(dirs, key=len, reverse=True):
            if parts not in holding:
                folder.remove_dir(parts)
        mine.dirs = {d for d in dirs if os.path.isdir(folder.inside(d) or "")}
        self._made = set()

    def _save(self) -> None:
        mine, out = self._mine, self.result
        self._tidy()
        out.films = len(mine.films)
        out.episodes = sum(len(g) for g in mine.series.values())
        # The record first: it is the authority, and a manifest ahead of
        # it would name titles the next export does not keep.
        if self.saved is not None:
            try:
                self.saved(mine.titles())
            except Exception:
                log.info("strm: what the export wrote not kept for server mode", exc_info=True)
        _write_manifest(self._folder.root, self._state, self.export)


def _ours(text: str) -> bool:
    """Whether a .strm file's words are one of the app's addresses (its
    manifest lost): server mode's /vod/ address under a token."""
    line = text.strip()
    return bool(re.fullmatch(r"https?://[^\s/]{1,300}/vod/[^\s?]{1,600}\?token=[A-Za-z0-9_%-]{8,200}",
                             line))
