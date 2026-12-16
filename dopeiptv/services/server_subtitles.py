"""A file's text subtitles for a device that plays it from the home
server's library (services/server_library.py, services/server_transcode.py;
docs/design/server-api.md, section 19.6). No Qt.

**Which.** The subtitle files beside the video (``beside``: in its folder,
named as it is, then words - its language and kind, ``words_of`` - then one
of ``SUB_EXTS``; in a folder of that one video a ``Subs`` or ``Subtitles``
folder's, for an episode ``Subs/<its name>/``), each a plain file, never
through a link, at most ``FILE_MAX``; and in HLS the text tracks inside it
(``inside_of``: those ffmpeg names ``TEXT_CODECS`` - picture subtitles are
not carried). At most ``TRACKS_MAX`` a play, those beside it first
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

**A track inside** is read by an ffmpeg of its own (``extract_args``) from
where the play begins into the play's folder, its progress read back
(``progress_of``), beside the ffmpeg making HLS - never in it, so nothing of
it can stop the picture.

**Where a play begins** (``keyframe_args``, ``parse_keyframe``): with the
picture copied, ffmpeg begins at the key frame at or before the moment
asked; the same seek with one packet read says where.
"""
from __future__ import annotations

import bisect
import math
import os
import re
import stat
from dataclasses import dataclass, field
from typing import Any

from ..core import library
from ..core.channel_prefs import LANGUAGES

SUB_EXTS = (".srt", ".vtt", ".ass", ".ssa")
FILE_MAX = 4 * 1024 * 1024
TRACKS_MAX = 30
CUES_MAX = 20_000
TEXT_MAX = 500
#: Entries of a folder looked at for subtitle files.
LISTING_MAX = 5000
#: The latest a cue may be, in seconds (a file's own time).
TIME_MAX = 100 * 3600.0
#: What ffmpeg names the text subtitle tracks it turns into WebVTT.
TEXT_CODECS = ("subrip", "srt", "ass", "ssa", "webvtt", "mov_text", "text")
SUBS_FOLDERS = ("subs", "subtitles")
BESIDE, INSIDE = "beside", "inside"
#: What a track inside may write, and is read of it.
INSIDE_MAX = 16 * 1024 * 1024
#: A segment of a track inside waits for its ffmpeg this long at most.
INSIDE_WAIT_S = 10.0
#: Read past a segment's end by this much before it goes.
INSIDE_MARGIN_S = 1.0
PROGRESS = "subs-progress.txt"
TIMESTAMP_MAP = "X-TIMESTAMP-MAP=MPEGTS:0,LOCAL:00:00:00.000"
GROUP = "subs"
#: Apple's characteristics of a track for the deaf and hard of hearing.
SDH_CHARACTERISTICS = ("public.accessibility.transcribes-spoken-dialog,"
                       "public.accessibility.describes-music-and-sound")
NAME_MAX = 60
#: The names a device may ask a play's subtitles by.
FILE_NAME = re.compile(r"s(\d{1,2})\.vtt")
TRACK_NAME = re.compile(r"s(\d{1,2})\.m3u8")
SEGMENT_NAME = re.compile(r"s(\d{1,2})-(\d{5})\.vtt")
MASTER = "master.m3u8"
PLAYLIST_TYPE = "application/vnd.apple.mpegurl"
VTT_TYPE = "text/vtt; charset=utf-8"

# -- languages ---------------------------------------------------------------------------------

_TWO = frozenset((
    "aa ab ae af ak am an ar as av ay az ba be bg bh bi bm bn bo br bs ca ce ch co cr cs cu cv "
    "cy da de dv dz ee el en eo es et eu fa ff fi fj fo fr fy ga gd gl gn gu gv ha he hi ho hr "
    "ht hu hy hz ia id ie ig ii ik io is it iu ja jv ka kg ki kj kk kl km kn ko kr ks ku kv kw "
    "ky la lb lg li ln lo lt lu lv mg mh mi mk ml mn mr ms mt my na nb nd ne ng nl nn no nr nv "
    "ny oc oj om or os pa pi pl ps pt qu rm rn ro ru rw sa sc sd se sg si sk sl sm sn so sq sr "
    "ss st su sv sw ta te tg th ti tk tl tn to tr ts tt tw ty ug uk ur uz ve vi vo wa wo xh yi "
    "yo za zh zu").split())


