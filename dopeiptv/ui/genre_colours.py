"""The guide's colours by genre (core/genres.py), and the words for what
the guide says of a programme (``facts_words``: "S2 E5 · New").

A calm tint per broad
genre, drawn from the theme's accent table (ui/theme.py's ACCENTS) over the
guide's own card colour - so every theme keeps its look, and the titles
stay readable on every card (tests/test_genre_colours.py holds each theme
to it). "Other" is the theme's own muted ink, a tone and no hue. Pure: hex
strings in, hex strings out; the guide makes its QColors of them.

The setting is the household's, Settings > Guide's "Colour the guide by
genre" (``KEY``, on by default).
"""

from __future__ import annotations

from ..core import genres
from ..i18n import tr
from . import theme

#: Settings > Guide: the guide coloured by genre ("true" / "false").
KEY = "guide_genre_colours"

#: Each genre's hue: an entry of ACCENTS (OTHER: the theme's muted ink).
HUES = {
    genres.FILM: "purple",
    genres.SERIES: "blue",
    genres.SPORT: "green",
    genres.NEWS: "orange",
    genres.KIDS: "gold",
    genres.DOCUMENTARY: "teal",
    genres.MUSIC: "pink",
}
#: How much of the hue over a card: a tint, never a fill.
TINT_DARK = 0.20
TINT_LIGHT = 0.16
#: The legend's swatch: the hue stronger, to be told apart at a glance.
SWATCH = 0.75


def on(settings) -> bool:
    """Whether the guide is coloured by genre (on unless turned off)."""
    try:
        value = settings.value(KEY, "true")
    except Exception:
        return True
    return str(value).lower() not in ("false", "0", "no", "off")


def hue(genre: str, palette: dict[str, str] | None = None) -> str:
    """*genre*'s colour, #rrggbb."""
    name = HUES.get(genre)
    if name is not None:
        return theme.ACCENTS[name][1]
    pal = theme.P if palette is None else palette
    return pal.get("muted") or theme.THEMES["graphite"]["muted"]


#: What the words on a card keep, whatever its tint: the title on a card
#: TEXT_NEED:1, the muted title on an aired one MUTED_NEED:1 (or what the
#: theme's own aired card gives, where that is less).
TEXT_NEED = 4.5
MUTED_NEED = 3.0
#: The tint is lowered in these steps until the words read, never below it.
_STEP = 0.02
_LEAST = 0.04


def fills(genre: str | None, block: str, board: str, light: bool,
          palette: dict[str, str] | None = None) -> tuple[str, str]:
    """A card of *genre* over the guide's card colour *block* on its board
    *board*: (its colour, its colour once aired) - *block*'s own and the
    plain aired one for no genre. The tint is TINT_LIGHT or TINT_DARK,
    lowered until the theme's text and muted ink read on it."""
    pal = theme.P if palette is None else palette
    plain_past = theme._mix(block, board, 0.45)
    if not genre:
        return block, plain_past
    text = pal.get("text") or theme.THEMES["graphite"]["text"]
    muted = pal.get("muted") or theme.THEMES["graphite"]["muted"]
    muted_need = min(MUTED_NEED, theme.contrast(muted, plain_past))
    colour = hue(genre, pal)
    ratio = TINT_LIGHT if light else TINT_DARK
    while True:
        fill = theme._mix(colour, block, ratio)
        aired = theme._mix(fill, board, 0.45)
        if ((theme.contrast(text, fill) >= TEXT_NEED
             and theme.contrast(muted, aired) >= muted_need) or ratio <= _LEAST):
            break
        ratio = round(ratio - _STEP, 4)
    if theme.contrast(text, fill) < TEXT_NEED or theme.contrast(muted, aired) < muted_need:
        return block, plain_past
    return fill, aired


def swatch(genre: str, block: str, palette: dict[str, str] | None = None) -> str:
    """The legend's square for *genre*."""
    return theme._mix(hue(genre, palette), block, SWATCH)


def genre_name(genre: str) -> str:
    """*genre* in the app's language."""
    return tr(f"genre_{genre}")


def episode_words(entry: dict) -> str:
    """A guide entry's episode as the app says it ("S2 E5", "E12"); "" for
    none."""
    episode = entry.get("episode") if isinstance(entry, dict) else None
    if not isinstance(episode, int) or isinstance(episode, bool):
        return ""
    season = entry.get("season")
    if isinstance(season, int) and not isinstance(season, bool):
        return tr("sp_se", s=season, e=episode)
    return tr("sp_episode_short", n=episode)


def facts_words(entry: dict, genre: bool = False) -> str:
    """What the guide says of a programme, on one line: its episode, New or
    Premiere, and with *genre* its broad genre ("S2 E5 · Thin Ice · New · Series");
    "" for nothing."""
    if not isinstance(entry, dict):
        return ""
    parts = [episode_words(entry)]
    subtitle = entry.get("subtitle")
    if isinstance(subtitle, str) and subtitle:
        parts.append(subtitle)
    if entry.get("new"):
        parts.append(tr("pill_new"))
    if entry.get("premiere"):
        parts.append(tr("guide_premiere"))
    if genre:
        g = genres.genre_of_entry(entry)
        if g:
            parts.append(genre_name(g))
    return " · ".join(p for p in parts if p)
