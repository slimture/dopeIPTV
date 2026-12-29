"""What a playlist says about one channel beyond its name and its address -
the lines other players read, no Qt.

An M3U playlist made for Kodi, VLC, TiviMate or OTT Navigator carries more
than #EXTINF: the headers a channel's server wants (``#EXTVLCOPT:http-user-
agent=``, ``#KODIPROP:inputstream.adaptive.stream_headers=``, ``#EXTHTTP:{...}``,
Kodi's ``address|User-Agent=...&Referer=...``, ``http-user-agent=`` in
#EXTINF), and how its stream is encrypted (``#KODIPROP:inputstream.adaptive
.license_type`` with ``license_key``, ``drm_legacy`` and ``drm``). A
``Pending`` takes those lines for the next channel and ``build`` makes them one
``Extras``: the headers, a ClearKey stream's keys or its key server, or the
name of a DRM no open player can use (Widevine, PlayReady, FairPlay...).

Everything here is the playlist's word, read as from outside: lines and
values bounded, header names a token, values on one line in Latin-1, never a
header of the request's own framing (``NEVER``), at most ``HEADERS_MAX``
headers and ``KEYS_MAX`` keys a channel, a key 16 bytes in hex or base64url,
JSON no deeper than core/safe_json.py's limit. What does not pass is left
out; nothing here raises."""
from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote

from . import safe_json

#: The longest line of the playlist read for a channel's extras (a ClearKey
#: JSON with a few keys is a few hundred characters).
LINE_MAX = 16 * 1024
#: Headers a channel may have, its user agent and referrer among them.
HEADERS_MAX = 16
#: The longest header value taken.
VALUE_MAX = 2048
#: Keys a channel may have.
KEYS_MAX = 16
#: The longest key server address taken.
ADDRESS_MAX = 2048

_NAME = re.compile(r"[A-Za-z0-9!#$%&'*+.^_`|~-]{1,64}\Z")
#: Headers a playlist never sets: the request's own framing, a proxy's, what
#: would cut a stream short or have it sent packed.
NEVER = frozenset((
    "host", "content-length", "transfer-encoding", "connection", "upgrade", "te",
    "trailer", "keep-alive", "proxy-authorization", "proxy-authenticate",
    "proxy-connection", "expect", "range", "accept-encoding", "content-encoding",
))
#: Headers whose values open something: kept out of a log and never sent to
#: dopeiptv.org (core/stream_extras.py registers them when one is used).
SECRET_WORDS = ("cookie", "authorization", "token", "auth", "key", "session", "secret",
                "password", "signature")

#: The key systems a playlist names, as the app speaks of them: "clearkey" is
#: one it decrypts; every other is a DRM only its owner's licensed module opens.
SYSTEMS = {
    "clearkey": "clearkey",
    "org.w3.clearkey": "clearkey",
    "widevine": "Widevine",
    "com.widevine.alpha": "Widevine",
    "playready": "PlayReady",
    "com.microsoft.playready": "PlayReady",
    "com.microsoft.playready.recommendation": "PlayReady",
    "com.microsoft.playready.hardware": "PlayReady",
    "com.microsoft.playready.software": "PlayReady",
    "fairplay": "FairPlay",
    "com.apple.fps": "FairPlay",
    "com.apple.fps.1_0": "FairPlay",
    "com.apple.streamingkeydelivery": "FairPlay",
    "wiseplay": "WisePlay",
    "com.huawei.wiseplay": "WisePlay",
}
#: What an unknown key system is called.
OTHER_DRM = "DRM"

_HEX32 = re.compile(r"[0-9a-fA-F]{32}\Z")
_PAIR_SPLIT = re.compile(r"[,\s]+")


