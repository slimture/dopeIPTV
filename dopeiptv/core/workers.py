"""Thread-pool workers and asynchronous logo loader."""

from __future__ import annotations

import hashlib
import os
import re
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from . import dest_guard, drawn_art, picture_files, privacy
from .log import log

# A browser-style User-Agent for image fetches. python-requests'
# default UA gets rejected outright by several image hosts the IPTV
# world leans on: Wikipedia returns 403 for it, and some Xtream
# panels (ptv.is et al) TCP-reset the connection - which looked like
# the provider being down when other IPTV apps loaded the same URLs
# fine. They send a real UA; so do we.
_IMG_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/126.0 Safari/537.36 "
                   "dopeIPTV"),
    "Accept": "image/*,*/*;q=0.8",
}


def _img_dbg(msg: str) -> None:
    # Verbose image-pipeline trace (RAM/disk/network hit, HTTP status, decode
    # failure, dead-marking), shown with DOPEIPTV_LOG=debug - the support tool
    # for "covers aren't loading" reports.
    log.debug("[img] %s", msg)


# A TMDB poster/backdrop path embedded in a provider image URL. Many
# Xtream panels proxy TMDB art under their own host, e.g.
#   http://panel:2095/images/movies/<tmdb_token>.jpg
#   http://panel:2095/images/<tmdb_token>_small.jpg
# but the proxy frequently 404s (or the host is down) while
# image.tmdb.org serves the real file. Detect the token and go to the
# source. TMDB tokens are ~27-char base62 strings; the guards below
# keep provider-native ids from being mis-rewritten:
#   * MD5 upload ids are 32 lowercase-hex chars (no uppercase)
#   * amazon/IMDB 'MV5B...' segments carry ',', '@@' and '_V1_' which
#     break the contiguous token
# The regex therefore requires the token to sit right before the
# extension (with an optional _size suffix), and tmdb_url_from_provider
# additionally requires mixed case.
_TMDB_EMBED_RE = re.compile(
    r"/([A-Za-z0-9]{26,32})(?:_[A-Za-z]+)?\.(jpe?g|png)(?:$|\?)", re.I)


def is_tmdb_image_url(url: str | None) -> bool:
    """True when *url*'s HOST is image.tmdb.org. A plain substring check
    would also match the string at any position in a provider URL (e.g.
    http://panel.example/image.tmdb.org/x.jpg) and misclassify it - the
    CodeQL incomplete-url-substring-sanitization pattern."""
    try:
        return urlparse(url or "").hostname == "image.tmdb.org"
    except ValueError:
        return False


def tmdb_url_from_provider(url: str | None) -> str | None:
    """If *url* is a provider image URL that embeds a TMDB poster path,
    return the direct image.tmdb.org URL for it; otherwise None."""
    if not url or is_tmdb_image_url(url):
        return None
    m = _TMDB_EMBED_RE.search(url)
    if not m:
        return None
    token, ext = m.group(1), m.group(2).lower()
    # Real TMDB tokens mix upper and lower case. All-lowercase (MD5
    # hex) or all-uppercase are provider-native ids, not TMDB paths.
    if not (any(c.isupper() for c in token)
            and any(c.islower() for c in token)):
        return None
    return f"https://image.tmdb.org/t/p/w500/{token}.{ext}"


def choose_cover_url(title_tmdb, raw_provider, kind, is_dead, rewrite: bool = True):
    """Pick the cover URL for a list row, in priority order:

      1. the TMDB title-search poster (None when there's no TMDB key
         configured, or the lookup is still pending / found nothing)
      2. a TMDB poster path embedded in the provider's own image URL -
         rewritten to image.tmdb.org, which needs NO API key, so this
         works even for users who never connect a TMDB account
      3. the raw provider cover URL

    Returns the first candidate that isn't blacklisted (``is_dead(url)``
    covers both the single-URL cooldown and the per-host circuit
    breaker). When an embedded-TMDB URL is dead, the raw provider URL
    is skipped too - it's the panel's proxy of the same dead token.

    Pure function shared by MainWindow.cover_url and the tests so the
    two can't drift; the no-TMDB path is exercised directly by passing
    title_tmdb=None."""
    # *rewrite* False (TMDB turned off): the provider's address as it is,
    # never one on image.tmdb.org that the provider did not name.
    embed = (tmdb_url_from_provider(raw_provider)
             if rewrite and kind in ("vod", "series") else None)
    if title_tmdb and not is_dead(title_tmdb):
        return title_tmdb
    if embed:
        return None if is_dead(embed) else embed
    if raw_provider and not is_dead(raw_provider):
        return raw_provider
    return None

from ._lazy_requests import requests
from PyQt6.QtCore import (
    QBuffer, QIODevice, QObject, QRunnable, QThreadPool, QTimer,
    Qt, pyqtSignal, pyqtSlot,
)
from PyQt6.QtGui import QImage, QImageReader, QPixmap

# PyQt creates OpenModeFlag lazily. Several logo workers opening their
# first buffers together can get distinct flag types and fail inside
# QBuffer.open, where a native crash was reported on macOS. Resolve it once here,
# before any loader can start, just as for the image formats below.
_READ_ONLY = QIODevice.OpenModeFlag.ReadOnly

#: The formats a QPixmap keeps a picture in on the raster backends: an image
#: already in one becomes a pixmap without a conversion on the GUI thread.
_PIXMAP_FORMATS = (QImage.Format.Format_RGB32, QImage.Format.Format_ARGB32_Premultiplied)

#: The most memory one decoded picture may take, in MiB, whoever asks Qt to
#: decode it (the limit is Qt's own, for the whole process). A small file
#: can say it is 30000 x 30000 pixels: 3.4 GiB to decode. Set here, and not
#: left to Qt's default or to QT_IMAGEIO_MAXALLOC: 256 is 8192 x 8192
#: pixels, more than any poster, cover or camera picture in a folder.
PICTURE_ALLOC_MIB = 256
QImageReader.setAllocationLimit(PICTURE_ALLOC_MIB)
#: And one that came from outside (a provider's logo, a poster): 128 MiB is
#: an 8K frame, twice the largest poster TMDB has. Four may be decoded at
#: once, and no real one comes near.
OUTSIDE_PICTURE_MIB = 128
#: The most a picture's download may be: posters are a few MB.
PICTURE_DOWNLOAD_MAX = 64 * 1024 * 1024


