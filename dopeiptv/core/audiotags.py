"""Read artist/album/title, embedded cover art, the length and the lyrics
out of music files.

Deliberately dependency-free and header-only: a tag lives at the start of
the file (FLAC metadata blocks, an ID3v2 tag, Ogg's first pages) or in one
box of it (an MP4 header, stepped to over the sound), so a few kilobytes are read
and the rest is never touched. That matters over SMB, where reading a
whole album to label it would cost minutes. The length comes from the same
header where it is written there (FLAC's STREAMINFO, MP4's mvhd, an MP3's
Xing or VBRI frame, else its bit rate and size); an Ogg file's from its
last page, the one other read.

Handles what a real library is made of - FLAC (Vorbis comments + PICTURE),
MP3/ID3v2.2-2.4 (text frames + APIC + USLT), MP4/M4A (ilst atoms) and
Ogg Vorbis / Opus (their comment packets) - and answers nothing for
anything it does not understand, so the caller falls back to the file
name. Every file is somebody else's: sizes and counts are bounded, and a
reader never raises (tests/test_fuzz_music.py). mutagen is not used.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, BinaryIO

from .log import log

# What the app asks for, in one shape regardless of container.
_FIELDS = ("artist", "album", "title", "track", "date", "albumartist", "disc",
           "compilation")

#: The most text a tag's field keeps, and the lyrics.
FIELD_MAX = 400
LYRICS_MAX = 64 * 1024
#: Read ahead at a time. Python's own (128 kB and more, by the disk) fetched
#: hundreds of kB of a song on a share for a few hundred bytes of words.
READ_AHEAD = 16 * 1024
#: How much of an MP3's start is looked through for its first frame.
_SYNC_SPAN = 64 * 1024
#: How much of an Ogg file's end is read for its last page.
_OGG_TAIL = 64 * 1024

# Vorbis spells some of them differently than everyone else.
_ALIAS = {"tracknumber": "track", "album_artist": "albumartist",
          "album artist": "albumartist", "albumartistsort": "albumartist",
          "year": "date", "originaldate": "date", "discnumber": "disc",
          "disknumber": "disc", "itunescompilation": "compilation"}
_LYRIC_KEYS = ("lyrics", "unsyncedlyrics", "unsynced lyrics", "lyric")


def _clean(v: Any) -> str:
    if isinstance(v, bytes):
        v = v.decode("utf-8", "replace")
    return str(v or "").strip().strip("\x00").strip()[:FIELD_MAX]


@dataclass
class Probe:
    """What a file's header says: its tags (the fields above), its length
    in seconds (None unknown), its lyrics ("" none) and cover (only when
    asked)."""
    tags: dict[str, str]
    length: float | None = None
    lyrics: str = ""
    cover: bytes | None = None


class _Info:
    """What a reader found beside the tags."""
    __slots__ = ("length", "lyrics", "rate", "samples", "pre_skip")

    def __init__(self) -> None:
        self.length: float | None = None
        self.lyrics = ""
        self.rate = 0
        self.samples = 0
        self.pre_skip = 0


def _sane_length(seconds: float) -> float | None:
    # Four days is a long recording; anything past it is a header's nonsense.
    kept = round(seconds, 3)
    return kept if 0.0 < kept < 4 * 86400 else None


# -- Vorbis comments (FLAC and Ogg) ------------------------------------------

def _vorbis_comments(data: bytes, tags: dict[str, str], info: _Info) -> None:
    try:
        pos = 4 + int.from_bytes(data[:4], "little")
        count = int.from_bytes(data[pos:pos + 4], "little")
        pos += 4
        for _i in range(min(count, 200)):
            n = int.from_bytes(data[pos:pos + 4], "little")
            pos += 4
            if n < 0 or pos + n > len(data):
                break
            field = data[pos:pos + n].decode("utf-8", "replace")
            pos += n
            key, _, val = field.partition("=")
            key = key.strip().lower()
            if key in _LYRIC_KEYS:
                if not info.lyrics:
                    info.lyrics = val[:LYRICS_MAX]
                continue
            tags.setdefault(key, val.strip()[:FIELD_MAX])
    except (IndexError, ValueError):
        pass


# -- FLAC --------------------------------------------------------------------

def _flac(fh: BinaryIO, info: _Info, want_cover: bool = True) -> tuple[dict, bytes | None]:
    if fh.read(4) != b"fLaC":
        return {}, None
    tags: dict[str, str] = {}
    cover: bytes | None = None
    for _ in range(32):                      # a sane block ceiling
        head = fh.read(4)
        if len(head) < 4:
            break
        last = head[0] & 0x80
        kind = head[0] & 0x7F
        size = int.from_bytes(head[1:4], "big")
        if size < 0 or size > 30 * 1024 * 1024:
            break
        if kind == 0:                        # STREAMINFO
            data = fh.read(size)
            if len(data) >= 18:
                bits = int.from_bytes(data[10:18], "big")
                rate = bits >> 44
                samples = bits & ((1 << 36) - 1)
                if rate and samples:
                    info.length = _sane_length(samples / rate)
        elif kind == 4:                      # VORBIS_COMMENT
            _vorbis_comments(fh.read(size), tags, info)
        elif kind == 6 and cover is None and want_cover:    # PICTURE
            data = fh.read(size)
            try:
                p = 4
                mlen = int.from_bytes(data[p:p + 4], "big")
                p += 4 + mlen                # MIME type
                dlen = int.from_bytes(data[p:p + 4], "big")
                p += 4 + dlen                # description
                p += 16                      # w/h/depth/colours
                plen = int.from_bytes(data[p:p + 4], "big")
                p += 4
                cover = data[p:p + plen] or None
            except (IndexError, ValueError):
                cover = None
        else:
            fh.seek(size, os.SEEK_CUR)
        if last:
            break
    return tags, cover


# -- ID3v2 (MP3) -------------------------------------------------------------

_ID3 = {"TPE1": "artist", "TP1": "artist", "TALB": "album", "TAL": "album",
        "TIT2": "title", "TT2": "title", "TRCK": "track", "TRK": "track",
        "TDRC": "date", "TYER": "date", "TYE": "date",
        "TPE2": "albumartist", "TP2": "albumartist",
        "TPOS": "disc", "TPA": "disc", "TCMP": "compilation", "TCP": "compilation"}


_NAMES = ("artist", "albumartist")


def _id3_codec(enc: int) -> str:
    return {0: "latin-1", 1: "utf-16", 2: "utf-16-be", 3: "utf-8"}.get(enc, "latin-1")


def _id3_values(raw: bytes) -> list[str]:
    """A text frame's values: ID3v2.4 keeps several with a zero between."""
    if not raw:
        return []
    enc, body = raw[0], raw[1:]
    try:
        text = body.decode(_id3_codec(enc), "replace")
    except (LookupError, UnicodeDecodeError):
        return []
    # Each UTF-16 value may begin with a byte order mark of its own.
    return [v.strip("\ufeff").strip() for v in text.split("\x00")]


