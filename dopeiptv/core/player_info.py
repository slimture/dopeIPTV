"""What plays and how, said where it is looked for, no Qt: Stats for nerds
(media/stats_overlay.py), Nerd > Diagnostics (ui/nerd_settings.diagnostics)
and the error report's versions (core/report.system_lines).

- ``version`` - the player: the app's own, dopeplayer, and its library's
  API as the core says it; of a libmpv its version, its FFmpeg and the
  client API python-mpv found;
- ``decoder`` - what decodes the picture now, from mpv's ``hwdec-current``
  through core/hwdec.in_use (the processor, the graphics card copying back,
  the graphics card directly; nothing while no picture plays), in a
  report's words (``decoder_words``) or Stats for nerds' (``decoder_short``);
- ``sharpen`` - Settings' Sharpen as the core has it, only when it is not 0:
  it adds grain to compressed TV, so a report of a grainy picture says it;
- ``pixels`` and ``colour`` - how the picture's points and colours are kept,
  as the app's own player says it (its ``figures``): bits and 4:2:0, SDR or
  HDR, Dolby Vision's profile, the matrix and the range; ``sound`` - its
  codec, and Atmos;
- ``lines`` - all of it as Diagnostics and the report say them, of the
  docked player's core: the player is handed in as it is made (``watch``),
  held weakly, and its core read only when the lines are asked.

Display only: it reads properties and sets nothing on any core.
"""
from __future__ import annotations

import weakref
from typing import Any

from . import hwdec
from .num import number

#: A version as mpv says it, cut to this many characters.
TEXT_MAX = 80
#: Sharpen's range in Settings; a value under SHARPEN_LEAST is 0.
SHARPEN_MAX = 3.0
SHARPEN_LEAST = 0.05

_WORDS = {hwdec.CPU: "the processor (software)",
          hwdec.COPY: "the graphics card, copying back ({name})",
          hwdec.ZERO_COPY: "the graphics card, directly ({name})"}
_SHORT = {hwdec.CPU: "software",
          hwdec.COPY: "{name} (GPU, copy-back)",
          hwdec.ZERO_COPY: "{name} (GPU, direct)"}

#: What dope-figures' "hdr" is called.
_HDR = {0: "SDR", 1: "HDR10 (PQ)", 2: "HLG"}
#: What dope-figures' other numbers are called (dope_info in dopeplayer.h).
_MATRIX: dict[Any, str] = {1: "RGB", 2: "Dolby Vision", 601: "BT.601", 709: "BT.709", 2020: "BT.2020"}
_PRIMARIES: dict[Any, str] = {3: "P3", 709: "BT.709", 2020: "BT.2020"}
_RANGE: dict[Any, str] = {1: "limited range", 2: "full range"}
_SAMPLING: dict[Any, str] = {400: "grey", 420: "4:2:0", 422: "4:2:2", 444: "4:4:4"}

_watched: list[weakref.ReferenceType] = []


def _read(core: Any, name: str) -> Any:
    """A property of *core* read as the player reads them (python-mpv's
    attribute: m.hwdec_current), None for one it has not or cannot say."""
    if core is None:
        return None
    try:
        return getattr(core, name)
    except Exception:
        return None


def _text(value: Any) -> str:
    """A word mpv said, printable and short."""
    if value is None or isinstance(value, bool):
        return ""
    text = "".join(c for c in str(value) if c.isprintable()).strip()
    return text[:TEXT_MAX]


def version(core: Any = None, api: Any = None) -> str:
    """The player that runs: "dopeplayer (library API 1)"; a libmpv "mpv
    0.37.0, FFmpeg 6.1.1 (client API 2.2)" - "not started yet" before a core said it; the client API only
    when *api* is one ((2, 2), python-mpv's MPV_VERSION)."""
    mpv = _text(_read(core, "mpv_version")) or "not started yet"
    if mpv == "dopeplayer":     # no FFmpeg in it: that answer is only for the stream keys
        own = number(_read(core, "dope_api"), None, lo=0, hi=10 ** 6)
        return mpv if own is None else f"{mpv} (library API {int(own)})"
    ffmpeg = _text(_read(core, "ffmpeg_version"))
    out = f"{mpv}, FFmpeg {ffmpeg}" if ffmpeg else mpv
    try:
        major, minor = (int(p) for p in api)
        out += f" (client API {major}.{minor})"
    except (TypeError, ValueError):
        pass
    return out


