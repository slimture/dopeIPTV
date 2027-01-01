"""The frame a recording is shown by, over the home server's API, no Qt
(``GET recordings/<id>/thumbnail``, services/server_rec.py;
docs/design/server-api.md 10.2).

The same frame as the window's own list shows (core/rec_view.py: a tenth of
the way in, ``FRAME_W`` wide at most), kept in the same image cache, so one
made for either serves both. Made when it is first asked for, one recording
at a time on a thread that ends when none is left (``Frames``): a request
waits ``WAIT_S`` at most and is then told to ask again (503,
``thumbnail_later``). One that cannot be made is looked into again after
``AGAIN_S``, and is a 404 until then (``no_thumbnail``). Only finished files
are ever opened: server_rec's listing holds no other."""
from __future__ import annotations

import threading
import time
from collections import OrderedDict
from typing import Any, Callable

from ..core.log import log

#: How long a request waits for its frame to be made.
WAIT_S = 2.0
#: A file no frame could be had of is looked into again after this long.
AGAIN_S = 600.0
#: At most this many wait to be made - the ones asked for last - and this
#: many that failed are remembered.
WAITING_MAX = 200
FAILED_MAX = 2000
#: A frame larger than this is not one of ours.
FRAME_MAX = 2 * 1024 * 1024

_Key = tuple[str, int, int]


def _make(path: str, changed: int) -> str:
    from ..core import rec_view
    from ..core.workers import default_image_cache_dir
    return rec_view.fresh_frame(str(default_image_cache_dir("thumbs")), path, changed)


def _kept(path: str, changed: int) -> str:
    from ..core import rec_view
    from ..core.workers import default_image_cache_dir
    return rec_view.kept_frame(str(default_image_cache_dir("thumbs")), path, changed)


class Frames:
    """Recordings' frames as files: ``of`` says where one is, "" when none
    can be had, None when it is not made yet."""

    def __init__(self, make: Callable[[str, int], str] = _make,
                 kept: Callable[[str, int], str] = _kept,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._make, self._kept, self._clock = make, kept, clock
        self._changed = threading.Condition()
        self._wanted: OrderedDict[_Key, None] = OrderedDict()
        self._failed: OrderedDict[_Key, float] = OrderedDict()
        self._now: _Key | None = None
        self._running = False

    def of(self, path: str, size: int, changed: int, wait: float = WAIT_S) -> str | None:
        have = self._kept(path, changed)
        if have:
            return have
        key = (path, size, changed)
        until = time.monotonic() + wait
        with self._changed:
            if self._has_failed(key):
                return ""
            if key != self._now:
                self._wanted[key] = None
                self._wanted.move_to_end(key, last=False)   # the one asked for last goes first
            while len(self._wanted) > WAITING_MAX:
                self._wanted.popitem()
            if self._wanted and not self._running:
                self._running = True
                try:
                    threading.Thread(target=self._run, daemon=True, name="rec-frames").start()
                except RuntimeError:
                    self._running = False       # no thread to be had: asked for again
            while self._running and (key == self._now or key in self._wanted):
                left = until - time.monotonic()
                if left <= 0:
                    return None
                self._changed.wait(left)
            if self._has_failed(key):
                return ""
        return self._kept(path, changed) or None

    def _has_failed(self, key: _Key) -> bool:
        at = self._failed.get(key)
        return at is not None and self._clock() - at < AGAIN_S

    def _run(self) -> None:
        while True:
            with self._changed:
                if not self._wanted:
                    self._running = False
                    self._changed.notify_all()
                    return
                key, _none = self._wanted.popitem(last=False)
                self._now = key
            try:
                made = self._make(key[0], key[2])
            except Exception as e:  # noqa: BLE001 - a frame that is not to be had
                log.debug("server: a recording's frame not made (%s)", type(e).__name__)
                made = ""
            with self._changed:
                self._now = None
                self._failed.pop(key, None)
                if not made:
                    self._failed[key] = self._clock()
                    while len(self._failed) > FAILED_MAX:
                        self._failed.popitem(last=False)
                self._changed.notify_all()


def frames_of(api: Any) -> Frames:
    return api.__dict__.setdefault("_rec_frames", Frames())


def serve(h: Any, dev: Any, item: Any, method: str) -> None:
    """The frame of recording *item*, one *dev* may see, to handler *h*."""
    from . import server_lineup, server_rec
    from .server_api import ApiError
    path = frames_of(h.api).of(item.path, item.size, item.changed)
    if path is None:
        raise ApiError(503, "thumbnail_later", "the picture is being made - ask again in a moment",
                       {"Retry-After": "5"})
    # Hidden, or the right taken away, while it was made.
    if not getattr(dev, "local", False) and not server_rec.may_read_on(h.api, dev.id, item.path):
        raise server_rec.gone()
    data = b""
    if path:
        try:
            with open(path, "rb") as f:
                data = f.read(FRAME_MAX + 1)
        except OSError:
            pass
    if not data or len(data) > FRAME_MAX:
        raise ApiError(404, "no_thumbnail", "no picture could be made of it")
    server_lineup.serve_png(h, data, method, "image/jpeg")