def _three_to_two() -> dict[str, str]:
    out: dict[str, str] = {}
    for main, others in LANGUAGES.items():
        two = next((o for o in others if len(o) == 2), "")
        if not two:
            continue
        out[main] = two
        for o in others:
            if len(o) == 3:
                out[o] = two
    out.update(nob="nb", nno="nn", lat="la", cat="ca", glg="gl", baq="eu", eus="eu",
               wel="cy", cym="cy", gle="ga", tgl="tl", fil="tl", afr="af", amh="am",
               aze="az", bel="be", geo="ka", kat="ka", arm="hy", hye="hy", kaz="kk",
               khm="km", lao="lo", mon="mn", nep="ne", sin="si", som="so", tel="te",
               mar="mr", guj="gu", kan="kn", mal="ml", bur="my", mya="my", uzb="uz",
               yor="yo", zul="zu", xho="xh", epo="eo", ltz="lb", fao="fo", mlt="mt",
               tib="bo", bod="bo", yid="yi", tat="tt", sun="su", jav="jv")
    return out


_THREE = _three_to_two()

#: Languages' names in English, as a track without a title is named.
NAMES = {
    "sv": "Swedish", "en": "English", "no": "Norwegian", "nb": "Norwegian Bokmål",
    "nn": "Norwegian Nynorsk", "da": "Danish", "fi": "Finnish", "de": "German", "fr": "French",
    "es": "Spanish", "it": "Italian", "pt": "Portuguese", "pl": "Polish", "ar": "Arabic",
    "tr": "Turkish", "nl": "Dutch", "ru": "Russian", "uk": "Ukrainian", "el": "Greek",
    "he": "Hebrew", "fa": "Persian", "ur": "Urdu", "hi": "Hindi", "bn": "Bengali",
    "pa": "Punjabi", "ta": "Tamil", "zh": "Chinese", "ja": "Japanese", "ko": "Korean",
    "th": "Thai", "vi": "Vietnamese", "id": "Indonesian", "ms": "Malay", "sw": "Swahili",
    "hr": "Croatian", "sr": "Serbian", "bs": "Bosnian", "sl": "Slovenian", "mk": "Macedonian",
    "sq": "Albanian", "ro": "Romanian", "hu": "Hungarian", "cs": "Czech", "sk": "Slovak",
    "bg": "Bulgarian", "et": "Estonian", "lv": "Latvian", "lt": "Lithuanian", "is": "Icelandic",
    "ku": "Kurdish", "la": "Latin", "ca": "Catalan", "eu": "Basque", "gl": "Galician",
    "cy": "Welsh", "ga": "Irish", "tl": "Filipino", "af": "Afrikaans", "ka": "Georgian",
    "hy": "Armenian", "fo": "Faroese", "se": "Northern Sami",
}
#: A language's name as a subtitle file's words may give it: English, and
#: a few as their own speakers write them.
_NAMED = {v.lower(): k for k, v in NAMES.items()}
_NAMED.update({
    "svenska": "sv", "norsk": "no", "dansk": "da", "suomi": "fi", "deutsch": "de",
    "francais": "fr", "français": "fr", "espanol": "es", "español": "es", "italiano": "it",
    "portugues": "pt", "português": "pt", "polski": "pl", "nederlands": "nl", "brazilian": "pt-BR",
    "castilian": "es", "farsi": "fa", "chinese simplified": "zh-Hans",
    "chinese traditional": "zh-Hant", "norwegian bokmal": "nb",
})
_FORCED = frozenset(("forced", "foreign"))
_SDH = frozenset(("sdh", "hi", "cc", "hoh"))
_DEFAULT = frozenset(("default",))
_REGION = re.compile(r"([A-Za-z]{2,3})[-_]([A-Za-z]{2}|[A-Za-z]{4}|\d{3})")


def lang_of(word: str) -> str:
    """*word* as a language code a device reads (BCP 47's short form: "sv",
    "pt-BR"), else "": a two-letter code, a three-letter one of the
    app's languages, or a language's name."""
    w = (word or "").strip()
    if not w or len(w) > 40:
        return ""
    low = w.lower()
    if low in _NAMED:
        return _NAMED[low]
    m = _REGION.fullmatch(w)
    if m:
        base = lang_of(m.group(1))
        if base and "-" not in base:
            tail = m.group(2)
            tail = tail.title() if len(tail) == 4 else tail.upper()
            return f"{base}-{tail}"
        return ""
    if len(low) == 2 and low in _TWO:
        return low
    if len(low) == 3 and low in _THREE:
        return _THREE[low]
    return ""