class PictureTooLarge(ValueError):
    """A picture's download past PICTURE_DOWNLOAD_MAX: not read further."""


def _outside(data: bytes, sized: bool = True) -> bytes | None:
    """*data* - a picture from outside (a provider's, a server's, the
    web's) - as it is decoded, or None when it is none the app decodes. An
    SVG is screened first: Qt's SVG reader opens the files a picture names
    (core/svg_safe.py), and then reads what was screened. With *sized*, one
    that says it is larger than OUTSIDE_PICTURE_MIB is not decoded.

    Both are read from the bytes here, before any reader is made for them
    (``_reader``, ``ready``)."""
    from . import svg_safe
    if svg_safe.maybe_svg(data):
        clean = svg_safe.screened(data)
        if clean is None:
            return None
        data = clean
    size = picture_files.picture_size(data) if sized else None
    if size is not None and size[0] * size[1] * 4 > OUTSIDE_PICTURE_MIB << 20:
        return None
    return data


def _reader(data: bytes, own: bool, sized: bool = True
            ) -> tuple[QImageReader, QBuffer, bytes] | None:
    """A reader for *data* with the device it reads from and the bytes it
    reads - or None when *data* is no picture the app decodes. One that is
    not the person's *own* is looked at first (``_outside``)."""
    if not own:
        looked = _outside(data, sized) if data else None
        if looked is None:
            return None
        data = looked
    buf = _read_only(data)
    if buf is None:
        return None
    reader = QImageReader(buf)
    return (reader, buf, data) if ready(reader) else None


def ready(reader: QImageReader) -> bool:
    """Whether *reader* has a handler for its picture - found now, with the
    GIL held, so that ``read()``, which lets go of it, finds one made.

    Qt finds a picture's handler under one lock for every image plugin in
    the process, and each plugin asks the device; a device made in Python
    (our QBuffer) answers through sip, which takes the GIL. Left to
    ``read()``, a worker held Qt's lock and waited for the GIL while the
    window's thread - an icon for a field's clear button, a picture loaded
    - held the GIL and waited for Qt's lock: the app stopped for good.
    ``canRead()`` keeps the GIL, and the handler it finds stays."""
    return reader.canRead()


def decode_image(data: bytes, fit: int = 0, own: bool = False,
                 sized: bool = True) -> QImage | None:
    """*data* as a picture, or None when it is none - on the calling thread,
    which is a worker's, never the GUI thread's.

    Through QImageReader.read, which lets go of the GIL while it decodes:
    PyQt holds it through QImage.loadFromData (and QPixmap's), so a worker
    decoding a large JPEG that way stopped the window's Python for as long.
    *fit*: then scaled to fit a fit x fit square, as the image cache keeps it
    - the aspect kept, smooth; a smaller picture kept at its own size, since
    whoever draws it scales it once to the box it is drawn in (made larger
    here, a 64 px logo was scaled twice and came out soft - #75). The same steps
    the GUI thread took through QPixmap - into the pixmap's own format
    first (a JPEG is in it already), then that very ``scaled(fit, fit,
    KeepAspectRatio, SmoothTransformation)`` - so the pixels are the same;
    not the reader's own scaled decoding, whose pixels differ a little. The
    result becomes a QPixmap without a conversion.

    *own*: a file of the person's own choosing (a picon of Nerd's folder),
    decoded as Qt always decoded it - anything else is taken as from
    outside (``_outside``). *sized* False: a file on this computer (a cover
    beside the person's music may be a camera's picture), held to Qt's own
    ceiling alone."""
    got = _reader(data, own, sized)
    if got is None:
        return None
    img = got[0].read()
    if img.isNull():
        return None
    if img.format() not in _PIXMAP_FORMATS:
        img = img.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied
                                  if img.hasAlphaChannel() else QImage.Format.Format_RGB32)
    if fit > 0 and (img.width() > fit or img.height() > fit):
        img = img.scaled(fit, fit, Qt.AspectRatioMode.KeepAspectRatio,
                         Qt.TransformationMode.SmoothTransformation)
    return img


def decode_part(data: bytes, x: int, y: int, w: int, h: int) -> QImage | None:
    """Only the rectangle (*x*, *y*, *w*, *h*) of *data* - a picture from
    outside, looked at as ``decode_image`` looks at one - decoded: one
    thumbnail of a tile of them (core/trickplay.py), never the whole tile in
    memory. None when it is no picture or the rectangle is not in it."""
    got = _reader(data, False)
    if got is None or w <= 0 or h <= 0:
        return None
    reader = got[0]
    # Its size from its header (picture_files), never asked of the reader.
    size = picture_files.picture_size(got[2])
    if size is None or x < 0 or y < 0 or x + w > size[0] or y + h > size[1]:
        return None
    from PyQt6.QtCore import QRect
    reader.setClipRect(QRect(x, y, w, h))
    img = reader.read()
    if img.isNull():
        return None
    if img.format() not in _PIXMAP_FORMATS:
        img = img.convertToFormat(QImage.Format.Format_RGB32)
    return img


def checked_picture(data: bytes) -> bytes | None:
    """*data* as the disk cache keeps a picture from outside, or None when
    it is none: decoded whole (a truncated file fails), on a worker, the
    GIL let go meanwhile - as ``decode_image``. The bytes to keep are the
    ones that were decoded: an SVG's screened ones, so that whatever reads
    the cache's file later (the system's media controls, a notification,
    the phone) never opens what the original named."""
    got = _reader(data, False)
    if got is None or got[0].read().isNull():
        return None
    return got[2]


def is_picture(data: bytes) -> bool:
    """Whether *data* decodes as a picture (``checked_picture``)."""
    return checked_picture(data) is not None


