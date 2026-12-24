"""What a source loads: its Live TV, Movies and Series, each on or off
(Settings > Sources > the source > Connection, "Load"). No Qt.

Kept in the source's options under KEY as the kinds turned off, so a source
from before - or one nobody touched - loads everything, and a list that
would turn every kind off is read as none (one is always loaded). Offered
for a provider's whole lists alone (OFFERED: Xtream, a Stalker portal):
the large catalogues the choice is for.

A kind that is off is never asked of the provider. make_client's clients
answer it with nothing (providers/client.py ``_load_spar``), whoever asks -
the lists, the guide, search, Every source, failover, TV mode, the phone
remote, server mode - and without Live TV no guide is downloaded
(providers/epg.py). What the stores kept of it - History, Continue
watching, favourites - is left out while it is off (``row_shown``,
core/mitt's ``loaded``) and back as it is turned on again: nothing is
deleted.

The rows of a hidden category are kept nowhere either (``hidden``): the
lists are asked for as before - one request per kind, never one per
category - and the rows of every category hidden, and not locked, are left
out of memory as they arrive (providers/client.py ListCache, M3UClient).
The disk keeps the provider's reply as it came, so a category shown again
is read from it, or with the next refresh; a locked category's rows stay,
since the lock checks what the stores kept against them and opening it
shows them at once.

The rows a provider lists under no category are a category of their own,
NO_CATEGORY (#62): make_client's clients answer it from the whole list -
never asking the provider for an id it does not have - and list it with
the source's categories once a whole list held such rows or the person's
category settings name it (``listed``). Hidden or locked, its rows go
where any category's go: every filter reads a row of no category's id as
NO_CATEGORY's (``with_none``).
"""
from __future__ import annotations

import threading
from collections.abc import Iterable, Mapping
from typing import Any

#: The option: the kinds turned off, in KINDS' order.
KEY = "load_off"
LIVE, VOD, SERIES = "live", "vod", "series"
#: Every kind, in the order the choice shows them.
KINDS = (LIVE, VOD, SERIES)
#: The kinds of source the choice is offered for.
OFFERED = frozenset(("xtream", "stalker"))


def off(options: Any) -> frozenset[str]:
    """The kinds *options* turn off - none of a list that is not one, of a
    word that is no kind, or of every kind at once (one is always loaded)."""
    raw = options.get(KEY) if isinstance(options, Mapping) else None
    if not isinstance(raw, (list, tuple)):
        return frozenset()
    got = frozenset(k for k in raw if isinstance(k, str) and k in KINDS)
    return frozenset() if len(got) == len(KINDS) else got


def of_playlist(playlist: Any) -> frozenset[str]:
    """The kinds *playlist* turns off - none for a kind of source the
    choice is not offered for."""
    if not isinstance(playlist, Mapping):
        return frozenset()
    if str(playlist.get("kind") or "xtream") not in OFFERED:
        return frozenset()
    return off(playlist.get("options") or {})


def with_off(options: Mapping[str, Any] | None, kinds: Iterable[str]) -> dict[str, Any]:
    """*options* with *kinds* the ones turned off - the key left out when
    none is (or every one would be)."""
    out = dict(options or {})
    chosen = [k for k in KINDS if k in set(kinds)]
    if chosen and len(chosen) < len(KINDS):
        out[KEY] = chosen
    else:
        out.pop(KEY, None)
    return out


def row_shown(row: Any, unloaded: frozenset[str]) -> bool:
    """Whether a kept row (History's, Continue watching's) is shown while
    *unloaded* are turned off: not one of their catalogues'. A row of no
    catalogue - a file, a station, a recording - always."""
    if not unloaded:
        return True
    from .stores import kept_place
    place = kept_place(row)
    return place is None or place[0] not in unloaded


# -- the rows of hidden categories ---------------------------------------------------

#: Where a source's category settings are kept (core/stores.CategoryOverrides).
OVERRIDES_PREFIX = "category_overrides_"
#: Per source, per kind: its categories hidden and not locked, as the
#: window's category settings last read or saved them (on its thread); read
#: by the clients on any thread. A source not in it keeps every row.
_HIDDEN: dict[str, dict[str, frozenset[str]]] = {}
_HIDDEN_LOCK = threading.Lock()
#: The same for its locked categories, hidden or not (``locked``).
_LOCKED: dict[str, dict[str, frozenset[str]]] = {}
#: Per source, the kinds whose category settings name NO_CATEGORY (hidden,
#: locked, renamed, or seen: its rows were there when the window last
#: looked); and the kinds whose whole list held rows of no category as last
#: read this session (``saw``) - read by ``listed``.
_NAMED: dict[str, frozenset[str]] = {}
_SAW: dict[str, dict[str, bool]] = {}


