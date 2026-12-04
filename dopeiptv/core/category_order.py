"""The order of a source's own categories, no Qt (#72).

"Sort lists by" orders what a list shows - channels, films, series; the
category column kept the provider's order. Settings > Appearance > Lists'
"Sort categories by" (``KEY``) - also in the column's right-click menu -
orders the provider's categories: its own order (``DEFAULT``), A to Z or Z
to A by the name each is shown with (a renamed one by its new name). The
app's own rows above them never move, and Uncategorized
(source_load.NO_CATEGORY) stays last. TV, Movies and Series, TV mode's
Channels and the phone remote's lists all read it here (``ordered``).
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any

from .source_load import NO_CATEGORY

#: The setting: the household's, synced (core/sync.py) as "Sort lists by" is.
KEY = "category_order"
DEFAULT, AZ, ZA = "default", "alpha_asc", "alpha_desc"
ORDERS = (DEFAULT, AZ, ZA)


def order_of(raw: Any) -> str:
    """The order kept, read as from outside: one of ``ORDERS``."""
    text = str(raw or "")
    return text if text in ORDERS else DEFAULT


def _key(name: str) -> str:
    return " ".join(str(name or "").casefold().split())


def ordered(cats: Iterable[Mapping], order: str,
            name: Callable[[Mapping], str] | None = None) -> list:
    """*cats* (the provider's categories) in *order*: as they came for
    ``DEFAULT``; else by *name* (each one's shown name - its own
    ``category_name`` when none is given), the same names in the
    provider's order among themselves; Uncategorized last either way."""
    rows = [c for c in cats if isinstance(c, Mapping)]
    none = [c for c in rows if str(c.get("category_id")) == NO_CATEGORY]
    rest = [c for c in rows if str(c.get("category_id")) != NO_CATEGORY]
    if order in (AZ, ZA):
        def shown(c: Mapping) -> str:
            return name(c) if name is not None else str(c.get("category_name") or "")
        keys = [_key(shown(c)) for c in rest]
        # sorted() keeps equal names in the provider's order, reversed too.
        rest = [rest[i] for i in sorted(range(len(rest)), key=keys.__getitem__,
                                        reverse=order == ZA)]
    return rest + none
