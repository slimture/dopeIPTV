"""Music as artists, albums and songs, from the files' own tags - no Qt.

The Music place (ui/mw_music.py) and the phone remote read it. Its parts:

- ``track_of``: one file as a ``Track`` - its tags (core/audiotags.py),
  else what its name and folders say: "03 - Jail.flac" is track 3, "Jail";
  an album with no tag is its folder's ("CD2" a disc of its parent's).
- ``Library``: the tracks as albums and artists. An album is its album
  artist's and title's (``album_key``); one without an album artist is
  also its folder's, so two albums of one name stay apart - and one whose
  tracks name several artists is a compilation, under Various artists
  (``VARIOUS``). Albums and artists are sorted as people read them: case,
  accents and a leading "The" aside (``sort_key``).
- ``Scan``: Local files' folders walked for music in slices on a worker,
  cancelable from any thread - hidden folders, a NAS's housekeeping, a
  show's theme tune and links never followed; a file's header read only
  when it is new or changed since the index last saw it (its size and
  modified time), at most ``TRACKS_MAX`` tracks.
- ``dumps`` / ``parse``: the index kept in the app's cache between runs,
  read as from outside - at most ``FILE_MAX``, core/safe_json.py, every
  field checked and cut (tests/test_fuzz_music.py).
"""
from __future__ import annotations

import functools
import hashlib
import json
import os
import re
import threading
import time
import unicodedata
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Iterable

from . import audiotags, local_art, safe_json
from .library import AUDIO_EXTS, SCAN_JUNK
from .palette_match import fold

#: The most tracks the index keeps, and the most folders a scan walks.
TRACKS_MAX = 100_000
DIRS_MAX = 50_000
#: Songs, or folders, read at once. On a share nearly all the time is spent
#: waiting for the answer to each.
READERS = 16
#: The kept index's largest file.
FILE_MAX = 64 * 1024 * 1024
#: A text field's most characters.
TEXT_MAX = audiotags.FIELD_MAX
#: The index's format.
VERSION = 1
#: How long a song a walk did not find is remembered (its tags, by its path,
#: size and modified time): a share away for a while is not read from its
#: first file again when it is back.
AWAY_DAYS = 90
AWAY_VERSION = 1
#: How the headers are read: one more when core/audiotags.py learnt to read
#: something it could not. What an older reader may have got wrong
#: (``_misread``) is then read again, the rest of the index kept - an app
#: from before reads the index as ever.
READER = 2
#: A folder's picture, as the index keeps it.
PICTURE_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp")
#: The name an album of several artists goes under, and the key it sorts by.
VARIOUS = "\x00various"

#: Folders a show keeps its theme tunes in, and a disc of an album.
_THEME_DIRS = frozenset({"theme-music", "theme music"})
_DISC = re.compile(r"^(?:cd|disc|disk|skiva)\s*[-_ ]?\s*(\d{1,2})$", re.IGNORECASE)
#: "03 - Title", "03. Title", "1-03 Title", "03_Title".
_LEAD = re.compile(r"^\s*(?:(\d{1,2})[-.])?(\d{1,3})(?:\s*[-._)]\s*|\s+)(?=\S)")
_THE = re.compile(r"^(?:the|a|an)\s+", re.IGNORECASE)


@dataclass(frozen=True)
class Track:
    """One music file as the lists show it."""
    path: str
    title: str
    artist: str = ""
    album: str = ""
    albumartist: str = ""
    track: int = 0
    disc: int = 0
    year: str = ""
    length: float | None = None
    compilation: bool = False
    size: int = 0
    mtime: int = 0

    @property
    def folder(self) -> str:
        return album_folder(self.path)


def album_folder(path: str) -> str:
    """The folder an album lives in: a track's own, or its parent's when the
    track is in a disc's folder ("CD2", "Disc 1")."""
    d = os.path.dirname(path)
    if _DISC.match(os.path.basename(d)):
        return os.path.dirname(d)
    return d


def _text(value: Any) -> str:
    return str(value or "").replace("\x00", "").strip()[:TEXT_MAX]


def _year(date: str) -> str:
    m = re.search(r"(1[89]\d\d|2\d\d\d)", date or "")
    return m.group(1) if m else ""


