"""DLNA / UPnP AV: casting to smart TVs and other media renderers.

Most TVs (Samsung, LG, Sony, Philips, Panasonic), many AV receivers, and
apps such as Kodi or BubbleUPnP answer on the LAN as a UPnP MediaRenderer.
They are found with SSDP and driven with SOAP: the TV is handed the
stream's address and fetches it itself, as a Chromecast does. A local file
is served to it from here. Only the standard library - nothing to install.

DlnaManager answers to the same calls as ChromecastManager, and CastHub
(providers/casting.py) puts the two behind the one object the window casts
with.

Anything on the network can answer a search and say it is a TV, so what an
answer says is taken narrowly: a description only where a TV can be - on
the device that answered, or elsewhere on the home network (an SSDP relay
answers for a TV on another part of it), never on this computer itself or
outside the home's ranges (``_from_sender``) -, its control addresses only
on the device the description came from (``same_host``), its service types
only as UPnP writes them (``_SERVICE``), no redirect followed and no answer
read past MAX_XML or for longer than READ_S. Otherwise a device on the
network sends this computer's requests - and, when it is cast to, the
stream's address - wherever it likes.
"""
from __future__ import annotations

import hmac
import ipaddress
import os
import re
import secrets
import select
import socket
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import islice
from typing import Any
from urllib.parse import quote, urljoin, urlparse
from xml.sax.saxutils import escape

from .. import APP_NAME, VERSION
from ..core import home_net, safe_xml
from ..core._lazy_requests import requests
from ..core.log import log
from ..core.privacy import url_for_log
from ..i18n import LocalizedError
from .cast_bridge import lan_address, receiver_addresses, search_addresses
from .cast_turn import CastStopped, CastTurn
from ..core.exclusive_bind import ConnectionLimitMixin, ExclusiveBindMixin, IdleTimeoutMixin

SSDP_ADDR = ("239.255.255.250", 1900)
SEARCH_TARGETS = ("urn:schemas-upnp-org:device:MediaRenderer:1",
                  "urn:schemas-upnp-org:service:AVTransport:1")
AVT_PREFIX = "urn:schemas-upnp-org:service:AVTransport:"
RC_PREFIX = "urn:schemas-upnp-org:service:RenderingControl:"
# A renderer's name in the device list says what it is, and keeps it apart
# from a Chromecast of the same name - many TVs are both.
SUFFIX = " (DLNA)"
# A device description is a few kilobytes. Anything this size is not one.
MAX_XML = 512 * 1024
UA = f"{APP_NAME}/{VERSION} UPnP/1.0 DLNADOC/1.50"
POLL_S = 1.5
# How long a TV gets to start playing before the cast counts as refused.
START_WAIT_S = 20.0
# A TV says only that it stopped, never why. This near a title's length it
# played to its end; the TV's own word for the length is the file's, the one
# the cast was started with is often a provider's, rounded to the minute.
END_NEAR_S = 20.0
END_NEAR_ROUGH_S = 60.0
# Polls without any answer at all before the TV counts as gone (switched
# off, unplugged), as a Kodi is judged (kodi.UNREACHABLE_AFTER).
UNREACHABLE_AFTER = 10

_MIME = {
    ".ts": "video/mp2t", ".m2ts": "video/mp2t", ".mts": "video/mp2t",
    ".m3u8": "application/vnd.apple.mpegurl", ".mp4": "video/mp4",
    ".m4v": "video/mp4", ".mkv": "video/x-matroska", ".webm": "video/webm",
    ".avi": "video/x-msvideo", ".mov": "video/quicktime",
    ".mpg": "video/mpeg", ".mpeg": "video/mpeg", ".wmv": "video/x-ms-wmv",
    ".mp3": "audio/mpeg", ".flac": "audio/flac", ".m4a": "audio/mp4",
    ".aac": "audio/aac", ".ogg": "audio/ogg", ".opus": "audio/ogg",
    ".wav": "audio/wav",
}


def mime_for(url: str) -> str:
    """The stream's type from its address: one the window said (`note_mime`,
    a radio station's), else its extension. An Xtream live address has no
    extension at all and is a transport stream."""
    with _HINTS_LOCK:
        said = _HINTS.get(url)
    if said:
        return said
    path = urlparse(url).path if "://" in url else url
    return _MIME.get(os.path.splitext(path)[1].lower(), "video/mp2t")


#: A station's codec as radio-browser.info names it, as a type a renderer
#: reads; an amplifier that plays sound alone refuses a "video" one.
_CODEC_MIME = {"mp3": "audio/mpeg", "mpeg": "audio/mpeg", "aac": "audio/aac",
               "aac+": "audio/aac", "he-aac": "audio/aac", "ogg": "audio/ogg",
               "opus": "audio/ogg", "vorbis": "audio/ogg", "flac": "audio/flac",
               "wav": "audio/wav"}
#: What the window said of an address, at most HINTS_MAX of them.
HINTS_MAX = 64
_HINTS: dict[str, str] = {}
_HINTS_LOCK = threading.Lock()


def station_mime(codec: object, hls: object = False, url: str = "") -> str:
    """A radio station's type: its HLS playlist's, its codec's, its
    address's extension when that is a sound file's - else MP3, by far
    the most common, and sound either way."""
    if hls:
        return "application/vnd.apple.mpegurl"
    said = _CODEC_MIME.get(str(codec or "").strip().lower())
    if said:
        return said
    path = urlparse(url).path if "://" in url else url
    by_name = _MIME.get(os.path.splitext(path)[1].lower(), "")
    return by_name if by_name.startswith("audio/") or by_name.endswith("mpegurl") \
        else "audio/mpeg"


