"""Where a window of its own (ui/own_window.py) got to, told to the app.

The app alone writes its settings. A window writes a note of its own - one
small file, replaced whole each time - and the app reads it: while the window
plays, as it ends, and at the app's next start when the app was closed first
or the window died. No two processes ever write the same file.

A note says a number the app chose, seconds and track numbers: no title, no
address, no channel. What the number stands for the app keeps beside its
resume points (``Waiting``), as private as they are. Nothing is written for
what is watched privately.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

from .log import log, open_private, private_folder

_NAME = re.compile(r"^(\d+)-([0-9a-f]{16})\.json$")
#: The most kept of windows nobody heard from (a crash before the first note).
WAITING_MAX = 400


def folder() -> Path:
    from .app_folders import data
    return data() / "windows"


def write(ident: str, **what: Any) -> bool:
    """This window's note, in place of the one before."""
    base = folder()
    path = base / f"{os.getpid()}-{ident}.json"
    part = path.with_suffix(".part")
    try:
        private_folder(str(base))
        with open_private(str(part)) as f:
            json.dump({**what, "ts": int(time.time())}, f)
        os.replace(part, path)
        return True
    except (OSError, TypeError, ValueError) as e:
        log.warning("own window: where it is was not kept (%s)", type(e).__name__)
        return False


def read() -> dict[str, tuple[int, Path, dict[str, Any]]]:
    """Every window's note: its number -> (its process, the file, the note)."""
    out: dict[str, tuple[int, Path, dict[str, Any]]] = {}
    try:
        entries = list(folder().iterdir())
    except OSError:
        return out
    for path in entries:
        m = _NAME.match(path.name)
        if m is None:
            continue
        try:
            got = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            got = None
        out[m[2]] = (int(m[1]), path, got if isinstance(got, dict) else {})
    return out


def number(value: Any) -> float:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return 0.0
    return n if 0.0 <= n < 1e11 else 0.0


class Waiting:
    """What the app is to do with each window's note: a JSON value beside
    the resume points, {number: {the process, the title's key, ...}}."""
    KEY = "own_windows"

    def __init__(self, settings: Any) -> None:
        self._settings = settings

    def all(self) -> dict[str, dict[str, Any]]:
        try:
            got = json.loads(str(self._settings.value(self.KEY, "") or "{}"))
        except (TypeError, ValueError):
            return {}
        return {k: v for k, v in got.items() if isinstance(v, dict)} if isinstance(got, dict) else {}

    def put(self, ident: str, what: dict[str, Any] | None) -> None:
        """*ident*'s from now on; None: done with."""
        self.put_all({ident: what})

    def put_all(self, new: dict[str, dict[str, Any] | None]) -> None:
        """``put`` for each, written once."""
        got = self.all()
        if not any(what is not None or ident in got for ident, what in new.items()):
            return
        for ident, what in new.items():
            got.pop(ident, None)
            if what is not None:
                got[ident] = what
        while len(got) > WAITING_MAX:
            got.pop(next(iter(got)))
        if got:
            self._settings.setValue(self.KEY, json.dumps(got, default=str))
        else:
            self._settings.remove(self.KEY)
        self._settings.sync()
