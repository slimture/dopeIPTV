"""One picture quality out of a stream's manifest, no Qt.

What the app's bridge hands ffmpeg when ffmpeg reads an adaptive stream
(core/net_bridge.py, ``Bridge.alias``'s *pick*, ``picker``). Through a
private list (core/decrypt_here.py) an encrypted stream's keys go to ffmpeg
as its concat list's options, never as its arguments, and FFmpeg's concat
reader opens the stream's own reader with every version of it wanted - it
never passes on which streams ffmpeg leaves unused: a DASH manifest with
five qualities was downloaded five times over. A recording of an HLS
channel whose variants each carry their sound fetched two of them - the
best picture's and the first sound's (core/recording.py) -, and server
mode's copy every one, each picture copied (core/restream.py). So the
manifest ffmpeg reads names one picture:

- DASH (``pick_mpd``): of every video Representation in a Period the one the
  person's cap allows (core/hls_cap.py: the most lines, the most bits per
  second, or the lowest), else the best; its AdaptationSet alone among the
  video ones, with that Representation alone. Of the audio AdaptationSets
  one per language: the programme's own sound before a commentary or a
  description, then AAC, AC-3, E-AC-3 before any other (a stream offering
  each language as AAC and as Opus was fetched twice over), with its best
  Representation. Subtitle and picture sets go: an MPEG-TS cannot carry
  WebVTT or TTML, and the rewind buffer is a transport stream.
- HLS (``pick_m3u8``): of a master playlist's variants the one the cap allows,
  else the best; its audio and video renditions kept, every other variant,
  the I-frame lists and the subtitles left out. A media playlist is as it is.

None whenever nothing is to be changed or the manifest cannot be read: the
bridge then hands it on as it came. Read as from outside - at most
``MAX_BYTES``, no DTD (core/safe_xml.py), at most ``MAX_DEPTH`` levels and
``MAX_ELEMENTS`` elements, linear patterns, numbers through core/num.py.
What is kept of an MPD is its server's own bytes: the elements it does
without are cut out where expat found them, nothing written anew.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from .hls_cap import Cap
from .num import whole

#: The largest manifest picked from (stream_extras.MANIFEST_MAX's size).
MAX_BYTES = 2 * 1024 * 1024
#: The deepest an MPD may nest to be picked from (a real one: 5 or 6).
MAX_DEPTH = 32
#: The most elements of an MPD read.
MAX_ELEMENTS = 100_000
#: The most lines of a master playlist read.
MAX_LINES = 20_000
#: A 1080p picture coded as 1088 lines still counts as 1080 (hls_cap's).
_SLACK = 16

_VIDEO_CODECS = ("avc", "hvc", "hev", "vp8", "vp9", "vp09", "av01", "dvh", "dva", "mp4v")
_AUDIO_CODECS = ("mp4a", "ac-3", "ec-3", "ac-4", "opus", "flac", "dtsc", "mp3")
_TEXT_CODECS = ("stpp", "wvtt", "tx3g", "ttml")


def picker(cap: Cap | None = None) -> Callable[[bytes], bytes | None]:
    """A bridge alias's *pick* (core/net_bridge.py, ``Bridge.alias``):
    *cap*'s quality - what the player plays, for the rewind buffer - else
    the best, as ffmpeg itself picks a recording's picture."""
    return lambda body: pick(body, cap)


def pick(body: bytes, cap: Cap | None = None) -> bytes | None:
    """*body* - a DASH manifest or an HLS playlist, as its server sent it -
    with one picture quality, or None to hand it on as it came."""
    if not isinstance(body, (bytes, bytearray)) or len(body) > MAX_BYTES:
        return None
    head = bytes(body[:1024]).lstrip(b"\xef\xbb\xbf \t\r\n")
    if head.startswith(b"#EXTM3U"):
        return pick_m3u8(bytes(body), cap)
    if b"<MPD" in bytes(body[:65536]) or b":MPD" in bytes(body[:65536]):
        return pick_mpd(bytes(body), cap)
    return None


# -- choosing ---------------------------------------------------------------------

