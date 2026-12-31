"""A favourites folder's look and place, no Qt: the icon it carries - one
of the app's own drawn ones (``ICONS``) or an emoji the person typed -, its
colour - one of the theme's accents by name (``ACCENTS``; the free colours
of before read as the accent they were, ``OLD_COLOURS``) - and where it
stands among the folders (``ORDER_KEY``: the person's order, the same
everywhere a folder is listed - the category column, Home's folders, TV
mode, the phone remote; one the order does not name after those, by name).

What a store keeps of a folder's look is beside its favourites, in its dict
per folder under ``<key>_colors`` (core/stores.FavoriteStore) - "icon" and
"accent" next to the older "color" / "bgcolor" -, so a rename, a removal,
sync and a backup carry it as they carry the colours, and an older app
carries it on untouched. The order is a profile's own setting of its own
(a list of the folders' names), synced with the settings.

Read as from outside (a synced copy, a backup, a hand-edited file): an
icon neither ours nor an emoji, an accent not known, an order that is no
list of names - none of it. Each icon is drawn from its shapes on a
24-unit grid (``shapes``) - the window paints them (ui/fav_icons.py), the
phone remote's page draws the same as SVG (``svg``)."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

from . import safe_json

#: The folders' order: their names, as the person arranged them (a
#: profile's own, core/profiles.py; synced with the settings, core/sync.py).
ORDER_KEY = "fav_folder_order"
#: The most names the order keeps, the longest name it keeps, the most
#: text it reads.
ORDER_MAX = 500
NAME_MAX = 200
ORDER_TEXT_MAX = 256 * 1024

#: The colours a folder may have: the theme's accents by name
#: (ui/theme.py ACCENTS - tests/test_fav_look.py holds the two together).
ACCENTS = ("blue", "purple", "teal", "green", "orange", "pink", "red", "gold",
           "indigo", "mint")
#: The colours the old menus offered, read as the accent each was.
OLD_COLOURS = {"#4c8dff": "blue", "#2fbf71": "green", "#ff9f43": "orange",
               "#ff5c5c": "red", "#8e6bff": "purple", "#2ac3c3": "teal",
               "#ff5c8a": "pink"}
#: The most code points an emoji may be (a family, a flag of a region).
EMOJI_MAX = 16

#: The icons the app draws, in the order the picker offers them: each a
#: few shapes on a 24-unit grid - ("p", path data: M L H V C Q Z, absolute
#: or relative), ("c", cx, cy, r) a circle, ("r", x, y, w, h, radius) a
#: rounded box, ("d", cx, cy, r) a dot filled - all stroked 2 units wide
#: with round ends but the dots.
ICONS: dict[str, tuple[tuple[Any, ...], ...]] = {
    "star": (("p", "M12 3.6l2.6 5.3 5.8.8-4.2 4.1 1 5.8-5.2-2.7-5.2 2.7 1-5.8-4.2-4.1 5.8-.8z"),),
    "heart": (("p", "M12 19.6C7 16.2 3.6 13.1 3.6 9.3 3.6 6.9 5.5 5 7.8 5c1.7 0 3.2.9 4.2 2.3"
                    "C13 5.9 14.5 5 16.2 5c2.3 0 4.2 1.9 4.2 4.3 0 3.8-3.4 6.9-8.4 10.3z"),),
    "sport": (("c", 12, 12, 8.5),
              ("p", "M12 8.4l3.1 2.3-1.2 3.6h-3.8l-1.2-3.6z"),
              ("p", "M12 8.4V3.5M15.1 10.7l4.6-1.5M13.9 14.3l2.8 3.9M10.1 14.3l-2.8 3.9"
                    "M8.9 10.7l-4.6-1.5")),
    "trophy": (("p", "M8 4h8v5c0 2.2-1.8 4-4 4c-2.2 0-4-1.8-4-4z"),
               ("p", "M8 6H5.5c0 2.3 1.2 3.8 3 4.2M16 6h2.5c0 2.3-1.2 3.8-3 4.2"),
               ("p", "M12 13v3.5M8.5 20.5h7M9.5 20.5c0-2.2 1.1-4 2.5-4c1.4 0 2.5 1.8 2.5 4")),
    "news": (("r", 3.5, 5, 17, 14, 2),
             ("p", "M7.5 9h4v3.5h-4z"),
             ("p", "M14.5 9.5h2.5M14.5 12h2.5M7.5 15.5h9.5")),
    "kids": (("p", "M12 14.5c-3 0-5.5-2.8-5.5-6.1C6.5 5.6 9 3.5 12 3.5c3 0 5.5 2.1 5.5 4.9"
                   "c0 3.3-2.5 6.1-5.5 6.1z"),
             ("p", "M10.9 16.3h2.2L12 14.5z"),
             ("p", "M12 16.3c0 1.4-1.3 1.9-1.3 3.1c0 .9.6 1.5 1.3 1.7")),
    "film": (("r", 4, 3.5, 16, 17, 2),
             ("p", "M8 3.5v17M16 3.5v17M4 8h4M4 12h4M4 16h4M16 8h4M16 12h4M16 16h4")),
    "tv": (("r", 3, 6.5, 18, 12, 2),
           ("p", "M8.5 21h7M8.5 2.8L12 6.5l3.5-3.7")),
    "music": (("p", "M9 17.5V6l11-2.2v11.5"),
              ("c", 6.5, 17.5, 2.5),
              ("c", 17.5, 15.3, 2.5)),
    "camera": (("r", 2.5, 7, 12.5, 10, 2),
               ("p", "M15 10.6l6-3.1v9l-6-3.1z")),
    "globe": (("c", 12, 12, 8.5),
              ("p", "M3.5 12h17"),
              ("p", "M12 3.5c2.3 2.3 3.5 5.2 3.5 8.5c0 3.3-1.2 6.2-3.5 8.5"
                    "M12 3.5C9.7 5.8 8.5 8.7 8.5 12c0 3.3 1.2 6.2 3.5 8.5")),
    "flag": (("p", "M5.5 21V3.8"),
             ("p", "M5.5 4.6c2.4-1.4 4.6-1.4 6.8 0c2.2 1.4 4.4 1.4 6.7 0v9.2c-2.3 1.4-4.5 1.4-6.7 0"
                   "c-2.2-1.4-4.4-1.4-6.8 0")),
    "home": (("p", "M3.8 11.2L12 4.5l8.2 6.7"),
             ("p", "M6 9.5V19c0 .6.4 1 1 1h3.5v-5.5h3V20H17c.6 0 1-.4 1-1V9.5")),
    "book": (("p", "M12 6.5C10.3 5.2 7.8 4.5 3.8 4.5v13c4 0 6.5.7 8.2 2c1.7-1.3 4.2-2 8.2-2v-13"
                   "c-4 0-6.5.7-8.2 2z"),
             ("p", "M12 6.5v13")),
    "food": (("p", "M6 3v5.5c0 1.5 1.3 2.5 2.7 2.5c1.4 0 2.8-1 2.8-2.5V3M8.7 3v18"),
             ("p", "M18 21V3c-2.1 1.3-3.5 4-3.5 7.4V14H18")),
    "plane": (("p", "M12 2.8c.9 0 1.5.9 1.5 2v4.5l7 4.2v2l-7-2v4.2l2.5 1.9v1.6L12 20.2l-4 1v-1.6"
                    "l2.5-1.9v-4.2l-7 2v-2l7-4.2V4.8c0-1.1.6-2 1.5-2z"),),
    "leaf": (("p", "M5.5 18.5C4.6 10.6 9.6 5 19.8 4.3c.6 10.2-5 15.3-14.3 14.2z"),
             ("p", "M5.5 18.5c2.6-4.2 5.6-7.2 9.6-9.4")),
    "game": (("p", "M7.2 7.5h9.6c2.5 0 4.3 2 4.6 4.7l.5 4.1c.2 1.8-1.9 2.8-3.2 1.5L16.2 15.4H7.8"
                   "l-2.5 2.4c-1.3 1.3-3.4.3-3.2-1.5l.5-4.1c.3-2.7 2.1-4.7 4.6-4.7z"),
             ("p", "M7.8 9.9v3.4M6.1 11.6h3.4"),
             ("d", 15.4, 10.6, 1.15),
             ("d", 17.6, 12.7, 1.15)),
    "smile": (("c", 12, 12, 8.5),
              ("p", "M8.4 13.8c.9 1.6 2.1 2.4 3.6 2.4c1.5 0 2.7-.8 3.6-2.4"),
              ("d", 9.2, 9.6, 1.15),
              ("d", 14.8, 9.6, 1.15)),
    "moon": (("p", "M19.6 14.4c-1 .4-2.1.6-3.2.6c-4.6 0-8.3-3.7-8.3-8.3c0-1.1.2-2.2.6-3.2"
                   "C5.6 4.9 3.6 7.9 3.6 11.4c0 4.7 3.8 8.6 8.6 8.6c3.5 0 6.4-2.2 7.4-5.6z"),),
}

#: What a folder with no icon of its own is drawn with where every folder
#: shows one (the category column): a folder. Never kept, never offered.
DEFAULT_ICON = "folder"
_DEFAULT_SHAPES = (("p", "M3.5 7c0-1.1.9-2 2-2h3.6l2 2.2h7.4c1.1 0 2 .9 2 2V17c0 1.1-.9 2-2 2h-13"
                         "c-1.1 0-2-.9-2-2z"),)

#: The words a screen reader says for each icon (an i18n key per icon).
ICON_WORDS = {name: f"fav_icon_{name}" for name in ICONS}

#: The marks the app draws for its own rows in a category column - Every
#: source, Recently added, Continue watching, the series followed -, in the
#: icons' own line (the same shapes and grid). Never a folder's: the picker
#: does not offer them and a folder's look never names one (``Look.drawn``).
MARKS: dict[str, tuple[tuple[Any, ...], ...]] = {
    "layers": (("p", "M12 3.8l8.5 4.4L12 12.6 3.5 8.2z"),
               ("p", "M3.5 12.2l8.5 4.4 8.5-4.4"),
               ("p", "M3.5 16.2l8.5 4.4 8.5-4.4")),
    "sparkle": (("p", "M10 4c.7 4.6 2.4 6.3 7 7c-4.6.7-6.3 2.4-7 7c-.7-4.6-2.4-6.3-7-7"
                      "c4.6-.7 6.3-2.4 7-7z"),
                ("p", "M18.5 3v4M16.5 5h4")),
    "resume": (("c", 12, 12, 8.5),
               ("p", "M10.2 8.6l5 3.4-5 3.4z")),
    "replay": (("p", "M11.5 6.5v11L4 12z"), ("p", "M20 6.5v11L12.5 12z")),
    "bell": (("p", "M6.5 16.5V11c0-3 2.5-5.5 5.5-5.5s5.5 2.5 5.5 5.5v5.5l1.5 1.5H5z"),
             ("p", "M10.2 20.2c.4.7 1 1 1.8 1s1.4-.3 1.8-1M12 3.5v2")),
}

_NUMBER = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_TOKEN = re.compile(r"[MmLlHhVvCcSsQqTtZz]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_ARITY = {"M": 2, "L": 2, "H": 1, "V": 1, "C": 6, "S": 4, "Q": 4, "T": 2, "Z": 0}
#: Format characters an emoji is made with: the zero-width joiner and the
#: tags of a region's flag.
_JOINERS = frozenset({"‍"} | {chr(c) for c in range(0xE0020, 0xE0080)})


@dataclass(frozen=True)
class Look:
    """A folder's look: its *icon* (a name in ``ICONS``, an emoji, or "")
    and its *accent* (a name in ``ACCENTS``, or "")."""
    icon: str = ""
    accent: str = ""

    @property
    def drawn(self) -> bool:
        """Whether its icon is one the app draws."""
        return self.icon in ICONS

    @property
    def emoji(self) -> str:
        return "" if self.drawn else self.icon

    def __bool__(self) -> bool:
        return bool(self.icon or self.accent)


# -- what a folder looks like ---------------------------------------------------------

def is_emoji(text: Any) -> bool:
    """Whether *text* is one emoji as a person types it: no ASCII at all,
    nothing invisible but the joiners an emoji is made with, at most
    ``EMOJI_MAX`` code points, and a symbol among them."""
    if not isinstance(text, str) or not 0 < len(text) <= EMOJI_MAX:
        return False
    symbol = False
    for ch in text:
        if ord(ch) < 128:
            return False
        cat = unicodedata.category(ch)
        if cat[0] in "CZ" and ch not in _JOINERS:
            return False
        if cat == "So":
            symbol = True
    return symbol


def clean_icon(value: Any) -> str:
    """An icon as kept: a name in ``ICONS`` or an emoji, else ""."""
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if value in ICONS:
        return value
    return value if is_emoji(value) else ""


def clean_accent(value: Any) -> str:
    """An accent as kept: a name in ``ACCENTS``, else ""."""
    return value if isinstance(value, str) and value in ACCENTS else ""


def look_of(raw: Any) -> Look:
    """A folder's look as a store keeps it (its dict under ``<key>_colors``):
    its icon and accent - a colour from the old menus read as the accent it
    was (the background's before the text's) -, anything else none."""
    if not isinstance(raw, Mapping):
        return Look()
    accent = clean_accent(raw.get("accent"))
    if not accent:
        for old in (raw.get("bgcolor"), raw.get("color")):
            if isinstance(old, str) and old.lower() in OLD_COLOURS:
                accent = OLD_COLOURS[old.lower()]
                break
    return Look(clean_icon(raw.get("icon")), accent)


def first_look(raws: Iterable[Any]) -> Look:
    """The look of a folder several stores hold: each part from the first
    store that gives it (the stores in their order, the source in use's
    first)."""
    icon = accent = ""
    for raw in raws:
        got = look_of(raw)
        icon = icon or got.icon
        accent = accent or got.accent
        if icon and accent:
            break
    return Look(icon, accent)


# -- how an icon is drawn ---------------------------------------------------------------

def path_ops(d: str) -> list[tuple[Any, ...]]:
    """Path data as absolute steps - ("M", x, y), ("L", x, y), ("C", x1, y1,
    x2, y2, x, y), ("Q", x1, y1, x, y), ("Z",) -, the shorthands (H, V, S, T)
    and relative steps made whole. Linear in the data; a step cut short
    ends it."""
    tokens = _TOKEN.findall(d or "")
    out: list[tuple[Any, ...]] = []
    x = y = sx = sy = 0.0
    last_c: tuple[float, float] | None = None
    last_q: tuple[float, float] | None = None
    cmd = ""
    i, n = 0, len(tokens)
    while i < n:
        tok = tokens[i]
        if not _NUMBER.fullmatch(tok):
            cmd = tok
            i += 1
            if cmd in "Zz":
                out.append(("Z",))
                x, y = sx, sy
                last_c = last_q = None
                continue
        elif not cmd or cmd in "Zz":
            break
        up = cmd.upper()
        need = _ARITY[up]
        if i + need > n or not all(_NUMBER.fullmatch(t) for t in tokens[i:i + need]):
            break
        v = [float(t) for t in tokens[i:i + need]]
        i += need
        rel = cmd.islower()
        if up == "M":
            x, y = (x + v[0], y + v[1]) if rel else (v[0], v[1])
            sx, sy = x, y
            out.append(("M", x, y))
            cmd = "l" if rel else "L"       # more pairs after a move are lines
            last_c = last_q = None
        elif up in ("L", "H", "V"):
            if up == "L":
                x, y = (x + v[0], y + v[1]) if rel else (v[0], v[1])
            elif up == "H":
                x = x + v[0] if rel else v[0]
            else:
                y = y + v[0] if rel else v[0]
            out.append(("L", x, y))
            last_c = last_q = None
        elif up in ("C", "S"):
            if up == "C":
                pts = v
            else:
                c1 = (2 * x - last_c[0], 2 * y - last_c[1]) if last_c else (x, y)
                pts = [c1[0] - x, c1[1] - y, *v] if rel else [c1[0], c1[1], *v]
            if rel:
                pts = [pts[k] + (x if k % 2 == 0 else y) for k in range(6)]
            out.append(("C", *pts))
            last_c = (pts[2], pts[3])
            last_q = None
            x, y = pts[4], pts[5]
        else:                               # Q, T
            if up == "Q":
                pts = v
            else:
                c1 = (2 * x - last_q[0], 2 * y - last_q[1]) if last_q else (x, y)
                pts = [c1[0] - x, c1[1] - y, *v] if rel else [c1[0], c1[1], *v]
            if rel:
                pts = [pts[k] + (x if k % 2 == 0 else y) for k in range(4)]
            out.append(("Q", *pts))
            last_q = (pts[0], pts[1])
            last_c = None
            x, y = pts[2], pts[3]
    return out


def shapes(name: str) -> tuple[tuple[Any, ...], ...]:
    """Icon *name*'s shapes (``ICONS``; ``DEFAULT_ICON``'s and ``MARKS``'
    too), none for a name not known."""
    if name == DEFAULT_ICON:
        return _DEFAULT_SHAPES
    return ICONS.get(name) or MARKS.get(name, ())


def _num(v: float) -> str:
    return f"{v:.2f}".rstrip("0").rstrip(".")


def svg(name: str) -> str:
    """Icon *name* as SVG markup in ``currentColor`` (the phone remote's page
    colours it), "" for a name not known. Only this module's own shapes
    go in: nothing from outside is written into it."""
    parts = []
    for shape in shapes(name):
        kind = shape[0]
        if kind == "p":
            parts.append(f'<path d="{shape[1]}"/>')
        elif kind == "c":
            parts.append(f'<circle cx="{_num(shape[1])}" cy="{_num(shape[2])}" r="{_num(shape[3])}"/>')
        elif kind == "r":
            parts.append(f'<rect x="{_num(shape[1])}" y="{_num(shape[2])}" width="{_num(shape[3])}"'
                         f' height="{_num(shape[4])}" rx="{_num(shape[5])}"/>')
        elif kind == "d":
            parts.append(f'<circle cx="{_num(shape[1])}" cy="{_num(shape[2])}" r="{_num(shape[3])}"'
                         ' fill="currentColor" stroke="none"/>')
    if not parts:
        return ""
    return ('<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"'
            ' stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
            + "".join(parts) + "</svg>")


# -- where a folder stands ----------------------------------------------------------------

def parse_order(raw: Any) -> list[str]:
    """The folders' order as kept (``ORDER_KEY``): their names, each once,
    at most ``ORDER_MAX`` of at most ``NAME_MAX`` characters; anything else
    - too long, not a list of names - reads as none."""
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    if isinstance(raw, str):
        if not raw or len(raw) > ORDER_TEXT_MAX:
            return []
        try:
            raw = safe_json.loads(raw)
        except (ValueError, RecursionError):
            return []
    if not isinstance(raw, list):
        return []
    names = [x for x in raw if isinstance(x, str) and 0 < len(x) <= NAME_MAX]
    return list(dict.fromkeys(names))[:ORDER_MAX]


def dump_order(names: Sequence[str]) -> str:
    """*names* as kept: each once, the first ``ORDER_MAX``."""
    import json
    return json.dumps(parse_order(list(names)), ensure_ascii=False)


def in_order(names: Iterable[str], order: Sequence[str]) -> list[str]:
    """*names*, each once, as *order* has them; one it does not name after
    those, by name (whatever its case)."""
    rank = {n: i for i, n in enumerate(order)}
    unique = list(dict.fromkeys(str(n) for n in names))
    at = {n: i for i, n in enumerate(unique)}
    # Names alike but for their case keep the order they came in (as the
    # folders were listed before there was an order: sorted by str.lower).
    return sorted(unique, key=lambda n: (0, rank[n], "", 0) if n in rank
                  else (1, 0, n.casefold(), at[n]))


def placed(order: Sequence[str], names: Iterable[str], shown: Sequence[str]) -> list[str]:
    """The order once the folders *shown* (the names a view lists, in the
    order the person put them) take the places they held among every folder
    the order knows and the view's *names*: the rest keep theirs - a view of
    one source's folders moves nothing of another's."""
    full = in_order([*order, *names], order)
    have = set(full)
    wanted = [n for n in dict.fromkeys(shown) if n in have]
    picked = set(wanted)
    slots = [i for i, n in enumerate(full) if n in picked]
    for i, name in zip(slots, wanted, strict=True):
        full[i] = name
    return full[:ORDER_MAX]


def stepped(order: Sequence[str], names: Sequence[str], name: str, step: int) -> list[str]:
    """The order with folder *name* one place up (*step* -1) or down (+1)
    among the folders a view lists (*names*); unchanged at either end."""
    shown = in_order(names, order)
    if name not in shown:
        return list(order)
    i = shown.index(name)
    j = i + (1 if step > 0 else -1)
    if not 0 <= j < len(shown):
        return list(order)
    shown[i], shown[j] = shown[j], shown[i]
    return placed(order, names, shown)


def renamed(order: Sequence[str], old: str, new: str, keep_old: bool = False) -> list[str]:
    """The order with folder *old* called *new* in its place (a folder of
    that name already there keeps its own place). *keep_old*: a folder of
    the old name is still there elsewhere (one source's renamed, another's
    not) - the new one goes just before it."""
    if old not in order:
        return list(order)
    if new in order:
        return list(order) if keep_old else [n for n in order if n != old]
    if keep_old:
        i = list(order).index(old)
        return [*order[:i], new, *order[i:]][:ORDER_MAX]
    return [new if n == old else n for n in order]


def without(order: Sequence[str], name: str) -> list[str]:
    """The order without folder *name* (removed)."""
    return [n for n in order if n != name]


def kept(order: Sequence[str], names: Iterable[str]) -> list[str]:
    """The order without the names no folder has any more (*names*: every
    folder of every source, as Home's folders know them)."""
    have = set(names)
    return [n for n in order if n in have]