def track_of(path: str, tags: dict[str, str] | None = None, length: float | None = None,
             size: int = 0, mtime: int = 0) -> Track:
    """*path* as a ``Track``: its tags, else its name and folders."""
    tags = tags or {}
    stem = os.path.splitext(os.path.basename(path))[0]
    lead = _LEAD.match(stem)
    title = _text(tags.get("title"))
    number = audiotags.number(tags.get("track") or "")
    disc = audiotags.number(tags.get("disc") or "")
    if lead:
        number = number or int(lead.group(2))
        disc = disc or (int(lead.group(1)) if lead.group(1) else 0)
        title = title or _text(stem[lead.end():])
    title = title or _text(stem) or os.path.basename(path)
    here = os.path.basename(os.path.dirname(path))
    m = _DISC.match(here)
    if m:
        disc = disc or int(m.group(1))
    album = _text(tags.get("album")) or _text(os.path.basename(album_folder(path)))
    flag = str(tags.get("compilation") or "").strip().lower()
    return Track(path=path, title=title, artist=_text(tags.get("artist")), album=album,
                 albumartist=_text(tags.get("albumartist")), track=number, disc=disc,
                 year=_year(tags.get("date") or ""),
                 length=length if isinstance(length, (int, float)) and length > 0 else None,
                 compilation=flag in ("1", "true", "yes"), size=max(0, int(size or 0)),
                 mtime=max(0, int(mtime or 0)))


def signs(text: str) -> str:
    """*text* with its signs: lower case, one form of a character ("＄" a
    "$"), one space between words - for what ``fold`` leaves nothing of."""
    return " ".join(unicodedata.normalize("NFKC", text or "").casefold().split())


def name_key(name: str) -> str:
    """What an artist or an album goes by: its letters and digits (``fold``) -
    or its signs, behind a space, when that is all it has: "¥$", "!!!" and
    "÷" are each a name, not the same and not none. So is "÷ (Deluxe)", what
    is in brackets aside."""
    letters = fold(name or "").strip()
    if letters and name.isascii() and "(" not in name and "[" not in name:
        return letters
    whole = signs(name)
    before = whole.partition("(")[0].partition("[")[0]
    if letters and (not before.strip() or fold(before).strip()):
        return letters
    return " " + whole if whole else ""


@functools.lru_cache(maxsize=8192)       # an artist and an album per song, over and over
def sort_key(name: str) -> str:
    """How a name sorts: case and accents aside, "The" and "A" before it too;
    one of signs alone before the letters."""
    return name_key(_THE.sub("", name or "")) or name_key(name)


def album_key(t: Track) -> tuple[str, str, str]:
    """Which album *t* is on: its album artist's and title's, and its folder's
    where no album artist says it."""
    artist = sort_key(t.albumartist)
    return (artist, name_key(t.album), "" if artist else t.folder)


def _ident(*parts: str) -> str:
    return hashlib.sha1("\x1f".join(parts).encode("utf-8", "surrogatepass")).hexdigest()[:16]


@dataclass
class Album:
    """An album: its *key* (an id of its own), title, artist ("" none,
    ``VARIOUS`` several), year, tracks in order, folder."""
    key: str
    title: str
    artist: str
    year: str
    tracks: list[Track]
    folder: str
    cover: str = ""

    @property
    def length(self) -> float:
        return sum(t.length or 0.0 for t in self.tracks)

    @property
    def discs(self) -> int:
        return len({t.disc or 1 for t in self.tracks})

    @property
    def various(self) -> bool:
        return self.artist == VARIOUS


@dataclass
class Artist:
    """An artist and their albums, the newest last."""
    key: str
    name: str
    albums: list[Album] = field(default_factory=list)

    @property
    def tracks(self) -> int:
        return sum(len(a.tracks) for a in self.albums)


def _track_order(t: Track) -> tuple[int, int, str, str]:
    return (t.disc or 1, t.track or 10_000, sort_key(t.title), t.path)


