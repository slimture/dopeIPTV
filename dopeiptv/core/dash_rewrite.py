"""A DASH manifest's absolute addresses, handed to the app's bridge.

The same as core/hls_rewrite.py does for an HLS playlist: a program reading
a stream through the bridge (core/net_bridge.py) makes the TLS connection
itself to every https host a manifest names in full - a CDN in a BaseURL,
a segment's whole address - and the recorder's ffmpeg, a cast's converter
or a ClearKey channel decrypted here check no certificate there. So the
bridge puts each absolute http(s) address an MPD names in a form it reads
itself (``rewrite``; net_bridge.Bridge._host_alias): the bridge then makes
that connection, judged where it lands, with the host's own trust.

Where FFmpeg's DASH reader (libavformat's dashdec.c, through libxml2) takes
an address, and so what is rewritten:

- the text of every BaseURL element, at any level, and of Location -
  libxml2's content of the element: its text, entities and CDATA read, its
  comments and child tags left out; an element named in any case and with
  any prefix (dashdec compares local names without regard to case);
- the attributes media, initialization, sourceURL and index of
  SegmentTemplate, SegmentURL, Initialization and RepresentationIndex -
  by their local name, as libxml2's xmlGetProp finds them whatever their
  prefix;
- an address absolute as core/hls_rewrite.absolute has it: http:// or
  https://, or a scheme-relative "//host/..." on the real address's scheme
  (*scheme*), which FFmpeg would resolve against the alias's plain http.

Read as from outside: only a manifest whose root is MPD, in UTF-8 (or
ASCII: the byte places are those of what expat read), at most ``MAX_BYTES``,
no DTD and so no entity of its own (core/safe_xml.py), at most ``MAX_DEPTH``
levels and ``MAX_ELEMENTS`` elements; a result past ``OUT_MAX`` is not
made. Every byte but a rewritten value is the server's own; a value goes in
escaped as XML wants it. What cannot be rewritten so - another encoding, a
manifest past a bound, one expat refuses - goes on as it came, and a bridge
handed to a program that checks no certificate itself refuses a tunnel to
what it names (net_bridge.Bridge's *sealed*): never fetched unchecked.
"""

from __future__ import annotations

from typing import Any, Callable

from .hls_rewrite import OUT_MAX, absolute

#: The largest manifest rewritten (the bridge reads no more: PICK_MAX).
MAX_BYTES = 2 * 1024 * 1024
#: The deepest an MPD may nest (a real one: 5 or 6).
MAX_DEPTH = 32
#: The most elements read.
MAX_ELEMENTS = 100_000
#: Elements whose text is an address (local names, any case).
TEXT_ELEMENTS = frozenset({"baseurl", "location"})
#: Elements whose attributes are, and those attributes (local names, as
#: libxml2 compares them: their own case).
ATTR_ELEMENTS = frozenset({"segmenttemplate", "segmenturl", "initialization",
                           "representationindex"})
ADDRESS_ATTRS = frozenset({"media", "initialization", "sourceURL", "index"})
#: The longest text of an element read as an address; a longer one is left
#: as it is (and a sealed bridge refuses what it names).
TEXT_MAX = 16 * 1024
_WS = b" \t\r\n"


class _Unsafe(Exception):
    """A manifest this module will not rewrite (a bound, a shape)."""


def is_mpd(body: bytes) -> bool:
    """Whether *body* looks like a DASH manifest (its first 64 KiB name an
    MPD element) - the root is checked when it is read."""
    head = bytes(body[:65536]).lower()
    return b"<mpd" in head or b":mpd" in head


def _local(name: str) -> str:
    return name.rsplit(":", 1)[-1]


def _escape(text: str, quote: str = "") -> str:
    out = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    if quote == '"':
        out = out.replace('"', "&quot;")
    elif quote == "'":
        out = out.replace("'", "&apos;")
    return out


