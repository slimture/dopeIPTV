"""Looping channels made of local, finite videos. No provider or player.

The epoch and the actual order (also for a shuffle) are saved together.
Looking up a slot never changes that state. All times are Unix seconds,
converted to the viewer's time zone only for display.
"""
from __future__ import annotations

import math
import os
import random
import stat
import time
import uuid
from bisect import bisect_right
from collections.abc import Callable
from dataclasses import asdict, dataclass
from functools import cached_property
from itertools import accumulate
from typing import Any

from . import safe_json

KEY = "_virtual_channels"       # profile-owned, excluded from backups and sync
MAX_CHANNELS = 24
MAX_FILES = 100
MAX_BYTES = 2 * 1024 * 1024
EXTENSIONS = (".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi", ".ts", ".mts", ".m2ts")


@dataclass(frozen=True)
class Video:
    path: str
    title: str
    duration: float
    size: int
    modified: int
    device: int
    inode: int
    recording: bool = False

    @property
    def ext(self) -> str:
        return os.path.splitext(self.path)[1].lower()


@dataclass(frozen=True)
class Channel:
    uid: str
    name: str
    start: float
    videos: tuple[Video, ...]
    shuffled: bool = False
    shared: bool = False

    @cached_property
    def ends_ms(self) -> tuple[int, ...]:
        return tuple(accumulate(round(v.duration * 1000) for v in self.videos))


@dataclass(frozen=True)
class Slot:
    video: Video
    start: float
    end: float


def create(name: str, videos, shuffle: bool = False, now: float | None = None) -> Channel:
    order = list(videos)
    if shuffle:
        random.SystemRandom().shuffle(order)
    start = time.time() if now is None else now
    if not _number(start, 0, 32503680000):
        raise ValueError("invalid virtual channel start")
    ch = Channel(uuid.uuid4().hex, name.strip(), math.floor(start * 1000) / 1000,
                 tuple(order), shuffle)
    if not valid(ch):
        raise ValueError("invalid virtual channel")
    return ch


def at(channel: Channel, now: float) -> Slot:
    """The programme at *now*, start included, end excluded."""
    # File durations have centisecond precision. Use integer milliseconds
    # so a rounded epoch never places a guide boundary in the previous slot.
    ends = channel.ends_ms
    origin = round(channel.start * 1000)
    moment = round(now * 1000)
    if moment / 1000 > now:
        moment -= 1
    cycle, elapsed = divmod(moment - origin, ends[-1])
    i = bisect_right(ends, elapsed)
    base = origin + cycle * ends[-1]
    return Slot(channel.videos[i], (base + (ends[i - 1] if i else 0)) / 1000,
                (base + ends[i]) / 1000)


def guide(channel: Channel, now: float, count: int = 12) -> list[Slot]:
    """The current slot followed by consecutive programmes, across repeats."""
    out = []
    for _ in range(min(count, MAX_FILES)):
        slot = at(channel, now)
        out.append(slot)
        now = slot.end
    return out


def _path(path: str) -> bool:
    return (isinstance(path, str) and 0 < len(path) <= 4096
            and not any(ord(ch) < 32 for ch in path)
            and os.path.isabs(path) and not path.startswith(("//", "\\\\"))
            and os.path.normpath(path) == path and path.lower().endswith(EXTENSIONS))


def _number(value: Any, least: float, most: float) -> bool:
    return type(value) in (float, int) and least <= value <= most and math.isfinite(value)


def valid(ch: Channel) -> bool:
    if not (isinstance(ch.uid, str) and len(ch.uid) == 32
            and all(c in "0123456789abcdef" for c in ch.uid)
            and isinstance(ch.name, str) and 1 <= len(ch.name) <= 60
            and ch.name.strip() == ch.name and ch.name.isprintable()
            and type(ch.shuffled) is bool and type(ch.shared) is bool
            and _number(ch.start, 0, 32503680000)
            and 1 <= len(ch.videos) <= MAX_FILES):
        return False
    for v in ch.videos:
        if not (_path(v.path) and isinstance(v.title, str) and 1 <= len(v.title) <= 200
                and v.title.isprintable() and _number(v.duration, 1, 7 * 86400)
                and type(v.recording) is bool and type(v.size) is int and v.size > 0
                and all(type(n) is int for n in (v.modified, v.device, v.inode))):
            return False
    return len({v.path for v in ch.videos}) == len(ch.videos)


