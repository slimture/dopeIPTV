"""Recordings hidden from the home server's devices, or shown to them again,
off the window's thread (core/recording.py ``hide_later``), no Qt: on a share
each one takes a moment, and a whole folder held the window for minutes.

They are written one at a time, in the order they were picked; of two presses
on the same recording the last one's word is what it ends with. From the press
until the window has told its server (``settled``) a recording being hidden
counts as hidden (``hiding``): none is shown to a device while the others are
written.
"""
from __future__ import annotations

import os
import threading
from collections.abc import Callable

from .log import log

#: One change of a recording's sidecar at a time in this process: each reads
#: what is there and writes the whole anew (core/recording.write_info).
INFO_LOCK = threading.RLock()
#: What is being hidden now, by every spelling's one key. Its own lock, never
#: held over the disk.
_lock = threading.Lock()
_hiding: dict[str, int] = {}


def _key(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def hiding(path: str) -> bool:
    """Whether recording *path* was picked to be hidden and may not be yet."""
    return bool(_hiding) and _key(path) in _hiding


class Hides:
    """One window's queue. *write*(path, hidden) writes one and says whether
    it was; *done*(paths that could not be changed) is called on the
    worker's thread each time the queue is empty."""

    def __init__(self, write: Callable[[str, bool], bool], done: Callable[[list[str]], None]) -> None:
        self._write, self._done = write, done
        self._want: dict[str, tuple[str, bool]] = {}
        self._mine: set[str] = set()
        self._failed: list[str] = []
        self._thread: threading.Thread | None = None
        self._ended = self._told = 0        # times the queue was done, and was told of

    def add(self, paths: list[str], hidden: bool) -> None:
        with _lock:
            for path in paths:
                key = _key(path)
                self._want.pop(key, None)           # the last press's place, and its word
                self._want[key] = (path, hidden)
                if hidden:
                    self._mark(key)
            if self._want and self._thread is None:
                self._thread = threading.Thread(target=self._run, name="hide recordings", daemon=True)
                self._thread.start()

    def wanted(self, path: str) -> bool | None:
        """What *path* was last picked to be and is not yet, else None."""
        with _lock:
            want = self._want.get(_key(path))
        return None if want is None else want[1]

    def now(self, paths: list[str]) -> None:
        """Those of *paths* still waiting written here and now: before they
        are renamed or moved."""
        for path in paths:
            self._one(_key(path))

    def dropped(self, path: str) -> None:
        """*path* deleted, or said otherwise by someone else since."""
        with _lock:
            self._want.pop(_key(path), None)

    def moved(self, old: str, new: str) -> None:
        """Saved as MP4 while it waited: the same is wanted of the new file."""
        with _lock:
            want = self._want.pop(_key(old), None)
            if want is None:
                return
            self._want[_key(new)] = (new, want[1])
            if want[1]:
                self._mark(_key(new))

    def settled(self) -> None:
        """(the window) Its server has been told: what is written is as its
        sidecar says from here on."""
        with _lock:
            self._told += 1
            if self._thread is not None or self._told < self._ended:
                return                              # more picked meanwhile: told again then
            for key in self._mine:
                left = _hiding.get(key, 0) - 1
                if left > 0:
                    _hiding[key] = left
                else:
                    _hiding.pop(key, None)
            self._mine.clear()

    def finish(self, wait: float) -> None:
        """(the app closes) What is left written, *wait* seconds at most."""
        thread = self._thread
        if thread is not None:
            thread.join(wait)
            if thread.is_alive():
                log.warning("record: recordings being hidden were not all written as the app closed")

    def _mark(self, key: str) -> None:
        if key not in self._mine:
            self._mine.add(key)
            _hiding[key] = _hiding.get(key, 0) + 1

    def _one(self, key: str | None = None) -> bool:
        """The next one, or *key* alone, written. False for none."""
        with INFO_LOCK:
            with _lock:
                if key is None:
                    key = next(iter(self._want), None)
                want = self._want.pop(key, None) if key is not None else None
            if want is None:
                return False
            path, hidden = want
            try:
                # Not there after it either: saved as MP4 right then.
                good = (os.path.lexists(path) and self._write(path, hidden)
                        and os.path.lexists(path))
            except Exception as e:  # noqa: BLE001 - the others are written all the same
                log.warning("record: a recording could not be hidden or shown (%s)", type(e).__name__)
                good = False
            if not good:
                with _lock:
                    self._failed.append(path)
        return True

    def _run(self) -> None:
        while True:
            while self._one():
                pass
            with _lock:
                if self._want:
                    continue
                self._thread = None
                self._ended += 1
                failed, self._failed = self._failed, []
            break
        self._done(failed)
