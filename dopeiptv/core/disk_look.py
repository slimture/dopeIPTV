"""What a disk says, never waited for longer than a moment: a sleeping
disk or a share whose server is gone holds whoever asks for seconds, or
for good, and the window's thread is who asked.

``DiskLook`` asks on a thread of its own, one look at a time. A disk that
answers within ``PATIENCE_S`` - any that is awake - is read as before; else
what was found last is given at once, and *late* is told on the window's
thread once the disk has answered.

``file_there`` asks the same way whether a file about to be played is there.
"""
from __future__ import annotations

import os
import threading
from collections.abc import Callable
from typing import Any

from .log import log

#: The longest a look is waited for.
PATIENCE_S = 0.25


class DiskLook:
    """*ask* (run on a thread, given the key) and its last answer; *empty* until there is one."""

    def __init__(self, ask: Callable[[Any], Any], empty: Any, what: str = "disk") -> None:
        self._ask, self._empty, self._what = ask, empty, what
        self._lock = threading.Lock()
        self._key: Any = None
        self._known: Any = empty
        self._running: threading.Event | None = None
        self._again = False
        self._late: Callable[[], Any] | None = None

    @property
    def waiting(self) -> bool:
        """Whether the disk has yet to answer: what was given may be old."""
        with self._lock:
            return self._running is not None

    def known(self) -> Any:
        """What was found last; nothing asked of the disk."""
        with self._lock:
            return self._known

    def look(self, late: Callable[[], Any] | None = None, key: Any = None) -> Any:
        """What the disk says now, or what was known. *key*: what is looked
        at (a folder) - another one than last time knows nothing yet."""
        with self._lock:
            if key != self._key:
                self._key, self._known = key, self._empty
                # A look at the last folder still held by it is let be.
                self._running = None
            if self._running is not None:
                # Held by the disk already: not waited for a second time.
                self._again = True
                self._late = late or self._late
                return self._known
            done = self._running = threading.Event()
            self._late, self._again = None, False
        threading.Thread(target=self._run, args=(done, key), daemon=True,
                         name=f"look-{self._what}").start()
        done.wait(PATIENCE_S)
        with self._lock:
            if self._running is done:
                log.debug("%s: slow to answer - what was known shown meanwhile", self._what)
                self._late = late
            return self._known

    def _run(self, done: threading.Event, key: Any) -> None:
        while True:
            got = None
            try:
                got = self._ask(key)
            except Exception as e:
                log.debug("%s: not read - %s", self._what, type(e).__name__)
            with self._lock:
                if self._running is not done:
                    return              # another folder is looked at now
                if got is not None:
                    self._known = got
                if self._again:         # asked again while this one was held
                    self._again = False
                    continue
                self._running = None
                late, self._late = self._late, None
            done.set()
            if late is not None:
                from .workers import on_gui_thread
                on_gui_thread(late)
            return


_FILES = DiskLook(lambda path: os.path.isfile(path), None, "file")


def file_there(path: Any, unsure: bool = True) -> bool:
    """Whether there is a file at *path*; *unsure* for a disk that has yet to
    say: the player, which opens it beside the window, is who waits then."""
    if not path:
        return False
    there = _FILES.look(key=str(path))
    return unsure if there is None else bool(there)
