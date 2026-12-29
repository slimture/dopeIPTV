"""A film for a Chromecast as one plain MP4, its subtitles beside it.

A TV plays a copied 4K picture as one MP4 and refuses the very same one as a
playlist, and drawing a subtitle into 4K takes longer than the film. So the
player's HLS run is joined back into one MP4 (``Joined``), and the text of
every subtitle track is kept as it is read (``Texts``).

The TV reads a text track once, when it is turned on, and a film's text is
not all known then. So the cast is handed over with many text tracks
(``SLOTS``), each of which answers with all the text there is by then: the
next one is turned on before the text of the last runs out, in a moment
nobody speaks (``due``). Another language, or none, is the next slot too: the
picture plays on. No Qt, no network: cast_bridge.py serves it and
chromecast.py turns the slots.
"""
from __future__ import annotations

import os
import re
import struct
import threading
from collections.abc import Iterator
from typing import Any

from . import cast_player

#: Text tracks a cast is handed over with. The whole message to the TV may be
#: 64 KB, and one is some 190 bytes of it.
SLOTS = 180
#: How long one fragment of the joined MP4 is: a segment is as long as the
#: picture is between two key frames, and the TV must not have to read ten
#: seconds of picture to reach their sound.
FRAGMENT_S = 0.5
#: Segments left behind what the TV has read, for one that asks once more.
BEHIND = 6
#: Seconds of text the TV has left when the next slot is turned on at the
#: latest: it reads that one before a line of it is due.
LATE_S = 3.0
#: The text of one track, at most (a film's is a tenth of this).
TEXT_MAX = 4_000_000

_TIMES = re.compile(r"^(?:(\d+):)?(\d\d):(\d\d)\.(\d{3})\s+-->\s+(?:(\d+):)?(\d\d):(\d\d)\.(\d{3})(.*)$")
_PIECE = re.compile(r"^(text\d+)-\d+\.vtt$")


# -- boxes (ISO/IEC 14496-12), of the player's own making ------------------------

def _boxes(data: bytes, at: int, end: int) -> Iterator[tuple[bytes, int, int]]:
    """The boxes of data[at:end]: name, where the content begins and ends."""
    while at + 8 <= end:
        size, name = struct.unpack_from(">I4s", data, at)
        begins = at + 8
        if size == 1 and at + 16 <= end:
            size, begins = struct.unpack_from(">Q", data, begins)[0], at + 16
        if size < begins - at or at + size > end:
            raise ValueError("a box larger than what holds it")
        yield name, begins, at + size
        at += size


def _box(name: bytes, *parts: bytes) -> bytes:
    body = b"".join(parts)
    return struct.pack(">I4s", len(body) + 8, name) + body


def scales(init: bytes) -> dict[int, int]:
    """Each track's units of time in a second, from an MP4's opening."""
    out: dict[int, int] = {}
    for name, at, end in _boxes(init, 0, len(init)):
        if name != b"moov":
            continue
        for trak, t0, t1 in _boxes(init, at, end):
            if trak != b"trak":
                continue
            number = scale = 0
            for each, b0, b1 in _boxes(init, t0, t1):
                if each == b"tkhd":
                    number = struct.unpack_from(">I", init, b0 + (20 if init[b0] else 12))[0]
                elif each == b"mdia":
                    for inner, m0, _m1 in _boxes(init, b0, b1):
                        if inner == b"mdhd":
                            scale = struct.unpack_from(">I", init, m0 + (20 if init[m0] else 12))[0]
            if number and scale:
                out[number] = scale
    return out


class _Run:
    """One track's samples in a segment."""

    def __init__(self, track: int, head: bytes, begins: int, flags: int, version: int,
                 rows: list[tuple[int, ...]], at: int) -> None:
        self.track, self.head, self.begins = track, head, begins
        self.flags, self.version, self.rows, self.at = flags, version, rows, at
        # Where the length and the size stand in a row.
        self.long, self.size = (0 if flags & 0x100 else -1), (1 if flags & 0x100 else 0)


def _runs(data: bytes) -> list[_Run]:
    """The runs of the segment *data*, as the player writes one: a moof with
    one trun a track, whose offsets count from the moof."""
    out: list[_Run] = []
    for name, at, end in _boxes(data, 0, len(data)):
        if name != b"moof":
            continue
        moof = at - 8
        for traf, t0, t1 in _boxes(data, at, end):
            if traf != b"traf":
                continue
            track, head, begins = 0, b"", 0
            for each, b0, b1 in _boxes(data, t0, t1):
                if each == b"tfhd":
                    track, head = struct.unpack_from(">I", data, b0 + 4)[0], data[b0:b1]
                    if struct.unpack_from(">I", data, b0)[0] & 0x20000 == 0:
                        raise ValueError("offsets that count from elsewhere")
                elif each == b"tfdt":
                    begins = struct.unpack_from(">Q" if data[b0] else ">I", data, b0 + 4)[0]
                elif each == b"trun":
                    word, count = struct.unpack_from(">II", data, b0)
                    flags = word & 0xFFFFFF
                    if flags & 0x301 != 0x301 or flags & 0x4:
                        raise ValueError("a run without its samples' lengths and sizes")
                    fields = sum(1 for bit in (0x100, 0x200, 0x400, 0x800) if flags & bit)
                    offset = struct.unpack_from(">i", data, b0 + 8)[0]
                    if b0 + 12 + count * fields * 4 > b1:
                        raise ValueError("a run longer than its box")
                    rows = list(struct.iter_unpack(">%dI" % fields, data[b0 + 12:b0 + 12 + count * fields * 4]))
                    out.append(_Run(track, head, begins, flags, word >> 24, rows, moof + offset))
    return out


