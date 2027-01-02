"""Recordings saved as MP4 (Settings > Recording, off by default).

A recording is written as MPEG-TS, the only container that survives a
connection dropped halfway. Once it has ended well, the app's own player
(core/own_recorder.repack) copies it into an MP4 - stream copy, nothing
re-encoded, so it takes as long as reading the file once. Picture and sound go in;
the subtitles, teletext and data a channel sends cannot go in an MP4 and
stay only in a .ts - so with "Keep teletext and subtitles" (``SUBS_SETTING``)
a recording that has them stays a .ts.

The .ts is deleted only once the MP4 is plausibly whole: the player ended
well, nothing but subtitles and sounds that never came was left out, the MP4
lasts as long as the .ts and it is not absurdly small beside it. Anything else - no player or one that
fails, a codec MP4 cannot hold, too little room on the disk, the .ts gone
meanwhile - keeps the .ts as it is and leaves no half MP4 behind. The MP4 is written under a name the recordings list does not
show (``.mp4.part``) and renamed only when it passed; the title and
description beside it (``.info.json``) move with it.

A remux the app's closing cut short (``stop_all``), or that was due as it closed, is
kept in a small journal (``JOURNAL``) and done at the next start - as is
the command after the recording, which gets the final file.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, Callable, Protocol

from .dvr_ingest import NULL_PID, TS_PACKET, ts_offset
from .log import log
from .privacy import for_log

#: The setting: "true" saves recordings as MP4.
SETTING = "rec_save_mp4"
#: The setting: "true" keeps a recording with teletext or subtitles a .ts.
SUBS_SETTING = "rec_mp4_keep_subs"
#: Result.why of a recording kept as .ts for them - by choice, no failure.
SUBS_KEPT = "it has teletext or subtitles, which an MP4 cannot carry"
#: Result.why of one the app's closing cut short.
STOPPED = "the app closes"
#: Remuxes still to do (the app closed first): JSON list of entries.
JOURNAL = "rec_mp4_pending"
#: The MP4 while it is written; renamed once it passed.
PART = ".mp4.part"
#: What a file's name begins with while the player writes it: no recording's.
HIDDEN = ".dope-"
#: The title/description file beside a recording (RecordingManager).
INFO = ".info.json"
#: An MP4 smaller than this share of the .ts is not the whole of it. MPEG-TS
#: carries 5-25% of packet headers and padding, so a whole MP4 is well over.
MIN_SIZE_RATIO = 0.3
#: The MP4 may last this much less than the .ts: what is read of a .ts's
#: length is an estimate from its first and last timestamps.
DURATION_RATIO = 0.97
DURATION_SLACK_S = 3.0
#: Room left on the disk after the MP4 is written, so a recording still
#: going in the same folder is never the one that runs out.
SPARE_BYTES = 512 * 1024 * 1024
#: How long a remux may take: a minute, plus a second per 5 MB.
BASE_TIMEOUT_S = 60.0
#: A sound or a picture that stands still this long is missing.
HOLE_S = 5.0
#: How many places of a recording are looked at (``_looks``), and how much there.
LOOKS = 400
LOOK_BYTES = 188 * 1400
#: How many places are looked at for padding (``_padding``).
PADDING_LOOKS = 24
BYTES_PER_S = 5 * 1024 * 1024

class Readable(Protocol):
    def value(self, key: str, default: Any = None) -> Any: ...


class Settings(Readable, Protocol):
    def setValue(self, key: str, value: Any) -> None: ...  # noqa: N802 - Qt's name


def enabled(settings: Readable | None) -> bool:
    """Whether recordings are saved as MP4 (off unless the user said so)."""
    if settings is None:
        return False
    try:
        return str(settings.value(SETTING, "false")).lower() == "true"
    except Exception:
        return False


def keep_subs(settings: Readable | None) -> bool:
    """Whether a recording with teletext or DVB subtitles stays a .ts."""
    if settings is None:
        return False
    try:
        return str(settings.value(SUBS_SETTING, "false")).lower() == "true"
    except Exception:
        return False


def wanted(path: str) -> bool:
    """Whether *path* is a recording to remux: an MPEG-TS file."""
    return str(path or "").lower().endswith(".ts")


def part_path(src: str) -> str:
    """Where the MP4 for *src* is written until it passed."""
    return os.path.splitext(src)[0] + PART


def hidden_path(src: str) -> str:
    """Where the player writes the MP4 for *src*: it goes by the file's
    ending, so the file has a hidden name of its own until it is the part."""
    return os.path.join(os.path.dirname(src), HIDDEN + os.path.splitext(os.path.basename(src))[0] + ".mp4")


def drop_halves(src: str) -> None:
    """What an earlier remux of *src* left half-made - a crash, a power cut."""
    _drop(part_path(src))
    _drop(hidden_path(src))


def target(src: str, exists: Callable[[str], bool] = os.path.exists) -> str:
    """The MP4's name: the recording's own with .mp4 - its name template's
    folders and all - or "name (2).mp4"... when another file has it."""
    stem = os.path.splitext(src)[0]
    path, n = stem + ".mp4", 2
    while exists(path):
        path = f"{stem} ({n}).mp4"
        n += 1
    return path


@dataclass(frozen=True)
class Result:
    """How a remux went: *path* is the file the recording is now (the MP4,
    or the .ts kept), *why* empty when it is the MP4."""
    ok: bool
    path: str
    why: str = ""


def _own(src: str, part: str, timeout: float) -> tuple[int, str, float]:
    """The app's own player makes the MP4: (0, what an MP4 could not take,
    its length), or (1, why, 0)."""
    from . import own_recorder, player_exec
    if not player_exec.own_records():
        return 1, "the player cannot", 0.0
    making = hidden_path(src)
    code, said, recorder = own_recorder.repack(src, making, timeout)
    if code == 0:
        try:
            os.replace(making, part)
        except OSError as e:
            code, said = 1, type(e).__name__
    if code != 0:
        _drop(making)
    return code, said, recorder.seconds if recorder is not None else 0.0


def _drop(path: str) -> None:
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    except OSError as e:
        log.warning("recording: could not remove %s: %s", for_log(os.path.basename(path)),
                    for_log(e))


#: What the player calls the sound and picture an MP4 cannot take is no
#: MP4 of the recording; its subtitles may be left out.
_TEXTS = ("subtitle", "teletext", "text-tv", "dvb", "srt", "pgs", "vobsub", "ass", "webvtt", "tx3g")


#: How the player says that nothing at all came in a track it left out.
_EMPTY = "had nothing that could be saved in MP4"


def _only_texts(omitted: str) -> bool:
    return all(any(t in part.lower() for t in _TEXTS) for part in omitted.split(", ") if part)


def _without_silent(omitted: str, tracks: list[Any]) -> str:
    """*omitted* without the sounds a channel lists and never sends - as
    many as the .ts itself has no sound in, and never one that had some."""
    silent = sum(1 for t in tracks if t.kind == 1 and not t.sample_rate)
    kept = []
    for part in (p for p in omitted.split(", ") if p):
        if silent and part.endswith(_EMPTY):
            silent -= 1
            continue
        kept.append(part)
    return ", ".join(kept)


def _lost(src: str, said: str, seconds: float, part: str) -> str:
    """"" when nothing of *src* is missing in *part*, an MP4 of *seconds*
    that left out *said*, else what is."""
    from . import mp4_tracks, own_convert
    got = own_convert.look(src)
    said = _without_silent(said, got[1] if got is not None else [])
    if not _only_texts(said):
        return said
    if seconds <= 0:
        return "it has no length"
    want = float(got[0].seconds) if got is not None else 0.0
    clocks, sounds = _looks(src)
    if seconds < want * DURATION_RATIO - DURATION_SLACK_S:
        want -= _jumped(clocks)
        if seconds < want * DURATION_RATIO - DURATION_SLACK_S:
            return f"it lasts {seconds:.0f} s, the recording {want:.0f} s"
    # A channel that changed its sound or its picture on the way: an MP4's
    # track is of one kind, and what came after is silent, black or in a
    # track of its own that nobody would find.
    if any(len(kinds) > 1 for kinds in sounds.values()):
        return "the sound changed on the way"
    found = mp4_tracks.tracks(part) or []
    for track in found:
        if track.seconds < seconds * DURATION_RATIO - DURATION_SLACK_S:
            return f"a {track.kind} lasts {track.seconds:.0f} s of {seconds:.0f} s"
        # A hole the other tracks have too is the channel's own: nothing came.
        shared = min((t.hole for t in found if t is not track), default=0.0)
        if track.hole > HOLE_S + shared:
            return f"a {track.kind} is missing for {track.hole:.0f} s"
    return ""


def _packets(data: bytes) -> Iterator[bytes]:
    """The transport stream's packets in *data*, a stretch of one."""
    at = data.find(b"\x47")
    while 0 <= at < len(data) - 3 * 188:
        if data[at + 188] == data[at + 376] == 0x47:
            for p in range(at, len(data) - 187, 188):
                if data[p] != 0x47:
                    return
                yield data[p:p + 188]
            return
        at = data.find(b"\x47", at + 1)