def name_of(lang: str) -> str:
    """A language's name in English for *lang* ("pt-BR": "Portuguese
    (BR)"), else ""."""
    if not lang:
        return ""
    base, _, tail = lang.partition("-")
    name = NAMES.get(base, "")
    if name and tail:
        return f"{name} ({tail})"
    return name


@dataclass(frozen=True)
class Words:
    """What a subtitle file's name says beyond the video's: its language,
    kind and any other words (a title)."""
    lang: str = ""
    forced: bool = False
    sdh: bool = False
    default: bool = False
    title: str = ""


def words_of(words: list[str]) -> Words:
    """The words between a video's name and a subtitle file's extension
    ("sv", "en.forced", "English.sdh") read: a language, its kind, the rest
    a title. "hi" is the hearing impaired where another word gives the
    language, else Hindi."""
    lang = ""
    forced = sdh = default = False
    rest: list[str] = []
    flags = [w.lower() for w in words]
    for w, low in zip(words, flags, strict=True):
        if low in _FORCED:
            forced = True
        elif low in _DEFAULT:
            default = True
        elif low in _SDH and not (low == "hi" and len(words) == 1):
            sdh = True
        elif not lang and lang_of(w):
            lang = lang_of(w)
        elif w.strip():
            rest.append(w.strip())
    title = _one_line(" ".join(rest))[:NAME_MAX]
    return Words(lang, forced, sdh, default, title)


# -- the tracks --------------------------------------------------------------------------------

@dataclass(frozen=True)
class Inside:
    """A text subtitle track inside a file, as ffmpeg named it: its place
    among the file's subtitle tracks (``0:s:<index>``), codec, language,
    title and dispositions."""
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
    stamp: int = -1


def view(t: Track, url: str | None = None) -> dict[str, Any]:
    """A track as a device is told it (never a path)."""
    out: dict[str, Any] = {"id": t.id, "lang": t.lang or None, "name": t.name,
                           "forced": t.forced, "sdh": t.sdh, "from": t.source}
    if url:
        out["url"] = url
    return out


_STREAM_SUB = re.compile(r"^[ \t]*Stream #0:\d{1,3}(?:\[0x[0-9a-fA-F]{1,8}\])?(?:\(([A-Za-z]{2,3})\))?"
                         r"(?:\[0x[0-9a-fA-F]{1,8}\])?: Subtitle: ([0-9a-z_]{1,40})([^\n]{0,400})$")
_STREAM_ANY = re.compile(r"^[ \t]*(?:Stream|Chapter|Input|Output) #\d{1,3}")
_TITLE = re.compile(r"^[ \t]{2,40}title[ \t]{0,40}: ([^\n]{1,300})$")


def inside_of(text: str) -> tuple[Inside, ...]:
    """The text subtitle tracks ffmpeg's words of a file (``ffmpeg -i``'s
    stderr) name, each with its place among all the file's subtitle tracks -
    picture ones counted, never kept."""
    out: list[Inside] = []
    n = -1
    current: dict[str, Any] | None = None
    for line in (text or "").splitlines()[:4000]:
        if len(line) > 600:
            continue
        m = _STREAM_SUB.match(line)
        if m is not None:
            n += 1
            current = None
            codec = m.group(2)
            if codec in TEXT_CODECS and len(out) < TRACKS_MAX:
                rest = m.group(3).lower()
                lang = (m.group(1) or "").lower()
                current = {"index": n, "codec": codec,
                           "lang": "" if lang in ("und", "zxx", "mis") else lang_of(lang) or lang,
                           "default": "(default)" in rest, "forced": "(forced)" in rest,
                           "sdh": "(hearing impaired)" in rest}
                out.append(Inside(**current))
            continue
        if _STREAM_ANY.match(line):
            current = None
            continue
        if current is not None:
            t = _TITLE.match(line)
            if t is not None and out and out[-1].index == current["index"] and not out[-1].title:
                title = _one_line(t.group(1))[:NAME_MAX]
                last = out[-1]
                out[-1] = Inside(last.index, last.codec, last.lang, title, last.default,
                                 last.forced, last.sdh)
    return tuple(out)


