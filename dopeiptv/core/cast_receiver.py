"""The desktop app as a cast receiver: a UPnP MediaRenderer:1 that a phone
or a computer at home sends a video or a song to with its own "Play to" or
"Cast to" (services/cast_receiver.py serves it, ui/mw_cast_rx.py asks the
person and plays). Pure: no Qt and no socket - what a device's request
says, what it is answered, and the receiver's state.

- **What a device sends is hostile** (AGENTS.md rule 5). A SOAP body is read
  no further than BODY_MAX bytes and parsed with core/safe_xml.py (no DTD,
  no entities); only the envelope's Body, the action in it and that
  action's own arguments are looked at - ARGS_MAX of them, each at most
  ARG_MAX characters (the metadata META_MAX, left out past it) - and
  nothing nested deeper is walked (``read_soap``). An SSDP search is read
  to SSDP_MAX bytes and HEADERS_MAX lines (``read_msearch``); a device's
  name is cut to DEVICE_NAME_MAX characters with nothing invisible in it
  (``device_name``).
- **An address to play** passes what a link's address passes
  (``uri_refusal``): core/commands.link_address_ok - a stream's address
  over http(s), rtsp, rtmp, rtp, udp or srt, of a size and in letters that
  can be shown whole, on a server it names (never ``file:``, ``ytdl://`` or
  an option) -, core/stream_address.refusal as an address from the
  network, never a web page yt-dlp would be run on (core/ytdlp.py), and
  the remote API's own look (core/remote_api.play_refusal): never this
  computer or a link-local host, by its name or what it resolves to,
  AceStream's engine aside, nor what offline mode refuses.
- **The cast is the device's alone** (``Renderer``): its Play asks the
  window, which asks the person the first time a device sends something
  (``Device``, ``read_allowed``); while that question is open nothing else
  is set or played (705, "transport is locked"), and a Stop from the
  device closes it. Pause, Stop, Seek and the volume reach the player only
  from the device whose cast plays, and only while it plays (the window's
  ``Snapshot``); an address is told back only to the device that sent it.
  What the person plays themselves is never told: the state is the
  cast's.
- No eventing (GENA): a device asks the state again, as they do of a
  renderer that has none.
"""
from __future__ import annotations

import ipaddress
import json
import math
import re
import threading
import time
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from xml.sax.saxutils import escape

from .. import APP_NAME, VERSION
from . import commands, safe_json, safe_xml, stream_address
from .log import log
from .num import digits

UPNP = "urn:schemas-upnp-org"
DEVICE_TYPE = f"{UPNP}:device:MediaRenderer:1"
#: The services, by the name their paths and the SCPDs use.
SERVICES = {"AVTransport": f"{UPNP}:service:AVTransport:1",
            "RenderingControl": f"{UPNP}:service:RenderingControl:1",
            "ConnectionManager": f"{UPNP}:service:ConnectionManager:1"}
#: What a request may be: a body, its arguments, one argument, the metadata.
BODY_MAX = 64 * 1024
ARGS_MAX = 16
ARG_MAX = 4096
META_MAX = 16 * 1024
#: The receiver's own name on the network (after "dopeIPTV on"), a device's
#: name as the question shows it, devices always let in.
NAME_MAX = 40
DEVICE_NAME_MAX = 60
ALLOWED_MAX = 32
#: An SSDP search: its bytes, its lines, its ST.
SSDP_MAX = 4096
HEADERS_MAX = 32
ST_MAX = 200
#: How long the player may take to start a cast before it counts as gone.
START_GRACE_S = 20.0

NO_MEDIA, STOPPED, PLAYING = "NO_MEDIA_PRESENT", "STOPPED", "PLAYING"
PAUSED, TRANSITIONING = "PAUSED_PLAYBACK", "TRANSITIONING"