def _clock(packet: bytes) -> float | None:
    """The packet's PCR in seconds."""
    if packet[3] & 0x20 and packet[4] >= 7 and packet[5] & 0x10:
        return int.from_bytes(packet[6:10], "big") * 2 / 90000
    return None


def _sound(packet: bytes) -> tuple[int, bytes] | None:
    """The PID and the kind (profile, rate, channels) of the AAC sound whose
    frame begins in the packet."""
    if not packet[1] & 0x40 or not packet[3] & 0x10:
        return None
    at = 4 + (1 + packet[4] if packet[3] & 0x20 else 0)
    if packet[at:at + 3] != b"\0\0\1" or at + 9 > 188 or packet[at + 3] & 0xE0 != 0xC0:
        return None
    at += 9 + packet[at + 8]
    if at + 4 > 188 or packet[at] != 0xFF or packet[at + 1] & 0xF6 != 0xF0:
        return None
    return (packet[1] & 0x1F) << 8 | packet[2], bytes((packet[at + 2] & 0xFD, packet[at + 3] & 0xC0))


def _looks(src: str) -> tuple[list[float], dict[int, set[bytes]]]:
    """The clock at LOOKS places in *src*, and the kinds of AAC of each PID."""
    clocks: list[float] = []
    sounds: dict[int, set[bytes]] = {}
    try:
        with open(src, "rb") as fh:
            step = max(LOOK_BYTES, os.path.getsize(src) // LOOKS)
            for i in range(LOOKS):
                fh.seek(i * step)
                data = fh.read(LOOK_BYTES)
                if not data:
                    break
                clock = None
                for packet in _packets(data):
                    if clock is None:
                        clock = _clock(packet)
                    kind = _sound(packet)
                    if kind is not None:
                        sounds.setdefault(kind[0], set()).add(kind[1])
                if clock is not None:
                    clocks.append(clock)
    except OSError:
        pass
    return clocks, sounds


def _jumped(clocks: list[float]) -> float:
    """How many seconds a recording's own length counts that nothing was sent
    in: the clock leapt where the provider dropped out, or began anew, and an
    MP4 has no such holes."""
    steps = [b - a for a, b in zip(clocks, clocks[1:], strict=False)]
    forward = sorted(s for s in steps if s > 0)
    if not forward:
        return 0.0
    usual = forward[len(forward) // 2]
    held = sum(s if 0 <= s <= 3 * usual + 1 else usual for s in steps)
    return max(0.0, (max(clocks) - min(clocks)) - held)


#: The remuxes running now, each with whether it was told to stop.
_running: dict[str, bool] = {}
_quiet = threading.Condition()


def stop_all(wait: float = 2.0) -> int:
    """The app closes: every remux running now is ended, its .ts kept and
    nothing left of the MP4. Waits for them, *wait* seconds at most. How
    many there were."""
    from . import own_recorder
    end = time.monotonic() + wait
    with _quiet:
        count = len(_running)
        for src in _running:
            _running[src] = True
        while _running:
            own_recorder.stop_repacks()         # one that only now began, too
            left = end - time.monotonic()
            if left <= 0:
                break
            _quiet.wait(min(0.1, left))
    return count


def remux(src: str, free: Callable[[str], int] | None = None, keep_subtitles: bool = False) -> Result:
    """``_remux``, which ``stop_all`` can end (why: STOPPED)."""
    with _quiet:
        _running[src] = False
    stopped = False
    try:
        result = _remux(src, free, keep_subtitles)
    finally:
        with _quiet:
            stopped = _running.pop(src, False)
            _quiet.notify_all()
    return Result(False, result.path, STOPPED) if stopped and not result.ok else result


def _remux(src: str, free: Callable[[str], int] | None, keep_subtitles: bool) -> Result:
    """*src* into an MP4 beside it, and *src* deleted once the MP4 passed;
    *src* kept, and nothing left of the MP4, otherwise. Never raises for a
    file or a player that fails: the Result says why. *keep_subtitles*: a
    recording with teletext or subtitles is left a .ts (why: SUBS_KEPT)."""
    drop_halves(src)            # they take the room it needs
    try:
        size = os.path.getsize(src)
    except OSError as e:
        return Result(False, src, f"the recording is not there: {e}")
    part = part_path(src)
    room = free(os.path.dirname(src) or ".") if free is not None else \
        shutil.disk_usage(os.path.dirname(src) or ".").free
    if room < size * 1.05 + SPARE_BYTES:
        return Result(False, src, "too little room on the disk for the MP4")
    code, said, seconds = _own(src, part, BASE_TIMEOUT_S + size / BYTES_PER_S)
    if code == 0 and said and keep_subtitles and _only_texts(said):
        _drop(part)
        return Result(False, src, SUBS_KEPT)
    if code == 0:
        said = _lost(src, said, seconds, part)
    if code == 0 and not said:
        made = os.path.getsize(part)
        if made < size * MIN_SIZE_RATIO and made < size * (1 - _padding(src, size)) * MIN_SIZE_RATIO:
            said = f"it is only {made / 1e6:.1f} MB of the recording's {size / 1e6:.1f}"
    if code == 0 and not said:
        log.info("recording: the MP4 is made by dopeplayer")
        return _keep(src, part)
    _drop(part)
    return Result(False, src, f"the player made no MP4: {said}")


def _padding(src: str, size: int) -> float:
    """The share of *src* that is null packets, from a few places in it: a
    channel sent at an even rate may be mostly that, and no MP4 carries it."""
    nulls = packets = 0
    with open(src, "rb") as fh:
        for k in range(PADDING_LOOKS):
            fh.seek(size * k // PADDING_LOOKS // TS_PACKET * TS_PACKET)
            data = fh.read(LOOK_BYTES)
            at = ts_offset(data)
            if at is None:
                continue
            for i in range(at, len(data) - 3, TS_PACKET):
                packets += 1
                nulls += (data[i + 1] & 0x1F) << 8 | data[i + 2] == NULL_PID
    return nulls / packets if packets else 0.0


def _keep(src: str, part: str) -> Result:
    """*part* passed: the recording from here on."""
    if not os.path.exists(src):
        # Deleted or moved while it was copied: the MP4 is of nothing kept.
        _drop(part)
        return Result(False, src, "the recording was moved or deleted meanwhile")
    final = target(src)
    try:
        os.replace(part, final)
    except OSError as e:
        _drop(part)
        return Result(False, src, f"the MP4 could not be named: {e}")
    moved_info = False
    if os.path.exists(src + INFO):
        try:
            os.replace(src + INFO, final + INFO)
            moved_info = True
        except OSError as e:
            log.warning("recording: its info stays with the .ts: %s", for_log(e))
    try:
        os.remove(src)
    except OSError as e:
        # Open elsewhere (Windows). Leave evidence of the same airing for
        # retention. Never infer ownership of another file from its name.
        if moved_info and not os.path.islink(final + INFO):
            try:
                os.link(final + INFO, src + INFO)
            except OSError:
                pass
        log.warning("recording: saved as MP4, the .ts could not be removed: %s", for_log(e))
    return Result(True, final)


#: Of the remuxes whose recording's folder is away, so many are remembered.
AWAY_MAX = 50


def folder_away(ts: str) -> bool:
    """Whether the folder of the recording *ts* is not there, or is empty
    as the place a disk is mounted on is without it."""
    try:
        with os.scandir(os.path.dirname(ts)) as it:
            return next(it, None) is None
    except OSError:
        return True


class Journal:
    """The remuxes still to do, kept in the settings: each recording's
    .ts, its title and channel (for the command after it)."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def items(self) -> list[dict]:
        # The other recorder (the window, a server) writes the same list:
        # read as it is in the file, or its entry is written over.
        sync = getattr(self._settings, "sync", None)
        try:
            if callable(sync):
                sync()
            data = json.loads(self._settings.value(JOURNAL, "") or "[]")
        except (TypeError, ValueError):
            data = []
        return [e for e in (data if isinstance(data, list) else [])
                if isinstance(e, dict) and isinstance(e.get("ts"), str) and e["ts"]]

    def get(self, ts: str) -> dict | None:
        return next((e for e in self.items() if e["ts"] == ts), None)

    def add(self, ts: str, title: str = "", channel: str = "") -> None:
        items = [e for e in self.items() if e["ts"] != ts]
        items.append({"ts": ts, "title": title or "", "channel": channel or ""})
        self._save(items)

    def done(self, ts: str) -> None:
        items = self.items()
        keep = [e for e in items if e["ts"] != ts]
        if len(keep) != len(items):
            self._save(keep)

    def _save(self, items: list[dict]) -> None:
        self._settings.setValue(JOURNAL, json.dumps(items) if items else "")
        sync = getattr(self._settings, "sync", None)
        if callable(sync):
            sync()