def note_mime(url: str, mime: str) -> None:
    """Say what *url* is (a radio station: sound), for the next cast of it -
    its address alone does not tell."""
    if not url or not mime:
        return
    with _HINTS_LOCK:
        _HINTS.pop(url, None)
        _HINTS[url] = mime
        while len(_HINTS) > HINTS_MAX:
            _HINTS.pop(next(iter(_HINTS)))


def hms(seconds: float) -> str:
    seconds = max(0, int(seconds))
    return f"{seconds // 3600}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"


def parse_hms(text: str | None) -> float:
    """"1:02:03" or "0:01:02.500" in seconds; 0 for anything else (a TV
    that does not know says NOT_IMPLEMENTED)."""
    m = re.fullmatch(r"\s*(\d+):(\d{1,2}):(\d{1,2})(?:\.\d+)?\s*", text or "")
    if not m:
        return 0.0
    h, mi, s = (int(g) for g in m.groups())
    return float(h * 3600 + mi * 60 + s)


def didl(url: str, title: str, mime: str) -> str:
    """The DIDL-Lite description a renderer shows the title from."""
    kind = ("object.item.audioItem.musicTrack" if mime.startswith("audio/")
            else "object.item.videoItem")
    return (
        '<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" '
        'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/">'
        '<item id="0" parentID="-1" restricted="1">'
        f"<dc:title>{escape(title or APP_NAME)}</dc:title>"
        f"<upnp:class>{kind}</upnp:class>"
        f'<res protocolInfo="http-get:*:{escape(mime)}:*">{escape(url)}</res>'
        "</item></DIDL-Lite>")


def _clean_name(name: str) -> str:
    name = re.sub(r"[\x00-\x1f\x7f]", "", name or "").strip()
    return name[:80] or "TV"


#: A UPnP service type, as the specification writes one
#: (urn:schemas-upnp-org:service:AVTransport:1). It goes into the request's
#: SOAPAction header and into its envelope: nothing but these letters.
_SERVICE = re.compile(r"urn:[A-Za-z0-9._-]+:service:[A-Za-z0-9._-]+:[0-9][0-9.]{0,7}")


def host_of(url: str) -> str:
    """The host an http address names ("192.168.1.20"), "" for none."""
    try:
        return (urlparse(url).hostname or "").lower() if "://" in url else ""
    except ValueError:
        return ""


def _addresses(host: str, timeout: float = 1.5) -> set[str]:
    """The addresses *host* stands for: itself when it is one, else what its
    name resolves to within *timeout* (looked up on a thread of its own - a
    name that never resolves must not hold a search)."""
    try:
        return {str(ipaddress.ip_address(host.strip("[]")))}
    except ValueError:
        pass
    found: list[set[str]] = []

    def look() -> None:
        try:
            found.append({str(info[4][0]) for info in socket.getaddrinfo(host, None)})
        except (OSError, UnicodeError):
            found.append(set())
    t = threading.Thread(target=look, daemon=True)
    t.start()
    t.join(timeout)
    return found[0] if found else set()


def same_host(url: str, other: str) -> bool:
    """Whether the http address *url* is on *other* - an address (the one
    an answer came from) or another address's host: the same name, or names
    for the same address."""
    a = host_of(url)
    b = host_of(other) if "://" in other else other.strip("[]").lower()
    if not a or not b:
        return False
    return a == b or bool(_addresses(a) & _addresses(b))


#: How long an answer may take to arrive whole.
READ_S = 8.0


def _read_body(r: Any, limit: int = MAX_XML) -> bytes:
    """What a device answered, read to *limit* and for READ_S, no further:
    one that never stops sending is neither kept in memory nor waited for.
    (More than *limit* is a byte over it, which no reader below takes for a
    description.)"""
    chunks = getattr(r, "iter_content", None)
    if not callable(chunks):
        return bytes(r.content or b"")[:limit + 1]
    out = b""
    until = time.monotonic() + READ_S
    try:
        for chunk in chunks(16 * 1024):
            out += chunk or b""
            if len(out) > limit or time.monotonic() > until:
                break
    finally:
        close = getattr(r, "close", None)
        if callable(close):
            close()
    return out[:limit + 1]


#: Descriptions named by a host's name (not its address) looked up in one
#: search: each takes a lookup, and an answer is free to send.
_NAMED_MAX = 8
#: Descriptions one search takes at most: a home has a handful of TVs.
MAX_ANSWERS = 64
#: Devices of one description looked at (a TV has a handful, nested two or
#: three deep): each is searched for its services through all it holds,
#: so thousands nested took time with their square (tests/test_fuzz_found.py).
MAX_DEVICES = 64


def _elsewhere_at_home(address: str) -> bool:
    """Whether *address* is one on the home network that is not this
    computer's own."""
    try:
        ip = ipaddress.ip_address(address.strip("[]"))
    except ValueError:
        return False
    if ip.is_loopback or ip.is_unspecified or ip.is_multicast:
        return False
    return str(ip) not in search_addresses() and home_net.is_home_client(str(ip))