#: What a renderer that plays from the network takes (GetProtocolInfo).
SINK = ",".join(f"http-get:*:{m}:*" for m in (
    "video/mp4", "video/x-matroska", "video/mp2t", "video/mpeg", "video/webm",
    "video/quicktime", "video/x-msvideo", "application/vnd.apple.mpegurl",
    "application/x-mpegurl", "audio/mpeg", "audio/mp4", "audio/aac", "audio/flac",
    "audio/ogg", "audio/wav", "audio/x-wav"))

#: Each action's arguments in and out, in the order the service declares them.
ACTIONS: dict[str, dict[str, tuple[tuple[str, ...], tuple[str, ...]]]] = {
    "AVTransport": {
        "SetAVTransportURI": (("InstanceID", "CurrentURI", "CurrentURIMetaData"), ()),
        "Play": (("InstanceID", "Speed"), ()),
        "Pause": (("InstanceID",), ()),
        "Stop": (("InstanceID",), ()),
        "Seek": (("InstanceID", "Unit", "Target"), ()),
        "GetTransportInfo": (("InstanceID",), ("CurrentTransportState", "CurrentTransportStatus",
                                               "CurrentSpeed")),
        "GetPositionInfo": (("InstanceID",), ("Track", "TrackDuration", "TrackMetaData", "TrackURI",
                                              "RelTime", "AbsTime", "RelCount", "AbsCount")),
        "GetMediaInfo": (("InstanceID",), ("NrTracks", "MediaDuration", "CurrentURI",
                                           "CurrentURIMetaData", "NextURI", "NextURIMetaData",
                                           "PlayMedium", "RecordMedium", "WriteStatus")),
        "GetTransportSettings": (("InstanceID",), ("PlayMode", "RecQualityMode")),
        "GetDeviceCapabilities": (("InstanceID",), ("PlayMedia", "RecMedia", "RecQualityModes")),
        "GetCurrentTransportActions": (("InstanceID",), ("Actions",)),
    },
    "RenderingControl": {
        "ListPresets": (("InstanceID",), ("CurrentPresetNameList",)),
        "SelectPreset": (("InstanceID", "PresetName"), ()),
        "GetVolume": (("InstanceID", "Channel"), ("CurrentVolume",)),
        "SetVolume": (("InstanceID", "Channel", "DesiredVolume"), ()),
        "GetMute": (("InstanceID", "Channel"), ("CurrentMute",)),
        "SetMute": (("InstanceID", "Channel", "DesiredMute"), ()),
    },
    "ConnectionManager": {
        "GetProtocolInfo": ((), ("Source", "Sink")),
        "GetCurrentConnectionIDs": ((), ("ConnectionIDs",)),
        "GetCurrentConnectionInfo": (("ConnectionID",), (
            "RcsID", "AVTransportID", "ProtocolInfo", "PeerConnectionManager",
            "PeerConnectionID", "Direction", "Status")),
    },
}
#: Each argument's state variable, as the services' specifications name it.
_VARS = dict(pair.split("=") for pair in """
InstanceID=A_ARG_TYPE_InstanceID CurrentURI=AVTransportURI CurrentURIMetaData=AVTransportURIMetaData
Speed=TransportPlaySpeed CurrentSpeed=TransportPlaySpeed Unit=A_ARG_TYPE_SeekMode
Target=A_ARG_TYPE_SeekTarget CurrentTransportState=TransportState
CurrentTransportStatus=TransportStatus Track=CurrentTrack TrackDuration=CurrentTrackDuration
TrackMetaData=CurrentTrackMetaData TrackURI=CurrentTrackURI RelTime=RelativeTimePosition
AbsTime=AbsoluteTimePosition RelCount=RelativeCounterPosition AbsCount=AbsoluteCounterPosition
NrTracks=NumberOfTracks MediaDuration=CurrentMediaDuration NextURI=NextAVTransportURI
NextURIMetaData=NextAVTransportURIMetaData PlayMedium=PlaybackStorageMedium
RecordMedium=RecordStorageMedium WriteStatus=RecordMediumWriteStatus PlayMode=CurrentPlayMode
RecQualityMode=CurrentRecordQualityMode PlayMedia=PossiblePlaybackStorageMedia
RecMedia=PossibleRecordStorageMedia RecQualityModes=PossibleRecordQualityModes
Actions=CurrentTransportActions CurrentPresetNameList=PresetNameList
PresetName=A_ARG_TYPE_PresetName Channel=A_ARG_TYPE_Channel DesiredVolume=Volume
CurrentVolume=Volume DesiredMute=Mute CurrentMute=Mute Source=SourceProtocolInfo
Sink=SinkProtocolInfo ConnectionIDs=CurrentConnectionIDs ConnectionID=A_ARG_TYPE_ConnectionID
PeerConnectionID=A_ARG_TYPE_ConnectionID RcsID=A_ARG_TYPE_RcsID
AVTransportID=A_ARG_TYPE_AVTransportID ProtocolInfo=A_ARG_TYPE_ProtocolInfo
PeerConnectionManager=A_ARG_TYPE_ConnectionManager Direction=A_ARG_TYPE_Direction
Status=A_ARG_TYPE_ConnectionStatus""".split())
_TYPES = {"A_ARG_TYPE_InstanceID": "ui4", "CurrentTrack": "ui4", "NumberOfTracks": "ui4",
          "RelativeCounterPosition": "i4", "AbsoluteCounterPosition": "i4", "Volume": "ui2",
          "Mute": "boolean", "A_ARG_TYPE_ConnectionID": "i4", "A_ARG_TYPE_RcsID": "i4",
          "A_ARG_TYPE_AVTransportID": "i4"}


