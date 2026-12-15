"""Server mode's shared folders as a DLNA / UPnP media server, so a TV's or
a console's own media app browses and plays them (Settings > Home server >
Your files, ``K_DLNA``: off by default, asked about first, this computer's
alone - never synced, never in a backup).

What it serves: only the server's shared folders (services/server_library:
its Snapshot - films, series and their episodes, other videos and, while
music is shared, songs), every one of them - a DLNA client has no profile,
so no kids mark is applied -, each file only inside its folder by every
spelling and never through a link (``_inside``, server_rec.serve_file's
O_NOFOLLOW). Never the recordings or anything else of the computer.

Who: DLNA clients carry no token, so only the devices the person lets use
the tuner without its token (home_server.open_to: K_OPEN, K_OPEN_HOSTS).
With nobody let in (OPEN_OFF) it answers nobody. Never a web page
(``cross_site``), never a name not the home's (``host_ok``), never a
request through WireGuard's door (``home_gate.from_away``); paced per
address (``RATE``).

What: UPnP AV's MediaServer:1 - its description (``description``), the
ContentDirectory:1's Browse (BrowseMetadata, BrowseDirectChildren, paged:
``browse``) and ConnectionManager:1's GetProtocolInfo (``CMS_ACTIONS``),
SOAP read through core/safe_xml.py within SOAP_MAX (``read_soap``), the
files over HTTP with one Range. No eventing (SUBSCRIBE: 501). SSDP on UDP
1900, IPv4 (``Dlna._datagram``): an M-SEARCH answered only to a device let
in (``read_search``, within DATAGRAM_MAX); NOTIFY alive and byebye only to
those - the group on this computer's own home interfaces while every home
device is let in, else each address listed, by unicast.

Pictures: a film's, a video's, a series' and an episode's the one the
library found beside it (an episode without one its series'), a song's
its folder's or the one inside it, an album its first song's - never one
looked up online -, each named twice as ``upnp:albumArtURI``, DLNA's
``JPEG_TN`` and ``JPEG_SM`` (``ART_SIDES``: 160 and 480 pixels a side at
most), at ``/dlna/art/<size>/<id>.jpg`` by the library's own id
(``_ART``) behind the same door as the files; made once from the library's
JPEG (server_library.poster_bytes, server_music.cover_bytes - only inside
its folder, never through a link) and kept in memory (``ART_KEPT``,
``ART_BYTES``); a song found to have none no longer named. No Qt but
QtGui's QImage where a picture is made smaller (server_lineup.to_picture).
"""
from __future__ import annotations

import mimetypes
import re
import secrets
import socket
import sys
import threading
import time
import uuid
import zlib
from collections import OrderedDict
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Callable
from xml.sax.saxutils import escape, quoteattr

from .. import __version__
from ..core import hdhr, home_gate, num, safe_xml
from ..core.home_gate import RateLimiter, cross_site
from ..core.log import log
from ..i18n import tr

K_DLNA = "nerd_server_dlna"
#: The device's UDN, made once - this computer's alone.
K_UUID = "nerd_server_dlna_uuid"
KEYS = (K_DLNA, K_UUID)
GROUP, SSDP_PORT = "239.255.255.250", 1900
MAX_AGE = 1800
#: NOTIFY alive again this often, well within MAX_AGE.
ANNOUNCE_S = 600.0
SOAP_MAX = 16 * 1024
DATAGRAM_MAX = 2048
LINES_MAX = 20
ARGS_MAX = 16
ARG_MAX = 1024
#: Objects one Browse answers at most, whatever it asks.
COUNT_MAX = 500
#: Requests per second and at once per address (a TV browsing, its range
#: requests while it plays), and M-SEARCHes.
RATE, BURST = 30.0, 240.0
SEARCH_RATE, SEARCH_BURST = 2.0, 10.0
ANSWER_S = 30.0
DEVICE = "urn:schemas-upnp-org:device:MediaServer:1"
CDS = "urn:schemas-upnp-org:service:ContentDirectory:1"
CMS = "urn:schemas-upnp-org:service:ConnectionManager:1"
FLAGS = "DLNA.ORG_OP=01;DLNA.ORG_CI=0;DLNA.ORG_FLAGS=01700000000000000000000000000000"
#: A picture's sizes as DLNA's profiles: JPEG_TN at most 160 pixels a side,
#: JPEG_SM within 640 x 480 - 480 a side, so a poster on end fits it too.
ART_SIDES = {"tn": 160, "sm": 480}
ART_PROFILES = {"tn": "JPEG_TN", "sm": "JPEG_SM"}
#: A picture as sent: made smaller here (CI=1), no seeking, interactive or
#: background (DLNA 1.5).
ART_FLAGS = "DLNA.ORG_OP=00;DLNA.ORG_CI=1;DLNA.ORG_FLAGS=00f00000000000000000000000000000"
#: Pictures (and "none"s) kept in memory, and their bytes all together.
ART_KEPT = 1000
ART_BYTES = 16 * 1024 * 1024
SERVER = f"dopeIPTV/{__version__} UPnP/1.0 DLNADOC/1.50"
_MEDIA = re.compile(r"^/dlna/media/((?:l|t)_[0-9a-f]{20})(\.[a-z0-9]{1,5})?$")
_ART = re.compile(r"^/dlna/art/(tn|sm)/((?:l|t|s)_[0-9a-f]{20})\.jpg$")
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
_NOT_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f" + chr(0xD800) + "-" + chr(0xDFFF)
                      + chr(0xFFFE) + chr(0xFFFF) + "]")
