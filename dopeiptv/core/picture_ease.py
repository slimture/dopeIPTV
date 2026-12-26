"""An easier way of drawing the picture for a computer that cannot keep up,
no Qt.

mpv scales the picture with care since 0.37 (Lanczos, dithering, a
downscaling of its own): nothing for a graphics card, but far too much for a
processor that draws by itself, as in most virtual machines. Four cores lost
30 of 50 frames a second to it, and none with ``EASY`` - mpv's own "fast"
profile, option by option. Only how the picture is scaled changes: which
frames are drawn, and when, is mpv's as before.

- ``software``: the OpenGL that draws names itself a software one
  (``SOFTWARE``). The picture starts out easy (media/video_surface.py's
  ``make_render_context``, every surface's).
- ``Trial``: a weak graphics card cannot be told by its name, so the drops
  tell. A steady loss of frames has the easy way tried for a moment; it is
  kept when the loss at least halves, else what was there is put back - a
  slow screen or a processor that cannot decode loses frames just the same,
  and nobody's picture gets softer for nothing. Once kept, every core made
  afterwards in this run starts easy (``note_kept``).

What the person typed among mpv's options themselves is theirs, left alone
(core/nerd.typed_keys).
"""
from __future__ import annotations

from typing import Any, Iterable

from .log import log

#: mpv's "fast" profile (0.42), spelled out: "profile" is not one the app sets.
EASY: tuple[tuple[str, str], ...] = (
    ("scale", "bilinear"), ("dscale", "bilinear"), ("dither", "no"),
    ("correct-downscaling", "no"), ("linear-downscaling", "no"),
    ("sigmoid-upscaling", "no"), ("hdr-compute-peak", "no"),
)
#: What a software OpenGL calls itself: Mesa's (llvmpipe, softpipe, the old
#: "Software Rasterizer"), SwiftShader, Windows' own and Apple's.
SOFTWARE = ("llvmpipe", "softpipe", "software rasterizer", "swiftshader", "gdi generic",
            "microsoft basic render", "apple software renderer")

_kept = [False]
_MARK = "_dopeiptv_easy"


def _mark(core: Any, easy: bool) -> None:
    try:
        # Past python-mpv's own __setattr__, which would make it a property
        # of mpv's.
        object.__setattr__(core, _MARK, easy)
    except Exception as e:
        log.debug("picture: the core keeps no mark: %s", e)


def software(renderer: Any) -> bool:
    """Whether the OpenGL that names itself *renderer* draws on the processor."""
    name = str(renderer or "").lower()
    return any(each in name for each in SOFTWARE)


def note_kept(kept: bool = True) -> None:
    """The easy way helped here: cores made from now on start with it."""
    _kept[0] = kept


def kept() -> bool:
    return _kept[0]


def _theirs() -> set[str]:
    try:
        from . import nerd
        return nerd.current().typed_keys()
    except Exception as e:
        log.debug("picture: the person's own options not read: %s", e)
        return set()


def is_easy(core: Any) -> bool:
    """Whether *core* was told to draw the easy way (``ease``)."""
    # Not getattr: python-mpv would ask mpv for a property of that name.
    return bool(getattr(core, "__dict__", {}).get(_MARK, False))


def ease(core: Any, theirs: Iterable[str] | None = None) -> list[tuple[str, Any]]:
    """*core* told to draw the easy way, and what it had, for ``put_back``.
    An option this libmpv does not know is skipped, never fatal."""
    own = set(_theirs() if theirs is None else theirs)
    had: list[tuple[str, Any]] = []
    for name, value in EASY:
        if name in own:
            continue
        try:
            before = core[name]
            core[name] = value
        except Exception as e:
            log.debug("picture: mpv option %s skipped: %s", name, e)
            continue
        had.append((name, before))
    _mark(core, bool(had))
    return had


def put_back(core: Any, had: Iterable[tuple[str, Any]]) -> None:
    for name, value in had:
        try:
            core[name] = value
        except Exception as e:
            log.debug("picture: mpv option %s not put back: %s", name, e)
    _mark(core, False)


class Trial:
    """Whether the easy way helps this computer, from the player's numbers
    every couple of seconds (``feed``): "ease" - try it -, then "keep" or
    "back"; "" is nothing to do. A stream has one trial, a run ``TRIES``."""

    GRACE_S = 4.0       # after a start, a seek, a pause, a change of the scaling
    WINDOW_S = 8.0
    SHARE = 0.15        # of the frames lost: seen by anyone
    HELPED = 0.5        # kept when at most this much of the loss is left
    TRIES = 3
    FPS = 25.0          # when the stream says none

    def __init__(self) -> None:
        self.trying = False
        self.done = False
        self._left = self.TRIES
        self._stream_done = False
        self._before = 0.0
        self._fresh()

    def _fresh(self) -> None:
        self._since: float | None = None
        self._first: tuple[float, int] | None = None

    def stream(self) -> str:
        """Another stream: "back" when a trial was cut short - two streams'
        losses say nothing about the scaling."""
        self._fresh()
        self._stream_done = False
        cut, self.trying = self.trying, False
        return "back" if cut else ""

    def feed(self, now: float, drops: Any, fps: Any, *, playing: bool) -> str:
        if self.done or self._stream_done:
            return ""
        try:
            n = int(drops)
        except (TypeError, ValueError):
            n = -1
        if not playing or n < 0:
            self._fresh()
            return ""
        if self._since is None:
            self._since = now
        if now - self._since < self.GRACE_S:
            return ""
        if self._first is None or n < self._first[1]:   # a counter started over
            self._first = (now, n)
            return ""
        span = now - self._first[0]
        if span < self.WINDOW_S:
            return ""
        try:
            rate = float(fps)
        except (TypeError, ValueError):
            rate = 0.0
        if not 1.0 <= rate <= 240.0:
            rate = self.FPS
        share = (n - self._first[1]) / (rate * span)
        if not self.trying:
            self._first = (now, n)
            if share < self.SHARE:
                return ""
            self.trying, self._before = True, share
            self._fresh()
            return "ease"
        self.trying = False
        self._stream_done = True
        if share <= self._before * self.HELPED:
            self.done = True
            return "keep"
        self._left -= 1
        self.done = self._left <= 0
        return "back"
