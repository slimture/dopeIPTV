"""The one way out for the programs the app starts on a provider's stream:
a small HTTP proxy on this computer that ffmpeg and mpv are pointed at - a
recorder, a cast's converter, server mode's HLS copy in their environment
(``child_env``: http_proxy, which only this user can read; ``hand_over``),
the in-app player in its http-proxy option (``player_proxy``: every http(s)
stream of a source on the internet, Nerd or not). Three things it does.

**Where a connection may land** (``Policy``). FFmpeg and mpv fetch an HLS
playlist's segments, its keys and the redirects they meet themselves, so a
playlist the provider wrote could send them to this computer's own services,
a link-local host (a cloud's metadata service, the router's own address) or
a device at home. Every connection the bridge opens - a CONNECT tunnel, a
plain http request, each hop of a redirect the client follows, an alias's
server - is judged by its host as written first (no lookup),
then by where the connected socket landed, before a byte is sent: a name
whose answer changes between the two (DNS rebinding) is caught there. By
where the stream's source is (core/stream_address.py):

- a source on the internet: never this computer, never link-local or a
  metadata service, never the home network - except the stream's own server
  (``Policy.entry``: the host and port of the address core/stream_address.py
  let play - AceStream's engine on 127.0.0.1:6878, udpxy at home, a home
  device the source's ``home_addresses`` lets in, a public name the home's
  own DNS answers with a home address), the names the person gave
  (dest_guard.note_own) and Plex's ``.plex.direct``; with the source's
  ``home_addresses`` on, the home network too;
- a source of the home network, or a playlist file: core/dest_guard.py's
  rule - this computer only by a name that says so, link-local only by a
  link-local or home name, a metadata service only by its address, a name a
  source on the internet named for its pictures never at home.

A refusal is a 502 to the client, said in the log once per host and reason.

**An address that names nothing of the real one** (``Bridge.alias``). Every
account on a Linux computer reads a program's arguments (/proc/<pid>/cmdline),
and an Xtream address there is its login. A recorder that must read an
address itself - an HLS playlist, segment by segment - is handed an alias,
http://<192-bit token>.stream.invalid/~/~/~/~.m3u8: a host that resolves
nowhere, so it works only through the bridge. Its path has the real one's
shape - each folder a "~", the last part "~" with its extension - and a
request to it is mapped back by position (``real_target``): a "~" at place i
is the real folder i, the alias's own last part the real last part, the rest
as it came. So a playlist's relative addresses ("seg_1.ts", "../key.bin",
"/hls/x.ts") resolve exactly as they would against the real address. A
feature may ask one thing more of an alias (its *pick*,
core/manifest_pick.py): the manifest at the alias's own
address, as its server sent it, with one picture quality, where ffmpeg
would otherwise fetch every quality - an encrypted stream read through a
private list (FFmpeg's concat reader passes on nothing of what goes
unused), a recording or server mode's copy of an adaptive channel (each
variant's sound in its own segments, or every picture copied). Only that
one answer, a 200 of at most ``PICK_MAX`` bytes that is not compressed
(asked for so) and begins as a manifest does; every other answer - a TS
channel's own bytes at once -, and every segment, as it came. The real query goes only with the alias's own path
(a resolved relative address carries its own). The bridge sends the
source's login from the address (basic at once, digest when the server asks
for it, as core/http_login.py), and for an https address makes the TLS
connection itself, with the stream's own trust: checked as the player
checks it (core/nerd.checks_certificate - certifi's authorities, the name),
by the pin where the route pins that host, and otherwise - a server at
home, a source the person let play unchecked - not checked, exactly the
trust the recorder had when it read the address itself.

**What a playlist names in full** (``_host_alias``, core/hls_rewrite.py,
core/dash_rewrite.py). An address an alias's HLS playlist or DASH manifest
writes out whole - a segment, a key, a
variant, on a CDN or on the stream's own server - and a redirect's
Location would have the program reach that host itself, through a tunnel
whose TLS it makes and checks itself: ffmpeg reading an alias takes no TLS
option (FFmpeg 6 then checks nothing), and a pinned host is never
tunnelled to. So each such answer (a 200, or a 206 that holds it all: what
FFmpeg's "bytes=0-" gets) is read whole within ``PICK_MAX`` and handed on
with every absolute http(s) address as a host's alias - every path passed
through as asked (``Alias.whole``), one per stream, scheme, host and port
however many segments a live stream asks for, at most ``HOSTS_MAX``,
forgotten with the stream's alias. The bridge then makes that connection,
judged where it lands as any (``Policy``), with that host's own trust - the
pin where the route pins it, else as the player would check it - and to a
host other than the stream's own only the source's headers that open
nothing (``SAFE_HEADERS``: as a tunnel there had them). What it cannot
rewrite - compressed, too large, neither an HLS playlist nor an MPD it reads
- goes on as it came, and the client reaches what it names as before but
through a bridge handed to a program that checks no certificate itself
(*sealed*), which refuses the tunnel. A relative redirect goes back
as it came; the client follows it through the bridge, judged as any
connection.

**A source's route** (Nerd, core/net_route.py): its own DNS, its IP version
and a pinned certificate. Through a proxy, ffmpeg asks for an https stream
with CONNECT host:port and makes the TLS connection itself, through the
tunnel: the server name it sends (SNI), its Host header and its certificate
check stay the stream's own, and only the lookup and the TCP connection are
made here, as the route says. That is why this is a proxy and not the
address with the IP put in: ffmpeg's TLS takes the server name from the
address, so with an IP there it sends none, and a server that picks its
certificate (or its site) by name - most behind a CDN - refuses. A plain
http stream comes as an absolute address (GET http://...); it goes on in
the form a server expects, with Connection: close, so that each request is
looked up for its own host (an HLS playlist's segments are often on another,
a panel redirects to its load balancer). Without a route the bridge connects
as the system does - it is there for the guard.

**One request at a time** (``relay``). A client that keeps its connection
to the bridge and asks again on it - FFmpeg does, for an HLS stream's
segments - has each further request read as the first was: its key
checked, judged, its headers made the server's and sent on a connection of
its own. Nothing the client sends past a request's body goes on as it
came, so neither the bridge's key nor an alias's token ever reaches a
server; a body the bridge cannot tell the end of (in chunks) is refused
(``body_length``). Only a tunnel (CONNECT) is a pipe.

**Through the person's own proxy** (Nerd's, ``upstream``): every connection
goes through it - a tunnel (CONNECT) for https and for what the client
tunnels, the absolute address for plain http, the proxy's login sent with
each - and there the proxy connects: what is judged is the address as
written (dest_guard's rule for a proxied connection too). An http proxy
only; another (socks) is none the bridge can take - nor FFmpeg, which
connects itself past one (``effective_proxy``). With none of Nerd's, the
environment's http_proxy, as FFmpeg itself takes it (``system_proxy``).

**A source's own headers** (Nerd's, ``headers``): the bridge adds them to
every request it can read - one to an alias, which it makes itself, and a
plain http one - in place of the client's of the same name. An https hop to
another host is a tunnel the bridge cannot look into: there only the headers
that open nothing (``SAFE_HEADERS``) go, in the program's own arguments
(``split_headers``); the rest are left out of such a hop, said once in the
log. No header that may hold a token stands in a program's arguments.

A pinned certificate cannot be read inside a tunnel (TLS 1.3 sends it
encrypted), and a check on a connection of the bridge's own says nothing of
the next one: whoever stands on the way can let the first through to the
real server and answer the tunnel with a certificate of their own. So a
pinned host is never tunnelled to. The player and the recorder read it
through an alias (checks_pin): the bridge makes the TLS connection itself
and compares the fingerprint on that very connection, each time
(``_upstream``) - its HLS playlists' and redirects' addresses that name it
in full too (above). A CONNECT to a pinned host and port - an address that
names it in full anywhere else, a DASH manifest's - is refused, said once.
Every other https host such a stream reaches by a tunnel is one whose TLS
the player or the recorder makes and checks itself, against the
authorities, as for any stream (core/nerd.py ``_apply_tls``).

Only this computer connects (127.0.0.1), each route and policy has a bridge
of its own on a port of its own, and what is not a proxy's request (a web
page's GET /...) is refused.

And only the app's own player and recorder use it. A port on 127.0.0.1 is
every program's on this computer, and every account's: without a key the
bridge was an open proxy for all of them - out onto the network as this
person, through their route. Each bridge makes a key as it starts (kept in
memory, gone with the app) and is handed out as the proxy's login, in its
address (``Bridge.address``: http://dopeiptv:<key>@127.0.0.1:<port>), which
is how mpv and ffmpeg take a proxy's login. A request without it gets 407
and nothing else: no lookup, no connection. ffmpeg (and so mpv) sends a
proxy's login only once the proxy has asked for it, so each of its
connections is asked once - a round trip on this computer - before it goes
through.

While offline mode is on (core/offline.py) no connection the bridge opens
reaches the internet - the stream's own server, a segment, a redirect's
hop, the person's proxy: judged as written and again by the socket's peer
before a byte is sent (``_offline``, ``_to_proxy``), a refusal a 502.
"""

from __future__ import annotations

import base64
import hmac
import os
import secrets
import selectors
import socket
import ssl
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from typing import Any
from urllib.parse import quote, unquote, urlsplit, urlunsplit

from . import (cert_pin, dash_rewrite, dest_guard, doh, hls_rewrite, net_route, offline,
               player_exec, stream_address)
from .connections import StreamReader
from .log import log
from .net_route import Route

CONNECT_TIMEOUT = 10.0
HEAD_MAX = 64 * 1024
#: Connections a bridge serves at once - the player's and the recorder's
#: need a handful. One more is closed before a thread is made for it: a
#: program of another account on this computer that opens thousands gets
#: nothing but closed sockets.
MAX_SERVING = 64
#: Names looked up before they are asked of the person's proxy
#: (Bridge._proxied), at most this many kept per bridge.
_PROXIED_SEEN_MAX = 512
#: A connection that has not sent its request with the key by then is let go.
HEAD_TIMEOUT = 10.0
#: How long the server an alias stands for may take to answer a request's
#: head (a login's challenge is read there).
ANSWER_TIMEOUT = 20.0
#: The largest manifest a pick is made from (core/manifest_pick.MAX_BYTES);
#: a larger one is handed on as it came.
PICK_MAX = 2 * 1024 * 1024
_HOP = (b"proxy-connection", b"proxy-authorization", b"connection", b"keep-alive")
#: The name in the bridge's login; its key is the password (Bridge.secret).
USER = "dopeiptv"
_CHALLENGE = (b"HTTP/1.1 407 Proxy Authentication Required\r\n"
              b'Proxy-Authenticate: Basic realm="dopeIPTV"\r\n'
              b"Content-Length: 0\r\nConnection: close\r\n\r\n")

