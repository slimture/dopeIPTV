"""What the home server's lineup gives a paired device beyond its channels:
each channel's logo and its guide (docs/design/server-api.md section 8.4;
step 4 of its build order). No Qt but QtGui's QImage, imported only where a
logo is made - and its absence is no logo, never an error.

**Logos.** A channel's ``logo`` is ``/api/v1/logos/<id>``: the id an HMAC
under a key drawn from the server's TLS key of the channel's source, stream
and logo address - never the provider's address, which may name its
account. The map from id to channel is built once per lineup the server
builds (``Logos._map``). ``GET /api/v1/logos/<id>`` (``watch``, the same
token; a kids device only its own lineup's) answers the server's own copy
as PNG: no client ever contacts a logo's host. The server fetches it
(``fetch``) through the source's own route, proxy and headers (core/
net_route, Nerd) - the headers only while the scheme, host and port are the
source's own (``_origin``) - on the app's guarded request path
(core/_lazy_requests: core/dest_guard judges every connection), never with
a login in its address (such a channel's ``logo`` is null), never to this
computer or - for a source on the internet, as the window's picture loader
judges it (``source_internet``: a playlist file on this computer is none,
a source whose own list may name the home network lets it) - the home
network (core/stream_address.picture_refusal, dest_guard.note_outside), with no
redirect followed by requests: each hop by hand, judged again
(dest_guard.redirect_refusal) and within the same size and deadline - at
most ``LOGO_MAX`` bytes, image types alone, ``LOGO_DEADLINE_S`` in all.
Only a raster picture is decoded, told by its first bytes (PNG, JPEG, GIF,
WebP, BMP: ``raster_kind``) and its size from its header (core/
picture_files.picture_size) - an SVG is never decoded here: with ``<text>``
in it Qt's font database aborts a process without a QGuiApplication, which
``dopeiptv --server`` is. Made at most ``LOGO_SIDE`` pixels a side and
written to the server's cache (``server-logos``) as PNG; a logo that could
not be had is not asked again for ``MISS_S`` - one whose host did not answer,
or answered that it is busy, only once it failed so ``PASSING_TRIES`` times:
until then it is answered as one on its way (``Passing``). At most ``FETCHING_MAX`` are
fetched at once, on threads of their own: a request waits ``LOGO_WAIT_S``
for one and is then answered ``503`` with ``Retry-After`` (``LogoBusy``),
never a 404, while the fetch goes on for the next. The cache
keeps the logos of the lineup the server holds: each lineup built prunes
the others (``prune``, at most ``PRUNE_MAX`` entries looked at).

**The guide.** ``GET /api/v1/guide?source=&streams=&from=&to=`` - at most
``GUIDE_CHANNELS`` channels and ``GUIDE_SPAN_S`` a request; ``streams`` the
ids ``/channels`` gives, joined by commas, read whole (server_api
.WHOLE_FIELDS: cut short, it named other channels) - answers each
channel's programmes from the source's guide texts beside its copy on disk
(providers/epg_texts.py, written once per copy on a thread of their own
from the copy alone, never a download: services/server_xtream.Programmes);
``"pending": true`` until they are written. A kids device gets only its
own lineup's channels.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import threading
import time
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit

from ..core.log import log

#: A logo's download at most, its whole time at most, its hops at most.
LOGO_MAX = 2 * 1024 * 1024
LOGO_DEADLINE_S = 10.0
LOGO_HOPS = 4
#: A logo made at most this many pixels a side; a picture of more pixels
#: than PIXELS_MAX (by its header) is never decoded.
LOGO_SIDE = 512
PIXELS_MAX = 4096 * 4096
#: A logo that could not be had is not asked again for this long; one kept
#: is fetched again after FRESH_S.
MISS_S = 3600.0
#: One that failed for a reason that may pass is asked for again after
#: PASSING_REST_S; this many times in a row, and it could not be had.
PASSING_REST_S = 8.0
PASSING_TRIES = 3
FRESH_S = 7 * 86400.0
#: Logos fetched at once at most (the API's threads).
FETCHING_MAX = 6
#: How long a request waits for a logo that is not in the cache, and how
#: many may wait at once. The fetch goes on by itself and the next request
#: has it: a phone has some six connections to the server, and logos that
#: held them all until their own servers answered (ten seconds each) kept
#: its change of channel waiting in the phone.
LOGO_WAIT_S = 1.0
WAITING_MAX = 24
#: The logos in line to be fetched, the newest asked for first; the oldest
#: is let go of past this.
LINE_MAX = 256
#: A host whose logos took HOST_SLOW_S and gave nothing HOST_FAILS times in
#: a row is not asked for HOST_REST_S.
HOST_SLOW_S = 2.5
HOST_FAILS = 2
HOST_REST_S = 120.0
#: The cache's entries looked at, at most, when a lineup prunes it.
PRUNE_MAX = 20_000
#: A write cut short is let go once it is this old (a write takes seconds).
PART_AGE_S = 300.0
#: A cached logo of no channel in the lineup is let go only once it is this
#: old: a channel that dropped out for a moment keeps its logo.
PRUNE_AGE_S = 86400.0
#: ... and, while a lineup leaves a served source out (its list not read),
#: only once this old - a week: a source's channels never read again do not
#: keep their logos for good.
PRUNE_PARTIAL_S = 7 * 86400.0
_CACHED = re.compile(r"[0-9a-f]{20}\.png")
#: The guide: channels and seconds a request, programmes a channel.
GUIDE_CHANNELS = 100
GUIDE_SPAN_S = 24 * 3600
GUIDE_PROGRAMMES = 200
_LOGO_ID = re.compile(r"[0-9a-f]{20}")
_STREAMS = re.compile(r"[0-9A-Za-z._:-]{1,64}(?:,[0-9A-Za-z._:-]{1,64}){0,99}")
_REDIRECTS = (301, 302, 303, 307, 308)
#: The app's own refusals (core/_lazy_requests.py): no other answer later.
_REFUSED_HERE = ("RedirectRefused", "DestinationRefused", "LoginHeld", "OfflineRefused")
USER_AGENT = "dopeIPTV"


def _api_error(status: int, code: str, message: str, **more: Any) -> Exception:
    from .server_api import ApiError
    return ApiError(status, code, message, **more)


class LogoBusy(Exception):
    """The logo is not here yet: asked again later."""


class Passing(Exception):
    """A picture not had for a reason that may pass: its host did not answer
    or broke off, or said that it is busy (408, 429, 5xx)."""


class _Fetch:
    """One logo being fetched, and what those who asked for it get."""

    __slots__ = ("done", "data", "busy")

    def __init__(self) -> None:
        self.done = threading.Event()
        self.data: bytes | None = None
        self.busy = False


def holds_login(url: str) -> bool:
    """Whether a logo's address holds a login: never fetched, its ``logo``
    null. The name of a host a source is at holds none, though a login may be
    a word of it - a user "demo" at demo.example lost every picture there:
    the rest of the address is what is looked at."""
    from ..core.log import redact_url
    from ..core.site_out import source_hosts
    try:
        parts = urlsplit(url)
        if parts.username or parts.password:
            return True
        if redact_url(url) == url:
            return False
        if (parts.hostname or "").rstrip(".") not in source_hosts():
            return True
        rest = urlunsplit((parts.scheme, "-", parts.path, parts.query, parts.fragment))
        return redact_url(rest) != rest
    except ValueError:
        return True


def _origin(url: str) -> tuple[str, str, int] | None:
    """(scheme, host, port) of *url*, the port its scheme's when it names
    none; None for one that does not read."""
    try:
        parts = urlsplit(url)
        scheme = parts.scheme.lower()
        port = parts.port or {"http": 80, "https": 443}.get(scheme, 0)
        return scheme, (parts.hostname or "").lower(), port
    except ValueError:
        return None


def source_internet(pl: dict) -> tuple[bool, bool]:
    """(whether source *pl*'s pictures are judged as the internet's,
    whether its own list may name the home network) - the rule the
    window's picture loader has for it, word for word (providers/client
    ``_nerd_lists``: a playlist on this computer - an M3U whose server is
    no web address - is no internet source; any other is where its server
    and its backup addresses are, core/net_bridge's
    ``_source_on_internet``)."""
    from ..core import net_bridge, stream_address
    kind = str(pl.get("kind") or "xtream")
    server = str(pl.get("server") or "")
    src = dict(pl.get("options") or {}, _kind=kind, _server=server)
    home_ok = stream_address.home_allowed(src)
    remote = kind != "m3u" or server.strip().lower().startswith(("http://", "https://"))
    return remote and net_bridge._source_on_internet(kind, server, src), home_ok


#: How a picture the server made begins, by its format.
MAGIC = {"PNG": b"\x89PNG", "JPEG": b"\xff\xd8\xff"}


def raster_kind(data: bytes) -> str:
    """The raster format *data* begins as - "png", "jpeg", "gif", "webp",
    "bmp" - or "" for anything else (an SVG among them)."""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:2] == b"BM" and len(data) >= 26:
        return "bmp"
    return ""


def to_png(data: bytes) -> bytes | None:
    """*data* - a logo from outside - as the PNG the server serves, at most
    LOGO_SIDE a side; None when it is no raster picture this process may
    decode (an SVG, a picture larger than PIXELS_MAX by its header, one
    that does not decode, or no QtGui)."""
    return to_picture(data, LOGO_SIDE, "PNG")


def to_picture(data: bytes, side: int, fmt: str) -> bytes | None:
    """*data* - a picture from outside - as *fmt* ("PNG", or "JPEG" for a
    poster: a photograph) at most *side* pixels a side; None as to_png
    says."""
    kind = raster_kind(data)
    if not kind:
        return None
    from ..core import picture_files
    size = picture_files.picture_size(data)
    if size is None or size[0] <= 0 or size[1] <= 0 or size[0] * size[1] > PIXELS_MAX:
        return None
    try:
        from PyQt6.QtCore import QBuffer, QByteArray, QIODevice, Qt
        from PyQt6.QtGui import QImage
    except ImportError:
        return None
    img = QImage.fromData(QByteArray(data), kind.upper())
    if img.isNull():
        return None
    if max(img.width(), img.height()) > side:
        img = img.scaled(side, side, Qt.AspectRatioMode.KeepAspectRatio,
                         Qt.TransformationMode.SmoothTransformation)
    if fmt == "JPEG" and img.hasAlphaChannel():
        img = img.convertToFormat(QImage.Format.Format_RGB32)
    buf = QBuffer()
    if not buf.open(QIODevice.OpenModeFlag.WriteOnly) \
            or not img.save(buf, fmt, 85 if fmt == "JPEG" else -1):
        return None
    out = bytes(buf.data().data())
    buf.close()
    return out if out.startswith(MAGIC[fmt]) else None


def _cut(r: Any) -> None:
    """(the deadline's thread) Whatever *r*'s connection waits for ends now."""
    import socket
    for path in (("raw", "_connection", "sock"), ("raw", "_fp", "fp", "raw", "_sock")):
        obj: Any = r
        try:
            for name in path:
                obj = getattr(obj, name)
            socket.socket.shutdown(obj, socket.SHUT_RDWR)
            return
        except (AttributeError, OSError, TypeError):
            continue
    try:
        r.close()
    except Exception:  # noqa: BLE001
        pass


def refusal(url: str, internet: bool, home_ok: bool = False) -> str:
    """Why *url* is not fetched for a logo: not a web address, a login in
    it, a link-local host - and for a source on the internet this computer
    or (unless its own list may: *home_ok*) a device of the home network (a
    box at home names its own, this computer's Tvheadend too). "" when it
    may be."""
    from ..core import stream_address
    try:
        parts = urlsplit(url)
    except ValueError:
        return "an address that does not read"
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return "not a web address"
    if holds_login(url):
        return "a login in it"
    why = stream_address.picture_refusal(url, home=internet and not home_ok)
    return "" if why == stream_address.THIS_COMPUTER and not internet else why


def fetch(pl: dict, url: str, clock: Any = time.monotonic,
          most: int = LOGO_MAX, tell: bool = False) -> bytes | None:
    """Source *pl*'s logo at *url*, as section 8.4 and this module's word
    say: its bytes, or None when it may not or could not be had. *most*:
    the bytes it may be (a poster's are more). *tell*: ``Passing`` raised
    instead of None where asking again may help."""
    def passed() -> bytes | None:
        if tell:
            raise Passing()
        return None

    from ..core import dest_guard, nerd, net_route
    from ..core.net_adapter import getter
    server = str(pl.get("server") or "")
    internet, home_ok = source_internet(pl)
    src = dict(pl.get("options") or {}, _kind=pl.get("kind") or "xtream", _server=server)
    n = nerd.current()
    get = getter(net_route.route_for(src, n))
    own = _origin(server) if "://" in server else None
    deadline = clock() + LOGO_DEADLINE_S
    for _hop in range(LOGO_HOPS + 1):
        why = refusal(url, internet, home_ok)
        if why:
            log.debug("server: a logo not fetched (%s)", why)
            return None
        if internet and not home_ok:
            dest_guard.note_outside(url)
        left = deadline - clock()
        if left <= 0:
            return passed()
        headers = {"User-Agent": USER_AGENT, "Accept": "image/*"}
        proxies = None
        if n.on and own is not None and own[1] and _origin(url) == own:
            # The source's own headers on its own server alone - its
            # scheme, host and port - never to a host a list names.
            headers.update(n.headers(src))
            headers["User-Agent"] = n.user_agent(src)
        if n.on:
            px = n.proxy(src, url)
            proxies = {"http": px, "https": px} if px else None
        try:
            r = get(url, headers=headers, stream=True, allow_redirects=False,
                    timeout=(min(3.05, left), left), proxies=proxies)
        except Exception as e:  # noqa: BLE001 - a logo, never more
            log.debug("server: a logo not fetched (%s)", type(e).__name__)
            # Refused here, before a byte was sent: it stays so.
            return None if type(e).__name__ in _REFUSED_HERE else passed()
        timer = threading.Timer(max(0.1, deadline - clock()), _cut, args=(r,))
        timer.daemon = True
        timer.start()
        try:
            if r.status_code in _REDIRECTS:
                target = urljoin(url, str(r.headers.get("Location") or ""))
                why = dest_guard.redirect_refusal(url, target)
                if why:
                    log.debug("server: a logo's redirect not followed (%s)", why)
                    return None
                url = target
                continue
            if r.status_code != 200:
                return passed() if r.status_code in (408, 429) or r.status_code >= 500 else None
            ctype = str(r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if not ctype.startswith("image/"):
                return None
            parts: list[bytes] = []
            size = 0
            for chunk in r.iter_content(16 * 1024):
                size += len(chunk)
                if size > most:
                    return None
                if clock() > deadline:
                    return passed()
                parts.append(chunk)
            return b"".join(parts) if clock() <= deadline else passed()
        except Passing:
            raise
        except Exception as e:  # noqa: BLE001 - a logo, never more
            log.debug("server: a logo not read (%s)", type(e).__name__)
            return passed()
        finally:
            timer.cancel()
            try:
                r.close()
            except Exception:  # noqa: BLE001
                pass
    return None


class Logos:
    """The lineup's logos as the API names (``address``) and serves them
    (``png``)."""

    #: The cache's folder in the app's cache, a picture's name's end, how a
    #: picture kept begins, its bytes at most (services/server_vod.Posters
    #: keeps posters the same way, as JPEG).
    SUBFOLDER = "server-logos"
    SUFFIX = ".png"
    FORMAT = "PNG"
    MOST = LOGO_MAX
    LABEL = b"dopeIPTV server logo ids v1"

    @staticmethod
    def fetch(pl: dict, url: str) -> bytes | None:
        """Source *pl*'s picture at *url* (``fetch``)."""
        return fetch(pl, url, tell=True)

    @staticmethod
    def convert(raw: bytes) -> bytes | None:
        """A picture fetched as the cache keeps it."""
        return to_png(raw)

    def __init__(self, api: Any, secret: bytes, folder: str | None = None) -> None:
        self.api = api
        self._key = hashlib.sha256(self.LABEL + secret).digest()
        self._folder = folder
        self._lock = threading.Lock()
        self._built_for: Any = None
        #: Each channel's id as last worked out, or None for a logo that
        #: holds a login, by its source, stream and logo: a new lineup of
        #: the same channels costs next to nothing.
        self._ids: dict[tuple[str, str, str], str | None] = {}
        self._ids_for: Any = None
        self._by_id: dict[str, Any] = {}
        self._by_channel: dict[tuple[str, str], str] = {}
        self._missed: dict[str, float] = {}
        #: One that failed for a reason that may pass: (how often in a row, when).
        self._passing: dict[str, tuple[int, float]] = {}
        self._waiting = threading.BoundedSemaphore(WAITING_MAX)
        self._jobs: dict[str, _Fetch] = {}
        self._line: list[tuple[str, Any, str, str]] = []
        self._workers = 0
        #: A host's slow failures in a row, and until when it is not asked.
        self._hosts: dict[str, tuple[int, float]] = {}
        self._prune_keep: tuple[set[str], float] | None = None
        self._pruning = False

    def id_of(self, ch: Any) -> str:
        text = f"{ch.source}\x1f{ch.stream}\x1f{ch.logo}"
        return hmac.new(self._key, text.encode("utf-8", "surrogateescape"),
                        hashlib.sha256).hexdigest()[:20]

    def _map(self) -> tuple[dict[str, Any], dict[tuple[str, str], str]]:
        """The ids of the lineup as the server holds it now - made once for
        each lineup it builds. The cache is pruned to it: of a day when
        every source served is in it, else of a week (one left out of that
        build - its list not read - keeps its logos that long)."""
        home = self.api.home
        held = getattr(home, "lineup_held", None)
        for _try in range(3):
            lineup = home.lineup()
            with self._lock:
                if self._built_for is lineup:
                    return self._by_id, self._by_channel
            whole = self._whole_lineup(lineup)
            with self._lock:
                if self._built_for is lineup:
                    return self._by_id, self._by_channel
                # Many wait here while one map is made. A lineup that is no
                # longer the server's is never made one for: two askers
                # with a list each took turns throwing the other's away.
                if callable(held) and (now := held()) is not None and now is not lineup:
                    if self._built_for is now:
                        return self._by_id, self._by_channel
                    continue
                return self._build(lineup, whole)
        with self._lock:
            return self._by_id, self._by_channel

    def _build(self, lineup: Any, whole: bool) -> tuple[dict[str, Any], dict[tuple[str, str], str]]:
        """(under the lock) The map of *lineup*."""
        from ..core import log as masks
        from ..core.site_out import source_hosts
        # What counts as a login may have changed.
        stamp = (masks.secrets_stamp(), source_hosts())
        known = self._ids if self._ids_for == stamp else {}
        ids: dict[tuple[str, str, str], str | None] = {}
        by_id: dict[str, Any] = {}
        by_ch: dict[tuple[str, str], str] = {}
        for ch in lineup:
            if not ch.logo:
                continue
            key = (str(ch.source), str(ch.stream), str(ch.logo))
            if key in known:
                lid = known[key]
            else:
                # One that holds a login is never fetched: no logo.
                lid = None if holds_login(key[2]) else self.id_of(ch)
            ids[key] = lid
            if lid is not None:
                by_id[lid] = ch
                by_ch[(ch.source, ch.stream)] = lid
        self._ids, self._ids_for = ids, stamp
        self._by_id, self._by_channel, self._built_for = by_id, by_ch, lineup
        # The cache kept to this lineup, on one thread of its own:
        # a build while it runs hands it the newer lineup's ids.
        self._prune_keep = (set(by_id), PRUNE_AGE_S if whole else PRUNE_PARTIAL_S)
        if not self._pruning:
            self._pruning = True
            threading.Thread(target=self._prune_loop, name="server-logos-prune",
                             daemon=True).start()
        return by_id, by_ch

    def _whole_lineup(self, lineup: Any) -> bool:
        """Whether every source served has a channel in *lineup* - not known
        (the served sources not read) is not whole."""
        served = getattr(self.api.home, "served", None)
        if not callable(served):
            return True
        try:
            want = {str(p.get("id")) for p in served() or [] if isinstance(p, dict)}
            have = {str(ch.source) for ch in lineup}
        except Exception as e:  # noqa: BLE001 - not known: not whole
            log.debug("server: the served sources not read for the logos (%s)",
                      type(e).__name__)
            return False
        missing = want - have
        if missing:
            log.debug("server: %d served source(s) not in the lineup - logos of no channel "
                      "kept a week", len(missing))
        return not missing

    def _prune_loop(self) -> None:
        while True:
            with self._lock:
                asked, self._prune_keep = self._prune_keep, None
                if asked is None:
                    self._pruning = False
                    return
            self.prune(*asked)

    def prune(self, keep: set[str], age_s: float = PRUNE_AGE_S) -> int:
        """The cache's logos of no channel in *keep* (the lineup now) older
        than *age_s* - and what a write cut short left behind - removed:
        at most PRUNE_MAX entries looked at. How many went. Never raises."""
        gone = 0
        try:
            folder = self._dir()
            now = time.time()
            with os.scandir(folder) as it:
                for n, entry in enumerate(it):
                    if n >= PRUNE_MAX:
                        break
                    name = entry.name
                    if name.endswith(".part"):
                        if not _CACHED.fullmatch(name.split(".", 1)[0] + ".png"):
                            continue
                    elif not _CACHED.fullmatch(name) or name[:-4] in keep:
                        continue
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    try:
                        age = now - entry.stat(follow_symlinks=False).st_mtime
                        if age < (PART_AGE_S if name.endswith(".part") else age_s):
                            continue
                        os.unlink(entry.path)
                        gone += 1
                    except OSError:
                        pass
        except Exception as e:  # noqa: BLE001 - housekeeping, never a failure
            log.debug("server: the logos' cache not pruned (%s)", type(e).__name__)
            return gone
        if gone:
            log.debug("server: %d logo(s) of no channel now let go", gone)
        return gone

    def address(self, ch: Any) -> str | None:
        """*ch*'s ``logo``: its address on this API, or None."""
        lid = self._map()[1].get((ch.source, ch.stream))
        return f"/api/v1/logos/{lid}" if lid else None

    def channel(self, lid: str) -> Any:
        return self._map()[0].get(lid) if _LOGO_ID.fullmatch(lid or "") else None

    def _dir(self) -> str:
        if self._folder:
            return self._folder
        # The app's cache as core/app_folders says - in a demo server its
        # folder's, never this computer's own.
        from ..core import app_folders
        base = app_folders.cache()
        if not base:
            raise OSError("no cache folder")
        return os.path.join(base, self.SUBFOLDER)

    def png(self, ch: Any, lid: str) -> bytes | None:
        """*ch*'s logo as PNG from the server's cache - fetched first when it
        is not there or is old -, or None. LogoBusy when it is not here
        within LOGO_WAIT_S; nothing else raises."""
        try:
            folder = self._dir()
            path = os.path.join(folder, lid + self.SUFFIX)
            data = self._cached(path)
            if data is not None:
                return data
            job = self._job(ch, lid, folder, path)
            if job is None:
                return None
            if not self._waiting.acquire(blocking=False):
                raise LogoBusy()
            try:
                if not job.done.wait(LOGO_WAIT_S) or job.busy:
                    raise LogoBusy()
            finally:
                self._waiting.release()
            return job.data
        except LogoBusy:
            raise
        except Exception as e:  # noqa: BLE001 - a logo, never a 500
            log.debug("server: a logo not served (%s)", type(e).__name__)
            return None

    def _job(self, ch: Any, lid: str, folder: str, path: str) -> _Fetch | None:
        """Logo *lid*'s fetch, begun unless it is under way; None for one
        that could not be had a moment ago, LogoBusy for one of a host that
        does not answer."""
        host = (_origin(str(ch.logo or "")) or ("", "", 0))[1]
        start = False
        with self._lock:
            if self._missed_now(lid):
                return None
            job = self._jobs.get(lid)
            if job is not None:
                return job
            again = self._passing.get(lid)
            if again is not None and time.monotonic() - again[1] < PASSING_REST_S:
                raise LogoBusy()
            fails, until = self._hosts.get(host, (0, 0.0))
            if fails >= HOST_FAILS and time.monotonic() < until:
                raise LogoBusy()
            job = self._jobs[lid] = _Fetch()
            self._line.append((lid, ch, folder, path))
            if len(self._line) > LINE_MAX:
                old = self._jobs.pop(self._line.pop(0)[0], None)
                if old is not None:
                    old.busy = True
                    old.done.set()
            if self._workers < FETCHING_MAX:
                self._workers += 1
                start = True
        if start:
            try:
                threading.Thread(target=self._work, name="server-logo", daemon=True).start()
            except RuntimeError:
                with self._lock:
                    self._workers -= 1
                raise
        return job

    def _work(self) -> None:
        """Fetches the logos in line, the newest first, until none is left."""
        while True:
            with self._lock:
                if not self._line:
                    self._workers -= 1
                    return
                lid, ch, folder, path = self._line.pop()
            data, began, busy = None, time.monotonic(), False
            try:
                data = self._cached(path) or self._made(ch, lid, folder, path)
            except LogoBusy:
                busy = True
            except Exception as e:  # noqa: BLE001 - the next one all the same
                log.debug("server: a logo not kept (%s)", type(e).__name__)
            now = time.monotonic()
            host = (_origin(str(ch.logo or "")) or ("", "", 0))[1]
            with self._lock:
                job = self._jobs.pop(lid, None)
                if data is not None:
                    self._hosts.pop(host, None)
                elif now - began >= HOST_SLOW_S:
                    if len(self._hosts) > 1024:
                        self._hosts.clear()
                    self._hosts[host] = (self._hosts.get(host, (0, 0.0))[0] + 1,
                                         now + HOST_REST_S)
            if job is not None:
                job.data, job.busy = data, busy
                job.done.set()

    def _cached(self, path: str) -> bytes | None:
        """The cached copy at *path* while it is fresh, else None."""
        try:
            st = os.stat(path, follow_symlinks=False)
            if time.time() - st.st_mtime < FRESH_S and 0 < st.st_size <= self.MOST:
                with open(path, "rb") as f:
                    data = f.read(self.MOST + 1)
                if data.startswith(MAGIC[self.FORMAT]) and len(data) <= self.MOST:
                    return data
        except OSError:
            pass
        return None

    def _missed_now(self, lid: str) -> bool:
        """(under the lock) A logo that could not be had a moment ago."""
        missed = self._missed.get(lid)
        return missed is not None and time.monotonic() - missed < MISS_S

    def _made(self, ch: Any, lid: str, folder: str, path: str) -> bytes | None:
        pl = self.api.home.source(ch.source)
        try:
            raw = self.fetch(pl, ch.logo) if pl is not None else None
        except Passing:
            raw = None
            with self._lock:
                times = self._passing.pop(lid, (0, 0.0))[0] + 1
                if times < PASSING_TRIES:
                    if len(self._passing) > 4096:
                        self._passing.clear()
                    self._passing[lid] = (times, time.monotonic())
                    raise LogoBusy() from None
        else:
            with self._lock:
                self._passing.pop(lid, None)
        out = self.convert(raw) if raw else None
        if out is None:
            with self._lock:
                self._missed[lid] = time.monotonic()
                if len(self._missed) > 4096:
                    self._missed.clear()
            return None
        os.makedirs(folder, mode=0o700, exist_ok=True)
        tmp = f"{path}.{threading.get_ident()}.part"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0),
                     0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(out)
        os.replace(tmp, path)
        return out


def logos_of(api: Any) -> Logos:
    """The API's logos, their key drawn from its TLS key once."""
    have = getattr(api, "_logos", None)
    if isinstance(have, Logos):
        return have
    from ..core import server_identity
    ident = api.identity
    secret = server_identity.read_private(ident.key_path) if ident is not None else None
    if not secret:
        raise _api_error(503, "starting", "the server is starting")
    made = Logos(api, secret, getattr(api, "logo_folder", None))
    api._logos = made
    return made


def _whole(raw: str | None, field: str, lo: int, hi: int) -> int | None:
    from ..core import num
    if raw is None:
        return None
    n = num.digits(raw, 12)
    if n is None or not lo <= n <= hi:
        what = f"from {lo} to {hi}" if field == "limit" else "a time in seconds"
        raise _api_error(422, "invalid", f"{field} is {what}", field=field)
    return n


def _source_of(api: Any, q: dict[str, str]) -> str:
    source = q.get("source")
    if not source:
        raise _api_error(422, "invalid", "source is needed", field="source")
    if api.home.source(source) is None:
        raise _api_error(404, "not_found", "no such source")
    return source


def _with_desc(q: dict[str, str]) -> bool:
    raw = q.get("desc")
    if raw not in (None, "0", "1"):
        raise _api_error(422, "invalid", "desc is 0 or 1", field="desc")
    return raw != "0"


def guide(api: Any, dev: Any, q: dict[str, str], now: float | None = None) -> dict[str, Any]:
    """``GET /api/v1/guide``'s answer for *dev*: ``desc=0`` leaves the
    descriptions out."""
    from .server_api import device_lineup, paged
    from .server_xtream import PENDING, Programmes
    source = _source_of(api, q)
    now = time.time() if now is None else now
    frm = _whole(q.get("from"), "from", 0, 10 ** 11)
    to = _whole(q.get("to"), "to", 0, 10 ** 11)
    frm = int(now) if frm is None else frm
    to = frm + 6 * 3600 if to is None else to
    if to <= frm or to - frm > GUIDE_SPAN_S:
        raise _api_error(422, "invalid", f"to is after from, at most {GUIDE_SPAN_S // 3600} "
                         "hours", field="to")
    limit = _whole(q.get("limit"), "limit", 1, GUIDE_CHANNELS)
    desc = _with_desc(q)
    chans = [c for c in device_lineup(api.home, api.store, dev) if c.source == source]
    wanted = q.get("streams")
    if wanted is not None:
        if not _STREAMS.fullmatch(wanted):
            raise _api_error(422, "invalid", f"streams is at most {GUIDE_CHANNELS} channels' "
                             "ids, with commas", field="streams")
        keep = set(wanted.split(","))
        chans = [c for c in chans if c.stream in keep]
    progs = Programmes.shared(api.home, getattr(api.home, "_guide_path", None))
    page = paged(chans, [f"{c.source}\t{c.stream}" for c in chans],
                 {**q, "limit": str(limit or GUIDE_CHANNELS)})
    items = []
    pending = False
    for c in page["items"]:
        state, rows = progs.read(source, c, frm, GUIDE_PROGRAMMES, until=to)
        pending = pending or state == PENDING
        items.append({"source": c.source, "stream": c.stream, "pending": state == PENDING,
                      "programmes": [{"start": a, "stop": b, "title": t, "desc": d} if desc
                                     else {"start": a, "stop": b, "title": t}
                                     for a, b, t, d in rows]})
    return {"items": items, "next": page["next"], "total": page["total"], "pending": pending}


def guide_now(api: Any, dev: Any, q: dict[str, str], now: float | None = None) -> dict[str, Any]:
    """``GET /api/v1/guide/now``'s answer for *dev*: each channel's programme
    on now and the next (``title``, ``start``, ``stop``; null for none), a
    page of up to server_api.PAGE_MAX channels at a time, in the lineup's
    order."""
    from .server_api import device_lineup, paged
    from .server_xtream import PENDING, Programmes
    source = _source_of(api, q)
    now = time.time() if now is None else now
    chans = [c for c in device_lineup(api.home, api.store, dev) if c.source == source]
    progs = Programmes.shared(api.home, getattr(api.home, "_guide_path", None))
    page = paged(chans, [f"{c.source}\t{c.stream}" for c in chans], q)
    items = []
    pending = False
    for c in page["items"]:
        state, rows = progs.read(source, c, now, 2)
        pending = pending or state == PENDING
        shown = [{"title": t, "start": a, "stop": b} for a, b, t, _d in rows]
        playing = bool(rows) and rows[0][0] <= now
        after = shown[1:2] if playing else shown[:1]
        items.append({"source": c.source, "stream": c.stream, "pending": state == PENDING,
                      "now": shown[0] if playing else None, "next": after[0] if after else None})
    return {"items": items, "next": page["next"], "total": page["total"], "pending": pending}


#: How long a device is asked to wait before it asks for a guide the server
#: is still writing down.
PENDING_RETRY_S = 5


class GuideTags:
    """The ETag a ``/guide`` answer had, by its question and the device, with
    what it was made of - the lineup the server held, the guide's copy on
    disk and the texts read from it: asked again with that tag while none of
    them changed, a 304 without the body made. Never for a kids device (its
    profile's choices change its lineup), a guide still being written, or a
    question whose time is not its own (no ``from`` and ``to``)."""

    MOST = 512

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tags: dict[tuple, tuple[tuple, str]] = {}

    @staticmethod
    def key(dev: Any, q: dict[str, str]) -> tuple | None:
        if dev.kids or q.get("from") is None or q.get("to") is None:
            return None
        return (dev.id,) + tuple(q.get(k) for k in ("source", "streams", "from", "to", "limit",
                                                     "cursor", "desc"))

    @staticmethod
    def made_of(api: Any, source: str | None) -> tuple:
        from .server_xtream import Programmes
        progs = Programmes.shared(api.home, getattr(api.home, "_guide_path", None))
        return (api.home.lineup(), progs.stamp(str(source)), progs.held(str(source)))

    def tag(self, key: tuple, made: tuple) -> str | None:
        with self._lock:
            got = self._tags.get(key)
        if got is None:
            return None
        was = got[0]
        same = was[0] is made[0] and was[1] == made[1] and was[2] is made[2] \
            and made[2] is not None
        return got[1] if same else None

    def keep(self, key: tuple, made: tuple, tag: str) -> None:
        with self._lock:
            if len(self._tags) >= self.MOST:
                self._tags.clear()
            self._tags[key] = (made, tag)


def guide_tags(api: Any) -> GuideTags:
    have = getattr(api, "_guide_tags", None)
    if not isinstance(have, GuideTags):
        have = api._guide_tags = GuideTags()
    return have


def answer(h: Any, route: str, method: str, dev: Any, q: dict[str, str]) -> bool:
    """The routes of logos and the guide for handler *h*."""
    if route == "guide":
        h._only(method, "GET")
        h._need(dev, "watch")
        tags = guide_tags(h.api)
        key = tags.key(dev, q)
        made = tags.made_of(h.api, q.get("source")) if key is not None else None
        if key is not None and made is not None:
            from .server_api import tag_asked
            known = tags.tag(key, made)
            if known is not None and tag_asked(h.headers, known):
                h._send_unchanged(known)
                return True
        got = guide(h.api, dev, q)
        wait = {"Retry-After": str(PENDING_RETRY_S)} if got["pending"] else None
        tag = h._send(200, got, wait, compress=True)
        if key is not None and made is not None and tag and not got["pending"]:
            tags.keep(key, made, tag)
        return True
    if route == "guide/now":
        h._only(method, "GET")
        h._need(dev, "watch")
        got = guide_now(h.api, dev, q)
        wait = {"Retry-After": str(PENDING_RETRY_S)} if got["pending"] else None
        h._send(200, got, wait, compress=True)
        return True
    if not route.startswith("logos/"):
        return False
    h._only(method, "GET", "HEAD")
    h._need(dev, "watch")
    lid = route[len("logos/"):]
    logos = logos_of(h.api)
    ch = logos.channel(lid)
    if ch is not None and dev.kids:
        from .server_api import device_lineup
        if not any(c.source == ch.source and c.stream == ch.stream
                   for c in device_lineup(h.api.home, h.api.store, dev)):
            ch = None
    try:
        data = logos.png(ch, lid) if ch is not None else None
    except LogoBusy:
        raise _api_error(503, "busy", "logos are being fetched - ask again in a moment",
                         headers={"Retry-After": "10"}) from None
    if data is None:
        raise _api_error(404, "not_found", "no logo")
    serve_png(h, data, method)
    return True


def serve_png(h: Any, data: bytes, method: str, ctype: str = "image/png") -> None:
    """A logo kept a day, with its picture's strong ETag (the JSON answers'
    rule, of the PNG's bytes): asked again with that tag, ``304`` and no
    body. *ctype*: its type (a poster is a JPEG)."""
    from .server_api import SAFE_HEADERS, etag_of, tag_asked
    h._idle_limit(30.0)
    tag = etag_of(data)
    same = tag_asked(h.headers, tag)
    h.send_response(304 if same else 200)
    if not same:
        h.send_header("Content-Type", ctype)
        h.send_header("Content-Length", str(len(data)))
    for k, v in {**SAFE_HEADERS, "Cache-Control": "private, max-age=86400", "ETag": tag,
                 "X-dopeIPTV-Server": h.api.home.mark}.items():
        h.send_header(k, v)
    if h.close_connection:
        h.send_header("Connection", "close")
    h.end_headers()
    if method != "HEAD" and not same:
        h.wfile.write(data)