_DEVICE = SimpleNamespace(name="DLNA", kind="dlna")
_SOAP_NS = "http://schemas.xmlsoap.org/soap/envelope/"
_FOLDER, _MOVIE, _VIDEO, _TRACK = ("object.container.storageFolder", "object.item.videoItem.movie",
                                   "object.item.videoItem", "object.item.audioItem.musicTrack")


def is_on(settings: Any) -> bool:
    return str(settings.value(K_DLNA, "false")).strip().lower() == "true"


def uuid_of(settings: Any) -> str:
    """The device's UDN (K_UUID), made once from ``secrets``."""
    have = str(settings.value(K_UUID, "") or "").strip().lower()
    if _UUID.match(have):
        return have
    made = str(uuid.UUID(bytes=secrets.token_bytes(16), version=4))
    settings.setValue(K_UUID, made)
    return made


def _x(text: Any) -> str:
    """Text as XML may hold it: no control character, no lone surrogate."""
    return escape(_NOT_XML.sub("", str(text)))


# -- what is shared, as UPnP objects ----------------------------------------------------------

@dataclass
class Entry:
    oid: str
    parent: str
    title: str
    cls: str
    item: Any = None
    kids: list[str] = field(default_factory=list)
    mime: str = ""
    duration: int = 0
    artist: str = ""
    album: str = ""
    track: int = 0
    #: The id of the picture shown beside it (``_ART``), "" for none.
    art: str = ""


def mime_of(it: Any) -> str:
    from . import server_rec
    if it.kind == "song":
        from .server_music import mime
        return mime(it.ext)
    return server_rec.TYPES.get(it.ext) or mimetypes.types_map.get(it.ext) or "video/mp2t"


class Tree:
    """One Snapshot as UPnP objects: "0" the shared folders, each folder
    its Movies, Series, Other videos and Music, a series its episodes, an
    album its songs. Made once per Snapshot - it never changes in place."""

    def __init__(self, snap: Any, name: str) -> None:
        self.snap = snap
        self.nodes: dict[str, Entry] = {"0": Entry("0", "-1", name, _FOLDER)}
        self.update_id = zlib.crc32(str(getattr(snap, "version", "")).encode()) & 0x7FFFFFFF
        parts = {"films": tr("nav_movies"), "series": tr("nav_series"),
                 "videos": tr("hs_lib_videos"), "music": tr("nav_music")}
        held: dict[str, dict[str, list[str]]] = {f.fid: {k: [] for k in parts}
                                                 for f in snap.folders}

        def hold(fid: str, part: str, oid: str) -> None:
            if fid in held:
                held[fid][part].append(oid)

        for part, items in (("films", snap.films), ("videos", snap.videos)):
            for it in items:
                self._item(it, f"{it.fid}.{part}", it.title, _MOVIE if part == "films" else _VIDEO)
                hold(it.fid, part, it.iid)
        for s in snap.series.values():
            show_art = s.sid if s.picture else ""
            self.nodes[s.sid] = Entry(s.sid, f"{s.fid}.series", s.title, _FOLDER,
                                      kids=[e.iid for e in s.episodes], art=show_art)
            for e in s.episodes:
                tag = f"S{e.season} E{e.episode}"
                ep = self._item(e, s.sid, e.title if e.title.startswith(tag)
                                else f"{tag} · {e.title}", _VIDEO)
                ep.art = ep.art or show_art
            hold(s.fid, "series", s.sid)
        self._music(snap, hold)
        for f in snap.folders:
            kids = []
            for part, title in parts.items():
                if held[f.fid][part]:
                    oid = f"{f.fid}.{part}"
                    self.nodes[oid] = Entry(oid, f.fid, title, _FOLDER, kids=held[f.fid][part])
                    kids.append(oid)
            self.nodes[f.fid] = Entry(f.fid, "0", f.name, _FOLDER, kids=kids)
            self.nodes["0"].kids.append(f.fid)

    def _item(self, it: Any, parent: str, title: str, cls: str) -> Entry:
        # A song's cover may be inside it: named until it is found to have none.
        art = it.iid if it.picture or it.kind == "song" else ""
        e = Entry(it.iid, parent, title, cls, item=it, mime=mime_of(it), art=art)
        self.nodes[it.iid] = e
        return e

    def art_source(self, aid: str) -> str | None:
        """What picture *aid* is made from - the picture file's path (a
        song's own path with it: its cover may be inside it) -, None for
        none. Only ever a key in memory, never told."""
        if aid.startswith("s_"):
            show = self.snap.series.get(aid)
            return show.picture if show is not None and show.picture else None
        entry = self.nodes.get(aid)
        it = entry.item if entry is not None else None
        if it is None:
            return None
        if it.kind == "song":
            return f"{it.path}\0{it.picture}"
        return str(it.picture) or None

    def _music(self, snap: Any, hold: Callable[[str, str, str], None]) -> None:
        index = getattr(snap, "music", None)
        if index is None:
            return
        rows = index.rows.get("tracks") or {}
        albums: list[str] = []
        songs = sorted((it for it in index.files.values() if it.iid in rows),
                       key=lambda it: (str(rows[it.iid].get("album") or "").lower(),
                                       int(rows[it.iid].get("disc") or 0),
                                       int(rows[it.iid].get("track") or 0), it.title.lower()))
        for it in songs:
            row = rows[it.iid]
            album, aid = str(row.get("album") or ""), str(row.get("album_id") or "")
            parent = f"{it.fid}.music"
            if album and aid:
                parent = f"{it.fid}.{aid}"
                if parent not in self.nodes:
                    self.nodes[parent] = Entry(parent, f"{it.fid}.music", album, _FOLDER)
                    hold(it.fid, "music", parent)
                    albums.append(parent)
                self.nodes[parent].kids.append(it.iid)
            else:
                hold(it.fid, "music", it.iid)
            e = self._item(it, parent, str(row.get("title") or it.title), _TRACK)
            e.duration = num.whole(row.get("duration"), 0, lo=0, hi=10 ** 7)
            e.artist, e.album = str(row.get("artist") or ""), album
            e.track = num.whole(row.get("track"), 0, lo=0, hi=10 ** 5)
        for oid in albums:
            first = self.nodes[oid].kids[:1]
            self.nodes[oid].art = self.nodes[first[0]].art if first else ""