#: An alias's host ends so: .invalid resolves nowhere (RFC 6761), so the
#: address works through the bridge alone.
ALIAS_HOST = ".stream.invalid"
#: Aliases a bridge keeps; past them the one used longest ago is forgotten.
MAX_ALIASES = 256
#: The hosts a stream's playlists and redirects may name in full that the
#: bridge reads for it under an alias each (Bridge._host_alias); past them
#: an address goes on as it came.
HOSTS_MAX = 16
#: A host no playlist of the stream's has named and nothing has read for so
#: long gives its place to a new one: a live stream moves from server to
#: server over the hours. Longer than any live playlist keeps a segment.
HOST_IDLE_S = 600.0
#: How an alias's https server is trusted: as the player checks it, by the
#: route's pin, or - where the player and recorder would not check either -
#: not checked.
CHECKED, PINNED, UNCHECKED = "checked", "pinned", "unchecked"
#: How an alias's path stands for a folder of the real one.
_PLACE = "~"
_PLACES = ("~", "%7E", "%7e")
#: Each refusal of where a connection would land is said once per host and
#: reason; at most this many kept.
_SAID_MAX = 256
#: Headers that open nothing - a program may be handed them in its arguments
#: (split_headers). Any other (Authorization, Cookie, a token of the
#: provider's own name) only ever goes through the bridge.
SAFE_HEADERS = frozenset((
    "referer", "origin", "accept", "accept-language", "accept-encoding", "cache-control",
    "pragma", "dnt", "x-requested-with", "icy-metadata", "upgrade-insecure-requests",
    "sec-fetch-dest", "sec-fetch-mode", "sec-fetch-site", "sec-ch-ua", "sec-ch-ua-mobile",
    "sec-ch-ua-platform"))
#: What a header of the source's own may never replace: the request's own
#: framing and the proxy's.
_NOT_ADDED = frozenset((b"host", b"connection", b"keep-alive", b"content-length",
                        b"transfer-encoding", b"te", b"trailer", b"upgrade",
                        b"proxy-connection", b"proxy-authorization"))


class Refused(Exception):
    pass


class Guarded(Refused):
    """A connection the policy does not let land where it would: *why* is
    dest_guard's word for the place (this computer, a link-local host, the
    home network)."""

    def __init__(self, host: str, port: int, why: str, internet: bool) -> None:
        self.host, self.port, self.why, self.internet = host, port, why, internet
        whose = "a source on the internet's stream" if internet else "a stream"
        super().__init__(f"{whose} may not reach {why} ({_shown(host)}:{port})")


def _shown(host: str) -> str:
    return f"[{host}]" if ":" in host else host


def _name(host: str) -> str:
    return str(host or "").strip().strip("[]").rstrip(".").lower()


def place_of(address: str) -> str:
    """Where a connected peer is: dest_guard.ip_kind's THIS_COMPUTER,
    LINK_LOCAL, HOME or "" for the internet. (The tests stand their loopback
    servers in for the internet or the home network here - the policy itself
    is the same.)"""
    return dest_guard.ip_kind(address)


def _metadata(address: str) -> bool:
    return stream_address._ip(address) in dest_guard._METADATA


def _given(host: str) -> bool:
    """A name the person gave themselves (a source's own server, its backup
    addresses: dest_guard.note_own) or Plex's for a server at home."""
    name = _name(host)
    if not name:
        return False
    if name.endswith(dest_guard._HOME_BY_DESIGN):
        return True
    with dest_guard._NAMES_LOCK:
        return name in dest_guard._OWN


@dataclass(frozen=True)
class Policy:
    """Where a bridge's connections may land (the module's docstring):
    *internet* - the stream's source is on the internet; *home_ok* - its
    ``home_addresses`` lets it into the home network; *entry* - the host
    (lower case, no brackets) and port of the stream itself, which the
    address's own judgement let play."""

    internet: bool = False
    home_ok: bool = False
    entry: tuple[str, int] | None = None

    def is_entry(self, host: str, port: int) -> bool:
        return self.entry is not None and self.entry == (_name(host), int(port))

    def written(self, host: str, port: int) -> str:
        """Why *host*:*port* is not to be connected to, by the host as
        written - "" when it may be tried."""
        if not self.internet or self.is_entry(host, port):
            return ""
        said = dest_guard.named_kind(host)
        if said in (dest_guard.THIS_COMPUTER, dest_guard.LINK_LOCAL):
            return said
        if said == dest_guard.HOME and not self.home_ok and not _given(host):
            return said
        return ""

    def landed(self, host: str, port: int, peer: str) -> str:
        """Why a connection to *host*:*port* that reached *peer* may not be
        used - "" when it may (dest_guard.peer_refusal's rule, and for a
        source on the internet no home device by a public name)."""
        kind = place_of(peer)
        said = dest_guard.named_kind(host)
        entry = self.is_entry(host, port)
        if kind == dest_guard.THIS_COMPUTER and said != dest_guard.THIS_COMPUTER:
            return kind
        if kind == dest_guard.LINK_LOCAL and said not in (dest_guard.LINK_LOCAL, dest_guard.HOME):
            return kind
        if kind == dest_guard.LINK_LOCAL and _metadata(peer) and said != dest_guard.LINK_LOCAL:
            return kind             # a cloud's metadata service, never by a home name
        if kind == dest_guard.HOME and said == "" and not entry:
            if dest_guard._outside_name(host):
                return kind
            if self.internet and not self.home_ok and not _given(host):
                return kind
        return ""

    def describe(self) -> str:
        whose = "a source on the internet" if self.internet else "the home network or a file"
        more = ", its home addresses let in" if self.home_ok else ""
        entry = f", the stream on {_shown(self.entry[0])}:{self.entry[1]}" if self.entry else ""
        return whose + more + entry


HOME_POLICY = Policy()


def entry_of(url: str) -> tuple[str, int] | None:
    """(host, port) of an http(s) address as written - the stream's own
    server for its policy."""
    where = net_route.url_host(url)
    if where is None:
        return None
    return _name(where[1]), where[2]


def _source_on_internet(kind: str, server: str, options: dict) -> bool:
    """providers/client._on_internet: a source is the home network's only
    when every address it is read from is - its own and its backup ones."""
    from . import mirrors
    found = [server]
    if kind in mirrors.KINDS and options.get(mirrors.KEY):
        try:
            found += mirrors.parse(options.get(mirrors.KEY), kind)
        except Exception:
            return True
    return any(stream_address.on_internet(a) for a in found)


def source_place(source: dict | None, url: str) -> tuple[bool, bool]:
    """(whether its addresses come over the network, whether from the
    internet) for a stream of *source* (its options, kind and - in
    make_client's form - its server, ``_server``) at *url*: a playlist file
    on this computer's neither. A source that does not say where its server
    is (nerd.source()'s form) is judged by where the stream is."""
    src = source if isinstance(source, dict) else {}
    kind = str(src.get("_kind") or "")
    server = src.get("_server")
    if isinstance(server, str) and server.strip():
        remote = kind != "m3u" or server.strip().lower().startswith(("http://", "https://"))
        return remote, remote and _source_on_internet(kind, server, src)
    return True, stream_address.on_internet(url)


def policy_for(source: dict | None, url: str) -> Policy:
    """The policy for a stream of *source* at *url* (source_place)."""
    src = source if isinstance(source, dict) else {}
    return Policy(internet=source_place(src, url)[1], home_ok=stream_address.home_allowed(src),
                  entry=entry_of(url))


# -- an alias's address ------------------------------------------------------------

def _without_dots(path: str) -> str:
    """*path* with its "." and ".." parts taken out, as a client resolving
    a relative address does (RFC 3986, 5.2.4)."""
    out: list[str] = []
    parts = path.split("/")
    for i, part in enumerate(parts):
        if part == ".":
            if i == len(parts) - 1:
                out.append("")
            continue
        if part == "..":
            if len(out) > 1:
                out.pop()
            if i == len(parts) - 1:
                out.append("")
            continue
        out.append(part)
    text = "/".join(out)
    return text if text.startswith("/") else "/" + text


def _neutral(last: str) -> str:
    """An alias's last part for the real one *last*: "~" and its extension
    (a short one of letters and digits), which the recorder may tell the
    format by - nothing else of it."""
    stem, dot, ext = last.rpartition(".")
    if dot and stem and 1 <= len(ext) <= 5 and ext.isascii() and ext.isalnum():
        return f"{_PLACE}.{ext.lower()}"
    return _PLACE


@dataclass(frozen=True)
class Alias:
    """What an alias stands for (``Bridge.alias``) - shown without what may
    hold a login (its repr, in a traceback or a test's words)."""

    token: str = field(repr=False)
    scheme: str
    host: str               # lower case, no brackets
    port: int
    netloc: str             # the Host header's: host and a port it named
    dirs: tuple[str, ...] = field(repr=False)   # the real path's folders, as written
    last: str = field(repr=False)               # its last part
    neutral: str = ""                           # the alias's last part
    query: str = field(default="", repr=False)
    user: str | None = field(default=None, repr=False)
    password: str = field(default="", repr=False)
    trust: str = CHECKED
    pin: str | None = None
    #: The manifest at its own address with one picture (module docstring).
    pick: Any = field(default=None, repr=False, compare=False)
    #: A host's alias (Bridge._host_alias): every path passed through as it
    #: is asked, for the absolute addresses a stream's playlists name.
    whole: bool = False
    #: Whose stream it is (core/nerd.source()'s form): another host's trust
    #: is decided by it.
    source: Any = field(default=None, repr=False, compare=False)
    #: The stream's own alias a host's alias was made for ("" for that one),
    #: and whether the host is another than that stream's own server.
    root: str = field(default="", repr=False)
    foreign: bool = False
    #: A host's alias: the host and port of the stream's own server - what
    #: every alias made from it is foreign against, however deep.
    home: tuple[str, int] | None = field(default=None, repr=False)

    @property
    def path(self) -> str:
        return "/" + "/".join([_PLACE] * len(self.dirs) + [self.neutral])

    @property
    def address(self) -> str:
        return f"http://{self.token}{ALIAS_HOST}{self.path}"


#: What stays as it is when a real address's path or query is written for a
#: request line: printable ASCII; the rest (a non-ASCII name, a space) as
#: UTF-8 in %XX, as a browser sends it.
_KEPT = "".join(chr(c) for c in range(33, 127))


def _ascii(text: str) -> str:
    return quote(text, safe=_KEPT)


def make_alias(url: str, token: str, trust: str = CHECKED, pin: str | None = None,
               pick: Any = None) -> Alias:
    """The alias *token* stands for at *url* (http or https, a host); *pick*:
    what its manifest is handed on through (Alias.pick)."""
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    port = parts.port
    if scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("an alias is for an http(s) address")
    host = _name(parts.hostname)
    shown = host.encode("idna").decode("ascii") if not host.isascii() else host
    shown = f"[{shown}]" if ":" in shown else shown
    netloc = shown + (f":{port}" if port else "")
    path = _ascii(parts.path or "/")
    segs = (path[1:] if path.startswith("/") else path).split("/")
    user = unquote(parts.username) if parts.username is not None else None
    return Alias(token=token, scheme=scheme, host=host,
                 port=port or (443 if scheme == "https" else 80), netloc=netloc,
                 dirs=tuple(segs[:-1]), last=segs[-1], neutral=_neutral(segs[-1]),
                 query=_ascii(parts.query), user=user, password=unquote(parts.password or ""),
                 trust=trust, pin=pin, pick=pick)


def real_target(alias: Alias, path: str, query: str = "") -> str:
    """The request's target on the real server ("/live/u/p/seg.ts?x") for a
    request to *alias* at *path* and *query*: mapped by position (the
    module's docstring), the real query only on the alias's own path; a
    host's alias (*whole*) every path and query as asked."""
    path = _without_dots(path or "/")
    if alias.whole:
        return path + (f"?{query}" if query else "")
    own = path == alias.path and not query
    parts = path[1:].split("/")
    n, last = len(alias.dirs), len(parts) - 1
    out: list[str] = []
    for i, seg in enumerate(parts):
        if i < n and seg in _PLACES:
            out.append(alias.dirs[i])
        elif i == n == last and seg == alias.neutral:
            out.append(alias.last)
        else:
            out.append(seg)
    q = alias.query if own else query
    return "/" + "/".join(out) + (f"?{q}" if q else "")


