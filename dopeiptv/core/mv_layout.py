"""Multiview's layouts and its saved sets. No Qt.

Layouts (Settings > Multiview, ``mv_cells``): the grids of 2, 4, 6 and 9
cells, and one big cell with three or five small ones beside it ("1+3",
"1+5"); ``parse`` reads the setting - an older app's whole number too, and
anything else as the 2 x 2 grid -, ``count`` how many cells, ``places``
where each sits in a grid of equal rows and columns (row, column, rows,
columns: the big one first), ``big`` which cell is the big place.

Saved sets (``SETS_KEY``, a profile's own, synced as the other multiview
settings are): a name, a layout and each cell's channel by its source and
stream id with the name it was shown by - never an address, never what
played privately (the window leaves those cells out). Read as from outside
(``parse_sets``: at most ``SETS_MAX`` sets of the layout's cells, names one
line of at most ``NAME_MAX``), changed by ``with_set`` (one of the same name
replaced, the newest first) and ``without``.
"""
from __future__ import annotations

import json
from typing import Any

from . import safe_json

GRIDS = ("2", "4", "6", "9")
BIG = ("1+3", "1+5")
LAYOUTS = GRIDS + BIG
DEFAULT = "4"
#: The settings key of the saved sets.
SETS_KEY = "mv_sets"
SETS_MAX = 20
NAME_MAX = 60
TEXT_MAX = 200
#: The setting read no further (bytes).
RAW_MAX = 256 * 1024

_PLACES: dict[str, list[tuple[int, int, int, int]]] = {
    "2": [(0, 0, 1, 1), (0, 1, 1, 1)],
    "4": [(r, c, 1, 1) for r in range(2) for c in range(2)],
    "6": [(r, c, 1, 1) for r in range(2) for c in range(3)],
    "9": [(r, c, 1, 1) for r in range(3) for c in range(3)],
    # One big beside a column of three small: three quarters of the width.
    "1+3": [(0, 0, 3, 3), (0, 3, 1, 1), (1, 3, 1, 1), (2, 3, 1, 1)],
    # One big over two thirds each way, five small round it.
    "1+5": [(0, 0, 2, 2), (0, 2, 1, 1), (1, 2, 1, 1), (2, 0, 1, 1), (2, 1, 1, 1), (2, 2, 1, 1)],
}


def parse(value: Any) -> str:
    """The layout the setting names: "2", "4", "6", "9", "1+3" or "1+5" -
    an older app's whole number read too, anything else the default."""
    if isinstance(value, bool):
        return DEFAULT
    if isinstance(value, int):
        value = str(value)
    text = str(value).strip() if isinstance(value, str) else ""
    return text if text in LAYOUTS else DEFAULT


def count(layout: Any) -> int:
    return len(_PLACES[parse(layout)])


def places(layout: Any) -> list[tuple[int, int, int, int]]:
    """Each cell's (row, column, rows, columns), in the cells' order."""
    return list(_PLACES[parse(layout)])


def big(layout: Any) -> int | None:
    """The big place's cell (0), or None for a grid."""
    return 0 if parse(layout) in BIG else None


def _line(value: Any, most: int) -> str:
    if not isinstance(value, str):
        return ""
    text = "".join(c if c.isprintable() else " " for c in value[:most * 2])
    return " ".join(text.split())[:most].rstrip()


def _cell(raw: Any) -> dict | None:
    if not isinstance(raw, dict):
        return None
    source = _line(raw.get("source"), TEXT_MAX)
    stream = raw.get("stream")
    if isinstance(stream, bool) or not isinstance(stream, (int, str)):
        return None
    stream = _line(str(stream), TEXT_MAX)
    if not stream:
        return None
    return {"source": source, "stream": stream, "name": _line(raw.get("name"), TEXT_MAX)}


def parse_sets(raw: Any) -> list[dict]:
    """The saved sets as kept (JSON text, or its list), read as from
    outside: each {"name", "layout", "cells": [cell or None per place]}."""
    if isinstance(raw, str):
        if len(raw) > RAW_MAX:
            return []
        try:
            raw = safe_json.loads(raw) if raw.strip() else []
        except ValueError:
            return []
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    seen: set[str] = set()
    for entry in raw[:SETS_MAX * 2]:
        if not isinstance(entry, dict):
            continue
        name = _line(entry.get("name"), NAME_MAX)
        if not name or name.casefold() in seen:
            continue
        layout = parse(entry.get("layout"))
        cells_raw = entry.get("cells")
        cells_raw = cells_raw if isinstance(cells_raw, list) else []
        cells = [_cell(c) for c in cells_raw[:count(layout)]]
        cells += [None] * (count(layout) - len(cells))
        if not any(cells):
            continue
        seen.add(name.casefold())
        out.append({"name": name, "layout": layout, "cells": cells})
        if len(out) >= SETS_MAX:
            break
    return out


def dump_sets(sets: list[dict]) -> str:
    return json.dumps(parse_sets(sets), ensure_ascii=False, separators=(",", ":"))


def with_set(sets: list[dict], name: str, layout: str, cells: list) -> list[dict]:
    """*sets* with this one first - one of the same name replaced - at most
    SETS_MAX; unchanged when it has no name or no channel."""
    entry = parse_sets([{"name": name, "layout": layout, "cells": cells}])
    if not entry:
        return parse_sets(sets)
    key = entry[0]["name"].casefold()
    rest = [s for s in parse_sets(sets) if s["name"].casefold() != key]
    return (entry + rest)[:SETS_MAX]


def without(sets: list[dict], name: str) -> list[dict]:
    key = _line(name, NAME_MAX).casefold()
    return [s for s in parse_sets(sets) if s["name"].casefold() != key]
