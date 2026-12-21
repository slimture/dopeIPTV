"""Server mode's films and episodes, for the .strm files a media server
reads (core/strm_export.py writes them): Jellyfin, Emby or Kodi plays a
title through dopeIPTV, never from the provider's address with its login.

Two addresses, opened by the .strm files' own key alone - never the
playlist's token (core/strm_served.py; services/home_server.py compares it
first, and that key opens nothing else):

- ``/vod/<source>/m/<film id>.<ext>``
- ``/vod/<source>/e/<series id>/<episode id>.<ext>``

A title is served only when the export the key belongs to wrote it
(core/strm_served.Served: the films and episodes in that export's
manifests, by source, film id, series and episode id - a guessed id of
another title is 404 before anything is asked of the provider, and a
title a later export no longer holds stops being served); only from a
source server mode serves - never a Stalker / Ministra portal, whose
catalogue is read a page at a time (``paged``: 404 before any request) -,
and only one its lists show - never one of a hidden or locked category, hidden by hand, or for adults unless server
mode's "channels for adults" lets them out (services/share.kept_out's
rule, the host's ``catalogue_filters``); an episode only while its series
is shown so - nothing more asked of the provider for it. Each read is a
connection of its own to the account, counted with the restream's channels
(core/restream.Restreamer.hold): refused when the account's connections are
taken, let go when the app's own viewing needs it. The provider's answer is
handed on as it comes - asked for unpacked, a byte range asked passed on,
its size and type said (no size for one that came packed all the same: it
is unpacked as it is read) - with server mode's own headers (nosniff, no
referrer, no frame), and one that is no video (a page, a message) is
refused. A source's list is read once for the titles asked at the same
time (``Catalogue._rows``). Nothing of
the provider's address reaches the device; while offline mode is on a
title on the internet is not opened at all.
"""
from __future__ import annotations

import re
import threading
import time
from typing import Any, Callable
from urllib.parse import unquote, urlsplit

from ..core.log import log
from ..core.num import digits
from ..core.restream import Busy, write_media

#: A title's id and extension in an address: what a provider's ids are.
_ID = re.compile(r"[0-9A-Za-z_-]{1,40}")
_EXT = re.compile(r"[A-Za-z0-9]{1,5}")
#: One byte range, as a media server asks one.
_RANGE = re.compile(r"bytes=([0-9]{1,15})-([0-9]{0,15})")
_CONTENT_RANGE = re.compile(r"bytes [0-9]{1,15}-[0-9]{1,15}/(?:[0-9]{1,15}|\*)")
#: The types handed on; anything else (a page, a message) is no title.
_TYPES = ("video/", "audio/", "application/octet-stream", "application/x-matroska",
          "application/mp4", "binary/octet-stream")
_BY_EXT = {"mp4": "video/mp4", "m4v": "video/mp4", "mkv": "video/x-matroska",
           "avi": "video/x-msvideo", "ts": "video/mp2t", "mov": "video/quicktime",
           "webm": "video/webm", "mpg": "video/mpeg", "mpeg": "video/mpeg",
           "wmv": "video/x-ms-wmv", "flv": "video/x-flv"}
#: How long a source's films and series lists are kept.
LIST_TTL = 600.0
#: Bytes handed on at a time.
CHUNK = 256 * 1024


def paged(pl: Any) -> bool:
    """Whether source *pl* lists its films and series a page at a time (a
    Stalker / Ministra portal: its client's ``paged_lists``) - never
    exported as .strm files nor served here: reading its catalogue is
    hundreds of requests."""
    return isinstance(pl, dict) and str(pl.get("kind") or "").strip().lower() == "stalker"