class Joiner:
    """Segments into the fragments of one MP4 that begins at its start."""

    def __init__(self, init: bytes, zero: float | None = None) -> None:
        self.scales = scales(init)
        self.number = 0
        self.zero = zero                    # where the first segment's time begins, in seconds

    def fragments(self, segment: bytes) -> Iterator[bytes]:
        """*segment* in fragments of ``FRAGMENT_S``, each track's samples of
        the same moment together. ValueError for one not written as the
        player writes them."""
        runs = _runs(segment)
        if not runs or any(r.track not in self.scales for r in runs):
            raise ValueError("a segment of nothing known")
        if self.zero is None:
            self.zero = min(r.begins / self.scales[r.track] for r in runs)
        first = min(r.begins / self.scales[r.track] for r in runs)
        places = [[0, r.begins, r.at] for r in runs]        # next sample, its time, its bytes
        until = first + FRAGMENT_S
        while any(p[0] < len(r.rows) for r, p in zip(runs, places, strict=True)):
            heads: list[tuple[_Run, int, list[tuple[int, ...]], bytes]] = []
            for run, place in zip(runs, places, strict=True):
                n, time, at = place
                stop, scale = n, self.scales[run.track]
                begins, start = time, at
                while stop < len(run.rows) and time / scale < until:
                    row = run.rows[stop]
                    time, at, stop = time + row[run.long], at + row[run.size], stop + 1
                if stop > n:
                    if at > len(segment):
                        raise ValueError("samples past the segment's end")
                    heads.append((run, begins, run.rows[n:stop], segment[start:at]))
                place[:] = [stop, time, at]
            until += FRAGMENT_S
            if heads:
                yield self._fragment(heads)

    def _fragment(self, heads: list[tuple[_Run, int, list[tuple[int, ...]], bytes]]) -> bytes:
        self.number += 1

        def moof(size: int) -> bytes:
            at, trafs = size + 8, []
            for run, begins, rows, body in heads:
                time = max(0, begins - round((self.zero or 0.0) * self.scales[run.track]))
                trun = struct.pack(">IIi", run.version << 24 | run.flags, len(rows), at) \
                    + b"".join(struct.pack(">%dI" % len(row), *row) for row in rows)
                trafs.append(_box(b"traf", _box(b"tfhd", run.head), _box(b"tfdt", struct.pack(">IQ", 1 << 24, time)),
                                  _box(b"trun", trun)))
                at += len(body)
            return _box(b"moof", _box(b"mfhd", struct.pack(">II", 0, self.number)), *trafs)
        head = moof(len(moof(0)))
        bodies = [body for *_rest, body in heads]
        return head + struct.pack(">I4s", sum(map(len, bodies)) + 8, b"mdat") + b"".join(bodies)


# -- the text ----------------------------------------------------------------------

def _seconds(hours: str | None, minutes: str, seconds: str, thousands: str) -> float:
    return int(hours or 0) * 3600 + int(minutes) * 60 + int(seconds) + int(thousands) / 1000


def _stamp(at: float) -> str:
    whole = max(0, round(at * 1000))
    return f"{whole // 3600000:02d}:{whole // 60000 % 60:02d}:{whole // 1000 % 60:02d}.{whole % 1000:03d}"


