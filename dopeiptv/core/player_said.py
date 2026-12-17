"""What the player said while a stream started, no Qt (media/start_said.py
listens): mpv's warnings and errors from the load to the first picture,
kept only for a start that never came to one - why a channel did not play
was never in the log, only that it stalled or failed (#78: FFmpeg turning
an HLS playlist's segments away by their file endings).

Read as from outside - what mpv says quotes the provider's addresses and
words: a message's text read no further than ``TEXT_MAX``, on one line, at
most ``LINE_MAX`` characters; every address in it its scheme and host and
its file's ending alone (``address_shown``: no login, path, name or query -
an Xtream address carries the account in its path); who said it only as
mpv's own module names look (``PREFIX``). Messages alike but for their
numbers ("segment 2", "segment 3") kept once with a count; at most
``ERRORS_MAX`` errors and ``WARNINGS_MAX`` warnings a start, the rest
counted. A private start (core/privacy.withheld, at the start or when it
is said) keeps no text at all, only how many there were. Nothing raises.
"""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from urllib.parse import urlsplit

#: mpv's levels kept, the worst first; anything else is passed over.
LEVELS = ("fatal", "error", "warn")
#: The level a core is asked for while a start is listened to.
LISTEN_LEVEL = "warn"
ERRORS_MAX = 12
WARNINGS_MAX = 6
#: How much of one message is read, and how long a line said is.
TEXT_MAX = 2000
LINE_MAX = 300

PREFIX = re.compile(r"[A-Za-z0-9_./-]{1,32}")
_SCHEME = re.compile(r"[a-zA-Z][a-zA-Z0-9+.-]{0,15}://")
_ENDING = re.compile(r"\.([A-Za-z0-9]{1,8})")
_DIGITS = re.compile(r"\d+")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]+")


def address_shown(address: str) -> str:
    """*address* as a log line may carry it: its scheme, host and port, and
    the ending of the file it names ("http://host:8080/….png") - what tells
    a segment's kind - else "/…" (or nothing for no path) and "?…" for a
    query. Never its login, path, file name or query."""
    try:
        parts = urlsplit(address)
        host, port = parts.hostname or "", parts.port
    except ValueError:
        return "…"
    scheme = parts.scheme.lower()
    if not host:
        return f"{scheme}://…"
    if ":" in host:
        host = f"[{host}]"
    site = f"{scheme}://{host}" + (f":{port}" if port else "")
    last = parts.path.rsplit("/", 1)[-1]
    dot = last.rfind(".")
    ending = _ENDING.fullmatch(last[dot:]) if dot > 0 else None
    if ending:
        site += f"/….{ending.group(1).lower()}"
    elif parts.path.strip("/"):
        site += "/… (no file ending)"
    return site + ("?…" if parts.query else "")


#: What may stand before an address in the same word ("'http://...", "url=").
_LEADS = frozenset("'\"<([{=")
#: What a sentence puts after one ("....ts'.", "(http://...)").
_TRAILS = "'\".,;:!?)]}>"
_PATHLIKE = "/@?=&%"


def _word(word: str) -> str:
    """One word of a message (no space in it) with the address in it as
    address_shown says: the whole word from the address's scheme to its
    end, whatever stands in it - a login cut by a stray "<" or quote is no
    less a login - but a quote or full stop after it, and what leads it
    only when that is a quote or a bracket ("…" for anything else)."""
    if "://" not in word:
        return word
    found = _SCHEME.search(word)
    start = found.start() if found is not None else word.index("://")
    head = word[:start]
    if head and not set(head) <= _LEADS:
        head = "…"
    rest = word[start:]
    bare = rest.rstrip(_TRAILS)
    return head + address_shown(bare) + rest[len(bare):]


def _words(words: list[str]) -> list[str]:
    """The words of a message, each with an address in it as _word says;
    after one, every word with a path's, a login's or a query's marks in
    it "…" too, until one without them - an address with a space or a
    control character in it (a playlist's, as hostile as any) is not cut
    short with its login left standing after it."""
    out: list[str] = []
    after = False
    for w in words:
        if "://" in w:
            out.append(_word(w))
            after = True
        elif after and any(c in w for c in _PATHLIKE):
            out.append("…")
        else:
            out.append("…" if "@" in w and ":" in w else w)
            after = False
    return out