@dataclass(frozen=True)
class Extras:
    """One channel's extras. *headers*: every header but the user agent and
    the referrer, which the player takes as options of their own; *keys*: (key id
    in lower-case hex or "" for a key without one, key in lower-case hex);
    *license_url* and *license_headers*: a ClearKey key server; *clearkey*:
    the playlist says the stream is ClearKey-encrypted (with or without a key
    the app could use); *protected*: the DRM the stream needs that the app
    cannot use - nothing of it plays here."""

    headers: tuple[tuple[str, str], ...] = ()
    user_agent: str = ""
    referrer: str = ""
    keys: tuple[tuple[str, str], ...] = ()
    license_url: str = ""
    license_headers: tuple[tuple[str, str], ...] = ()
    clearkey: bool = False
    protected: str = ""

    def __bool__(self) -> bool:
        return bool(self.headers or self.user_agent or self.referrer or self.keys
                    or self.license_url or self.clearkey or self.protected)

    @property
    def http(self) -> bool:
        """Whether it changes what is sent with the stream's requests."""
        return bool(self.headers or self.user_agent or self.referrer)

    @property
    def encrypted(self) -> bool:
        """Whether the stream is encrypted, by a key the app may use or not."""
        return bool(self.clearkey or self.keys or self.license_url or self.protected)

    def header_dict(self) -> dict[str, str]:
        """Every header as one dict, the user agent and referrer among them."""
        out = dict(self.headers)
        if self.user_agent:
            out["User-Agent"] = self.user_agent
        if self.referrer:
            out["Referer"] = self.referrer
        return out

    def secrets(self) -> list[str]:
        """What is kept out of a log and from dopeiptv.org: the keys, the
        values of headers that open something, a key server's address."""
        out = [k for _kid, k in self.keys]
        for name, value in (*self.headers, *self.license_headers):
            if any(w in name.lower() for w in SECRET_WORDS):
                out.append(value)
        if self.license_url:
            out.append(self.license_url)
        return out


# -- the parts ----------------------------------------------------------------

def clean_header(name: Any, value: Any) -> tuple[str, str] | None:
    """(name, value) as a header may be sent, or None: a token for its name,
    one Latin-1 line of at most VALUE_MAX for its value, never a header of
    NEVER."""
    n = str(name or "").strip()
    v = str(value or "").strip()
    if not n or not v or not _NAME.match(n) or n.lower() in NEVER or len(v) > VALUE_MAX:
        return None
    if any(ord(c) < 32 and c != "\t" or ord(c) == 127 for c in v):
        return None
    try:
        v.encode("latin-1")
    except UnicodeEncodeError:
        return None
    return n, v


def header_pairs(text: str, sep: str = "&") -> list[tuple[str, str]]:
    """Kodi's ``Name=Value&Name2=Value2`` (each part percent-encoded) as
    clean headers, in order."""
    out: list[tuple[str, str]] = []
    if not text or len(text) > LINE_MAX:
        return out
    for part in text.split(sep):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        got = clean_header(unquote(k), unquote(v))
        if got is not None:
            out.append(got)
        if len(out) >= HEADERS_MAX:
            break
    return out


_PIPE_HEADERS = re.compile(r"[A-Za-z0-9!#$%&'*+.^_`~-]{1,64}=")


def split_address(line: str) -> tuple[str, list[tuple[str, str]]]:
    """(the address, the headers after it) of Kodi's ``address|Name=Value&...``.
    An address whose part after "|" is no header list is left whole."""
    if "|" not in line:
        return line, []
    address, rest = line.split("|", 1)
    if not _PIPE_HEADERS.match(rest):
        return line, []
    return address.strip(), header_pairs(rest)


def _key_hex(text: Any) -> str:
    """A 16-byte key or key id as lower-case hex: from hex (a key id may be
    written as a UUID, with dashes) or base64url; "" when it is neither."""
    t = str(text or "").strip().replace("-", "") if _looks_hex(text) else str(text or "").strip()
    if _HEX32.match(t):
        return t.lower()
    if not t or len(t) > 48:
        return ""
    try:
        raw = base64.urlsafe_b64decode(t + "=" * (-len(t) % 4))
    except (binascii.Error, ValueError):
        return ""
    return raw.hex() if len(raw) == 16 else ""


def _looks_hex(text: Any) -> bool:
    t = str(text or "").strip().replace("-", "")
    return bool(_HEX32.match(t))


def key_pairs(text: str) -> list[tuple[str, str]]:
    """ClearKey's keys as a playlist writes them: ``kid:key`` pairs parted by
    commas (or spaces), a bare key, a JSON key set (``{"keys": [{"kid": ..., "k":
    ...}]}``) or a map of key id to key. (key id or "", key), each 16 bytes."""
    t = (text or "").strip()
    if not t or len(t) > LINE_MAX:
        return []
    if t.startswith("{"):
        return _json_keys(t)
    out: list[tuple[str, str]] = []
    for part in _PAIR_SPLIT.split(t):
        if not part:
            continue
        if ":" in part:
            kid_text, key_text = part.split(":", 1)
            kid, key = _key_hex(kid_text), _key_hex(key_text)
            if kid and key:
                out.append((kid, key))
        else:
            key = _key_hex(part)
            if key:
                out.append(("", key))
        if len(out) >= KEYS_MAX:
            break
    return out


