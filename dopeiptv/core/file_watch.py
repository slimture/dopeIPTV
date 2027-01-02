"""What each device plays of this computer's own files - its shared films,
series and music, its recordings - while it runs the home server, no Qt: for
the server's own window alone (ui/mw_serving.py), kept in memory, in no log
and told to no client.

A device plays one file at a time: the one it read last. A file is read a
piece at a time, with pauses while the device has enough ahead, so it counts
as played until ``LINGER_S`` after its last piece, a song read at once as
long as it is; ``left`` ends it as the device says it stopped. Nothing is
counted for a request that asks only what a file is (HEAD), and one the
person plays privately has neither name nor device - nor one that was private
at some point while it was played, to the end of its row: private viewing that
ends does not name it."""
from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from . import privacy
from .log import log

LINGER_S = 90.0
#: A song is not held for longer than this on its length's word.
LASTS_MAX = 3600.0
DEVICES_MAX = 200


@dataclass(frozen=True)
class Played:
    """A file a request is for: its path, the name it is shown by and, for
    one read at once, how long it plays."""
    path: str
    title: str
    lasts: float = 0.0


@dataclass
class _Row:
    what: Played
    device: str
    client: str
    paired: bool
    reading: int
    until: float
    private: bool = False

    def look(self) -> None:
        """Private now: private as long as the row lasts, its title and its
        device's name not kept."""
        if not self.private and privacy.private_key(self.what.path):
            self.private = True
            self.what, self.device = replace(self.what, title=""), ""


class FileWatch:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._rows: dict[str, _Row] = {}
        #: Told, on the request's thread, that who plays what has changed.
        self.on_watch: Callable[[], None] | None = None

    def _tell(self) -> None:
        hook = self.on_watch
        if hook is not None:
            try:
                hook()
            except Exception as e:  # noqa: BLE001 - never in a file's way
                log.debug("server: a file's reader not told: %s", type(e).__name__)

    def _tidy(self, now: float) -> None:
        for key in [k for k, r in self._rows.items() if not r.reading and r.until <= now]:
            del self._rows[key]
        while len(self._rows) > DEVICES_MAX:
            del self._rows[next(iter(self._rows))]

    def begin(self, dev: Any, client: str, what: Played) -> _Row:
        """A piece of *what* goes to *dev* from now: to be given to ``end``."""
        key = str(getattr(dev, "id", "") or client)
        now = self._clock()
        with self._lock:
            row = self._rows.get(key)
            fresh = row is None or row.what.path != what.path
            if row is None or fresh:
                row = _Row(what, str(dev.name), client, bool(getattr(dev, "id", "")), 0, now + max(
                    LINGER_S, min(what.lasts, LASTS_MAX)))
                self._rows.pop(key, None)
                self._rows[key] = row
            row.look()
            row.reading += 1
            self._tidy(now)
        if fresh:
            self._tell()
        return row

    def end(self, row: _Row) -> None:
        with self._lock:
            row.look()
            row.reading -= 1
            row.until = max(row.until, self._clock() + LINGER_S)

    def left(self, device_id: str, path: str) -> None:
        """The device stopped playing the file at *path*."""
        with self._lock:
            row = self._rows.get(device_id)
            if row is None or row.what.path != path:
                return
            del self._rows[device_id]
        self._tell()

    def channels(self) -> list[dict[str, Any]]:
        """What is played now, shaped as the restream's status has a channel
        (core/restream.py), so that both are said alike. One that is not
        paired has a name it shares with others (a TV's by DLNA): ``key``
        tells it from them - its address, never to be shown or logged."""
        with self._lock:
            self._tidy(self._clock())
            out: list[dict[str, Any]] = []
            for r in self._rows.values():
                r.look()
                out.append({"name": r.what.title, "private": r.private,
                            "song": r.what.lasts > 0,
                            "viewers": [{"client": r.client, **({} if r.paired else {"key": r.client}),
                                         **({} if r.private else {"device": r.device})}]})
        return out
