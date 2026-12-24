"""XMLTV guide: download, disk cache, and in-memory index for EPG lookups."""

from __future__ import annotations

import codecs
import gzip
import hashlib
import io
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ET
import zlib
from array import array
from bisect import bisect_left, bisect_right
from collections.abc import Container, Mapping
from datetime import date, datetime
from itertools import chain
from pathlib import Path
from typing import Any, Callable
from xml.parsers import expat

from ..core import app_folders, safe_xml, tagless
from ..core.log import log
from ..core.source_files import file_part
from . import epg_meta
from .client import XtreamClient


# The guide's index on disk (index_blob): bump to invalidate every index
# after a schema change. v2: compact column storage (arrays + deduped
# strings) instead of one dict per programme - a ~260 MB guide used to cost
# ~1 GB of RAM. v3: channels in pieces. v4: a plain format of its own, no
# pickle - v1 to v3 were pickles, and are never read now (a cache miss).
# v5: titles and descriptions without the HTML a provider copied in.
# v6: each programme's facts too (providers/epg_meta.py: categories,
# episode, new and repeat marks) - a v5 index reads as none, and the guide
# kept beside it is parsed again once, its new index written.
_INDEX_MAGIC = b"dpIPTVgi"
# v7: the episode title travels in the same pooled facts as its number.
_INDEX_VERSION = 7
#: magic, version, the size of a time and of a text's number, then how many
#: channels, names, texts and programmes, and the bytes the texts take.
_HEAD = struct.Struct("<8sHBBIIIQQ")
_TIME_SIZE, _REF_SIZE = 8, 4
#: A text's number in the index: an unsigned 32-bit array, whichever of
#: array's codes is that on this machine.
_REF = next(code for code in "IL" if array(code).itemsize == _REF_SIZE)
#: What an index header may say before it is no index the app wrote: more
#: than any guide has.
_MOST_CHANNELS = 1 << 22
_MOST_TEXTS = 1 << 28
#: The most of one text carried from one slice to the next: a description
#: megabytes long is none (and carrying more would copy it over and over).
_LONGEST_TEXT = 1 << 20
#: Read a slice at a time, so the window runs between slices.
_READ_STEP = 1 << 20
_TEXTS_PER_SLICE = 4096
_INDEX_SUFFIX = ".idx"
#: The pickled index of an app up to 1.6.8, beside the guide: deleted.
_OLD_INDEX_SUFFIX = ".pkl"
#: Beside the guide too: its programmes with their descriptions a channel
#: at a time (providers/epg_texts.py), and that file while it is written.
TEXTS_SUFFIX = ".texts"
_TEXTS_PART = TEXTS_SUFFIX + ".part"

# The command line that makes the app a guide parser (see index_main).
INDEX_FLAG = "--epg-index"

# The guide parsers running now (XmltvGuide._parse_elsewhere): each is the
# app's own program, so one still parsing after the window closed held its
# file - and the Windows installer could not replace dopeiptv.exe. Ended as
# the app closes (stop_parsers); none starts after that.
_PARSERS: set[subprocess.Popen] = set()
_PARSERS_LOCK = threading.Lock()
_closing = False


def stop_parsers() -> int:
    """(the app closing) Every guide parser still running ended, and none
    started from now on; how many were ended."""
    global _closing
    with _PARSERS_LOCK:
        _closing = True
        running = list(_PARSERS)
    for proc in running:
        try:
            proc.kill()
        except OSError:
            pass
    if running:
        log.info("EPG: %d guide parser(s) ended as the app closes", len(running))
    return len(running)


def parsers_stopped() -> bool:
    """Whether the app is closing: a guide is not parsed any more."""
    return _closing

Schedule = tuple[array, array, tuple, tuple]
#: A schedule's programmes' facts, one packed text each in air order
#: (providers/epg_meta.pack) - "" for a programme that says none.
Facts = tuple[str, ...]

#: The most moved schedules kept (shifted): a playlist's +1, +2 channels.
SHIFTED_MAX = 512
_shifted: dict[tuple[int, int], Schedule] = {}
_shifted_lock = threading.Lock()


def shift_of(item: Mapping[str, Any]) -> int:
    """How far a row's channel airs after its guide (a playlist's
    tvg-shift, in seconds; providers/client.M3UClient), 0 for none."""
    try:
        value = int(item.get("tvg_shift") or 0)
    except (TypeError, ValueError):
        return 0
    return value if abs(value) <= 86400 else 0


def shifted(sched: Schedule | None, seconds: int) -> Schedule | None:
    """*sched* moved by *seconds* - the same object for the same schedule
    and shift while it is kept (SHIFTED_MAX), so a guide's programmes read
    once per minute are not copied each time."""
    if sched is None or not seconds:
        return sched
    key = (id(sched), seconds)
    with _shifted_lock:
        got = _shifted.get(key)
        if got is not None and got[2] is sched[2]:
            return got
    starts, stops, titles, descs = sched
    moved: Schedule = (array(starts.typecode, (s + seconds for s in starts)),
                       array(stops.typecode, (s + seconds for s in stops)), titles, descs)
    with _shifted_lock:
        if len(_shifted) >= SHIFTED_MAX:
            _shifted.clear()
        _shifted[key] = moved
    return moved

# zlib's one-shot calls hold the interpreter for their whole run -
# unpacking a 140 MB guide in one call stopped the window, and the player's
# frames with it, for 0.8 s. Fed a slice at a time, the window runs between
# slices.
_ZLIB_STEP = 1 << 18
# What one unpacking call may give at most, so a slice of a gzip bomb never
# turns into hundreds of MB at once.
_ZLIB_OUT = 1 << 22

#: The most a guide's download may be, and the most a gzipped guide may
#: unpack to. A real XMLTV guide is tens of MB up to a few hundred unpacked
#: (the largest seen ~260 MB), so neither is ever met by one - only by an
#: answer that never ends or a gzip bomb, which would fill the memory. The
#: two are equal: a guide downloaded plain is kept gzipped and read back.
GUIDE_DOWNLOAD_MAX = 2 << 30
GUIDE_UNPACKED_MAX = 2 << 30


class GuideTooLarge(ValueError):
    """A guide past GUIDE_DOWNLOAD_MAX or GUIDE_UNPACKED_MAX: not read further."""


def read_capped(r: Any, on_chunk: Callable[[int], None] | None = None,
                limit: int | None = None) -> bytes:
    """A guide's answer read a chunk at a time, at most *limit* bytes
    (GUIDE_DOWNLOAD_MAX); *on_chunk* told the bytes so far. More - its
    Content-Length says so, or it keeps coming - is refused (GuideTooLarge),
    logged, its connection closed."""
    limit = GUIDE_DOWNLOAD_MAX if limit is None else limit
    try:
        said = int(r.headers.get("content-length") or 0)
    except (AttributeError, TypeError, ValueError):
        said = 0
    chunks: list[bytes] = []
    received = 0
    if said <= limit:
        for chunk in r.iter_content(64 * 1024):
            received += len(chunk)
            if received > limit:
                break
            chunks.append(chunk)
            if on_chunk is not None:
                on_chunk(received)
    if said > limit or received > limit:
        close = getattr(r, "close", None)
        if callable(close):
            close()
        log.warning("EPG: the guide is larger than %d MB (GUIDE_DOWNLOAD_MAX) - not read "
                    "further; no real guide is this large", limit >> 20)
        raise GuideTooLarge(f"the guide is larger than {limit >> 20} MB")
    return b"".join(chunks)


def gzip_gently(data: bytes, level: int = 5) -> bytes:
    """gzip.compress(), a slice at a time."""
    return _gzip_parts([data], level)


def _gzip_parts(parts: list[bytes], level: int = 5) -> bytes:
    """*parts* one after another as one gzip file, a slice at a time - never
    joined into one piece first."""
    c = zlib.compressobj(level, zlib.DEFLATED, 31)
    out: list[bytes] = []
    for part in parts:
        view = memoryview(part)
        out += [c.compress(view[i:i + _ZLIB_STEP]) for i in range(0, len(view), _ZLIB_STEP)]
    out.append(c.flush())
    return b"".join(out)


def gunzip_gently(data: bytes, limit: int | None = None) -> bytes:
    """gzip.decompress(), a slice at a time, every member of the stream.
    Raises zlib.error on damaged or cut-short data, GuideTooLarge (logged)
    past *limit* bytes unpacked (GUIDE_UNPACKED_MAX)."""
    limit = GUIDE_UNPACKED_MAX if limit is None else limit
    out: list[bytes] = []
    size = 0
    view = memoryview(data)
    while len(view):
        d = zlib.decompressobj(31)
        pos = 0
        while not d.eof:
            if d.unconsumed_tail:
                piece = d.decompress(d.unconsumed_tail, _ZLIB_OUT)
            else:
                if pos >= len(view):
                    raise zlib.error("compressed data ends early")
                piece = d.decompress(view[pos:pos + _ZLIB_STEP], _ZLIB_OUT)
                pos += _ZLIB_STEP
            size += len(piece)
            if size > limit:
                log.warning("EPG: a gzipped guide unpacks to more than %d MB "
                            "(GUIDE_UNPACKED_MAX) - refused; no real guide is this large",
                            limit >> 20)
                raise GuideTooLarge(f"the guide unpacks to more than {limit >> 20} MB")
            out.append(piece)
        rest = d.unused_data + bytes(view[pos:])
        if rest[:2] != b"\x1f\x8b":
            break           # padding after the last member
        view = memoryview(rest)
    return b"".join(out)