def _kept(data: bytes) -> bytes:
    """A decoded picture's bytes as the disk cache keeps them: an SVG as it
    was screened, anything else as it came."""
    return _outside(data) or data


def read_capped(r: Any, limit: int = PICTURE_DOWNLOAD_MAX) -> bytes:
    """A picture's answer read a chunk at a time, at most *limit* bytes:
    more - its Content-Length says so, or it keeps coming - raises
    PictureTooLarge, the connection closed."""
    try:
        said = int(r.headers.get("Content-Length") or 0)
    except (AttributeError, TypeError, ValueError):
        said = 0
    parts: list[bytes] = []
    size = 0
    if said <= limit:
        for chunk in r.iter_content(64 * 1024):
            size += len(chunk)
            if size > limit:
                break
            parts.append(chunk)
    if said > limit or size > limit:
        r.close()
        raise PictureTooLarge(f"a picture larger than {limit >> 20} MB")
    return b"".join(parts)


def _read_only(data: bytes) -> QBuffer | None:
    """*data* as a device to read a picture from; None when there is none.
    The caller keeps it while a reader reads from it."""
    if not data:
        return None
    buf = QBuffer()
    buf.setData(data)
    return buf if buf.open(_READ_ONLY) else None


def default_image_cache_dir(sub: str = "images") -> Path:
    """Location for on-disk image bytes: reuse Qt's per-app cache dir so
    a user-triggered 'clear cache' picks it up automatically."""
    from .app_folders import cache
    base = cache()
    if not base:
        base = str(Path.home() / ".cache" / "dopeiptv")
    return Path(base) / sub


def image_cache_path(directory: Path, url: str) -> Path:
    """The disk name used by both the desktop and the library's poster reader."""
    h = hashlib.sha1(url.encode("utf-8"), usedforsecurity=False).hexdigest()
    return directory / h[:2] / h[2:]


def dir_size_bytes(path: Path) -> int:
    """Total on-disk size of *path*, best-effort (missing/unreadable files
    are silently skipped) so a broken symlink can't crash the Settings dialog."""
    if not path.exists():
        return 0
    total = 0
    for p in path.rglob("*"):
        try:
            if p.is_file():
                total += p.stat().st_size
        except OSError:
            pass
    return total


def clear_directory(path: Path) -> None:
    """Delete every file under *path* but keep the directory itself so
    the LogoLoader can write into it again without needing a mkdir race."""
    if not path.exists():
        return
    for p in sorted(path.rglob("*"), key=lambda x: -len(x.parts)):
        try:
            if p.is_file() or p.is_symlink():
                p.unlink()
            elif p.is_dir():
                p.rmdir()
        except OSError:
            pass


class WorkerSignals(QObject):
    """Signals emitted by Worker when the background task completes."""
    done = pyqtSignal(object)
    fail = pyqtSignal(str)
    finished = pyqtSignal()


class Worker(QRunnable):
    """QRunnable that executes a function in the thread pool."""

    def __init__(self, fn: Callable, *args: Any, **kwargs: Any) -> None:
        super().__init__()
        # QThreadPool must not delete us on the pool thread: WorkerSignals
        # lives in the main thread and would otherwise be destroyed from the
        # wrong thread mid-signal-delivery.
        self.setAutoDelete(False)
        self.fn, self.args, self.kwargs = fn, args, kwargs
        self.signals = WorkerSignals()

    @pyqtSlot()
    def run(self) -> None:
        # Any exception that escapes this method surfaces via PyQt as
        # qFatal on newer Qt/PyQt versions and terminates the process
        # via SIGABRT. Trap absolutely everything - including
        # SystemExit / KeyboardInterrupt / anything raised while
        # signal-emit is dispatching - and forward the message
        # through .fail so run_async's on_fail path still runs.
        # A traceback here would spam stderr on every routine
        # network miss (DNS unreachable, dead provider host, 5xx)
        # since those all raise inside fetch; on_fail already gets
        # the message string, and any genuinely-uncaught crash is
        # caught by the installed sys.excepthook.
        try:
            result = self.fn(*self.args, **self.kwargs)
        except BaseException as e:
            try:
                # The user's language where the error has one.
                localized = getattr(e, "localized", None)
                self.signals.fail.emit(
                    localized() if callable(localized) else str(e))
            except BaseException:
                pass
        else:
            try:
                self.signals.done.emit(result)
            except BaseException:
                pass
        finally:
            try:
                self.signals.finished.emit()
            except BaseException:
                pass


_ACTIVE_WORKERS: set[Worker] = set()


def run_async(pool: QThreadPool, fn: Callable, on_done: Callable,
              on_fail: Callable | None = None, *args: Any,
              **kwargs: Any) -> Worker:
    """Schedule *fn* on *pool* and connect done/fail callbacks.

    Callbacks are wired with an explicit QueuedConnection so they run
    on the receiving QObject's thread regardless of PyQt's heuristics
    for plain-callable targets - which on some builds default to
    DirectConnection and dispatch on the worker thread, so a
    QPixmap/QWidget touched in on_done/on_fail then trips a
    thread-affinity qFatal and aborts the process."""
    return _start(pool, Worker(fn, *args, **kwargs), on_done, on_fail)


def _start(pool: QThreadPool, w: Worker, on_done: Callable,
           on_fail: Callable | None = None, priority: int = 0) -> Worker:
    """run_async's work: *w*'s callbacks wired and *w* started on *pool*
    at *priority* (the higher, the sooner)."""
    ct = Qt.ConnectionType.QueuedConnection
    w.signals.done.connect(on_done, ct)  # type: ignore[call-arg]
    if on_fail:
        w.signals.fail.connect(on_fail, ct)  # type: ignore[call-arg]
    _ACTIVE_WORKERS.add(w)
    w.signals.finished.connect(  # type: ignore[call-arg]
        lambda: _ACTIVE_WORKERS.discard(w), ct)
    if priority:
        pool.start(w, priority)
    else:
        pool.start(w)               # run_async's work: started as it always was
    return w