def _choose(options: list[tuple[int, int, Any]], cap: Cap | None) -> Any:
    """The (bandwidth, lines, item) *cap* asks for: within its lines and bits
    the most bits, the lowest when it says so - the lowest of all when none
    fits; the most bits without a cap."""
    if not options:
        return None
    c = cap or Cap()
    if c.lowest:
        return min(options, key=lambda o: (o[0], o[1]))[2]
    fits = [o for o in options
            if (not c.height or not o[1] or o[1] <= c.height + _SLACK)
            and (not c.bits or not o[0] or o[0] <= c.bits)]
    if not fits:
        return min(options, key=lambda o: (o[0], o[1]))[2]
    return max(fits, key=lambda o: (o[0], o[1]))[2]


def _lines(width: int, height: int) -> int:
    """A picture's lines as a 16:9 one would have them (hls_cap's measure):
    a 1920x800 film is 1080 lines."""
    if width <= 0:
        return height
    return max(height, (width * 9 + 15) // 16)


# -- DASH -------------------------------------------------------------------------

class _Node:
    """An element of the manifest as expat met it: its local name, its plain
    attributes, its children and where its bytes begin and end."""

    __slots__ = ("name", "attrs", "kids", "start", "end", "filled")

    def __init__(self, name: str, attrs: dict[str, str], start: int) -> None:
        self.name = name
        self.attrs = attrs
        self.kids: list[_Node] = []
        self.start = start
        self.end = start
        self.filled = False         # text or a child between its tags

    def get(self, key: str) -> str | None:
        return self.attrs.get(key)

    def children(self, name: str) -> list[_Node]:
        return [k for k in self.kids if k.name == name]


class _TooDeep(Exception):
    pass


def _parse(body: bytes) -> _Node | None:
    """The manifest's elements with their byte ranges in *body* (expat, the
    reader the real parse uses; no DTD - core/safe_xml.py), or None."""
    import xml.parsers.expat as expat

    from . import safe_xml
    try:
        safe_xml.refuse_dtd(body, "a manifest")
    except Exception:
        return None
    parser = expat.ParserCreate(namespace_separator="}")
    stack: list[_Node] = []
    count = [0]
    root: list[_Node] = []

    def start(name: str, attrs: dict[str, str]) -> None:
        count[0] += 1
        if len(stack) >= MAX_DEPTH or count[0] > MAX_ELEMENTS:
            raise _TooDeep()
        node = _Node(name.rsplit("}", 1)[-1], {k: v for k, v in attrs.items() if "}" not in k},
                     parser.CurrentByteIndex)
        if stack:
            stack[-1].filled = True
            stack[-1].kids.append(node)
        else:
            root.append(node)
        stack.append(node)

    def end(_name: str) -> None:
        node = stack.pop()
        at = parser.CurrentByteIndex
        if node.filled:
            close = body.find(b">", at)
            node.end = close + 1 if close >= 0 else len(body)
        elif body[max(0, at - 2):at] == b"/>":
            node.end = at           # <a/>: expat stands just past its "/>"
        else:
            close = body.find(b">", at)     # <a></a>: at its end tag
            node.end = close + 1 if close >= 0 else at

    def text(data: str) -> None:
        if stack and data.strip():
            stack[-1].filled = True

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = text
    try:
        parser.Parse(body, True)
    except (_TooDeep, expat.ExpatError, ValueError, UnicodeError, RecursionError):
        return None
    return root[0] if root else None


def _kind(aset: _Node) -> str:
    """"video", "audio", "text", "image" or "" for an AdaptationSet, by its
    contentType, its mimeType or its codecs - its first Representation's
    where the set says nothing."""
    reps = aset.children("Representation")
    first = reps[0] if reps else None
    words = " ".join(str(v).lower() for v in (
        aset.get("contentType"), aset.get("mimeType"), aset.get("codecs"),
        first.get("mimeType") if first is not None else "",
        first.get("codecs") if first is not None else "") if v)
    for kind in ("video", "audio", "text", "image"):
        if kind in words:
            return kind
    if any(c in words for c in _TEXT_CODECS):
        return "text"
    if any(c in words for c in _VIDEO_CODECS):
        return "video"
    if any(c in words for c in _AUDIO_CODECS):
        return "audio"
    return ""


def _num(el: _Node, name: str, parent: _Node | None = None) -> int:
    value = el.get(name)
    if value is None and parent is not None:
        value = parent.get(name)
    return whole(value, 0, lo=0, hi=1 << 40)


#: Sound a transport stream carries everywhere, the first the most widely
#: (a Chromecast, a TV, any player): AAC, then AC-3, then E-AC-3.
_SOUND_ORDER = ("mp4a", "ac-3", "ec-3")
#: A set's role that is not the programme's own sound.
_SIDE_ROLES = ("commentary", "description", "alternate", "supplementary", "dub")


def _codecs(aset: _Node) -> str:
    reps = aset.children("Representation")
    return " ".join(str(v).lower() for v in (
        aset.get("codecs"), *(r.get("codecs") for r in reps)) if v)


def _sound_rank(aset: _Node, lowest: bool) -> tuple[int, int, int]:
    """How an audio set is preferred among those of its language: the
    programme's own sound before a commentary or a description, a codec a
    transport stream carries everywhere, then its best quality."""
    roles = " ".join(str(r.get("value") or "").lower() for r in aset.children("Role"))
    side = int(any(w in roles for w in _SIDE_ROLES))
    words = _codecs(aset)
    codec = next((i for i, c in enumerate(_SOUND_ORDER) if c in words), len(_SOUND_ORDER))
    rates = [_num(r, "bandwidth") for r in aset.children("Representation")] or [0]
    rate = min(rates) if lowest else -max(rates)
    return side, codec, rate


def _cut_period(period: _Node, cap: Cap | None) -> list[tuple[int, int]]:
    """The byte ranges *period* loses: every picture but one, every audio
    set but one per language (``_sound_rank``) and that set's other
    qualities, its text and picture sets."""
    cuts: list[tuple[int, int]] = []
    sets = period.children("AdaptationSet")
    kinds = {id(s): _kind(s) for s in sets}
    videos: list[tuple[int, int, tuple[_Node, _Node]]] = []
    for s in sets:
        if kinds[id(s)] != "video":
            continue
        for rep in s.children("Representation"):
            lines = _lines(_num(rep, "width", s), _num(rep, "height", s))
            videos.append((_num(rep, "bandwidth"), lines, (s, rep)))
    chosen = _choose(videos, cap)
    lowest = bool(cap and cap.lowest)
    sound: dict[str, _Node] = {}
    for s in sets:
        if kinds[id(s)] == "audio":
            lang = str(s.get("lang") or "").strip().lower()
            if lang not in sound or _sound_rank(s, lowest) < _sound_rank(sound[lang], lowest):
                sound[lang] = s
    kept_sound = {id(s) for s in sound.values()}
    for s in sets:
        kind = kinds[id(s)]
        if kind in ("text", "image"):
            cuts.append((s.start, s.end))
        elif kind == "video" and chosen is not None:
            if s is not chosen[0]:
                cuts.append((s.start, s.end))
                continue
            cuts += [(r.start, r.end) for r in s.children("Representation") if r is not chosen[1]]
        elif kind == "audio":
            if id(s) not in kept_sound:
                cuts.append((s.start, s.end))
                continue
            reps = s.children("Representation")
            best = _choose([(_num(r, "bandwidth"), 0, r) for r in reps], Cap(lowest=lowest))
            cuts += [(r.start, r.end) for r in reps if r is not best]
    return cuts


_ENCODING = re.compile(rb"""\bencoding\s*=\s*["']([A-Za-z0-9._-]{1,40})["']""")


def _utf8(body: bytes) -> bool:
    """Whether *body* is read as UTF-8 (or plain ASCII): no XML declaration
    names another encoding - one it names that cannot be told, another."""
    import codecs
    head = body[3:] if body.startswith(b"\xef\xbb\xbf") else body
    if not head.startswith(b"<?xml"):
        return True
    end = head.find(b"?>", 0, 1024)
    decl = head[:end] if end >= 0 else head[:1024]
    if b"encoding" not in decl:
        return True
    m = _ENCODING.search(decl)
    if m is None:
        return False
    try:
        name = codecs.lookup(m.group(1).decode("ascii")).name
    except LookupError:
        return False
    return name in ("utf-8", "ascii")


def pick_mpd(body: bytes, cap: Cap | None = None) -> bytes | None:
    """A DASH manifest with one picture quality (the module's docstring) -
    the elements it does without cut out of it, every other byte as its
    server wrote it - or None to hand it on as it came."""
    if len(body) > MAX_BYTES or b"\x00" in body[:1024] or not _utf8(body):
        return None             # another encoding: its byte ranges are not cut here
    root = _parse(body)
    if root is None or root.name != "MPD":
        return None
    cuts: list[tuple[int, int]] = []
    for period in root.children("Period"):
        cuts += _cut_period(period, cap)
    cuts = sorted(c for c in cuts if 0 <= c[0] < c[1] <= len(body))
    if not cuts:
        return None
    out = bytearray()
    at = 0
    for a, b in cuts:
        if a < at:              # within one cut already
            continue
        out += body[at:a]
        at = b
    out += body[at:]
    return bytes(out)


# -- HLS --------------------------------------------------------------------------

_ATTR = re.compile(r'([A-Z0-9-]{1,64})=("[^"\r\n]{0,4096}"|[^,\r\n]{0,4096})')
_SIZE = re.compile(r"\A(\d{1,6})x(\d{1,6})\Z")


def _attrs(line: str) -> dict[str, str]:
    body = line.split(":", 1)[1] if ":" in line else ""
    out: dict[str, str] = {}
    for m in _ATTR.finditer(body):
        value = m.group(2)
        if value.startswith('"') and value.endswith('"') and len(value) >= 2:
            value = value[1:-1]
        out.setdefault(m.group(1), value)
    return out


def pick_m3u8(body: bytes, cap: Cap | None = None) -> bytes | None:
    """A master playlist with one variant (the module's docstring), or None:
    a media playlist, one variant already, or a list that cannot be read."""
    if len(body) > MAX_BYTES:
        return None
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        return None
    # HLS's own line ends alone, "\n" or "\r\n" - never what else Python
    # takes for one ("\u2028", "\x1c"...), which a player reads as text.
    lines = [line[:-1] if line.endswith("\r") else line for line in text.split("\n")]
    if lines and not lines[-1]:
        lines.pop()
    if len(lines) > MAX_LINES or not lines or not lines[0].lstrip("﻿").startswith("#EXTM3U"):
        return None
    variants: list[tuple[int, int, int]] = []        # (bandwidth, lines, index)
    i = 0
    while i < len(lines):
        if lines[i].startswith("#EXT-X-STREAM-INF:"):
            j = i + 1
            while j < len(lines) and (not lines[j].strip() or lines[j].startswith("#")):
                if lines[j].startswith("#EXT-X-STREAM-INF:"):
                    break
                j += 1
            if j < len(lines) and not lines[j].startswith("#"):
                a = _attrs(lines[i])
                bw = whole(a.get("BANDWIDTH"), 0, lo=0, hi=1 << 40)
                size = _SIZE.match(a.get("RESOLUTION", ""))
                h = _lines(int(size.group(1)), int(size.group(2))) if size else 0
                variants.append((bw, h, i))
            i = j
            continue
        i += 1
    if len(variants) < 2:
        return None
    keep = _choose(variants, cap)
    chosen = _attrs(lines[keep])
    audio, video = chosen.get("AUDIO"), chosen.get("VIDEO")
    out: list[str] = []
    skip_uri = False
    for n, line in enumerate(lines):
        # A variant left out goes with its address - but a variant with no
        # address before the next one takes none of the next with it.
        if skip_uri and not line.startswith("#EXT-X-STREAM-INF:"):
            if line.strip() and not line.startswith("#"):
                skip_uri = False
            continue
        skip_uri = False
        if line.startswith("#EXT-X-STREAM-INF:"):
            if n != keep:
                skip_uri = True
                continue
        elif line.startswith("#EXT-X-I-FRAME-STREAM-INF:"):
            continue
        elif line.startswith("#EXT-X-MEDIA:"):
            a = _attrs(line)
            kind = a.get("TYPE", "")
            if kind in ("SUBTITLES", "CLOSED-CAPTIONS"):
                continue
            if kind == "AUDIO" and a.get("GROUP-ID") != audio:
                continue
            if kind == "VIDEO" and a.get("GROUP-ID") != video:
                continue
        out.append(line)
    return ("\n".join(out) + "\n").encode("utf-8")