def _json_keys(text: str) -> list[tuple[str, str]]:
    try:
        data = safe_json.loads(text)
    except (ValueError, RecursionError):
        return []
    return keys_from_json(data)


def keys_from_json(data: Any) -> list[tuple[str, str]]:
    """The keys of a JSON key set or of a map of key id to key (hex or
    base64url): what a playlist writes and what a ClearKey key server
    answers."""
    out: list[tuple[str, str]] = []
    if not isinstance(data, dict):
        return out
    entries = data.get("keys")
    if isinstance(entries, list):
        for e in entries[:KEYS_MAX]:
            if not isinstance(e, dict):
                continue
            kid, key = _key_hex(e.get("kid")), _key_hex(e.get("k"))
            if key:
                out.append((kid, key))
        return out
    for kid_text, key_text in list(data.items())[:KEYS_MAX]:
        if not isinstance(key_text, str):
            continue
        kid, key = _key_hex(kid_text), _key_hex(key_text)
        if kid and key:
            out.append((kid, key))
    return out


def system_of(text: Any) -> str:
    """A key system's name as the app says it: "clearkey", a DRM's own name,
    OTHER_DRM for one not known, "" for none."""
    t = str(text or "").strip().lower()
    if not t:
        return ""
    return SYSTEMS.get(t, OTHER_DRM)


def clean_address(text: Any) -> str:
    """A key server's address: http(s), one line, at most ADDRESS_MAX."""
    t = str(text or "").strip()
    if (not t or len(t) > ADDRESS_MAX or any(ord(c) < 33 for c in t)
            or not t.lower().startswith(("http://", "https://"))):
        return ""
    return t


# -- one channel's lines ------------------------------------------------------