def split_guide_urls(text: str | None) -> list[str]:
    """Several guide addresses in one field: one a line, or separated by
    commas or spaces before the next http(s)://. A comma inside one
    address (a query) stays."""
    t = (text or "").strip()
    if not t:
        return []
    # A run of separators tried from its start only: linear on a long one.
    return [u.strip() for u in re.split(r"(?<![\s,;|])[\s,;|]++(?=https?://)", t) if u.strip()]


def _tv_body(data: bytes) -> bytes:
    """What is inside a guide's <tv ...> ... </tv>: its channels and
    programmes, to sit beside another guide's."""
    start = data.find(b"<tv")
    if start < 0:
        raise ValueError("not an XMLTV guide")
    open_end = data.find(b">", start)
    end = data.rfind(b"</tv>")
    if open_end < 0:
        raise ValueError("not an XMLTV guide")
    if data[open_end - 1:open_end] == b"/":
        return b""
    return data[open_end + 1:end if end > open_end else len(data)]


def _tv_part(data: bytes) -> bytes:
    """A whole guide's channels and programmes (_tv_body) as UTF-8, to sit
    under one <tv> with another's. ValueError, or the parser's own error,
    for a guide no parser reads on its own - cut short, broken, a DTD of
    its own: put beside a good one it made both unreadable."""
    refuse_entities(data)
    parser = expat.ParserCreate()
    guide = _GuideInput(data)           # the bytes the parse will see
    while piece := guide.read(1 << 16):
        parser.Parse(piece, False)
    parser.Parse(b"", True)
    if data.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\0" in data[:4]:
        encoding = "utf-16-be" if data.startswith((b"\xfe\xff", b"\0")) else "utf-16-le"
        data = data.decode(encoding).encode("utf-8")
    else:
        encoding = safe_xml.declared_encoding(data[:512]) or "utf-8"
        if safe_xml.slow_codec(encoding):
            raise ValueError("no guide is written in this encoding")
        if codecs.lookup(encoding).name not in ("utf-8", "ascii"):
            data = data.decode(encoding).encode("utf-8")
    return _tv_body(data)


def normalize_name(s: str | None) -> str:
    """Normalize a channel name for fuzzy matching ("SE: SVT 1 HD" -> "svt1hd")."""
    return "".join(c for c in (s or "").lower() if c.isalnum())


def channel_key(item: Mapping[str, Any], ids: Container[str],
                by_name: Mapping[str, str]) -> str | None:
    """The guide's channel of *item* (a list's row): its epg_channel_id when
    the guide has that channel (*ids*), else the one its name's normalised
    form names - None without either. XmltvGuide.schedule's rule, and the
    rule a guide's texts on disk find a row's by (providers/epg_texts.py)."""
    cid = (item.get("epg_channel_id") or "").strip().lower()
    if cid in ids:
        return cid
    named = by_name.get(normalize_name(item.get("name")))
    return named if named is not None and named in ids else None


def parse_xmltv_time(s: str | None) -> datetime | None:
    """Parse an XMLTV timestamp: YYYYMMDDHHMMSS [+-ZZZZ].

    The offset often comes without the space ("20260927200000+0200"); the
    strict format read that as no time at all, and a guide written that way
    came out empty. Seconds may be left out (twelve digits)."""
    s = (s or "").strip()
    if len(s) >= 12 and s[:12].isascii() and s[:12].isdigit() and not s[12:13].isdigit():
        s = s[:12] + "00" + s[12:]
    rest = s[14:].strip()
    try:
        dt = datetime.strptime(s[:14], "%Y%m%d%H%M%S")
        if rest.upper() in ("Z", "GMT", "UTC"):
            rest = "+0000"
        if rest:
            dt = dt.replace(tzinfo=datetime.strptime(rest, "%z").tzinfo)
        return dt.astimezone()
    except (ValueError, OverflowError, OSError):
        return None


_EPOCH_DAY = date(1970, 1, 1).toordinal()
_UTC_WORDS = ("Z", "GMT", "UTC")


def xmltv_moment(s: str | None) -> float | None:
    """parse_xmltv_time(*s*) as seconds since the epoch (its timestamp()),
    or None - the same answer for every *s*, without strptime for the form
    nearly every guide writes: fourteen digits and a numeric offset
    ("20260927200000 +0200"), read here with int() alone. strptime took
    three quarters of a big guide's parse (docs/PERFORMANCE.md). Anything
    else - no offset (local time), a day that is not there, a second 60, a
    year far from now - is parse_xmltv_time's to read."""
    t = (s or "").strip()
    head, rest = t[:14], t[14:].strip()
    if not (len(head) == 14 and head.isascii() and head.isdigit()):
        return _moment_slowly(s)
    if len(rest) == 5 and rest[0] in "+-" and rest[1:].isascii() and rest[1:].isdigit():
        oh, om = int(rest[1:3]), int(rest[3:5])
        if oh > 23 or om > 59:
            return _moment_slowly(s)
        offset = (oh * 3600 + om * 60) * (-1 if rest[0] == "-" else 1)
    elif rest.upper() in _UTC_WORDS:
        offset = 0
    else:
        return _moment_slowly(s)
    year, month, day = int(head[:4]), int(head[4:6]), int(head[6:8])
    hour, minute, second = int(head[8:10]), int(head[10:12]), int(head[12:14])
    # Years well inside what every platform's local time reads (Windows'
    # refuses a time before 1970): there the slow way could only agree.
    if not (1971 <= year <= 2899 and 1 <= month <= 12 and 1 <= day <= 31
            and hour <= 23 and minute <= 59 and second <= 59):
        return _moment_slowly(s)
    try:
        ordinal = date(year, month, day).toordinal()
    except ValueError:              # the 30th of February and the like
        return _moment_slowly(s)
    return float((ordinal - _EPOCH_DAY) * 86400 + hour * 3600 + minute * 60 + second - offset)


def _moment_slowly(s: str | None) -> float | None:
    dt = parse_xmltv_time(s)
    return None if dt is None else dt.timestamp()


def _epg_cache_dir() -> "Path":
    base = app_folders.cache()
    if not base:
        base = str(Path.home() / ".cache" / "dopeiptv")
    return Path(base)


def epg_cache_path(playlist_id: str | None) -> str:
    """Per-playlist file path for the cached XMLTV guide - in the cache
    folder whatever the id is (core/source_files.py)."""
    return str(_epg_cache_dir() / f"epg_{file_part(playlist_id or 'default')}.xml")


def _desktop_cache(path: Path, local_file: str) -> Path:
    """The desktop's local guide must never be the file server mode
    reads or writes. A new selection also starts with its own cache."""
    digest = hashlib.sha256(os.fsencode(path.name) + b"\0" + os.fsencode(local_file)).hexdigest()
    return path.with_name(f"localguide_{digest}.xml")


def desktop_cache_path(path: str, local_file: str) -> str:
    """Resolve the same guide cache for active and inactive desktop sources."""
    return str(_desktop_cache(Path(path), local_file)) if local_file else path


def _cache_key(path: str | Path) -> str:
    """Compare file-picker and cache names without probing a mapped drive."""
    return os.path.normcase(os.path.abspath(path)).casefold()


def prune_epg_caches(keep_ids, local_files: dict[str, str] | None = None) -> int:
    """Delete cached EPG guides (compressed XMLTV + parsed index) for
    playlists that no longer exist. Each playlist caches its whole guide -
    often hundreds of MB - under epg_<id>.xml, and removing a playlist never
    deleted its cache, so over time they pile up into gigabytes. Keeps the
    guides for *keep_ids* (plus the 'default' no-playlist cache); returns how
    many files were removed. Safe to call at startup."""
    d = _epg_cache_dir()
    if not d.exists():
        return 0
    keep = {file_part(i) for i in keep_ids if i} | {"default"}
    protected = {_cache_key(p) for p in (local_files or {}).values() if p}
    removed = 0
    if local_files is not None:
        selected = {_desktop_cache(Path(epg_cache_path(pid)), path).name
                    for pid, path in local_files.items() if path}
        for f in d.glob("localguide_*.xml*"):
            match = re.fullmatch(r"(localguide_[0-9a-f]{64}\.xml)(?:\.idx|\.pkl|\.texts)?", f.name)
            if match and match[1] not in selected and _cache_key(f) not in protected:
                try:
                    f.unlink()
                    removed += 1
                except OSError:
                    pass
    for f in d.glob("epg_*.xml*"):
        if _cache_key(f) in protected:
            continue
        name = f.name[4:]  # drop the "epg_" prefix
        for suffix in (".xml" + _INDEX_SUFFIX, ".xml" + _OLD_INDEX_SUFFIX, ".xml" + _TEXTS_PART,
                       ".xml" + TEXTS_SUFFIX, ".xml"):
            if name.endswith(suffix):
                pid = name[:-len(suffix)]
                break
        else:
            continue
        if pid not in keep:
            try:
                f.unlink()
                removed += 1
            except OSError:
                pass
    # The provider's lists, kept here too (make_client): the folder with a
    # file per list, and the single file older versions wrote.
    for f in d.glob("lists_*"):
        prefix = _cache_key(f) + os.sep
        if any(p.startswith(prefix) for p in protected):
            continue
        for suffix in (".json", ".d"):
            if f.name.endswith(suffix):
                pid = f.name[len("lists_"):-len(suffix)]
                break
        else:
            continue
        if pid not in keep:
            try:
                if f.is_dir():
                    shutil.rmtree(f)
                else:
                    f.unlink()
                removed += 1
            except OSError:
                pass
    return removed


def refuse_entities(data: bytes) -> None:
    """Raise ValueError when a guide declares a DTD of its own - where
    entities are declared, a "billion laughs" bomb that balloons memory in
    the parse. Expat reads the prolog up to the root element, however long
    it is (core/safe_xml.py, the check every XML from outside takes). Real
    XMLTV carries at most <!DOCTYPE tv SYSTEM "xmltv.dtd">, with no internal
    subset, which is left to parse; a document that is no XML is left to the
    parse to refuse."""
    safe_xml.refuse_dtd(data, "XMLTV")


