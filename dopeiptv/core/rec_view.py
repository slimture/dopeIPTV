"""Recordings as their place shows them, no Qt.

* What records now and what is to come (``pending``: the running ones
  first, then the scheduled by their start), how long one has run
  (``elapsed_text``: "12:34", "1:02:03"), the day a recording is of
  (``day_of``: today, yesterday, this week, earlier - the list's groups).
* A recording's length: what the player said of its file, else where it was
  played to its end, else its job's times (``length_of``) - never a
  guess. Its frame and length are found off the window's thread
  (``probe``): the player asked how long the file is, then one frame from a
  tenth of the way in (``seek_for``) into the image cache - beside Local
  files' frames, by the same name - and the length kept next to it
  (``.len``), so neither is asked again. Never a file being recorded.
* Watched marks (``WatchedMarks``, the profile's own ``rec_watched``): a
  recording played to its end, or marked by hand; renamed, moved and
  deleted with its file; at most ``WATCHED_MAX``, the newest kept.
* The recordings in the order picked (``arrange``, ``ORDERS``): the newest
  or the oldest first in their days' groups - today, yesterday, earlier
  this week, last week, then by month (core/mitt.py's ``day_group``) -, by
  name, under their channels, the longest or the largest first; only those
  not watched yet where asked (``rec_sort``, ``rec_unwatched_only``).
"""

from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, Protocol

from .mitt import EARLIER, day_group

__all__ = ["Probe", "WatchedMarks", "day_of", "elapsed_text", "forget", "frame_path",
           "fresh_frame", "kept_frame", "length_of", "pending", "probe", "seek_for", "shown_title"]

WATCHED_KEY = "rec_watched"
WATCHED_MAX = 500
#: How wide a recording's frame is made, and one for its timeline.
FRAME_W, THUMB_W = 480, 320


class Settings(Protocol):
    def value(self, key: str, default: Any = None) -> Any: ...
    def setValue(self, key: str, value: Any) -> None: ...  # noqa: N802 - Qt's name


# -- what records now and next --------------------------------------------------------

def pending(jobs: Iterable[dict]) -> list[dict]:
    """The recordings running now (the oldest first), then the scheduled
    ones by their start."""
    rows = [j for j in jobs if isinstance(j, dict)
            and j.get("status") in ("recording", "scheduled")]

    def order(j: dict) -> tuple[int, float]:
        try:
            start = float(j.get("start") or 0)
        except (TypeError, ValueError):
            start = 0.0
        return (0 if j.get("status") == "recording" else 1, start)
    return sorted(rows, key=order)