def art_uris(aid: str, base: str) -> str:
    """Picture *aid* as a TV reads it: one ``upnp:albumArtURI`` per size,
    the thumbnail (JPEG_TN) first."""
    return "".join(f'<upnp:albumArtURI dlna:profileID="{ART_PROFILES[size]}">'
                   f"{_x(f'{base}/dlna/art/{size}/{aid}.jpg')}</upnp:albumArtURI>"
                   for size in ART_SIDES)


def didl(entries: list[Entry], base: str, art_ok: Callable[[str], bool] | None = None) -> str:
    """*entries* as DIDL-Lite; a picture named where *art_ok* (none known
    to be missing) lets it."""
    out = ['<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
           'xmlns:dc="http://purl.org/dc/elements/1.1/" '
           'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/" '
           'xmlns:dlna="urn:schemas-dlna-org:metadata-1-0/">']
    for e in entries:
        ids = f"id={quoteattr(e.oid)} parentID={quoteattr(e.parent)} restricted=\"1\""
        head = f"<dc:title>{_x(e.title)}</dc:title><upnp:class>{e.cls}</upnp:class>"
        if e.art and (art_ok is None or art_ok(e.art)):
            head += art_uris(e.art, base)
        if e.item is None:
            out.append(f'<container {ids} searchable="0" childCount="{len(e.kids)}">{head}'
                       "</container>")
            continue
        it = e.item
        extra = ""
        if e.artist:
            extra += f"<upnp:artist>{_x(e.artist)}</upnp:artist><dc:creator>{_x(e.artist)}</dc:creator>"
        if e.album:
            extra += f"<upnp:album>{_x(e.album)}</upnp:album>"
        if e.track:
            extra += f"<upnp:originalTrackNumber>{e.track}</upnp:originalTrackNumber>"
        attrs = f' size="{int(it.size)}"' if it.size else ""
        if e.duration:
            d = e.duration
            attrs += f' duration="{d // 3600}:{d // 60 % 60:02d}:{d % 60:02d}.000"'
        ext = it.ext if re.fullmatch(r"\.[a-z0-9]{1,5}", it.ext) else ""
        url = f"{base}/dlna/media/{it.iid}{ext}"
        out.append(f"<item {ids}>{head}{extra}<res protocolInfo="
                   f"{quoteattr(f'http-get:*:{e.mime}:{FLAGS}')}{attrs}>{_x(url)}</res></item>")
    out.append("</DIDL-Lite>")
    return "".join(out)


def browse(tree: Tree, args: dict[str, str], base: str,
           art_ok: Callable[[str], bool] | None = None) -> tuple[int, dict[str, str]]:
    """A Browse: (0, its answer's values) or (a UPnP error code, {})."""
    node = tree.nodes.get(args.get("ObjectID", ""))
    if node is None:
        return 701, {}
    first = num.digits(args.get("StartingIndex", "0").strip() or "0", 9)
    count = num.digits(args.get("RequestedCount", "0").strip() or "0", 9)
    if first is None or count is None:
        return 402, {}
    flag = args.get("BrowseFlag", "")
    if flag == "BrowseMetadata":
        shown, total = [node], 1
    elif flag == "BrowseDirectChildren":
        want = min(count or COUNT_MAX, COUNT_MAX)
        shown = [tree.nodes[k] for k in node.kids[first:first + want] if k in tree.nodes]
        total = len(node.kids)
    else:
        return 402, {}
    return 0, {"Result": didl(shown, base, art_ok), "NumberReturned": str(len(shown)),
               "TotalMatches": str(total), "UpdateID": str(tree.update_id)}


