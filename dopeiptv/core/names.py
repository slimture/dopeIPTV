"""What plays, named once: a title whose parts repeat said with each part once.

A name is built in many places - a provider's "Show - S02E03", a Continue
watching row's "Show · " in front, failover's " · Source" after - and a row
played from one of them and kept again carried what was put on it into the
next. The window's title came to read "Show · Show · Show · S2 * E3 - ...".
``collapse_repeats`` is the net where a title comes in (the playback path,
History, Continue watching): a part said again right after itself goes, for
a channel, a film, an episode, a local file or anything else. Only a part
the same as the one just before it - "Love - Actually - Love" stays as it
is. No Qt; linear in the text.

``source_name`` names a source the person gave no name: by its address's
host (and port), never by what the address carries before it - a login
written as user:password@ - nor by its path or query; a playlist file by
its own name. Releases up to 1.6.12 named one by everything between "//"
and the next "/" (``old_source_name``) - a login with it; such a name goes
by ``source_name`` from the start after (``renamed``), and ``holds_login``
tells a name that carries one wherever it would be written down.
"""
from __future__ import annotations

import re
import time
from urllib.parse import unquote, urlsplit

#: The separators a name's parts are joined with, with a space either side.
_JOIN = re.compile(r"\s+([·\-–—|:])\s+")
#: Longest a title is looked at; past it, it is kept as it came.
TEXT_MAX = 4096


_YEAR = re.compile(r"\b((?:19|20)\d{2})\b")
_RANGE = re.compile(r"\s{0,3}[-–]\s{0,3}\Z")


def film_year(text: str, cut: int | None = None) -> re.Match[str] | None:
    """Where the film's (or the series' first) year is in a title, whose
    release tags begin at *cut*: the one in brackets, else the last number
    like a year before the tags - "Blade Runner 2049 (2017)",
    "1917.2019.1080p"; of "2010-2015" the first. One the title begins with is
    the title's own ("2001 A Space Odyssey", "1917") unless it is set apart
    ("1999 - Fight Club", "[2021] Dune"); one still to come is no film's yet.
    None for none."""
    latest = time.localtime().tm_year + 1
    found: list[re.Match[str]] = []
    end = -1
    for m in _YEAR.finditer(text):
        if int(m.group(1)) <= latest and not (
                found and end == found[-1].end() and _RANGE.match(text[end:m.start()])):
            found.append(m)
        end = m.end()
    first = len(text) - len(text.lstrip(" ._-"))
    inside = next((m for m in found if m.start() > first
                   and text[max(0, m.start() - 4):m.start()].rstrip()[-1:] in ("(", "[")), None)
    if inside is None:
        early = [m for m in found if cut is None or m.start() < cut] or found
        if not early:
            return None
        inside = early[-1]
        if inside.start() == first \
                and not re.match(r"\s{1,3}[-–]\s", text[inside.end():inside.end() + 8]):
            return None
    # Written twice ("Dune 2021 (2021)"): the first of them, so that the
    # title ends before both.
    return next(m for m in found if m.group(1) == inside.group(1)
                and (m is inside or m.start() != first))


#: Longest a name made from an address is.
NAME_MAX = 80
#: A Windows drive's path, a network share's, a path of this computer's.
_PATH = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\|/|~|\.{1,2}[\\/])")


def _file_name(path: str) -> str:
    base = re.split(r"[\\/]", path.rstrip("\\/"))[-1]
    stem = base.rsplit(".", 1)[0] if "." in base.lstrip(".") else base
    return "".join(c for c in stem if c.isprintable()).strip()[:NAME_MAX]


def source_name(address: str) -> str:
    """A source's name from its *address*, for one the person named
    nothing: a web address's host and port ("line.example.com:8080") -
    never a login in it, its path or its query - a playlist file's name
    without its extension (a path, a Windows path or a file: address);
    "" when there is none to be had."""
    text = (address or "").strip()
    if not text:
        return ""
    if text[:5].lower() == "file:":
        try:
            return _file_name(unquote(urlsplit(text).path))
        except ValueError:
            return ""
    if "://" not in text and (_PATH.match(text) or text.lower().endswith((".m3u", ".m3u8"))):
        return _file_name(text)
    try:
        parts = urlsplit(text if "://" in text else "http://" + text)
        host = parts.hostname or ""
        port = parts.port
    except ValueError:
        return ""
    host = "".join(c for c in host if c.isprintable())
    if not host:
        return ""
    if ":" in host:
        host = f"[{host}]"          # an IPv6 address
    return (f"{host}:{port}" if port else host)[:NAME_MAX]


def old_source_name(address: str) -> str:
    """The name releases up to 1.6.12 made of a source's *address* when the
    person gave none (the quick form, the first-run guide, an import): all
    between "//" and the next "/" - "user:password@host:8080", or
    "host?username=...&password=..." for an address with no path."""
    return str(address or "").strip().split("//")[-1].split("/")[0]


#: A login written before a host: "user@", "user:password@".
_USERINFO = re.compile(r"[^\s/@]@")
#: A query's word, as a name made of an address carries it.
_QUERY_WORD = re.compile(r"[?&;]\s*([^=&;?#\s]+)\s*=")


def holds_login(name: str) -> bool:
    """Whether a source's *name* carries what opens its account, as one made
    of its address by an older release can (old_source_name): a login
    written before a host (user@, user:password@) or a query word for a
    user name, a password, a key or a token (player_exec.LOGIN_WORDS)."""
    from .player_exec import LOGIN_WORDS
    text = str(name or "")
    if _USERINFO.search(text):
        return True
    return any(m.group(1).strip().lower() in LOGIN_WORDS for m in _QUERY_WORD.finditer(text))


def renamed(name: str, address: str) -> str | None:
    """The name a source named *name* goes by from now on: source_name of
    its *address* in place of the one an older release made of it while
    that holds a login (old_source_name, holds_login) - its host and port
    alone; None for a name that stays as it is."""
    text = str(name or "")
    if not text or not holds_login(text):
        return None
    if text not in (old_source_name(address), str(address or "").split("//")[-1].split("/")[0]):
        return None                 # a name of the person's own: theirs to change
    new = source_name(address) or _login_left_out(text)
    if holds_login(new):
        new = ""                    # "" - the caller names it as it names one without
    return new if new != text else None


def _login_left_out(text: str) -> str:
    """An old name with what came before its host and its query left out."""
    rest = text.rsplit("@", 1)[-1]
    return "".join(c for c in re.split(r"[?#]", rest, maxsplit=1)[0]
                   if c.isprintable()).strip()[:NAME_MAX]


def _same(a: str, b: str) -> bool:
    return a.strip().casefold() == b.strip().casefold()


def collapse_repeats(text: str) -> str:
    """*text* with a part said again right after itself left out, whatever
    joined them: "A · A · A · B - C" -> "A · B - C". A text with nothing
    repeated comes back as it came (the same object)."""
    if not isinstance(text, str) or not text or len(text) > TEXT_MAX:
        return text
    pieces = _JOIN.split(text)
    if len(pieces) < 3:
        return text
    # pieces: part, separator, part, separator, ... part
    kept = [pieces[0]]
    changed = False
    for i in range(1, len(pieces) - 1, 2):
        sep, part = pieces[i], pieces[i + 1]
        if part.strip() and _same(part, kept[-1]):
            changed = True
            continue
        kept.extend((f" {sep} ", part))
    return "".join(kept) if changed else text
