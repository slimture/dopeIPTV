"""What plays and how, said where it is looked for, no Qt: Stats for nerds
(media/stats_overlay.py), Nerd > Diagnostics (ui/nerd_settings.diagnostics)
and the error report's versions (core/report.system_lines).

- ``version`` - the libmpv the player runs: mpv's own version and its
  FFmpeg as a core says them, and the client API python-mpv found;
- ``decoder`` - what decodes the picture now, from mpv's ``hwdec-current``
  through core/hwdec.in_use (the processor, the graphics card copying back,
  the graphics card directly; nothing while no picture plays), in a
  report's words (``decoder_words``) or Stats for nerds' (``decoder_short``);
- ``sharpen`` - Settings' Sharpen as the core has it, only when it is not 0:
  it adds grain to compressed TV, so a report of a grainy picture says it;
- ``lines`` - the three as Diagnostics and the report say them, of the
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
    """The libmpv the player runs: "mpv 0.37.0, FFmpeg 6.1.1 (client API
    2.2)" - "not started yet" before a core said it; the client API only
    when *api* is one ((2, 2), python-mpv's MPV_VERSION)."""
    mpv = _text(_read(core, "mpv_version")) or "not started yet"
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
    out = [f"mpv: {version(core, api)}",
           f"Decoding now: {decoder_words(*decoder(core))}"]
    sharp = sharpen(core)
    if sharp is not None:
        out.append(f"Sharpen: {sharp:.1f} (adds grain on compressed TV)")
    return out