def _from_sender(data: bytes, sender: str, named: list[int]) -> list[str]:
    """The description addresses in one answer that are where a TV can be:
    on the device that sent the answer - or, the answer coming from the
    home network (an SSDP relay answers for a TV on another part of it),
    elsewhere on the home network. Never on this computer itself, and never
    outside the home's ranges: that is not where a TV is, but where an
    answer would send this computer's requests."""
    out: list[str] = []
    for loc in _locations(data):
        host = host_of(loc)
        try:
            at = str(ipaddress.ip_address(host.strip("[]")))
            ok = at == sender or (_elsewhere_at_home(at) and home_net.is_home_client(sender))
        except ValueError:
            if not host or named[0] >= _NAMED_MAX:
                continue
            named[0] += 1
            ok = sender in _addresses(host)
        if ok:
            out.append(loc)
        elif len(_left) < 32 and (sender, host) not in _left:
            _left.add((sender, host))
            log.info("dlna: an answer from %s names a description elsewhere (%s) - left",
                     sender, host)
    return out


_left: set[tuple[str, str]] = set()


def _parse_xml(body: bytes) -> ET.Element:
    """Parse what a device on the network sent. A device description never
    needs a DTD or entities, so a document carrying one is refused rather
    than expanded - however it is written (core/safe_xml.py)."""
    if len(body) > MAX_XML:
        raise ValueError("not a device description")
    root = safe_xml.fromstring(body, "A device's description")
    for el in root.iter():
        if isinstance(el.tag, str) and "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
    return root


@dataclass
class Renderer:
    name: str
    location: str
    av_url: str
    av_type: str
    rc_url: str = ""
    rc_type: str = ""
    udn: str = ""

    def to_dict(self) -> dict[str, str]:
        return {"name": self.name, "location": self.location, "av_url": self.av_url,
                "av_type": self.av_type, "rc_url": self.rc_url, "rc_type": self.rc_type,
                "udn": self.udn}

    @classmethod
    def from_dict(cls, d: dict) -> "Renderer | None":
        """One kept in the settings; None when it could not be cast to."""
        try:
            r = cls(name=_clean_name(str(d.get("name") or "")),
                    location=str(d.get("location") or ""), av_url=str(d.get("av_url") or ""),
                    av_type=str(d.get("av_type") or ""), rc_url=str(d.get("rc_url") or ""),
                    rc_type=str(d.get("rc_type") or ""), udn=str(d.get("udn") or ""))
        except (AttributeError, TypeError):
            return None
        ok = (r.av_url.startswith("http://") and r.av_type.startswith(AVT_PREFIX)
              and bool(_SERVICE.fullmatch(r.av_type))
              and (not r.rc_url or (r.rc_url.startswith("http://")
                                    and bool(_SERVICE.fullmatch(r.rc_type)))))
        return r if ok else None