# -- SOAP and SSDP read from outside ------------------------------------------------------------

def _local(tag: Any) -> str:
    return str(tag).rsplit("}", 1)[-1]


def read_soap(body: bytes) -> tuple[str, str, dict[str, str]] | None:
    """(the service's namespace, the action, its arguments) of a SOAP
    request; None for anything else. No DTD, no entity (core/safe_xml.py),
    at most SOAP_MAX bytes, ARGS_MAX arguments of ARG_MAX characters."""
    if not isinstance(body, (bytes, bytearray)) or not body or len(body) > SOAP_MAX:
        return None
    try:
        root = safe_xml.fromstring(bytes(body), "a DLNA request")
    except (ValueError, SyntaxError, LookupError, UnicodeError):
        return None
    if _local(root.tag) != "Envelope":
        return None
    body_el = next((e for e in root if _local(e.tag) == "Body"), None)
    action = next(iter(body_el), None) if body_el is not None else None
    if action is None or not str(action.tag).startswith("{"):
        return None
    ns, _, name = str(action.tag)[1:].partition("}")
    args = {_local(a.tag)[:64]: (a.text or "")[:ARG_MAX] for a in list(action)[:ARGS_MAX]}
    return ns, name, args


def read_search(data: bytes) -> str | None:
    """The ST of an SSDP M-SEARCH (MAN "ssdp:discover"); None for anything
    else, or one past DATAGRAM_MAX or LINES_MAX lines."""
    if not isinstance(data, (bytes, bytearray)) or len(data) > DATAGRAM_MAX:
        return None
    lines = bytes(data).decode("latin-1").split("\n", LINES_MAX + 1)
    if len(lines) > LINES_MAX + 1 or lines[0].strip().upper() != "M-SEARCH * HTTP/1.1":
        return None
    head: dict[str, str] = {}
    for line in lines[1:]:
        key, sep, value = line.partition(":")
        if sep:
            head.setdefault(key.strip().upper(), value.strip())
    if head.get("MAN", "").strip('"').lower() != "ssdp:discover":
        return None
    st = head.get("ST", "")
    return st if 0 < len(st) <= 200 else None


# -- the answers ---------------------------------------------------------------------------------

def _envelope(inner: str) -> bytes:
    return ('<?xml version="1.0" encoding="utf-8"?><s:Envelope xmlns:s="' + _SOAP_NS + '" '
            's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
            + inner + "</s:Body></s:Envelope>").encode("utf-8")


def answer(ns: str, action: str, values: dict[str, str]) -> bytes:
    inner = "".join(f"<{k}>{_x(v)}</{k}>" for k, v in values.items())
    return _envelope(f'<u:{action}Response xmlns:u="{ns}">{inner}</u:{action}Response>')


def fault(code: int) -> bytes:
    words = {401: "Invalid Action", 402: "Invalid Args", 701: "No such object"}.get(code, "Error")
    return _envelope('<s:Fault><faultcode>s:Client</faultcode><faultstring>UPnPError</faultstring>'
                     '<detail><UPnPError xmlns="urn:schemas-upnp-org:control-1-0"><errorCode>'
                     f"{code}</errorCode><errorDescription>{words}</errorDescription></UPnPError>"
                     "</detail></s:Fault>")


#: Each service's actions: name -> [(argument, direction, state variable)].
CDS_ACTIONS = {
    "Browse": [("ObjectID", "in", "A_ARG_TYPE_ObjectID"), ("BrowseFlag", "in", "A_ARG_TYPE_BrowseFlag"),
               ("Filter", "in", "A_ARG_TYPE_Filter"), ("StartingIndex", "in", "A_ARG_TYPE_Index"),
               ("RequestedCount", "in", "A_ARG_TYPE_Count"),
               ("SortCriteria", "in", "A_ARG_TYPE_SortCriteria"), ("Result", "out", "A_ARG_TYPE_Result"),
               ("NumberReturned", "out", "A_ARG_TYPE_Count"), ("TotalMatches", "out", "A_ARG_TYPE_Count"),
               ("UpdateID", "out", "A_ARG_TYPE_UpdateID")],
    "GetSearchCapabilities": [("SearchCaps", "out", "SearchCapabilities")],
    "GetSortCapabilities": [("SortCaps", "out", "SortCapabilities")],
    "GetSystemUpdateID": [("Id", "out", "SystemUpdateID")],
}
CDS_VARS = [("A_ARG_TYPE_ObjectID", "string"), ("A_ARG_TYPE_BrowseFlag", "string"),
            ("A_ARG_TYPE_Filter", "string"), ("A_ARG_TYPE_Index", "ui4"), ("A_ARG_TYPE_Count", "ui4"),
            ("A_ARG_TYPE_SortCriteria", "string"), ("A_ARG_TYPE_Result", "string"),
            ("A_ARG_TYPE_UpdateID", "ui4"), ("SearchCapabilities", "string"),
            ("SortCapabilities", "string"), ("SystemUpdateID", "ui4")]
