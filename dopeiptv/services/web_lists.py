"""What the web player (services/web_player.py) lists for a browser, through
the paths the paired devices' answers are made by - so a browser sees what
any device of its kind and profile sees, and nothing else. No Qt.

* ``info``: the server's name, the browser's device and the sections the
  page shows - each only when the device may see it and the server has it:
  Live TV (its lineup), Movies and Series (a served source that lists them,
  services/server_vod.offers), My files (the shared folders,
  services/server_library.py), Recordings (never a kids device's,
  services/server_rec.py). Music is left out: the page is for watching.
* ``channels``, ``now``: the device's lineup a page at a time
  (``ApiServer.channels``) and what is on (server_lineup.guide_now) - a
  kids device's its kids profile's alone.
* ``sources``, ``films``, ``series``, a film's details and a series'
  seasons (server_vod) - where the profile watched as got to in them.
* ``files``, a shared file's details and a shared series' seasons
  (server_library).
* ``recordings`` (server_rec, as a device's ``Seen`` sees them).

Every picture's API address is turned into the web player's own for this
browser (``web_player.picture_path``), which the page signs.
"""
from __future__ import annotations

from typing import Any
from urllib.parse import unquote

from .server_api import ApiError, read_query

#: The answers' keys that hold a picture's API address.
PICTURES = ("logo", "poster", "backdrop", "still")
#: A page asked for at most (server_api.PAGE_MAX).
LIMIT = "200"


def pictures(dev: Any, obj: Any) -> Any:
    """*obj* with every picture's API address made the web player's."""
    from .web_player import picture_path
    if isinstance(obj, list):
        return [pictures(dev, x) for x in obj]
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            out[k] = picture_path(dev.id, v) if k in PICTURES else pictures(dev, v)
        return out
    return obj


def query(raw: str, **more: str) -> dict[str, str]:
    q = read_query(raw or "")
    q.setdefault("limit", LIMIT)
    q.update(more)
    return q


def info(api: Any, dev: Any) -> dict[str, Any]:
    from . import server_library, server_vod
    served = api.home.served()
    sections = []
    if api.lineup_for(dev):
        sections.append("live")
    for kind, name in ((server_vod.FILM, "films"), (server_vod.SERIES, "series")):
        if any(server_vod.offers(pl, kind) for pl in served):
            sections.append(name)
    if server_library.shelf_of(api) is not None:
        sections.append("files")
    if not dev.kids and dev.may("recordings"):
        sections.append("recordings")
    return {"server": {"name": api.name}, "sections": sections,
            "device": {"id": dev.id, "name": dev.name, "kids": dev.kids}}


def sources(api: Any) -> dict[str, Any]:
    from . import server_vod
    out = []
    for pl in api.home.served():
        films, series = server_vod.offers(pl, server_vod.FILM), server_vod.offers(pl, server_vod.SERIES)
        out.append({"id": str(pl.get("id")), "name": str(pl.get("name") or ""),
                    "films": films, "series": series})
    return {"items": out}


def answer(api: Any, dev: Any, route: str, raw: str) -> dict[str, Any] | None:
    """The list *route* asks for, or None for a route that is none of these."""
    from . import server_library, server_lineup, server_rec, server_vod
    if route == "info":
        return info(api, dev)
    if route == "channels":
        return pictures(dev, api.channels(dev, query(raw)))
    if route == "now":
        return server_lineup.guide_now(api, dev, query(raw))
    if route == "sources":
        return sources(api)
    if route in ("films", "series"):
        kind = server_vod.FILM if route == "films" else server_vod.SERIES
        return pictures(dev, server_vod.listing(api, dev, kind, query(raw)))
    if route.startswith(("series/", "films/")):
        bits = [unquote(b) for b in route.split("/")]
        if len(bits) != 3:
            raise ApiError(404, "not_found", "no such title")
        what = server_vod.series if bits[0] == "series" else server_vod.film
        return pictures(dev, what(api, dev, bits[1], bits[2]))
    if route.startswith("files/item/"):
        return pictures(dev, server_library.details(api, dev, unquote(route[len("files/item/"):])))
    if route == "files":
        q = query(raw)
        if q.get("kind") not in server_library.KINDS:
            raise ApiError(422, "invalid", "kind is films, series or videos", field="kind")
        return pictures(dev, server_library.listing(api, dev, q.pop("kind"), q))
    if route.startswith("files/series/"):
        return pictures(dev, server_library.series_answer(api, dev,
                                                          unquote(route[len("files/series/"):])))
    if route == "recordings":
        if dev.kids:
            raise ApiError(403, "kids", "not for a kids device")
        if not dev.may("recordings"):
            raise ApiError(403, "scope", "this browser may not see the recordings")
        seen = server_rec.Seen(api, dev)
        items = [r.view() for r in server_rec.listing(api) if seen.recording(r)]
        items.sort(key=lambda v: -int(v.get("start") or 0))
        return {"items": items, "total": len(items)}
    return None
