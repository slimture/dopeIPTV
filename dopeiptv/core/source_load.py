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
"""
from __future__ import annotations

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