def parse(path: str) -> tuple[str, str, str, str, str] | None:
    """(source id, "m" or "e", series id or "", title id, extension) of a
    /vod/ address, or None for one that is not one."""
    bits = path.split("/")
    if len(bits) not in (5, 6) or bits[0] != "" or bits[1] != "vod":
        return None
    pid = unquote(bits[2])
    if not pid or len(pid) > 128 or any(c in pid for c in "/\\\x00"):
        return None
    name, dot, ext = bits[-1].rpartition(".")
    if not dot or not _ID.fullmatch(name) or not _EXT.fullmatch(ext):
        return None
    if bits[3] == "m" and len(bits) == 5:
        return pid, "m", "", name, ext.lower()
    if bits[3] == "e" and len(bits) == 6 and _ID.fullmatch(bits[4]):
        return pid, "e", bits[4], name, ext.lower()
    return None


def content_type(upstream: str | None, ext: str) -> str | None:
    """The type a title is handed on as: the provider's when it is a
    video's, else its extension's - None when the provider says it sent
    something else (a page)."""
    said = (upstream or "").split(";", 1)[0].strip().lower()
    if not said or said in ("application/octet-stream", "binary/octet-stream"):
        return _BY_EXT.get(ext, "application/octet-stream")
    if any(said.startswith(t) for t in _TYPES) and re.fullmatch(r"[a-z0-9.+/-]{3,80}", said):
        return said
    return None


def asked_range(value: str | None) -> str | None:
    """A device's byte range, passed on only as one range of plain numbers."""
    m = _RANGE.fullmatch((value or "").strip())
    if not m:
        return None
    if m.group(2) and int(m.group(2)) < int(m.group(1)):
        return None
    return f"bytes={m.group(1)}-{m.group(2)}"


def _row_id(row: dict, key: str) -> str:
    v = row.get(key)
    return "" if v is None else str(v)


class Catalogue:
    """What server mode may hand out of a source's films and series, read
    from its client (kept LIST_TTL), checked as its lists show them."""

    def __init__(self, client_of: Callable[[str], Any],
                 filters: Callable[[str, str], tuple[set[str], set[str]] | None],
                 adult: Callable[[], bool], clock: Callable[[], float] = time.monotonic) -> None:
        self._client_of = client_of
        self._filters = filters
        self._adult = adult
        self._clock = clock
        self._lock = threading.Lock()
        self._lists: dict[tuple[str, str], tuple[float, dict[str, dict], dict[str, str]]] = {}
        self._reading: dict[tuple[str, str], threading.Lock] = {}

    def _held(self, key: tuple[str, str]) -> tuple[dict[str, dict], dict[str, str]] | None:
        with self._lock:
            held = self._lists.get(key)
            if held is not None and self._clock() - held[0] < LIST_TTL:
                return held[1], held[2]
        return None

    def _rows(self, pid: str, mode: str) -> tuple[dict[str, dict], dict[str, str]]:
        key = (pid, mode)
        got = self._held(key)
        if got is not None:
            return got
        # One read of a list at a time: a media server scanning its library
        # asks for many titles at once, and each would have fetched the
        # source's whole list. The others wait and take what it read.
        with self._lock:
            reading = self._reading.setdefault(key, threading.Lock())
        with reading:
            got = self._held(key)
            if got is not None:
                return got
            return self._read(pid, mode)

    def _read(self, pid: str, mode: str) -> tuple[dict[str, dict], dict[str, str]]:
        key = (pid, mode)
        client = self._client_of(pid)
        if client is None or getattr(client, "paged_lists", False):
            return {}, {}               # a portal's catalogue is never paged through
        if mode == "vod":
            rows, cats = client.vod_streams(None) or [], client.vod_categories() or []
            idk = "stream_id"
        else:
            rows, cats = client.series_list(None) or [], client.series_categories() or []
            idk = "series_id"
        names = {_row_id(c, "category_id"): str(c.get("category_name") or "")
                 for c in cats if isinstance(c, dict)}
        by_id = {_row_id(r, idk): r for r in rows if isinstance(r, dict) and _row_id(r, idk)}
        with self._lock:
            self._lists[key] = (self._clock(), by_id, names)
        return by_id, names

    def rows(self, pid: str, mode: str) -> tuple[dict[str, dict], dict[str, str]]:
        """Source *pid*'s films ("vod") or series - by id, in its order -
        and its categories' names, as read (kept LIST_TTL; the same objects
        while kept). Not yet checked as its lists show them."""
        return self._rows(pid, mode)

    def filters_of(self, pid: str, mode: str) -> tuple[set[str], set[str]] | None:
        """What *pid*'s *mode* lists leave out (the host's), or None."""
        return self._filters(pid, mode)

    def adult(self) -> bool:
        """Server mode's "channels for adults"."""
        return bool(self._adult())

    def _allowed(self, pid: str, mode: str, row: dict, names: dict[str, str], ident: str) -> bool:
        from .share import kept_out
        got = self._filters(pid, mode)
        if got is None:
            return False                # what its lists show not known: nothing handed out
        excluded, hidden = got
        return not kept_out(dict(row, stream_id=ident), names, excluded, hidden,
                            adult=bool(self._adult()))

    def film(self, pid: str, fid: str) -> dict | None:
        """Film *fid* of source *pid*, as its lists show it, or None."""
        rows, names = self._rows(pid, "vod")
        row = rows.get(fid)
        if row is None or not self._allowed(pid, "vod", row, names, fid):
            return None
        return row

    def series(self, pid: str, sid: str) -> dict | None:
        """Series *sid* of source *pid*, as its lists show it, or None. Its
        episodes are not asked of the provider: which of them may be handed
        out is what an export wrote (core/strm_served.Served)."""
        rows, names = self._rows(pid, "series")
        row = rows.get(sid)
        if row is None or not self._allowed(pid, "series", row, names, sid):
            return None
        return row


