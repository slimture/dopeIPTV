"""Pictures on the timeline: hovering a film's, an episode's, a
recording's or one of the person's own videos' seek bar shows the picture
at that point in the time tip (media/seek_slider.py), where there is one to
be had.

Where they come from is the window's to say (ui/mw_play_extras.py) - one
source per title, handed over as it starts (``set_thumbs``):

- ``TileThumbs``: Jellyfin's trickplay tiles, each fetched once from the
  server the title plays from (core/trickplay.py), only the thumbnail
  wanted decoded out of it (core/workers.decode_part);
- ``BifThumbs``: Plex's index pictures, its one BIF file fetched once;
- ``FileThumbs``: a recording's own file, or a video of Local files
  (``local_thumbs``), a frame taken by ffmpeg for each ten seconds hovered
  (core/rec_view.thumb_at), kept beside Local files' frames. Nothing of a
  local video's file is looked at on the window's thread - it may be on a
  share that answers slowly -: whether it is there is the worker's to find
  out, and a file that is not, or that gives ``FILE_FAILS_MAX`` frames in a
  row none, is asked nothing more.

Each fetches on a thread of its own, one thing at a time, the newest
wanted first; what failed is not asked again for that title; what is held
is bounded (``BLOBS_MAX`` bytes, ``THUMBS_MAX`` pictures); nothing at all
while the title plays privately (*allowed*, asked before every fetch); a
fetch waits until the pointer has rested ``WAIT_MS`` - a cut out of what is
held already does not. Never for a live channel or a programme from the
archive, nor for sound alone (the player's ``audio_only``): the bar of a
title with a length alone. None is fine: the tip names the time as before.

``ThumbsMixin`` is mixed into EmbeddedPlayer; it reads its attributes.
"""
from __future__ import annotations

import os
import threading
from collections import OrderedDict
from typing import Any, Callable

from PyQt6.QtCore import QTimer
from PyQt6.QtGui import QImage

from ..core import trickplay
from ..core.log import log

#: The bytes a source keeps of what it fetched (tiles, a BIF).
BLOBS_MAX = 64 * 1024 * 1024
#: The thumbnails it keeps decoded.
THUMBS_MAX = 120
#: How long the pointer rests before anything is fetched (ms).
WAIT_MS = 250
#: A recording's frames: one for each this many seconds.
FILE_STEP_S = 10
#: A file's frames that failed in a row, none made between, before the
#: title is asked for no more: a file ffmpeg reads nothing of, on a share,
#: never queues one run after another of up to rec_view.PROBE_TIMEOUT_S.
FILE_FAILS_MAX = 3