class Fault(Exception):
    """A UPnP error answered to the device (UPnPError's code and words)."""

    def __init__(self, code: int, text: str) -> None:
        super().__init__(f"{code} {text}")
        self.code, self.text = code, text


# -- words from outside -------------------------------------------------------------

def clean(text: Any, most: int) -> str:
    """*text* as one line of words: nothing invisible or a control, spaces
    run together, at most *most* characters."""
    raw = str(text or "")[:most * 4]
    kept = "".join(" " if unicodedata.category(c).startswith("Z") else c for c in raw
                   if not unicodedata.category(c).startswith("C"))
    return " ".join(kept.split())[:most].strip()


def clean_name(text: Any) -> str:
    """The receiver's own name as the person typed it (``NAME_MAX``)."""
    return clean(text, NAME_MAX)


_INFO = {key: re.compile(rf'\b{key}="([^"]{{1,80}})"') for key in ("mn", "cn")}
_ASIDE = re.compile(r"\([^()]{0,200}\)")
#: What a user agent's first word is when it says nothing of the device.
_GENERIC = frozenset(("mozilla", "linux", "android", "windows", "darwin", "ios", "upnp",
                      "dlnadoc", "dalvik", "java", "okhttp", "cfnetwork", "apache-httpclient"))


def device_name(headers: Any) -> str:
    """What a device's request says it is called: DLNA's FriendlyName
    header, else X-AV-Client-Info's model or maker, else its user agent's
    first word that names more than a system or a library; "" for none.
    *headers*: a request's (anything with a get).
    Whatever it says - shown as plain text, beside its address."""
    info = str(headers.get("X-AV-Client-Info") or "")[:512]
    found = [m.group(1) for m in (_INFO[k].search(info) for k in ("mn", "cn")) if m]
    agent = ""
    for word in _ASIDE.sub(" ", str(headers.get("User-Agent") or "")[:512]).split()[:8]:
        product = word.split("/", 1)[0].strip("();,")
        if product and product.lower() not in _GENERIC:
            agent = product
            break
    for text in (headers.get("FriendlyName.DLNA.ORG"), *found, agent):
        name = clean(text, DEVICE_NAME_MAX)
        if name:
            return name
    return ""