def _id3_text(raw: bytes, names: bool = False) -> str:
    """A text frame's first value; every one of them where they are *names*
    (a song's artists)."""
    values = [v for v in _id3_values(raw) if v]
    return ", ".join(dict.fromkeys(values)) if names else next(iter(values), "")


def _id3_after_text(body: bytes, enc: int, at: int) -> int:
    """Where the text after a terminated string (a description) begins."""
    if enc in (1, 2):
        zero = body.index(b"\x00\x00", at)
        while (zero - at) % 2:
            zero = body.index(b"\x00\x00", zero + 1)
        return zero + 2
    return body.index(b"\x00", at) + 1


def _id3_lyrics(body: bytes) -> str:
    # USLT: encoding, language (3), a description, then the words.
    if len(body) < 5:
        return ""
    enc = body[0]
    try:
        start = _id3_after_text(body, enc, 4)
        return body[start:start + 2 * LYRICS_MAX].decode(
            _id3_codec(enc), "replace").strip("\x00")[:LYRICS_MAX]
    except (ValueError, LookupError):
        return ""


def _id3_frame_size(head: bytes, major: int) -> int:
    if major == 2:
        return int.from_bytes(head[3:6], "big")
    if major == 4:
        size = 0
        for b in head[4:8]:
            size = (size << 7) | (b & 0x7F)
        return size
    return int.from_bytes(head[4:8], "big")