CMS_ACTIONS = {
    "GetProtocolInfo": [("Source", "out", "SourceProtocolInfo"), ("Sink", "out", "SinkProtocolInfo")],
    "GetCurrentConnectionIDs": [("ConnectionIDs", "out", "CurrentConnectionIDs")],
    "GetCurrentConnectionInfo": [
        ("ConnectionID", "in", "A_ARG_TYPE_ConnectionID"), ("RcsID", "out", "A_ARG_TYPE_RcsID"),
        ("AVTransportID", "out", "A_ARG_TYPE_AVTransportID"),
        ("ProtocolInfo", "out", "A_ARG_TYPE_ProtocolInfo"),
        ("PeerConnectionManager", "out", "A_ARG_TYPE_ConnectionManager"),
        ("PeerConnectionID", "out", "A_ARG_TYPE_ConnectionID"),
        ("Direction", "out", "A_ARG_TYPE_Direction"), ("Status", "out", "A_ARG_TYPE_ConnectionStatus")],
}
CMS_VARS = [("SourceProtocolInfo", "string"), ("SinkProtocolInfo", "string"),
            ("CurrentConnectionIDs", "string"), ("A_ARG_TYPE_ConnectionStatus", "string"),
            ("A_ARG_TYPE_ConnectionManager", "string"), ("A_ARG_TYPE_Direction", "string"),
            ("A_ARG_TYPE_ProtocolInfo", "string"), ("A_ARG_TYPE_ConnectionID", "i4"),
            ("A_ARG_TYPE_AVTransportID", "i4"), ("A_ARG_TYPE_RcsID", "i4")]


def scpd(actions: dict[str, list[tuple[str, str, str]]], variables: list[tuple[str, str]]) -> bytes:
    acts = "".join(
        f"<action><name>{name}</name><argumentList>" + "".join(
            f"<argument><name>{a}</name><direction>{d}</direction>"
            f"<relatedStateVariable>{v}</relatedStateVariable></argument>" for a, d, v in args)
        + "</argumentList></action>" for name, args in actions.items())
    state = "".join(f'<stateVariable sendEvents="no"><name>{n}</name><dataType>{t}</dataType>'
                    "</stateVariable>" for n, t in variables)
    return ('<?xml version="1.0" encoding="utf-8"?><scpd xmlns="urn:schemas-upnp-org:service-1-0">'
            "<specVersion><major>1</major><minor>0</minor></specVersion>"
            f"<actionList>{acts}</actionList><serviceStateTable>{state}</serviceStateTable>"
            "</scpd>").encode("utf-8")


def description(udn: str, name: str) -> bytes:
    services = "".join(
        f"<service><serviceType>{st}</serviceType><serviceId>urn:upnp-org:serviceId:{sid}</serviceId>"
        f"<SCPDURL>/dlna/{short}.xml</SCPDURL><controlURL>/dlna/control/{short}</controlURL>"
        f"<eventSubURL>/dlna/event/{short}</eventSubURL></service>"
        for st, sid, short in ((CDS, "ContentDirectory", "cds"), (CMS, "ConnectionManager", "cms")))
    return ('<?xml version="1.0" encoding="utf-8"?><root xmlns="urn:schemas-upnp-org:device-1-0" '
            'xmlns:dlna="urn:schemas-dlna-org:device-1-0"><specVersion><major>1</major>'
            f"<minor>0</minor></specVersion><device><deviceType>{DEVICE}</deviceType>"
            f"<friendlyName>{_x(name)}</friendlyName><manufacturer>{_x(hdhr.MANUFACTURER)}"
            "</manufacturer><manufacturerURL>https://dopeiptv.org/</manufacturerURL>"
            "<modelName>dopeIPTV</modelName><modelNumber>" + _x(__version__) + "</modelNumber>"
            f'<dlna:X_DLNADOC>DMS-1.50</dlna:X_DLNADOC><UDN>uuid:{udn}</UDN>'
            f"<serviceList>{services}</serviceList></device></root>").encode("utf-8")


# -- the server's side -------------------------------------------------------------------------