class _GuiCalls(QObject):
    """Calls handed to the GUI thread (on_gui_thread). Made on whichever
    thread asks first and moved to the GUI thread at once, so the queued
    signal is always delivered there."""

    call = pyqtSignal(object)

    def __init__(self) -> None:
        super().__init__()
        self.call.connect(self._run, Qt.ConnectionType.QueuedConnection)  # type: ignore[call-arg]

    @pyqtSlot(object)
    def _run(self, job: Any) -> None:
        fn, args = job
        try:
            fn(*args)
        except Exception as e:
            log.info("a call for the window's thread failed: %s", e)


_gui_calls: _GuiCalls | None = None
_gui_lock = threading.Lock()


def on_gui_thread(fn: Callable[..., Any], *args: Any) -> None:
    """Run fn(*args) on the GUI thread: at once when called there (or
    before there is an application), else queued to it - for what must
    never happen on a worker, a QSettings write above all (one QSettings
    object is not safe to share between threads)."""
    from PyQt6.QtCore import QCoreApplication, QThread
    app = QCoreApplication.instance()
    if app is None or QThread.currentThread() is app.thread():
        fn(*args)
        return
    global _gui_calls
    from PyQt6 import sip
    with _gui_lock:
        calls = _gui_calls
        # Made again when the application it was made for has gone (a
        # test's, before another's): Qt deleted it with that one.
        if calls is None or sip.isdeleted(calls) or calls.thread() is not app.thread():
            calls = _GuiCalls()
            calls.moveToThread(app.thread())
            _gui_calls = calls
    calls.call.emit((fn, args))


def _image_get(url: str) -> Callable[..., Any]:
    """requests.get for an image - on the playing source's route while
    Nerd gives it one (core/net_route.py: own DNS, IP version, a pinned
    certificate)."""
    from . import net_route
    route = net_route.current()
    if not route.active:
        return requests.get
    from .net_adapter import getter
    return getter(route)


def _ignore_result(_result: object) -> None:
    """on_done for work that is done for its side effect."""


def _offline_skips(url: str) -> bool:
    """Whether offline mode keeps *url* from being fetched (core/offline.py:
    a picture at home still is)."""
    from . import offline
    return offline.on() and bool(offline.refusal(url))


#: The image cache folders a loader has set out to prune this session.
_PRUNED: set[str] = set()


class _Recent(OrderedDict):
    """A loader's pictures in memory, the least recently used first. A
    picture read - painted - counts as used: one on screen is never the
    first to go because it was loaded long ago (the window's lists read
    them with ``get`` on every paint)."""

    def get(self, key: Any, default: Any = None) -> Any:
        try:
            value = self[key]
        except KeyError:
            return default
        self.move_to_end(key)
        return value


