"""The app's own player in tests: what needs its library is skipped only
where it is not there; ``no_program`` fails a test that starts a program
where the player is to do the work."""
from __future__ import annotations

import os
import subprocess
import time
from types import SimpleNamespace

import pytest

from dopeiptv.core import own_convert

needs_player = pytest.mark.skipif(not own_convert.available(), reason="needs dopeplayer's library")

#: Three seconds of picture (MPEG-2, 64x48) and sound in a transport stream.
CLIP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "tiny.ts")


def playing_core(**options):
    """A core that plays, to no sound card (*options* over the app's)."""
    if not own_convert.available():
        pytest.skip("needs dopeplayer's library")
    from dopeiptv.media.players import throwaway_mpv
    core = throwaway_mpv(sound=True, **options)
    core["ao"] = "null"
    return core


def until(true, seconds: float = 20.0) -> bool:
    """Whether *true*() came within *seconds*."""
    end = time.monotonic() + seconds
    while not (got := bool(true())) and time.monotonic() < end:
        time.sleep(0.02)
    return got


def plays(core, seconds: float = 20.0) -> bool:
    """Whether what *core* was given came to its first moment."""
    return until(lambda: core.time_pos is not None, seconds)


def no_program(monkeypatch) -> list:
    """Every program started from now on, in a list a test asserts empty."""
    started: list = []
    real = subprocess.Popen

    def watch(cmd, *a, **kw):
        started.append(cmd)
        return real(cmd, *a, **kw)
    monkeypatch.setattr(subprocess, "Popen", watch)
    return started


def track(kind: str, codec: str, **more) -> SimpleNamespace:
    """A track as dopeplayer.look names one ("video", "audio", "text")."""
    out = {"kind": ("video", "audio", "text").index(kind), "codec": codec.encode(), "width": 0,
           "height": 0, "channels": 0, "language": b"", "name": b"", "is_default": 0, "forced": 0,
           "hearing_impaired": 0, "text_number": -1}
    out.update({k: v.encode("utf-8", "surrogatepass") if isinstance(v, str) else v for k, v in more.items()})
    return SimpleNamespace(**out)


def found(container: str, seconds: float, *tracks) -> tuple:
    """What own_convert.look gives of a file."""
    return SimpleNamespace(container=container.encode(), seconds=seconds), list(tracks)


class Job:
    """A conversion that never gets anywhere, or ends as told."""

    error = ""

    def __init__(self, source=None, to=None, form="", options=None, start=0.0, on_end=None) -> None:
        self.source, self.to, self.form = source, to, form
        self.options, self.start, self.code = dict(options or {}), start, None

    def poll(self):
        return self.code

    def kill(self) -> None:
        self.code = 1