def elapsed_text(seconds: float) -> str:
    """How long it has run: "0:42", "12:34", "1:02:03"."""
    s = max(0, int(seconds))
    h, rest = divmod(s, 3600)
    m, sec = divmod(rest, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def day_of(ts: float, now: float | None = None) -> str:
    """"today", "yesterday", "week" (within the last seven days),
    "earlier", or "later" (a day still to come) - by the local calendar, as
    the list groups them."""
    import datetime
    now = time.time() if now is None else now
    try:
        d = datetime.date.fromtimestamp(float(ts))
    except (TypeError, ValueError, OSError, OverflowError):
        return "earlier"
    delta = (datetime.date.fromtimestamp(now) - d).days
    if delta < 0:
        return "later"
    if delta == 0:
        return "today"
    if delta == 1:
        return "yesterday"
    return "week" if delta < 7 else "earlier"


_STAMP = re.compile(r"\s+\d{4}-\d{2}-\d{2} \d{2}\.\d{2}(?: \(\d+\))?$")


def shown_title(name: str) -> str:
    """A recording's name without the date and time its file was named
    with ("Evening News 2026-11-17 21.00" -> "Evening News"): its card says
    when on its line."""
    name = str(name or "")
    short = _STAMP.sub("", name).strip()
    return short or name


def _num(v: Any) -> float:
    try:
        return max(0.0, float(v or 0))
    except (TypeError, ValueError):
        return 0.0


def length_of(probed: float = 0.0, played: float = 0.0, job: dict | None = None) -> float:
    """A recording's length in seconds: what the player says of the file, else
    the length the player found, else what its job ran for (a programme's
    own times first); 0 when nothing says."""
    for v in (probed, played):
        if _num(v) > 0:
            return _num(v)
    if job:
        for a, b in (("prog_start", "prog_stop"), ("start", "stop")):
            start, stop = _num(job.get(a)), _num(job.get(b))
            if start and stop > start:
                return stop - start
    return 0.0


# -- a frame and the length, off the window's thread ----------------------------------

def frame_path(thumbs_dir: str, path: str) -> str:
    """Where a recording's frame is kept: Local files' name for the same
    file, so one grabbed there serves here too."""
    return os.path.join(thumbs_dir, hashlib.sha1(path.encode("utf-8", "surrogatepass")).hexdigest() + ".jpg")


def length_path(thumbs_dir: str, path: str) -> str:
    return os.path.splitext(frame_path(thumbs_dir, path))[0] + ".len"


def seek_for(length: float) -> float:
    """Where its frame is taken: a tenth of the way in (past the padding
    and a channel's trailers), at least a few seconds in, never past the
    middle; two minutes in when its length is not known."""
    if length <= 0:
        return 120.0
    return round(min(length / 2, max(3.0, length * 0.1)), 1)


@dataclass(frozen=True)
class Probe:
    """What was found of a recording: its frame's file ("" for none) and
    its length in seconds (0: not known)."""
    frame: str = ""
    length: float = 0.0


def known_length(thumbs_dir: str, path: str) -> float:
    """The length kept beside a recording's frame by an earlier probe (0:
    none yet) - a few bytes read, the file itself not opened."""
    return _read_length(length_path(thumbs_dir, path))


def _read_length(p: str) -> float:
    try:
        with open(p, encoding="utf-8") as fh:
            return _num(fh.read().strip())
    except (OSError, ValueError):
        return 0.0


def _write_length(p: str, length: float) -> None:
    try:
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(f"{length:.1f}")
    except OSError:
        pass


def probe(thumbs_dir: str, path: str) -> Probe:
    """A recording's frame and length (on a worker): kept ones read back,
    else the player asked how long the file is and for the frame a tenth of
    the way in (a short one from its start), both kept for next time."""
    from . import own_convert
    os.makedirs(thumbs_dir, exist_ok=True)
    fp, lp = frame_path(thumbs_dir, path), length_path(thumbs_dir, path)
    length = _read_length(lp)
    if _made(fp) and length > 0:
        return Probe(fp, length)
    if length <= 0:
        length = _num(own_convert.duration(path))
        if length > 0:
            _write_length(lp, length)
    have = _made(fp) or any(own_convert.picture_file(path, at, FRAME_W, fp)
                            for at in (seek_for(length), 1.0))
    return Probe(fp if have else "", length)


def kept_frame(thumbs_dir: str, path: str, changed: float) -> str:
    """The frame kept of a recording last written at *changed*; "" for none,
    or one older than the file: another recording had the name then."""
    fp = frame_path(thumbs_dir, path)
    try:
        st = os.stat(fp)
    except OSError:
        return ""
    return fp if st.st_size > 0 and st.st_mtime >= changed else ""


def fresh_frame(thumbs_dir: str, path: str, changed: float) -> str:
    """(on a worker) ``kept_frame``, else made as ``probe`` does; "" when
    none could be had."""
    have = kept_frame(thumbs_dir, path, changed)
    if have:
        return have
    if _made(frame_path(thumbs_dir, path)):
        forget(thumbs_dir, path)
    return probe(thumbs_dir, path).frame


def forget(thumbs_dir: str, path: str) -> None:
    """What is kept of a recording that is deleted: its frame, its length
    and its timeline's pictures."""
    fp = frame_path(thumbs_dir, path)
    stem = os.path.splitext(fp)[0]
    for p in (fp, stem + ".len", *glob.glob(glob.escape(stem) + "-t*.jpg")):
        try:
            os.remove(p)
        except OSError:
            pass


def grab(thumbs_dir: str, path: str) -> str:
    """The frame a video of Local files is shown by (on a worker): the kept
    one, else the one two minutes in, or at the start of one that is
    shorter. "" when none could be had."""
    from . import own_convert
    os.makedirs(thumbs_dir, exist_ok=True)
    fp = frame_path(thumbs_dir, path)
    if _made(fp):
        return fp
    length = _num(own_convert.duration(path))
    first = 1.0 if 0 < length <= 120.0 else 120.0
    return fp if any(own_convert.picture_file(path, at, FRAME_W, fp)
                     for at in dict.fromkeys((first, 1.0))) else ""


def _made(p: str) -> bool:
    try:
        return os.path.getsize(p) > 0
    except OSError:
        return False


def thumb_path(thumbs_dir: str, path: str, secs: float) -> str:
    """Where the frame at *secs* of a recording is kept for its timeline:
    beside its own frame, the second in its name."""
    return os.path.splitext(frame_path(thumbs_dir, path))[0] + f"-t{int(max(0.0, secs))}.jpg"


def thumb_at(thumbs_dir: str, path: str, secs: float) -> str:
    """The frame at *secs* of a recording, small, for the picture on its
    timeline (media/thumbs.py; on a worker): one kept read back, else taken
    by the player and kept. "" when none could be had."""
    if not path or secs < 0:
        return ""
    os.makedirs(thumbs_dir, exist_ok=True)
    from . import own_convert
    out = thumb_path(thumbs_dir, path, secs)
    return out if _made(out) or own_convert.picture_file(path, secs, THUMB_W, out) else ""


# -- watched marks ------------------------------------------------------------------

class WatchedMarks:
    """The recordings watched to their end (or marked so), by file: the
    profile's own ``rec_watched`` - {path: when} - read once and written as
    it changes."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._marks: dict[str, int] | None = None

    def _all(self) -> dict[str, int]:
        if self._marks is None:
            self._marks = parse(self._settings.value(WATCHED_KEY, ""))
        return self._marks

    def reload(self) -> None:
        """Read again (another profile in use)."""
        self._marks = None

    def has(self, path: str) -> bool:
        return bool(path) and path in self._all()

    def mark(self, path: str, when: float | None = None) -> None:
        if not path:
            return
        marks = self._all()
        marks[path] = int(time.time() if when is None else when)
        self._save(bounded(marks))

    def unmark(self, path: str) -> None:
        marks = self._all()
        if marks.pop(path, None) is not None:
            self._save(marks)

    def moved(self, old: str, new: str) -> None:
        """A recording renamed or moved: its mark goes with it."""
        marks = self._all()
        when = marks.pop(old, None)
        if when is not None:
            marks[new] = when
            self._save(marks)

    def _save(self, marks: dict[str, int]) -> None:
        self._marks = marks
        self._settings.setValue(WATCHED_KEY, json.dumps(marks, sort_keys=True))


def _watched_keys(settings: Any) -> list[str]:
    """Every profile's own watched marks' key in the settings file as it is
    (core/profiles.raw), and the one from before profiles."""
    from . import profiles
    raw = profiles.raw(settings)
    try:
        keys = [str(k) for k in raw.allKeys()]
    except Exception:
        keys = []
    out = [k for k in keys if k == WATCHED_KEY or (
        k.endswith("/" + WATCHED_KEY) and (profiles.split_key(k) or ("", ""))[1] == WATCHED_KEY)]
    return sorted(set(out))


def watched_anywhere(settings: Any) -> set[str]:
    """The recordings any profile watched (a series rule's retention deletes
    a watched one before one nobody watched yet)."""
    from . import profiles
    raw = profiles.raw(settings)
    out: set[str] = set()
    for key in _watched_keys(settings):
        out.update(parse(raw.value(key, "")))
    return out


def unmark_everywhere(settings: Any, paths: Iterable[str]) -> None:
    """Deleted recordings *paths* out of every profile's watched marks."""
    from . import profiles
    gone = set(paths)
    if not gone:
        return
    raw = profiles.raw(settings)
    for key in _watched_keys(settings):
        marks = parse(raw.value(key, ""))
        kept = {p: w for p, w in marks.items() if p not in gone}
        if len(kept) != len(marks):
            raw.setValue(key, json.dumps(kept, sort_keys=True))


def parse(raw: Any) -> dict[str, int]:
    """The marks as kept, anything malformed left out."""
    try:
        data = json.loads(raw) if isinstance(raw, str) and raw else raw
    except (ValueError, RecursionError):
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, int] = {}
    for k, v in data.items():
        try:
            out[str(k)] = int(v)
        except (TypeError, ValueError, OverflowError):
            continue
    return out


