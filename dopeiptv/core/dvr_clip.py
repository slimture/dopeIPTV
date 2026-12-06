"""The last 30 seconds of a live channel, saved as a clip - from the app's
own rewind buffer (core/dvr_store.py): what was just watched, with no
connection of its own. No Qt.

``held`` says whether the buffer holds ``CLIP_S`` seconds before a moment
within one run (a reconnect's gap is never crossed); ``save`` copies them -
the segments from a little before the clip's start (so it begins on the key
frame at or before it, dvr_record.KeyframeStart) to the one the moment is
in - into a file that is made here alone (``O_EXCL``, no link followed),
each segment pinned while it is read. The window names the file as a
recording (core/recording.build_path), writes its sidecar and makes it an
MP4 through the recordings' own remux (core/rec_mp4.remux).
"""
from __future__ import annotations

import os
from pathlib import Path

from .dvr_record import KeyframeStart
from .dvr_store import Segment, SegmentStore

#: How long a clip is (s).
CLIP_S = 30.0
#: Read from this much before the clip's start: its key frame (s).
KEY_LEAD = 3.0
#: How much less than CLIP_S the buffer may hold and still offer it (s).
SLACK_S = 1.0


def _run_of(store: SegmentStore, at: float) -> tuple[int, float, float] | None:
    seg = store.segment_at(at)
    if seg is None:
        return None
    for run in store.runs():
        if run[0] == seg.run:
            return run
    return None


def held(store: SegmentStore | None, until: float | None, seconds: float = CLIP_S) -> bool:
    """Whether *store* holds *seconds* before wall-clock *until*, in the
    run *until* is in."""
    if store is None or until is None or store.closed:
        return False
    run = _run_of(store, until)
    if run is None:
        return False
    _r, first, last = run
    return first <= until - seconds + SLACK_S and until <= last + 1.0


def save(store: SegmentStore, path: str | Path, until: float,
         seconds: float = CLIP_S) -> int:
    """The *seconds* before *until* written into *path*, a file made here;
    the bytes written. OSError for a file that cannot be made, ValueError
    when the buffer does not hold them."""
    if not held(store, until, seconds):
        raise ValueError("the buffer does not hold them")
    end = store.segment_at(until)
    start = store.segment_at(max(0.0, until - seconds - KEY_LEAD))
    if end is None or start is None:
        raise ValueError("the buffer does not hold them")
    if start.run != end.run or start.seq > end.seq:
        start = next((s for s in _run_segments(store, end) if s.run == end.run), end)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL
                 | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o644)
    written = 0
    keyframe = KeyframeStart()
    at = [start]

    def moved(seg: Segment) -> None:
        at[0] = seg
    with os.fdopen(fd, "wb") as fh:
        for chunk in store.read_from(start.seq, stop=lambda: True, on_segment=moved):
            if at[0].seq > end.seq:
                break
            out = keyframe.feed(chunk)
            if out:
                fh.write(out)
                written += len(out)
        tail = keyframe.flush()
        if tail:
            fh.write(tail)
            written += len(tail)
    return written


def _run_segments(store: SegmentStore, end: Segment) -> list[Segment]:
    """The run's segments from its first held one: the first is where a
    clip that would start before the run begins starts."""
    out = []
    seq = end.seq
    while seq >= 0:
        seg = store.first_from(seq)
        if seg is None or seg.seq != seq or seg.run != end.run:
            break
        out.append(seg)
        seq -= 1
    out.reverse()
    return out