# Literal C0 bytes XML 1.0 forbids. Keep tabs, line feeds and carriage
# returns. A space cannot join two halves of a name or a UTF-8 character.
_CONTROLS = bytes(i if i >= 32 or i in (9, 10, 13) else 32 for i in range(256))
_BAD_CONTROLS = re.compile(rb"[\x00-\x08\x0b\x0c\x0e-\x1f]++")
# Only comments, CDATA, processing instructions and declarations can
# contain a literal '<'. Skip entire stretches of ordinary tags at once.
_SPECIAL = re.compile(rb"<[!?]")
# Look for a tag's closing '>' outside quoted attributes. Match only
# from a known '<' to the next control, never across the whole guide.
_TAG_END = re.compile(rb"""(?:[^>"']++|"[^"]*+"|'[^']*+')*+>""")


class _GuideInput(io.BytesIO):
    """Filter the slices ElementTree reads, never a second guide-sized copy.

    A backspace copied into one description (even an expired programme)
    would otherwise discard the whole guide. UTF-16 and UTF-32 have a BOM
    or zero bytes in the first code units: leave them to the XML parser.
    """

    def __init__(self, data: bytes) -> None:
        super().__init__(data)
        self._data = data
        self._checked = 0
        self._wide = data.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\0" in data[:4]
        self._check = safe_xml.Prolog("XMLTV")

    def _check_text(self, start: int, stop: int) -> None:
        # Never turn a broken tag into valid markup, merge channel IDs,
        # or mend an XML declaration. Only examine slices with controls.
        # Walk forward once, even across read boundaries. Inside CDATA
        # and comments '<' is text: skip to the actual terminator, which
        # may be several controls or several reads ahead.
        data = self._data
        for bad in _BAD_CONTROLS.finditer(data, start, stop):
            while self._checked <= bad.start():
                special = _SPECIAL.search(data, self._checked, bad.start())
                if special is None:
                    left = data.rfind(b"<", self._checked, bad.start())
                    if left >= 0 and not _TAG_END.match(data, left, bad.start()):
                        raise ET.ParseError("invalid control character in XMLTV markup")
                    self._checked = bad.end()
                    break
                left = special.start()
                if data.startswith((b"<![CDATA[", b"<!--"), left):
                    comment = data.startswith(b"<!--", left)
                    end = data.find(b"-->" if comment else b"]]>", left + (4 if comment else 9))
                    if end < 0:
                        raise ET.ParseError("unterminated XMLTV comment or CDATA")
                    self._checked = end + 3
                elif data.startswith(b"<?", left):
                    end = data.find(b"?>", left + 2, bad.start())
                    if end < 0:
                        raise ET.ParseError("invalid control character in XMLTV instruction")
                    self._checked = end + 2
                else:
                    tag = _TAG_END.match(data, left, bad.start())
                    if tag is None:
                        raise ET.ParseError("invalid control character in XMLTV markup")
                    self._checked = tag.end()

    def read(self, size: int | None = -1) -> bytes:
        part = super().read(size)
        if not self._wide:
            clean = part.translate(_CONTROLS)
            if clean != part:
                self._check_text(self.tell() - len(part), self.tell())
                part = clean
        # Check exactly the bytes the parser sees, including long prologs.
        if not self._check.done:
            self._check.feed(part, final=not part)
        return part


def parse_xmltv(data: bytes, keep_past_days: int
                ) -> tuple[dict[str, Schedule], dict[str, str]]:
    """XMLTV (plain or gzipped) -> (schedules by channel id, channel id by
    normalised display name)."""
    by_id, by_name, _meta = parse_xmltv_full(data, keep_past_days)
    return by_id, by_name


#: A programme the guide gave no stop, until its channel is read; and how
#: long one runs at most where the next one is further off (the guide's
#: lookups take no programme as longer than a day).
_NO_STOP = -1
_LONGEST = 86400


def _ended(rows: list[tuple], cutoff: float) -> list[tuple]:
    """A channel's programmes in air order, those without a stop ended by
    the next that begins later. The last one, which nothing ends, and what
    ended before *cutoff* are left out."""
    out: list[tuple] = []
    later: int | None = None        # the first start after this one's
    ahead: int | None = None        # the start last seen
    for row in reversed(rows):
        if ahead is not None and ahead > row[0]:
            later = ahead
        ahead = row[0]
        if row[1] == _NO_STOP:
            if later is None:
                continue
            row = (row[0], min(later, row[0] + _LONGEST), *row[2:])
        if row[1] > cutoff:
            out.append(row)
    out.reverse()
    return out


def parse_xmltv_full(data: bytes, keep_past_days: int
                     ) -> tuple[dict[str, Schedule], dict[str, str], dict[str, Facts]]:
    """XMLTV (plain or gzipped) -> (schedules by channel id, channel id by
    normalised display name, each schedule's programmes' facts by channel
    id - providers/epg_meta.py: categories, episode, new and repeat marks;
    a channel none of whose programmes says any has none)."""
    # Many EPG URLs serve gzipped XMLTV (.xml.gz); requests doesn't
    # transparently decompress a gzip *body* (only transfer-encoding), so
    # detect the gzip magic and inflate it ourselves.
    if data[:2] == b"\x1f\x8b":
        try:
            data = gunzip_gently(data)
        except zlib.error:
            pass
    # Validate the original prolog first. _GuideInput also checks the
    # exact bytes given to ElementTree after repairing text controls.
    refuse_entities(data)
    cutoff = (datetime.now().astimezone().timestamp()
              - keep_past_days * 86400)
    rows: dict[str, list[tuple]] = {}
    by_name: dict[str, str] = {}
    seen: set[tuple] = set()
    endless: set[str] = set()       # channels with a programme without a stop
    # Guides repeat the same titles and descriptions endlessly (reruns,
    # daily shows, episode blurbs); keeping one str object per unique
    # text instead of one per programme cuts the string heap by well
    # over half - and the index on disk keeps each text once too.
    # A text is made plain once - HTML a provider copied in from a web page
    # dropped (tagless.plain) - and the plain one kept for every rerun.
    text_pool: dict[str, str] = {}
    # A programme's facts likewise: one text for every programme alike.
    fact_pool: dict[str, str] = {}

    def pooled(s: str) -> str:
        got = text_pool.get(s)
        if got is None:
            got = text_pool[s] = tagless.plain(s)
        return got

    for _, el in ET.iterparse(_GuideInput(data)):
        if el.tag == "channel":
            cid = (el.get("id") or "").strip().lower()
            if cid:
                for dn in el.findall("display-name"):
                    name = normalize_name(dn.text)
                    if name:
                        by_name.setdefault(name, cid)
            el.clear()
        elif el.tag == "programme":
            cid = (el.get("channel") or "").strip().lower()
            start = xmltv_moment(el.get("start"))
            stop = xmltv_moment(el.get("stop"))
            if start is not None and not (el.get("stop") or "").strip():
                # A stop is optional: the channel's next programme ends this
                # one (_ended, once they are all read).
                stop, open_ended = start + _LONGEST, True
            else:
                open_ended = False
            if cid and start is not None and stop is not None and stop > cutoff:
                # Its first title and description, as findtext had them,
                # and its facts - its children gone through once.
                title_el = el.find("title")
                title = pooled(((title_el.text if title_el is not None else "") or "").strip())
                dedup_key = (cid, int(start), title.lower())
                if dedup_key not in seen:
                    seen.add(dedup_key)
                    if open_ended:
                        endless.add(cid)
                    desc_el = el.find("desc")
                    facts = epg_meta.from_element(el, title)
                    rows.setdefault(cid, []).append((
                        int(start),
                        _NO_STOP if open_ended else int(stop),
                        title,
                        pooled(((desc_el.text if desc_el is not None else "") or "").strip()),
                        fact_pool.setdefault(facts, facts),
                    ))
            el.clear()
    seen.clear()
    text_pool.clear()
    fact_pool.clear()
    by_id: dict[str, Schedule] = {}
    meta: dict[str, Facts] = {}
    for cid, lst in rows.items():
        lst.sort(key=lambda r: r[0])
        if cid in endless:
            lst = _ended(lst, cutoff)
            if not lst:
                continue
        by_id[cid] = (array("q", (r[0] for r in lst)),
                      array("q", (r[1] for r in lst)),
                      tuple(r[2] for r in lst),
                      tuple(r[3] for r in lst))
        if any(r[4] for r in lst):
            meta[cid] = tuple(r[4] for r in lst)
    return by_id, by_name, meta


def _little(a: array) -> bytes:
    """*a*'s bytes in little-endian order, the index's on every machine."""
    if sys.byteorder == "big":
        a = array(a.typecode, a)
        a.byteswap()
    return a.tobytes()


def _encoded(words: list[str]) -> bytes:
    """Texts as the index keeps them: UTF-8, each ended by a NUL (XML has
    none; one that came another way is kept as U+FFFD)."""
    if not words:
        return b""
    text = "\x00".join(words) + "\x00"
    if text.count("\x00") != len(words):
        text = "".join(w.replace("\x00", "\ufffd") + "\x00" for w in words)
    return text.encode("utf-8", "surrogatepass")