class Library:
    """The tracks as albums, artists and songs."""

    def __init__(self, tracks: Iterable[Track], covers: dict[str, str] | None = None) -> None:
        groups: dict[tuple[str, str, str], list[Track]] = {}
        for t in tracks:
            groups.setdefault(album_key(t), []).append(t)
        covers = covers or {}
        albums: list[Album] = []
        for key, members in groups.items():
            members.sort(key=_track_order)
            names = {t.albumartist for t in members if t.albumartist}
            artists = {t.artist for t in members if t.artist}
            if names:
                artist = sorted(names, key=lambda n: (len(n), n))[0]
            elif len(artists) == 1:
                artist = next(iter(artists))
            elif len(artists) > 1 or any(t.compilation for t in members):
                artist = VARIOUS
            else:
                artist = ""
            years = sorted({t.year for t in members if t.year})
            folder = members[0].folder
            albums.append(Album(key=_ident(*key), title=members[0].album, artist=artist,
                                year=years[0] if years else "", tracks=members,
                                folder=folder, cover=covers.get(folder, "")))
        albums.sort(key=lambda a: (self.artist_sort(a.artist), a.year or "9999",
                                   sort_key(a.title), a.key))
        self.albums = albums
        self.by_key = {a.key: a for a in albums}
        people: dict[str, Artist] = {}
        for a in albums:
            name = a.artist
            k = _ident(VARIOUS if name == VARIOUS else sort_key(name))
            person = people.get(k)
            if person is None:
                person = people[k] = Artist(key=k, name=name)
            person.albums.append(a)
        self.artists = sorted(people.values(),
                              key=lambda p: (self.artist_sort(p.name), p.key))
        self.artist_by_key = {p.key: p for p in self.artists}
        self.songs = sorted((t for a in albums for t in a.tracks),
                            key=lambda t: (sort_key(t.artist or t.albumartist),
                                           sort_key(t.album), *_track_order(t)))
        self.album_of = {t.path: a for a in albums for t in a.tracks}
        self._folded: list[str] | None = None

    def folded(self) -> list[str]:
        """Each song's words as ``matching`` looks through them, worked out
        once: on the worker that sorted the songs, not at every letter typed."""
        if self._folded is None:
            known: dict[str, str] = {}

            def of(text: str) -> str:
                got = known.get(text)
                if got is None:
                    got = known[text] = fold(text)
                return got

            self._folded = [" ".join(of(x) for x in (t.title, t.artist, t.album) if x)
                            for t in self.songs]
        return self._folded

    @staticmethod
    def artist_sort(name: str) -> tuple[int, str]:
        """Artists A-Z; no artist, then Various artists, last."""
        if name == VARIOUS:
            return (2, "")
        if not name:
            return (1, "")
        return (0, sort_key(name))

    def __len__(self) -> int:
        return len(self.album_of)

    def matching(self, words: str) -> tuple[list[Artist], list[Album], list[Track]]:
        """The artists, albums and songs every one of *words* is in - its
        signs, when it has nothing else ("¥$")."""
        terms = [w for w in fold(words).split() if w]
        sign = signs(words)
        if not terms and not sign:
            return list(self.artists), list(self.albums), list(self.songs)

        def has(*texts: str) -> bool:
            if not terms:
                return any(sign in signs(x) for x in texts)
            hay = " ".join(fold(x) for x in texts if x)
            return all(f" {w}" in hay for w in terms)

        return ([p for p in self.artists if p.name != VARIOUS and has(p.name)],
                [a for a in self.albums if has(a.title, "" if a.various else a.artist)],
                [t for t, hay in zip(self.songs, self.folded(), strict=True)
                 if all(f" {w}" in hay for w in terms)] if terms else
                [t for t in self.songs if has(t.title, t.artist, t.album)])


# -- the index kept between runs ----------------------------------------------------------------

def _row(t: Track) -> list[Any]:
    return [t.path, t.title, t.artist, t.album, t.albumartist, t.track, t.disc, t.year,
            t.length, 1 if t.compilation else 0, t.size, t.mtime]


def dumps(tracks: Iterable[Track], covers: dict[str, str] | None = None) -> str:
    """The index as the cache keeps it."""
    return json.dumps({"v": VERSION, "r": READER, "tracks": [_row(t) for t in tracks],
                       "covers": dict(covers or {})},
                      ensure_ascii=False, separators=(",", ":"))


def _whole(v: Any, most: int) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= most else 0


#: Two names with nothing between them ("YeTy"), as READER 1 kept several
#: artists - and a few that are spelt so.
_GLUED = re.compile(r"[a-z0-9$!)][A-Z]|[^\x00-\x7f]")


