"""HDHomeRun network tuners (SiliconDust) and everything that speaks their
HTTP API: Threadfin, xTeVe, Dispatcharr, Channels DVR, Plex-style tuner
emulators, Tvheadend's and Jellyfin's HDHomeRun outputs.

``/discover.json`` names the device, ``/lineup.json`` lists its channels
with their stream addresses. The guide is SiliconDust's own for a real
device (what every HDHomeRun app shows), or the playlist's own guide address
for an emulator, which serves its XMLTV elsewhere. An EXTEND model can
transcode (a profile on the stream address).
"""

from __future__ import annotations

import socket
import struct
import time
import zlib
from typing import Any, Callable
from urllib.parse import urlsplit

from ..core.log import log
from ..i18n import tr
from . import device_urls
from .boxes import BoxClient, _number, build_xmltv, clean_text, items

GUIDE_API = "https://api.hdhomerun.com/api/guide.php"
DISCOVER_PORT = 65001


def _major(number: str) -> int:
    try:
        return int(str(number).split(".")[0].split("-")[0])
    except ValueError:
        return 0


class HDHomeRunClient(BoxClient):
    LOG_NAME = "hdhomerun"
    KIND = "HDHomeRun"
    DEFAULT_PORT = 80
    GUIDE_STEPS = 6          # each answer covers a few hours
    STEP_MAX = 86400         # the next answer begins no further on than this

    def _probe(self) -> dict:
        d = self.get_json("/discover.json")
        if not isinstance(d, dict) or not (d.get("DeviceID") or d.get("LineupURL")):
            raise ValueError("not an HDHomeRun")
        self._device = d
        name = clean_text(d.get("FriendlyName")) or "HDHomeRun"
        model = clean_text(d.get("ModelNumber"))
        return {"kind": "hdhomerun", "name": f"{name} ({model})" if model else name,
                "model": model, "device_id": str(d.get("DeviceID") or ""),
                "tuners": _number(d.get("TunerCount")),
                "firmware": str(d.get("FirmwareVersion") or "")}

    def _lineup_url(self) -> str:
        url = str(getattr(self, "_device", {}).get("LineupURL") or "")
        # A device behind NAT or a container names an address of its own;
        # the one the user typed is the one that answers.
        try:
            path = urlsplit(url)
        except ValueError:
            return self.url("/lineup.json")
        if url.startswith(("http://", "https://")):
            return self.url(path.path + (f"?{path.query}" if path.query else ""))
        return self.url("/lineup.json")

    def _reachable(self, url: str) -> str:
        """A stream address as this computer reaches it. An emulator that
        knows no name of its own says 127.0.0.1 or 0.0.0.0; the address the
        user typed is the one that answers (on another part of the network,
        too). A real tuner names its own address, which is kept."""
        try:
            u = urlsplit(url)
            host = (u.hostname or "").lower()
            port = u.port
            mine = urlsplit(self.server).hostname or ""
        except ValueError:
            return url
        if not mine or not (host in ("localhost", "0.0.0.0", "::", "::1") or host.startswith("127.")):
            return url
        netloc = (f"[{mine}]" if ":" in mine else mine) + (f":{port}" if port else "")
        return u._replace(netloc=netloc).geturl()

    def _load(self) -> tuple[list[dict], list[dict]]:
        js = self.get_json(self._lineup_url(), timeout=(6.0, 60.0), absolute=True)
        entries = js if isinstance(js, list) else []
        transcode = str(self.opt("transcode", "") or "").strip()
        show_drm = self.opt_flag("show_drm", False)
        rows: list[dict] = []
        favs: list[dict] = []
        everything = tr("box_channels")
        for e in entries:
            if not isinstance(e, dict) or not e.get("URL"):
                continue
            if _flag(e.get("DRM")) and not show_drm:
                continue
            number = str(e.get("GuideNumber") or "")
            url = self._reachable(str(e["URL"]))
            if transcode:
                url += ("&" if "?" in url else "?") + "transcode=" + transcode
            row = {"key": number or url, "name": e.get("GuideName") or number,
                   "category": everything, "url": self.login_url(url),
                   "icon": str(e.get("ImageURL") or e.get("Logo") or ""),
                   "epg_id": number, "num": _major(number)}
            rows.append(row)
            if _flag(e.get("Favorite")):
                favs.append(dict(row, category=tr("box_favorites")))
            if _flag(e.get("HD")) and self.opt_flag("hd_group", False):
                favs.append(dict(row, category="HD"))
        return favs + rows, []

    @property
    def no_guide(self) -> bool:
        # An emulator has no key for the guide service; a device that has not
        # answered yet may.
        device = getattr(self, "_device", None)
        return not self.opt_flag("cloud_guide", True) or (
            device is not None and not device.get("DeviceAuth"))

    def _guide(self, progress: Callable[[int], None] | None) -> bytes:
        auth = str(getattr(self, "_device", {}).get("DeviceAuth") or "")
        if not auth or not self.opt_flag("cloud_guide", True):
            return b""
        # The key changes now and then on the device: an app left open for
        # days asks with today's (one request to the tuner per guide read).
        try:
            told = self.get_json("/discover.json")
            fresh = str(told.get("DeviceAuth") or "") if isinstance(told, dict) else ""
        except Exception as e:
            log.debug("hdhomerun: the guide's key not read again (%s)", e)
            fresh = ""
        if fresh:
            auth = fresh
            self._device = dict(self._device, DeviceAuth=fresh)
        events: list[dict] = []
        start = 0
        for step in range(self.GUIDE_STEPS):
            params: dict[str, Any] = {"DeviceAuth": auth}
            if start:
                params["Start"] = str(start)
            try:
                r = self.session.get(GUIDE_API, params=params, timeout=(6.0, 60.0))
                r.raise_for_status()
                js = r.json()
            except Exception as e:
                log.info("hdhomerun: guide step %d failed (%s)", step, e)
                break
            # An answer holds what is on in the few hours it covers. The next
            # one goes on from the last programme that begins in it, whatever
            # the channel: from the last one's end, a long film on one channel
            # left a hole of hours in all the others. Where none begins later,
            # from the first end.
            base = start or int(time.time())
            begins = ends = 0
            for ch in js if isinstance(js, list) else []:
                if not isinstance(ch, dict):
                    continue
                number = str(ch.get("GuideNumber") or "")
                guide = ch.get("Guide")
                for p in guide if isinstance(guide, list) else []:
                    if not isinstance(p, dict):
                        continue
                    s, t = _number(p.get("StartTime")), _number(p.get("EndTime"))
                    if not (number and s and t > s):
                        continue
                    if base < s <= base + self.STEP_MAX:    # a time far off is no step
                        begins = max(begins, s)
                    if base < t <= base + self.STEP_MAX:
                        ends = min(ends or t, t)
                    events.append({"channel": number, "start": s, "stop": t,
                                   "title": clean_text(p.get("Title")),
                                   "subtitle": clean_text(p.get("EpisodeTitle")),
                                   "desc": clean_text(p.get("Synopsis"), True),
                                   "category": ", ".join(clean_text(f) for f in items(p.get("Filter")))})
            if progress:
                progress(min(99, (step + 1) * 100 // self.GUIDE_STEPS))
            start = begins or ends
            if not start:
                break
        return build_xmltv(self.guide_channels(), events) if events else b""


def _flag(value: Any) -> bool:
    return str(value).strip().lower() in ("1", "true", "yes")


# -- discovery on the local network (UDP 65001) -------------------------------

def _tlv(tag: int, value: bytes) -> bytes:
    return bytes([tag, len(value)]) + value


def discover_packet() -> bytes:
    """A discover request for any tuner: type 2, device type and id
    wildcards, the CRC32 of it all little-endian at the end."""
    payload = _tlv(0x01, struct.pack(">I", 0xFFFFFFFF)) + _tlv(0x02, struct.pack(">I", 0xFFFFFFFF))
    body = struct.pack(">HH", 0x0002, len(payload)) + payload
    return body + struct.pack("<I", zlib.crc32(body) & 0xFFFFFFFF)


def parse_reply(data: bytes, ip: str) -> dict | None:
    """A discover reply (type 3) as {"server", "device_id", "kind"}, or None
    - also for one whose tags run past its end. The address it names is
    taken on *ip*, the tuner that answered (providers/device_urls.py)."""
    if len(data) < 8:
        return None
    body, crc = data[:-4], struct.unpack("<I", data[-4:])[0]
    if zlib.crc32(body) & 0xFFFFFFFF != crc:
        return None
    ptype, length = struct.unpack(">HH", body[:4])
    if ptype != 0x0003:
        return None
    tags: dict[int, bytes] = {}
    pos, end = 4, min(len(body), 4 + length)
    while pos + 2 <= end:
        tag, ln = body[pos], body[pos + 1]
        pos += 2
        if ln & 0x80:
            if pos >= end:
                return None
            ln = (ln & 0x7F) | (body[pos] << 7)
            pos += 1
        tags[tag] = body[pos:pos + ln]
        pos += ln
    dev_type = struct.unpack(">I", tags[0x01])[0] if len(tags.get(0x01, b"")) == 4 else 0
    dev_id = tags.get(0x02, b"")
    base = device_urls.on_host(tags.get(0x2A, b"").decode("utf-8", "replace").strip(), ip)
    return {"server": base or f"http://{ip}", "kind": "hdhomerun",
            "device_id": dev_id.hex().upper() if len(dev_id) == 4 else "",
            "storage": dev_type == 5}


def discover(timeout: float = 1.5, target: tuple[str, int] = ("255.255.255.255", DISCOVER_PORT)
             ) -> list[dict]:
    """Every HDHomeRun tuner that answers a broadcast on the local network
    within *timeout* - however many answers keep coming; one that cannot be
    read is passed over, never the end of the search."""
    found: dict[str, dict] = {}
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    except OSError:
        return []
    with s:
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            s.settimeout(timeout)
            s.sendto(discover_packet(), target)
            deadline = time.monotonic() + timeout
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                s.settimeout(left)
                data, (ip, _port) = s.recvfrom(2048)
                try:
                    got = parse_reply(data, ip)
                except (ValueError, IndexError, struct.error):
                    got = None
                if got and not got["storage"]:
                    found.setdefault(got["server"], got)
        except (socket.timeout, TimeoutError):
            pass
        except OSError as e:
            log.debug("hdhomerun: discovery: %s", e)
    return list(found.values())