def decoder(core: Any) -> tuple[str, str]:
    """(what decodes the picture now, mpv's name for it) - hwdec.in_use's
    answer for *core*: a picture is playing while mpv has its parameters."""
    params = _read(core, "video_params")
    current = _read(core, "hwdec_current") if params is not None else None
    return hwdec.in_use(current, params is not None)


def decoder_words(kind: str, name: str) -> str:
    """What decodes now, as Diagnostics and the report say it."""
    word = _WORDS.get(kind)
    return word.format(name=name) if word else "nothing (no picture playing)"


def decoder_short(kind: str, name: str) -> str:
    """What decodes now, as Stats for nerds' line says it."""
    word = _SHORT.get(kind)
    return word.format(name=name) if word else "—"


def sharpen(core: Any) -> float | None:
    """Sharpen as *core* has it, or None while it is 0 (or this libmpv has
    none)."""
    value = number(_read(core, "sharpen"), None, lo=-SHARPEN_MAX, hi=SHARPEN_MAX)
    if value is None or abs(value) < SHARPEN_LEAST:
        return None
    return value


def figures(core: Any) -> dict | None:
    """The app's own player's counts (media/dope_core), None for another."""
    got = _read(core, "dope_figures")
    return got if isinstance(got, dict) else None


def colour(own: dict) -> str:
    """The picture's colour: "HDR10 (PQ) · BT.2020 · limited range"; the
    primaries too where they are others than the matrix's, and Dolby Vision
    with its profile first."""
    matrix, primaries = _MATRIX.get(own.get("matrix")), _PRIMARIES.get(own.get("primaries"))
    same = own.get("matrix") == own.get("primaries") or (own.get("matrix"), own.get("primaries")) == (601, 709)
    dolby = own.get("dolby_vision")
    if dolby:
        matrix = None if own.get("matrix") == 2 else matrix     # said once
    said = [f"Dolby Vision {dolby}" if dolby else None, _HDR.get(own["hdr"]), matrix, None if same or not primaries else f"primaries {primaries}",
            _RANGE.get(own.get("range"))]
    return " · ".join(x for x in said if x) or "—"


def sound(own: dict, codec: str) -> str:
    """The sound that plays, with Atmos where it has it: "eac3 · Atmos"."""
    return f"{codec} · Atmos" if own.get("atmos") and codec not in ("", "—") else codec


def pixels(own: dict) -> str:
    """How the picture's points are kept: "10-bit 4:2:0", "" not known."""
    sampling = _SAMPLING.get(own.get("sampling"))
    return f"{own['depth']}-bit {sampling}" if own.get("depth") and sampling else ""


def watch(owner: Any) -> None:
    """The docked player whose core (``owner.video.mpv``) the lines read:
    held weakly, the last one handed in."""
    try:
        ref = weakref.ref(owner)
    except TypeError:
        return
    _watched[:] = [ref]


def watched_core() -> Any:
    """The watched player's core now, or None."""
    owner = _watched[0]() if _watched else None
    if owner is None:
        return None
    try:
        return getattr(getattr(owner, "video", None), "mpv", None)
    except Exception:
        return None


def lines(core: Any = None, api: Any = None) -> list[str]:
    """The player's lines for Diagnostics and the report, of *core* - the
    watched player's when none is given."""
    if core is None:
        core = watched_core()
    out = [f"Player: {version(core, api)}",
           f"Decoding now: {decoder_words(*decoder(core))}"]
    own = figures(core)
    if own and pixels(own):
        out.append(f"Picture now: {pixels(own)} · {colour(own)}")
    sharp = sharpen(core)
    if sharp is not None:
        out.append(f"Sharpen: {sharp:.1f} (adds grain on compressed TV)")
    return out