def _basic(user: str, password: str) -> bytes:
    word = f"{user}:{password}"
    try:
        raw = word.encode("latin-1")
    except UnicodeEncodeError:
        raw = word.encode("utf-8")
    return b"Basic " + base64.b64encode(raw)


Headers = tuple[tuple[str, str], ...]


def header_lines(headers: dict[str, str] | Headers | None) -> Headers:
    """*headers* as a bridge adds them: names and values on one line each,
    none of the request's own framing (_NOT_ADDED), none with a line break."""
    items = headers.items() if isinstance(headers, dict) else (headers or ())
    out: list[tuple[str, str]] = []
    for name, value in items:
        k, v = str(name or "").strip(), str(value or "").strip()
        if (not k or not v or any(c in k + v for c in "\r\n\x00") or ":" in k
                or k.lower().encode("latin-1", "replace") in _NOT_ADDED):
            continue
        try:
            (k + v).encode("latin-1")
        except UnicodeEncodeError:
            continue
        out.append((k, v))
    return tuple(out)


def with_headers(fields: bytes, headers: Headers) -> bytes:
    """A request's header *fields* with *headers* in place of the client's
    of the same names."""
    if not headers:
        return fields
    names = {k.lower().encode("latin-1") for k, _v in headers}
    kept = [raw for raw in fields.split(b"\r\n")
            if raw and raw.split(b":", 1)[0].strip().lower() not in names]
    kept += [f"{k}: {v}".encode("latin-1") for k, v in headers]
    return b"\r\n".join(kept)


def split_headers(headers: dict[str, str] | None) -> tuple[dict[str, str], list[str]]:
    """(the headers a program may be handed in its arguments, the names of
    the rest): only SAFE_HEADERS, and only with a value that holds no login
    (a Referer with a token in its query is not one)."""
    from .player_exec import carries_login
    safe: dict[str, str] = {}
    held: list[str] = []
    for k, v in (headers or {}).items():
        if k.strip().lower() in SAFE_HEADERS and not carries_login(v):
            safe[k] = v
        else:
            held.append(k)
    return safe, held


def alias_head(method: str, target: str, version: str, fields: bytes, alias: Alias,
               authorization: bytes | None = None, headers: Headers = ()) -> bytes:
    """The request to the real server for a client's request to *alias*:
    *target* on its first line, the proxy's own headers and the Host left
    out, the real Host, the source's own *headers* (with_headers), its login
    (*authorization*, else basic from the address), Connection: close."""
    out = [f"{method} {target} {version}".encode("latin-1")]
    login = authorization
    if login is None and alias.user is not None:
        login = _basic(alias.user, alias.password)
    for raw in with_headers(fields, headers).split(b"\r\n"):
        name = raw.split(b":", 1)[0].strip().lower()
        if (not raw or name in _HOP or name == b"host"
                or (login is not None and name == b"authorization")):
            continue
        out.append(raw)
    out.append(b"Host: " + alias.netloc.encode("ascii"))
    if login is not None:
        out.append(b"Authorization: " + login)
    out.append(b"Connection: close")
    return b"\r\n".join(out) + b"\r\n\r\n"


def _digest_challenge(head: bytes) -> str:
    """A 401's Digest challenge (the words after "Digest"), "" without one."""
    line, _sep, fields = head.partition(b"\r\n")
    status = line.split(b" ", 2)
    if len(status) < 2 or status[1] != b"401":
        return ""
    for raw in fields.split(b"\r\n"):
        name, sep, value = raw.partition(b":")
        if sep and name.strip().lower() == b"www-authenticate":
            text = value.decode("latin-1").strip()
            if text[:7].lower() == "digest ":
                return text[7:]
    return ""


def _digest(alias: Alias, challenge: str, method: str, target: str) -> bytes | None:
    """The Authorization for a Digest *challenge*, as requests answers it
    (core/http_login.py's way) - None when it cannot be answered."""
    try:
        from requests.auth import HTTPDigestAuth
        from requests.utils import parse_dict_header
        auth = HTTPDigestAuth(alias.user or "", alias.password)
        auth.init_per_thread_state()
        auth._thread_local.chal = parse_dict_header(challenge)
        made = auth.build_digest_header(method, f"{alias.scheme}://{alias.netloc}{target}")
    except Exception as e:
        log.debug("net bridge: a digest login not answered: %s", e)
        return None
    return made.encode("latin-1") if made else None


# -- moving bytes -------------------------------------------------------------------

def _read_head(sock: socket.socket, within: float | None = None,
               buffered: bytes = b"") -> tuple[bytes, bytes] | None:
    """A request's head, read in *within* seconds at most in all (a sender
    that trickles a byte at a time is let go too); *buffered*: what of it
    was read already."""
    buf = buffered
    deadline = None if within is None else time.monotonic() + within
    while b"\r\n\r\n" not in buf:
        if len(buf) > HEAD_MAX:
            return None
        if deadline is not None:
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            sock.settimeout(left)
        data = sock.recv(8192)
        if not data:
            return None
        buf += data
    head, _sep, rest = buf.partition(b"\r\n\r\n")
    return head, rest


def body_length(fields: bytes) -> int:
    """The length of a request's body by its headers (0 for none). Refused
    for a body the bridge cannot tell the end of - in chunks, or a length
    that is no number or not one alone: what follows the body on the
    connection is the next request, read as one (``relay``)."""
    found: set[bytes] = set()
    for raw in fields.split(b"\r\n"):
        name, sep, value = raw.partition(b":")
        if not sep:
            continue
        name = name.strip().lower()
        if name == b"transfer-encoding":
            raise Refused("a request's body in chunks")
        if name == b"content-length":
            found.add(value.strip())
    if not found:
        return 0
    if len(found) > 1 or _length_of(next(iter(found))) is None:
        raise Refused("a request's length that cannot be read")
    return _length_of(next(iter(found))) or 0


def proxy_login(fields: bytes) -> bytes:
    """What a request's headers give as the proxy's login: the word after
    ``Proxy-Authorization: Basic`` (b"" for none, or another scheme)."""
    for raw in fields.split(b"\r\n"):
        name, sep, value = raw.partition(b":")
        if sep and name.strip().lower() == b"proxy-authorization":
            scheme, _sp, word = value.strip().partition(b" ")
            return word.strip() if scheme.lower() == b"basic" else b""
    return b""


#: What a pick asks for itself (``_identity``): the whole manifest, its own
#: bytes - never a part, never compressed.
_PICK_DROPS = (b"accept-encoding", b"range", b"if-range")


def _whole_asked(fields: bytes) -> bool:
    """Whether a request asks for its answer from the first byte on - no
    Range, or FFmpeg's own "bytes=0-" -, so the whole of it, picked from,
    stands in for it (Alias.pick)."""
    for raw in fields.split(b"\r\n"):
        name, sep, value = raw.partition(b":")
        if sep and name.strip().lower() == b"range":
            return value.strip().lower().replace(b" ", b"") == b"bytes=0-"
    return True


def _identity(fields: bytes) -> bytes:
    """A request's headers asking for its whole answer, uncompressed: a pick
    reads the manifest's own bytes (Alias.pick) - a server that honours
    FFmpeg's "Range: bytes=0-" sends a part (206) otherwise."""
    kept = [raw for raw in fields.split(b"\r\n")
            if raw and raw.split(b":", 1)[0].strip().lower() not in _PICK_DROPS]
    return b"\r\n".join([*kept, b"Accept-Encoding: identity"])


def _answer_fields(head: bytes) -> tuple[int, dict[bytes, bytes]]:
    """An answer's status and its headers (lower-case names, the first of
    each name)."""
    line, _sep, rest = head.partition(b"\r\n")
    parts = line.split(b" ", 2)
    code = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() and len(parts[1]) == 3 else 0
    out: dict[bytes, bytes] = {}
    for raw in rest.split(b"\r\n"):
        name, sep, value = raw.partition(b":")
        if sep:
            out.setdefault(name.strip().lower(), value.strip())
    return code, out


_HEX = frozenset(b"0123456789abcdefABCDEF")


def dechunk(raw: bytes | bytearray) -> bytes | None:
    """A chunked body whole - None while it has not ended; ValueError for
    one that is not chunked as HTTP has it."""
    out = bytearray()
    i = 0
    while True:
        eol = raw.find(b"\r\n", i)
        if eol < 0:
            return None
        word = bytes(raw[i:eol]).split(b";", 1)[0].strip()
        if not word or len(word) > 16 or any(c not in _HEX for c in word):
            raise ValueError("not a chunk's size")
        size = int(word, 16)
        if size == 0:
            # Its trailers, if any, end with an empty line.
            end = raw.find(b"\r\n\r\n", eol)
            return bytes(out) if end >= 0 else None
        start = eol + 2
        if len(raw) < start + size + 2:
            return None
        out += raw[start:start + size]
        if raw[start + size:start + size + 2] != b"\r\n":
            raise ValueError("a chunk that does not end")
        i = start + size + 2


#: The first bytes a manifest begins with (a UTF-8 mark and blanks before
#: them): an HLS playlist's tag, XML's "<". What begins otherwise is a
#: stream's own bytes, handed on as they come (_picked).
_MANIFEST_STARTS = (b"#EXTM3U", b"<")
_SNIFF = 16


def _not_a_manifest(raw: bytes | bytearray, chunked: bool = False) -> bool:
    """Whether what came of an answer is surely no manifest: its first
    bytes, past a UTF-8 mark and blanks, begin neither an HLS playlist nor
    XML - told once there are enough of them. *chunked*: the first chunk's
    size line is not the answer's."""
    data = bytes(raw[:_SNIFF + 256])
    if chunked:
        _size, sep, data = data.partition(b"\r\n")
        if not sep:
            return False
    head = data.lstrip(b"\xef\xbb\xbf \t\r\n")
    if len(head) < _SNIFF:
        return False
    return not head.startswith(_MANIFEST_STARTS)