class ThumbSource:
    """One title's pictures along its timeline (see the module)."""

    #: Failures in a row, none made between, after which nothing more is
    #: asked for this title (0: never - each thing failed alone is not).
    fails_max = 0

    def __init__(self, allowed: Callable[[], bool] | None = None) -> None:
        self.allowed = allowed or (lambda: True)
        #: Told (from the worker's thread) when a picture came in.
        self.on_ready: Callable[[], None] | None = None
        self._lock = threading.Condition()
        self._blobs: OrderedDict[Any, bytes] = OrderedDict()
        self._blob_bytes = 0
        self._thumbs: OrderedDict[Any, QImage] = OrderedDict()
        self._failed: set[Any] = set()
        self._fails = 0
        self._given_up = False
        self._wanted: tuple[Any, Any] | None = None
        self._closed = False
        self._thread: threading.Thread | None = None

    # -- what a kind of source says -------------------------------------------------

    def where(self, secs: float) -> tuple[Any, Any] | None:
        """(what is fetched, which thumbnail of it) for *secs*; None for none."""
        raise NotImplementedError

    def fetch(self, key: Any) -> bytes | None:
        """What *key* names, fetched now (the worker's thread)."""
        raise NotImplementedError

    def cut(self, blob: bytes, thumb: Any) -> QImage | None:
        """The thumbnail *thumb* out of *blob* (the worker's thread)."""
        raise NotImplementedError

    # -- the window's thread ---------------------------------------------------------

    def image(self, secs: float) -> QImage | None:
        """The picture for *secs* when it is held, else None."""
        at = self.where(secs)
        if at is None:
            return None
        with self._lock:
            img = self._thumbs.get(at[1])
            if img is not None:
                self._thumbs.move_to_end(at[1])
            return img

    def held(self, secs: float) -> bool:
        """Whether what the picture for *secs* is cut from is held (no fetch)."""
        at = self.where(secs)
        with self._lock:
            return at is not None and at[0] in self._blobs

    def want(self, secs: float) -> None:
        """The picture for *secs* made, the newest wanted first - never
        while what plays may not be fetched for."""
        at = self.where(secs)
        if at is None or self._closed:
            return
        with self._lock:
            if at[1] in self._thumbs or at[0] in self._failed or self._given_up:
                return
            self._wanted = at
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="timeline-thumbs",
                                                daemon=True)
                self._thread.start()
            self._lock.notify_all()

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._wanted = None
            self._blobs.clear()
            self._thumbs.clear()
            self._blob_bytes = 0
            self._lock.notify_all()

    # -- the worker -------------------------------------------------------------------

    def _run(self) -> None:
        while True:
            with self._lock:
                while self._wanted is None and not self._closed:
                    self._lock.wait()
                if self._closed:
                    return
                key, thumb = self._wanted or (None, None)
                self._wanted = None
                blob = self._blobs.get(key)
            if blob is None:
                if not self._may():
                    continue
                try:
                    blob = self.fetch(key)
                except Exception as e:              # noqa: BLE001 - its own trouble
                    log.debug("timeline pictures: not fetched: %s", e)
                    blob = None
                if not blob:
                    with self._lock:
                        self._failed.add(key)
                        self._fails += 1
                        if self.fails_max and self._fails >= self.fails_max:
                            self._given_up = True
                            self._wanted = None
                    continue
                with self._lock:
                    self._fails = 0
                self._keep_blob(key, blob)
            try:
                img = self.cut(blob, thumb)
            except Exception as e:                  # noqa: BLE001
                log.debug("timeline pictures: not decoded: %s", e)
                img = None
            if img is None or img.isNull():
                continue
            with self._lock:
                if self._closed:
                    return
                self._thumbs[thumb] = img
                while len(self._thumbs) > THUMBS_MAX:
                    self._thumbs.popitem(last=False)
            told = self.on_ready
            if told is not None:
                try:
                    told()
                except Exception as e:              # noqa: BLE001
                    log.debug("timeline pictures: not told: %s", e)

    def _may(self) -> bool:
        try:
            return bool(self.allowed())
        except Exception:
            return False

    def _keep_blob(self, key: Any, blob: bytes) -> None:
        with self._lock:
            if self._closed:
                return
            self._blobs[key] = blob
            self._blob_bytes += len(blob)
            while self._blob_bytes > BLOBS_MAX and len(self._blobs) > 1:
                _k, old = self._blobs.popitem(last=False)
                self._blob_bytes -= len(old)


#: Fetches (path, query, most bytes) from the title's own server.
Getter = Callable[[str, dict, int], bytes | None]


class TileThumbs(ThumbSource):
    """Jellyfin's trickplay tiles (core/trickplay.py)."""

    def __init__(self, spec: dict, get: Getter, allowed: Callable[[], bool] | None = None) -> None:
        super().__init__(allowed)
        self.spec = spec
        self._get = get

    def where(self, secs: float) -> tuple[Any, Any] | None:
        t = trickplay.tile_of(self.spec, secs)
        return None if t is None else (t.n, t)

    def fetch(self, key: Any) -> bytes | None:
        path, query = trickplay.tile_path(self.spec, key)
        return self._get(path, query, trickplay.TILE_MAX)

    def cut(self, blob: bytes, thumb: Any) -> QImage | None:
        from ..core.workers import decode_part
        return decode_part(blob, thumb.x, thumb.y, thumb.w, thumb.h)


