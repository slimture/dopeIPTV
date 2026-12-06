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

Read as FFmpeg's HLS reader reads it (libavformat's hls.c, ff_get_line and
ff_parse_key_value), so that what it takes for an address is what is
rewritten:

- a line ends at "\\n", "\\r" ("\\r\\n" as one) or a NUL; FFmpeg keeps a
  line's first ``FFMPEG_LINE`` bytes and drops the rest, and so does a
  rewritten line;
- a line that does not begin with "#" is an address, its trailing blanks
  not part of it;
- a tag's attributes are key=value pairs parted by commas and blanks, a
  value quoted (a backslash taking the next character as it is) or not
  (to the next comma or blank); the key ``URI=`` exactly is an address;
- an address is absolute when it begins with http:// or https:// (in any
  case), or - scheme-relative - with "//", which FFmpeg resolves against
  the alias it reads (plain http) and so is put on the scheme of the real
  address (*scheme*): an https stream's "//cdn/x" is https://cdn/x.

No regular expression; only a playlist (``#EXTM3U`` first) is read, a
result past ``OUT_MAX`` is not made. What is not rewritten goes on as it
came; a bridge handed to a program that checks no certificate itself
refuses a tunnel to what it names (net_bridge.Bridge's *sealed*).
"""

from __future__ import annotations

from typing import Callable

#: The bytes of a line FFmpeg keeps (MAX_URL_SIZE - 1); the rest it drops.
FFMPEG_LINE = 4095
#: The most a rewritten playlist may grow to; past it, none is made.
OUT_MAX = 8 * 1024 * 1024
_BOM = b"\xef\xbb\xbf"
_SCHEMES = ("http://", "https://")
_ENDS = (b"\n", b"\r", b"\x00")
_BLANK = " \t\n\v\f\r"


def is_playlist(body: bytes) -> bool:
    """Whether *body* is an HLS playlist: ``#EXTM3U`` first, past a UTF-8
    mark and blank space."""
    return body[:1024].lstrip(b" \t\r\n").removeprefix(_BOM).lstrip(b" \t\r\n") \
        .startswith(b"#EXTM3U")


def lines(body: bytes) -> list[tuple[bytes, bytes]]:
    """*body*'s lines as FFmpeg reads them: (the line, how it ended - "\\n",
    "\\r", "\\r\\n", a NUL, or b"" at the end). Linear: each end found once."""
    out: list[tuple[bytes, bytes]] = []
    i, n = 0, len(body)
    found = {end: body.find(end) for end in _ENDS}
    while i < n:
        for end, at in found.items():
            if 0 <= at < i:
                found[end] = body.find(end, i)
        ats = [at for at in found.values() if at >= 0]
        if not ats:
            out.append((body[i:], b""))
            break
        j = min(ats)
        end = body[j:j + 1]
        if end == b"\r" and body[j + 1:j + 2] == b"\n":
            end = b"\r\n"
        out.append((body[i:j], end))
        i = j + len(end)
    return out


def absolute(value: str, scheme: str = "") -> str | None:
    """The whole address *value* stands for when it is an absolute http(s)
    one written in ASCII - a scheme-relative "//host/..." on *scheme*, the
    real address's -, else None."""
    if not value.isascii():
        return None
    if value[:8].lower().startswith(_SCHEMES):
        return value
    if value.startswith("//") and scheme in ("http", "https"):
        return f"{scheme}:{value}"
    return None


def _attributes(text: str, swap: Callable[[str], str | None]) -> str | None:
    """A tag's attributes (*text*, after its first ":") with each URI=
    value *swap* gives another for replaced, read as ff_parse_key_value
    reads them; None when none was."""
    out: list[str] = []
    done = pos = 0
    n = len(text)
    changed = False
    while True:
        while pos < n and (text[pos] in _BLANK or text[pos] == ","):
            pos += 1
        if pos >= n:
            break
        eq = text.find("=", pos)
        if eq < 0:
            break
        key = text[pos:eq + 1]
        start = eq + 1
        chars: list[str] = []
        if start < n and text[start] == '"':
            q = start + 1
            while q < n and text[q] != '"':
                if text[q] == "\\":
                    if q + 1 >= n:
                        break
                    chars.append(text[q + 1])
                    q += 2
                else:
                    chars.append(text[q])
                    q += 1
            end = q + 1 if q < n and text[q] == '"' else q
        else:
            q = start
            while q < n and not (text[q] in _BLANK or text[q] == ","):
                q += 1
            chars.append(text[start:q])
            end = q
        if key == "URI=":
            new = swap("".join(chars))
            if new is not None:
                out.append(text[done:start] + '"' + new + '"')
                done = end
                changed = True
        pos = max(end, pos + 1)
    if not changed:
        return None
    out.append(text[done:])
    return "".join(out)


def _line(text: str, swap: Callable[[str], str | None]) -> str | None:
    if text.startswith("#"):
        colon = text.find(":")
        if colon < 0:
            return None
        rest = _attributes(text[colon + 1:], swap)
        return None if rest is None else text[:colon + 1] + rest
    value = text.rstrip(_BLANK)
    if not value:
        return None
    new = swap(value)
    return None if new is None else new + text[len(value):]


def rewrite(body: bytes, alias_of: Callable[[str], str | None],
            scheme: str = "") -> bytes | None:
    """*body* - an HLS playlist read from an address of *scheme* - with each
    absolute http(s) address it names (``absolute``) replaced by what
    *alias_of* gives for it (None: left as it is). None when nothing changed, *body* is no playlist, or the
    result would be larger than OUT_MAX. Every line kept where it is, with
    its own end; one longer than FFMPEG_LINE read, and written, as FFmpeg
    keeps it."""
    if not is_playlist(body):
        return None

    def swap(value: str) -> str | None:
        url = absolute(value, scheme)
        if url is None:
            return None
        new = alias_of(url)
        return new if isinstance(new, str) and new.isascii() and new else None

    out: list[bytes] = []
    size = 0
    changed = False
    for line, end in lines(body):
        # latin-1: every byte stands for itself, so what is not replaced
        # goes back exactly as it came.
        new = _line(line[:FFMPEG_LINE].decode("latin-1"), swap)
        if new is not None:
            line = new.encode("latin-1")
            changed = True
        out.append(line + end)
        size += len(out[-1])
        if size > OUT_MAX:
            return None
    return b"".join(out) if changed else None
