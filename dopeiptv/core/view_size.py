"""How big the places draw what they show, no Qt: one choice of four steps
on TV, Movies and Series alike (Small, Medium, Large, Extra large - the
header's size button), Medium what each looked like before there was a
choice.

TV keeps its own (``TV_KEY``: logos and rows), Movies and Series share
one (``POSTER_KEY``: posters); both a profile's own (core/profiles.py).
What a step means where:

- a TV grid's tiles: the channel list's levels (``tv_grid_level``);
- TV rows: their density (``tv_row_density``) - small and compact on one
  line, airy and extra large with the next programme under the bar
  (``two_line``); TV's old Compact / Airy switch became Medium / Large;
- posters and 16:9 cards: the narrowest a card may be before the grid
  takes a column less (``card_min``);
- a list of films or series: its rows and their pictures scaled
  (``list_scale``).
"""

from __future__ import annotations

from typing import Any

SIZES = ("small", "medium", "large", "xlarge")
DEFAULT = "medium"

#: TV's choice (a profile's own).
TV_KEY = "tv_size"
#: Movies' and Series' choice, one for both (a profile's own).
POSTER_KEY = "poster_size"
#: TV's rows before the choice: Compact / Airy (kept, never written again).
OLD_TV_DENSITY = "tv_density"

#: The channel list's grid levels (ui/channel_list.ChannelDelegate.GRID).
_GRID = {"small": "compact", "medium": "medium", "large": "large", "xlarge": "xlarge"}
#: TV rows' densities (ui/media_cards.CHANNEL_DENSITY).
_ROWS = {"small": "small", "medium": "compact", "large": "airy", "xlarge": "xlarge"}
#: The densities that put the next programme under the bar.
TWO_LINE = frozenset({"airy", "xlarge"})
#: The narrowest card before the grid takes a column less, per picture.
#: Far enough apart that each step shows a different number of columns
#: on a pane of a usual width (Small and Medium were alike on a narrow one).
_CARD_MIN = {
    "poster": {"small": 105, "medium": 150, "large": 215, "xlarge": 340},
    "wide": {"small": 150, "medium": 220, "large": 310, "xlarge": 460},
    # A channel's square tile: TV's grid's tile width at each step (#75).
    "square": {"small": 100, "medium": 130, "large": 170, "xlarge": 240},
}
#: A list row's picture and height, times Medium's.
_LIST_SCALE = {"small": 0.8, "medium": 1.0, "large": 1.35, "xlarge": 1.7}


def valid(size: object) -> str:
    """*size* if it is a step, else Medium."""
    return size if isinstance(size, str) and size in SIZES else DEFAULT


def tv_size(settings: Any) -> str:
    """TV's step: the person's choice, else what the old switch said
    (Airy: Large) - never written by reading."""
    try:
        stored = settings.value(TV_KEY, "")
    except Exception:
        stored = ""
    if isinstance(stored, str) and stored in SIZES:
        return stored
    try:
        old = settings.value(OLD_TV_DENSITY, "")
    except Exception:
        old = ""
    return "large" if old == "airy" else DEFAULT


def poster_size(settings: Any) -> str:
    """Movies' and Series' step."""
    try:
        return valid(settings.value(POSTER_KEY, DEFAULT))
    except Exception:
        return DEFAULT


def tv_grid_level(size: str) -> str:
    return _GRID[valid(size)]


def tv_row_density(size: str) -> str:
    return _ROWS[valid(size)]


def two_line(density: str) -> bool:
    """Whether a TV row of *density* puts the next programme under the bar."""
    return density in TWO_LINE


def card_min(size: str, picture: str = "poster") -> int:
    by = _CARD_MIN.get(picture, _CARD_MIN["poster"])
    return by[valid(size)]


def list_scale(size: str) -> float:
    return _LIST_SCALE[valid(size)]


#: TV mode's posters (Movies and Series there): a choice of its own, made on
#: TV mode's Options with the remote - the sofa is further away than the
#: desk. The household's, as TV mode's other choices.
TV_MODE_KEY = "tv_poster_size"
TV_MODE_STEPS = ("smaller", "normal", "larger")
_TV_MODE_SCALE = {"smaller": 0.8, "normal": 1.0, "larger": 1.25}


def tv_mode_size(settings: Any) -> str:
    try:
        value = settings.value(TV_MODE_KEY, "normal")
    except Exception:
        value = "normal"
    return value if isinstance(value, str) and value in TV_MODE_STEPS else "normal"


def tv_mode_next(size: str) -> str:
    """The step after *size*, round to the first."""
    steps = TV_MODE_STEPS
    i = steps.index(size) if size in steps else 1
    return steps[(i + 1) % len(steps)]


def tv_mode_scale(size: str) -> float:
    return _TV_MODE_SCALE.get(size, 1.0)