def uri_refusal(uri: str, resolve: Callable[[str], list[str]] | None = None) -> str:
    """Why *uri*, sent by a device, is not played - "" when it may be. A
    name is looked up (*resolve*: the system's): never on the window's
    thread."""
    text = str(uri or "")
    if not commands.link_address_ok(text):
        return "not a stream's address"
    why = stream_address.refusal(text, remote=True)
    if why:
        return why
    from . import remote_api, ytdlp
    if ytdlp.is_web_stream(text):
        return "a web page"
    return remote_api.play_refusal(text, resolve)


def hms(seconds: float) -> str:
    s = max(0, int(seconds)) if math.isfinite(seconds) and seconds < 1e9 else 0
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


_TIME = re.compile(r"\s*\+?([0-9]{1,6}):([0-9]{1,2}):([0-9]{1,2})(?:\.[0-9]{1,9})?\s*")


def parse_time(text: str) -> float:
    """A seek's target, "H+:MM:SS[.F+]", in seconds - else Fault 711."""
    m = _TIME.fullmatch(str(text or "")[:40])
    if m is None or int(m.group(2)) > 59 or int(m.group(3)) > 59:
        raise Fault(711, "Illegal seek target")
    h, mi, s = (int(g) for g in m.groups())
    return float(h * 3600 + mi * 60 + s)


def _local(tag: Any) -> str:
    return str(tag).rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def read_soap(body: bytes, soap_action: str, service: str) -> tuple[str, dict[str, str]]:
    """The action a device's request asks of *service* and its arguments,
    each as text - or Fault (401 for an action the service has not, 402
    for a request that is none)."""
    if service not in ACTIONS:
        raise Fault(401, "Invalid Action")
    if len(body) > BODY_MAX:
        raise Fault(402, "Invalid Args")
    try:
        root = safe_xml.fromstring(bytes(body), "A device's request")
    except (ValueError, SyntaxError, LookupError):
        raise Fault(402, "Invalid Args") from None
    if _local(root.tag) != "Envelope":
        raise Fault(402, "Invalid Args")
    body_el = next((c for c in root if _local(c.tag) == "Body"), None)
    if body_el is None or not len(body_el):
        raise Fault(402, "Invalid Args")
    act = body_el[0]
    name = _local(act.tag)
    header = str(soap_action or "").strip().strip('"')
    if "#" in header and header.rpartition("#")[2] != name:
        raise Fault(401, "Invalid Action")
    if name not in ACTIONS[service]:
        raise Fault(401, "Invalid Action")
    args: dict[str, str] = {}
    for i, child in enumerate(act):
        if i >= ARGS_MAX:
            break
        key, text = _local(child.tag), child.text or ""
        args.setdefault(key, text if len(text) <= (META_MAX if key.endswith("MetaData")
                                                    else ARG_MAX) else "")
    return name, args


def answer(service: str, action: str, out: Mapping[str, str]) -> bytes:
    """The SOAP answer to *action*: each of its out arguments, in order."""
    words = "".join(f"<{k}>{escape(str(out.get(k, '')))}</{k}>"
                    for k in ACTIONS[service][action][1])
    return (f'<?xml version="1.0" encoding="utf-8"?><s:Envelope '
            f'xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
            f's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
            f'<u:{action}Response xmlns:u="{SERVICES[service]}">{words}</u:{action}Response>'
            f"</s:Body></s:Envelope>").encode("utf-8")


def fault(code: int, text: str) -> bytes:
    return (f'<?xml version="1.0" encoding="utf-8"?><s:Envelope '
            f'xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
            f's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body><s:Fault>'
            f"<faultcode>s:Client</faultcode><faultstring>UPnPError</faultstring><detail>"
            f'<UPnPError xmlns="urn:schemas-upnp-org:control-1-0"><errorCode>{int(code)}'
            f"</errorCode><errorDescription>{escape(text)}</errorDescription></UPnPError>"
            f"</detail></s:Fault></s:Body></s:Envelope>").encode("utf-8")