class BifThumbs(ThumbSource):
    """Plex's index pictures: its one BIF file (core/trickplay.py)."""

    def __init__(self, spec: dict, get: Getter, allowed: Callable[[], bool] | None = None) -> None:
        super().__init__(allowed)
        self.spec = spec
        self._get = get
        self._entries: list[trickplay.BifEntry] = []

    def where(self, secs: float) -> tuple[Any, Any] | None:
        if not self._entries:
            # Not read yet: the file is all there is to fetch.
            return ("bif", ("at", int(secs // 2)))
        n = trickplay.bif_frame(self._entries, secs)
        return None if n is None else ("bif", n)

    def fetch(self, key: Any) -> bytes | None:
        data = self._get(trickplay.bif_path(self.spec), {}, trickplay.BIF_MAX)
        entries = trickplay.parse_bif(data)
        if not entries:
            return None
        self._entries = entries
        return data

    def cut(self, blob: bytes, thumb: Any) -> QImage | None:
        from ..core.workers import decode_image
        if isinstance(thumb, tuple):
            n = trickplay.bif_frame(self._entries, thumb[1] * 2)
            if n is None:
                return None
            img = self.cut(blob, n)
            if img is not None:
                with self._lock:
                    self._thumbs[n] = img       # under its own name too
            return img
        e = self._entries[thumb]
        return decode_image(blob[e.start:e.end])


class FileThumbs(ThumbSource):
    """A recording's own file, or a video of Local files: a frame of
    ffmpeg's for each ``FILE_STEP_S`` hovered, kept beside Local files'
    frames (core/rec_view.thumb_at). Whether the file is there is asked on
    the worker, once: one gone is asked nothing more."""

    fails_max = FILE_FAILS_MAX

    def __init__(self, path: str, ffmpeg: str, thumbs_dir: str,
                 allowed: Callable[[], bool] | None = None) -> None:
        super().__init__(allowed)
        self.path, self.ffmpeg, self.thumbs_dir = path, ffmpeg, thumbs_dir
        self._there: bool | None = None

    def where(self, secs: float) -> tuple[Any, Any] | None:
        if secs < 0:
            return None
        step = int(secs // FILE_STEP_S) * FILE_STEP_S
        return (step, step)

    def fetch(self, key: Any) -> bytes | None:
        from ..core import rec_view
        if self._there is None:
            self._there = os.path.isfile(self.path)     # the worker's thread
        if not self._there:
            with self._lock:
                self._given_up = True
            return None
        made = rec_view.thumb_at(self.ffmpeg, self.thumbs_dir, self.path, float(key))
        if not made:
            return None
        with open(made, "rb") as fh:
            return fh.read(trickplay.TILE_MAX)

    def cut(self, blob: bytes, thumb: Any) -> QImage | None:
        from ..core.workers import decode_image
        return decode_image(blob)


class ThumbsMixin:
    def _thumbs_init(self) -> None:
        self._thumbs: ThumbSource | None = None
        self._thumbs_at: float | None = None
        self._thumbs_timer = QTimer(self)
        self._thumbs_timer.setSingleShot(True)
        self._thumbs_timer.setInterval(WAIT_MS)
        self._thumbs_timer.timeout.connect(self._thumbs_ask)
        for bar in (self.seek, self.fs_seek):
            bar.set_picture_provider(lambda f, b=bar: self._thumb_at(b, f))

    def set_thumbs(self, source: ThumbSource | None) -> None:
        """The pictures along what plays now's timeline (None: none)."""
        self._thumbs_fresh()
        if source is None:
            return
        from ..core.workers import on_gui_thread
        source.on_ready = lambda: on_gui_thread(self._thumbs_ready, source)
        self._thumbs = source

    def _thumbs_fresh(self) -> None:
        """A new title or Stop: none of the last one's pictures."""
        self._thumbs_timer.stop()
        old, self._thumbs = self._thumbs, None
        if old is not None:
            old.close()

    def _thumb_at(self, bar, frac: float) -> QImage | None:
        """The hover tip's picture at *frac* of a title's bar: held, or
        asked for once the pointer rests (one held already cut at once)."""
        src = self._thumbs
        if src is None or self.current_url is None or self._seek_mode != "vod" \
                or bar.maximum() <= 0 or self._thumbs_sound_alone():
            return None
        secs = max(0.0, float(frac)) * max(0, bar.maximum())
        img = src.image(secs)
        if img is not None:
            return img
        self._thumbs_at = secs
        if src.held(secs):
            src.want(secs)
        else:
            self._thumbs_timer.start()
        return None

    def _thumbs_sound_alone(self) -> bool:
        """What plays is sound with no picture (media/audio_only.py)."""
        try:
            return bool(self.audio_only())
        except Exception:
            return False

    def _thumbs_ask(self) -> None:
        src, at = self._thumbs, self._thumbs_at
        if src is not None and at is not None:
            src.want(at)

    def _thumbs_ready(self, source: ThumbSource) -> None:
        if source is not self._thumbs:
            return
        for bar in (self.seek, self.fs_seek):
            bar.refresh_hover()


def recording_thumbs(path: str, allowed: Callable[[], bool]) -> FileThumbs | None:
    """A recording's pictures, when ffmpeg is here and the file is."""
    if not path or not os.path.isfile(path):
        return None
    return _file_thumbs(path, allowed)


def local_thumbs(path: str, allowed: Callable[[], bool]) -> FileThumbs | None:
    """One of the person's own videos' pictures (Local files), when ffmpeg is
    here: nothing of the file looked at on this thread (a share may answer
    slowly) - the worker finds out whether it is there."""
    if not path:
        return None
    return _file_thumbs(path, allowed)


def _file_thumbs(path: str, allowed: Callable[[], bool]) -> FileThumbs | None:
    from ..core.workers import default_image_cache_dir
    from ..providers.cast_bridge import ffmpeg_path
    ff = ffmpeg_path() or ""
    if not ff:
        return None
    return FileThumbs(path, ff, str(default_image_cache_dir("thumbs")), allowed)