def bounded(marks: dict[str, int], cap: int = WATCHED_MAX) -> dict[str, int]:
    """At most *cap* marks, the newest kept."""
    if len(marks) <= cap:
        return marks
    keep = sorted(marks.items(), key=lambda kv: kv[1], reverse=True)[:cap]
    return dict(keep)


# -- the order picked -------------------------------------------------------------------

#: The orders Recordings can be in, the first the default: the newest first,
#: the oldest first, by name, under their channels, the longest, the largest.
NEWEST, OLDEST, NAME, CHANNEL, LONGEST, LARGEST = (
    "newest", "oldest", "name", "channel", "longest", "largest")
ORDERS = (NEWEST, OLDEST, NAME, CHANNEL, LONGEST, LARGEST)
ORDER_KEY, UNWATCHED_KEY = "rec_sort", "rec_unwatched_only"

#: A group's key for the recordings under one channel ("": none said).
BY_CHANNEL = "channel"

Group = tuple[tuple[Any, ...] | None, list[dict]]


def order_of(settings: Settings) -> str:
    order = str(settings.value(ORDER_KEY, NEWEST) or NEWEST)
    return order if order in ORDERS else NEWEST


def unwatched_only(settings: Settings) -> bool:
    return str(settings.value(UNWATCHED_KEY, "false")).lower() in ("true", "1")


