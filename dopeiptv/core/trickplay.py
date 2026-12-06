"""Pictures along a title's timeline, where its source gives them. No Qt.

Hovering a film's or an episode's seek bar shows the picture at that point
(media/thumbs.py) when the source has them:

- Jellyfin's trickplay (10.9 and later): tiles of ``cols`` x ``rows``
  thumbnails, one every ``interval`` ms, at
  ``/Videos/<item>/Trickplay/<width>/<n>.jpg`` - what the item says of them
  (its ``Trickplay`` field, asked on the requests that load the title
  anyway) read by ``spec_jellyfin``; ``tile_of`` names the tile and the
  rectangle in it for a moment.
- Plex's index pictures: one BIF file per part (Roku's format) at
  ``/library/parts/<part>/indexes/sd``, offered when the part says so
  (``spec_plex``); ``parse_bif`` reads its table, ``bif_frame`` names the
  picture for a moment.

Everything read as from outside: a spec checked again where a row keeps it
(``clean_spec``), every number in range, a BIF's table within its bytes,
in order, at most ``BIF_FRAMES`` pictures of at most ``BIF_FRAME_MAX`` bytes;
what is fetched no more than ``TILE_MAX`` / ``BIF_MAX`` bytes.
"""
from __future__ import annotations

import re
import struct
from typing import Any, NamedTuple

from . import num

TILES = "tiles"
BIF = "bif"
#: A tile's file read no further (bytes).
TILE_MAX = 8 * 1024 * 1024
#: A BIF read no further: two hours of Plex's sd pictures are some 30 MB.
BIF_MAX = 48 * 1024 * 1024
BIF_MAGIC = b"\x89BIF\r\n\x1a\n"
BIF_FRAMES = 100_000
BIF_FRAME_MAX = 1024 * 1024
#: The width asked of Jellyfin's tiles: the one nearest this.
WANT_WIDTH = 320
_ID = re.compile(r"^[0-9a-fA-F]{32}$")


class Tile(NamedTuple):
    n: int            # which tile
    x: int            # the thumbnail's rectangle in it
    y: int
    w: int
    h: int


class BifEntry(NamedTuple):
    ms: int           # when it is, in milliseconds
    start: int        # its bytes in the file
    end: int


def _whole(v: Any, lo: int, hi: int) -> int | None:
    return num.whole(v, None, lo=lo, hi=hi)


def spec_jellyfin(raw: Any, item_id: Any) -> dict | None:
    """A Jellyfin item's ``Trickplay`` field ({media source: {width: info}})
    as a spec for its tiles - the width nearest ``WANT_WIDTH`` - or None."""
    if not isinstance(raw, dict) or not isinstance(item_id, str) or not _ID.match(item_id):
        return None
    best: dict | None = None
    for source, widths in list(raw.items())[:8]:
        if not isinstance(source, str) or not _ID.match(source) or not isinstance(widths, dict):
            continue
        for info in list(widths.values())[:16]:
            if not isinstance(info, dict):
                continue
            spec = clean_spec({"kind": TILES, "item": item_id, "source": source,
                               "width": info.get("Width"), "height": info.get("Height"),
                               "cols": info.get("TileWidth"), "rows": info.get("TileHeight"),
                               "count": info.get("ThumbnailCount"),
                               "interval": info.get("Interval")})
            if spec is not None and (best is None or abs(spec["width"] - WANT_WIDTH)
                                     < abs(best["width"] - WANT_WIDTH)):
                best = spec
    return best


def spec_plex(media: Any) -> dict | None:
    """A Plex item's first part as a spec for its BIF, when the part says
    it has the sd index pictures; else None."""
    if not isinstance(media, list) or not media or not isinstance(media[0], dict):
        return None
    parts = media[0].get("Part")
    part = parts[0] if isinstance(parts, list) and parts and isinstance(parts[0], dict) else None
    if part is None or "sd" not in str(part.get("indexes") or "").split(","):
        return None
    return clean_spec({"kind": BIF, "part": part.get("id")})


