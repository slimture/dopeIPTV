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


def app_player(monkeypatch) -> None:
    """The player named as the app's own start names it, for what records
    and repacks (player_exec.own_core)."""
    if not own_convert.available():
        pytest.skip("needs dopeplayer's library")
    from dopeiptv.core import player_exec
    from dopeiptv.media import dope_core
    monkeypatch.setattr(player_exec, "own_core", lambda: dope_core.MPV)


def fake_recorders(monkeypatch, code: int | None = None) -> list:
    """The app's own recorder as a stand-in that opens nothing: each one
    begun, in a list, with what it was given. *code*: it has ended, so."""
    from dopeiptv.core import own_recorder, player_exec
    begun: list = []

    class Recorder:
        error, reason, omitted, missing, bytes, seconds = "", 0, 0, 0, 0, 0.0

        def __init__(self, url, path, source=None, seconds=None, keys=(), agent="", live=True) -> None:
            self.url, self.path, self.source, self.live = url, path, source, live
            self.until, self.keys, self.agent = seconds, keys, agent
            self.returncode = code
            self.stdin = None
            begun.append(self)

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            return self.returncode or 0

        def terminate(self) -> None:
            self.returncode = 0

        kill = terminate
    monkeypatch.setattr(player_exec, "own_records", lambda: True)
    monkeypatch.setattr(own_recorder, "OwnRecorder", Recorder)
    return begun


def endless_repacks(monkeypatch) -> list:
    """The player's cores as ones that repack a file until they are told to
    stop, and then say that it went well, as the player does. Each begun, in
    a list; what they write is in the file by then."""
    from dopeiptv.core import player_exec
    begun: list = []

    class Core(dict):
        state = 2

        def record_open(self, url, to) -> None:
            if not url:
                self.state = 3
                return
            with open(to, "wb") as fh:
                fh.write(b"half an MP4")
            begun.append(url)

        def recording(self) -> SimpleNamespace:
            return SimpleNamespace(state=self.state, bytes=11, seconds=60.0, omitted=0)

        def record_error(self) -> str:
            return ""

        def terminate(self) -> None:
            pass
    monkeypatch.setattr(player_exec, "own_core", lambda: lambda **_options: Core())
    monkeypatch.setattr(player_exec, "own_records", lambda: True)
    return begun


def copy_through(bridge, address: str, to: str, seconds: float = 60.0):
    """*address* read through *bridge* by the app's own player, copied to
    *to* as MPEG-TS the way own_stream.open_copy asks for it; ended when it
    comes back."""
    if not own_convert.available():
        pytest.skip("needs dopeplayer's library")
    copy = own_convert.Conversion(address, to, "ts", {"proxy": bridge.address})
    if copy.wait(seconds) is None:
        copy.close()
        pytest.fail("the copy never ended")
    return copy


def given_cores(monkeypatch) -> list:
    """The player's cores as stand-ins that open nothing, for what
    own_recorder.OwnRecorder tells one: each a dict of the options it was
    given, ``opened`` the address and the file."""
    from dopeiptv.core import player_exec
    made: list = []

    class Core(dict):
        records = True
        opened: tuple = ()

        def __init__(self, **options) -> None:
            super().__init__(options)
            made.append(self)

        def record_open(self, url, to) -> None:
            self.opened = (url, to) if url else self.opened

        def recording(self) -> SimpleNamespace:
            return SimpleNamespace(state=3, bytes=1, seconds=1.0, omitted=0)

        def record_error(self) -> str:
            return ""

        def terminate(self) -> None:
            pass
    monkeypatch.setattr(player_exec, "own_core", lambda: Core)
    monkeypatch.setattr(player_exec, "own_records", lambda: True)
    return made