class Texts:
    """What every subtitle track of the run has said so far, and which of
    them the TV shows. Asked from the server's, the converter's and the
    cast's threads."""

    def __init__(self, chosen: dict[str, Any] | None = None) -> None:
        self._lock = threading.Lock()
        self._cues: dict[str, dict[tuple[float, float, str], str]] = {}
        self._sizes: dict[str, int] = {}
        self._entries: list[dict[str, str]] | None = None
        self.chosen = cast_player.Wanted.of(chosen)
        self.known = 0.0            # seconds of the film the text is known for
        self.ended = False
        self.slot = 0               # the one turned on
        self.asked: set[int] = set()
        self.covered = 0.0          # what the slot turned on knew of the film
        self.stale = False          # another language is wanted than that slot has

    def take(self, name: str, data: bytes) -> None:
        """One piece of a track, in WebVTT. A cue that lasts into the next
        piece is in both."""
        hit = _PIECE.match(name)
        if hit is None:
            return
        track = hit.group(1)
        lines, at, new = data.decode("utf-8", "replace").splitlines(), 0, []
        while at < len(lines):
            times = _TIMES.match(lines[at])
            at += 1
            if times is None:
                continue
            words = []
            while at < len(lines) and lines[at].strip():
                words.append(lines[at])
                at += 1
            if words:
                g = times.groups()
                new.append(((_seconds(*g[0:4]), _seconds(*g[4:8]), "\n".join(words)), g[8].strip()))
        with self._lock:
            mine = self._cues.setdefault(track, {})
            for cue, place in new:
                size = self._sizes.get(track, 0) + len(cue[2])
                if cue not in mine and size <= TEXT_MAX:
                    mine[cue], self._sizes[track] = place, size

    def listed(self, master: str) -> None:
        """The run's own playlist, which says what each track is."""
        with self._lock:
            self._entries = cast_player.subtitles_in(master)

    def choose(self, track: dict[str, Any] | None) -> None:
        """Another of the stream's subtitles, or None for none."""
        with self._lock:
            self.chosen, self.stale = cast_player.Wanted.of(track), True

    def _track(self) -> str:
        found = cast_player.find(self._entries or [], self.chosen) if self.chosen is not None else None
        return (found or {}).get("URI", "").removesuffix(".m3u8")

    def document(self, slot: int) -> bytes:
        """The text of the one chosen as far as it is known, for *slot*."""
        with self._lock:
            self.asked.add(slot)
            if slot == self.slot:
                self.covered, self.stale = self.known, False
            cues = sorted(self._cues.get(self._track(), {}).items())
        out = ["WEBVTT", ""]
        for (begins, ends, words), place in cues:
            out += [f"{_stamp(begins)} --> {_stamp(ends)} {place}".rstrip(), words, ""]
        return "\n".join(out).encode() + b"\n"

    def _said_at(self, begins: float, ends: float) -> bool:
        return any(a < ends and b > begins for a, b, _w in self._cues.get(self._track(), {}))

    def due(self, at: float) -> bool:
        """Whether the next slot is to be turned on, the TV being *at*
        seconds into what it was handed: late, with a quarter of what the
        converter is ahead by left, so that the slots last the film."""
        with self._lock:
            if self.slot >= SLOTS or self.chosen is None:
                return False
            if self.stale or not self.slot:
                return True
            if self.slot not in self.asked or self.known < self.covered + 1.0:
                return False            # not read yet, or nothing newer to read
            left = self.covered - at
            if left > max(LATE_S + 1.0, min(90.0, (self.known - at) / 4)):
                return False
            return left < LATE_S or not self._said_at(at - 0.2, at + 1.2)

    def spent(self, at: float) -> bool:
        """Whether there is newer text to show at *at* and no slot left."""
        with self._lock:
            if self.slot < SLOTS or self.chosen is None:
                return False
            return self.stale or self.known >= self.covered + 1.0 and self.covered - at < LATE_S

    def turned(self) -> int:
        """The next slot, about to be turned on."""
        with self._lock:
            self.slot += 1
            return self.slot

    @property
    def eager(self) -> bool:
        """The TV read slots nobody turned on: it reads them all as the film
        begins, when there is no text yet - this is not a way for it."""
        return any(n > self.slot + 1 for n in self.asked)


class Joined(cast_player.Folder):
    """The files of a run that is served as one MP4: the picture and the one
    sound in the main segments, the text to *texts* and never to the disk."""

    def __init__(self, path: str, texts: Texts, cap: int = 0) -> None:
        super().__init__(path, cap=cap)
        self.texts = texts
        self.zero: float | None = None      # where the film's time begins (Joiner)
        self._gone = 0

    def put(self, name: str | None, data: bytes | None, stopping: threading.Event) -> bool:
        if name is not None and name.startswith("text"):
            if data is not None:
                self.texts.take(name, data)
            return not stopping.is_set()
        if name == cast_player.MASTER and data is not None:
            self.texts.listed(data.decode("utf-8", "replace"))
        return super().put(name, data, stopping)

    def _read(self, playlist: bytes) -> None:
        super()._read(playlist)
        self.texts.known, self.texts.ended = self._seconds, self.ended

    def segment(self, number: int) -> bytes | None:
        """Segment *number*, or None while it is not made; those well behind
        it go."""
        try:
            with open(os.path.join(self.path, f"main-{number:05d}.m4s"), "rb") as file:
                data = file.read()
        except OSError:
            return None
        self.asked(f"main-{number:05d}.m4s")
        while self._gone < number - BEHIND:
            try:
                os.remove(os.path.join(self.path, f"main-{self._gone:05d}.m4s"))
            except OSError:
                pass
            self._gone += 1
        return data

    @property
    def oldest(self) -> int:
        """The first segment there still is."""
        return self._gone
