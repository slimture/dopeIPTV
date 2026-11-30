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


def note_overrides(key: str, data: Any) -> None:
    """Category settings *key* (``category_overrides_<source>``) read or
    saved as *data*: its categories hidden and not locked, per kind, kept for
    ``hidden``. Any other key - the one of no source - is passed over."""
    if not isinstance(key, str) or not key.startswith(OVERRIDES_PREFIX):
        return
    pid = key[len(OVERRIDES_PREFIX):]
    if not pid:
        return
    out: dict[str, frozenset[str]] = {}
    for mode in KINDS:
        given = data.get(mode) if isinstance(data, Mapping) else None
        out[mode] = frozenset(
            str(cid) for cid, entry in (given.items() if isinstance(given, Mapping) else ())
            if isinstance(entry, Mapping) and entry.get("hidden") and not entry.get("locked"))
    with _HIDDEN_LOCK:
        _HIDDEN[pid] = out


def hidden(pid: str, mode: str) -> frozenset[str] | None:
    """The categories of *mode* whose rows source *pid* keeps nowhere -
    hidden and not locked - or None while its settings were never read:
    every row is kept then."""
    with _HIDDEN_LOCK:
        got = _HIDDEN.get(str(pid))
    return None if got is None else got.get(mode, frozenset())


def forget() -> None:
    """Every source's hidden categories forgotten (the tests)."""
    with _HIDDEN_LOCK:
        _HIDDEN.clear()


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