def ssdp_search(timeout: float = 3.0,
                addr: tuple[str, int] = SSDP_ADDR,
                targets: tuple[str, ...] = SEARCH_TARGETS) -> list[str]:
    """The description address of everything that answers a search for a
    media renderer (or for *targets*: a SAT>IP server's, providers/satip.py)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM,
                         socket.IPPROTO_UDP)
    found: list[str] = []
    try:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        sock.settimeout(0.4)
        sent = False

        def ask(msg: bytes) -> None:
            # Out of the LAN interfaces, not whichever one the kernel likes -
            # a VPN or Docker bridge otherwise swallows the search.
            nonlocal sent
            failed: OSError | None = None
            for here in ways:
                try:
                    sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF,
                                    socket.inet_aton(here))
                except OSError:
                    pass
                try:
                    sock.sendto(msg, addr)
                    sent = True
                except OSError as e:
                    failed = e
            if failed is not None and not sent:
                raise failed
        # For TVs alone from every network at home: a router (port_map.py)
        # is this one's own, and an address asked directly has one way there.
        ways = search_addresses() if targets is SEARCH_TARGETS and addr == SSDP_ADDR else [lan_address()]
        for st in targets:
            msg = ("M-SEARCH * HTTP/1.1\r\n"
                   f"HOST: {SSDP_ADDR[0]}:{SSDP_ADDR[1]}\r\n"
                   'MAN: "ssdp:discover"\r\n'
                   "MX: 2\r\n"
                   f"ST: {st}\r\n"
                   f"USER-AGENT: {UA}\r\n\r\n").encode()
            for _ in range(2):          # UDP: a search can simply get lost
                ask(msg)
        deadline = time.monotonic() + timeout
        named = [0]
        while time.monotonic() < deadline:
            try:
                data, sender = sock.recvfrom(65507)
            except socket.timeout:
                continue
            for loc in _from_sender(data, str(sender[0]), named):
                if loc not in found and len(found) < MAX_ANSWERS:
                    found.append(loc)
    except OSError as e:
        log.info("dlna: the search could not be sent (%s)", e)
    finally:
        sock.close()
    return found


#: Where renderers keep their description when they do not answer a search
#: (port, path): Samsung, Sony, Sonos, Philips, gmrender, Yamaha and the
#: libupnp default. Asked only of an address given by hand or one that is
#: known to be there.
DESCRIPTION_PATHS = ((9197, "/dmr"), (52323, "/dmr.xml"),
                     (1400, "/xml/device_description.xml"),
                     (49153, "/nmrDescription.xml"), (49494, "/description.xml"),
                     (49154, "/MediaRenderer/desc.xml"), (49152, "/description.xml"))


def _locations(data: bytes) -> list[str]:
    out: list[str] = []
    for line in data.decode("utf-8", "replace").split("\r\n"):
        key, _, value = line.partition(":")
        value = value.strip()
        if key.strip().lower() == "location" and value.startswith("http://") \
                and value not in out:
            out.append(value)
    return out


def ssdp_unicast(hosts: list[str], timeout: float = 2.0, port: int = 1900,
                 cancel: Any = None,
                 targets: tuple[str, ...] = SEARCH_TARGETS) -> dict[str, list[str]]:
    """Each of *hosts* (addresses) asked directly - UPnP 1.1's unicast
    M-SEARCH, which reaches another part of a network split in VLANs where
    the multicast one does not - for a media renderer, or for *targets*.
    {address: description addresses}."""
    found: dict[str, list[str]] = {}
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    except OSError as e:
        log.info("dlna: no socket for the search (%s)", e)
        return found
    try:
        sock.settimeout(0.05)
        for host in hosts:
            if cancel is not None and cancel.is_set():
                return found
            for st in targets:
                msg = ("M-SEARCH * HTTP/1.1\r\n"
                       f"HOST: {host}:{port}\r\n"
                       'MAN: "ssdp:discover"\r\n'
                       f"ST: {st}\r\n"
                       f"USER-AGENT: {UA}\r\n\r\n").encode()
                try:
                    sock.sendto(msg, (host, port))
                except OSError:
                    break               # no route there, or the buffer is full
        sock.setblocking(False)
        deadline = time.monotonic() + timeout
        named = [0]
        while True:
            left = deadline - time.monotonic()
            if left <= 0 or (cancel is not None and cancel.is_set()):
                break
            ready, _w, _x = select.select([sock], [], [], min(0.2, left))
            if not ready:
                continue
            try:
                data, addr = sock.recvfrom(65507)
            except OSError:
                continue
            sender = str(addr[0])
            for loc in _from_sender(data, sender, named):
                got = found.setdefault(sender, [])
                if loc not in got and len(got) < 8:
                    got.append(loc)
    except (OSError, ValueError) as e:
        log.info("dlna: the search by address stopped (%s)", e)
    finally:
        sock.close()
    return found


def describe(location: str, session: Any = None) -> Renderer | None:
    """The renderer behind *location*, or None when it cannot play media
    (no AVTransport) or does not answer sensibly."""
    http = session or requests
    try:
        # As it stands: a description is not somewhere else (no redirect
        # followed), and it is a few kilobytes (_read_body).
        r = http.get(location, timeout=4, headers={"User-Agent": UA},
                     allow_redirects=False, stream=True)
        if r.status_code != 200:
            return None
        root = _parse_xml(_read_body(r))
    except Exception as e:
        log.info("dlna: no description from %s (%s)", location, e)
        return None
    base = (root.findtext("URLBase") or "").strip() or location
    for dev in islice(root.iter("device"), MAX_DEVICES):
        av = rc = None
        for svc in dev.iter("service"):
            stype = (svc.findtext("serviceType") or "").strip()
            ctrl = (svc.findtext("controlURL") or "").strip()
            if not ctrl or not _SERVICE.fullmatch(stype):
                continue
            url = urljoin(base, ctrl)
            if not url.startswith("http://"):
                continue
            if not same_host(url, location):
                # A TV is controlled where it is: an address elsewhere is
                # where the stream's address would be posted to.
                log.info("dlna: %s names a control address elsewhere (%s) - left",
                         host_of(location), host_of(url))
                continue
            if stype.startswith(AVT_PREFIX) and av is None:
                av = (url, stype)
            elif stype.startswith(RC_PREFIX) and rc is None:
                rc = (url, stype)
        if av is not None:
            return Renderer(
                name=_clean_name(dev.findtext("friendlyName") or ""),
                location=location, av_url=av[0], av_type=av[1],
                rc_url=rc[0] if rc else "", rc_type=rc[1] if rc else "",
                udn=(dev.findtext("UDN") or "").strip())
    return None


class SoapError(Exception):
    def __init__(self, code: str, text: str) -> None:
        super().__init__(f"{code} {text}".strip())
        self.code = code


def soap(url: str, service: str, action: str,
         args: list[tuple[str, Any]], timeout: float = 6.0,
         session: Any = None) -> dict[str, str]:
    """Call *action* on a renderer. Arguments in the order the service
    declares them - some TVs read them by position."""
    if not _SERVICE.fullmatch(service or ""):
        # It goes into a header and the envelope as it is: only a service
        # type as UPnP writes one (a device's description says it).
        raise SoapError("0", "not a UPnP service type")
    body = "".join(f"<{k}>{escape(str(v))}</{k}>" for k, v in args)
    envelope = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
        's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
        f'<s:Body><u:{action} xmlns:u="{service}">{body}</u:{action}>'
        "</s:Body></s:Envelope>")
    http = session or requests
    # Sent to the TV and nowhere it points on to: a redirect of this request
    # would carry the stream's address along.
    r = http.post(url, data=envelope.encode("utf-8"), timeout=timeout,
                  headers={"Content-Type": 'text/xml; charset="utf-8"',
                           "SOAPAction": f'"{service}#{action}"',
                           "User-Agent": UA},
                  allow_redirects=False, stream=True)
    try:
        root = _parse_xml(_read_body(r) or b"<x/>")
    except Exception:
        root = ET.Element("x")
    if r.status_code != 200:
        code = (root.findtext(".//errorCode") or str(r.status_code)).strip()
        text = (root.findtext(".//errorDescription") or "").strip()
        raise SoapError(code, text)
    answer = root.find(f".//{action}Response")
    if answer is None:
        return {}
    return {child.tag: (child.text or "") for child in answer}


class _FileHandler(IdleTimeoutMixin, BaseHTTPRequestHandler):
    """One file, at one unguessable address, with byte ranges - a TV seeks
    in a film by asking for the part it wants."""

    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):        # noqa: A003 - stdlib hook
        pass

    def _target(self) -> tuple[str, int] | None:
        srv = self.server
        # The address holds the cast's token: compared in the same time
        # whatever a guess got right.
        asked = self.path.split("?", 1)[0].encode("utf-8", "replace")
        own = str(srv.url_path).encode("utf-8")         # type: ignore[attr-defined]
        if not hmac.compare_digest(asked, own):
            self.send_error(404)
            return None
        path = srv.file_path                            # type: ignore[attr-defined]
        try:
            return path, os.path.getsize(path)
        except OSError:
            self.send_error(404)
            return None

    def _head(self, status: int, length: int, size: int,
              first: int = 0) -> None:
        self.send_response(status)
        self.send_header("Content-Type", self.server.mime)  # type: ignore[attr-defined]
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        if status == 206:
            self.send_header("Content-Range",
                             f"bytes {first}-{first + length - 1}/{size}")
        # Some TVs will not seek, or will not play at all, without these.
        self.send_header("transferMode.dlna.org", "Streaming")
        self.send_header("contentFeatures.dlna.org",
                         "DLNA.ORG_OP=01;DLNA.ORG_CI=0;"
                         "DLNA.ORG_FLAGS=01700000000000000000000000000000")
        self.end_headers()

    def _range(self, size: int) -> tuple[int, int] | None:
        m = re.fullmatch(r"bytes=(\d*)-(\d*)",
                         (self.headers.get("Range") or "").strip())
        if not m or not (m.group(1) or m.group(2)):
            return None
        if m.group(1):
            first = int(m.group(1))
            last = int(m.group(2)) if m.group(2) else size - 1
        else:                                # the last N bytes
            first, last = max(0, size - int(m.group(2))), size - 1
        return first, min(last, size - 1)

    def do_HEAD(self) -> None:
        target = self._target()
        if target is not None:
            self._head(200, target[1], target[1])

    def do_GET(self) -> None:
        target = self._target()
        if target is None:
            return
        path, size = target
        span = self._range(size) if self.headers.get("Range") else None
        if span is not None and (span[0] >= size or span[0] > span[1]):
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        first, last = span if span else (0, size - 1)
        self._head(206 if span else 200, last - first + 1, size, first)
        try:
            with open(path, "rb") as fh:
                fh.seek(first)
                left = last - first + 1
                while left > 0:
                    chunk = fh.read(min(256 * 1024, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass                     # the TV seeks by hanging up and asking
        except OSError as e:
            log.info("dlna: serving the file stopped (%s)", e)


class _FileServer(ConnectionLimitMixin, ExclusiveBindMixin, ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address) -> None:
        pass                         # a renderer hanging up is not news


class FileShare:
    """Serves one local file to the TV for as long as it is being cast."""

    def __init__(self) -> None:
        self._server: _FileServer | None = None

    def start(self, path: str, receiver: str = "") -> str:
        """*path*'s address for *receiver* (its address or name)."""
        self.stop()
        name = quote(re.sub(r"[^\w.-]+", "_", os.path.basename(path))[-80:]
                     or "media")
        srv = _FileServer(("0.0.0.0", 0), _FileHandler)
        srv.url_path = f"/{secrets.token_urlsafe(18)}/{name}"  # type: ignore[attr-defined]
        srv.file_path = path                                    # type: ignore[attr-defined]
        srv.mime = mime_for(path)                               # type: ignore[attr-defined]
        threading.Thread(target=srv.serve_forever,
                         kwargs={"poll_interval": 0.3}, daemon=True).start()
        self._server = srv
        return (f"http://{lan_address(sorted(receiver_addresses(receiver)))}:{srv.server_address[1]}"
                f"{srv.url_path}")                              # type: ignore[attr-defined]

    def stop(self) -> None:
        srv, self._server = self._server, None
        if srv is not None:
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass


class _NoBridge:
    """What a DLNA cast has instead of the Chromecast converter: nothing.
    The window asks the converter questions (is it HLS, where is it, how
    much may a pause hold); a TV fetching the stream itself answers no to
    all of them."""

    hls = False
    path = None
    subs = None
    cap = 0

    def stop(self) -> None:
        return

    def lead(self) -> str:
        return ""


class DlnaManager:
    """Finds renderers and casts to one, the way ChromecastManager does."""

    def __init__(self, session: Any = None) -> None:
        self.session = session
        self.renderers: dict[str, Renderer] = {}
        # Known by their address rather than found (set_extra).
        self.extra: list[Renderer] = []
        self.active: Renderer | None = None
        self.bridge = _NoBridge()
        self.files = FileShare()
        self.state = ""
        self.duration = 0.0
        self.last_position = 0.0
        self.position_offset = 0.0
        self.position_at = 0.0
        self._volume: tuple[float, bool] = (0.0, False)
        self._played = False
        # The title's length as the TV tells it, for judging its end alone;
        # and how many polls in a row found it stopped.
        self._track_length = 0.0
        self._stopped = 0
        # The TV stopped answering: the cast is over without a Stop from here.
        self.gone = False
        self._dvr = False
        self._poll_gen = 0
        self._lock = threading.RLock()
        self.turn = CastTurn()          # one cast at a time (cast_turn.py)

    @staticmethod
    def available() -> bool:
        return True

    def knows(self, name: str) -> bool:
        return name in self.renderers or name.endswith(SUFFIX)

    def find(self, name: str) -> bool:
        """Whether *name* is a renderer here - searched for first when this
        run has not met it yet (as cast() does)."""
        with self._lock:
            if name not in self.renderers:
                self.scan()
            return name in self.renderers

    @staticmethod
    def _place(found: dict[str, Renderer], r: Renderer) -> str | None:
        """Put *r* in *found* under a name of its own; None when the same TV
        is there already (its UDN, or its description address)."""
        if any((x.udn and x.udn == r.udn) or x.location == r.location
               for x in found.values()):
            return None
        name = r.name + SUFFIX
        n = 2
        while name in found:
            name = f"{r.name} #{n}{SUFFIX}"
            n += 1
        found[name] = r
        return name

    def set_extra(self, renderers: list[Renderer]) -> list[str]:
        """Renderers known by their address (added by hand, or found on
        another part of the network): listed beside those that answered the
        search, from now on and after every scan. Returns their names."""
        with self._lock:
            before = {r.location for r in self.extra}
            self.extra = list(renderers)
            now = {r.location for r in self.extra}
            for name, r in list(self.renderers.items()):
                # One no longer known goes - unless it is the one casting.
                if r.location in before - now and r is not self.active:
                    self.renderers.pop(name, None)
            return self._merge_extra(self.renderers)

    def _merge_extra(self, found: dict[str, Renderer]) -> list[str]:
        names: list[str] = []
        for r in self.extra:
            name = self._place(found, r)
            if name is None:
                name = next((k for k, x in found.items()
                             if (x.udn and x.udn == r.udn) or x.location == r.location), None)
            if name:
                names.append(name)
        return names

    def scan(self, timeout: float = 3.0) -> list[str]:
        locations = ssdp_search(timeout)
        found: dict[str, Renderer] = {}
        lock = threading.Lock()

        def look(loc: str) -> None:
            r = describe(loc, self.session)
            if r is None:
                return
            with lock:
                self._place(found, r)   # the same TV answering twice is one

        threads = [threading.Thread(target=look, args=(loc,), daemon=True)
                   for loc in locations]
        for t in threads:
            t.start()
        for t in threads:
            t.join(6)
        with self._lock:
            self._merge_extra(found)
            self.renderers = found
            if self.active is not None:
                # A running cast keeps its renderer under the new scan.
                same = next((r for r in found.values()
                             if r.location == self.active.location), None)
                self.active = same or self.active
        log.info("dlna: %d renderer(s) on the network%s", len(found),
                 (": " + ", ".join(sorted(found))) if found else "")
        return sorted(found)

    def _call(self, action: str, args: list[tuple[str, Any]],
              rc: bool = False, timeout: float = 6.0) -> dict[str, str]:
        r = self.active
        if r is None:
            return {}
        if rc:
            if not r.rc_url:
                return {}
            return soap(r.rc_url, r.rc_type, action, args, timeout,
                        self.session)
        return soap(r.av_url, r.av_type, action, args, timeout,
                    self.session)

    def position(self) -> float:
        at = self.position_offset + self.last_position
        if self.position_at and self.state.startswith("PLAYING"):
            at += max(0.0, time.monotonic() - self.position_at)
        return at

    def bridged(self) -> bool:
        return False

    def stale(self, _status: Any) -> bool:
        return False

    def cast(self, device_name: str, url: str, title: str,
             known_codecs: list[str] | None = None,
             audio: dict | None = None, subs: dict | None = None,
             start: float = 0.0, duration: float = 0.0,
             settle: bool = False, source: str | None = None,
             quality: str = "original", height: int = 0,
             fps: float = 0.0, dvr: bool = False) -> str:
        with self.turn.take():
            was = self.active
            try:
                took = self._cast(device_name, url, title, start, duration,
                                  settle, source, dvr)
                self.turn.check()
                return took
            except Exception as e:
                if not self.turn.stopped():
                    raise
                # Stopped meanwhile, whatever this step made of it.
                log.info("dlna: stopped while the cast was starting")
                # Only what this cast began: a stream given a moment ago, or
                # the one before it - never what the device plays of its own.
                with self.turn.stopping():
                    self.active = (self.renderers.get(device_name) if self.turn.handed
                                   else was if self.active is not None else None)
                    self.let_go()
                raise CastStopped() from e

    def _cast(self, device_name: str, url: str, title: str, start: float,
              duration: float, settle: bool, source: str | None, dvr: bool) -> str:
        with self._lock:
            r = self.renderers.get(device_name)
            if r is None:
                log.info("dlna: %s not discovered yet - scanning first",
                         device_name)
                self.scan()
                r = self.renderers.get(device_name)
            if r is None:
                raise LocalizedError("cast_err_not_found", name=device_name)
        old = self.active
        if old is not None and old.location != r.location and not (old.udn and old.udn == r.udn):
            # One cast at a time: moved to another one, it ends on the first.
            log.info("dlna: moving to %s - stopping the cast on the other one", device_name)
            with self.turn.stopping():
                self.let_go()
            self.turn.touched += 1
            settle = True
        if settle:
            time.sleep(1.5)
            self.turn.check()
        # The address the player itself reads: a TV takes a transport
        # stream where it may not take the provider's HLS wrapper of it.
        target = source or url
        if not target:
            raise LocalizedError("cast_err_no_address")
        if "://" not in target:
            if not os.path.isfile(target):
                raise LocalizedError("cast_err_no_address")
            target = self.files.start(target, host_of(r.location))
        else:
            self.files.stop()
        mime = mime_for(source or url)
        self._poll_gen += 1             # the last cast's watcher stands down
        self.active = r
        self.state = ""
        self.gone = False
        self._played = False
        self._track_length, self._stopped, self._dvr = 0.0, 0, bool(dvr)
        self.last_position = self.position_offset = self.position_at = 0.0
        self.duration = 0.0 if dvr else float(duration or 0.0)
        log.info("dlna -> %s: %s (%s)", device_name, url_for_log(target), mime)
        meta = didl(target, title, mime)
        try:
            with self.turn.handing_over():
                self._set_uri(target, meta)
                self._call("Play", [("InstanceID", 0), ("Speed", "1")])
        except SoapError as e:
            log.info("dlna: %s refused the stream (%s)", device_name, e)
            self.active = None
            self.files.stop()
            raise LocalizedError("cast_err_dlna_refused", msg=str(e)) from e
        except requests.RequestException as e:
            log.info("dlna: %s did not answer (%s)", device_name, e)
            self.active = None
            self.files.stop()
            raise LocalizedError("cast_err_dlna_no_answer",
                                 name=device_name) from e
        if not self._wait_for_playing():
            self.let_go()
            raise LocalizedError("cast_err_dlna_no_start")
        if start and start > 1:
            try:
                self.seek(start)
            except Exception as e:
                log.info("dlna: could not start part way in (%s)", e)
        self._start_polling()
        return device_name

    def _set_uri(self, url: str, meta: str) -> None:
        args = [("InstanceID", 0), ("CurrentURI", url),
                ("CurrentURIMetaData", meta)]
        try:
            self._call("SetAVTransportURI", args)
            return
        except SoapError as first:
            log.info("dlna: SetAVTransportURI refused (%s) - stopping what "
                     "plays and trying plainer", first)
        # Busy with something else (705, transport locked), or fussy about
        # the description: stop it, and try again without one.
        try:
            self._call("Stop", [("InstanceID", 0)])
        except Exception:
            pass
        self._call("SetAVTransportURI", args[:2] + [("CurrentURIMetaData", "")])

    def _transport(self) -> tuple[str, str]:
        info = self._call("GetTransportInfo", [("InstanceID", 0)])
        return (info.get("CurrentTransportState", "").upper(),
                info.get("CurrentTransportStatus", "").upper())

    def _wait_for_playing(self) -> bool:
        """Whether the TV starts within START_WAIT_S. A TV still loading
        when the time is up is given the benefit of the doubt; one that has
        stopped with an error, or never left STOPPED, is not."""
        deadline = time.monotonic() + START_WAIT_S
        last = ""
        while time.monotonic() < deadline:
            self.turn.check()
            try:
                state, status = self._transport()
            except Exception as e:
                log.info("dlna: no transport state (%s)", e)
                return True             # it took the stream; trust it
            if state != last:
                log.info("dlna: renderer %s/%s", state or "?", status or "?")
                last = state
            if state == "PLAYING":
                self._played = True
                self.state = "PLAYING/None"
                self.position_at = time.monotonic()
                return True
            if status == "ERROR_OCCURRED":
                return False
            time.sleep(0.7)
        return last in ("TRANSITIONING", "PAUSED_PLAYBACK", "")

    def _start_polling(self) -> None:
        gen = self._poll_gen

        def run() -> None:
            n = 0
            silent = 0
            while gen == self._poll_gen and self.active is not None:
                try:
                    self._poll(n, gen)
                    silent = 0
                except requests.RequestException as e:
                    log.debug("dlna: poll failed (%s)", type(e).__name__)
                    silent += 1
                    if silent >= UNREACHABLE_AFTER:
                        if self._answers():
                            silent = 0
                        elif gen == self._poll_gen:
                            self._ended("the TV stopped answering")
                            return
                except Exception as e:      # an error is an answer: it is there
                    log.debug("dlna: poll failed (%s)", e)
                    silent = 0
                n += 1
                time.sleep(POLL_S)

        threading.Thread(target=run, daemon=True).start()

    def _answers(self) -> bool:
        """Whether the TV answers anything, asked before its cast is given up:
        one may play on and only leave one of the questions unanswered."""
        for action in ("GetTransportInfo", "GetPositionInfo", "GetMediaInfo"):
            try:
                self._call(action, [("InstanceID", 0)], timeout=3)
                return True
            except SoapError:
                return True
            except requests.RequestException:
                continue
        return False

    def _ended(self, why: str) -> None:
        """The cast is over there, nothing sent: as a Kodi's ends."""
        log.info("dlna %s: the cast ended there (%s)",
                 getattr(self.active, "name", "?"), why)
        self._poll_gen += 1
        self.state = "IDLE/FINISHED"
        self.gone = True
        self.active = None
        self.files.stop()

    def _poll(self, n: int, gen: int | None = None) -> None:
        state, status = self._transport()
        if gen is not None and gen != self._poll_gen:
            return                      # about the last cast, not this one
        if state == "PLAYING":
            self._played = True
            new = "PLAYING/None"
        elif state == "PAUSED_PLAYBACK":
            new = "PAUSED/None"
        elif state == "TRANSITIONING":
            new = "BUFFERING/None"
        elif status == "ERROR_OCCURRED":
            new = "IDLE/ERROR"
        elif not self._played:
            new = "IDLE/None"           # the TV is still getting round to it
        elif self._dvr or self._at_end():
            new = "IDLE/FINISHED"
        elif self._stopped:
            new = "IDLE/STOPPED"        # stopped on the TV itself
        else:
            new = "IDLE/None"           # told once: asked again first
        if new.startswith("IDLE") and self._played and status != "ERROR_OCCURRED":
            self._stopped += 1
            if self.state.startswith("PLAYING"):
                self.last_position = self.position()    # its clock stands still
        else:
            self._stopped = 0
        if new != self.state:
            log.info("dlna %s: renderer %s", getattr(self.active, "name", "?"),
                     new)
        self.state = new
        pos = self._call("GetPositionInfo", [("InstanceID", 0)])
        if gen is not None and gen != self._poll_gen:
            return
        # The length is the one the cast was started with: a TV reports a
        # broadcast's buffer as its "duration", and a bar measuring that
        # would be measuring nothing.
        at = parse_hms(pos.get("RelTime"))
        if new.startswith(("PLAYING", "PAUSED")):
            self._track_length = parse_hms(pos.get("TrackDuration")) or self._track_length
        if at > 0 or new.startswith("PLAYING"):
            self.last_position, self.position_at = at, time.monotonic()
        if n % 4 == 0:
            self._read_volume()

    def length(self) -> float:
        """The title's length as the TV tells it (0: it does not say)."""
        return self._track_length

    def _at_end(self) -> bool:
        """The TV stopped where the title ends - not before it, as its own
        remote's Stop does, nor where its length is not known."""
        length, near = self._track_length, END_NEAR_S
        if length <= 0:
            length, near = self.duration, END_NEAR_ROUGH_S
        # Never more than a tenth of a short one.
        return length > 0 and self.position() >= length - min(near, length / 10)

    def _read_volume(self) -> None:
        if self.active is None or not self.active.rc_url:
            return
        try:
            vol = self._call("GetVolume", [("InstanceID", 0),
                                           ("Channel", "Master")], rc=True)
            mute = self._call("GetMute", [("InstanceID", 0),
                                          ("Channel", "Master")], rc=True)
            level = max(0, min(100, int(vol.get("CurrentVolume") or 0)))
            self._volume = (level / 100.0,
                            str(mute.get("CurrentMute", "0")) in ("1", "true"))
        except (SoapError, ValueError, requests.RequestException) as e:
            log.debug("dlna: volume unknown (%s)", e)

    def volume(self) -> tuple[float, bool]:
        """The TV's level as last read - never a network call, the window
        asks this on its own thread."""
        return self._volume

    def set_volume(self, level: float) -> None:
        level = max(0.0, min(1.0, float(level)))
        try:
            self._call("SetVolume", [("InstanceID", 0), ("Channel", "Master"),
                                     ("DesiredVolume", int(round(level * 100)))],
                       rc=True)
            self._volume = (level, self._volume[1])
        except Exception as e:
            log.info("dlna: the TV would not change volume (%s)", e)

    def set_muted(self, muted: bool) -> None:
        try:
            self._call("SetMute", [("InstanceID", 0), ("Channel", "Master"),
                                   ("DesiredMute", 1 if muted else 0)],
                       rc=True)
            self._volume = (self._volume[0], bool(muted))
        except Exception as e:
            log.info("dlna: the TV would not mute (%s)", e)

    def pause(self) -> None:
        try:
            self._call("Pause", [("InstanceID", 0)])
        except Exception as e:
            log.info("dlna: the TV would not pause (%s)", e)

    def resume(self) -> None:
        try:
            self._call("Play", [("InstanceID", 0), ("Speed", "1")])
        except Exception as e:
            log.info("dlna: the TV would not resume (%s)", e)

    def seek(self, seconds: float) -> None:
        if self.active is None:
            return
        try:
            self._call("Seek", [("InstanceID", 0), ("Unit", "REL_TIME"),
                                ("Target", hms(seconds))])
            self.last_position = max(0.0, seconds)
            self.position_at = time.monotonic()
        except Exception as e:
            log.info("dlna: the TV would not seek (%s)", e)

    def stop(self) -> None:
        # One still starting is told first.
        with self.turn.ending(), self.turn.stopping():
            self.let_go()

    def let_go(self) -> None:
        """The TV told to stop."""
        with self._lock:
            self._poll_gen += 1
            if self.active is not None:
                try:
                    self._call("Stop", [("InstanceID", 0)], timeout=3)
                except Exception:
                    pass
                self.active = None
        self.files.stop()

    def shutdown(self) -> None:
        if self.active is not None:
            log.info("dlna: the app is closing - stopping the cast on %s",
                     self.active.name)
        self.stop()