def description(friendly: str, udn: str) -> bytes:
    """The device description: a MediaRenderer by *friendly* (made of the
    person's own name, ``clean_name``) and the three services."""
    services = "".join(
        f"<service><serviceType>{urn}</serviceType><serviceId>urn:upnp-org:serviceId:{name}"
        f"</serviceId><SCPDURL>/scpd/{name}.xml</SCPDURL><controlURL>/ctl/{name}</controlURL>"
        f"<eventSubURL>/evt/{name}</eventSubURL></service>" for name, urn in SERVICES.items())
    return ('<?xml version="1.0" encoding="utf-8"?><root xmlns="urn:schemas-upnp-org:device-1-0" '
            'xmlns:dlna="urn:schemas-dlna-org:device-1-0"><specVersion><major>1</major>'
            f"<minor>0</minor></specVersion><device><deviceType>{DEVICE_TYPE}</deviceType>"
            f"<friendlyName>{escape(clean(friendly, NAME_MAX + 40))}</friendlyName>"
            f"<manufacturer>{APP_NAME}</manufacturer><modelName>{APP_NAME}</modelName>"
            f"<modelNumber>{escape(VERSION)}</modelNumber><UDN>{escape(udn)}</UDN>"
            "<dlna:X_DLNADOC>DMR-1.50</dlna:X_DLNADOC>"
            f"<serviceList>{services}</serviceList></device></root>").encode("utf-8")


def scpd(service: str) -> bytes:
    """A service's description: its actions, their arguments, its variables."""
    used: list[str] = []
    acts = []
    for name, (ins, outs) in ACTIONS[service].items():
        args = []
        for arg, way in [(a, "in") for a in ins] + [(a, "out") for a in outs]:
            var = _VARS[arg]
            if var not in used:
                used.append(var)
            args.append(f"<argument><name>{arg}</name><direction>{way}</direction>"
                        f"<relatedStateVariable>{var}</relatedStateVariable></argument>")
        acts.append(f"<action><name>{name}</name><argumentList>{''.join(args)}"
                    "</argumentList></action>")
    if service != "ConnectionManager":
        used.append("LastChange")
    variables = "".join(f'<stateVariable sendEvents="no"><name>{v}</name>'
                        f"<dataType>{_TYPES.get(v, 'string')}</dataType></stateVariable>"
                        for v in used)
    return ('<?xml version="1.0" encoding="utf-8"?><scpd xmlns="urn:schemas-upnp-org:service-1-0">'
            "<specVersion><major>1</major><minor>0</minor></specVersion>"
            f"<actionList>{''.join(acts)}</actionList>"
            f"<serviceStateTable>{variables}</serviceStateTable></scpd>").encode("utf-8")


# -- SSDP ---------------------------------------------------------------------------

def read_msearch(data: bytes) -> tuple[str, str] | None:
    """A search's ST and its USER-AGENT ("" for none) - None for anything
    but a search (``M-SEARCH * HTTP/1.1`` with MAN "ssdp:discover")."""
    if len(data) > SSDP_MAX:
        return None
    lines = data.decode("latin-1").split("\n", HEADERS_MAX + 1)[:HEADERS_MAX + 1]
    if lines[0].strip().upper() != "M-SEARCH * HTTP/1.1":
        return None
    headers: dict[str, str] = {}
    for line in lines[1:]:
        key, sep, value = line.partition(":")
        if sep:
            headers.setdefault(key.strip().upper(), value.strip())
    st = headers.get("ST", "")
    if headers.get("MAN", "").strip('"').lower() != "ssdp:discover" \
            or not st or len(st) > ST_MAX or not st.isprintable():
        return None
    return st, headers.get("USER-AGENT", "")[:ST_MAX]