@dataclass(frozen=True)
class _Found:
    path: str
    kind: str
    words: Words
    key: str


def _subtitle_kind(name: str) -> str:
    low = name.lower()
    for ext in SUB_EXTS:
        if low.endswith(ext):
            return "ass" if ext == ".ssa" else ext[1:]
    return ""


def _entries(folder: str) -> list[os.DirEntry[str]]:
    """A folder's first LISTING_MAX entries, [] when it cannot be read."""
    out: list[os.DirEntry[str]] = []
    try:
        with os.scandir(folder) as it:
            for entry in it:
                out.append(entry)
                if len(out) >= LISTING_MAX:
                    break
    except OSError:
        return []
    return out


def _plain_file(entry: os.DirEntry[str]) -> bool:
    try:
        if not entry.is_file(follow_symlinks=False):
            return False
        size = entry.stat(follow_symlinks=False).st_size
    except OSError:
        return False
    return 0 < size <= FILE_MAX


def _folder(entry: os.DirEntry[str]) -> bool:
    try:
        return entry.is_dir(follow_symlinks=False)
    except OSError:
        return False


_RELEASE_NUMBER = re.compile(r"\d{1,3}_")


def _in_subs(folder: str) -> list[_Found]:
    """The subtitle files of a Subs folder: their names' words, a release's
    number in front ("2_English") left out."""
    out: list[_Found] = []
    for entry in _entries(folder):
        kind = _subtitle_kind(entry.name)
        if not kind or not _plain_file(entry):
            continue
        base = entry.name[:-len(os.path.splitext(entry.name)[1])]
        m = _RELEASE_NUMBER.match(base)
        if m is not None:
            base = base[m.end():]
        words = [w for w in re.split(r"[._ ]", base) if w][:12]
        out.append(_Found(entry.path, kind, words_of(words), entry.name.casefold()))
    return out


def beside(video: str) -> list[_Found]:
    """The subtitle files beside *video* (the module's docstring), by name;
    [] when its folder cannot be read."""
    folder, name = os.path.split(video)
    stem = os.path.splitext(name)[0]
    if not stem:
        return []
    low_stem = stem.casefold()
    found: list[_Found] = []
    subs: list[os.DirEntry[str]] = []
    videos = 0
    for entry in _entries(folder):
        low = entry.name.lower()
        if low.endswith(library.VIDEO_EXTS):
            try:
                if entry.is_file(follow_symlinks=False):
                    videos += 1
            except OSError:
                pass
            continue
        if low in SUBS_FOLDERS:
            if _folder(entry):
                subs.append(entry)
            continue
        kind = _subtitle_kind(entry.name)
        if not kind or not entry.name.casefold().startswith(low_stem):
            continue
        rest = entry.name[len(stem):-len(os.path.splitext(entry.name)[1])]
        if rest and not rest.startswith("."):
            continue
        if not _plain_file(entry):
            continue
        words = [w for w in rest.split(".") if w][:12]
        found.append(_Found(entry.path, kind, words_of(words), entry.name.casefold()))
    found.sort(key=lambda f: f.key)
    for sub in subs:
        extra: list[_Found] = []
        if videos == 1:
            extra += _in_subs(sub.path)
        for entry in _entries(sub.path):
            if entry.name.casefold() == low_stem and _folder(entry):
                extra += _in_subs(entry.path)
                break
        extra.sort(key=lambda f: f.key)
        found += extra
    return found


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
_OWN = re.compile("[\ue000-\ue005]")
_TAG = re.compile(r"</?[A-Za-z0-9][^<>\n]{0,200}>")
_OVERRIDE = re.compile(r"\{[^{}\n]{0,500}\}")
_ASS_FLAG = re.compile(r"\\([ibu])([01])(?![0-9])")
_ASS_DRAWING = re.compile(r"\\p[1-9]")
_CONTROL = re.compile("[\x00-\x09\x0b-\x1f\x7f-\x9f\u2028\u2029]")
_ENTITIES = (("&lt;", "<"), ("&gt;", ">"), ("&nbsp;", "\u00a0"), ("&lrm;", "\u200e"),
             ("&rlm;", "\u200f"), ("&amp;", "&"))


def _one_line(text: str) -> str:
    return " ".join(_CONTROL.sub(" ", _OWN.sub("", text or "")).split())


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