def address(base: str, token: str, pid: str, kind: str, ident: str, ext: str,
            series: str = "") -> str:
    """The address a media server's .strm file plays a film (*kind* "m")
    or an episode ("e", of *series*) at: server mode's own, *base* the way
    to it (http://<address>:<port>), under *token* - the files' own key."""
    from urllib.parse import quote
    part = f"e/{quote(series, safe='')}" if kind == "e" else "m"
    return (f"{base}/vod/{quote(pid, safe='')}/{part}/{quote(ident, safe='')}."
            f"{quote(ext, safe='')}?token={quote(token, safe='')}")


def address_of(client: Any, kind: str, ident: str, ext: str) -> str:
    """The provider's address of a film or an episode (never handed out)."""
    if kind == "m":
        return str(client.vod_url(ident, ext) or "")
    return str(client.episode_url(ident, ext) or "")


def serve(handler: Any, server: Any, path: str, method: str, export: str = "") -> None:
    """Answer *path* (a /vod/ address; its key, export *export*'s, its Host
    and that no web page asks, checked) on *handler*: only a title that
    export wrote (``server.strm_wrote``)."""
    from ..core import nerd, offline
    from ..core.dvr_ingest import USER_AGENT, Opening, _hard_close, open_for
    from .home_server import MARK, SAFE_HEADERS

    def own_headers() -> None:
        # As every answer of server mode's: nosniff, no referrer, no frame.
        for k, v in {**SAFE_HEADERS, MARK: server.mark}.items():
            handler.send_header(k, v)
    asked = parse(path)
    pl = server.source(asked[0]) if asked is not None else None
    if asked is None or pl is None or paged(pl):
        # A portal's title is none: nothing of its catalogue is paged.
        handler._text(404, "no such title")
        return
    pid, kind, sid, ident, ext = asked
    title = ("m", ident) if kind == "m" else ("e", sid, ident)
    if not export or not server.strm_wrote(export, pid, title):
        handler._text(404, "no such title")
        return
    cat = server.vod
    try:
        found = cat.film(pid, ident) if kind == "m" else cat.series(pid, sid)
    except Exception as e:
        log.info("server: a title's list not read (%s)", type(e).__name__)
        handler._text(502, "the source's list could not be read")
        return
    if found is None:
        handler._text(404, "no such title")
        return
    name = str(found.get("name") or "")
    if method == "HEAD":
        handler.send_response(200)
        handler.send_header("Content-Type", _BY_EXT.get(ext, "application/octet-stream"))
        handler.send_header("Accept-Ranges", "bytes")
        handler.send_header("Cache-Control", "no-store")
        own_headers()
        handler.end_headers()
        return
    client = server._client_of(pid)
    url = address_of(client, kind, ident, ext) if client is not None else ""
    if urlsplit(url).scheme.lower() not in ("http", "https"):
        handler._text(502, "the source gave no address for this title")
        return
    if offline.stream_refusal(url):
        handler._text(503, "offline mode is on")
        return
    if nerd.blocks_stream(url, pl.get("kind")):
        handler._text(503, "no VPN up (Nerd's VPN guard)")
        return
    resp: list[Any] = [None]
    opening = Opening()

    def close() -> None:
        opening.cut()       # one the provider has not answered yet too
        r = resp[0]
        if r is not None:
            _hard_close(r)
    who = str(handler.client_address[0])
    try:
        held = server.restream.hold(pid, name, who, close)
    except Busy as b:
        log.info("server: a title for %s refused - %s", who, b.detail)
        handler._text(503, b.detail, {"Retry-After": "10"})
        return
    try:
        src = dict(pl.get("options") or {}, _kind=pl.get("kind") or "xtream",
                   _server=str(pl.get("server") or ""))
        # The bytes as they are: a size and a range mean the file's own.
        headers = {"Accept-Encoding": "identity", "User-Agent": USER_AGENT}
        rng = asked_range(handler.headers.get("Range"))
        if rng:
            headers["Range"] = rng
        try:
            with opening:
                r = open_for(src, url, stream=True, timeout=(10, 30), headers=headers)
        except Exception as e:
            log.info("server: a title not opened (%s)", type(e).__name__)
            handler._text(502, "the provider did not answer")
            return
        resp[0] = r
        if held.gone:
            close()
            handler._text(503, "the app's own viewing needs the connection")
            return
        ctype = content_type(r.headers.get("Content-Type"), ext)
        if r.status_code not in (200, 206) or ctype is None:
            log.info("server: the provider answered a title with %s %s", r.status_code,
                     (r.headers.get("Content-Type") or "")[:40])
            handler._text(502, "the provider sent no video")
            return
        # A provider that packs the answer all the same: it is unpacked as
        # it is read, so its size is not the size sent - left out - and a
        # range of the packed bytes is no range of the title's.
        packed = str(r.headers.get("Content-Encoding") or "").strip().lower() not in ("", "identity")
        if packed and r.status_code == 206:
            log.info("server: the provider answered a title's range packed")
            handler._text(502, "the provider sent no video")
            return
        handler.send_response(r.status_code)
        handler.send_header("Content-Type", ctype)
        if not packed:
            handler.send_header("Accept-Ranges", "bytes")
            size = digits(str(r.headers.get("Content-Length") or "").strip())
            if size is not None:
                handler.send_header("Content-Length", str(size))
        span = str(r.headers.get("Content-Range") or "").strip()
        if r.status_code == 206 and _CONTENT_RANGE.fullmatch(span):
            handler.send_header("Content-Range", span)
        handler.send_header("Cache-Control", "no-store")
        own_headers()
        handler.send_header("Connection", "close")
        handler.end_headers()
        try:
            handler.connection.settimeout(30.0)
        except OSError:
            pass
        try:
            for chunk in r.iter_content(CHUNK):
                if held.gone:
                    break
                if chunk:
                    write_media(handler, chunk)
                    held.sent += len(chunk)
        except Exception as e:          # the device or the provider went away
            log.debug("server: a title's read ended (%s)", type(e).__name__)
    except (OSError, TimeoutError):
        pass                            # the device went away
    finally:
        close()
        server.restream.let_go_of(held)
