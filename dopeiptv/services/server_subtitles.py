"""A file's text subtitles for a device that plays it from the home
server's library (services/server_library.py, services/server_transcode.py;
docs/design/server-api.md, section 19.6). No Qt.

**Which.** The subtitle files beside the video (core/subtitle_files.py); and in HLS the text tracks inside it
(``inside_of``: those the player makes text of - picture subtitles are not
carried). At most ``TRACKS_MAX`` a play, those beside it first
(``tracks_for``).

**Read as from outside** (``parse``): SRT, WebVTT, ASS and SSA - each cue's
times in range, its words plain (``clean``: ``<i>``, ``<b>`` and ``<u>``
kept, every other tag and ASS's overrides dropped), at most ``CUES_MAX``
cues and ``TEXT_MAX`` characters a cue, linear patterns alone; a file read
as UTF-8, UTF-16 with its byte order mark, else Windows-1252 (``decode``).

**Written** as WebVTT (``whole``, ``segment``): a whole file, or for HLS
one segment of the picture's - every cue that shows during it, with its
whole time, its time 0 where the play begins (``X-TIMESTAMP-MAP``) - and
the playlists that name them (``master``, ``track_playlist``: one segment
for each of the picture's own playlist, ``segments_of``).

**A track inside** comes out of the same copy as the picture, segment by
segment (services/server_transcode._Hls), its times from where the play
begins; ``Growing`` puts it together - a cue that shows over several
segments once.
"""
from __future__ import annotations

import bisect
import math
import os
import re
import stat
import threading
from dataclasses import dataclass, field
from typing import Any

from ..core.subtitle_files import (_CONTROL, _OWN, FILE_MAX, NAME_MAX, _one_line, beside,
                                   lang_of, name_of)

TRACKS_MAX = 30
CUES_MAX = 20_000
TEXT_MAX = 500
#: The latest a cue may be, in seconds (a file's own time).
TIME_MAX = 100 * 3600.0
BESIDE, INSIDE = "beside", "inside"
#: The play's time 0 is the player's second 1 (dopeplayer's HLS begins there,
#: so that a picture decoded before the first one shown has a time too).
TIMESTAMP_MAP = "X-TIMESTAMP-MAP=MPEGTS:90000,LOCAL:00:00:00.000"
GROUP = "subs"
#: Apple's characteristics of a track for the deaf and hard of hearing.
SDH_CHARACTERISTICS = ("public.accessibility.transcribes-spoken-dialog,"
                       "public.accessibility.describes-music-and-sound")
#: The names a device may ask a play's subtitles by.
FILE_NAME = re.compile(r"s(\d{1,2})\.vtt")
TRACK_NAME = re.compile(r"s(\d{1,2})\.m3u8")
SEGMENT_NAME = re.compile(r"s(\d{1,2})-(\d{5})\.vtt")
MASTER = "master.m3u8"
PLAYLIST_TYPE = "application/vnd.apple.mpegurl"
VTT_TYPE = "text/vtt; charset=utf-8"

# -- the tracks --------------------------------------------------------------------------------

@dataclass(frozen=True)
class Inside:
    """A text subtitle track inside a file, as the player named it: its
    place among the file's text tracks, codec, language, title and kind."""
    index: int
    codec: str
    lang: str = ""
    title: str = ""
    default: bool = False
    forced: bool = False
    sdh: bool = False


@dataclass(eq=False)
class Track:
    """A play's subtitle track: its id (``s0``), language, name and kind,
    where it is from (BESIDE with its file's path and format - never told -,
    or INSIDE with its place in the file); its cues once read."""
    id: str
    lang: str
    name: str
    forced: bool
    sdh: bool
    default: bool
    source: str
    path: str = field(default="", repr=False)
    kind: str = ""
    index: int = -1
    cues: tuple[Cue, ...] | None = field(default=None, repr=False)


def view(t: Track, url: str | None = None) -> dict[str, Any]:
    """A track as a device is told it (never a path)."""
    out: dict[str, Any] = {"id": t.id, "lang": t.lang or None, "name": t.name,
                           "forced": t.forced, "sdh": t.sdh, "from": t.source}
    if url:
        out["url"] = url
    return out