def _text(value: object) -> str:
    """What python-mpv hands over as text: text, or bytes as UTF-8."""
    if isinstance(value, str):
        return value
    if isinstance(value, (bytes, bytearray)):
        return bytes(value[:TEXT_MAX * 4]).decode("utf-8", "replace")
    return ""


def clean(text: object) -> str:
    """One message of mpv's as one line of the log: read no further than
    TEXT_MAX, its control characters and runs of space one space, every
    word with an address in it as _word says, cut at LINE_MAX."""
    try:
        line = _CONTROL.sub(" ", _text(text)[:TEXT_MAX])
        line = " ".join(_words(line.split()))
    except Exception:
        return ""
    return line if len(line) <= LINE_MAX else line[:LINE_MAX - 1] + "…"


def prefix_of(prefix: object) -> str:
    """Who in mpv said it ("ffmpeg/demuxer", "stream"), or "mpv"."""
    text = _text(prefix)[:64]
    return text if PREFIX.fullmatch(text) else "mpv"


@dataclass
class _Line:
    level: str
    prefix: str
    text: str
    count: int = 1


@dataclass
class Said:
    """What a start said since it was last asked: the lines, how many more
    there were past the caps, and how many messages a private start held
    back (its lines none)."""
    lines: list[str] = field(default_factory=list)
    more: int = 0
    withheld: int = 0

    def __bool__(self) -> bool:
        return bool(self.lines or self.more or self.withheld)


class Heard:
    """One start, from play() to its first picture: fed on mpv's event
    thread, asked on the window's (``take``)."""

    def __init__(self, gen: int, private: bool = False, since: float = 0.0) -> None:
        self.gen = gen
        self.private = private
        #: When play() armed it (the caller's monotonic clock).
        self.since = since
        self._lock = threading.Lock()
        self._started = False
        self._pictured = False
        self._lines: dict[str, _Line] = {}
        self._order: list[str] = []
        self._told = 0
        self._errors = 0
        self._warnings = 0
        self._more = 0
        self._held = 0

    @property
    def pictured(self) -> bool:
        return self._pictured

    @property
    def errors(self) -> int:
        """How many errors (not warnings) it kept."""
        return self._errors

    def started(self) -> None:
        """This start's file began (mpv's start-file after the load)."""
        with self._lock:
            self._started = True

    def picture(self) -> bool:
        """mpv's playback-restart: the first picture, if it is this start's
        (its file began) - True then, and nothing is kept any more."""
        with self._lock:
            if not self._started or self._pictured:
                return False
            self._pictured = True
            self._lines.clear()
            self._order.clear()
            self._told = 0
            return True

    def feed(self, level: object, prefix: object, text: object) -> None:
        """One message of mpv's at *level* from *prefix* - this start's only
        once its file began (before, the stream it replaced ends)."""
        level = _text(level)[:16]
        if level not in LEVELS:
            return
        with self._lock:
            if self._pictured or not self._started:
                return
            if self.private:
                self._held += 1
                return
        who = prefix_of(prefix)
        line = clean(text)
        if not line:
            return
        key = f"{level}\x00{who}\x00{_DIGITS.sub('#', line)}"
        with self._lock:
            if self._pictured:
                return
            kept = self._lines.get(key)
            if kept is not None:
                kept.count += 1
                return
            warning = level == "warn"
            if (self._warnings >= WARNINGS_MAX) if warning else (self._errors >= ERRORS_MAX):
                self._more += 1
                return
            if warning:
                self._warnings += 1
            else:
                self._errors += 1
            self._lines[key] = _Line(level, who, line)
            self._order.append(key)

    def take(self, private: bool = False) -> Said:
        """What was said since the last take, for a start with no picture
        (nothing once it had one). *private*: viewing privately now -
        nothing of the text then either."""
        with self._lock:
            if self._pictured:
                return Said()
            new = self._order[self._told:]
            self._told = len(self._order)
            more, self._more = self._more, 0
            held, self._held = self._held, 0
            lines = [self._lines[k] for k in new]
        if private or self.private:
            return Said(withheld=held + more + sum(ln.count for ln in lines))
        return Said([f"{ln.prefix} ({ln.level}): {ln.text}"
                     + (f" (x{ln.count})" if ln.count > 1 else "") for ln in lines], more, held)