def _id3_no_pictures(fh: BinaryIO, left: int, major: int) -> bytes:
    """The tag's next *left* bytes without its pictures, which are stepped
    over unread: from a share a cover is most of what a song costs."""
    out = bytearray()
    fid_len, head_len = (3, 6) if major == 2 else (4, 10)
    while left >= head_len:
        head = fh.read(head_len)
        if len(head) < head_len or not head[:fid_len].strip(b"\x00"):
            break
        left -= head_len
        size = min(_id3_frame_size(head, major), left)
        left -= size
        if head[:fid_len] in (b"APIC", b"PIC"):
            fh.seek(size, os.SEEK_CUR)
            continue
        out += head
        out += fh.read(size)
    return bytes(out)


def _id3(fh: BinaryIO, info: _Info, want_cover: bool = True,
         mpeg: bool = True) -> tuple[dict, bytes | None]:
    """An ID3v2 tag's fields - and, for an MPEG audio file (*mpeg*), its
    length from the frames after it."""
    head = fh.read(10)
    if len(head) < 10 or head[:3] != b"ID3":
        if mpeg:
            fh.seek(0)
            _mp3_length(fh, 0, info)
        return {}, None
    major = head[3]
    size = 0
    for b in head[6:10]:                     # syncsafe
        size = (size << 7) | (b & 0x7F)
    most = min(size, 4 * 1024 * 1024)
    blob = fh.read(most) if want_cover else _id3_no_pictures(fh, most, major)
    tags: dict[str, str] = {}
    cover: bytes | None = None
    p = 0
    fid_len, head_len = (3, 6) if major == 2 else (4, 10)
    while p + head_len <= len(blob):
        fid = blob[p:p + fid_len]
        if not fid.strip(b"\x00"):
            break
        fsize = _id3_frame_size(blob[p:p + head_len], major)
        p += head_len
        body = blob[p:p + fsize]
        p += fsize
        if fsize <= 0:
            continue
        name = fid.decode("latin-1", "replace")
        if name in _ID3:
            field = _ID3[name]
            tags.setdefault(field, _id3_text(body, field in _NAMES)[:FIELD_MAX])
        elif name in ("TXXX", "TXX"):
            # A user's own field: "ALBUM ARTIST" and the like.
            key, *values = _id3_values(body) or [""]
            key = key.lower()
            val = ", ".join(v for v in values if v)
            if key in _ALIAS and val:
                tags.setdefault(key, val[:FIELD_MAX])
        elif name in ("USLT", "ULT") and not info.lyrics:
            info.lyrics = _id3_lyrics(body)
        elif name in ("APIC", "PIC") and cover is None and want_cover:
            try:
                q = 1
                if name == "APIC":
                    q = body.index(b"\x00", 1) + 1
                else:
                    q = 4                     # 3-char image format
                q += 1                        # picture type
                # A UTF-16 description ends in two zero bytes on a
                # character boundary - a single zero is just half of an
                # ASCII character.
                cover = body[_id3_after_text(body, body[0], q):] or None
            except ValueError:
                cover = None
    if mpeg:
        footer = 10 if major == 4 and head[5] & 0x10 else 0
        _mp3_length(fh, 10 + size + footer, info)
    return tags, cover


# -- MPEG audio frames (an MP3's length) --------------------------------------