def _tag_end(body: bytes, at: int) -> tuple[int, list[tuple[str, int, int]]]:
    """The start tag at *at* (well-formed: expat read it): the place of its
    closing ">" and each attribute's (name, where its value begins, where
    it ends) - between its quotes."""
    n = len(body)
    i = at + 1
    while i < n and body[i] not in _WS and body[i] not in b"/>":
        i += 1
    attrs: list[tuple[str, int, int]] = []
    while i < n:
        while i < n and body[i] in _WS:
            i += 1
        if i >= n:
            break
        if body[i] == 0x3E:                         # ">"
            return i, attrs
        if body[i] == 0x2F:                         # "/>"
            return i + 1, attrs
        start = i
        while i < n and body[i] != 0x3D and body[i] not in _WS:
            i += 1
        name = body[start:i].decode("utf-8")
        while i < n and body[i] != 0x3D:
            i += 1
        i += 1
        while i < n and body[i] in _WS:
            i += 1
        if i >= n or body[i] not in b"\"'":
            raise _Unsafe("an attribute without quotes")
        quote = body[i]
        end = body.find(bytes([quote]), i + 1)
        if end < 0:
            raise _Unsafe("an attribute that does not end")
        attrs.append((name, i + 1, end))
        i = end + 1
    raise _Unsafe("a tag that does not end")


def _utf8(body: bytes) -> bool:
    from .manifest_pick import _utf8 as utf8
    return utf8(body)


def rewrite(body: bytes, alias_of: Callable[[str], str | None],
            scheme: str = "") -> bytes | None:
    """*body* - a DASH manifest read from an address of *scheme* - with each
    absolute http(s) address it names where FFmpeg takes one (the module's
    docstring) replaced by what *alias_of* gives for it (None: left as it
    is). None when nothing changed, *body* is no MPD this module rewrites,
    or the result would be larger than OUT_MAX."""
    if (not isinstance(body, (bytes, bytearray)) or len(body) > MAX_BYTES
            or b"\x00" in body[:1024] or not is_mpd(body)):
        return None
    body = bytes(body)
    if not _utf8(body):
        return None             # another encoding: its byte places are not expat's
    try:
        edits = _edits(body, alias_of, scheme)
    except _Unsafe:
        return None
    if not edits:
        return None
    out = bytearray()
    at = 0
    for start, end, new in sorted(edits):
        if start < at:
            return None         # two values over one another: none of it
        out += body[at:start]
        out += new
        at = end
        if len(out) > OUT_MAX:
            return None
    out += body[at:]
    return bytes(out) if len(out) <= OUT_MAX else None


def _edits(body: bytes, alias_of: Callable[[str], str | None],
           scheme: str) -> list[tuple[int, int, bytes]]:
    import xml.parsers.expat as expat

    from . import safe_xml
    try:
        safe_xml.refuse_dtd(body, "a manifest")
    except Exception as e:
        raise _Unsafe("a DTD") from e

    def swap(value: str) -> str | None:
        url = absolute(value, scheme)
        if url is None:
            return None
        new = alias_of(url)
        return new if isinstance(new, str) and new.isascii() and new else None

    parser = expat.ParserCreate()
    edits: list[tuple[int, int, bytes]] = []
    #: Each open element: its local name (lower case), where its content
    #: begins, and its text so far when it is one whose text is an address
    #: (its parts, then their length; None past TEXT_MAX).
    stack: list[tuple[str, int, list[Any] | None]] = []
    count = [0]
    root: list[str] = []

    def start(name: str, attrs: dict[str, str]) -> None:
        count[0] += 1
        if len(stack) >= MAX_DEPTH or count[0] > MAX_ELEMENTS:
            raise _Unsafe("too deep or too many")
        local = _local(name).lower()
        if not root:
            root.append(local)
            if local != "mpd":
                raise _Unsafe("no MPD")
        at = parser.CurrentByteIndex
        close, raw = _tag_end(body, at)
        if local in ATTR_ELEMENTS:
            for key, a, b in raw:
                if (_local(key) not in ADDRESS_ATTRS or key not in attrs
                        or key.startswith("xmlns")):
                    continue
                new = swap(attrs[key])
                if new is not None:
                    quote = chr(body[a - 1])
                    edits.append((a, b, _escape(new, quote).encode("ascii")))
        stack.append((local, close + 1, [[], 0] if local in TEXT_ELEMENTS else None))

    def text(data: str) -> None:
        for _name, _at, held in stack:
            if held is not None and held[0] is not None:
                held[1] += len(data)
                if held[1] > TEXT_MAX:
                    held[0] = None
                else:
                    held[0].append(data)

    def end(_name: str) -> None:
        _local_name, inner, held = stack.pop()
        if held is None or not held[0]:
            return
        new = swap("".join(held[0]).rstrip(" \t\r\n"))
        if new is not None:
            edits.append((inner, parser.CurrentByteIndex, _escape(new).encode("ascii")))

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = text
    try:
        parser.Parse(body, True)
    except (expat.ExpatError, ValueError, UnicodeError, RecursionError) as e:
        raise _Unsafe(type(e).__name__) from e
    return edits