def _added(f: dict) -> float:
    return _num(f.get("added"))


def _fold(text: Any) -> str:
    return str(text or "").casefold()


def _path_of(f: dict) -> str:
    return str(f.get("_path") or "")


def arrange(files: Iterable[dict], order: str, now: Any, week_start: int = 0,
            length: Callable[[str], float] | None = None,
            watched: Callable[[str], bool] | None = None,
            only_unwatched: bool = False,
            path_of: Callable[[dict], str] = _path_of) -> list[Group]:
    """*files* (Recordings' rows) in *order*, as groups (key, rows): the
    newest or the oldest first under their days (``day_group``'s keys;
    one that does not say when last), under their channels ((BY_CHANNEL,
    name), A-Z, the newest first in each; none said last), else one group
    (None) - by name, the longest (*length(path)*, unknown last) or the
    largest first. *only_unwatched*: what *watched(path)* says was
    watched left out. *path_of*: what names a row to *length* and
    *watched* - its file (``_path``); a home server's recording its key."""
    rows = [f for f in files if isinstance(f, dict)]
    if only_unwatched and watched is not None:
        rows = [f for f in rows if not watched(path_of(f))]
    newest = sorted(rows, key=_added, reverse=True)
    if order in (NEWEST, OLDEST):
        ordered = newest if order == NEWEST else sorted(rows, key=_added)
        groups: dict[tuple[Any, ...], list[dict]] = {}
        for f in ordered:
            groups.setdefault(day_group(_added(f), now, week_start), []).append(f)
        tail = groups.pop((EARLIER,), None)
        out: list[Group] = list(groups.items())
        if tail:
            out.append(((EARLIER,), tail))
        return out
    if order == CHANNEL:
        chans: dict[str, list[dict]] = {}
        for f in newest:
            chans.setdefault(str(f.get("_channel") or "").strip(), []).append(f)
        names = sorted((n for n in chans if n), key=_fold)
        if "" in chans:
            names.append("")
        return [((BY_CHANNEL, n), chans[n]) for n in names]
    if order == NAME:
        return [(None, sorted(rows, key=lambda f: (_fold(f.get("name")), -_added(f))))]
    if order == LONGEST:
        def long_key(f: dict) -> tuple[int, float, float]:
            n = length(path_of(f)) if length is not None else 0.0
            return (0 if n > 0 else 1, -n, -_added(f))
        return [(None, sorted(rows, key=long_key))]
    if order == LARGEST:
        return [(None, sorted(rows, key=lambda f: (-_num(f.get("_size")), -_added(f))))]
    return [(None, newest)]