def note_overrides(key: str, data: Any) -> None:
    """Category settings *key* (``category_overrides_<source>``) read or
    saved as *data*: its categories hidden and not locked, per kind, kept for
    ``hidden`` - and whether they name NO_CATEGORY, for ``listed``. Any
    other key - the one of no source - is passed over."""
    if not isinstance(key, str) or not key.startswith(OVERRIDES_PREFIX):
        return
    pid = key[len(OVERRIDES_PREFIX):]
    if not pid:
        return
    out: dict[str, frozenset[str]] = {}
    shut: dict[str, frozenset[str]] = {}
    named: set[str] = set()
    for mode in KINDS:
        given = data.get(mode) if isinstance(data, Mapping) else None
        entries = given if isinstance(given, Mapping) else {}
        out[mode] = frozenset(with_none(
            str(cid) for cid, entry in entries.items()
            if isinstance(entry, Mapping) and entry.get("hidden") and not entry.get("locked")))
        shut[mode] = frozenset(str(cid) for cid, entry in entries.items()
                               if isinstance(entry, Mapping) and entry.get("locked"))
        if isinstance(entries.get(NO_CATEGORY), Mapping):
            named.add(mode)
    with _HIDDEN_LOCK:
        _HIDDEN[pid] = out
        _LOCKED[pid] = shut
        _NAMED[pid] = frozenset(named)


def hidden(pid: str, mode: str) -> frozenset[str] | None:
    """The categories of *mode* whose rows source *pid* keeps nowhere -
    hidden and not locked - or None while its settings were never read:
    every row is kept then."""
    with _HIDDEN_LOCK:
        got = _HIDDEN.get(str(pid))
    return None if got is None else got.get(mode, frozenset())


def locked(pid: str, mode: str) -> frozenset[str]:
    """The categories of *mode* source *pid* has locked, hidden or not."""
    with _HIDDEN_LOCK:
        return (_LOCKED.get(str(pid)) or {}).get(mode, frozenset())


def forget() -> None:
    """Every source's hidden categories forgotten (the tests)."""
    with _HIDDEN_LOCK:
        _HIDDEN.clear()
        _LOCKED.clear()
        _NAMED.clear()
        _SAW.clear()


def without_hidden(data: Any, drop: frozenset[str]) -> Any:
    """A list's rows (a list, or an object of rows keyed by id as some
    panels answer) without those of the categories *drop* names - *data* as
    it is when it holds no rows or *drop* nothing."""
    if not drop:
        return data
    if isinstance(data, list):
        rows: Iterable[Any] = data
    elif isinstance(data, Mapping) and "user_info" not in data \
            and all(isinstance(v, Mapping) for v in data.values()):
        rows = data.values()
    else:
        return data
    return [r for r in rows
            if not (isinstance(r, Mapping) and str(r.get("category_id")) in drop)]


# -- the rows of no category (#62) ---------------------------------------------------

#: The category of the rows a source lists under none: no provider's own id
#: (a number, or a word a portal or a server gives - never one that begins
#: with "~"), so its settings sit with every category's and no request ever
#: names it.
NO_CATEGORY = "~none"
#: What a row of no category's id is as text where a filter reads it so -
#: None and an empty id alike.
NONE_IDS = frozenset(("None", ""))


#: The kinds of source whose lists can hold rows of no category - a
#: provider's own API: Manage categories offers Uncategorized for them
#: always, so Hide all others covers those rows before a whole list was
#: ever read. A playlist names a group for every channel (M3UClient's own
#: "Uncategorized"), a box or a media server one of its own.
NONE_KINDS = frozenset(("xtream", "stalker"))


def offers_none(playlist: Any) -> bool:
    """Whether Manage categories always offers Uncategorized for
    *playlist* (NONE_KINDS)."""
    if not isinstance(playlist, Mapping):
        return False
    return str(playlist.get("kind") or "xtream") in NONE_KINDS


def no_category(row: Any) -> bool:
    """Whether *row* is listed under no category."""
    return isinstance(row, Mapping) and row.get("category_id") in (None, "")


def category_of(row: Any) -> str:
    """*row*'s category as the lists name it: NO_CATEGORY for none."""
    cid = row.get("category_id") if isinstance(row, Mapping) else None
    return NO_CATEGORY if cid in (None, "") else str(cid)


def in_category(row: Any, cid: Any) -> bool:
    """Whether *row* is one of category *cid*'s rows - of no category's
    when *cid* is NO_CATEGORY."""
    return category_of(row) == str(cid)


def with_none(ids: Iterable[str]) -> set[str]:
    """Category ids *ids* - with what a row of no category's id is as text
    (NONE_IDS) when NO_CATEGORY is one of them, so that
    ``str(row["category_id"]) in ids`` holds for its rows as for any."""
    out = set(ids)
    if NO_CATEGORY in out:
        out |= NONE_IDS
    return out


def saw(pid: str, mode: str, found: bool) -> None:
    """Source *pid*'s whole list of *mode* read: whether it held rows of no
    category (a client on any thread)."""
    if not pid or mode not in KINDS:
        return
    with _HIDDEN_LOCK:
        _SAW.setdefault(str(pid), {})[mode] = bool(found)


def listed(pid: str, mode: str) -> bool:
    """Whether source *pid*'s categories of *mode* list NO_CATEGORY: its
    whole list held rows of no category when last read this session, or its
    category settings name it - hidden, locked, renamed, or seen there by
    the window before (so it is listed from the start, and a hidden one is
    never out of reach)."""
    with _HIDDEN_LOCK:
        if mode in _NAMED.get(str(pid), frozenset()):
            return True
        return bool(_SAW.get(str(pid), {}).get(mode))