def _picked(client: socket.socket, up: socket.socket, head: bytes, more: bytes,
            pick: Any, close: bool = False) -> bool:
    """The answer to a manifest's request (*head* read, *more* after it)
    handed to *client* through *pick* (Alias.pick). True when it is all
    handed on - *up* closed with *close*; False when what was read went on
    as it came and the rest is to be piped: an answer that is no 200, a
    compressed one, one over PICK_MAX, one whose first bytes are no
    manifest's (_not_a_manifest)."""
    code, fields = _answer_fields(head)
    encoding = fields.get(b"content-encoding", b"").lower()
    chunked = b"chunked" in fields.get(b"transfer-encoding", b"").lower()
    length = _length_of(fields.get(b"content-length")) if not chunked else None
    raw = bytearray(more)
    if (not _whole_answer(code, fields, length) or encoding not in (b"", b"identity")
            or (length or 0) > PICK_MAX
            or (code == 206 and (_whole_range(fields) or 0) > PICK_MAX)):
        client.sendall(head + b"\r\n\r\n" + bytes(raw))
        return False
    deadline = time.monotonic() + ANSWER_TIMEOUT
    body: bytes | None = None
    whole = True
    while body is None:
        if _not_a_manifest(raw, chunked):
            # A stream's own bytes (a TS channel the recorder reads through
            # the alias): on at once, never held back for a manifest.
            client.sendall(head + b"\r\n\r\n" + bytes(raw))
            return False
        if length is not None and len(raw) >= length:
            body = bytes(raw[:length])
            break
        if chunked and raw.endswith(b"\r\n\r\n"):
            try:
                body = dechunk(raw)
            except ValueError:
                whole = False
                break
            if body is not None:
                break
        if len(raw) > PICK_MAX + HEAD_MAX:
            client.sendall(head + b"\r\n\r\n" + bytes(raw))
            return False
        left = deadline - time.monotonic()
        if left <= 0:
            raise socket.timeout("the manifest did not come in time")
        up.settimeout(left)
        data = up.recv(65536)
        if not data:
            if length is None and not chunked:
                body = bytes(raw)
            else:
                whole = False
            break
        raw += data
    if code == 206 and body is not None and len(body) != _whole_range(fields):
        whole = False                   # a part in chunks after all
    if body is None or not whole:
        # Cut short or not chunked as it says: handed on as it came, and
        # the reader says what it makes of it.
        client.sendall(head + b"\r\n\r\n" + bytes(raw))
    else:
        try:
            chosen = pick(body)
        except Exception as e:          # a pick never stands in the stream's way
            log.debug("net bridge: the manifest not picked from (%s)", type(e).__name__)
            chosen = None
        out = chosen if isinstance(chosen, (bytes, bytearray)) and chosen else body
        client.sendall(_whole_head(head, len(out)) + bytes(out))
    if close:
        up.close()
    return True


#: An answer's headers that a body handed on whole, rewritten or picked,
#: no longer matches - its length, its framing, its range - and those of
#: the connection, which the bridge closes after it (_whole_head).
_WHOLE_DROPS = frozenset({b"content-length", b"transfer-encoding", b"content-range",
                          b"connection", b"keep-alive", b"proxy-connection", b"trailer",
                          b"te", b"upgrade"})


def _whole_head(head: bytes, length: int) -> bytes:
    """The server's answer *head* for a body of *length* bytes handed on
    whole: its status a 200 (a 206 held all of it, _whole_answer), every
    header of the server's kept - a cookie it sets, its type, its caching -
    but those _WHOLE_DROPS names, then the new Content-Length and
    "Connection: close"."""
    _line, _sep, rest = head.partition(b"\r\n")
    kept = [raw for raw in rest.split(b"\r\n")
            if raw and b":" in raw and raw[:1] not in (b" ", b"\t")
            and raw.split(b":", 1)[0].strip().lower() not in _WHOLE_DROPS]
    return b"\r\n".join([b"HTTP/1.1 200 OK", *kept,
                          b"Content-Length: " + str(length).encode("ascii"),
                          b"Connection: close", b"", b""])


_REDIRECTS = (b"301", b"302", b"303", b"307", b"308")


def _whole_answer(code: int, fields: dict[bytes, bytes], length: int | None) -> bool:
    """Whether an answer holds its whole body: a 200, or a 206 whose range
    is all of it from the first byte (FFmpeg asks "bytes=0-", and many
    servers answer a playlist so) - its Content-Length that range's, or none
    for one sent in chunks, whose body _picked measures once read."""
    if code == 200:
        return True
    total = _whole_range(fields) if code == 206 else None
    return total is not None and length in (None, total)


def _whole_range(fields: dict[bytes, bytes]) -> int | None:
    """The size a 206's Content-Range says, when it is all of it from the
    first byte ("bytes 0-99/100"); else None."""
    unit, _sp, spec = fields.get(b"content-range", b"").strip().partition(b" ")
    span, _sl, total = spec.partition(b"/")
    first, _d, last = span.partition(b"-")
    total, last = total.strip(), last.strip()
    if (unit.lower() != b"bytes" or first.strip() != b"0" or not last.isdigit()
            or not total.isdigit() or len(total) > 15 or int(last) + 1 != int(total)):
        return None
    return int(total)


def _length_of(value: bytes | None) -> int | None:
    """A Content-Length's number, or None for none or one that is not."""
    text = (value or b"").strip()
    if not text or len(text) > 15 or not text.isdigit():
        return None
    return int(text)


def _reply(sock: socket.socket, code: int, text: str) -> None:
    body = text.encode("utf-8", "replace")
    reason = {400: "Bad Request", 404: "Not Found", 502: "Bad Gateway",
              504: "Gateway Timeout"}.get(code, "Error")
    try:
        sock.sendall(f"HTTP/1.1 {code} {reason}\r\nContent-Type: text/plain; charset=utf-8\r\n"
                     f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("ascii") + body)
    except OSError:
        pass


def split_target(target: str, default_port: int) -> tuple[str, int]:
    """host and port of a CONNECT target ("[::1]:443" too)."""
    u = urlsplit("//" + target)
    return (u.hostname or "").lower(), u.port or default_port


def origin_head(method: str, target: str, version: str, fields: bytes,
                headers: Headers = ()) -> tuple[str, int, bytes]:
    """(host, port, the request as the server takes it) of a proxy's GET
    http://host/path: the path alone on the first line, the proxy's own
    headers left out, the source's own *headers* in (with_headers),
    Connection: close."""
    u = urlsplit(target)
    if (u.scheme or "").lower() != "http" or not u.hostname:
        raise Refused("only http:// addresses and CONNECT")
    path = (u.path or "/") + (f"?{u.query}" if u.query else "")
    out = [f"{method} {path} {version}".encode("latin-1")]
    have_host = False
    for raw in with_headers(fields, headers).split(b"\r\n"):
        name = raw.split(b":", 1)[0].strip().lower()
        if not raw or name in _HOP:
            continue
        have_host = have_host or name == b"host"
        out.append(raw)
    if not have_host:
        out.append(b"Host: " + (u.netloc.rsplit("@", 1)[-1]).encode("latin-1"))
    out.append(b"Connection: close")
    return u.hostname.lower(), u.port or 80, b"\r\n".join(out) + b"\r\n\r\n"


#: How an old radio server (SHOUTcast 1) begins its answer, and what it
#: means. FFmpeg took it for a status line until 9.1, which reads nothing
#: but "HTTP/x.y" and plays no such station.
_ICY, _ICY_MEANS = b"ICY ", b"HTTP/1.0 "


def icy_start(begun: bytes) -> bytes | None:
    """An answer's first bytes *begun* as FFmpeg reads them: a radio
    server's "ICY 200 OK" as HTTP/1.0, any other as it came. None while
    they are too few to tell."""
    if begun.startswith(_ICY):
        return _ICY_MEANS + begun[len(_ICY):]
    return None if _ICY.startswith(begun) else begun


def _drained(sock: socket.socket) -> bytes:
    data = sock.recv(65536)
    # A TLS socket may hold more than it said it had: what is decrypted
    # already is read now, or the selector would wait on it for ever.
    while data and isinstance(sock, ssl.SSLSocket) and sock.pending():
        data += sock.recv(65536)
    return data


def pipe(a: socket.socket, b: socket.socket) -> None:
    """Bytes both ways between the client *a* and the server *b*. The
    client gone is the end of both: the server's connection - one of the
    account's - goes at once, not when a stalled server next sends. The
    server ending its sending is passed on to the client, as TCP does (but
    not to a TLS connection, whose shutdown would end its reading too), and
    the client reads on until it closes."""
    sel = selectors.DefaultSelector()
    sel.register(a, selectors.EVENT_READ, b)
    sel.register(b, selectors.EVENT_READ, a)
    open_ = 2
    try:
        while open_:
            for key, _ev in sel.select():
                src: socket.socket = key.fileobj    # type: ignore[assignment]
                dst: socket.socket = key.data
                try:
                    data = _drained(src)
                except OSError:
                    return
                if data:
                    try:
                        dst.sendall(data)
                    except OSError:
                        return
                    continue
                if src is a:
                    return
                sel.unregister(src)
                open_ -= 1
                if isinstance(dst, ssl.SSLSocket):
                    continue
                try:
                    dst.shutdown(socket.SHUT_WR)
                except OSError:
                    pass
    finally:
        sel.close()


def relay(client: socket.socket, up: socket.socket, body_left: int = 0,
          hold: bool = False, fresh: bool = False) -> bytes | None:
    """One request's answer: the rest of its body (*body_left* bytes) on to
    the server *up*, the server's answer to *client*. Nothing else of the
    client's goes on: what it sends past the body is the next request,
    handed back - from its first bytes - to be read, judged and sent as one
    of its own (a client that keeps its connection, as FFmpeg does for an
    HLS stream, would otherwise send the bridge's key and an alias's token
    to the server as they are). The server's connection is done with then;
    one that answered whole sent all of it before the client asked again
    (FFmpeg asks one request at a time). The answer goes on byte for byte,
    but for an old radio server's first word while none of it was read yet
    (*fresh*; ``icy_start``). *hold*: the client sent more than the request
    with it (asked before it was answered) - the answer goes to it whole and
    the connection ends there. None when the connection is
    over: the client gone, or the server's answer ended - passed on as TCP
    does, and the client read until it closes, nothing more of its sent."""
    sel = selectors.DefaultSelector()
    sel.register(client, selectors.EVENT_READ, "client")
    sel.register(up, selectors.EVENT_READ, "server")
    answered = False
    begun: bytes | None = b"" if fresh else None    # until its first word is known
    try:
        while True:
            for key, _ev in sel.select():
                if key.data == "server":
                    try:
                        data = _drained(up)
                    except OSError:
                        return None
                    if begun is not None:
                        begun += data
                        first = icy_start(begun) if data else begun
                        if first is None:
                            continue
                        begun = None
                        if first and not data:      # ended within that word
                            try:
                                client.sendall(first)
                            except OSError:
                                return None
                        data = first if data else b""
                    if data:
                        try:
                            client.sendall(data)
                        except OSError:
                            return None
                        continue
                    sel.unregister(up)
                    answered = True
                    try:
                        client.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
                    continue
                try:
                    data = _drained(client)
                except OSError:
                    return None
                if not data:
                    return None
                if answered or (hold and body_left <= 0):
                    continue                    # never on to the server
                if body_left > 0:
                    part = data[:body_left]
                    body_left -= len(part)
                    try:
                        up.sendall(part)
                    except OSError:
                        return None
                    data = data[len(part):]
                    if not data or hold:
                        continue
                return data
    finally:
        sel.close()


def _unchecked_context() -> ssl.SSLContext:
    """A TLS client that checks no certificate. Two uses, each with its
    reason: a certificate read before it is compared with the pin (the pin
    is the trust, as core/cert_pin.fetch), and an alias's server whose
    certificate neither the player nor the recorder would check (a server
    at home without Nerd's strict check, a source the person let play
    unchecked) - exactly the trust the recorder had when it read the address
    itself; never for one the player checks (Alias.trust)."""
    ctx = cert_pin.at_least_tls12(ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT))
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _is_ip(host: str) -> bool:
    return net_route.is_ip(host)


@dataclass(frozen=True)
class Upstream:
    """An http proxy a bridge's connections go through (``upstream_of``)."""

    host: str
    port: int
    #: Its Proxy-Authorization, from the address's login (never shown).
    login: bytes | None = field(default=None, repr=False)