def master(tracks: list[Track], rate: int) -> str:
    """The master playlist of a play with *tracks*: one EXT-X-MEDIA each,
    the play's own index.m3u8 its one variant."""
    out = ["#EXTM3U", "#EXT-X-VERSION:7", "#EXT-X-INDEPENDENT-SEGMENTS"]
    for t in tracks:
        attrs = [f'TYPE=SUBTITLES,GROUP-ID="{GROUP}",NAME="{_clean_name(t.name) or t.id}"']
        if t.lang:
            attrs.append(f'LANGUAGE="{t.lang}"')
        attrs.append("DEFAULT=NO,AUTOSELECT=YES")
        attrs.append("FORCED=YES" if t.forced else "FORCED=NO")
        if t.sdh:
            attrs.append(f'CHARACTERISTICS="{SDH_CHARACTERISTICS}"')
        attrs.append(f'URI="{t.id}.m3u8"')
        out.append("#EXT-X-MEDIA:" + ",".join(attrs))
    out.append(f'#EXT-X-STREAM-INF:BANDWIDTH={int(rate)},SUBTITLES="{GROUP}"')
    out.append("index.m3u8")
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
    """The picture's ``index.m3u8`` (ffmpeg's EVENT playlist) read."""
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


# -- ffmpeg ------------------------------------------------------------------------------------

def _seek(start: float) -> list[str]:
    """The seek both ffmpegs of a play take - the very words, so they land
    on the same key frame."""
    return ["-ss", f"{start:.3f}"] if start > 0 else []


def keyframe_args(ffmpeg: str, path: str, start: float) -> list[str]:
    """ffmpeg asked where a play of *path* seeking to *start* with its
    picture copied begins: the first packet it would copy, its time."""
    return [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-protocol_whitelist", "file",
            *_seek(start), "-i", "file:" + path, "-map", "0:V:0", "-c", "copy",
            "-frames:v", "1", "-f", "framecrc", "-"]


_TB = re.compile(r"^#tb 0: (\d{1,10})/(\d{1,10})$", re.M)
_PACKET = re.compile(r"^0,\s{0,20}(-?\d{1,20}),\s{0,20}(-?\d{1,20}),", re.M)


def parse_keyframe(text: str, start: float) -> float:
    """Where a play seeking to *start* begins in the file, from
    keyframe_args' words; *start* when they say nothing of it. Never later
    than *start*, never more than a minute before."""
    tb = _TB.search(text or "")
    pk = _PACKET.search(text or "")
    if tb is None or pk is None or int(tb.group(2)) == 0:
        return start
    pts = int(pk.group(2)) * int(tb.group(1)) / int(tb.group(2))
    if not -60.0 <= pts <= 0.0:
        return start
    return round(max(0.0, start + pts), 3)


def extract_args(ffmpeg: str, path: str, folder: str, start: float, tracks: list[Track],
                 picture: bool) -> list[str]:
    """ffmpeg's command reading the tracks inside *path* from *start* (the
    seek its HLS takes) into *folder* as WebVTT, ``e<index>.vtt`` each, its
    progress in PROGRESS - the picture copied to nothing to say how far it
    read. The file alone read, ``file:`` before every name."""
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
           "-progress", "file:" + os.path.join(folder, PROGRESS),
           "-protocol_whitelist", "file", *_seek(start), "-i", "file:" + path]
    if picture:
        cmd += ["-map", "0:V:0", "-c", "copy", "-f", "null", "-"]
    for t in tracks:
        if t.source != INSIDE or t.index < 0:
            continue
        cmd += ["-map", f"0:s:{t.index}", "-c:s", "webvtt", "-flush_packets", "1",
                "-fs", str(INSIDE_MAX), "-f", "webvtt", "file:" + os.path.join(folder, inside_name(t))]
    return cmd


def inside_name(t: Track) -> str:
    return f"e{t.index}.vtt"


_OUT_TIME = re.compile(r"out_time_us=(-?\d{1,15})")


def progress_of(folder: str) -> tuple[float | None, bool]:
    """How far the tracks' ffmpeg read (seconds after its seek) and whether
    it says it ended, from the end of its progress file."""
    path = os.path.join(folder, PROGRESS)
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - 4096))
            tail = f.read(4096).decode("ascii", "replace")
    except OSError:
        return None, False
    times = _OUT_TIME.findall(tail)
    done = "progress=end" in tail
    return (int(times[-1]) / 1_000_000 if times else None), done
