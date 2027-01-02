"""The source what plays came from, once another source is in use. A switch
leaves playback going, and a number names one thing in each source: the next
episode, the archive and the live edge of what plays are asked of the client
it was started with (kept here as it starts - never a second login) and never
of the source in use. While what plays is the source in use's, ``of`` answers
None and everything goes the way it always has."""

from __future__ import annotations

from typing import Any, NamedTuple

from ..core import nerd
from ..core.log import log
from ..i18n import tr
from ..services.search_sources import signature


class Origin(NamedTuple):
    pid: str
    playlist: dict | None
    #: None: the source was removed or changed since - nothing to ask.
    client: Any


def _active_id(win: Any) -> str:
    return str(getattr(getattr(win, "playlist_store", None), "active_id", "") or "")


def keep(win: Any, source: str | None = None) -> None:
    """What ``_last_playback`` now says plays was started: its source
    (*source*, else what the source line says of it) and that source's client
    are kept with it. Never raises: it is on the playback path."""
    kept = None
    try:
        pid = str(source or (getattr(win, "_playing_src", None) or ("",))[0] or "")
        pl = win.playlist_store.get(pid) if pid else None
        old = vars(win).get("_playing_from")
        if pl is not None and pid == _active_id(win):
            kept = (win._last_playback, pid, signature(pl), win.client)
        elif pl is not None and old is not None and old[1] == pid:
            kept = (win._last_playback, *old[1:])
        elif pl is not None:
            others = getattr(win, "_sa_sources", None)
            kept = (win._last_playback, pid, signature(pl),
                    others.client_in(pl) if others is not None else None)
    except Exception as e:
        log.debug("what plays: its source not kept: %s", type(e).__name__)
    win._playing_from = kept


def of(win: Any, item: Any) -> Origin | None:
    """The source of *item* when it is what plays (here or on a TV, or is
    starting from there) and another source is in use; else None."""
    if item is None:
        return None
    coming = vars(win).get("_origin_next")
    if coming is not None and coming[0] is item:
        return coming[1]
    kept = vars(win).get("_playing_from")
    if kept is None:
        return None
    lp, pid, sig, client = kept
    if (lp is None or lp is not getattr(win, "_last_playback", None) or lp.get("item") is not item
            or pid == _active_id(win)):
        return None
    pl = win.playlist_store.get(pid)
    return Origin(pid, pl, client if pl is not None and signature(pl) == sig else None)


def client_for(win: Any, item: Any) -> Any:
    """The client to ask about *item*: its own source's while it plays."""
    origin = of(win, item)
    return origin.client if origin is not None else getattr(win, "client", None)


def source_for(win: Any, item: Any) -> str | None:
    """The id of *item*'s source when it is not the one in use."""
    origin = of(win, item)
    return origin.pid if origin is not None else None


def switched_away(win: Any, row: Any = None) -> bool:
    """Whether what plays here came from another source than *row*'s (the one
    in use's, when the row names none): the same number there is another
    title, neither marked as playing nor gone to."""
    src, key = getattr(win, "_playing_src", None), getattr(win, "_playing_key", None)
    if not src or not src[0] or key is None or str(key).startswith("failover:"):
        return False            # a channel found in another source: a key of its own
    own = str((row or {}).get("_xs") or _active_id(win))
    return bool(own) and own != str(src[0])


def no_address(win: Any, item: Any) -> None:
    """Its source cannot be asked any more: said, and nothing opened."""
    win._set_status(tr("sa_no_address", name=str((item or {}).get("name") or (item or {}).get("title") or "")),
                    error=True)


def start(win: Any, origin: Origin, url: str, title: str, icon: Any, key: Any, kind: str, item: Any,
          at_once: bool = False, **kw: Any) -> None:
    """``_start_playback`` of *item* of *origin*'s, the source in use left as
    it is: with its own source's options, its account, its resume points, and
    out of the source in use's History. *at_once*: where it got to, without
    the resume question."""
    casting = getattr(win, "_cast_runs", None)
    on_tv = not kw.get("catchup") and callable(casting) and casting()
    if on_tv:
        store = (getattr(win, "_cast_ctx", None) or {}).get("resume")
    else:
        store = getattr(win, "_playing_resume", None)
        nerd.set_source(origin.playlist)
        win._failover_source = origin.playlist or {"id": origin.pid}
        win._failover_url, win._failover_key = url, key
        win._failover_named, win._failover_row = False, dict(item or {})
    win._origin_next = (item, origin)
    win._replay_resume = store
    try:
        if at_once and store is not None:
            pos = win._ms_resume_at(key, kind, item, store.saved_position(key, kind))
            win._sp_start_once = (key, pos) if pos > 0 else None
        win._start_playback(url, title, icon, key, kind, item=item, **{"record": False, **kw})
    finally:
        win._origin_next = win._replay_resume = None


def play(win: Any, item: Any, url: str, title: str, icon: Any, key: Any, kind: str, **kw: Any) -> None:
    """``_start_playback``, from *item*'s own source while it plays."""
    origin = of(win, item)
    if origin is None:
        win._start_playback(url, title, icon, key, kind, item=item, **kw)
    else:
        start(win, origin, url, title, icon, key, kind, item, **kw)


def advance(win: Any, origin: Origin, step: tuple, ask_resume: bool = True) -> bool:
    """``_advance_episode`` for an episode of *origin*'s: *step* is
    (item, queue, index, series) of the one to play."""
    item, queue, index, series = step
    key = win._item_key(item)
    url = downloaded(win, origin.pid, item, key)
    if not url and origin.client is not None:
        url = origin.client.episode_url(item.get("id"), item.get("container_extension"))
    if not url:
        no_address(win, item)
        return False
    saved = win.series_ctx
    win.series_ctx = series or saved
    win._ep_queue_override, win._ep_index_override = queue, index
    try:
        start(win, origin, url, item.get("name") or item.get("title") or "dopeIPTV",
              item.get("stream_icon") or item.get("cover"), key, "episode", item,
              at_once=not ask_resume)
    finally:
        win.series_ctx = saved
        win._sp_start_once = None
        win._ep_queue_override, win._ep_index_override = None, -1
    return True


def downloaded(win: Any, source: str, item: Any, key: Any) -> str:
    """The file of an episode of *source* when it is downloaded and there."""
    find = getattr(win, "_dl_find", None)
    file = find("episode", item, key, source=source) if callable(find) else None
    return file.path if file is not None and win._dl_on_disk(file) else ""


def cast_client(win: Any, ctx: dict) -> Any:
    """The client to ask about what a TV plays (*ctx*, the cast's own):
    its source's, or None when that is not the one in use and not kept."""
    pid = str(ctx.get("source_id") or "")
    if not pid or pid == _active_id(win):
        return win.client
    kept = vars(win).get("_playing_from")
    pl = win.playlist_store.get(pid)
    if kept is None or kept[1] != pid or pl is None or signature(pl) != kept[2]:
        return None
    return kept[3]