def _misread(t: Track) -> bool:
    """Whether READER 1 may have read *t* wrong: a header at an MP4's end or
    an Ogg file's behind a large picture not found, an ID3 tag's several
    artists run together."""
    ext = os.path.splitext(t.path)[1].lower()
    if ext in (".m4a", ".m4b", ".mp4", ".alac", ".aac"):
        return t.length is None
    if ext in (".ogg", ".oga", ".opus", ".spx"):
        return not t.artist
    return ext != ".flac" and bool(_GLUED.search(t.artist) or _GLUED.search(t.albumartist))


def _from_row(r: Any, reader: Any = READER) -> Track | None:
    if not isinstance(r, list) or len(r) != 12:
        return None
    path = r[0]
    if not isinstance(path, str) or not path or len(path) > 4096 or "\x00" in path \
            or not path.lower().endswith(AUDIO_EXTS) or not os.path.isabs(path):
        return None
    words = [_text(x) if isinstance(x, str) else "" for x in r[1:5]]
    length = r[8]
    if not (isinstance(length, (int, float)) and not isinstance(length, bool)
            and 0 < length < 4 * 86400):
        length = None
    year = r[7] if isinstance(r[7], str) and len(r[7]) == 4 and r[7].isdigit() else ""
    t = Track(path=path, title=words[0] or _text(os.path.basename(path)), artist=words[1],
              album=words[2], albumartist=words[3], track=_whole(r[5], 9999),
              disc=_whole(r[6], 99), year=year, length=length, compilation=r[9] == 1,
              size=_whole(r[10], 1 << 50), mtime=_whole(r[11], (1 << 63) - 1))
    # No file has the time 0: the next walk reads it again.
    return replace(t, mtime=0) if reader != READER and _misread(t) else t


def parse(text: str | bytes, *, limit: int = TRACKS_MAX) -> tuple[list[Track], dict[str, str]]:
    """The index read back as from outside: ([], {}) for anything not one."""
    if len(text) > FILE_MAX:
        return [], {}
    try:
        data = safe_json.loads(text)
    except (ValueError, TypeError):
        return [], {}
    if not isinstance(data, dict) or data.get("v") != VERSION:
        return [], {}
    rows = data.get("tracks")
    tracks: list[Track] = []
    seen: set[str] = set()
    for r in rows if isinstance(rows, list) else ():
        t = _from_row(r, data.get("r"))
        if t is not None and t.path not in seen:
            seen.add(t.path)
            tracks.append(t)
            if len(tracks) >= limit:
                break
    covers: dict[str, str] = {}
    raw = data.get("covers")
    for k, v in (raw.items() if isinstance(raw, dict) else ()):
        if isinstance(k, str) and isinstance(v, str) and os.path.isabs(v) \
                and k in (os.path.dirname(v), os.path.dirname(os.path.dirname(v))) \
                and v.lower().endswith(PICTURE_EXTS) and "\x00" not in v and len(v) <= 4096:
            covers[k] = v
            if len(covers) >= TRACKS_MAX:
                break
    return tracks, covers


def read_file(path: str) -> bytes | None:
    """A kept file's bytes, never a link's, never more than FILE_MAX + 1."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return None
    with os.fdopen(fd, "rb") as fh:
        return fh.read(FILE_MAX + 1)


def load(path: str, *, limit: int = TRACKS_MAX) -> tuple[list[Track], dict[str, str]]:
    """The index kept at *path*, never a link, never more than FILE_MAX."""
    raw = read_file(path)
    return ([], {}) if raw is None else parse(raw, limit=limit)


def save(path: str, tracks: Iterable[Track], covers: dict[str, str] | None = None) -> bool:
    """The index written whole or not at all, this user's alone."""
    return write_file(path, dumps(tracks, covers).encode("utf-8", "surrogatepass"))


def write_file(path: str, text: bytes) -> bool:
    if len(text) > FILE_MAX:
        return False
    part = f"{path}.part"
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC
                     | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(text)
        os.replace(part, path)
        return True
    except OSError:
        try:
            os.unlink(part)
        except OSError:
            pass
        return False


# -- songs that are away ------------------------------------------------------------------------

Away = dict[str, tuple[Track, int]]


