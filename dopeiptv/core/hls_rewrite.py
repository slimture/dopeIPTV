"""An HLS playlist's absolute addresses, handed to the app's bridge.

A program reading a stream through the bridge (core/net_bridge.py) makes
the TLS connection itself to every https host a playlist names in full -
a segment, a key, a variant on a CDN, or the stream's own server written
out whole - through a tunnel the bridge cannot look into: the recorder's
ffmpeg checks no certificate there (it takes no TLS option for the alias
it reads over plain http), and a server whose certificate the source pins
is never tunnelled to at all. So the bridge reads an alias's playlist
before handing it on and puts each absolute http(s) address it names in a
form the bridge reads itself (``rewrite``; net_bridge.Bridge._host_alias):
the bridge then makes that connection, judged where it lands, with the
host's own trust - the pin, the authorities, or as the player would.

Outside data, read as such: only a playlist (``#EXTM3U`` first), line by
line, no regular expression; the addresses in a URI line and in a tag's
``URI="..."`` attribute, an http(s) one written in ASCII alone; a line
longer than ``LINE_MAX`` left as it is; a result past ``OUT_MAX`` not made.
What is not rewritten goes on as it came - and is read as it always was,
through a tunnel the client checks (or, to a pinned server, refused).
"""

from __future__ import annotations

from typing import Callable

#: A line longer than this is left as it is.
LINE_MAX = 16 * 1024
#: The most a rewritten playlist may grow to; past it, none is made.
OUT_MAX = 8 * 1024 * 1024
_BOM = b"\xef\xbb\xbf"
_SCHEMES = ("http://", "https://")


def is_playlist(body: bytes) -> bool:
    """Whether *body* is an HLS playlist: ``#EXTM3U`` first, past a UTF-8
    mark and blank space."""
    return body[:1024].lstrip(b" \t\r\n").removeprefix(_BOM).lstrip(b" \t\r\n") \
        .startswith(b"#EXTM3U")


def _absolute(value: str, alias_of: Callable[[str], str | None]) -> str | None:
    """*value*'s replacement when it is an absolute http(s) address written
    in ASCII and *alias_of* gives one; else None."""
    if not value.isascii() or not value[:8].lower().startswith(_SCHEMES):
        return None
    new = alias_of(value)
    return new if isinstance(new, str) and new.isascii() and new else None


def _tag(text: str, alias_of: Callable[[str], str | None]) -> str | None:
    """A tag line with the addresses in its URI="..." attributes replaced;
    None when none was."""
    out: list[str] = []
    i = 0
    changed = False
    while True:
        j = text.find('URI="', i)
        if j < 0:
            break
        start = j + 5
        end = text.find('"', start)
        if end < 0:
            break
        new = None
        if j > 0 and text[j - 1] in ":,":       # an attribute's own name, not X-URI
            new = _absolute(text[start:end], alias_of)
        if new is None:
            out.append(text[i:end + 1])
        else:
            changed = True
            out.append(text[i:start] + new + '"')
        i = end + 1
    if not changed:
        return None
    out.append(text[i:])
    return "".join(out)


def _line(text: str, alias_of: Callable[[str], str | None]) -> str | None:
    stripped = text.strip()
    if not stripped:
        return None
    if stripped.startswith("#"):
        return _tag(text, alias_of)
    new = _absolute(stripped, alias_of)
    if new is None:
        return None
    lead = text[:len(text) - len(text.lstrip())]
    trail = text[len(text.rstrip()):]
    return lead + new + trail


def rewrite(body: bytes, alias_of: Callable[[str], str | None]) -> bytes | None:
    """*body* - an HLS playlist - with each absolute http(s) address it
    names replaced by what *alias_of* gives for it (None: left as it is).
    None when nothing changed, *body* is no playlist, or the result would
    be larger than OUT_MAX. Every line kept where it is, with its own end."""
    if not is_playlist(body):
        return None
    out: list[bytes] = []
    size = 0
    changed = False
    for raw in body.split(b"\n"):
        cr = raw.endswith(b"\r")
        line = raw[:-1] if cr else raw
        if len(line) <= LINE_MAX:
            # latin-1: every byte stands for itself, so what is not
            # replaced goes back exactly as it came.
            new = _line(line.decode("latin-1"), alias_of)
            if new is not None:
                line = new.encode("latin-1")
                changed = True
        out.append(line + b"\r" if cr else line)
        size += len(out[-1]) + 1
        if size > OUT_MAX:
            return None
    return b"\n".join(out) if changed else None