def clean_spec(spec: Any) -> dict | None:
    """*spec* as a row keeps it, checked again; None when it is none."""
    if not isinstance(spec, dict):
        return None
    if spec.get("kind") == BIF:
        part = _whole(spec.get("part"), 1, 2 ** 53)
        return {"kind": BIF, "part": part} if part is not None else None
    if spec.get("kind") != TILES:
        return None
    item, source = spec.get("item"), spec.get("source")
    if not (isinstance(item, str) and _ID.match(item) and isinstance(source, str)
            and _ID.match(source)):
        return None
    out: dict[str, Any] = {"kind": TILES, "item": item, "source": source}
    for key, lo, hi in (("width", 32, 1024), ("height", 18, 1024), ("cols", 1, 20),
                        ("rows", 1, 20), ("count", 1, 200_000), ("interval", 250, 600_000)):
        v = _whole(spec.get(key), lo, hi)
        if v is None:
            return None
        out[key] = v
    if out["width"] * out["cols"] * out["height"] * out["rows"] > 64 << 20:
        return None                 # a tile larger than any real one
    return out


def tile_of(spec: dict, secs: Any) -> Tile | None:
    """The tile, and the rectangle in it, for the moment *secs* in."""
    t = num.number(secs, None, lo=0.0, hi=1e7)
    if t is None or spec.get("kind") != TILES:
        return None
    n = min(int(t * 1000 // spec["interval"]), spec["count"] - 1)
    per = spec["cols"] * spec["rows"]
    k = n % per
    return Tile(n // per, (k % spec["cols"]) * spec["width"], (k // spec["cols"]) * spec["height"],
                spec["width"], spec["height"])


def tile_path(spec: dict, index: int) -> tuple[str, dict[str, str]]:
    """A tile's path on the server and its query."""
    return (f"/Videos/{spec['item']}/Trickplay/{spec['width']}/{int(index)}.jpg",
            {"mediaSourceId": spec["source"]})


def bif_path(spec: dict) -> str:
    return f"/library/parts/{spec['part']}/indexes/sd"


def parse_bif(data: Any) -> list[BifEntry]:
    """A BIF file's table of pictures - [] for anything that is not one, or
    a table that leaves its bytes, goes backwards or holds a picture larger
    than ``BIF_FRAME_MAX``."""
    if not isinstance(data, (bytes, bytearray, memoryview)) or len(data) < 64:
        return []
    data = bytes(data[:BIF_MAX])
    if data[:8] != BIF_MAGIC:
        return []
    count, mult = struct.unpack_from("<II", data, 12)
    mult = mult or 1000
    if not 0 < count <= BIF_FRAMES or mult > 60_000 or 64 + (count + 1) * 8 > len(data):
        return []
    out: list[BifEntry] = []
    table = struct.unpack_from(f"<{2 * (count + 1)}I", data, 64)
    last_ms = -1
    for i in range(count):
        stamp, start = table[2 * i], table[2 * i + 1]
        end = table[2 * i + 3]
        ms = stamp * mult
        if not (64 + (count + 1) * 8 <= start < end <= len(data)) or end - start > BIF_FRAME_MAX:
            return []
        if ms < last_ms:
            return []
        last_ms = ms
        out.append(BifEntry(ms, start, end))
    return out


def bif_frame(entries: list[BifEntry], secs: Any) -> int | None:
    """The picture for the moment *secs* in: the last one at or before it."""
    t = num.number(secs, None, lo=0.0, hi=1e7)
    if t is None or not entries:
        return None
    ms = t * 1000
    lo, hi = 0, len(entries) - 1
    if entries[0].ms > ms:
        return 0
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if entries[mid].ms <= ms:
            lo = mid
        else:
            hi = mid - 1
    return lo