def load(settings) -> list[Channel]:
    return decode(settings.value(KEY, ""))


def decode(raw: str) -> list[Channel]:
    if not isinstance(raw, str) or not raw or len(raw) > MAX_BYTES:
        return []
    try:
        data = safe_json.loads(raw)
        if not isinstance(data, dict) or data.get("version") != 1:
            return []
        rows = data.get("channels")
        if not isinstance(rows, list) or len(rows) > MAX_CHANNELS:
            return []
        out: list[Channel] = []
        for row in rows:
            if not isinstance(row, dict):
                return []
            files = row.pop("videos", None)
            if not isinstance(files, list) or len(files) > MAX_FILES:
                return []
            ch = Channel(**row, videos=tuple(Video(**v) for v in files))
            if not valid(ch) or any(c.uid == ch.uid for c in out):
                return []
            out.append(ch)
        return out
    except (ValueError, TypeError, OverflowError):
        return []


def save(settings, channels: list[Channel]) -> bool:
    import json
    if (len(channels) > MAX_CHANNELS or not all(map(valid, channels))
            or len({c.uid for c in channels}) != len(channels)
            or len({c.name.casefold() for c in channels}) != len(channels)):
        return False
    rows = [asdict(c) for c in channels]
    for row in rows:
        if not row["shared"]:
            del row["shared"]  # Keep a full-size unshared list readable by older versions.
    raw = json.dumps({"version": 1, "channels": rows})
    if len(raw) > MAX_BYTES:
        return False
    settings.setValue(KEY, raw)
    return True


def fingerprint(path: str, roots, busy) -> tuple[int, int, int, int] | None:
    """Reject addresses, links, in-progress files and paths outside the
    folders still registered on this computer. Never probe an unknown path."""
    if not _path(path) or path in busy:
        return None
    try:
        if not any(root and os.path.isabs(root) and not root.startswith(("//", "\\\\"))
                   and os.path.normcase(path).startswith(os.path.normcase(os.path.join(root, "")))
                   for root in roots):
            return None
        if os.path.normcase(os.path.realpath(path)) != os.path.normcase(path):
            return None
        st = os.stat(path, follow_symlinks=False)
        if not stat.S_ISREG(st.st_mode) or st.st_size <= 0 or os.path.exists(path + ".dl.json"):
            return None
        return st.st_size, st.st_mtime_ns, st.st_dev, st.st_ino
    except (OSError, ValueError):
        return None


def _video_header(path: str) -> bool:
    # Even a file-only FFmpeg probe could follow a local concat playlist
    # outside the library. Require a media container before invoking it.
    try:
        with open(path, "rb") as source:
            data = source.read(512)
    except OSError:
        return False
    return video_header(data)


def video_header(data: bytes) -> bool:
    """The first 512 bytes, checked again on the file the home server opened."""
    return (data.startswith(b"\x1aE\xdf\xa3")  # Matroska / WebM
            or data[4:8] in (b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip")
            or (data.startswith(b"RIFF") and data[8:12] == b"AVI ")
            or data[:377:188] == b"GGG" or data[4:389:192] == b"GGG")  # TS, M2TS


def available(video: Video, roots, busy) -> bool:
    stamp = fingerprint(video.path, roots, busy)
    return (stamp == (video.size, video.modified, video.device, video.inode)
            and _video_header(video.path))


def inspect(path: str, title: str, recording: bool, roots, busy,
            probe: Callable[[str], float | None]) -> Video | None:
    """Worker only. Check both the approved file and its header before
    calling the local video probe. Discard files changed while probing."""
    stamp = fingerprint(path, roots, busy)
    if stamp is None or not _video_header(path):
        return None
    duration = probe(path)
    if duration is None or not _number(duration, 1, 7 * 86400):
        return None
    if stamp != fingerprint(path, roots, busy):
        return None
    name = " ".join(title.split()) or os.path.basename(path)
    return Video(path, name[:200], float(duration), *stamp, recording)