def away_after(before: Iterable[Track], away: Away, found: Iterable[Track], today: int) -> Away:
    """What is remembered of the songs a walk did not find: those the index
    held *before* it (a share not connected this time, a folder taken out
    of Local files) from *today* (a day's number), those remembered since
    earlier for AWAY_DAYS from the day they were last there; one *found*
    again is the index's own and forgotten here. At most TRACKS_MAX, the
    ones last there. A song back with the size and modified time it had is
    then not read again (``Scan.remember``)."""
    here = {t.path for t in found}
    out: Away = {p: (t, day) for p, (t, day) in away.items()
                 if p not in here and 0 <= today - day <= AWAY_DAYS}
    for t in before:
        if t.path not in here:
            out[t.path] = (t, today)
    if len(out) > TRACKS_MAX:
        out = dict(sorted(out.items(), key=lambda kv: kv[1][1], reverse=True)[:TRACKS_MAX])
    return out


def dumps_away(away: Away) -> str:
    """The songs that are away as the cache keeps them, beside the index."""
    return json.dumps({"v": AWAY_VERSION, "r": READER, "away": [[day, _row(t)] for t, day in away.values()]},
                      ensure_ascii=False, separators=(",", ":"))


def parse_away(text: str | bytes, today: int) -> Away:
    """Read back as from outside: {} for anything not one, a row not a
    song's or older than AWAY_DAYS left out."""
    if len(text) > FILE_MAX:
        return {}
    try:
        data = safe_json.loads(text)
    except (ValueError, TypeError):
        return {}
    if not isinstance(data, dict) or data.get("v") != AWAY_VERSION:
        return {}
    rows = data.get("away")
    out: Away = {}
    for r in rows if isinstance(rows, list) else ():
        if not isinstance(r, list) or len(r) != 2:
            continue
        day = r[0]
        if not isinstance(day, int) or isinstance(day, bool) or not 0 <= today - day <= AWAY_DAYS:
            continue
        t = _from_row(r[1], data.get("r"))
        if t is not None and t.path not in out:
            out[t.path] = (t, day)
            if len(out) >= TRACKS_MAX:
                break
    return out


def load_away(path: str, today: int) -> Away:
    """The songs that are away kept at *path*, never a link."""
    raw = read_file(path)
    return {} if raw is None else parse_away(raw, today)


def save_away(path: str, away: Away) -> bool:
    """Written whole or not at all, this user's alone."""
    return write_file(path, dumps_away(away).encode("utf-8", "surrogatepass"))


# -- the scan -----------------------------------------------------------------------------------

def _entries(d: str) -> list[os.DirEntry[str]]:
    with os.scandir(d) as it:
        return list(it)