def targets(st: str, udn: str) -> list[tuple[str, str]]:
    """(ST, USN) of each answer to a search for *st* ("ssdp:all" every
    one: the root device, the device, its type and its three services)."""
    every = [("upnp:rootdevice", f"{udn}::upnp:rootdevice"), (udn, udn),
             (DEVICE_TYPE, f"{udn}::{DEVICE_TYPE}")]
    every += [(urn, f"{udn}::{urn}") for urn in SERVICES.values()]
    if st == "ssdp:all":
        return every
    return [t for t in every if t[0].lower() == st.lower()]


def ssdp_answer(st: str, usn: str, location: str, server: str) -> bytes:
    return (f"HTTP/1.1 200 OK\r\nCACHE-CONTROL: max-age=1800\r\nEXT:\r\nLOCATION: {location}\r\n"
            f"SERVER: {server}\r\nST: {st}\r\nUSN: {usn}\r\n\r\n").encode("latin-1", "replace")


def ssdp_notify(nt: str, usn: str, location: str, server: str, alive: bool = True) -> bytes:
    head = "NOTIFY * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\n"
    if alive:
        head += f"CACHE-CONTROL: max-age=1800\r\nLOCATION: {location}\r\nSERVER: {server}\r\n"
    nts = "ssdp:alive" if alive else "ssdp:byebye"
    return (head + f"NT: {nt}\r\nNTS: {nts}\r\nUSN: {usn}\r\n\r\n").encode("latin-1", "replace")


# -- the devices let in without a question -------------------------------------------

@dataclass(frozen=True)
class Device:
    """A device by where it asks from and what it calls itself."""
    address: str
    name: str


def _address(text: Any) -> str:
    try:
        return str(ipaddress.ip_address(str(text or "")[:64]))
    except ValueError:
        return ""


def read_allowed(text: Any) -> list[Device]:
    """The devices always let in, as the settings keep them - read as from
    outside: at most ALLOWED_MAX, each an address and a name."""
    try:
        data = safe_json.loads(text) if isinstance(text, (str, bytes)) and text else []
    except ValueError:
        return []
    out: list[Device] = []
    for d in data[:ALLOWED_MAX] if isinstance(data, list) else []:
        if isinstance(d, dict) and _address(d.get("address")):
            dev = Device(_address(d.get("address")), clean(d.get("name"), DEVICE_NAME_MAX))
            if dev not in out:
                out.append(dev)
    return out


def allowed_text(devices: list[Device]) -> str:
    return json.dumps([{"address": d.address, "name": d.name}
                       for d in devices[-ALLOWED_MAX:]])


# -- the receiver --------------------------------------------------------------------

@dataclass(frozen=True)
class Snapshot:
    """The player as the window last read it: whether the cast plays in
    it (and nothing else of what it plays), paused, where, how long, how
    loud."""
    playing: bool = False
    paused: bool = False
    position: float = 0.0
    duration: float = 0.0
    volume: int = 100
    muted: bool = False