def upstream_of(proxy: str) -> Upstream | None:
    """The http proxy at *proxy* (http://[user:password@]host[:port], Nerd's
    as nerd.proxy gives it) as a bridge goes through it; None for "".
    ValueError for one a bridge cannot go through (socks, https, no host)."""
    text = str(proxy or "").strip()
    if not text:
        return None
    parts = urlsplit(text if "://" in text else "http://" + text)
    if parts.scheme.lower() != "http" or not parts.hostname:
        raise ValueError("only an http:// proxy")
    login = (_basic(unquote(parts.username), unquote(parts.password or ""))
             if parts.username is not None else None)
    return Upstream(_name(parts.hostname), parts.port or 8080, login)


def _via(head: bytes, absolute: str, login: bytes | None) -> bytes:
    """A request's *head* as a proxy takes it: *absolute* on its first line,
    the proxy's login beside."""
    line, _sep, rest = head.partition(b"\r\n")
    method, _target, version = line.split(b" ", 2)
    first = method + b" " + absolute.encode("latin-1") + b" " + version + b"\r\n"
    return first + (b"Proxy-Authorization: " + login + b"\r\n" if login else b"") + rest


class Bridge:
    """One route's and policy's proxy on 127.0.0.1. *cafile*: the
    authorities an alias's server the player would check is checked
    against, in place of certifi's. *policy*: where its connections may land (HOME_POLICY - the
    least any bridge checks - when none is given). *upstream*: the person's
    http proxy every connection goes through (the module's docstring), ""
    for none; ValueError for one it cannot go through. *headers*: the
    source's own, added to every request the bridge reads (header_lines).
    *sealed*: handed to a program that checks no certificate itself (the
    recorder's ffmpeg, a cast's converter, server mode's copy): a tunnel to
    an https host whose certificate is to be checked - every one but where
    the player would not check either (*loose*: the source the person let
    play unchecked) - is refused, so an address a playlist's rewrite left
    as it came is never fetched unchecked (``_sealed_tunnel``)."""

    def __init__(self, route: Route, cafile: str | None = None,
                 policy: Policy | None = None, upstream: str = "",
                 headers: Headers = (), sealed: bool = False, loose: bool = False) -> None:
        self.route = route
        self.sealed = sealed
        self.loose = loose
        self.cafile = cafile
        self.policy = policy if policy is not None else HOME_POLICY
        self._up = upstream_of(upstream)
        self.headers = header_lines(headers)
        #: What of them goes to another host than the stream's own: what
        #: opens nothing (split_headers).
        safe, _held = split_headers(dict(self.headers))
        self._safe_headers = header_lines(safe)
        #: Connections being served now, and when one last began or ended:
        #: a bridge a stream reads is not the one let go (bridge_for).
        self.busy = 0
        self.active_at = time.monotonic()
        self._checked_ctx: ssl.SSLContext | None = None
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(64)
        self.port = int(self._sock.getsockname()[1])
        #: Where it listens, as a log line may say it.
        self.where = f"127.0.0.1:{self.port}"
        #: This bridge's key, made now and never kept anywhere: whoever asks
        #: without it is turned away (the module's docstring).
        self.secret = secrets.token_urlsafe(24)
        self._login = base64.b64encode(f"{USER}:{self.secret}".encode("ascii"))
        #: What the player and the recorder are handed: the key is the
        #: proxy's login, which mpv and ffmpeg take from its address.
        self.address = f"http://{USER}:{self.secret}@{self.where}"
        self.served = 0
        #: Requests turned away for want of the key (a player's first try
        #: at each connection among them).
        self.unkeyed = 0
        #: Connections not made for where they would land (Policy).
        self.guarded = 0
        self.failures: list[str] = []        # the last few, for the log and the tests
        #: A name asked for through the person's proxy, looked up here
        #: (``_proxied``): (when, why) per host and port.
        self._proxied_seen: dict[tuple[str, int], tuple[float, str]] = {}
        self._aliases: OrderedDict[str, Alias] = OrderedDict()
        #: A host's alias per stream, scheme, host, port and login.
        self._hosts: dict[tuple[str, str, str, int, str | None, str | None], str] = {}
        #: When each host's alias (its token) was last named or read.
        self._host_at: dict[str, float] = {}
        self._said: set[tuple[str, str]] = set()
        self._lock = threading.Lock()
        self._closed = False
        self._slots = threading.BoundedSemaphore(MAX_SERVING)
        #: Connections closed because MAX_SERVING were being served.
        self.turned_away = 0
        threading.Thread(target=self._accept, name="net-bridge", daemon=True).start()

    @property
    def closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        self._closed = True
        try:
            self._sock.close()
        except OSError:
            pass

    # -- aliases ------------------------------------------------------------------

    def alias(self, url: str, source: dict | None = None, pick: Any = None) -> str:
        """An address for a program the app starts that stands for *url*
        (http or https) through this bridge alone and names nothing of it:
        neither its host nor its folders, login or query (the module's
        docstring). *source*: whose stream it is, for its certificate's
        check (core/nerd.checks_certificate). *pick*: the manifest at *url*
        handed on through it (bytes -> bytes or None: as it came; core/
        manifest_pick.py). ValueError for an address that is no http(s) one.
        Forget it once the program is done."""
        from . import nerd
        parts = urlsplit(url)
        scheme = parts.scheme.lower()
        if scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("an alias is for an http(s) address")
        port = parts.port or (443 if scheme == "https" else 80)
        pin = self.route.pin(parts.hostname, port) if scheme == "https" else None
        trust = (PINNED if pin else CHECKED if scheme == "https"
                 and nerd.checks_certificate(source, url) else UNCHECKED)
        made = replace(make_alias(url, secrets.token_hex(24), trust, pin, pick), source=source)
        self._keep(made)
        return made.address

    def _keep(self, made: Alias) -> None:
        with self._lock:
            self._aliases[made.token] = made
            while len(self._aliases) > MAX_ALIASES:
                self._aliases.popitem(last=False)
            if len(self._hosts) > 2 * MAX_ALIASES:
                self._hosts = {k: t for k, t in self._hosts.items() if t in self._aliases}
            if len(self._host_at) > 2 * MAX_ALIASES:
                self._host_at = {t: at for t, at in self._host_at.items() if t in self._aliases}

    def _host_alias(self, parent: Alias, url: str) -> str | None:
        """What a playlist or a redirect of the stream *parent* is read
        through names *url* (an absolute http(s) address) as: the host's own
        alias - one per stream, scheme, host and port, every path passed
        through (Alias.whole) - so the bridge makes that connection itself,
        judged where it lands as any (Policy), its TLS with that host's own
        trust: the pin where the route pins it, else as the player would
        check it (core/nerd.checks_certificate, the stream's source). None
        to leave *url* as it is: no host, an alias already, past HOSTS_MAX with none of
        them idle for HOST_IDLE_S."""
        from . import nerd
        try:
            parts = urlsplit(url)
            port = parts.port
        except ValueError:
            return None
        scheme = parts.scheme.lower()
        host = _name(parts.hostname or "")
        if scheme not in ("http", "https") or not host or host.endswith(ALIAS_HOST[1:]):
            return None
        port = port or (443 if scheme == "https" else 80)
        root = parent.root or parent.token
        key = (root, scheme, host, port, parts.username, parts.password)
        with self._lock:
            token = self._hosts.get(key)
            if token is not None and token in self._aliases:
                self._aliases.move_to_end(token)
                self._host_at[token] = time.monotonic()
            else:
                token = None
                # Only the hosts' aliases that still answer count: one pushed
                # out past MAX_ALIASES is no host of the stream's any more.
                for gone in [k for k, t in self._hosts.items()
                             if k[0] == root and t not in self._aliases]:
                    del self._hosts[gone]
                mine = [k for k in self._hosts if k[0] == root]
                if len(mine) >= HOSTS_MAX:
                    old = min(mine, key=lambda k: self._host_at.get(self._hosts[k], 0.0), default=None)
                    if (old is None or time.monotonic()
                            - self._host_at.get(self._hosts[old], 0.0) < HOST_IDLE_S):
                        return None
                    gone_token = self._hosts.pop(old)
                    self._aliases.pop(gone_token, None)
                    self._host_at.pop(gone_token, None)
        if token is None:
            pin = self.route.pin(host, port) if scheme == "https" else None
            trust = (PINNED if pin else CHECKED if scheme == "https"
                     and nerd.checks_certificate(parent.source, url) else UNCHECKED)
            try:
                made = make_alias(urlunsplit((scheme, parts.netloc, "/", "", "")),
                                  secrets.token_hex(24), trust, pin)
            except (ValueError, UnicodeError):
                return None
            # Foreign against the stream's own server, never against the
            # alias it was named through: B named by a playlist read
            # through A's host alias is as foreign as B named by A's own,
            # and A named by B's is A's own again.
            home = parent.home if parent.root else (parent.host, parent.port)
            made = replace(made, whole=True, source=parent.source, root=root, home=home,
                           foreign=home is None or (host, port) != home)
            self._keep(made)
            token = made.token
            with self._lock:
                self._hosts[key] = token
                self._host_at[token] = time.monotonic()
        query = _ascii(parts.query)
        return (f"http://{token}{ALIAS_HOST}{_ascii(parts.path or '/')}"
                + (f"?{query}" if query else ""))

    def forget(self, alias: str) -> None:
        """The alias *alias* (an address ``alias`` gave) answers no more."""
        try:
            host = (urlsplit(str(alias or "")).hostname or "").lower()
        except ValueError:
            return
        if host.endswith(ALIAS_HOST):
            token = host[:-len(ALIAS_HOST)]
            with self._lock:
                self._aliases.pop(token, None)
                # The hosts' aliases made for that stream go with it.
                for key in [k for k in self._hosts if k[0] == token]:
                    self._aliases.pop(self._hosts.pop(key), None)

    @property
    def aliases(self) -> int:
        with self._lock:
            return len(self._aliases)

    def _alias_of(self, token: str) -> Alias | None:
        if not token.isascii():
            return None
        with self._lock:
            kept = list(self._aliases.items())
        found = None
        for key, value in kept:
            if hmac.compare_digest(key, token):
                found = value
        if found is not None:
            with self._lock:
                if found.token in self._aliases:
                    self._aliases.move_to_end(found.token)      # a stream's in use stays
                    if found.token in self._host_at:
                        self._host_at[found.token] = time.monotonic()
        return found

    # -- serving ------------------------------------------------------------------

    def _accept(self) -> None:
        while not self._closed:
            try:
                conn, peer = self._sock.accept()
            except OSError:
                if self._closed:
                    return
                time.sleep(0.05)
                continue
            if peer[0] != "127.0.0.1" or not self._slots.acquire(blocking=False):
                if peer[0] == "127.0.0.1":
                    with self._lock:
                        self.turned_away += 1
                conn.close()
                continue
            StreamReader(target=self._serve_slot, args=(conn,), name="net-bridge-conn",
                         daemon=True).start()

    def _serve_slot(self, client: socket.socket) -> None:
        with self._lock:
            self.busy += 1
            self.active_at = time.monotonic()
        try:
            self._serve(client)
        finally:
            with self._lock:
                self.busy -= 1
                self.active_at = time.monotonic()
            self._slots.release()

    def _failed(self, what: str) -> None:
        log.info("net bridge: %s", what)
        with self._lock:
            self.failures = [*self.failures[-9:], what]

    def _refused(self, e: Guarded) -> None:
        """A connection the policy refused: said once per host and reason
        (an HLS player asks again for every segment)."""
        key = (_name(e.host), e.why)
        with self._lock:
            self.guarded += 1
            self.failures = [*self.failures[-9:], str(e)]
            first = key not in self._said and len(self._said) < _SAID_MAX
            if first:
                self._said.add(key)
        if first:
            hint = ("; if it is your own list, let it in: the source's settings > Advanced > "
                    "Addresses on my home network" if e.internet and e.why == dest_guard.HOME else "")
            log.warning("net bridge: %s - not connected%s", e, hint)

    def _open(self, host: str, port: int, secure: bool = True) -> socket.socket:
        """A connection to *host*:*port* on this bridge's route, where its
        policy lets it land: judged as written, then by the socket's peer
        before a byte is sent (Guarded otherwise) - or, through the person's
        proxy, a tunnel it opens there. *secure*: TLS goes over it (a
        CONNECT tunnel, an https alias) - not for plain http, whose
        plex.direct name the route leaves to DNS."""
        why = (self._offline(host, port) or self.policy.written(host, port)
               or self._proxied(host, port))
        if why:
            raise Guarded(host, port, why, self.policy.internet)
        if self._up is not None:
            return self._tunnel(host, port)
        sock = net_route.open_connection(self.route, host, port, CONNECT_TIMEOUT, secure=secure)
        try:
            peer = str(sock.getpeername()[0])
            why = offline.peer_refusal(peer) or self.policy.landed(host, port, peer)
        except OSError as e:
            sock.close()
            raise Refused(f"no peer to judge ({e})") from e
        if why:
            sock.close()
            raise Guarded(host, port, why, self.policy.internet)
        return sock

    def _open_plain(self, host: str, port: int) -> tuple[socket.socket, bool]:
        """For a plain http request to *host*:*port*: (the connection, whether
        it is to the person's proxy - the request then goes there in its
        absolute form, ``_via``). Never a plex.direct name for a source on
        the internet: Plex uses those with https alone, and plain http to
        one reaches the home address it spells (stream_address.PLEX_PLAIN)."""
        if self.policy.internet and stream_address.plex_plain(f"http://{_shown(host)}/"):
            raise Guarded(host, port, stream_address.PLEX_PLAIN, True)
        if self._up is None:
            return self._open(host, port, secure=False), False
        why = (self._offline(host, port) or self.policy.written(host, port)
               or self._proxied(host, port))
        if why:
            raise Guarded(host, port, why, self.policy.internet)
        return self._to_proxy(self._up), True

    def _offline(self, host: str, port: int) -> str:
        """Why *host*:*port* - and the person's proxy, through which it
        would go - is not to be connected to while offline mode is on
        (core/offline.py): one on the internet. Said once per host."""
        why = offline.host_refusal(host, port)
        if not why and self._up is not None:
            why = offline.host_refusal(self._up.host, self._up.port)
        if why:
            offline.note_refused(host, "a stream's connection")
        return why

    @staticmethod
    def _to_proxy(up: Upstream) -> socket.socket:
        """A connection to the person's proxy - never one on the internet
        while offline mode is on (its peer judged before a byte is sent)."""
        sock = socket.create_connection((up.host, up.port), CONNECT_TIMEOUT)
        try:
            gone = offline.peer_refusal(str(sock.getpeername()[0])) if offline.on() else ""
        except OSError:
            gone = offline.INTERNET
        if gone:
            sock.close()
            raise Guarded(up.host, up.port, gone, True)
        return sock

    def _proxied(self, host: str, port: int) -> str:
        """Why *host*:*port* is not to be asked of the person's proxy, by
        where the name leads from here: each address it resolves to judged
        as a connection that landed there (``Policy.landed``). Best effort,
        as dest_guard.proxied_refusal's: the proxy looks the name up itself
        and connects where its own answer says, and a name that does not
        resolve here is the proxy's. "" without a proxy, for an address as
        written (``written`` judged it) and for the stream's own server.
        Kept PROXIED_TTL per host and port."""
        if self._up is None or not self.policy.internet or self.policy.is_entry(host, port):
            return ""
        name = _name(host)
        if stream_address._ip(name) is not None:
            return ""
        now = time.monotonic()
        key = (name, int(port))
        with self._lock:
            hit = self._proxied_seen.get(key)
        if hit is not None and now - hit[0] < dest_guard.PROXIED_TTL:
            return hit[1]
        why = next((w for w in (self.policy.landed(name, port, a)
                                for a in dest_guard._resolved(name, port)) if w), "")
        with self._lock:
            if len(self._proxied_seen) >= _PROXIED_SEEN_MAX:
                self._proxied_seen.clear()
            self._proxied_seen[key] = (now, why)
        return why

    def _tunnel(self, host: str, port: int) -> socket.socket:
        """A tunnel to *host*:*port* through the person's proxy."""
        up = self._up
        if up is None:
            raise Refused("no proxy to go through")
        sock = self._to_proxy(up)
        name = host if host.isascii() else host.encode("idna").decode("ascii")
        target = f"{_shown(name)}:{port}"
        try:
            sock.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n".encode("ascii")
                         + (b"Proxy-Authorization: " + up.login + b"\r\n" if up.login else b"")
                         + b"\r\n")
            got = _read_head(sock, CONNECT_TIMEOUT)
            status = got[0].split(b" ", 2)[1:2] if got is not None else []
            if got is None or not status or not status[0].startswith(b"2") or got[1]:
                raise Refused(f"the proxy opened no tunnel to {target} "
                              f"({status[0].decode('latin-1') if status else 'no answer'})")
        except BaseException:
            sock.close()
            raise
        return sock

    def _headers_to(self, target: str) -> Headers:
        """The source's own headers for a plain http request to *target*:
        all of them to the stream's own server (the policy's entry), to any
        other host only those that open nothing - as a tunnel there, or a
        foreign host's alias (Alias.foreign), has them."""
        try:
            u = urlsplit(target)
            own = self.policy.is_entry(u.hostname or "", u.port or 80)
        except ValueError:
            own = False
        return self.headers if own else self._safe_headers

    def _sealed_tunnel(self, host: str, port: int) -> None:
        """A CONNECT through a bridge whose client checks no certificate
        itself (*sealed*): refused where the certificate is to be checked
        (core/nerd.checks_certificate, as the player would) - the bridge
        reads such a host itself under an alias (_host_alias); one it was
        not handed in that form is never fetched unchecked. Said once per
        host."""
        from . import nerd
        name = _shown(host if host.isascii() else host.encode("idna").decode("ascii"))
        if not nerd.checks_certificate({nerd.TLS_UNCHECKED: "true"} if self.loose else {},
                                       f"https://{name}:{port}/"):
            return
        key = (_name(host), "sealed")
        with self._lock:
            first = key not in self._said and len(self._said) < _SAID_MAX
            if first:
                self._said.add(key)
        if first:
            log.warning("net bridge: %s:%s - an address a program would reach itself, its "
                        "certificate unchecked; not tunnelled to (only what the bridge reads "
                        "for it under an alias goes)", name, port)
        raise Refused(f"{name}:{port}: no tunnel for a program that checks no certificate")

    def _pinned_tunnel(self, host: str, port: int) -> None:
        """A CONNECT to a host and port the route pins: refused - the TLS
        in a tunnel is the client's, and no check of the bridge's own on
        another connection vouches for it (the module's docstring). Said
        once per host."""
        key = (_name(host), "pinned")
        with self._lock:
            first = key not in self._said and len(self._said) < _SAID_MAX
            if first:
                self._said.add(key)
        if first:
            log.warning("net bridge: %s:%s has a pinned certificate - an address that names it "
                        "in full is not tunnelled to, only its alias is read (the bridge "
                        "compares the pin on that connection)", _shown(host), port)
        raise Refused(f"{_shown(host)}:{port} is pinned: only through its alias")

    def _checked(self) -> ssl.SSLContext:
        """What an alias's server is checked against where the player would
        check it: the authorities the player is given (certifi's,
        nerd.ca_file), or *cafile*."""
        with self._lock:
            if self._checked_ctx is None:
                from . import nerd
                self._checked_ctx = cert_pin.trust_context(self.cafile or nerd.ca_file() or None)
            return self._checked_ctx

    def _upstream(self, alias: Alias) -> tuple[socket.socket, bool]:
        """A connection to the server *alias* stands for - TLS made here for
        an https one, with its own trust (Alias.trust) - and whether it is to
        the person's proxy for a plain http request (``_open_plain``)."""
        if alias.scheme != "https":
            return self._open_plain(alias.host, alias.port)
        sock = self._open(alias.host, alias.port)
        name = None if _is_ip(alias.host) else alias.host
        try:
            if alias.trust == CHECKED:
                tls = self._checked().wrap_socket(sock, server_hostname=alias.host)
            else:
                tls = _unchecked_context().wrap_socket(sock, server_hostname=name)
        except BaseException:
            sock.close()
            raise
        if alias.trust == PINNED:
            got = cert_pin.fingerprint(tls.getpeercert(binary_form=True) or b"")
            if got != alias.pin:
                tls.close()
                cert_pin.record_mismatch(alias.host, alias.port, got)
                raise Refused(str(cert_pin.PinMismatch(alias.host, alias.port,
                                                       alias.pin or "", got)))
            cert_pin.clear_mismatch(alias.host, alias.port)
        return tls, False

    def _alias_request(self, alias: Alias, proxied: bool, method: str, real: str,
                       version: str, fields: bytes, login: bytes | None = None) -> bytes:
        # The source's own headers to its own server; to another host what
        # opens nothing - as a tunnel there had them.
        headers = self._safe_headers if alias.foreign else self.headers
        head = alias_head(method, real, version, fields, alias, login, headers)
        if not proxied:
            return head
        return _via(head, f"http://{alias.netloc}{real}", self._up.login if self._up else None)

    def _serve_alias(self, client: socket.socket, method: str, target: str, version: str,
                     fields: bytes, body: bytes) -> socket.socket | None:
        """A request to an alias: sent to the server it stands for with
        what came of its *body*, its login answered; the connection to
        relay, its answer's head (when it was read here) already handed on.
        None when there is no such alias (404 said) or the answer was handed
        on whole."""
        u = urlsplit(target)
        host = (u.hostname or "").lower()
        alias = self._alias_of(host[:-len(ALIAS_HOST)])
        if alias is None:
            _reply(client, 404, "no such stream")
            return None
        real = real_target(alias, u.path, u.query)
        # The manifest a feature picks from (Alias.pick): its own address
        # alone, asked for uncompressed.
        pick = (alias.pick if alias.pick is not None and method.upper() == "GET"
                and _without_dots(u.path or "/") == alias.path and not u.query
                and _whole_asked(fields) else None)
        if pick is not None:
            fields = _identity(fields)
        up, proxied = self._upstream(alias)
        try:
            up.sendall(self._alias_request(alias, proxied, method, real, version, fields) + body)
            if method.upper() not in ("GET", "HEAD"):
                return up
            # Its answer read here: the login (basic went with the request;
            # a 401 that asks for digest is answered once, on a new
            # connection), a redirect's and a playlist's addresses.
            head, more = self._answer_head(up)
            challenge = _digest_challenge(head) if alias.user is not None else ""
            login = _digest(alias, challenge, method, real) if challenge else None
            if login is None:
                return self._hand_on(client, up, alias, method, head, more, pick)
        except BaseException:
            up.close()
            raise
        up.close()
        up, proxied = self._upstream(alias)
        try:
            up.sendall(self._alias_request(alias, proxied, method, real, version, fields, login))
            head, more = self._answer_head(up)
            return self._hand_on(client, up, alias, method, head, more, pick)
        except BaseException:
            up.close()
            raise

    @staticmethod
    def _answer_head(up: socket.socket) -> tuple[bytes, bytes]:
        up.settimeout(ANSWER_TIMEOUT)
        got = _read_head(up, ANSWER_TIMEOUT)
        if got is None:
            raise Refused("the server sent no answer")
        return icy_start(got[0]) or got[0], got[1]

    def _hand_on(self, client: socket.socket, up: socket.socket, alias: Alias, method: str,
                 head: bytes, more: bytes, pick: Any) -> socket.socket | None:
        """An alias's answer (*head* read, *more* after it) to *client*: a
        redirect's address and an HLS playlist's absolute ones in the forms
        the bridge reads (_host_alias), the manifest picked from where the
        alias asks (Alias.pick). None when it went whole (*up* closed), else
        *up* to relay the rest."""
        head = self._redirected(alias, head)
        if method.upper() != "GET":
            client.sendall(head + b"\r\n\r\n" + more)
            return up

        def handed(body: bytes) -> bytes | None:
            base = body
            if pick is not None:
                try:
                    chosen = pick(body)
                except Exception as e:      # a pick never stands in the stream's way
                    log.debug("net bridge: the manifest not picked from (%s)", type(e).__name__)
                    chosen = None
                if isinstance(chosen, (bytes, bytearray)) and chosen:
                    base = bytes(chosen)
            def alias_of(url: str) -> str | None:
                return self._host_alias(alias, url)
            try:
                made = (hls_rewrite.rewrite(base, alias_of, alias.scheme)
                        if hls_rewrite.is_playlist(base)
                        else dash_rewrite.rewrite(base, alias_of, alias.scheme))
            except Exception as e:          # as it came: read as it always was
                log.debug("net bridge: a manifest not rewritten (%s)", type(e).__name__)
                made = None
            return made if made is not None else (base if base is not body else None)

        return None if _picked(client, up, head, more, handed, close=True) else up

    def _redirected(self, alias: Alias, head: bytes) -> bytes:
        """A redirect's absolute http(s) Location - a scheme-relative one on
        the scheme of the alias's real address, which the client would
        resolve against the alias's plain http - in the form the bridge
        reads (_host_alias): the client follows it through the bridge, the
        bridge making that connection with its host's own trust."""
        line, sep, rest = head.partition(b"\r\n")
        parts = line.split(b" ", 2)
        if not sep or len(parts) < 2 or parts[1] not in _REDIRECTS:
            return head
        out = []
        for raw in rest.split(b"\r\n"):
            name, colon, value = raw.partition(b":")
            if colon and name.strip().lower() == b"location":
                target = hls_rewrite.absolute(value.strip().decode("latin-1"), alias.scheme)
                new = self._host_alias(alias, target) if target else None
                if new:
                    raw = b"Location: " + new.encode("ascii")
            out.append(raw)
        return line + b"\r\n" + b"\r\n".join(out)

    def _serve(self, client: socket.socket) -> None:
        """A client's connection: each request on it read, its key checked,
        judged and sent on a connection of its own (``_serve_one``); a
        tunnel a pipe to its end."""
        pending: bytes | None = b""
        try:
            while pending is not None:
                got = _read_head(client, HEAD_TIMEOUT, pending)
                if got is None:
                    return
                pending = self._serve_one(client, *got)
        except (OSError, ValueError):
            return
        finally:
            try:
                client.close()
            except OSError:
                pass

    def _serve_one(self, client: socket.socket, head: bytes, rest: bytes) -> bytes | None:
        """One request (*head*, *rest* the bytes read past it): answered;
        the next request's first bytes when the client sent one on this
        connection (``relay``), None when the connection is over."""
        up: socket.socket | None = None
        where = "?"
        try:
            client.settimeout(20.0)
            line, _sep, fields = head.partition(b"\r\n")
            parts = line.decode("latin-1").split(" ")
            if len(parts) != 3:
                raise Refused("not a request")
            method, target, version = parts
            if not hmac.compare_digest(proxy_login(fields), self._login):
                # Not the app's own player or recorder - or their first try,
                # before the proxy has asked: asked for the key, and nothing
                # looked up or connected for it.
                with self._lock:
                    self.unkeyed += 1
                try:
                    client.sendall(_CHALLENGE)
                except OSError:
                    pass
                return None
            if method.upper() == "CONNECT":
                host, port = split_target(target, 443)
                where = f"{_shown(host)}:{port}"
                if host.endswith(ALIAS_HOST):
                    raise Refused("an alias is asked for over plain http")
                if self.route.pin(host, port) is not None:
                    self._pinned_tunnel(host, port)
                if self.sealed:
                    self._sealed_tunnel(host, port)
                up = self._open(host, port)
                client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                if rest:
                    up.sendall(rest)
                self.served += 1
                client.settimeout(None)
                up.settimeout(None)
                pipe(client, up)
                return None
            # The request's own body, and what came after it: the next one.
            length = body_length(fields)
            body, early = rest[:length], rest[length:]
            try:
                aliased = (urlsplit(target).hostname or "").lower().endswith(ALIAS_HOST)
            except ValueError:
                aliased = False
            if aliased:
                where = "a stream's alias"
                up = self._serve_alias(client, method, target, version, fields, body)
                if up is None:
                    return None
            else:
                host, port, request = origin_head(method, target, version, fields,
                                                  self._headers_to(target))
                where = f"{_shown(host)}:{port}"
                up, proxied = self._open_plain(host, port)
                if proxied:
                    u = urlsplit(target)
                    absolute = u._replace(netloc=u.netloc.rsplit("@", 1)[-1],
                                          fragment="").geturl()
                    request = _via(request, absolute, self._up.login if self._up else None)
                up.sendall(request + body)
            self.served += 1
            client.settimeout(None)
            up.settimeout(None)
            return relay(client, up, length - len(body), hold=bool(early), fresh=not aliased)
        except Guarded as e:
            self._refused(e)
            _reply(client, 502, str(e))
        except Refused as e:
            self._failed(f"{where}: {e}")
            _reply(client, 502 if where != "?" else 400, str(e))
        except doh.DohError as e:
            self._failed(f"{where}: {e}")
            _reply(client, 502, str(e))
        except (socket.timeout, TimeoutError) as e:
            self._failed(f"{where}: timed out ({e})")
            _reply(client, 504, f"{where}: timed out")
        except OSError as e:
            self._failed(f"{where}: {type(e).__name__}: {e}")
            _reply(client, 502, f"{where}: {e}")
        except Exception as e:          # a request the bridge cannot read: its kind alone
            self._failed(f"{where}: {type(e).__name__}")
            _reply(client, 400 if where == "?" else 502, f"{where}: {type(e).__name__}")
        finally:
            if up is not None:
                try:
                    up.close()
                except OSError:
                    pass
        return None