def index_blob(by_id: dict[str, Schedule], by_name: dict[str, str],
               meta: Mapping[str, Facts] | None = None) -> bytes:
    """The index as stored next to the cached guide, gzipped - plain data
    with no code path at all, read back by read_index_blob:

    - a header (_HEAD): _INDEX_MAGIC, _INDEX_VERSION, the sizes of a time
      (8 bytes) and of a text's number (4), and how many channels, names,
      texts and programmes it holds and how many bytes its texts take;
    - every text once, numbered in order (a title shared by channels stays
      one text after loading), UTF-8, each ended by a NUL;
    - the names as pairs of text numbers (name, channel id);
    - the channel table: each channel's id's text number and how many
      programmes it has;
    - for each channel in that order: its starts and its stops (signed
      64-bit), its titles', its descriptions' and its facts' text numbers
      (unsigned 32-bit; *meta*, "" for a channel it has none of) - each an
      array's bytes, little-endian."""
    meta = meta or {}
    schedules = by_id.values()
    facts = {cid: f for cid, f in meta.items()
             if cid in by_id and len(f) == len(by_id[cid][0])}
    words = list(dict.fromkeys(chain(
        chain.from_iterable(by_name.items()), by_id,
        chain.from_iterable(s[2] for s in schedules), chain.from_iterable(s[3] for s in schedules),
        chain.from_iterable(facts.values()), ("",))))
    number = {w: i for i, w in enumerate(words)}.__getitem__
    nothing = array(_REF, [number("")])
    names = array(_REF, map(number, chain.from_iterable(by_name.items())))
    table = array(_REF)
    blocks: list[bytes] = []
    programmes = 0
    for cid, (starts, stops, titles, descs) in by_id.items():
        table.append(number(cid))
        table.append(len(starts))
        programmes += len(starts)
        own = facts.get(cid)
        blocks += (_little(starts), _little(stops),
                   _little(array(_REF, map(number, titles))), _little(array(_REF, map(number, descs))),
                   _little(array(_REF, map(number, own)) if own is not None
                           else nothing * len(starts)))
    encoded = [_encoded(words[i:i + _TEXTS_PER_SLICE])
               for i in range(0, len(words), _TEXTS_PER_SLICE)]
    head = _HEAD.pack(_INDEX_MAGIC, _INDEX_VERSION, _TIME_SIZE, _REF_SIZE, len(by_id),
                      len(by_name), len(words), programmes, sum(map(len, encoded)))
    return _gzip_parts([head, *encoded, _little(names), _little(table), *blocks])


class _IndexEnds(ValueError):
    """The index ends before what its header says it holds, or holds what
    no index the app wrote does."""


def _take(f: Any, size: int) -> bytes:
    """Exactly *size* bytes of *f*, read a slice at a time - a size a
    header says is never set aside before the bytes are there."""
    parts: list[bytes] = []
    while size > 0:
        got = f.read(min(size, _READ_STEP))
        if not got:
            raise _IndexEnds("cut short")
        parts.append(got)
        size -= len(got)
    return parts[0] if len(parts) == 1 else b"".join(parts)


def _numbers(f: Any, code: str, count: int) -> array:
    """*count* numbers of array code *code*, little-endian, a slice at a time."""
    out = array(code)
    left = count * out.itemsize
    step = _READ_STEP - _READ_STEP % out.itemsize
    while left > 0:
        piece = _take(f, min(left, step))
        out.frombytes(piece)
        left -= len(piece)
    if sys.byteorder == "big":
        out.byteswap()
    return out


def _texts(f: Any, size: int) -> list[str]:
    """The index's texts: *size* bytes of NUL-ended UTF-8, decoded a slice
    at a time at a NUL (never inside a character)."""
    texts: list[str] = []
    rest = b""
    while size > 0:
        piece = _take(f, min(size, _READ_STEP))
        size -= len(piece)
        piece = rest + piece
        cut = piece.rfind(b"\x00") + 1
        if cut:
            texts += piece[:cut - 1].decode("utf-8", "surrogatepass").split("\x00")
        rest = piece[cut:]
        if len(rest) > _LONGEST_TEXT:
            raise _IndexEnds("a text longer than any")
    if rest:
        raise _IndexEnds("a text not ended")
    return texts


def _read_index(f: Any) -> tuple[dict[str, Schedule], dict[str, str], dict[str, Facts]] | None:
    magic, version, time_size, ref_size, channels, names, count, programmes, text_bytes = (
        _HEAD.unpack(_take(f, _HEAD.size)))
    if (magic, version, time_size, ref_size) != (_INDEX_MAGIC, _INDEX_VERSION, _TIME_SIZE,
                                                 _REF_SIZE):
        return None             # an older app's index (a pickle, v4, v5), or none at all
    if (channels > _MOST_CHANNELS or names > _MOST_CHANNELS or count > _MOST_TEXTS
            or text_bytes > GUIDE_UNPACKED_MAX
            or programmes * (2 * _TIME_SIZE + 3 * _REF_SIZE) > GUIDE_UNPACKED_MAX):
        return None
    texts = _texts(f, text_bytes)
    if len(texts) != count:
        return None
    text = texts.__getitem__        # a number past the texts: IndexError, no index
    pairs = _numbers(f, _REF, 2 * names)
    by_name = dict(zip(map(text, pairs[0::2]), map(text, pairs[1::2]), strict=True))
    table = _numbers(f, _REF, 2 * channels)
    if sum(table[1::2]) != programmes:
        return None
    by_id: dict[str, Schedule] = {}
    meta: dict[str, Facts] = {}
    for i in range(0, len(table), 2):
        n = table[i + 1]
        cid = text(table[i])
        by_id[cid] = (_numbers(f, "q", n), _numbers(f, "q", n),
                      tuple(map(text, _numbers(f, _REF, n))),
                      tuple(map(text, _numbers(f, _REF, n))))
        facts = tuple(map(text, _numbers(f, _REF, n)))
        if any(facts):
            meta[cid] = facts
    if len(by_id) != channels or len(by_name) != names:
        return None             # a channel or a name twice: no index of the app's
    return by_id, by_name, meta


def read_index_blob(data: bytes
                    ) -> tuple[dict[str, Schedule], dict[str, str]] | None:
    """(by_id, by_name) from index_blob()'s bytes - or None (read_index_full)."""
    got = read_index_full(data)
    return None if got is None else (got[0], got[1])


def read_index_full(data: bytes
                    ) -> tuple[dict[str, Schedule], dict[str, str], dict[str, Facts]] | None:
    """(by_id, by_name, facts) from index_blob()'s bytes - or None: damaged,
    from another schema version (an older app's pickle among them, never
    unpickled; an index before the facts were kept, so the guide is parsed
    again), or not an index at all. Plain data read into arrays and texts
    and checked against its header's sizes: nothing in it is run."""
    try:
        # Index files are gzip-compressed; a plain one (never the gzip
        # magic) reads as well. Unpacked as it is read, the whole of it
        # never sits in memory at once.
        f: io.BufferedIOBase = io.BytesIO(data)
        if data[:2] == b"\x1f\x8b":
            f = gzip.GzipFile(fileobj=f)
        got = _read_index(f)
        if got is None or f.read(1):    # the end of the file checks gzip's CRC too
            return None
        return got
    except Exception:
        # Any damage at all means "parse the XML again". Letting one
        # through (zlib.error, a bad gzip CRC, a text that is no UTF-8...)
        # failed the whole guide load instead, and on every start.
        return None


#: How far from a guide's end its closing </tv> is looked for (a comment or
#: whitespace may follow it).
WHOLE_TAIL = 4096


def whole_guide(data: bytes) -> bool:
    """Whether an XMLTV guide, plain or gzipped, came whole: its gzip
    stream complete and its </tv> near its end. A gzipped one is unpacked
    a slice at a time and only its tail kept - server mode keeps the file
    without reading it into memory (XmltvGuide.refresh_file)."""
    if data[:2] != b"\x1f\x8b":
        return b"</tv>" in data[-WHOLE_TAIL:]
    tail = b""
    view = memoryview(data)
    try:
        while len(view):
            d = zlib.decompressobj(31)
            pos = 0
            while not d.eof:
                if d.unconsumed_tail:
                    piece = d.decompress(d.unconsumed_tail, _ZLIB_OUT)
                elif pos >= len(view):
                    return False                    # the stream ends early
                else:
                    piece = d.decompress(view[pos:pos + _ZLIB_STEP], _ZLIB_OUT)
                    pos += _ZLIB_STEP
                if piece:
                    tail = (tail + piece)[-WHOLE_TAIL:]
            rest = d.unused_data + bytes(view[pos:])
            if rest[:2] != b"\x1f\x8b":
                break           # padding after the last member
            view = memoryview(rest)
    except zlib.error:
        return False
    return b"</tv>" in tail


def _write_atomic(path: Path, data: bytes) -> None:
    """Write *path* whole or not at all: a write cut short (app killed,
    disk full) leaves the old file, never a truncated one."""
    tmp = path.with_name(path.name + ".part")
    try:
        tmp.write_bytes(data)
        tmp.replace(path)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def index_main(argv: list[str] | None = None) -> int:
    """The app started with INDEX_FLAG: XMLTV on stdin, its index_blob() on
    stdout. The window runs this as a process of its own (_parse_elsewhere)
    so a big guide's parse never competes with it for the interpreter.
    ``--cache PATH`` also keeps the guide there, gzipped, as the window's
    cache - packing 140 MB stalled the window too - once it parsed: a guide
    cut short (a provider's answer that stopped at 64 KiB) never takes the
    place of the copy there is."""
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        chunks = []
        while True:
            chunk = os.read(0, 1 << 20)
            if not chunk:
                break
            chunks.append(chunk)
        data = b"".join(chunks)
        by_id, by_name, meta = parse_xmltv_full(data, XmltvGuide.KEEP_PAST_DAYS)
        if "--cache" in args:
            cache = Path(args[args.index("--cache") + 1])
            cache.parent.mkdir(parents=True, exist_ok=True)
            _write_atomic(cache, data if data[:2] == b"\x1f\x8b"
                          else gzip_gently(data))
        out = memoryview(index_blob(by_id, by_name, meta))
        while out:
            out = out[os.write(1, out):]
    except Exception as e:
        try:
            os.write(2, f"epg index: {type(e).__name__}: {e}\n".encode())
        except OSError:
            pass
        return 1
    return 0