def inside_of(tracks: list[Any]) -> tuple[Inside, ...]:
    """The text subtitle tracks among what the player found in a file
    (dopeplayer.Content), each with its place among them - picture ones
    never kept. Their words are a file's: read as from outside."""
    out: list[Inside] = []
    for t in tracks:
        if t.kind != 2 or t.text_number < 0 or len(out) >= TRACKS_MAX:
            continue
        lang = _one_line(t.language.decode("utf-8", "replace")).lower()
        if lang in ("und", "zxx", "mis") or not re.fullmatch(r"[a-z]{2,3}(?:-[a-z0-9]{2,8}){0,2}", lang):
            lang = ""
        out.append(Inside(int(t.text_number), t.codec.decode("utf-8", "replace"),
                          lang_of(lang) or lang, _one_line(t.name.decode("utf-8", "replace"))[:NAME_MAX],
                          bool(t.is_default), bool(t.forced), bool(t.hearing_impaired)))
    return tuple(out)


def drawn_of(tracks: list[Any]) -> tuple[Inside, ...]:
    """The subtitle tracks that are pictures, ``index`` their place among
    all subtitles: what the player draws into a video it makes."""
    out: list[Inside] = []
    for i, t in enumerate(t for t in tracks if t.kind == 2):
        if t.text_number >= 0 or len(out) >= TRACKS_MAX:
            continue
        lang = lang_of(_one_line(t.language.decode("utf-8", "replace")).lower())
        out.append(Inside(i, t.codec.decode("utf-8", "replace"), lang,
                          _one_line(t.name.decode("utf-8", "replace"))[:NAME_MAX],
                          bool(t.is_default), bool(t.forced), bool(t.hearing_impaired)))
    return tuple(out)


def tracks_for(video: str, inside: tuple[Inside, ...] = ()) -> list[Track]:
    """A play's tracks: the files beside *video*, then the tracks *inside*
    it (HLS alone hands them), at most TRACKS_MAX, each named once."""
    raw: list[Track] = []
    try:
        near = beside(video)
    except OSError:
        near = []
    for f in near:
        w = f.words
        raw.append(Track("", w.lang, w.title or name_of(w.lang), w.forced, w.sdh, w.default,
                         BESIDE, path=f.path, kind=f.kind))
    for tr in inside:
        raw.append(Track("", tr.lang, tr.title or name_of(tr.lang), tr.forced, tr.sdh, tr.default,
                         INSIDE, index=tr.index, kind="vtt"))
    out: list[Track] = []
    seen: set[str] = set()
    for t in raw[:TRACKS_MAX]:
        base = _clean_name(t.name) or "Subtitles"
        if t.forced and "forced" not in base.lower():
            base = f"{base} (forced)"
        elif t.sdh and "sdh" not in base.lower():
            base = f"{base} (SDH)"
        name, n = base, 2
        while name.lower() in seen:
            name, n = f"{base} {n}", n + 1
        seen.add(name.lower())
        t.id, t.name = f"s{len(out)}", name
        out.append(t)
    return out


def track_by(tracks: list[Track], number: str) -> Track | None:
    try:
        i = int(number)
    except ValueError:
        return None
    return tracks[i] if 0 <= i < len(tracks) and tracks[i].id == f"s{i}" else None


# -- reading a file ----------------------------------------------------------------------------

def decode(data: bytes) -> str:
    """A subtitle file's bytes as text: UTF-8 (its byte order mark dropped),
    UTF-16 with its byte order mark, else Windows-1252."""
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", "replace")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", "replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1252", "replace")


