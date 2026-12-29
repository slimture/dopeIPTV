"""Nerd: the highest quality an adaptive (HLS) stream plays at.

An HLS stream lists several versions of itself - 1080p at 6 Mbit/s, 720p at
3, ... - and the player chooses among them by itself, within two limits:

    Best       nothing at all: the player's own choice, as without Nerd
    a bitrate  hls-bitrate=<bits>: the best version announced at or below it
    Lowest     hls-bitrate=min
    1080p ...  max-height=1080: the best version with no more lines, with
               the bitrate beside it where both are set

A stream that is not adaptive has nothing to choose among and plays as it
is.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable

from .num import whole

if TYPE_CHECKING:               # core.nerd imports this module, nerd_check imports nerd
    from .nerd_check import Check

#: (stored value, label) of the choices; the empty one is Best.
QUALITIES = ("", "1080", "720", "480", "lowest")
HEIGHTS = {"1080": 1080, "720": 720, "480": 480}


@dataclass(frozen=True)
class Cap:
    height: int = 0          # the most lines; 0: any
    bits: int = 0            # the most bits per second announced; 0: any
    lowest: bool = False

    @property
    def active(self) -> bool:
        return self.lowest or self.height > 0 or self.bits > 0


def cap_of(quality: str | None, kbps: int | str | None = 0) -> Cap:
    """The cap the Nerd page's two settings ask for (*kbps*: kbit/s)."""
    q = str(quality or "").strip().lower().rstrip("p")
    bits = max(0, whole(kbps or 0, 0, hi=10_000_000)) * 1000
    if q == "lowest":
        return Cap(lowest=True)
    return Cap(height=HEIGHTS.get(q, 0), bits=bits)


def options_of(cap: Cap) -> list[tuple[str, str]]:
    """What the player is told for *cap* (nothing for Best)."""
    if cap.lowest:
        return [("hls-bitrate", "min")]
    out = [("hls-bitrate", str(cap.bits))] if cap.bits else []
    if cap.height:
        out.append(("max-height", str(cap.height)))
    return out


def describe(cap: Cap) -> str:
    """*cap* in a few words (English: logs, details)."""
    if cap.lowest:
        return "the lowest quality"
    parts = [f"{cap.height}p"] if cap.height else []
    if cap.bits:
        parts.append(f"{cap.bits // 1000} kbit/s")
    return " and ".join(parts) if parts else "the best quality"


# -- the line under the setting ------------------------------------------------------

def check(cap: Cap, make_mpv: Callable[[], Any] | None = None) -> Check:
    """Does the player take what *cap* needs - and what the cap does, in a
    line."""
    from . import nerd_check as nc
    if not cap.active:
        return nc.Check(nc.INFO, "nerd_ck_hls_best")
    pairs = options_of(cap)
    tried = nc.check_options(pairs, make_mpv=make_mpv)
    detail = "\n".join([f"Cap: {describe(cap)}",
                        "The player: " + ", ".join(f"{k}={v}" for k, v in pairs),
                        "Streams that are not adaptive (HLS) are not affected.", "", tried.detail])
    if tried.state == nc.FAIL:
        return nc.Check(nc.FAIL, "nerd_ck_hls_refused", {}, detail)
    if tried.state == nc.INFO:          # no player to try it on
        return nc.Check(nc.INFO, tried.key, dict(tried.params), detail)
    if cap.lowest:
        return nc.Check(nc.OK, "nerd_ck_hls_lowest", {}, detail)
    # The numbers read the same in every language.
    what = " · ".join(([f"{cap.height}p"] if cap.height else [])
                      + ([f"{cap.bits // 1000} kbit/s"] if cap.bits else []))
    return nc.Check(nc.OK, "nerd_ck_hls_cap", {"what": what}, detail)