class Dlna:
    """The DLNA side of a HomeServer (*server*): ``handle`` for its HTTP
    requests under /dlna/, ``apply`` with every change of its settings (SSDP
    started, announced again, or said goodbye and stopped), ``stop``."""

    def __init__(self, server: Any) -> None:
        self.server = server
        self.rate = RateLimiter(rate=RATE, burst=BURST)
        self.search_rate = RateLimiter(rate=SEARCH_RATE, burst=SEARCH_BURST,
                                       total_rate=SEARCH_RATE * 10, total_burst=SEARCH_BURST * 4)
        self._tree: Tree | None = None
        self._lock = threading.Lock()
        self._apply_lock = threading.Lock()
        self._sock: socket.socket | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._door: tuple[Any, ...] | None = None
        self._said_none = False
        self._joined: set[str] = set()
        self.port = SSDP_PORT
        self._art: OrderedDict[tuple[str, str, str], bytes] = OrderedDict()
        self._art_bytes = 0
        self._art_lock = threading.Lock()

    @property
    def on(self) -> bool:
        return bool(getattr(self.server.config, "dlna", False)) and self.server.running

    @property
    def udn(self) -> str:
        return str(getattr(self.server.config, "dlna_uuid", "") or "")

    def allowed(self, ip: str, own: str = "") -> bool:
        return self.on and bool(self.udn) and self.server.open_to(ip, own)

    def tree(self) -> Tree:
        """What is shared now - an empty root while nothing is."""
        from .server_library import Snapshot, shelf_of
        shelf = shelf_of(self.server.api)
        name = self.server.name
        with self._lock:
            snap = shelf.snapshot() if shelf is not None else \
                (self._tree.snap if self._tree is not None and not self._tree.snap.folders
                 else Snapshot())
            if self._tree is None or self._tree.snap is not snap or self._tree.nodes["0"].title != name:
                self._tree = Tree(snap, name)
            return self._tree

    # -- HTTP --------------------------------------------------------------------------------
    def handle(self, h: Any, method: str, path: str, who: str) -> None:
        if not self.on or not self.udn:
            h._text(404, "not found")
            return
        if not self.allowed(who, home_gate.own_address(h)) or home_gate.from_away(h):
            h._text(403, "this device is not let in")
            return
        if cross_site(h.headers):
            h._text(403, "not for a web page")
            return
        if not home_gate.host_ok(h.headers.get("Host")):
            h._text(403, "ask the server by this computer's address")
            return
        if not self.rate.allow(who):
            h._text(429, "asked too often - try again in a moment", {"Retry-After": "5"})
            return
        xml = 'text/xml; charset="utf-8"'
        reading = method in ("GET", "HEAD")
        if path == "/dlna/description.xml" and reading:
            h._send(200, description(self.udn, self.server.name), xml)
        elif path in ("/dlna/cds.xml", "/dlna/cms.xml") and reading:
            h._send(200, scpd(CDS_ACTIONS, CDS_VARS) if "cds" in path else scpd(CMS_ACTIONS, CMS_VARS),
                    xml)
        elif path in ("/dlna/control/cds", "/dlna/control/cms") and method == "POST":
            self._control(h, CDS if path.endswith("cds") else CMS)
        elif _MEDIA.match(path) and reading:
            self._media(h, method, _MEDIA.match(path).group(1), who)  # type: ignore[union-attr]
        elif (art := _ART.match(path)) and reading:
            self._picture(h, method, art.group(2), art.group(1))
        else:
            h._text(404, "not found")

    def _control(self, h: Any, service: str) -> None:
        xml = 'text/xml; charset="utf-8"'
        length = num.digits((h.headers.get("Content-Length") or "").strip(), 9)
        if not length or length > SOAP_MAX or h.headers.get("Transfer-Encoding"):
            h._send(413 if length else 411, b"", xml)
            return
        h._idle_limit(ANSWER_S)
        got = read_soap(h.rfile.read(length))
        if got is None or got[0] != service:
            h._send(500, fault(401), xml)
            return
        _ns, action, args = got
        values: dict[str, str] | None = None
        if service == CDS and action in CDS_ACTIONS:
            tree = self.tree()
            code = 0
            if action == "Browse":
                code, values = browse(tree, args, h._base(),
                                      lambda aid: not self.art_none(tree, aid))
            elif action == "GetSystemUpdateID":
                values = {"Id": str(tree.update_id)}
            else:
                values = {"SearchCaps" if "Search" in action else "SortCaps": ""}
            if code:
                h._send(500, fault(code), xml)
                return
        elif service == CMS and action == "GetProtocolInfo":
            from .server_rec import TYPES
            kinds = sorted(set(TYPES.values()) | {"audio/mpeg", "audio/flac", "audio/mp4", "audio/ogg"})
            pictures = [f"http-get:*:image/jpeg:DLNA.ORG_PN={p}" for p in ART_PROFILES.values()]
            values = {"Source": ",".join([f"http-get:*:{k}:*" for k in kinds] + pictures),
                      "Sink": ""}
        elif service == CMS and action == "GetCurrentConnectionIDs":
            values = {"ConnectionIDs": "0"}
        elif service == CMS and action == "GetCurrentConnectionInfo":
            if args.get("ConnectionID", "").strip() != "0":
                h._send(500, fault(402), xml)
                return
            values = {"RcsID": "-1", "AVTransportID": "-1", "ProtocolInfo": "",
                      "PeerConnectionManager": "", "PeerConnectionID": "-1",
                      "Direction": "Output", "Status": "OK"}
        if values is None:
            h._send(500, fault(401), xml)
            return
        h._send(200, answer(service, action, values), xml, {"EXT": ""})

    def _media(self, h: Any, method: str, iid: str, who: str) -> None:
        from ..core.recording import _inside
        from . import server_rec
        from .server_api import ApiError
        tree = self.tree()
        entry = tree.nodes.get(iid)
        it: Any = entry.item if entry is not None else None
        folder = tree.snap.folder(it.fid) if it is not None else None
        if entry is None or folder is None or not _inside(folder.path, it.path):
            h._text(404, "not found")
            return
        server, api, fid, own = self.server, self.server.api, it.fid, home_gate.own_address(h)

        def alive() -> bool:
            """DLNA still on, the device still let in, the folder still shared."""
            from .server_library import shelf_of
            shelf = shelf_of(api) if server.api is api else None
            return (shelf is not None and self.allowed(who, own)
                    and shelf.snapshot().folder(fid) is not None)
        h._idle_limit(ANSWER_S)
        log.debug("server: a DLNA device reads a shared file")
        try:
            with server.media_traffic.reading(h, _DEVICE, "library"):
                server_rec.serve_file(h, it, method == "HEAD", ctype=entry.mime,
                                      mark=str(server.mark), alive=alive,
                                      headers={"transferMode.dlna.org": "Streaming",
                                               "contentFeatures.dlna.org": FLAGS})
        except ApiError:
            h._text(404, "not found")

    # -- pictures -------------------------------------------------------------------------
    def _picture(self, h: Any, method: str, aid: str, size: str) -> None:
        data = self.picture(self.tree(), aid, size)
        if data is None:
            h._text(404, "not found")
            return
        from .server_xtream_vod import send_picture
        asked = str(h.headers.get("transferMode.dlna.org") or "").strip()
        send_picture(h, self.server, data, method, {
            "transferMode.dlna.org": asked if asked in ("Interactive", "Background") else "Interactive",
            "contentFeatures.dlna.org": f"DLNA.ORG_PN={ART_PROFILES[size]};{ART_FLAGS}"})

    def picture(self, tree: Tree, aid: str, size: str) -> bytes | None:
        """Picture *aid* of *tree* at *size* (``ART_SIDES``) as a JPEG, made
        once and kept; None when it has none."""
        src = tree.art_source(aid)
        if src is None or size not in ART_SIDES:
            return None
        key = (aid, src, size)
        with self._art_lock:
            got = self._art.get(key)
            if got is not None:
                self._art.move_to_end(key)
                return got or None
        made = self._library_picture(tree, aid)
        if made:
            from .server_lineup import to_picture
            made = to_picture(made, ART_SIDES[size], "JPEG")
        with self._art_lock:
            for kept in ((size,) if made else tuple(ART_SIDES)):
                self._keep((aid, src, kept), made or b"")
        return made or None

    def art_none(self, tree: Tree, aid: str) -> bool:
        """Whether picture *aid* was looked for and there is none (a song
        without a cover): no longer named in a Browse."""
        src = tree.art_source(aid)
        with self._art_lock:
            return src is None or self._art.get((aid, src, "tn")) == b""

    def _keep(self, key: tuple[str, str, str], data: bytes) -> None:
        """(under _art_lock) *data* kept, the oldest let go past ART_KEPT
        pictures or ART_BYTES bytes."""
        old = self._art.pop(key, None)
        self._art_bytes -= len(old) if old is not None else 0
        self._art[key] = data
        self._art_bytes += len(data)
        while self._art and (len(self._art) > ART_KEPT or self._art_bytes > ART_BYTES):
            _key, gone = self._art.popitem(last=False)
            self._art_bytes -= len(gone)

    def _library_picture(self, tree: Tree, aid: str) -> bytes | None:
        """Picture *aid* as the library makes it (a JPEG, POSTER_SIDE at
        most): only a file inside its shared folder, never through a link,
        nothing looked up online."""
        from ..core.recording import _inside
        from . import server_library as sl
        shelf = sl.shelf_of(self.server.api)
        if shelf is None:
            return None
        snap = tree.snap
        if aid.startswith("s_"):
            show = snap.series.get(aid)
            return sl.poster_bytes(shelf, snap.folder(show.fid), show.picture) \
                if show is not None and show.picture else None
        entry = tree.nodes.get(aid)
        it: Any = entry.item if entry is not None else None
        folder = snap.folder(it.fid) if it is not None else None
        if it is None or folder is None:
            return None
        if it.kind == "song":
            if not _inside(folder.path, it.path):
                return None
            from .server_music import cover_bytes
            return cover_bytes(self.server.api, shelf, snap, it, online=False)
        return sl.poster_bytes(shelf, folder, it.picture) if it.picture else None

    # -- SSDP ------------------------------------------------------------------------------
    def apply(self) -> None:
        """The settings or the port changed: SSDP as they say - started (on
        UDP 1900, never for a server on loopback alone or without its
        discovery), announced to those let in now, or a goodbye and stopped."""
        srv = self.server
        with self._apply_lock:
            want = (self.on and bool(self.udn) and bool(getattr(srv, "discovery_port", 0))
                    and srv.bind not in ("127.0.0.1", "::1", "localhost"))
            door = (srv.config.open, tuple(srv.config.open_hosts), srv.port, self.udn)
            if want and srv.config.open == "off" and not self._said_none:
                self._said_none = True
                log.info("server: DLNA answers no device - none is let in without the token "
                         "(Settings > Nerd > Remote and automation)")
            if self._door is not None and self._door != door:
                self._notify(alive=False)
                self._door = None
            if not want:
                self._close()
                return
            if self._sock is None and not self._open():
                return
            if self._door is None:
                self._door = door
                self._notify(alive=True)

    def stop(self) -> None:
        with self._apply_lock:
            if self._door is not None:
                self._notify(alive=False)
            self._door = None
            self._close()

    def _open(self) -> bool:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        try:
            # 1900 is the computer's other UPnP programs' too: shared.
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if getattr(socket, "SO_REUSEPORT", None) is not None:
                try:
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                except OSError:
                    pass
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
            if sys.platform.startswith("linux"):
                from .server_mdns import _IP_MULTICAST_ALL, _hear_own_groups
                _hear_own_groups(s, socket.IPPROTO_IP, _IP_MULTICAST_ALL)
            s.bind(("", self.port))
            s.settimeout(0.5)
        except OSError as e:
            s.close()
            log.info("server: DLNA not announced (UDP %d: %s) - a device finds the files "
                     "by the server's address", self.port, e)
            return False
        self._sock, self._joined, self._stop = s, set(), threading.Event()
        self._join()
        self._thread = threading.Thread(target=self._run, args=(s, self._stop),
                                        name="home-server-ssdp", daemon=True)
        self._thread.start()
        log.info("server: DLNA announced on UDP %d", self.port)
        return True

    def _homes(self) -> list[str]:
        from ..core import home_net
        from .server_mdns import own_home
        try:
            return [str(a.address.ip) for a in own_home(home_net.own_addresses())
                    if a.address.version == 4]
        except Exception:  # noqa: BLE001 - none known: none joined
            return []

    def _join(self) -> None:
        s = self._sock
        for ip in self._homes() if s is not None else []:
            if ip not in self._joined:
                try:
                    s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,  # type: ignore[union-attr]
                                 socket.inet_aton(GROUP) + socket.inet_aton(ip))
                    self._joined.add(ip)
                except OSError as e:
                    log.debug("server: SSDP group not joined on %s (%s)", ip, e)

    def _close(self) -> None:
        self._stop.set()
        s, self._sock = self._sock, None
        if s is not None:
            s.close()
            log.info("server: DLNA no longer announced")

    def _run(self, s: socket.socket, stop: threading.Event) -> None:
        errors, last = 0, time.monotonic()
        while not stop.is_set():
            if time.monotonic() - last >= ANNOUNCE_S:
                last = time.monotonic()
                self._join()
                with self._apply_lock:
                    if self._door is not None and self._sock is s:
                        self._notify(alive=True)
            try:
                data, (ip, port) = s.recvfrom(DATAGRAM_MAX + 1)[:2]
            except (socket.timeout, TimeoutError):
                continue
            except OSError:
                errors += 1
                if stop.is_set() or errors >= 20:
                    break
                stop.wait(0.25)
                continue
            errors = 0
            try:
                self._datagram(s, data, str(ip), int(port))
            except Exception as e:  # noqa: BLE001 - one datagram never ends the search
                log.debug("server: SSDP %s", e)

    def _types(self) -> list[str]:
        return ["upnp:rootdevice", f"uuid:{self.udn}", DEVICE, CDS, CMS]

    def _usn(self, st: str) -> str:
        return f"uuid:{self.udn}" if st.startswith("uuid:") else f"uuid:{self.udn}::{st}"

    def _location(self, own: str) -> str:
        return f"http://{own}:{self.server.port}/dlna/description.xml"

    def _datagram(self, s: Any, data: bytes, ip: str, port: int) -> None:
        """One datagram: an M-SEARCH from a device let in answered to it alone."""
        if not (port == SSDP_PORT or port >= 1024) or not self.allowed(ip):
            return
        st = read_search(data)
        if st is None or not self.search_rate.allow(ip):
            return
        want = self._types() if st == "ssdp:all" else [t for t in self._types() if t == st]
        own = hdhr.address_towards(ip)
        for t in want:
            s.sendto((f"HTTP/1.1 200 OK\r\nCACHE-CONTROL: max-age={MAX_AGE}\r\nEXT:\r\n"
                      f"LOCATION: {self._location(own)}\r\nSERVER: {SERVER}\r\nST: {t}\r\n"
                      f"USN: {self._usn(t)}\r\n\r\n").encode("ascii"), (ip, port))

    def targets(self) -> list[tuple[str, str]]:
        """Where a NOTIFY goes: (the address, this computer's on the way) -
        the group on each own home interface while every home device is let
        in, each IPv4 address listed while those are, nobody else."""
        cfg = self.server.config
        if cfg.open == "home":
            return [(GROUP, ip) for ip in self._homes()]
        if cfg.open == "devices":
            return [(ip, hdhr.address_towards(ip)) for ip in cfg.open_hosts if ":" not in ip]
        return []

    def _notify(self, alive: bool) -> None:
        s = self._sock
        if s is None:
            return
        for where, own in self.targets():
            for t in self._types():
                lines = ["NOTIFY * HTTP/1.1", f"HOST: {GROUP}:{SSDP_PORT}", f"NT: {t}",
                         f"NTS: ssdp:{'alive' if alive else 'byebye'}", f"USN: {self._usn(t)}"]
                if alive:
                    lines += [f"CACHE-CONTROL: max-age={MAX_AGE}",
                              f"LOCATION: {self._location(own)}", f"SERVER: {SERVER}"]
                try:
                    if where == GROUP:
                        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(own))
                    s.sendto(("\r\n".join(lines) + "\r\n\r\n").encode("ascii"), (where, SSDP_PORT))
                except OSError as e:
                    log.debug("server: SSDP notify to %s not sent (%s)", where, e)