class LogoLoader(QObject):
    """Asynchronous image downloader with in-memory cache.

    *max_size* bounds the cached pixmap (aspect-ratio preserved) - keep
    this small for tiny list icons and larger for anything meant to be
    shown big (posters, cast photos), since a low-res cache blurs badly
    once scaled back up.

    A picture is decoded once, on the loader's pool, already at that size
    (``decode_image``: the GIL let go while it decodes); the GUI thread only
    makes the pixmap of it, never a decode or a scale.

    What is on screen comes first and stays (#58's posters): the newest ask
    is answered first (``get``: a rising priority on the pool), one asked
    for again while it waits moves up (``bump``), asks for what was left
    behind long ago are let go once more than ``MAX_QUEUED`` wait
    (``dropped`` says which, so a page asks again for what it still shows),
    a picture painted counts as used (``_Recent``) and the pictures a page
    says it shows (``keep``) are never let go to make room.
    """

    #: The asks that may wait for the pool; older ones beyond are let go.
    MAX_QUEUED = 160
    #: The addresses of asks let go unanswered (MAX_QUEUED): a page that
    #: still shows one asks for it again.
    dropped = pyqtSignal(list)

    def __init__(self, pool: QThreadPool, max_size: int = 96,
                 max_entries: int = 2000,
                 cache_dir: Path | str | None = None,
                 max_bytes: int = 64 * 1024 * 1024,
                 disk_budget: int = 2560 * 1024 * 1024) -> None:
        super().__init__()
        self.pool = pool
        self.max_size = max_size
        self.max_entries = max_entries
        # Bounded LRU: older entries drop out as we scroll through big
        # provider dumps so the process doesn't grow unbounded. The bound
        # is in BYTES, not entries - 2000 pixmaps sounds harmless but at
        # 320 px it is close to a gigabyte of decoded RGBA sitting in RAM
        # after a long browse. Evicted entries reload from the disk cache
        # in a few ms, so a tight budget costs nothing visible.
        self.max_bytes = max_bytes
        self._cache_bytes = 0
        self.cache: OrderedDict[str, QPixmap] = _Recent()
        self.waiting: dict[str, list[Callable]] = {}
        # Asks on the pool not begun yet, the oldest first (bump, the trim
        # past MAX_QUEUED); a fetch takes its own out as it begins, on the
        # pool's thread - hence the lock.
        self._queued: OrderedDict[str, Worker] = OrderedDict()
        self._queue_lock = threading.Lock()
        self._seq = 0
        # Per page (an ImageSource), the pictures it shows now: never let go
        # to make room (keep). Weak: a page gone keeps nothing.
        import weakref
        self._kept: weakref.WeakKeyDictionary[Any, frozenset[str]] = weakref.WeakKeyDictionary()
        # Failed URLs get a per-URL expiry timestamp. 404/410/451 get
        # a long TTL because the endpoint is genuinely gone; any other
        # failure (timeout, 500, connection reset) gets a much shorter
        # cooldown so the delegate doesn't re-queue the same URL on
        # every paint and drown the pool in retrying jobs while still
        # being able to retry once the hiccup is over.
        self.dead: dict[str, float] = {}
        self.dead_ttl_permanent: float = 3600.0
        self.dead_ttl_transient: float = 20.0
        # Host-level circuit breaker. A provider whose image server is
        # down (or resetting connections) has hundreds of URLs in one
        # category; without this, each dead URL burns a worker for up
        # to its full connect timeout and the queue starves out the
        # hosts that DO work (TMDB). Three straight failures on a host
        # put the whole host on a cooldown so every remaining URL on
        # it short-circuits to the fallback instantly; one success
        # resets the counter.
        self.dead_hosts: dict[str, float] = {}
        self._host_strikes: dict[str, int] = {}
        self.host_strike_limit: int = 2
        self.host_cooldown: float = 60.0
        # Disk cache: raw response bytes, keyed by URL hash. Lets
        # evicted RAM entries reload in a few ms from local SSD instead
        # of re-hitting the network.
        self.disk_dir: Path | None = (
            Path(cache_dir) if cache_dir is not None else None)
        # Where the app's own pictures are (core/picture_files.py): its
        # cache - the frames and album art made there, this loader's copies.
        picture_files.trust_also("cache", str(default_image_cache_dir("images").parent))
        if self.disk_dir is not None:
            picture_files.trust_also("cache", str(self.disk_dir))
        # The disk cache had NO automatic bound - it grew for every image
        # ever fetched until the user found the manual clear button in
        # Settings. Prune it back under budget (2.5 GB - generous, covers
        # several full provider dumps; disk is cheap, re-downloads are not)
        # once per session, off the GUI thread. 0 disables (tests drive
        # _prune_disk_cache directly).
        self.disk_budget = int(disk_budget)
        # Once per folder, not per loader: the window's logos and posters
        # share one cache, and each had walked all of it (docs/PERFORMANCE.md).
        folder = str(self.disk_dir) if self.disk_dir is not None else ""
        if folder and self.disk_budget > 0 and folder not in _PRUNED:
            _PRUNED.add(folder)
            # Deferred a few seconds so the prune's directory walk never
            # competes with the startup burst (EPG cache load, first list
            # fetch) and short-lived sessions skip it entirely. Parented
            # timer: dies with the loader, so it can never fire on a
            # destroyed object. A bound method, not a lambda over self: the
            # lambda closed a reference cycle through the timer, and the
            # garbage collector could clear its closure before the timer
            # fired - a segfault in the timeout.
            t = QTimer(self)
            t.setSingleShot(True)
            t.setInterval(5000)
            t.timeout.connect(self._start_prune)
            t.start()

    def _start_prune(self) -> None:
        run_async(self.pool, self._prune_disk_cache, _ignore_result)

    def _prune_disk_cache(self) -> int:
        """Delete the oldest cached image files until the disk cache fits
        the budget again. Runs on a pool thread (pure filesystem work, no
        Qt objects). Returns the number of bytes freed, for the tests."""
        d = self.disk_dir
        if d is None or not d.exists():
            return 0
        files: list[tuple[float, int, Path]] = []
        total = 0
        for p in d.rglob("*"):
            try:
                if not p.is_file():
                    continue
                st = p.stat()
            except OSError:
                continue
            files.append((st.st_mtime, st.st_size, p))
            total += st.st_size
        if total <= self.disk_budget:
            return 0
        freed = 0
        # Oldest first, and stop at 90% of the budget so the next session
        # doesn't immediately have to prune again.
        target = int(self.disk_budget * 0.9)
        for _mtime, size, p in sorted(files):
            try:
                p.unlink()
            except OSError:
                continue
            total -= size
            freed += size
            if total <= target:
                break
        return freed

    @staticmethod
    def _host_of(url: str) -> str:
        # scheme://HOST[:port]/... - cheap split, no urlparse import.
        try:
            return url.split("/", 3)[2].lower()
        except IndexError:
            return url

    #: Hard cap on the dead-URL tombstone map. Entries are only ever removed
    #: when the SAME url is re-requested after expiry - never for urls you
    #: scrolled past once - so a long browse over providers with many broken
    #: image links grew it without bound.
    DEAD_CAP = 4096

    def _mark_dead(self, url: str, ttl: float) -> None:
        # Trimmed in place, never rebound: the window hands one dict to both
        # image loaders, and a new dict here quietly ended that sharing.
        self.dead[url] = time.monotonic() + ttl
        if len(self.dead) > self.DEAD_CAP:
            now = time.monotonic()
            entries = list(self.dead.items())
            for u, t in entries:
                if t <= now:
                    self.dead.pop(u, None)
            if len(self.dead) > self.DEAD_CAP:
                # Still over after dropping expired ones: keep the entries
                # with the longest remaining cooldown (permanent 404s), the
                # short transient cooldowns are the cheapest to re-learn.
                ranked = sorted(self.dead.items(), key=lambda kv: kv[1])
                for u, _t in ranked[:len(ranked) - self.DEAD_CAP]:
                    self.dead.pop(u, None)

    def _strike_host(self, url: str) -> None:
        host = self._host_of(url)
        n = self._host_strikes.get(host, 0) + 1
        self._host_strikes[host] = n
        if (n >= self.host_strike_limit
                and host not in self.dead_hosts):
            _img_dbg(f"host DEAD({self.host_cooldown:.0f}s) {host}")
            self.dead_hosts[host] = time.monotonic() + self.host_cooldown

    def _clear_host(self, url: str) -> None:
        host = self._host_of(url)
        self._host_strikes.pop(host, None)
        self.dead_hosts.pop(host, None)

    def is_dead(self, url: str | None) -> bool:
        if not url:
            return False
        if dest_guard.left_alone(self._host_of(url).partition(":")[0]):
            return True
        now = time.monotonic()
        host_expiry = self.dead_hosts.get(self._host_of(url))
        if host_expiry is not None:
            if now < host_expiry:
                return True
            self.dead_hosts.pop(self._host_of(url), None)
            self._host_strikes.pop(self._host_of(url), None)
        expiry = self.dead.get(url)
        if expiry is None:
            return False
        if now >= expiry:
            self.dead.pop(url, None)
            return False
        return True

    def cooldown_left(self, url: str | None) -> float:
        """Seconds until *url* - or its host - may be fetched again (0: now)."""
        if not url:
            return 0.0
        now = time.monotonic()
        until = max(self.dead.get(url, 0.0), self.dead_hosts.get(self._host_of(url), 0.0))
        return max(0.0, until - now)

    def _disk_path(self, url: str) -> Path | None:
        if self.disk_dir is None:
            return None
        return image_cache_path(self.disk_dir, url)

    #: The person's own folders whose pictures get a small copy: Local files'
    #: (their shares and discs) and the downloads' (core/picture_files.py).
    COPY_GROUPS = ("local", "downloads")

    def _local_copy(self, path: str, fit: int) -> Path | None:
        """Where the small copy of the picture file *path* at *fit* is kept -
        named by the file's path, modified time and size, so one changed
        since is copied anew and the old copy ages out with the disk cache
        (``_prune_disk_cache``) - or None: no disk cache, a picture not of
        the person's own folders (``COPY_GROUPS``: the app's own are small
        already, a picon's folder its own), or no file there. One look at
        the file (picture_files.stamp), nothing read."""
        if self.disk_dir is None or fit <= 0 \
                or not any(picture_files.in_group(g, path) for g in self.COPY_GROUPS):
            return None
        st = picture_files.stamp(path)
        if st is None:
            return None
        name = f"{os.path.normcase(os.path.abspath(path))}|{st[0]}|{st[1]}|{fit}"
        h = hashlib.sha1(name.encode("utf-8", "surrogatepass"),
                         usedforsecurity=False).hexdigest()
        return self.disk_dir / "local" / h[:2] / h[2:]

    @staticmethod
    def _read_copy(copy: Path, fit: int) -> QImage | None:
        """A small copy's picture, or None (none there; one cut short is
        removed, and made again from the picture itself)."""
        try:
            data = copy.read_bytes()
        except OSError:
            return None
        img = decode_image(data, fit) if data else None
        if img is None:
            copy.unlink(missing_ok=True)
            return None
        _img_dbg(f"copy hit {copy.name}")
        return img

    @staticmethod
    def _write_copy(copy: Path, img: QImage) -> None:
        """*img* - the picture as the cache keeps it, at its size - kept as a
        small copy: JPEG, PNG for one with transparency; written beside it
        and then moved into place, so a copy is whole or not there."""
        try:
            copy.parent.mkdir(parents=True, exist_ok=True)
            part = copy.with_name(f"{copy.name}.{threading.get_ident()}.part")
            kind, quality = ("PNG", -1) if img.hasAlphaChannel() else ("JPG", 88)
            if not img.save(str(part), kind, quality):
                part.unlink(missing_ok=True)
                return
            os.replace(part, copy)
        except OSError as e:
            _img_dbg(f"copy not kept: {e}")

    def disk_file(self, url: str) -> Path | None:
        """The cached copy of *url* on disk, when there is one."""
        path = self._disk_path(url)
        return path if path is not None and path.is_file() else None

    #: Answers fetch_file takes beside image/*: the generic types some image
    #: hosts (S3 buckets, panels) send - kept only when the bytes are a picture.
    _GENERIC_TYPES = ("application/octet-stream", "binary/octet-stream")

    def fetch_file(self, url: str, timeout: float = 5.0,
                   max_bytes: int = 2 * 1024 * 1024) -> Path | None:
        """*url* fetched into the disk cache now, on the calling thread -
        never the window's (it blocks for up to *timeout*): the file
        ``disk_file`` reads, or None - no disk cache, not a web address, the
        address or its host on cooldown, an answer that is not an image or
        is larger than *max_bytes*. As the lists' own fetches: the same user
        agent and route, the same dead-address and host cooldowns. No Qt
        object but a QImageReader (thread-safe), to check the bytes decode."""
        dp = self._disk_path(url)
        if dp is None or not url.lower().startswith(("http://", "https://")):
            return None
        if dp.is_file():
            return dp
        if self.is_dead(url) or _offline_skips(url) or privacy.picture_held(url):
            return None
        try:
            r = _image_get(url)(url, headers=_IMG_HEADERS, stream=True,
                                timeout=(min(3.05, timeout), timeout))
        except Exception as e:
            _img_dbg(f"file FAIL {type(e).__name__} {url}")
            self._mark_dead(url, self.dead_ttl_transient)
            self._strike_host(url)
            return None
        try:
            self._clear_host(url)
            if r.status_code != 200:
                permanent = r.status_code in (400, 404, 410, 451)
                self._mark_dead(url, self.dead_ttl_permanent if permanent
                                else self.dead_ttl_transient)
                _img_dbg(f"file {r.status_code} {url}")
                return None
            ctype = str(r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if not (ctype.startswith("image/") or ctype in self._GENERIC_TYPES):
                _img_dbg(f"file not an image ({ctype or 'no type'}) {url}")
                self._mark_dead(url, self.dead_ttl_permanent)
                return None
            try:
                said = int(r.headers.get("Content-Length") or 0)
            except ValueError:
                said = 0
            data = b""
            if said <= max_bytes:
                parts, size = [], 0
                for chunk in r.iter_content(64 * 1024):
                    parts.append(chunk)
                    size += len(chunk)
                    if size > max_bytes:
                        break
                data = b"".join(parts)
            if said > max_bytes or len(data) > max_bytes:
                # Too big for this reader only: the lists may still show it.
                _img_dbg(f"file too big {url}")
                return None
            kept = checked_picture(data)
            if kept is None:
                _img_dbg(f"file not a picture ({len(data)}B) {url}")
                self._mark_dead(url, self.dead_ttl_permanent)
                return None
            dp.parent.mkdir(parents=True, exist_ok=True)
            tmp = dp.with_name(dp.name + f".{threading.get_ident()}.part")
            tmp.write_bytes(kept)
            tmp.replace(dp)
            _img_dbg(f"file ok {len(data)}B {url}")
            return dp
        except Exception as e:
            _img_dbg(f"file FAIL {type(e).__name__} {url}")
            self._mark_dead(url, self.dead_ttl_transient)
            return None
        finally:
            r.close()

    @staticmethod
    def _pm_bytes(pm: QPixmap) -> int:
        # Decoded pixmap cost: width x height x 4 (RGBA). Never zero, so
        # even null pixmaps count as an entry.
        return max(1024, pm.width() * pm.height() * 4)

    def _store(self, url: str, pm: QPixmap) -> None:
        old = self.cache.pop(url, None)
        if old is not None:
            self._cache_bytes -= self._pm_bytes(old)
        self.cache[url] = pm
        self._cache_bytes += self._pm_bytes(pm)
        # A URL that once failed but now decoded fine is alive again -
        # and so is its host.
        self.dead.pop(url, None)
        self._clear_host(url)
        # The least recently used first - but never a picture a page shows
        # (keep): past those the budget may stand over, by what is on screen.
        shown = self._shown()
        passed = 0
        while self.cache and passed < len(self.cache) and (
                len(self.cache) > self.max_entries or self._cache_bytes > self.max_bytes):
            first = next(iter(self.cache))
            if first in shown:
                self.cache.move_to_end(first)
                passed += 1
                continue
            evicted = self.cache.pop(first)
            self._cache_bytes -= self._pm_bytes(evicted)

    # -- what is on screen first ---------------------------------------------------

    def keep(self, owner: Any, urls: Any) -> None:
        """*owner* (a page) shows *urls* now: never let go to make room until
        it says otherwise - or is gone. None or nothing keeps nothing."""
        got = frozenset(u for u in (urls or ()) if u)
        if got:
            self._kept[owner] = got
        else:
            self._kept.pop(owner, None)

    def _shown(self) -> set[str]:
        out: set[str] = set()
        for urls in list(self._kept.values()):
            out |= urls
        return out

    def _next_priority(self) -> int:
        """A priority above every ask before it: the newest first."""
        self._seq = (self._seq + 1) & 0x3FFFFFFF
        return self._seq

    def bump(self, url: str | None) -> None:
        """*url*, still waiting for the pool, asked for again: it goes next."""
        if not url:
            return
        with self._queue_lock:
            w = self._queued.get(url)
            if w is None or not self.pool.tryTake(w):
                return
            self._queued.move_to_end(url)
        self.pool.start(w, self._next_priority())

    def _trim_queue(self) -> None:
        """The oldest asks still waiting let go once more than MAX_QUEUED
        wait: pictures of what was scrolled past long ago, which a page asks
        for again if it shows them (dropped)."""
        gone: list[tuple[str, Worker]] = []
        with self._queue_lock:
            while len(self._queued) > self.MAX_QUEUED:
                url, w = self._queued.popitem(last=False)
                if self.pool.tryTake(w):
                    gone.append((url, w))
        if not gone:
            return
        for url, w in gone:
            self.waiting.pop(url, None)
            _ACTIVE_WORKERS.discard(w)
        self.dropped.emit([url for url, _w in gone])

    def get(self, url: str | None, callback: Callable[[QPixmap], None]) -> None:
        if not url:
            return
        if url in self.cache:
            self.cache.move_to_end(url)
            callback(self.cache[url])
            return
        if url in self.waiting:
            self.waiting[url].append(callback)
            self.bump(url)
            return
        self.waiting[url] = [callback]
        disk_path = self._disk_path(url)
        # Bound to a local before it becomes a default argument: the empty
        # case returned above, so url is a str from here on - but a default
        # expression is typed where it is written, not where the narrowing
        # happened, so the parameter took the declared `str | None`.
        src: str = url
        fit = self.max_size

        # fetch() answers with the picture decoded here, on the pool, at the
        # size the cache keeps (decode_image): None when nothing was served
        # (skipped, gone, unreadable), a null QImage when what was served is
        # no picture. A QImage, never a QPixmap: QPixmap is GUI-thread only in
        # Qt6 and touching one here aborts the whole process on newer PyQt6.
        def fetch(u: str = src, dp: Path | None = disk_path) -> tuple[str, QImage | None]:
            # A file's path (a frame the app made, a cover beside the
            # person's music, a picon) is read straight off disk - no
            # network machinery, no circuit breaker, no second disk cache.
            # A provider writes its rows' pictures too, so only from where
            # the app's own pictures are, a plain file, of a picture's size
            # (core/picture_files.py): "/dev/zero" was read until the
            # memory was gone.
            # A picture the app draws itself (the demo's logos and posters,
            # core/drawn_art.py): drawn here, nothing fetched or read.
            if drawn_art.is_drawn(u):
                return u, drawn_art.render(u, fit)
            local = picture_files.local_path(u)
            if local is not None:
                # A picture of the person's own folders: its small copy
                # when it is unchanged (``_local_copy``) - a cover on a
                # share was read whole, and scaled down, every time it was
                # shown again.
                copy = self._local_copy(local, fit)
                if copy is not None:
                    img = self._read_copy(copy, fit)
                    if img is not None:
                        return u, img
                data = picture_files.read(local)
                if data is None:
                    _img_dbg(f"not a picture file the app reads ({picture_files.why_not(local)}) {u}")
                    return u, None
                img = decode_image(data, fit, own=picture_files.in_group("picons", local),
                                   sized=False)
                if copy is not None and img is not None:
                    self._write_copy(copy, img)
                return u, img
            # Disk cache read: validate by decoding it. If a previous
            # session was killed mid-write (e.g. crash on shutdown) the file
            # is truncated and does not decode - in that case unlink the bad
            # file and fall through to a fresh network fetch so the cover
            # isn't stuck as a placeholder forever.
            if dp is not None and dp.exists():
                try:
                    data = dp.read_bytes()
                    if data:
                        img = decode_image(data, fit)
                        if img is not None:
                            _img_dbg(f"disk hit {u}")
                            return u, img
                        _img_dbg(f"disk CORRUPT, refetching {u}")
                        dp.unlink(missing_ok=True)
                except OSError:
                    try:
                        dp.unlink(missing_ok=True)
                    except OSError:
                        pass
            # A host that tripped the circuit breaker WHILE this job sat
            # in the queue: skip the network entirely. Scrolling a big
            # category queues hundreds of jobs for one host before the
            # first couple fail and mark it dead; without this re-check,
            # every already-queued job still spends its full connect
            # timeout on a host we already know is down. Returning nothing
            # makes done() paint nothing (placeholder) without a network
            # round-trip or another strike.
            if self.is_dead(u):
                _img_dbg(f"host cooldown skip {u}")
                return u, None
            # Offline mode: the disk's copy or nothing - never asked, and
            # never marked dead, so it comes once the network is back.
            if _offline_skips(u):
                _img_dbg(f"offline skip {u}")
                return u, None
            # What plays privately: TMDB's pictures of it from the disk's
            # copy alone (core/privacy.hold_pictures) - fetching one would
            # say which title is on. It comes once the playback is over.
            if privacy.picture_held(u):
                _img_dbg("private skip")
                return u, None
            # Short connect timeout: a host that's down should cost a
            # worker ~3 s, not the full read timeout - with hundreds
            # of URLs on one dead provider host that difference is
            # what keeps the queue from starving the working hosts.
            # Read a chunk at a time, up to a size no picture has: an
            # answer that never ends filled the memory.
            r = _image_get(u)(u, headers=_IMG_HEADERS, timeout=(3.05, 15), stream=True)
            try:
                # ANY HTTP response - even a 404 - proves the host itself
                # is alive, so reset its circuit-breaker strikes. Only
                # connection-level failures (reset, timeout, DNS) should
                # ever take a whole host down; a panel with some missing
                # image files must not have its working covers blocked.
                self._clear_host(u)
                # Long TTL for legitimately-dead endpoints (and 400s -
                # a malformed URL from provider data never starts
                # working), short TTL for everything else so a temporary
                # 500 gets a brief cooldown instead of a session-long ban.
                if r.status_code in (400, 404, 410, 451):
                    _img_dbg(f"net {r.status_code} DEAD(1h) {u}")
                    self._mark_dead(u, self.dead_ttl_permanent)
                r.raise_for_status()
                try:
                    data = read_capped(r)
                except PictureTooLarge:
                    _img_dbg(f"net too large DEAD(1h) {u}")
                    self._mark_dead(u, self.dead_ttl_permanent)
                    return u, QImage()
            finally:
                r.close()
            _img_dbg(f"net {r.status_code} ok {len(data)}B {u}")
            if not data:
                return u, None
            img = decode_image(data, fit)
            # A 200 that is not an image (a panel's HTML error page) must not
            # reach the disk cache: the next paint read it back, found it
            # corrupt, deleted it and fetched again - on every paint.
            if dp is not None and img is not None:
                try:
                    dp.parent.mkdir(parents=True, exist_ok=True)
                    # Write to a sibling temp path and rename so a crash
                    # mid-write can never leave a truncated file behind
                    # for the next session to trip over. An SVG as it was
                    # screened (checked_picture): the file is read by more
                    # than this loader.
                    tmp = dp.with_name(dp.name + ".part")
                    tmp.write_bytes(_kept(data))
                    tmp.replace(dp)
                except OSError as e:
                    _img_dbg(f"disk WRITE FAILED {e} {u}")
            return u, img if img is not None else QImage()

        def done(result: tuple[str, QImage | None]) -> None:
            u, img = result
            callbacks = self.waiting.pop(u, [])
            if img is None:
                # Nothing = skipped (host on cooldown) or nothing served.
                # Just drop the pending entry; the delegate keeps the
                # placeholder and will re-try once the cooldown expires.
                # Nothing served and no cooldown yet (a local thumbnail that
                # is gone or unreadable) gets a short one, or every paint
                # queued the same failing read again.
                if not self.is_dead(u):
                    self._mark_dead(u, self.dead_ttl_transient)
                return
            # Decoded and scaled on the pool already: only the pixmap is
            # made here, from an image in a format it takes as it is.
            pm = QPixmap.fromImage(img) if not img.isNull() else QPixmap()
            if pm.isNull():
                _img_dbg(f"DECODE FAILED DEAD(1h) {u}")
                self._mark_dead(u, self.dead_ttl_permanent)
                for cb in callbacks:
                    try:
                        cb(QPixmap())
                    except RuntimeError:
                        pass
                return
            self._store(u, pm)
            for cb in callbacks:
                try:
                    cb(pm)
                except RuntimeError:
                    pass

        def on_fail(_msg: str) -> None:
            # Cool the URL down briefly so the delegate doesn't re-fire
            # a fetch for it on every subsequent paint - that's what
            # let a single flaky endpoint saturate the pool with
            # repeat attempts and eventually starve every other
            # cover. If fetch() already marked it dead with the
            # permanent TTL (real 404), keep that longer timeout.
            if url not in self.dead:
                _img_dbg(f"net FAIL cooldown(20s) {_msg[:80]} {url}")
                self._mark_dead(url, self.dead_ttl_transient)
            # Only CONNECTION-level failures count toward the host
            # circuit breaker. An HTTP error response ("404 Client
            # Error: ...", "500 Server Error: ...") proves the host
            # answered - a panel with missing image files must not
            # get its working covers blocked. requests formats status
            # failures with the code first, so that prefix is the
            # discriminator.
            if not re.match(r"\s*\d{3} (Client|Server) Error", _msg):
                self._strike_host(url)
            callbacks = self.waiting.pop(url, [])
            for cb in callbacks:
                try:
                    cb(QPixmap())
                except RuntimeError:
                    pass

        def begun(u: str = src) -> tuple[str, QImage | None]:
            # No longer waiting for the pool: neither moved up nor let go.
            with self._queue_lock:
                self._queued.pop(u, None)
            return fetch()

        w = Worker(begun)
        with self._queue_lock:
            self._queued[src] = w
        _start(self.pool, w, done, on_fail, self._next_priority())
        self._trim_queue()