class Renderer:
    """One AVTransport, one RenderingControl, one connection: the state the
    devices are told, and what they ask handed on. *play(who, name, uri)*
    asks the window to play a device's address (a question first); a
    command - ``play``, ``pause``, ``stop``, ``seek`` (seconds), ``volume``
    (0-100), ``mute`` (bool) - goes to *command(name, value)*. Both are
    called on a server's thread and must only hand the work on. *refusal*
    judges an address (``uri_refusal``)."""

    def __init__(self, play: Callable[[str, str, str], None],
                 command: Callable[[str, Any], None],
                 refusal: Callable[[str], str] = uri_refusal,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._play, self._command, self._refusal, self._clock = play, command, refusal, clock
        self._lock = threading.Lock()
        #: SetAVTransportURI's: the address, its metadata, who sent it.
        self.uri = self.meta = self.owner = self.owner_name = ""
        #: The cast in the player: whose, its address, since when, seen.
        self.by = self.now_uri = self.now_meta = ""
        self.since, self.seen = 0.0, False
        #: The device the window is asking about ("" none).
        self.asking = ""
        self.snap = Snapshot()
        self.running = True

    # -- the window's side -------------------------------------------------------
    def update(self, snap: Snapshot) -> None:
        """The player as it is now: a cast it no longer plays - stopped, or
        something else played here - is over."""
        with self._lock:
            self.snap = snap
            if not self.by:
                return
            if snap.playing:
                self.seen = True
            elif self.seen or self._clock() - self.since > START_GRACE_S:
                self.by = self.now_uri = self.now_meta = ""
                self.seen = False

    def answered(self, who: str, uri: str, ok: bool) -> None:
        """The window's answer to *who*'s Play: *ok* - it plays *uri* now."""
        with self._lock:
            if self.asking == who:
                self.asking = ""
            if ok:
                self.by, self.now_uri = who, uri
                self.now_meta = self.meta if uri == self.uri else ""
                self.since, self.seen = self._clock(), False

    def still_asking(self, who: str, uri: str) -> bool:
        """Whether the question about *who*'s *uri* still stands: not
        stopped, not sent anything else meanwhile, the receiver on."""
        with self._lock:
            return self.running and self.asking == who and self.uri == uri

    def casting(self) -> bool:
        with self._lock:
            return bool(self.by)

    def close(self) -> None:
        with self._lock:
            self.running = False
            self.asking = ""

    # -- the devices' side (a server's threads) ------------------------------------
    def _state(self) -> str:
        if self.asking:
            return TRANSITIONING
        if self.by:
            if self.snap.playing:
                return PAUSED if self.snap.paused else PLAYING
            return TRANSITIONING
        return STOPPED if self.uri else NO_MEDIA

    def _mine(self, who: str, code: int = 701) -> None:
        """Fault *code* unless *who*'s cast is in the player now."""
        with self._lock:
            if not (who and self.by == who and self.snap.playing):
                raise Fault(code, "Transition not available" if code == 701 else "Action Failed")

    def control(self, service: str, action: str, args: Mapping[str, str], who: str,
                name: str = "") -> dict[str, str]:
        """*action* of *service* asked by the device at *who* (called *name*):
        its out arguments, or Fault."""
        if action not in ACTIONS.get(service, {}):
            raise Fault(401, "Invalid Action")
        if service == "ConnectionManager":
            if action == "GetProtocolInfo":
                return {"Source": "", "Sink": SINK}
            if action == "GetCurrentConnectionIDs":
                return {"ConnectionIDs": "0"}
            if args.get("ConnectionID", "0").strip() != "0":
                raise Fault(706, "Invalid connection reference")
            return {"RcsID": "0", "AVTransportID": "0", "PeerConnectionID": "-1",
                    "Direction": "Input", "Status": "OK"}
        if args.get("InstanceID", "0").strip() != "0":
            raise Fault(718 if service == "AVTransport" else 702, "Invalid InstanceID")
        if service == "RenderingControl":
            return self._rendering(action, args, who)
        return self._transport(action, args, who, name)

    def _rendering(self, action: str, args: Mapping[str, str], who: str) -> dict[str, str]:
        if action == "ListPresets":
            return {"CurrentPresetNameList": "FactoryDefaults"}
        if action == "GetVolume":
            return {"CurrentVolume": str(self.snap.volume)}
        if action == "GetMute":
            return {"CurrentMute": "1" if self.snap.muted else "0"}
        if action == "SelectPreset":
            return {}
        self._mine(who, 501)
        if action == "SetVolume":
            level = digits(args.get("DesiredVolume", "").strip(), 3)
            if level is None or level > 100:
                raise Fault(402, "Invalid Args")
            self._command("volume", level)
            return {}
        want = args.get("DesiredMute", "").strip().lower()
        if want not in ("0", "1", "true", "false"):
            raise Fault(402, "Invalid Args")
        self._command("mute", want in ("1", "true"))
        return {}

    def _transport(self, action: str, args: Mapping[str, str], who: str,
                   name: str) -> dict[str, str]:
        if action == "SetAVTransportURI":
            uri = args.get("CurrentURI", "").strip(" \t\r\n")
            why = self._refusal(uri)         # outside the lock: a name is looked up
            with self._lock:
                if self.asking:
                    raise Fault(705, "Transport is locked")
                if why:
                    log.info("cast receiver: %s sent an address that is not played (%s)", who, why)
                    raise Fault(716, "Resource not found")
                self.uri, self.meta = uri, args.get("CurrentURIMetaData", "")
                self.owner, self.owner_name = who, name
            return {}
        if action == "Play":
            ask: tuple[str, str, str] | None = None
            with self._lock:
                if self.asking:
                    raise Fault(705, "Transport is locked")
                if (self.by == who and self.snap.playing
                        and (self.now_uri == self.uri or self.owner != who)):
                    # Another device's address, sent since, is not this one's
                    # to play: its own cast goes on.
                    resume = self.snap.paused
                elif self.uri and self.owner == who:
                    resume, self.asking = False, who
                    ask = (who, self.owner_name, self.uri)
                else:
                    raise Fault(701, "Transition not available")
            if resume:
                self._command("play", None)
            elif ask:
                self._play(*ask)
            return {}
        if action == "Stop":
            with self._lock:
                if self.asking == who:
                    self.asking = ""        # the question closes (still_asking)
                # Its cast let in but not seen playing yet too: the window
                # looks once a second, and an address may take longer.
                mine = bool(who) and self.by == who
            if mine:
                self._command("stop", None)
            return {}
        if action in ("Pause", "Seek"):
            self._mine(who)
            if action == "Pause":
                self._command("pause", None)
                return {}
            if args.get("Unit", "").strip().upper() not in ("REL_TIME", "ABS_TIME"):
                raise Fault(710, "Seek mode not supported")
            self._command("seek", parse_time(args.get("Target", "")))
            return {}
        return self._told(action, who)

    def _told(self, action: str, who: str) -> dict[str, str]:
        """What a Get... action tells *who*: the cast's state; an address
        only to the device that sent it."""
        with self._lock:
            state, snap = self._state(), self.snap
            mine = bool(who) and self.by == who and snap.playing
            if who and who == self.owner:
                uri, meta = self.uri, self.meta
            elif mine:
                uri, meta = self.now_uri, self.now_meta
            else:
                uri = meta = ""
        length, at = (snap.duration, snap.position) if mine else (0.0, 0.0)
        if action == "GetTransportInfo":
            return {"CurrentTransportState": state, "CurrentTransportStatus": "OK",
                    "CurrentSpeed": "1"}
        if action == "GetPositionInfo":
            return {"Track": "1" if uri else "0", "TrackDuration": hms(length),
                    "TrackMetaData": meta, "TrackURI": uri, "RelTime": hms(at),
                    "AbsTime": hms(at), "RelCount": "2147483647", "AbsCount": "2147483647"}
        if action == "GetMediaInfo":
            return {"NrTracks": "1" if uri else "0", "MediaDuration": hms(length),
                    "CurrentURI": uri, "CurrentURIMetaData": meta, "PlayMedium": "NETWORK",
                    "RecordMedium": "NOT_IMPLEMENTED", "WriteStatus": "NOT_IMPLEMENTED"}
        if action == "GetTransportSettings":
            return {"PlayMode": "NORMAL", "RecQualityMode": "NOT_IMPLEMENTED"}
        if action == "GetDeviceCapabilities":
            return {"PlayMedia": "NETWORK", "RecMedia": "NOT_IMPLEMENTED",
                    "RecQualityModes": "NOT_IMPLEMENTED"}
        can = {PLAYING: "Pause,Stop,Seek", PAUSED: "Play,Stop,Seek"}.get(state, "")
        return {"Actions": can if mine else "Play" if state == STOPPED and uri else ""}