_Key = tuple[Route, Policy, str, Headers, bool, bool]
_bridges: dict[_Key, Bridge] = OrderedDict()
_lock = threading.Lock()
#: Bridges kept at once: one per route, policy - a source's stream host in
#: it -, proxy and headers in use this session. Past them one is let go -
#: it stops taking connections, those under way go on: one that holds no
#: alias and has served nothing for IDLE_S, else one serving nothing now;
#: while every one is a stream's, up to HARD_MAX of them before the one
#: used longest ago goes.
MAX_BRIDGES = 32
HARD_MAX = 4 * MAX_BRIDGES
IDLE_S = 120.0


def _let_go(now: float) -> _Key | None:
    """The bridge bridge_for lets go of to make room (the note above)."""
    free = [(k, v) for k, v in _bridges.items() if not v.aliases and not v.busy]
    for k, v in free:
        if now - v.active_at >= IDLE_S:
            return k
    if free:
        return free[0][0]
    if len(_bridges) < HARD_MAX:
        return None
    return next(iter(_bridges))


def bridge_for(route: Route, policy: Policy | None = None, upstream: str = "",
               headers: Headers = (), sealed: bool = False, loose: bool = False) -> Bridge:
    """The bridge for *route*, *policy* (HOME_POLICY when none), the
    person's *upstream* proxy ("" none), the source's own *headers*
    (header_lines) and whether its client checks certificates itself
    (*sealed*, *loose*: Bridge), made when there is none yet; ValueError
    for a proxy a bridge cannot go through."""
    lines = header_lines(headers)
    key = (route, policy if policy is not None else HOME_POLICY, upstream, lines, sealed, loose)
    with _lock:
        b = _bridges.pop(key, None)
        if b is not None and not b.closed:
            _bridges[key] = b           # the one used last at the end
            return b
        while len(_bridges) >= MAX_BRIDGES:
            gone = _let_go(time.monotonic())
            if gone is None:
                break
            _bridges.pop(gone).close()
        b = _bridges[key] = Bridge(route, policy=key[1], upstream=upstream, headers=lines,
                                   sealed=sealed, loose=loose)
        log.info("net bridge on %s (%s; %s%s%s%s)", b.where, describe(route), key[1].describe(),
                 "; through a proxy" if upstream else "",
                 f"; {len(lines)} header(s) of the source's" if lines else "",
                 "; for a program that checks no certificate" if sealed else "")
        return b


