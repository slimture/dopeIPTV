"""What the web player's Live TV says of the server's own use (#118):
``GET /web/api/live`` (services/web_play.answer), asked by the page every
few seconds while its channels or its player show. No Qt.

* ``playing``: the live channel the server's own window plays, as this
  browser's device may see it (services/server_host.view: its lineup's name,
  number and logo, now and next; nothing of a private playback or of a
  channel the device may not see) - the page's "The server is playing"
  strip, its Watch along, and what a browser following the server follows.
  ``title``: a film or an episode the window plays, named alone - a browser
  cannot follow the window's own buffer.
* ``sources``: per served source whether a channel that is not streaming
  yet may be opened now - ``free``, the connections left of what the
  account and the server's tuners allow (the channels nobody watches give
  way, as they do to a session, core/restream; and this browser's own
  channel, which its next play ends first, ``_own_frees``) - and whether the window
  holds the account (``window``: a browser may watch the window's own
  shared channel alone then, services/server_sessions._check_host).
* ``streaming``: the channels the server streams now, of this device's own
  lineup - joined without another connection. Never a kids device's (its
  device hears nobody's viewing), never a private one's.

The page dims a channel it cannot open now and says why when it is
picked, instead of trying it: one connection to the provider is what most
accounts allow. What it is told is a guide, not the door - a session asked
for is judged again as any device's.
"""
from __future__ import annotations

from typing import Any


def live(api: Any, dev: Any) -> dict[str, Any]:
    """The answer for device *dev* (a browser's); a window that does not
    answer in time leaves ``known`` False and judges nothing by it."""
    from ..core import connections, server_devices as sd
    from . import server_host
    from .server_api import device_channel
    from .server_sessions import Asked, sessions_of
    from .web_lists import pictures
    out: dict[str, Any] = {"known": True, "window": False, "playing": None, "title": "",
                           "sources": {}, "streaming": []}
    state: dict[str, Any] | None = None
    try:
        state, version = server_host.watch_of(api).now()
        told = server_host.view(api, dev, state, version)
        out["window"] = bool(told.get("window"))
        if told.get("playing"):
            out["playing"] = pictures(dev, told["playing"])
        media = told.get("media")
        if isinstance(media, dict):
            out["title"] = " · ".join(str(media[key]) for key in ("name", "episode")
                                      if media.get(key))[:200]
    except TimeoutError:
        out["known"] = False
        state = None
    home = api.home
    st, per = api._in_use()
    idle = api._idle(st)
    total_free = max(0, int(home.total()) - max(0, int(st.get("in_use") or 0)
                                                - sum(idle.values())))
    sessions = sessions_of(api)
    held_by_window = state["playing"] if state is not None else None
    if dev.may(sd.CONTROL) and not dev.local:
        held_by_window = None           # a device that may change the window's channel
    frees = _own_frees(sessions, dev, st)
    total_free += sum(frees.values())
    accounts = connections.accounts(home.served())
    taken: dict[str, int] = {}
    for pid, account in accounts.items():
        used = max(0, per.get(pid, 0) - idle.get(pid, 0) - frees.get(pid, 0))
        taken[account] = taken.get(account, 0) + used
    for pid, account in accounts.items():
        used = taken[account]
        free = min(max(0, int(home.limit(pid)) - used), total_free)
        window = bool(held_by_window) and sessions._competes(Asked(pid, "", False),
                                                             held_by_window)
        out["sources"][pid] = {"free": free, "window": window}
    if not dev.kids:
        seen: set[tuple[str, str]] = set()
        for ch in api.live_channels(dev, st):
            source, stream = str(ch.get("source") or ""), str(ch.get("stream") or "")
            if ch.get("private") or not source or not stream or (source, stream) in seen:
                continue
            try:
                mine = device_channel(home, api.store, dev, source, stream) is not None
            except Exception:  # noqa: BLE001 - not this device's: left out
                mine = False
            if mine:
                seen.add((source, stream))
                out["streaming"].append({"source": source, "stream": stream})
    return out


def _own_frees(sessions: Any, dev: Any, st: dict[str, Any]) -> dict[str, int]:
    """Per source, the connections this device's own channels would give
    back as it opens another - a browser's play before ends first
    (services/web_play.begin): a channel only it watches, not one the
    window shares. Zapping on an account of one connection is no full
    account."""
    mine: dict[tuple[str, str], int] = {}
    for s in sessions.of_device(dev.id):
        if not s.ended and not s.direct and s.file is None and s.viewer is not None:
            key = (str(s.source), str(s.stream))
            mine[key] = mine.get(key, 0) + 1
    out: dict[str, int] = {}
    for ch in st.get("channels") or []:
        key = (str(ch.get("source") or ""), str(ch.get("stream") or ""))
        n = mine.get(key, 0)
        if (n and key[1] and not ch.get("shared") and not ch.get("idle")
                and len(ch.get("viewers") or []) <= n):
            out[key[0]] = out.get(key[0], 0) + 1
    return out