class Scan:
    """Music found under *roots*, a slice at a time (``step``) on a worker.
    *known*: the index from before - a file whose size and modified time it
    has is not read again. *probe*: reads a file's header (the tests' seam).
    Finished, ``tracks`` and ``covers`` are the index now; ``cut`` when it
    stopped at TRACKS_MAX or DIRS_MAX."""

    def __init__(self, roots: Iterable[str], known: Iterable[Track] = (),
                 probe: Callable[[str], audiotags.Probe] = audiotags.probe,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.roots = [os.path.normpath(r) for r in roots if isinstance(r, str) and r]
        self._known = {t.path: t for t in known}
        self._probe = probe
        self._clock = clock
        self._stack: list[str] = list(reversed(self.roots))
        self._files: list[os.DirEntry[str]] = []
        self._readers = ThreadPoolExecutor(READERS, "music")
        self._ahead: dict[str, Future[list[os.DirEntry[str]]]] = {}
        self._seen: set[str] = set()
        self.tracks: list[Track] = []
        self.covers: dict[str, str] = {}
        self._pics: dict[str, str] = {}
        self.read = 0
        self.dirs = 0
        self.done = False
        self.cut = False
        self._cancel = threading.Event()
        self._shown: set[str] = set()
        self._shown_covers: dict[str, str] = {}

    def remember(self, tracks: Iterable[Track]) -> None:
        """More of what was read before - the songs that were away
        (``away_after``): one found with the size and modified time it had
        is not read again. Before the first step, on its worker."""
        for t in tracks:
            self._known.setdefault(t.path, t)

    def cancel(self) -> None:
        self._cancel.set()
        self._rest()

    def _rest(self) -> None:
        """The readers let go; what they have not begun is dropped."""
        self._readers.shutdown(wait=False, cancel_futures=True)

    def _look_ahead(self) -> None:
        """The folders that come next listed at once, not one by one."""
        for d in self._stack[-READERS:]:
            if d not in self._ahead:
                try:
                    self._ahead[d] = self._readers.submit(_entries, d)
                except RuntimeError:        # cancelled meanwhile
                    return

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def so_far(self) -> tuple[list[Track], dict[str, str]]:
        """The index while the walk goes on: what it found, and what is
        known from before that it has not come to. On its worker."""
        rest = [t for p, t in self._known.items() if p in self._shown and p not in self._seen]
        return self.tracks + rest, {**self._shown_covers, **self.covers}

    def showing(self, tracks: Iterable[Track], covers: dict[str, str]) -> None:
        """What the place shows as the walk starts (``so_far`` keeps it)."""
        self._shown = {t.path for t in tracks}
        self._shown_covers = dict(covers)

    def step(self, seconds: float = 0.5) -> bool:
        """Walk on for *seconds*; True once finished (or cancelled)."""
        t0 = self._clock()
        while (self._files or self._stack) and not self._cancel.is_set():
            if self._clock() - t0 >= seconds:
                return False
            room = min(READERS, TRACKS_MAX - len(self.tracks))
            if self._files and room > 0:
                # A few at once: a folder may hold thousands.
                some = [self._files.pop() for _ in range(min(room, len(self._files)))]
                self._take(some)
                continue
            if self.dirs >= DIRS_MAX or len(self.tracks) >= TRACKS_MAX:
                self.cut = True
                self._stack.clear()
                self._files.clear()
                break
            self._look_ahead()
            self._folder(self._stack.pop())
        self.done = True
        self._rest()
        return True

    def _folder(self, d: str) -> None:
        self.dirs += 1
        ahead = self._ahead.pop(d, None)
        try:
            entries = _entries(d) if ahead is None else ahead.result()
        except (OSError, CancelledError):
            return
        names = [e.name for e in entries]
        subs: list[str] = []
        files: list[os.DirEntry[str]] = []
        for e in entries:
            low = e.name.lower()
            if e.name.startswith("."):
                continue
            try:
                if e.is_symlink():
                    continue
                if e.is_dir(follow_symlinks=False):
                    if low not in SCAN_JUNK and low not in _THEME_DIRS:
                        subs.append(e.path)
                elif low.endswith(AUDIO_EXTS) and e.is_file(follow_symlinks=False) \
                        and os.path.splitext(low)[0] != "theme":
                    files.append(e)
            except OSError:
                continue
        pic = local_art.Names(names).folder()
        if pic and pic.lower().endswith(PICTURE_EXTS):
            self._pics[d] = os.path.join(d, pic)    # a disc's parent is walked first
        if files:
            home = album_folder(os.path.join(d, files[0].name))
            found = self._pics.get(home) or self._pics.get(d)
            if found and home not in self.covers:
                self.covers[home] = found
        self._files = sorted(files, key=lambda x: x.name.lower(), reverse=True)
        for s in sorted(subs, key=str.lower, reverse=True):
            self._stack.append(s)

    def _take(self, files: list[os.DirEntry[str]]) -> None:
        """*files* into the index in their order, read at once."""
        todo = []
        for e in files:
            path = os.path.normpath(e.path)
            if path not in self._seen:
                self._seen.add(path)
                todo.append((path, e))
        try:
            for track, new in self._readers.map(lambda x: self._file(*x), todo):
                self.read += new
                if track is not None:
                    self.tracks.append(track)
        except (RuntimeError, CancelledError):      # cancelled meanwhile
            return

    def _file(self, path: str, e: os.DirEntry[str]) -> tuple[Track | None, bool]:
        """One file, on a reader's thread: its track, and whether it was read."""
        try:
            st = e.stat(follow_symlinks=False)
        except OSError:
            return None, False
        size, mtime = int(st.st_size), int(st.st_mtime)
        old = self._known.get(path)
        if old is not None and old.size == size and old.mtime == mtime:
            return old, False
        got = self._probe(path)
        return track_of(path, got.tags, got.length, size, mtime), True
