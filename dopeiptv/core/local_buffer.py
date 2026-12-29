"""Use only contiguous ranges that the player can actually seek within its cache."""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any


@dataclass(frozen=True)
class BufferWindow:
    start: float
    end: float

    @property
    def duration(self) -> float:
        return self.end - self.start

    def clamp(self, target: float) -> float:
        # Leave a small margin for audio/video packet and keyframe rounding.
        margin = min(0.25, self.duration / 4)
        return max(self.start + margin, min(self.end - margin, target))


# How the rewind buffer of a live channel is sized (Settings -> Playback).
# The player sizes it in bytes, not time: a minute of an HD channel (~8 Mbit/s), so
# the setting's minutes hold for HD and a lighter channel gets more - the
# DVR row shows the time that actually fits.
BYTES_PER_MINUTE = 60 * 1024 * 1024
# The player keeps it in memory, up to this; dopeIPTV's own buffer on disk
# (core/dvr_session.py) goes further.
MEMORY_MAX_MINUTES = 10

#: Nerd > Player: live channels rewound in the player's own memory, as before
#: dopeIPTV kept them itself on disk - for a provider whose streams the app's
#: own buffer does not suit. Read only while Nerd is on.
PLAYER_KEY = "nerd_rewind_player"
_TRUE = ("1", "true", "yes", "on")


def _flag(settings: Any, key: str) -> bool:
    try:
        return str(settings.value(key, "false")).strip().lower() in _TRUE
    except Exception:
        return False


def own_buffer(settings: Any) -> bool:
    """Whether live channels rewind in dopeIPTV's own buffer on disk
    (core/dvr_session.py) - everyone's way, unless Nerd says the player's
    memory (PLAYER_KEY, only while Nerd is on). A channel in the HLS format
    is the player's whatever this says (media/dvr_player.py)."""
    if settings is None:
        return False
    return not (_flag(settings, "nerd_enabled") and _flag(settings, PLAYER_KEY))


def rewind_off(settings: Any) -> bool:
    """Settings > Playback > Rewind live channels is Off: no rewind buffer
    of either kind - a live channel plays straight from the provider
    (media/embedded.py's _play_arm), and what reads the buffer (teletext,
    stream analysis) says why there is none."""
    if settings is None:
        return False
    try:
        return int(str(settings.value("live_rewind_minutes", "2")).strip()) <= 0
    except (TypeError, ValueError, AttributeError):
        return False


def rewind_bytes(minutes: int) -> int:
    """demuxer-max-back-bytes for a live channel the player rewinds itself,
    in its memory: at most MEMORY_MAX_MINUTES."""
    return max(0, min(minutes, MEMORY_MAX_MINUTES)) * BYTES_PER_MINUTE


# The player's seekable range ends at the last keyframe it holds, so at the live
# edge the playhead runs ahead of it by up to a keyframe interval: 0.8 s with
# a 2 s one on Linux, and IPTV channels use up to about 5 s. Half a second
# lost the window in one poll of eight there - a dropped arrow key, a DVR row
# that blinked away under the pointer.
LIVE_EDGE_SLACK = 5.0

# Behind live by this much, LIVE opens the channel again instead of seeking
# to the end of the buffer. Well above a keyframe interval and network jitter.
LIVE_REOPEN_LAG = 20.0


class LiveLag:
    """How far the end of a live channel's buffer is behind the channel.

    The player stops reading once its forward cache holds the network buffer, so
    while the user is paused or rewound the channel runs on without it: the
    end of the buffer stands still while the clock does not, and LIVE can
    only reach what had arrived. The smallest (clock - buffer end) seen is the
    live edge; how far the current one is above it is the lag.
    """

    # The end moving back, or this much more than the clock: a timestamp jump
    # or a range after a gap, which says nothing about the channel's pace.
    JUMP = 30.0

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._edge: float | None = None
        self._last: tuple[float, float] | None = None
        self.lag = 0.0

    def observe(self, clock: float, end: float) -> float:
        if self._last is not None:
            last_clock, last_end = self._last
            moved = end - last_end
            if moved < -1.0 or moved > clock - last_clock + self.JUMP:
                self._edge = None
        self._last = (clock, end)
        offset = clock - end
        if self._edge is None or offset < self._edge:
            self._edge = offset
        self.lag = offset - self._edge
        return self.lag


def buffer_window(state: Any, position: float | None) -> BufferWindow | None:
    """Merge overlapping cache ranges, then choose the one under the playhead."""
    if not isinstance(state, dict) or position is None or not math.isfinite(position):
        return None
    raw = state.get("seekable-ranges")
    if not isinstance(raw, list):
        return None
    ranges = []
    for item in raw:
        try:
            start, end = float(item["start"]), float(item["end"])
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(start) and math.isfinite(end) and end > start:
            ranges.append((start, end))
    merged: list[tuple[float, float]] = []
    for start, end in sorted(ranges):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    for start, end in merged:
        if (start - 0.5 <= position <= end + LIVE_EDGE_SLACK
                and end - start >= 1):
            return BufferWindow(start, end)
    return None