def read_file(path: str, most: int = FILE_MAX) -> bytes | None:
    """The file at *path*: a plain file, never through a link, at most
    *most* bytes; None otherwise."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        if os.path.islink(path):
            return None
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > most:
            return None
        chunks: list[bytes] = []
        left = most + 1
        while left > 0:
            chunk = os.read(fd, min(left, 1 << 16))
            if not chunk:
                break
            chunks.append(chunk)
            left -= len(chunk)
        data = b"".join(chunks)
        return data if len(data) <= most else None
    except OSError:
        return None
    finally:
        os.close(fd)


# -- cues --------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Cue:
    """A cue: its start and end in seconds and its words - plain, the kept
    tags as marks of their own (``_OPEN``, ``_CLOSE``)."""
    start: float
    end: float
    text: str


_TAGS = "ibu"
_OPEN = {t: chr(0xE000 + i) for i, t in enumerate(_TAGS)}
_CLOSE = {t: chr(0xE003 + i) for i, t in enumerate(_TAGS)}
_MARKS = {**{v: f"<{k}>" for k, v in _OPEN.items()}, **{v: f"</{k}>" for k, v in _CLOSE.items()}}
_MARK_OF = {v: k for k, v in _OPEN.items()} | {v: k for k, v in _CLOSE.items()}
_TAG = re.compile(r"</?[A-Za-z0-9][^<>\n]{0,200}>")
_OVERRIDE = re.compile(r"\{[^{}\n]{0,500}\}")
_ASS_FLAG = re.compile(r"\\([ibu])([01])(?![0-9])")
_ASS_DRAWING = re.compile(r"\\p[1-9]")
_ENTITIES = (("&lt;", "<"), ("&gt;", ">"), ("&nbsp;", "\u00a0"), ("&lrm;", "\u200e"),
             ("&rlm;", "\u200f"), ("&amp;", "&"))


def _clean_name(text: str) -> str:
    return _one_line(text).replace('"', "'")[:NAME_MAX].strip()


def _tag(m: re.Match[str]) -> str:
    inner = m.group(0)[1:-1].strip().lower()
    if inner in _OPEN:
        return _OPEN[inner]
    if inner[:1] == "/" and inner[1:].strip() in _CLOSE:
        return _CLOSE[inner[1:].strip()]
    return ""


def _override(m: re.Match[str]) -> str:
    return "".join((_OPEN if on == "1" else _CLOSE)[tag]
                   for tag, on in _ASS_FLAG.findall(m.group(0)))


def _balanced(text: str) -> str:
    """The kept tags nested as WebVTT wants: a close without its open
    dropped, a close that skips opens closing those first, the opens still
    open closed at the end."""
    out: list[str] = []
    stack: list[str] = []
    for ch in text:
        tag = _MARK_OF.get(ch)
        if tag is None:
            out.append(ch)
        elif ch == _OPEN[tag]:
            if tag in stack:
                continue
            stack.append(tag)
            out.append(ch)
        elif tag in stack:
            while stack:
                top = stack.pop()
                out.append(_CLOSE[top])
                if top == tag:
                    break
    out.extend(_CLOSE[t] for t in reversed(stack))
    return "".join(out)


def clean(text: str, kind: str) -> str:
    """A cue's words as plain text with the kept tags as marks: SRT's and
    WebVTT's tags but ``<i>``, ``<b>``, ``<u>`` dropped (WebVTT's entities
    read), ASS's overrides dropped (its ``\\i1`` / ``\\b0`` kept as marks,
    ``\\N`` a line break, ``\\h`` a space); no control character, no empty
    line, at most TEXT_MAX characters."""
    text = _OWN.sub("", text or "")
    if kind == "ass":
        if _ASS_DRAWING.search(text):
            return ""
        text = _OVERRIDE.sub(_override, text)
        text = text.replace("\\N", "\n").replace("\\n", "\n").replace("\\h", "\u00a0")
    else:
        text = _OVERRIDE.sub("", text) if "{\\" in text else text
        text = _TAG.sub(_tag, text)
        if kind == "vtt":
            for entity, ch in _ENTITIES:
                text = text.replace(entity, ch)
    text = _CONTROL.sub(lambda m: "\n" if m.group(0) in "\u2028\u2029" else " ", text)
    lines = [" ".join(line.split()) for line in text.split("\n")]
    text = "\n".join(line for line in lines if _OWN.sub("", line).strip())
    text = _balanced(text)
    if len(text) > TEXT_MAX:
        # A prefix of nested words lacks closes alone, three at most.
        text = _balanced(text[:TEXT_MAX - len(_TAGS)].rstrip())
    return text if _OWN.sub("", text).strip() else ""


_ARROW = re.compile(r"[ \t]{0,40}((?:\d{1,3}:)?\d{1,3}:\d{1,2}(?:[.,:]\d{1,3})?)[ \t]{0,40}-->"
                    r"[ \t]{0,40}((?:\d{1,3}:)?\d{1,3}:\d{1,2}(?:[.,:]\d{1,3})?)")
_ASS_TIME = re.compile(r"(\d{1,3}):(\d{1,2}):(\d{1,2})(?:[.,](\d{1,3}))?")


def _seconds(text: str) -> float | None:
    """A cue time ("01:02:03,500", "02:03.500", "1:02:03:50") in seconds,
    else None."""
    parts = re.split(r"[.,]", text, maxsplit=1)
    clock = parts[0].split(":")
    frac = parts[1] if len(parts) > 1 else ""
    if len(clock) == 4 and not frac:          # 1:02:03:50 - SRT's odd comma as a colon
        frac = clock.pop()
    if len(clock) not in (2, 3) or not all(c.isdigit() and c.isascii() for c in clock):
        return None
    h = int(clock[0]) if len(clock) == 3 else 0
    m, s = int(clock[-2]), int(clock[-1])
    if s >= 60 or (len(clock) == 3 and m >= 60):
        return None
    total = h * 3600 + m * 60 + s
    if frac:
        if not (frac.isdigit() and frac.isascii()):
            return None
        total += int(frac) / (10 ** len(frac))
    return total if total <= TIME_MAX else None


def _cue(start: float | None, end: float | None, text: str, kind: str) -> Cue | None:
    if start is None or end is None or end <= start:
        return None
    words = clean(text, kind)
    return Cue(round(start, 3), round(end, 3), words) if words else None


def _parse_blocks(text: str, kind: str) -> list[Cue]:
    """SRT's and WebVTT's cues: a line with ``-->`` and the lines up to the
    next empty one."""
    out: list[Cue] = []
    lines = text.split("\n")
    i, n = 0, len(lines)
    while i < n and len(out) < CUES_MAX:
        line = lines[i]
        m = _ARROW.match(line) if "-->" in line and len(line) < 400 else None
        i += 1
        if m is None:
            continue
        body: list[str] = []
        while i < n and lines[i].strip():
            if "-->" in lines[i] and _ARROW.match(lines[i]) and len(lines[i]) < 400:
                break
            if len(body) < 40:
                body.append(lines[i][:2000])
            i += 1
        cue = _cue(_seconds(m.group(1)), _seconds(m.group(2)), "\n".join(body), kind)
        if cue is not None:
            out.append(cue)
    return out


_ASS_DEFAULT = ["layer", "start", "end", "style", "name", "marginl", "marginr", "marginv",
                "effect", "text"]


def _ass_time(text: str) -> float | None:
    m = _ASS_TIME.fullmatch(text.strip())
    if m is None:
        return None
    h, mi, s = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if mi >= 60 or s >= 60:
        return None
    frac = m.group(4) or ""
    total = h * 3600 + mi * 60 + s + (int(frac) / (10 ** len(frac)) if frac else 0.0)
    return total if total <= TIME_MAX else None


def _parse_ass(text: str) -> list[Cue]:
    """ASS's and SSA's Dialogue lines in [Events], by its Format line (else
    ASS's own)."""
    out: list[Cue] = []
    fields = _ASS_DEFAULT
    events = False
    for line in text.split("\n"):
        if len(out) >= CUES_MAX:
            break
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            events = s.lower() == "[events]"
            continue
        if not events or len(s) > 4000:
            continue
        head, sep, rest = s.partition(":")
        head = head.strip().lower()
        if not sep:
            continue
        if head == "format":
            got = [f.strip().lower() for f in rest.split(",")][:20]
            if "start" in got and "end" in got and got[-1] == "text":
                fields = got
            continue
        if head != "dialogue":
            continue
        values = rest.split(",", len(fields) - 1)
        if len(values) != len(fields):
            continue
        row = dict(zip(fields, values, strict=True))
        cue = _cue(_ass_time(row["start"]), _ass_time(row["end"]), row["text"], "ass")
        if cue is not None:
            out.append(cue)
    return out


def parse(text: str, kind: str) -> tuple[Cue, ...]:
    """The cues of a subtitle file's *text* of *kind* ("srt", "vtt",
    "ass"), in order of their start, at most CUES_MAX."""
    text = (text or "")[:FILE_MAX].replace("\r\n", "\n").replace("\r", "\n")
    if text.startswith("\ufeff"):
        text = text[1:]
    if kind == "ass" or (kind != "vtt" and "[events]" in text[:200_000].lower()
                         and "dialogue:" in text.lower()):
        cues = _parse_ass(text)
    else:
        cues = _parse_blocks(text, "vtt" if kind == "vtt" else "srt")
    return tuple(sorted(cues, key=lambda c: (c.start, c.end)))


# -- writing -----------------------------------------------------------------------------------

def _clock(t: float) -> str:
    ms = max(0, int(round(t * 1000)))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"


def _escaped(text: str) -> str:
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return _OWN.sub(lambda m: _MARKS[m.group(0)], text)


def _cue_text(c: Cue, shift: float) -> str:
    return f"{_clock(c.start - shift)} --> {_clock(c.end - shift)}\n{_escaped(c.text)}\n"


class Growing:
    """The cues of a track inside a file as its copy hands them over: a
    WebVTT for each of the picture's segments, a cue that shows over several
    in each of them - kept once, one cut in two put together again. ``add``
    on the player's thread, ``cues`` from any."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cues: list[Cue] = []
        self._last: dict[str, int] = {}

    def add(self, text: str) -> None:
        got = parse(text, "vtt")
        with self._lock:
            for c in got:
                at = self._last.get(c.text)
                if at is not None and c.start <= self._cues[at].end + 0.002:
                    old = self._cues[at]
                    if c.start >= old.start and c.end > old.end:
                        self._cues[at] = Cue(old.start, c.end, old.text)
                    if c.start >= old.start:
                        continue
                if len(self._cues) >= CUES_MAX:
                    return
                self._last[c.text] = len(self._cues)
                self._cues.append(c)

    def cues(self) -> tuple[Cue, ...]:
        with self._lock:
            return tuple(sorted(self._cues, key=lambda c: (c.start, c.end)))


def whole(cues: tuple[Cue, ...]) -> str:
    """A whole file's *cues* as WebVTT, at their own times."""
    return "WEBVTT\n\n" + "\n".join(_cue_text(c, 0.0) for c in cues)


def cue_list(cues: tuple[Cue, ...], begins: float) -> list[list[Any]]:
    """*cues* as the web player's page adds them to its <video>: [start,
    end, text] in the play's own time - its 0 where the play begins of the
    file, a cue over before it left out -, times in ms' precision, the
    text as WebVTT's cue text (``<i>``, ``<b>``, ``<u>`` alone, the rest
    escaped)."""
    out: list[list[Any]] = []
    for c in cues:
        end = round(c.end - begins, 3)
        if end <= 0:
            continue
        out.append([max(0.0, round(c.start - begins, 3)), end, _escaped(c.text)])
    return out


def showing(cues: tuple[Cue, ...], t0: float, t1: float) -> list[Cue]:
    """The *cues* (in order of their start) that show at some time from
    *t0* up to *t1*."""
    if not cues:
        return []
    starts = [c.start for c in cues]
    longest = max(c.end - c.start for c in cues)
    lo = bisect.bisect_left(starts, t0 - longest)
    hi = bisect.bisect_left(starts, t1)
    return [c for c in cues[lo:hi] if c.end > t0]


def segment(cues: tuple[Cue, ...], begins: float, t0: float, t1: float) -> str:
    """One HLS segment, from *t0* up to *t1* of a play that begins at
    *begins* of the file: every cue that shows during it, with its whole
    time, its time 0 where the play begins (none before it)."""
    out = ["WEBVTT", TIMESTAMP_MAP, ""]
    for c in showing(cues, begins + t0, begins + t1):
        out.append(_cue_text(c, begins))
    return "\n".join(out) + ("\n" if len(out) == 3 else "")


def bandwidth(how: str, size: int, duration: float | None) -> int:
    """A play's rate in bits a second, as its master playlist says it: the
    file's own for a remux, else the conversion's; within reason."""
    if how == "remux" and size > 0 and duration and duration > 1:
        rate = int(size * 8 / duration * 1.2)
    elif how == "convert":
        rate = 10_500_000
    else:
        rate = 8_000_000
    return max(300_000, min(rate, 150_000_000))


_RATE = re.compile(r"(?<![A-Z-])BANDWIDTH=(\d{1,12})")
_NO_TEXT = re.compile(r',SUBTITLES="[^"\n]{0,40}"')


def master(own: str, tracks: list[Track], rate: int) -> str:
    """The master playlist of a play with *tracks*: the player's *own* - the
    picture's codecs, its sounds - with one EXT-X-MEDIA for each of them in
    place of the player's text tracks, and the play's *rate* where the
    player, which has only begun, says less."""
    media: list[str] = []
    for t in tracks:
        attrs = [f'TYPE=SUBTITLES,GROUP-ID="{GROUP}",NAME="{_clean_name(t.name) or t.id}"']
        if t.lang:
            attrs.append(f'LANGUAGE="{t.lang}"')
        attrs.append("DEFAULT=NO,AUTOSELECT=YES")
        attrs.append("FORCED=YES" if t.forced else "FORCED=NO")
        if t.sdh:
            attrs.append(f'CHARACTERISTICS="{SDH_CHARACTERISTICS}"')
        attrs.append(f'URI="{t.id}.m3u8"')
        media.append("#EXT-X-MEDIA:" + ",".join(attrs))
    out: list[str] = []
    for line in own.splitlines():
        if line.startswith("#EXT-X-MEDIA:TYPE=SUBTITLES"):
            continue
        if line.startswith("#EXT-X-STREAM-INF:"):
            line = _NO_TEXT.sub("", line)
            line = _RATE.sub(lambda m: f"BANDWIDTH={max(int(m.group(1)), int(rate))}", line, count=1)
            if media:
                line += f',SUBTITLES="{GROUP}"'
                if media[0] not in out:         # sounds of two formats: a line for each
                    out += media
        out.append(line)
    return "\n".join(out) + "\n"


@dataclass(frozen=True)
class Segments:
    """The picture's playlist as its subtitles follow it: its target
    duration, each segment's length, whether it has ended."""
    target: int
    lengths: tuple[float, ...]
    ended: bool

    def window(self, k: int) -> tuple[float, float] | None:
        """Segment *k*'s start and end in the play's time, None when the
        picture has no such segment."""
        if not 0 <= k < len(self.lengths):
            return None
        t0 = math.fsum(self.lengths[:k])
        return t0, t0 + self.lengths[k]


_TARGET = re.compile(r"#EXT-X-TARGETDURATION:(\d{1,6})")
_EXTINF = re.compile(r"#EXTINF:(\d{1,7}(?:\.\d{1,9})?)")


def segments_of(text: str) -> Segments:
    """The picture's ``index.m3u8`` (an EVENT playlist) read."""
    target, lengths, ended = 0, [], False
    for line in (text or "").splitlines()[:200_000]:
        line = line.strip()
        m = _TARGET.match(line)
        if m:
            target = int(m.group(1))
            continue
        m = _EXTINF.match(line)
        if m:
            lengths.append(min(float(m.group(1)), 3600.0))
        elif line == "#EXT-X-ENDLIST":
            ended = True
    target = max(target, math.ceil(max(lengths, default=1.0)), 1)
    return Segments(target, tuple(lengths), ended)


def track_playlist(t: Track, picture: Segments) -> str:
    """A track's playlist: one WebVTT segment for each of the picture's, of
    the same length; ended with it."""
    out = ["#EXTM3U", "#EXT-X-VERSION:3", f"#EXT-X-TARGETDURATION:{picture.target}",
           "#EXT-X-MEDIA-SEQUENCE:0", "#EXT-X-PLAYLIST-TYPE:EVENT"]
    for k, length in enumerate(picture.lengths):
        out.append(f"#EXTINF:{length:.6f},")
        out.append(f"{t.id}-{k:05d}.vtt")
    if picture.ended:
        out.append("#EXT-X-ENDLIST")
    return "\n".join(out) + "\n"