class Pending:
    """The extras the lines before a channel's address say, until that
    address comes (``address``, then ``build``). A later line of the same
    kind wins over an earlier one; a header of the same name too."""

    def __init__(self) -> None:
        self._headers: dict[str, tuple[str, str]] = {}
        self._system = ""
        self._license = ""
        self._legacy = ""
        self._drm: Any = None

    def _reset(self) -> None:
        self._headers = {}
        self._system = self._license = self._legacy = ""
        self._drm = None

    def _header(self, name: str, value: str) -> None:
        got = clean_header(name, value)
        if got is None:
            return
        key = got[0].lower()
        if key not in self._headers and len(self._headers) >= HEADERS_MAX:
            return
        self._headers[key] = got

    def line(self, line: str) -> bool:
        """Take a #EXTVLCOPT, #KODIPROP or #EXTHTTP line; whether it was one."""
        if len(line) > LINE_MAX:
            return line.upper().startswith(("#EXTVLCOPT", "#KODIPROP", "#EXTHTTP"))
        head, _, rest = line.partition(":")
        word = head.strip().upper()
        if word == "#EXTVLCOPT":
            self._vlcopt(rest)
            return True
        if word == "#KODIPROP":
            self._kodiprop(rest)
            return True
        if word == "#EXTHTTP":
            self._exthttp(rest)
            return True
        return False

    def _vlcopt(self, rest: str) -> None:
        name, _, value = rest.partition("=")
        name = name.strip().lower()
        if name == "http-user-agent":
            self._header("User-Agent", value)
        elif name in ("http-referrer", "http-referer"):
            self._header("Referer", value)
        elif name == "http-origin":
            self._header("Origin", value)
        elif name == "http-cookie":
            self._header("Cookie", value)

    def _kodiprop(self, rest: str) -> None:
        name, _, value = rest.partition("=")
        name = name.strip().lower()
        value = value.strip()
        if name in ("inputstream.adaptive.stream_headers", "inputstream.adaptive.manifest_headers",
                    "inputstream.adaptive.common_headers"):
            for k, v in header_pairs(value):
                self._header(k, v)
        elif name == "inputstream.adaptive.license_type":
            self._system = system_of(value)
        elif name == "inputstream.adaptive.license_key":
            self._license = value
        elif name == "inputstream.adaptive.drm_legacy":
            self._legacy = value
        elif name == "inputstream.adaptive.drm":
            try:
                self._drm = safe_json.loads(value)
            except (ValueError, RecursionError):
                self._drm = None

    def _exthttp(self, rest: str) -> None:
        try:
            data = safe_json.loads(rest.strip())
        except (ValueError, RecursionError):
            return
        if not isinstance(data, dict):
            return
        for k, v in list(data.items())[:HEADERS_MAX]:
            if isinstance(k, str) and isinstance(v, str):
                self._header(k, v)

    def attrs(self, attrs: dict[str, str]) -> None:
        """#EXTINF's own header attributes."""
        ua = attrs.get("http-user-agent") or attrs.get("user-agent")
        if ua:
            self._header("User-Agent", ua)
        ref = attrs.get("http-referrer") or attrs.get("http-referer")
        if ref:
            self._header("Referer", ref)

    def address(self, line: str) -> str:
        """The channel's address without Kodi's headers after "|" - those
        taken among its own."""
        address, pairs = split_address(line)
        for k, v in pairs:
            self._header(k, v)
        return address

    # -- what it comes to -----------------------------------------------------

    def _from_drm(self) -> tuple[str, list[tuple[str, str]], str, list[tuple[str, str]]]:
        """(system, keys, key server, its headers) from inputstream.adaptive.drm's
        JSON: ClearKey first where it is offered beside another DRM."""
        data = self._drm
        if not isinstance(data, dict):
            return "", [], "", []
        names = [k for k in list(data)[:8] if isinstance(k, str)]
        for name in names:
            if system_of(name) != "clearkey":
                continue
            conf = data.get(name)
            lic = conf.get("license") if isinstance(conf, dict) else None
            if not isinstance(lic, dict):
                return "clearkey", [], "", []
            keys = keys_from_json(lic.get("keyids")) if isinstance(lic.get("keyids"), dict) else []
            url = clean_address(lic.get("server_url"))
            hdrs = header_pairs(str(lic.get("req_headers") or "")) if url else []
            return "clearkey", keys, url, hdrs
        return (system_of(names[0]) if names else ""), [], "", []

    def _from_legacy(self) -> tuple[str, list[tuple[str, str]], str, list[tuple[str, str]]]:
        """(system, keys, key server, its headers) from drm_legacy's
        ``system|keys or address|headers``."""
        parts = self._legacy.split("|")
        system = system_of(parts[0]) if parts else ""
        data = parts[1].strip() if len(parts) > 1 else ""
        hdrs = header_pairs(parts[2]) if len(parts) > 2 else []
        if system != "clearkey":
            return system, [], "", []
        url = clean_address(data)
        return system, ([] if url else key_pairs(data)), url, hdrs if url else []

    def _from_license(self) -> tuple[str, list[tuple[str, str]], str, list[tuple[str, str]]]:
        """(system, keys, key server, its headers) from license_type with
        license_key - keys, a key set, or a server's ``address|headers|...``."""
        system = self._system
        if system != "clearkey":
            return system, [], "", []
        data = self._license
        parts = data.split("|")
        url = clean_address(parts[0])
        if url:
            hdrs = header_pairs(parts[1]) if len(parts) > 1 else []
            return system, [], url, hdrs
        return system, key_pairs(data), "", []

    def build(self) -> Extras | None:
        """These lines as one Extras, or None when they say nothing; the
        lines are forgotten (the next channel starts afresh)."""
        system, url = "", ""
        keys: list[tuple[str, str]] = []
        lic_headers: list[tuple[str, str]] = []
        for found in (self._from_drm(), self._from_legacy(), self._from_license()):
            if found[0]:
                system, keys, url, lic_headers = found
                break
        hdrs = dict(self._headers)
        self._reset()                   # the next channel starts with nothing
        ua = hdrs.pop("user-agent", ("", ""))[1]
        ref = hdrs.pop("referer", ("", ""))[1]
        clearkey = system == "clearkey"
        out = Extras(
            headers=tuple(hdrs.values()),
            user_agent=ua,
            referrer=ref,
            keys=tuple(dict.fromkeys(keys)) if clearkey else (),
            license_url=url if clearkey else "",
            license_headers=tuple(lic_headers) if clearkey else (),
            clearkey=clearkey,
            protected="" if clearkey else system,
        )
        return out if out else None