def describe(route: Route) -> str:
    parts = []
    if route.servers:
        parts.append(f"own DNS: {route.dns_label}" + (" (else the system's)" if route.fallback else ""))
    if route.family:
        parts.append(f"IP: {route.family}")
    if route.pins:
        parts.append("pinned certificate")
    return ", ".join(parts) or "-"


def checks_pin(source: dict | None, url: str, n: object = None) -> bool:
    """Does the bridge check a certificate *source* pins for the stream at
    *url* (https, to the pinned host and port)? Then the player and the
    recorder read it through an alias of the route's bridge, which makes
    the TLS connection and compares the pin on it, and check every other
    host's certificate themselves (see the module's docstring)."""
    route = net_route.route_for(source, n)
    where = net_route.url_host(url)
    return (route.active and where is not None and where[0] == "https"
            and route.pin(where[1], where[2]) is not None)


def recorder_env(address: str) -> dict[str, str]:
    """The environment a recorder goes through the bridge at *address* by:
    ffmpeg's http and tls read ``http_proxy`` (and mpv's FFmpeg with them)
    when no proxy option is given; ``no_proxy`` emptied so no host of the
    stream is let past it. {} without a bridge."""
    return {"http_proxy": address, "no_proxy": ""} if address else {}


def child_env(bridge: Bridge | None) -> dict[str, str]:
    """What a program the app starts (ffmpeg, mpv) on a stream is given in
    its environment to go through *bridge* - never in its arguments, which
    every account on a Linux computer reads: its address with its key
    (recorder_env). {} without one."""
    return recorder_env(bridge.address) if bridge is not None else {}


