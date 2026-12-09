"""A song's words, no Qt: from an .lrc file beside it (the same name, any
case) or the words its own tags carry (core/audiotags.py) - nothing is
ever fetched. An LRC's timed lines (``[01:02.50]words``, several stamps on
one line, ``[offset:+250]``) follow the song in Now playing; words without
times are shown as they are.

Both are somebody else's text: the file is read no further than
``FILE_MAX``, at most ``LINES_MAX`` lines of ``LINE_MAX`` characters each
are kept, control characters go, a word's own timing (``<00:01.20>``) is
taken out, and every pattern is linear (tests/test_fuzz_music.py).
"""
from __future__ import annotations

import os
import re
from bisect import bisect_right
from dataclasses import dataclass, field

FILE_MAX = 256 * 1024
LINES_MAX = 4000
LINE_MAX = 500
#: The stamps at a line's start, and one of them.
_STAMPS = re.compile(r"^((?:\[\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?\])+)")
_STAMP = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
_TAG = re.compile(r"^\[([a-zA-Z]{1,12}):([^\]]{0,80})\]\s*$")
_WORD_TIME = re.compile(r"<\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?>")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f​-‏‪-‮⁦-⁩]")


@dataclass
class Lyrics:
    """A song's words: *lines* as (seconds or None, words), in order;
    *timed* when they follow the song."""
    lines: list[tuple[float | None, str]] = field(default_factory=list)
    timed: bool = False

    def __bool__(self) -> bool:
        return any(text for _t, text in self.lines)

    def at(self, seconds: float) -> int:
        """The line sung at *seconds* (-1 before the first)."""
        if not self.timed:
            return -1
        times = [t if t is not None else 0.0 for t, _w in self.lines]
        return bisect_right(times, seconds) - 1


def _plain(text: str) -> str:
    return _CONTROL.sub("", _WORD_TIME.sub("", text.replace("\t", " "))).strip()[:LINE_MAX]


def _stamp_seconds(m: re.Match[str]) -> float:
    mins, secs, frac = int(m.group(1)), int(m.group(2)), m.group(3) or ""
    part = int(frac) / (10 ** len(frac)) if frac else 0.0
    return mins * 60 + min(secs, 59) + part


def parse(text: str) -> Lyrics:
    """Lyrics from *text*: LRC when it has stamps, else its lines."""
    text = str(text or "")[:FILE_MAX]
    timed: list[tuple[float, str]] = []
    plain: list[str] = []
    offset = 0.0
    for raw in text.splitlines()[:LINES_MAX * 2]:
        line = raw.strip()
        if not line:
            if plain and plain[-1]:
                plain.append("")
            continue
        m = _STAMPS.match(line)
        if m:
            words = _plain(line[m.end():])
            for s in _STAMP.finditer(m.group(1)):
                timed.append((_stamp_seconds(s), words))
                if len(timed) >= LINES_MAX:
                    break
            continue
        t = _TAG.match(line)
        if t:
            if t.group(1).lower() == "offset":
                value = t.group(2).strip()
                sign = -1 if value.startswith("-") else 1
                digits = value.lstrip("+-")
                if digits.isascii() and digits.isdigit() and len(digits) <= 7:
                    # LRC's offset moves the words earlier when positive.
                    offset = sign * int(digits) / 1000.0
            continue
        if len(plain) < LINES_MAX:
            plain.append(_plain(line))
    if timed:
        timed.sort(key=lambda p: p[0])
        return Lyrics([(max(0.0, t - offset), w) for t, w in timed[:LINES_MAX]], True)
    while plain and not plain[-1]:
        plain.pop()
    return Lyrics([(None, w) for w in plain], False)


def beside(path: str) -> str:
    """The .lrc file beside *path* (the same name, any case), or ""."""
    folder, name = os.path.split(path)
    stem = os.path.splitext(name)[0].lower()
    try:
        with os.scandir(folder or ".") as it:
            for entry in it:
                low = entry.name.lower()
                if low.endswith(".lrc") and low[:-4] == stem and entry.is_file(follow_symlinks=False):
                    return entry.path
    except OSError:
        return ""
    return ""


def read_file(path: str) -> str:
    """An .lrc file's text, no further than FILE_MAX, never a link."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return ""
    with os.fdopen(fd, "rb") as fh:
        raw = fh.read(FILE_MAX)
    for codec in ("utf-8-sig", "utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig",):
        try:
            return raw.decode(codec)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1")


def of(path: str, embedded: str = "") -> Lyrics:
    """A song's words: the .lrc beside it first (it can follow the song),
    else what its tags carry (*embedded*, core/audiotags.Probe.lyrics)."""
    lrc = beside(path)
    if lrc:
        got = parse(read_file(lrc))
        if got:
            return got
    return parse(embedded)