#: Bit rates in kbit/s by (MPEG-1?, layer) and index 1-14.
_RATES = {
    (True, 1): (32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448),
    (True, 2): (32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384),
    (True, 3): (32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
    (False, 1): (32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256),
    (False, 2): (8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
}
_SAMPLE_RATES = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}


def _frame_head(b: bytes) -> tuple[int, int, int, bool, int] | None:
    """(bit rate, sample rate, samples per frame, MPEG-1, channel mode) of
    the frame header in *b*, or None."""
    if len(b) < 4 or b[0] != 0xFF or (b[1] & 0xE0) != 0xE0:
        return None
    version = (b[1] >> 3) & 3            # 3: MPEG-1, 2: MPEG-2, 0: MPEG-2.5
    layer = 4 - ((b[1] >> 1) & 3)        # 1, 2, 3; 4 is reserved
    rate_i = b[2] >> 4
    sr_i = (b[2] >> 2) & 3
    if version == 1 or layer == 4 or rate_i in (0, 15) or sr_i == 3:
        return None
    mpeg1 = version == 3
    table = _RATES[(mpeg1, layer)] if mpeg1 else _RATES[(False, 1 if layer == 1 else 2)]
    bitrate = table[rate_i - 1] * 1000
    sample_rate = _SAMPLE_RATES[version][sr_i]
    if layer == 1:
        spf = 384
    elif layer == 2 or mpeg1:
        spf = 1152
    else:
        spf = 576
    return bitrate, sample_rate, spf, mpeg1, b[3] >> 6


def _mp3_length(fh: BinaryIO, start: int, info: _Info) -> None:
    try:
        size = os.fstat(fh.fileno()).st_size
        fh.seek(start)
        blob = fh.read(_SYNC_SPAN)
    except (OSError, ValueError, AttributeError):
        return
    at = 0
    while True:
        at = blob.find(b"\xff", at)
        if at < 0 or at + 4 > len(blob):
            return
        head = _frame_head(blob[at:at + 4])
        if head is not None:
            break
        at += 1
    bitrate, sample_rate, spf, mpeg1, mode = head
    mono = mode == 3
    side = (17 if mono else 32) if mpeg1 else (9 if mono else 17)
    x = at + 4 + side
    tag = blob[x:x + 4]
    if tag in (b"Xing", b"Info") and len(blob) >= x + 12:
        flags = int.from_bytes(blob[x + 4:x + 8], "big")
        if flags & 1:
            frames = int.from_bytes(blob[x + 8:x + 12], "big")
            if frames:
                info.length = _sane_length(frames * spf / sample_rate)
                return
    v = at + 4 + 32
    if blob[v:v + 4] == b"VBRI" and len(blob) >= v + 18:
        frames = int.from_bytes(blob[v + 14:v + 18], "big")
        if frames:
            info.length = _sane_length(frames * spf / sample_rate)
            return
    audio = size - start - at
    if bitrate and audio > 0:
        info.length = _sane_length(audio * 8 / bitrate)


# -- MP4 / M4A ---------------------------------------------------------------

_MP4 = {b"\xa9ART": "artist", b"\xa9alb": "album", b"\xa9nam": "title",
        b"trkn": "track", b"\xa9day": "date", b"aART": "albumartist",
        b"disk": "disc", b"cpil": "compilation"}


def _mp4_ilst(blob: bytes, info: _Info | None = None) -> tuple[dict, bytes | None]:
    tags: dict[str, str] = {}
    cover: bytes | None = None
    p = 0
    while p + 8 <= len(blob):
        size = int.from_bytes(blob[p:p + 4], "big")
        name = blob[p + 4:p + 8]
        if size < 8 or p + size > len(blob):
            break
        body = blob[p + 8:p + size]
        if name in _MP4 or name in (b"covr", b"\xa9lyr"):
            # value sits in a 'data' box: 4 size + 4 'data' + 4 type + 4 loc
            if len(body) >= 16 and body[4:8] == b"data":
                val = body[16:int.from_bytes(body[:4], "big")]
                if name == b"covr":
                    cover = cover or (val or None)
                elif name in (b"trkn", b"disk"):
                    if len(val) >= 4:
                        tags.setdefault(_MP4[name], str(int.from_bytes(val[2:4], "big")))
                elif name == b"cpil":
                    tags.setdefault("compilation", "1" if val[:1] == b"\x01" else "0")
                elif name == b"\xa9lyr":
                    if info is not None and not info.lyrics:
                        info.lyrics = val[:LYRICS_MAX * 2].decode(
                            "utf-8", "replace")[:LYRICS_MAX]
                else:
                    tags.setdefault(_MP4[name], _clean(val))
        p += size
    return tags, cover


def _mp4_length(blob: bytes, info: _Info) -> None:
    at = blob.find(b"mvhd")
    if at < 0:
        return
    body = blob[at + 4:at + 4 + 36]
    if len(body) < 20:
        return
    if body[0] == 1:
        if len(body) < 32:
            return
        scale = int.from_bytes(body[20:24], "big")
        dur = int.from_bytes(body[24:32], "big")
    else:
        scale = int.from_bytes(body[12:16], "big")
        dur = int.from_bytes(body[16:20], "big")
    if scale and dur and dur != 0xFFFFFFFF:
        info.length = _sane_length(dur / scale)


#: How many boxes of an MP4 are stepped over to its header, and how much of
#: the header is read.
_BOXES_MAX = 256
_MOOV_MAX = 8 * 1024 * 1024


def _mp4_header(fh: BinaryIO) -> bytes:
    """The moov box, wherever it is: first in a file written for streaming,
    last - behind all the sound - as ffmpeg writes one. The boxes before it
    are stepped over by their sizes, never read. b"" for none."""
    at = 0
    for _ in range(_BOXES_MAX):
        fh.seek(at)
        head = fh.read(16)
        if len(head) < 8:
            break
        size, kind, start = int.from_bytes(head[:4], "big"), head[4:8], 8
        if size == 1 and len(head) == 16:
            size, start = int.from_bytes(head[8:16], "big"), 16
        if kind == b"moov":
            fh.seek(at + start)
            return fh.read(min(size - start, _MOOV_MAX) if size > start else _MOOV_MAX)
        if size < start or size >= 1 << 62:
            break                            # 0: the rest of the file
        at += size
    return b""


def _mp4(fh: BinaryIO, info: _Info, want_cover: bool = True) -> tuple[dict, bytes | None]:
    fh.seek(0)
    if fh.read(8)[4:8] != b"ftyp":
        return {}, None
    blob = _mp4_header(fh)
    _mp4_length(blob, info)
    at = blob.find(b"ilst")
    if at < 0:
        return {}, None
    tags, cover = _mp4_ilst(blob[at + 4:], info)
    return tags, (cover if want_cover else None)


# -- Ogg (Vorbis, Opus) ------------------------------------------------------

def _ogg_packets(blob: bytes, most: int = 3) -> list[bytes]:
    """The first *most* packets of the first logical stream in *blob*, the
    last as far as it goes: a large picture ends the comments, and the
    artist and title before it are whole."""
    packets: list[bytes] = []
    part = b""
    p = 0
    serial = None
    while p + 27 <= len(blob) and len(packets) < most:
        if blob[p:p + 4] != b"OggS":
            break
        segs = blob[p + 26]
        table = blob[p + 27:p + 27 + segs]
        if len(table) < segs:
            break
        this = blob[p + 14:p + 18]
        q = p + 27 + segs
        if serial is None:
            serial = this
        if this == serial:
            for lace in table:
                part += blob[q:q + lace]
                q += lace
                if lace < 255:
                    packets.append(part)
                    part = b""
                    if len(packets) >= most:
                        break
                if len(part) > 1024 * 1024:
                    return [*packets, part]
        else:
            q += sum(table)
        p = q
    if part and len(packets) < most:
        packets.append(part)
    return packets


def _ogg(fh: BinaryIO, info: _Info) -> tuple[dict, bytes | None]:
    fh.seek(0)
    blob = fh.read(512 * 1024)
    if not blob.startswith(b"OggS"):
        return {}, None
    packets = _ogg_packets(blob)
    tags: dict[str, str] = {}
    if not packets:
        return tags, None
    first = packets[0]
    if first.startswith(b"\x01vorbis") and len(first) >= 16:
        info.rate = int.from_bytes(first[12:16], "little")
    elif first.startswith(b"OpusHead") and len(first) >= 12:
        info.rate = 48000
        info.pre_skip = int.from_bytes(first[10:12], "little")
    for pk in packets[1:]:
        if pk.startswith(b"\x03vorbis"):
            _vorbis_comments(pk[7:], tags, info)
            break
        if pk.startswith(b"OpusTags"):
            _vorbis_comments(pk[8:], tags, info)
            break
    if info.rate:
        try:
            size = os.fstat(fh.fileno()).st_size
            fh.seek(max(0, size - _OGG_TAIL))
            tail = fh.read(_OGG_TAIL)
        except (OSError, ValueError, AttributeError):
            tail = b""
        at = tail.rfind(b"OggS")
        if at >= 0 and len(tail) >= at + 14:
            granule = int.from_bytes(tail[at + 6:at + 14], "little")
            if 0 < granule < (1 << 62):
                info.length = _sane_length((granule - info.pre_skip) / info.rate)
    return tags, None


# -- the front door ----------------------------------------------------------

def probe(path: str, want_cover: bool = False) -> Probe:
    """What *path*'s header says. Never raises: a file the reader does not
    understand, or cannot read, answers empty tags."""
    info = _Info()
    try:
        with open(path, "rb", buffering=READ_AHEAD) as fh:
            ext = os.path.splitext(path)[1].lower()
            if ext == ".flac":
                tags, cover = _flac(fh, info, want_cover)
            elif ext in (".m4a", ".mp4", ".m4b", ".aac", ".alac"):
                tags, cover = _mp4(fh, info, want_cover)
            elif ext in (".ogg", ".oga", ".opus", ".spx"):
                tags, cover = _ogg(fh, info)
            else:
                tags, cover = _id3(fh, info, want_cover, ext in (".mp3", ".mp2"))
                if not tags and ext not in (".mp3",):
                    fh.seek(0)
                    other = _Info()
                    tags, cover = _flac(fh, other, want_cover)
                    if tags:
                        info = other
    except (OSError, ValueError) as e:
        log.debug("tag read failed: %s", type(e).__name__)
        return Probe({})
    except Exception as e:          # a reader's slip is no tag, never a crash
        log.debug("tag read slipped: %r", e)
        return Probe({})
    out: dict[str, str] = {}
    for k, v in tags.items():
        key = _ALIAS.get(k, k)
        if key in _FIELDS and _clean(v):
            out.setdefault(key, _clean(v))
    return Probe(out, info.length, info.lyrics.replace("\x00", "").strip(),
                 cover if want_cover else None)


def read_tags(path: str, want_cover: bool = False):
    """(tags, cover_bytes) for *path*. Both may be empty/None; a file the
    reader does not understand simply answers nothing rather than raising."""
    got = probe(path, want_cover)
    return got.tags, got.cover


def number(text: str) -> int:
    """A track's or disc's number from "3", "3/12" or "03": 0 for none."""
    head = str(text or "").split("/")[0].strip()
    return int(head) if head.isascii() and head.isdigit() and len(head) <= 4 else 0


def display_name(path: str, tags: dict | None = None) -> str:
    """What to call the track in a list: "3. Jail" from the tags, or the
    file name when there are none."""
    t = tags if tags is not None else read_tags(path)[0]
    title = t.get("title")
    if not title:
        return os.path.splitext(os.path.basename(path))[0]
    num = number(t.get("track") or "")
    return f"{num}. {title}" if num else title


def cover_bytes(path: str) -> bytes | None:
    return read_tags(path, want_cover=True)[1]