def guard_for(source: dict | None, url: str, n: object = None,
              proxy: str = "", route: Route | None = None,
              headers: dict[str, str] | Headers | None = None,
              sealed: bool = True) -> Bridge | None:
    """The bridge for a stream of *source* (its options and kind as
    core/nerd.set_source keeps them - with ``_server``, make_client's form,
    where its server is) at *url*: its route (Nerd's, else none; *route*
    in its place when given) and the policy of where the source is, the
    stream's own host and port let in; *proxy*: the person's http proxy it
    goes through (what the caller would have handed the program as
    -http_proxy: stream_proxy), "" for none; *headers*: the source's own,
    which the bridge adds (Bridge). None when *url* is no http(s) address,
    *proxy* no http proxy, or the bridge cannot start: a program the app
    starts must then not be given the address (a recording fails, say why);
    the in-app player, which takes no arguments, may play it as before.
    *sealed* (Bridge): the program checks no certificate itself - every
    one the app starts on a stream but the player, which says so (False)."""
    if net_route.url_host(url) is None:
        return None
    if route is None:
        route = net_route.route_for(source, n)
    from . import nerd
    try:
        return bridge_for(route, policy_for(source, url), proxy, header_lines(headers),
                          sealed=sealed, loose=sealed and nerd.tls_unchecked(source))
    except ValueError as e:
        log.warning("net bridge: not through that proxy (%s)", e)
        return None
    except OSError as e:
        log.warning("net bridge: not started (%s)", e)
        return None


def proxy_for(source: dict | None, url: str, n: object = None) -> str:
    """The in-app player's http-proxy for a stream of *source* at *url*:
    guard_for's bridge's address with its key - set on the mpv core inside
    the app's own process, an option and no program's argument. "" for an
    address that is no http(s) one, or when the bridge could not start: the
    player then connects itself, as it always did (no stream left unplayed
    for want of a bridge)."""
    bridge = guard_for(source, url, n, sealed=False)
    return bridge.address if bridge is not None else ""


# -- the proxy a stream goes out through ------------------------------------------

def _no_proxy_names(text: str, host: str) -> bool:
    """Whether the environment's *text* (no_proxy) names *host*, as
    libavformat reads it (ff_http_match_no_proxy): words parted by commas
    or spaces, "*" for every host, a leading "*" or "." for a domain, each
    the host itself or a domain it is in."""
    name = _name(host)
    if not name:
        return False
    for word in text.replace(",", " ").split():
        if word == "*":
            return True
        word = _name(word.lstrip("*").lstrip("."))
        if word and (name == word or name.endswith("." + word)):
            return True
    return False


#: Said once: the environment's no_proxy kept from the player, or not.
_no_proxy_said: list[str] = []


def keep_no_proxy_from_player() -> str:
    """Take the environment's ``no_proxy`` out of this process's own
    environment before libmpv runs here, and say what was done ("" when
    there was nothing to do). FFmpeg inside libmpv reads ``getenv
    ("no_proxy")`` for every connection even with the player's http-proxy
    set: every host it names - localhost, 127.0.0.1, a home name, a
    provider's own domain - was connected to past the bridge, so the guard
    never saw an HLS segment, key or redirect there. FFmpeg reads that
    lower-case name alone.

    Only the C environment changes (os.unsetenv / os.putenv): Python's
    os.environ keeps both names as they were, so the app's own requests
    (requests' and urllib's proxy bypass) and system_proxy read exactly
    what they did, and a program started with an environment of the app's
    making (core/xdg.system_env, a recorder's) gets it as before. A program
    started with none gets the same value as ``NO_PROXY``, which every
    reader but FFmpeg takes when the lower-case name is not there - as
    curl and Python do, the lower-case value first. On Windows names are
    one whatever their case, so nothing can be taken from FFmpeg alone
    there: said once, nothing changed (docs/SECURITY.md)."""
    value = os.environ.get("no_proxy") or ""
    if not value.strip():
        return ""
    if os.name != "posix":
        what = "kept"
        if not _no_proxy_said:
            _no_proxy_said.append(what)
            log.warning("net bridge: the environment's no_proxy names hosts the player connects "
                        "to past the bridge on this system")
        return what
    try:
        os.unsetenv("no_proxy")
        os.putenv("NO_PROXY", value)
    except OSError as e:
        log.warning("net bridge: the environment's no_proxy not kept from the player (%s)", e)
        return "kept"
    if not _no_proxy_said:
        _no_proxy_said.append("taken")
        log.info("net bridge: the environment's no_proxy kept from the player - every stream "
                 "of a source on the internet goes through the bridge; the app's own requests "
                 "read it as before")
    return "taken"


def system_proxy(url: str) -> str:
    """The proxy FFmpeg itself takes a stream at *url* through when it is
    handed none: the environment's http_proxy - an http:// one only - unless
    no_proxy names the host, and never for this computer's own servers,
    which a proxy elsewhere cannot reach. "" for none. A program the app
    starts on a stream reads the bridge from http_proxy instead, so the
    bridge goes on through this one (stream_proxy) - the way out stays the
    system's."""
    proxy = os.environ.get("http_proxy") or ""
    where = net_route.url_host(url)
    if not proxy.startswith("http://") or where is None or _loopback(url):
        return ""
    return "" if _no_proxy_names(os.environ.get("no_proxy") or "", where[1]) else proxy


def effective_proxy(given: str, url: str) -> str:
    """The proxy FFmpeg goes through for *url* when handed *given* (its
    http_proxy option, "" for none): an http:// one; another - a socks or an
    https one - none, FFmpeg connects itself past it; with none handed, the
    environment's (system_proxy)."""
    if given:
        return given if given.startswith("http://") else ""
    return system_proxy(url)


def stream_proxy(source: dict | None, url: str, n: object = None) -> str:
    """The proxy a stream of *source* at *url* goes out through, as the
    player takes it: Nerd's while "Streams through the proxy too" is on
    (core/nerd.Nerd.proxy), else the environment's - each as FFmpeg would
    take it (effective_proxy). What a bridge for a program the app starts
    goes on through, in place of the -http_proxy it was once handed."""
    from . import nerd
    m: Any = nerd.current() if n is None else n
    px = m.proxy(source, url) if m.on and m.flag("nerd_proxy_player", True) else ""
    return effective_proxy(px, url)


def _loopback(url: str) -> bool:
    host = (net_route.url_host(url) or ("", "", 0))[1].strip("[]")
    return host == "localhost" or host == "::1" or host.startswith("127.")


#: Said once each: the player played without the guard for want of a bridge.
_player_said: set[str] = set()


def player_proxy(source: dict | None, url: str, proxy: str = "", n: object = None) -> str:
    """The in-app player's http-proxy for a stream of *source* at *url* that
    is not on a Nerd route (address_for): for an http(s) stream of a source
    on the internet - Nerd or not - guard_for's bridge, through *proxy* (the
    person's, as stream_options would hand it) or else the environment's, as
    FFmpeg itself would have gone (effective_proxy); with no route of its
    own (the bridge only guards). Anything else - this computer's own
    servers (the rewind buffer's, AceStream's engine), a file, a source of
    the home network - *proxy* as it is. Set in the app's own process, an
    option of the mpv core and no program's argument. When the bridge cannot
    start, *proxy* as before and one line in the log: never no playback."""
    if net_route.url_host(url) is None or _loopback(url):
        return proxy
    if not policy_for(source, url).internet:
        return proxy
    bridge = guard_for(source, url, n, proxy=effective_proxy(proxy, url), route=net_route.INACTIVE,
                       sealed=False)
    if bridge is not None:
        return bridge.address
    if "player" not in _player_said:
        _player_said.add("player")
        log.warning("net bridge: the player connects itself, unguarded, until a bridge starts")
    return proxy


# -- what a program the app starts is handed --------------------------------------

@dataclass
class Handoff:
    """How a program the app starts (ffmpeg, ffprobe) reads a stream
    (``hand_over``): *address* in place of the real one - an alias through
    *bridge*, a private list that names it (*listed*: player_exec
    .private_list, read as ffmpeg_protocols says), or the address itself
    where it is a file's or a multicast group's - and *env*, its whole
    environment then (None: the app's own). ``close`` once the program is
    done: the alias answers no more, the list is gone."""

    address: str = field(repr=False)
    env: dict[str, str] | None = field(default=None, repr=False)
    bridge: Bridge | None = None
    listed: bool = False

    @property
    def bridged(self) -> bool:
        return self.bridge is not None

    def close(self) -> None:
        if self.bridge is not None:
            self.bridge.forget(self.address)
        if self.listed:
            player_exec.drop_file(self.address)


_held_said: set[tuple[str, ...]] = set()


def hand_over(source: dict | None, url: str, headers: dict[str, str] | None = None,
              n: object = None, proxy: str | None = None, pick: Any = None) -> Handoff | None:
    """What a program the app starts is handed for the stream of *source*
    at *url*: an http(s) address as an alias of guard_for's bridge - which
    goes out through *proxy* (stream_proxy's when None) and adds the
    source's own *headers* to what it reads - the bridge in the program's
    environment alone; anything else as it is (the caller's own rules for a
    file or a tuner's address). The program's arguments name nothing of the
    address, its login, the proxy or a header that may hold a token: the
    caller hands it only split_headers's safe ones. Another network address
    but a multicast group's (player_exec.handed_privately) in a private list
    instead: a token may stand in an rtsp or rtmp address's path. None when
    an address cannot be handed over that way - the program is then not
    started, and the feature says why. *pick*: the stream's manifest handed
    on with one picture quality (Bridge.alias)."""
    if net_route.url_host(url) is None:
        if not player_exec.handed_privately(url):
            return Handoff(url)
        listed = player_exec.private_list(url)
        return Handoff(listed, listed=True) if listed else None
    px = stream_proxy(source, url, n) if proxy is None else proxy
    bridge = guard_for(source, url, n, proxy=px, headers=headers)
    if bridge is None:
        return None
    try:
        alias = bridge.alias(url, source, pick=pick)
    except ValueError:
        return None
    _safe, held = split_headers(headers)
    said = tuple(sorted(h.lower() for h in held))
    if said and said not in _held_said and len(_held_said) < _SAID_MAX:
        _held_said.add(said)
        log.info("net bridge: %s go to the stream's own server and plain http only - not into "
                 "a tunnel to another https host, where a program's arguments would show them",
                 ", ".join(held))
    return Handoff(alias, {**os.environ, **child_env(bridge)}, bridge)


def route_bridge(source: dict | None, url: str, n: object = None,
                 upstream: str = "") -> Bridge | None:
    """The route's bridge for a stream of *source* at *url*, or None when
    its route changes nothing there (the player connects as it always did).
    The bridge guards where the stream's connections land as guard_for's.
    *upstream*: the person's http proxy it goes on through ("" none) - for
    a host the route pins (checks_pin), whose pin only the bridge compares;
    None for one a bridge cannot go through."""
    route = net_route.route_for(source, n)
    where = net_route.url_host(url)
    if not route.active or where is None:
        return None
    scheme, host, port = where
    if not route.bridges(scheme, host, port):
        return None
    try:
        return bridge_for(route, policy_for(source, url), upstream)
    except ValueError as e:
        log.warning("net bridge: not through that proxy (%s)", e)
        return None
    except OSError as e:
        log.warning("net bridge: not started (%s) - the player connects itself", e)
        return None


def address_for(source: dict | None, url: str, n: object = None, upstream: str = "") -> str:
    """route_bridge's address (its key in it), "" for none."""
    bridge = route_bridge(source, url, n, upstream)
    return bridge.address if bridge is not None else ""


def bridge_at(address: str) -> Bridge | None:
    """The bridge whose address (its key in it) is *address*, while it
    runs; None for any other - the player's alias made on the very bridge
    it goes through (core/nerd.py ``_alias_for``)."""
    if not address:
        return None
    with _lock:
        return next((b for b in _bridges.values() if not b.closed and b.address == address),
                    None)