def _index_command() -> tuple[list[str], dict[str, str]]:
    """How to start index_main(): the frozen app is its own interpreter
    (dopeiptv.py hands INDEX_FLAG to index_main); from source it is
    `python -m`, with this package findable from any directory."""
    env = dict(os.environ)
    if getattr(sys, "frozen", False):
        return [sys.executable, INDEX_FLAG], env
    root = str(Path(__file__).resolve().parent.parent.parent)
    env["PYTHONPATH"] = os.pathsep.join(
        p for p in (root, env.get("PYTHONPATH", "")) if p)
    return [sys.executable, "-m", "dopeiptv.providers.epg_index",
            INDEX_FLAG], env


class NoGuideSource(RuntimeError):
    """Nothing to download a guide from: no address of its own or the
    playlist's, no box guide, no server - the first start, no provider."""


class XmltvGuide:
    """Downloads and indexes the provider's XMLTV guide.

    Many providers send no EPG via player_api but do have a full schedule
    in XMLTV format.  Once loaded, lookups are pure in-memory dict access
    so the channel list can show "now playing" for every visible row
    without extra network calls.

    The raw XML is cached on disk (per playlist) so a restart shows EPG
    immediately from the previous session.
    """

    CACHE_TTL: int = 6 * 3600
    KEEP_PAST_DAYS: int = 7
    # A guide is also old when it is running out: a provider that sends a
    # day at a time left an app open overnight with yesterday's guide - six
    # hours after the download was still "fresh", and nothing refreshed it.
    RUNS_OUT_S: int = 3 * 3600
    # At most one refresh an hour for that reason: some guides always end at
    # midnight, and fetching them again would not change it.
    REFRESH_RETRY_S: int = 3600
    # A guide that never came is tried again after this long, then twice as
    # long each time, up to the most.
    FAILED_RETRY_S: int = 600
    FAILED_RETRY_MAX_S: int = 6 * 3600
    # Parse in a process of its own (see _parse_elsewhere); off, or when
    # that process cannot run, the parse happens in the calling thread.
    PARSE_ELSEWHERE: bool = True
    PARSE_TIMEOUT_S: float = 900.0
    #: A guide of at most this many bytes is parsed in the calling thread.
    PARSE_HERE_MAX: int = 256 * 1024

    def __init__(self, client: XtreamClient,
                 custom_url: str | None = None,
                 cache_path: str | None = None,
                 progress_cb: Callable[[int], None] | None = None,
                 trim: bool = False,
                 extra: Callable[[Callable[[int], None] | None], bytes] | None = None,
                 *, local_file: str = "") -> None:
        self.client = client
        #: Another guide added to the source's own, as XMLTV - Schedules
        #: Direct's (providers/schedules_direct.guide_part); None for none.
        self.extra = extra
        #: Keep in memory only the programmes of the source's own channels
        #: (keep_channels) - the window's guide; the copy on disk stays whole.
        self.trim = trim
        # Every channel the guide holds, kept or not (channel_ids).
        self._all_ids: frozenset[str] = frozenset()
        self.custom_url = custom_url
        # Only core.guide_files.chosen on the desktop supplies this. Never
        # infer a file from custom_url or a playlist's own url-tvg.
        self.local_file = local_file
        self.cache_path = Path(cache_path) if cache_path else None
        if self.local_file and self.cache_path:
            self.cache_path = _desktop_cache(self.cache_path, self.local_file)
        self.progress_cb = progress_cb
        self._lock = threading.Lock()
        self._loaded = False
        self._failed = False
        # How many loads in a row brought none (retry_due), and whether the
        # last said there is nowhere to read one from.
        self._misses = 0
        self._nowhere = False
        # Column storage per channel: (starts, stops, titles, descriptions),
        # sorted by start time. Two int64 arrays plus two string tuples cost
        # a fraction of a dict per programme (a guide easily holds 1-2
        # million programmes), and the sorted starts let lookups bisect
        # instead of scanning. Query methods materialise the small
        # {"_plain": True, ...} dicts on demand, so callers see the exact
        # same entries as before.
        self._by_id: dict[str, Schedule] = {}
        self._by_name: dict[str, str] = {}
        # Each schedule's programmes' facts (categories, episode, marks:
        # providers/epg_meta.py), only for a channel whose guide says any -
        # with the titles tuple they were read with, so a schedule replaced
        # since never takes another's.
        self._meta: dict[str, Facts] = {}
        # A new token whenever schedules are published. Readers can
        # recognise a refresh without retaining the previous guide.
        self.revision = object()
        self.delay_minutes = 0
        self._ends_at: float | None = None
        self._last_try = 0.0

    def _now(self) -> float:
        return (datetime.now().astimezone().timestamp()
                - self.delay_minutes * 60)

    def _note_coverage(self) -> None:
        """When the guide runs out: where most channels' schedules end (the
        median, so a few channels with a week ahead do not hide the rest)."""
        ends = sorted(sched[1][-1] for sched in self._by_id.values()
                      if len(sched[1]))
        self._ends_at = float(ends[len(ends) // 2]) if ends else None

    def runs_out_soon(self, now: float | None = None) -> bool:
        if self._ends_at is None:
            return False
        now = time.time() if now is None else now
        return self._ends_at - now < self.RUNS_OUT_S

    def stale(self, now: float | None = None) -> bool:
        """Whether a refresh is due: the guide is older than CACHE_TTL or
        about to run out - and no attempt was made in the last hour."""
        if time.monotonic() - self._last_try < self.REFRESH_RETRY_S \
                and self._last_try:
            return False
        age = self._cache_age()
        return ((age is not None and age > self.CACHE_TTL)
                or self.runs_out_soon(now))

    def retry_due(self) -> bool:
        """Whether a guide that never came - no copy on disk either - is
        to be tried again: ten minutes after the first miss, then further
        apart. Never one there is nowhere to read from."""
        if self._loaded or not self._failed or self._nowhere:
            return False
        wait = min(self.FAILED_RETRY_S << min(max(self._misses - 1, 0), 10), self.FAILED_RETRY_MAX_S)
        return time.monotonic() - self._last_try >= wait

    def has_source(self) -> bool:
        """Whether there is anywhere to download this guide from: an address
        of its own, an M3U playlist (its url-tvg is known once it is read),
        a box's own guide, or a server's xmltv.php - none for a source that
        does not load Live TV (core/source_load.py)."""
        if self.live_unloaded():
            return False
        if self.local_file or self.custom_url or self.extra is not None:
            return True
        c = self.client
        if c is None:
            return False
        if hasattr(c, "epg_url") or callable(getattr(c, "own_guide", None)):
            return True
        return getattr(c, "server", None) != ""

    def live_unloaded(self) -> bool:
        """Whether the source does not load Live TV: its guide is never
        downloaded (core/source_load.py, providers/client._load_spar)."""
        return "live" in (getattr(self.client, "load_off", None) or ())

    def can_load(self) -> bool:
        """A source to download this guide from, or a copy on disk - neither
        for a source that does not load Live TV."""
        if self.live_unloaded():
            return False
        return self.has_source() or self._cache_age() is not None

    def _cache_age(self) -> float | None:
        """Seconds since the cached guide was written; None without one."""
        try:
            if self.cache_path is not None:
                return time.time() - self.cache_path.stat().st_mtime
        except OSError:
            pass
        return None

    def _read_cache(self, max_age: float | None = None) -> bytes | None:
        age = self._cache_age()
        if age is None or (max_age is not None and age > max_age):
            return None
        try:
            data = self.cache_path.read_bytes() if self.cache_path else b""
        except OSError:
            return None
        # Transparently gunzip. New caches are gzip-compressed (a raw XMLTV
        # guide shrinks ~10x - hundreds of MB down to tens), so the on-disk
        # cache and the startup read stay small. A plain-XML cache written by
        # an older build (no gzip magic) is returned unchanged.
        if data[:2] == b"\x1f\x8b":
            try:
                return gunzip_gently(data)
            except Exception:
                # zlib.error is not an OSError: a damaged cache raised out of
                # ensure_loaded before the download that would replace it,
                # and the guide stayed broken until the cache was cleared.
                return None
        return data or None

    _write_atomic = staticmethod(_write_atomic)

    def _write_cache(self, data: bytes) -> None:
        if not self.cache_path:
            return
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            self._write_atomic(self.cache_path,
                               data if data[:2] == b"\x1f\x8b"
                               else gzip_gently(data))
        except OSError:
            pass

    def clear_cache(self, *, local_files: dict[str, str] | None = None) -> bool:
        """Delete the on-disk EPG cache (compressed guide + parsed index) and
        forget the loaded guide, so the next load re-fetches from the provider.
        False if the cache itself was selected as a guide file: neither
        remove it nor overwrite it with an immediate refresh."""
        protected = {_cache_key(p) for p in (local_files or {}).values() if p}
        if self.local_file:
            protected.add(_cache_key(self.local_file))
        if self.cache_path and _cache_key(self.cache_path) in protected:
            return False
        # A load can be writing both the guide and its index. Wait for
        # that writer before unlinking, on the worker calling us.
        with self._lock:
            for p in (self.cache_path, self._index_path(), self._index_path(_OLD_INDEX_SUFFIX),
                      self._index_path(TEXTS_SUFFIX)):
                try:
                    if p is not None and p.exists():
                        p.unlink()
                except OSError:
                    pass
            self._by_id = {}
            self._by_name = {}
            self._meta = {}
            self._all_ids = frozenset()
            self._loaded = False
            self._failed = False
            self._ends_at = None
            self.revision = object()
        return True

    def _effective_url(self) -> str:
        """The XMLTV URL to fetch: an explicit per-playlist URL wins, else the
        one an M3U playlist advertises in its #EXTM3U header (url-tvg). The M3U
        client only knows that after it has parsed, so ensure it is loaded and
        read the hint lazily here rather than at construction time."""
        if self.custom_url:
            return self.custom_url
        if hasattr(self.client, "epg_url"):
            ensure = getattr(self.client, "_ensure", None)
            if callable(ensure):
                try:
                    ensure()
                except Exception:
                    pass
            return getattr(self.client, "epg_url", "") or ""
        return ""

    def _get(self, url: str, **kw: Any) -> Any:
        """A guide's GET on the source's route (Nerd: its own DNS, IP
        version, pinned certificate); requests.get while that is off."""
        # A pasted or imported path is never a grant. Do not let a
        # request error quote it to the log either.
        if not url.lstrip().lower().startswith(("http://", "https://")):
            raise ValueError("the guide address must use HTTP or HTTPS")
        from ..core.net_adapter import getter
        return getter(getattr(self.client, "net_route", None))(url, **kw)

    def _download(self) -> bytes:
        """The source's guide - and the one added to it (``extra``) beside
        it as one guide. The added one failing leaves the source's own. The
        source's own failing while there is a copy on disk is a failure,
        whatever the added one says: that copy - both guides, from the last
        good read - then stays, where the added guide alone in its place
        would take the guide from every channel of the source's own until
        the next refresh. With no copy on disk yet there is nothing to
        keep, and the added guide alone is the guide, so that something
        shows. A source with no guide of its own (NoGuideSource) has the
        added one alone."""
        from ..core import offline
        if self.extra is None or self.live_unloaded() or (self.local_file and offline.on()):
            return self._download_own()
        own: bytes | None = None
        added: bytes | None = None
        try:
            own = self._download_own()
        except NoGuideSource:
            pass
        except Exception as e:
            if self._has_copy():
                raise
            log.info("EPG: the source's own guide failed (%s) and none is kept yet; "
                     "the one added alone", type(e).__name__)
        try:
            added = self.extra(self.progress_cb)
        except Exception as e:
            log.info("EPG: the guide added to the source's failed (%s)", type(e).__name__)
            if own is None:
                raise RuntimeError(f"the added guide failed: {e}") from None
        if not added:
            if own is None:
                raise RuntimeError("no guide")
            return own
        if not own:
            return added
        if own[:2] == b"\x1f\x8b":
            own = gunzip_gently(own)
        # Each read by itself first: one that is broken fails as one that did
        # not come does.
        try:
            own_part = _tv_part(own)
        except Exception as e:
            if self._has_copy() or self.local_file:
                raise
            log.info("EPG: the source's own guide could not be read (%s) and none is kept "
                     "yet; the one added alone", type(e).__name__)
            return added
        try:
            added_part = _tv_part(added)
        except Exception as e:
            log.info("EPG: the guide added to the source's could not be read (%s)",
                     type(e).__name__)
            return own
        return (b'<?xml version="1.0" encoding="UTF-8"?>\n<tv>' + own_part + b"\n"
                + added_part + b"</tv>\n")

    def _has_copy(self) -> bool:
        """Whether a copy of the guide is on disk (of any age)."""
        try:
            return self.cache_path is not None and self.cache_path.stat().st_size > 0
        except OSError:
            return False

    def _download_own(self) -> bytes:
        if self.live_unloaded():
            raise NoGuideSource("Live TV is not loaded for this source")
        if self.local_file:
            from ..core import guide_files
            data = guide_files.read(self.local_file, GUIDE_DOWNLOAD_MAX)
            if data[:2] == b"\x1f\x8b":
                data = gunzip_gently(data)
            # This copy is already inflated. Check the same head and
            # tail in either XML byte order, without decoding the guide
            # or changing the bytes passed to the DTD check and parser.
            if not any(data.find("<tv".encode(enc), 0, 8192) >= 0
                       and data.find("</tv>".encode(enc), -WHOLE_TAIL) >= 0
                       for enc in ("ascii", "utf-16-le", "utf-16-be")):
                raise ValueError("the file is not a complete XMLTV guide")
            if self.progress_cb:
                self.progress_cb(100)
            return data
        url = self._effective_url()
        own = getattr(self.client, "own_guide", None)
        if not url and callable(own):
            # A box on the home network hands over its own guide as XMLTV
            # (providers/boxes.py); a playlist's own guide URL still wins.
            data = own(self.progress_cb)
            if not data:
                if getattr(self.client, "no_guide", False):
                    raise NoGuideSource("a source of this kind has no guide")
                raise RuntimeError("the box has no programme guide")
            if self.progress_cb:
                self.progress_cb(100)
            return data
        urls = split_guide_urls(url)
        if len(urls) > 1:
            return self._download_many(urls)
        if url:
            r = self._get(url, stream=True, timeout=(20, 300))
        elif hasattr(self.client, "epg_url"):
            # An M3U/offline client with no guide URL: there is no Xtream
            # xmltv.php endpoint to fall back to, so report "no EPG" cleanly -
            # a failure only while its playlist, which may name one, is not in.
            if getattr(self.client, "_loaded", True):
                raise NoGuideSource("no EPG source for this playlist")
            raise RuntimeError("no EPG source: the playlist is not in")
        elif getattr(self.client, "server", None) == "":
            # No provider at all (the first start's OfflineClient): there
            # is no xmltv.php to ask - "/xmltv.php" alone is no address.
            raise NoGuideSource("no provider")
        else:
            params = {"username": self.client.username,
                      "password": self.client.password}
            mirrored = getattr(self.client, "get_from_server", None)
            if callable(mirrored):
                # Nerd's backup addresses: the guide from the next one when
                # the server in use is down (core/mirrors.py).
                r = mirrored("/xmltv.php", params, (20, 300), "xmltv", stream=True)
            else:
                r = self.client.session.get(
                    f"{self.client.server}/xmltv.php",
                    params=params, stream=True, timeout=(20, 300))
        r.raise_for_status()
        total = int(r.headers.get("content-length") or 0)
        # Reported when the figure changes, and without a total twice a
        # second: once per 64 KB it was ~2,200 calls into the window for a
        # 140 MB guide, each one restyling the loading strip.
        said, said_at = None, 0.0

        def progress(received: int) -> None:
            nonlocal said, said_at
            if self.progress_cb:
                pct = min(99, received * 100 // total) if total else -1
                now = time.monotonic()
                if pct != said or (pct < 0 and now - said_at >= 0.5):
                    said, said_at = pct, now
                    self.progress_cb(pct)
        data = read_capped(r, progress)
        if self.progress_cb:
            self.progress_cb(100)
        # Not cached here: the parse process keeps it (_parse_and_index).
        return data

    def refresh_file(self) -> int:
        """Download the guide and keep it on disk without reading it into
        memory - server mode hands out the file itself. Its index stays: an
        index older than the file makes the next load read the file again.
        An answer that is no XMLTV guide (a provider's error page) leaves the
        copy there is. Returns the bytes kept."""
        data = self._download()
        head = data[:65536]
        if head[:2] == b"\x1f\x8b":
            try:
                head = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(head, 8192)
            except zlib.error:
                head = b""
        if b"<tv" not in head[:8192]:
            raise RuntimeError("the answer is no XMLTV guide")
        if not whole_guide(data):
            raise RuntimeError("the guide ends early - cut short on its way")
        self._write_cache(data)
        return len(data)

    def _download_many(self, urls: list[str]) -> bytes:
        """Several guides as one: each fetched (gzip or not), their
        channels and programmes in one <tv>. One that fails, or that no
        parser reads (_tv_part), is left out; all failing is a failure."""
        parts: list[bytes] = []
        for i, u in enumerate(urls):
            try:
                r = self._get(u, stream=True, timeout=(20, 300))
                r.raise_for_status()
                data = read_capped(r)
                if data[:2] == b"\x1f\x8b":
                    data = gunzip_gently(data)
                parts.append(_tv_part(data))
            except Exception as e:
                log.info("EPG source %d of %d failed (%s)", i + 1, len(urls), e)
            if self.progress_cb:
                self.progress_cb(min(99, (i + 1) * 100 // len(urls)))
        if not parts:
            raise RuntimeError("none of the guide sources answered")
        return (b'<?xml version="1.0" encoding="UTF-8"?>\n<tv>' + b"\n".join(parts) + b"</tv>\n")

    def is_loading(self) -> bool:
        """Whether a thread is loading the guide right now."""
        return self._lock.locked()

    def _ready(self) -> bool:
        """For a lookup: the guide in memory - or loaded here, unless another
        thread is loading it already. Waiting for that load held a pool
        thread through its whole download and parse, and the detail panel
        asks for every channel clicked: a few clicks took every pool
        thread, and lists and categories waited for the guide too."""
        if self._loaded:
            return True
        if self.is_loading():
            return False
        return self.ensure_loaded()

    def is_loaded(self) -> bool:
        """Non-blocking: whether guide data is available right now. Lets the
        UI (e.g. the EPG grid) tell 'no guide data for this channel' apart
        from 'the guide simply hasn't finished loading yet'."""
        return self._loaded

    def ensure_loaded(self, force: bool = False) -> bool:
        """Load the guide if needed.  Returns True when data is available."""
        # A guide in memory answers at once, also while a refresh holds the
        # lock for its download and parse: waiting for it here tied up every
        # pool thread that wanted a schedule (the detail pane, recordings,
        # search), and logos and lists queued behind them.
        if self._loaded and not force:
            return True
        with self._lock:
            if self._loaded and not force:
                return True
            if self._failed and not force:
                return False
            age = self._cache_age()
            if (age is not None and not self._loaded
                    and self._load_from_disk()):
                # The XMLTV generator may have replaced the file since
                # the last start. Check here on the worker, never from
                # stale() on the UI thread (a mapped drive may be away).
                if self.local_file and self.cache_path and not force:
                    try:
                        force = os.lstat(self.local_file).st_mtime_ns > self.cache_path.stat().st_mtime_ns
                    except OSError:
                        pass        # the last good copy can still be used
                # A stale guide - or the one a refresh replaces - stands in
                # while the new one downloads.
                if not force and age <= self.CACHE_TTL \
                        and not self.runs_out_soon():
                    log.info("EPG loaded from cache")
                    return True
                if not force:
                    log.info("EPG on disk is %s - downloading a new one",
                             "running out" if age <= self.CACHE_TTL
                             else "old")
            self._last_try = time.monotonic()
            try:
                data = self._download()
            except NoGuideSource:
                self._nowhere = True
                self._failed = not self._loaded
                return self._loaded
            except Exception as e:
                log.info("EPG download failed (%s)", e)
                self._nowhere = False
                self._misses += 1
                # A refresh that cannot reach the guide keeps the one it has
                # (the copy on disk, whatever its age) rather than none.
                self._failed = not self._loaded
                return self._loaded
            try:
                self._parse_and_index(data, keep=True)
                self._loaded = True
                self._failed = self._nowhere = False
                self._misses = 0
                self._settle()
                self._note_coverage()
                log.info("EPG loaded from download (%d KB)", len(data) // 1024)
            except Exception as e:
                # Cut short on its way (a provider's answer that stopped at
                # 64 KiB), or no guide: the copy on disk stays as it was.
                log.info("EPG: the downloaded guide could not be read (%s: %s) - "
                         "the copy there is kept", type(e).__name__, e)
                self._nowhere = False
                self._misses += 1
                self._failed = not self._loaded
            return self._loaded

    def load_cached(self) -> bool:
        """The guide this computer has on disk into memory, whatever its
        age - never a download (the search across sources reads another
        source's guide this way). True when there is one."""
        if self._loaded:
            return True
        with self._lock:
            return self._loaded or (self._cache_age() is not None
                                    and self._load_from_disk())

    def _load_from_disk(self) -> bool:
        """The guide on disk into memory. Its index alone does it - the XML
        beside it is unpacked and parsed again only when the index is
        missing, damaged or older than the XML. A 280 MB guide parses in
        10-25 s and its index loads in about one. None for a source that
        does not load Live TV: a copy from before stays on the disk, unread."""
        if self.live_unloaded():
            return False
        try:
            if not self._load_index():
                data = self._read_cache()
                if data is None:
                    return False
                self._parse_and_index(data)
        except Exception:
            return False
        self._loaded = True
        self._failed = False
        self._settle()
        self._note_coverage()
        return True

    # -- the source's own channels -------------------------------------------------

    def channel_ids(self) -> list[str]:
        """Every channel the guide holds, the source's or not - what Nerd's
        guide channel chosen by hand is picked from."""
        return sorted(self._all_ids or self._by_id)

    def _wanted(self) -> frozenset[str] | None:
        """The guide's channels the source lists - by its rows' guide ids,
        else their names (channel_key's rule), hidden categories' too, and
        Nerd's chosen by hand - or None: the source's whole list was never
        read, every channel is kept."""
        keys = getattr(self.client, "guide_keys", None)
        try:
            got = keys() if callable(keys) else None
        except Exception:
            return None
        if got is None:
            return None
        ids, names = self._all_ids or frozenset(self._by_id), self._by_name
        out = set()
        for cid, name in got:
            if cid and cid in ids:
                out.add(cid)
                continue
            named = names.get(normalize_name(name)) if name else None
            if named is not None and named in ids:
                out.add(named)
        return frozenset(out)

    def _settle(self) -> None:
        """(under the lock) A guide just read: every channel it holds noted,
        then only the source's own kept in memory (trim)."""
        self._all_ids = frozenset(self._by_id)
        self._trim_now()

    def _trim_now(self) -> None:
        """(under the lock) The programmes of channels the source does not
        list let go - only for the window's guide (trim), only with a copy on
        disk to read them back from, never before the source's list is known."""
        if not self.trim or self.cache_path is None:
            return
        wanted = self._wanted()
        if wanted is None:
            return
        by_id = self._by_id
        if all(cid in wanted for cid in by_id):
            return
        kept = {cid: sched for cid, sched in by_id.items() if cid in wanted}
        self._by_id = kept
        self._meta = {cid: m for cid, m in self._meta.items() if cid in kept}
        self.revision = object()
        log.info("EPG: kept the programmes of %d of %d channels - the source's own",
                 len(kept), len(by_id))

    def keep_channels(self) -> bool:
        """(a worker) The guide kept to the source's own channels again: its
        list read since, or a guide channel chosen by hand - one the source
        lists now that was let go is read back from the copy on disk first.
        False when nothing was done."""
        if not self.trim or not self._loaded or self.cache_path is None:
            return False
        with self._lock:
            if not self._loaded:
                return False
            wanted = self._wanted()
            if wanted is None:
                return False
            if wanted - set(self._by_id):
                # One let go is wanted now: the whole guide back, then kept.
                try:
                    if not self._load_index():
                        data = self._read_cache()
                        if data is None:
                            return False
                        self._parse_and_index(data)
                except Exception:
                    return False
                self._all_ids = frozenset(self._by_id)
            self._trim_now()
            self._note_coverage()
            return True

    # -- the index on disk ---------------------------------------------------

    def _index_path(self, suffix: str = _INDEX_SUFFIX) -> Path | None:
        if not self.cache_path:
            return None
        return self.cache_path.with_suffix(self.cache_path.suffix + suffix)

    def _drop_old_index(self) -> None:
        """An older app's pickled index beside the guide is never read: gone."""
        old = self._index_path(_OLD_INDEX_SUFFIX)
        try:
            if old is not None and old.exists():
                old.unlink()
        except OSError:
            pass

    def _load_index(self) -> bool:
        self._drop_old_index()
        p = self._index_path()
        if not p or not p.exists() or not self.cache_path:
            return False
        try:
            if p.stat().st_mtime < self.cache_path.stat().st_mtime:
                return False
            data = p.read_bytes()
        except OSError:
            return False
        loaded = read_index_full(data)
        if loaded is None:
            return False
        self._by_id, self._by_name, self._meta = loaded
        self.revision = object()
        return True

    def _write_index(self) -> None:
        p = self._index_path()
        if not p:
            return
        try:
            self._write_atomic(p, index_blob(self._by_id, self._by_name, self._meta))
        except OSError:
            pass

    def _parse_and_index(self, data: bytes, keep: bool = False) -> None:
        """Parse *data* into the guide and keep its index on disk - and,
        with *keep* (a fresh download), the guide itself as the cache, once
        it parsed: one that does not (cut short, no XML) raises and leaves
        the guide and the copy on disk as they were."""
        cache = self.cache_path if keep else None
        # A guide this small parses here in less time than a process takes
        # to start (the demo's, a box's few channels).
        elsewhere = self.PARSE_ELSEWHERE and len(data) > self.PARSE_HERE_MAX
        if not (elsewhere and self._parse_elsewhere(data, cache)):
            if parsers_stopped():
                return                  # the app is closing: nothing to show it in
            self._parse(data)
            if keep:
                self._write_cache(data)
            self._write_index()

    def _parse_elsewhere(self, data: bytes, cache: Path | None = None) -> bool:
        """Parse in a process of its own and take its index. A parse in a
        thread holds the interpreter (the GIL) for most of its 10-25 s on a
        big guide, and the window shares the rest with it: the whole app
        crawled until the guide was in. With *cache* that process also
        keeps the guide there. False when it cannot run or fails; the
        caller then parses here, as before."""
        cmd, env = _index_command()
        if cache is not None:
            cmd = [*cmd, "--cache", str(cache)]
        try:
            out, err, code = self._run_parser(cmd, env, data)
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            log.info("EPG: no parse process (%s) - parsing in the app", e)
            return False
        loaded = read_index_full(out) if code == 0 else None
        if loaded is None:
            if not parsers_stopped():
                said = (err or b"")[-300:].decode("utf-8", "replace").strip()
                log.info("EPG: parse process failed (exit %s: %s) - parsing "
                         "in the app", code, said)
            return False
        self._by_id, self._by_name, self._meta = loaded
        self.revision = object()
        p = self._index_path()
        if p is not None:
            try:
                self._write_atomic(p, out)
            except OSError:
                pass
        return True

    def _run_parser(self, cmd: list[str], env: dict[str, str],
                    data: bytes) -> tuple[bytes, bytes, int | None]:
        """The parser run on *data*: (its output, its errors, its exit
        code). Kept among _PARSERS while it runs, so the app closing ends
        it (stop_parsers); none is started once it closes."""
        with _PARSERS_LOCK:
            if _closing:
                raise subprocess.SubprocessError("the app is closing")
            proc = subprocess.Popen(
                cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, env=env,
                creationflags=(getattr(subprocess, "CREATE_NO_WINDOW", 0)
                               if sys.platform == "win32" else 0))
            _PARSERS.add(proc)
        try:
            try:
                out, err = proc.communicate(data, timeout=self.PARSE_TIMEOUT_S)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate()
                raise
            except BaseException:
                proc.kill()
                raise
        finally:
            with _PARSERS_LOCK:
                _PARSERS.discard(proc)
        return out, err, proc.returncode

    def schedule(self, item: dict) -> Schedule | None:
        """*item*'s channel's programmes as kept (starts, stops, titles,
        descriptions, in air order) - only a guide in memory, nothing
        loaded."""
        return self._sched_for(item) if self._loaded else None

    def tables(self) -> tuple[dict[str, Schedule], dict[str, str]]:
        """The guide in memory as it is kept - (schedules by channel id,
        channel id by normalised name) -, nothing loaded: to be read, never
        changed (providers/epg_texts.py writes its texts down from them)."""
        return self._by_id, self._by_name

    def _sched_for(self, item: dict) -> tuple[array, array, tuple, tuple] | None:
        return self._found(item)[0]

    def _found(self, item: dict) -> tuple[Schedule | None, Facts | None]:
        """*item*'s channel's schedule and its programmes' facts (None
        where its guide says none)."""
        by_id = self._by_id
        cid = channel_key(item, by_id, self._by_name)
        sched = None if cid is None else by_id.get(cid)
        if sched is None:
            return None, None
        facts = self._meta.get(cid) if cid is not None else None
        if facts is not None and len(facts) != len(sched[0]):
            facts = None
        # A channel that airs its guide's programmes later (tvg-shift: a
        # "+1" channel on the guide of the one it repeats) has them moved.
        return shifted(sched, shift_of(item)), facts

    def facts_of(self, item: dict, start: float) -> dict:
        """What the guide says of *item*'s programme that starts at
        *start* (its categories, episode, marks: epg_meta.entry_fields) -
        {} for none, or a guide not in memory."""
        if not self._loaded:
            return {}
        sched, facts = self._found(item)
        if not sched or not facts:
            return {}
        starts = sched[0]
        j = bisect_left(starts, start)
        if j < len(starts) and starts[j] == start:
            return epg_meta.entry_fields(facts[j])
        return {}

    @staticmethod
    def _entry(sched: tuple, i: int, facts: Facts | None = None) -> dict:
        starts, stops, titles, descs = sched
        out = {"_plain": True,
               "title": titles[i],
               "description": descs[i],
               "start_timestamp": starts[i],
               "stop_timestamp": stops[i]}
        if facts and facts[i]:
            out.update(epg_meta.entry_fields(facts[i]))
        return out

    def _entries_for(self, item: dict) -> list[dict]:
        sched, facts = self._found(item)
        if not sched:
            return []
        return [self._entry(sched, i, facts) for i in range(len(sched[0]))]

    # No broadcast programme runs longer than a day; bounding the backward
    # scan by this keeps lookups O(one day of entries) instead of O(all).
    _MAX_PROG_SECS = 86400

    def listings_for(self, item: dict, limit: int = 8) -> list[dict]:
        if not self._ready():
            return []
        sched, facts = self._found(item)
        if not sched:
            return []
        now = self._now()
        starts, stops = sched[0], sched[1]
        n = len(starts)
        # Anything that started within the last day may still be airing;
        # collect in start order, exactly like the old full scan.
        out: list[dict] = []
        j = bisect_left(starts, now - self._MAX_PROG_SECS)
        while j < n and len(out) < limit:
            if stops[j] > now:
                out.append(self._entry(sched, j, facts))
            j += 1
        return out

    def now_for(self, item: dict) -> tuple[str, float] | None:
        """(title, percent) for the currently airing programme, or None."""
        p = self.current_programme(item)
        if p is None:
            return None
        length = p["stop_timestamp"] - p["start_timestamp"]
        now = self._now()
        pct = (now - p["start_timestamp"]) / length * 100 if length else 0
        return p["title"], pct

    def current_programme(self, item: dict) -> dict | None:
        """The full entry for the currently airing programme, or None."""
        if not self._loaded:
            return None
        sched, facts = self._found(item)
        if not sched:
            return None
        now = self._now()
        starts, stops = sched[0], sched[1]
        # The airing programme started within the last day (see
        # _MAX_PROG_SECS); return the earliest such entry covering now,
        # matching the old first-match-in-start-order scan.
        lo = bisect_left(starts, now - self._MAX_PROG_SECS)
        hi = bisect_right(starts, now)
        for j in range(lo, hi):
            if starts[j] <= now < stops[j]:
                return self._entry(sched, j, facts)
        return None

    def has_programmes_in(self, item: dict, win_start: float, win_stop: float) -> bool:
        """Like bool(programmes_in(...)), without building a programme dict
        for every airing of every channel when filtering the guide."""
        if not self._loaded:
            return False
        by_id = self._by_id
        cid = channel_key(item, by_id, self._by_name)
        if cid is None:
            return False
        starts, stops, _, _ = by_id[cid]
        # Shift the window, not all the timestamps of a delayed channel.
        shift = shift_of(item)
        win_start -= shift
        win_stop -= shift
        # Check the latest possible programme first. The stops need not be
        # sorted: an earlier programme may still overlap the window.
        j = bisect_left(starts, win_stop) - 1
        while j >= 0 and starts[j] >= win_start - self._MAX_PROG_SECS:
            if stops[j] > win_start:
                return True
            j -= 1
        return False

    def programmes_in(self, item: dict, win_start: float,
                      win_stop: float,
                      keep: Callable[[str], Any] | None = None) -> list[dict]:
        """Every programme overlapping the window [win_start, win_stop],
        in air order - for the timeline grid. With *keep*, only those whose
        title it answers truthy for (the series rules look through a week
        of every channel, and an entry for each programme cost more than
        the look itself)."""
        if not self._loaded:
            return []
        sched, facts = self._found(item)
        if not sched:
            return []
        starts, stops, titles = sched[0], sched[1], sched[2]
        n = len(starts)
        out: list[dict] = []
        j = bisect_left(starts, win_start - self._MAX_PROG_SECS)
        while j < n and starts[j] < win_stop:
            if stops[j] > win_start and (keep is None or keep(titles[j])):
                out.append(self._entry(sched, j, facts))
            j += 1
        return out

    def past_programmes(self, item: dict, days: int) -> list[dict]:
        """Past programmes (newest first), at most *days* back."""
        if not self.ensure_loaded():
            return []
        sched, facts = self._found(item)
        if not sched:
            return []
        now = self._now()
        cutoff = now - days * 86400
        starts, stops = sched[0], sched[1]
        lo = bisect_left(starts, cutoff)
        out = [self._entry(sched, i, facts)
               for i in range(lo, len(starts))
               if stops[i] <= now and starts[i] >= cutoff]
        out.reverse()
        return out

    def airings(self, items, win_start: float, win_stop: float,
                limit: int = 200_000) -> list[tuple[dict, dict]]:
        """Every programme on the air within [win_start, win_stop) on the
        channels of *items*, as (channel item, programme): one airing per
        title and channel, the first. Only a guide already in memory - this
        never loads one (the command palette asks while it is typed in)."""
        if not self._loaded:
            return []
        out: list[tuple[dict, dict]] = []
        seen: set = set()
        for item in items:
            sched, facts = self._found(item)
            if not sched:
                continue
            starts, stops, titles, _descs = sched
            n = len(starts)
            j = bisect_left(starts, win_start - self._MAX_PROG_SECS)
            while j < n and starts[j] < win_stop:
                if stops[j] > win_start and titles[j]:
                    dedup = (item.get("name"), titles[j])
                    if dedup not in seen:
                        seen.add(dedup)
                        out.append((item, self._entry(sched, j, facts)))
                        if len(out) >= limit:
                            return out
                j += 1
        return out

    def airings_where(self, items, win_start: float, win_stop: float, genre: str,
                      limit: int = 5000,
                      keep: Callable[[dict], bool] | None = None, *,
                      fallback: Callable[[str, str], bool] | None = None) -> list[tuple[dict, dict]]:
        """Every programme of the broad *genre* (core/genres.py, from the
        categories its guide gives it) on the air within [win_start,
        win_stop) on the channels of *items*, as (channel item, programme)
        in the channels' order and air order - the Sport view
        (core/sport.py). Only a display that passes *fallback* also checks
        the title and subtitle when the guide names no recognised genre.
        Only a guide already in memory - this never loads one. At
        most *limit* matches, after applying *keep* to each guide entry."""
        if not self._loaded:
            return []
        from functools import lru_cache

        from ..core import genres
        out: list[tuple[dict, dict]] = []
        # Simulcasts and repeats often share titles. Keep these decisions
        # local to one scan. Identical XMLTV facts can have different titles.
        if fallback is not None:
            fallback = lru_cache(maxsize=4096)(fallback)
        judged: dict[str, tuple[str | None, str]] = {"": (None, "")}
        for item in items:
            sched, facts = self._found(item)
            if not sched or (not facts and fallback is None):
                continue
            starts, stops = sched[0], sched[1]
            n = len(starts)
            j = bisect_left(starts, win_start - self._MAX_PROG_SECS)
            while j < n and starts[j] < win_stop:
                text = facts[j] if facts else ""
                if stops[j] > win_start and (text or fallback is not None):
                    info = judged.get(text)
                    if info is None:
                        fields = epg_meta.entry_fields(text)
                        info = judged[text] = (genres.genre_of_entry(fields), fields.get("subtitle", ""))
                    actual, subtitle = info
                    if actual == genre or (fallback is not None and actual in (None, genres.OTHER)
                                           and fallback(sched[2][j], subtitle)):
                        entry = self._entry(sched, j, facts)
                        if keep is not None and not keep(entry):
                            j += 1
                            continue
                        out.append((item, entry))
                        if len(out) >= limit:
                            return out
                j += 1
        return out

    def _parse(self, data: bytes) -> None:
        self._by_id, self._by_name, self._meta = parse_xmltv_full(data, self.KEEP_PAST_DAYS)
        self.revision = object()
