"""Private viewing and clearing what was watched, as a browser does.

Private viewing lasts until the app closes (as a private browser window
does): while it is on, nothing of what is played is kept - no Recently
viewed, no Continue-watching position, no watched mark, no Trakt scrobble,
no rewind buffer kept past the session. The stores check it themselves
(HistoryStore.add, ResumeStore.record), so no place that plays something
can forget to.

Clearing takes a time range - the last hour, 3 hours, 24 hours, 5 days or
all of it - and what to clear: channels, movies and episodes, and where
playback stopped. The time counted for the viewing statistics
(core/viewing_stats.py) goes with the channels and the titles cleared.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from .log import log, redact_url, web_site

# (id, seconds back; 0 = everything), in the order a menu shows them.
RANGES: tuple[tuple[str, int], ...] = (
    ("1h", 3600), ("3h", 3 * 3600), ("24h", 24 * 3600), ("5d", 5 * 24 * 3600), ("all", 0))
CHANNEL_KINDS = frozenset({"live", "catchup"})
TITLE_KINDS = frozenset({"movie", "episode", "series", "vod", "recording", "local"})

_private = False
# Woken as private viewing is turned on or off: the cast and AirPlay
# bridges' watchers (wait_change) stop a converter writing to the disk the
# moment it begins, not at their next look a second later.
_changed = threading.Condition()


def set_private(on: bool) -> None:
    global _private
    if on != _private:
        log.info("private viewing %s", "on" if on else "off")
    _private = bool(on)
    with _changed:
        _changed.notify_all()


def wait_change(timeout: float) -> None:
    """Wait *timeout* seconds, or less: until private viewing is turned on
    or off."""
    with _changed:
        _changed.wait(timeout)


def private() -> bool:
    return _private


# The playback (kind, key) that was private at some point, and the names it
# goes by (folded) - what nothing is asked about elsewhere while it lasts. The same playback
# going on after private viewing ends - a reconnect, a backup address, a seek
# in the archive - stays private to the end of its run, for every reporter
# (Discord, the media servers, Watch together, the statistics, the events).
_private_playback: tuple[str, str] | None = None
_private_retry: tuple[str, str] | None = None
_private_titles: frozenset[str] = frozenset()
# A playback kept nowhere though private viewing is off: the demo's
# (providers/demo.py, while keep_nothing is on). Every reporter that
# asks playback_private or private_key keeps and sends nothing of it, as of
# a private one; nothing else changes for it - playing_private() does not
# count it, so no buffer is held in memory and no cast is refused for it.
_passing_playback: tuple[str, str] | None = None
# While the demo is the source (keep_nothing): every playback started is a
# passing one but of the kinds spared - one's own files, radio, web streams.
_passing_on = False
_passing_spared: frozenset[str] = frozenset()


def keep_nothing(on: bool, spared: Any = ()) -> None:
    """The demo is the source (*on*, ui/mw_onboarding.py): every playback
    started from now on is kept nowhere, as playback_private says, but of
    the kinds *spared*; off, what starts next is kept as ever."""
    global _passing_on, _passing_spared, _passing_playback
    _passing_on = bool(on)
    _passing_spared = frozenset(str(k) for k in spared) if on else frozenset()
    if not on:
        _passing_playback = None


def keeping_nothing() -> bool:
    """Whether keep_nothing is on."""
    return _passing_on


def _key(key: Any) -> str:
    """A title's key as one kind of value: a provider gives the same id as a
    number in one list and as text in another."""
    return "" if key is None else str(key)


def playback_retry(kind: str, key: Any, retry_key: Any) -> None:
    """A reconnect can give the same stream a source-qualified key. Protect
    both keys while the home server and the playback guards decide whether
    it may start. The original playback can still be running meanwhile."""
    global _private_retry
    _private_retry = ((kind, _key(retry_key)) if _private_playback == (kind, _key(key))
                      else None)


def playback_goes_on(kind: str, key: Any) -> None:
    """A playback that was private comes back to the player - a song that
    played on beside a video -: private there too, as it starts again."""
    global _private_retry
    _private_retry = (str(kind or ""), _key(key))


def playback_started(kind: str, key: Any) -> None:
    """The window's player took a stream (or private viewing was turned on
    while one plays): marked private while private viewing is on; anything
    else chosen after it ended is not. While keep_nothing is on, kept
    nowhere whatever private viewing says (the demo's), but of a kind
    spared."""
    global _private_playback, _private_retry, _private_titles, _passing_playback, _held_pictures
    ident = (str(kind or ""), _key(key))
    if ident == _private_retry:
        _private_playback = ident
    _private_retry = None
    if _private_playback != ident:
        _private_titles = frozenset()
        _held_pictures = frozenset()
    if private():
        _private_playback = ident
    elif _private_playback != ident:
        _private_playback = None
    _passing_playback = ident if _passing_on and ident[0] not in _passing_spared else None


def playback_stopped() -> None:
    """Stop: what is played next is a new playback."""
    global _private_playback, _private_retry, _private_titles, _passing_playback, _held_pictures
    _private_retry = None
    _passing_playback = None
    if not private():
        _private_playback = None
        _private_titles = frozenset()
        _held_pictures = frozenset()


def playback_private(kind: str, key: Any) -> bool:
    """Whether the playback (*kind*, *key*) is to be kept to this computer -
    or, the demo's, kept nowhere: also before playback_started has marked
    it (History is written as a playback starts), whatever of a kind not
    spared starts while keep_nothing is on."""
    ident = (str(kind or ""), _key(key))
    return (private() or _private_playback == ident or _private_retry == ident
            or _passing_playback == ident or (_passing_on and ident[0] not in _passing_spared))


def private_key(key: Any) -> bool:
    """Whether a store keeping something of the title *key* - a resume
    point - is to keep nothing: private viewing on, or that title the
    private playback still going on (whatever kind the store calls it)."""
    return private() or any(p is not None and p[1] == _key(key)
                            for p in (_private_playback, _private_retry, _passing_playback))


def playing_private() -> bool:
    """Whether what the window's player (or a cast) plays is private: private
    viewing on, or a playback that began in it still going on. For those
    that know no kind and key - the player itself, the log."""
    return _private or _private_playback is not None


def _fold(title: Any) -> str:
    return str(title or "").strip().lower()


def playback_titles(*names: Any) -> None:
    """The names the playback just started goes by - its title, its series,
    a file's cleaned name. Kept only for a private one, and only to answer
    title_private()."""
    global _private_titles, _held_pictures
    _private_titles = (frozenset(f for f in map(_fold, names) if f)
                       if _private_playback is not None or _passing_playback is not None
                       else frozenset())
    if not _private_titles:
        _held_pictures = frozenset()


def more_titles(key: Any, *names: Any) -> None:
    """More names the playback of the title *key* goes by, learnt while it
    plays - its NFO read after it began (ui/mw_local_nfo.py): taken in with
    those it has, only while that playback is a private one."""
    global _private_titles
    if not _private_titles and _private_playback is None and _passing_playback is None:
        return
    if not any(p is not None and p[1] == _key(key) for p in (_private_playback, _passing_playback)):
        return
    _private_titles = _private_titles | frozenset(f for f in map(_fold, names) if f)


def title_private(title: Any) -> bool:
    """Whether *title* is what plays privately now: nothing is to be asked
    about it elsewhere (TMDB), though the lists around it still fetch
    their posters."""
    return bool(_private_titles) and _fold(title) in _private_titles


#: How many pictures of what plays privately are held back at most - a
#: title's poster, backdrop and cast, a series' episode stills; past it the
#: newest title's alone.
PICTURES_HELD_MAX = 1024
# The pictures TMDB named for what plays privately (hold_pictures): shown
# from a copy kept here alone while it plays. Gone with its titles.
_held_pictures: frozenset[str] = frozenset()


def hold_pictures(*urls: Any) -> None:
    """Pictures TMDB named for what plays privately now - its poster, its
    backdrop, its cast's photos, its episodes' stills: while it plays they
    are shown only from a copy kept here, never fetched (core/workers'
    LogoLoader, picture_held) - fetching one would say which title is on.
    Nothing while nothing plays privately; gone with the playback."""
    global _held_pictures
    if not _private_titles:
        return
    new = frozenset(u for u in urls
                    if isinstance(u, str) and u.lower().startswith(("http://", "https://")))
    if not new or new <= _held_pictures:
        return
    held = _held_pictures | new
    if len(held) > PICTURES_HELD_MAX:
        held = frozenset(sorted(new)[:PICTURES_HELD_MAX])
    _held_pictures = held


def picture_held(url: Any) -> bool:
    """Whether the picture *url* is one of what plays privately's
    (hold_pictures): its copy here may be shown, nothing fetched."""
    return bool(_held_pictures) and url in _held_pictures


def withheld() -> bool:
    """Whether a log line says nothing of what plays (for_log, url_for_log):
    a private playback's or the demo's (keep_nothing)."""
    return playing_private() or _passing_playback is not None


def for_log(text: Any) -> Any:
    """What a log line may say of what is played: its title or name, or
    "<private>" while private viewing is on or a playback that began
    private still goes on after it - the log is kept on disk and goes with
    a report. The demo's playbacks are named so too (keep_nothing)."""
    return "<private>" if withheld() else text


def url_for_log(url: Any) -> str:
    """A stream's address as a log line may carry it: its account taken out
    (core/log.redact_url); a web page's - one played as kind "web", or an
    address yt-dlp resolved one to - its scheme and host alone, since a
    googlevideo address carries tokens and the person's own IP address
    (core/log.web_site); and, for what plays privately, nothing at all: not
    the server's name either, which says whose service it is."""
    if not withheld():
        site = web_site(url)
        return site if site is not None else redact_url(url)
    return "<private>"


def cutoff(seconds: int, now: float | None = None) -> float | None:
    """The moment from which to clear (a Unix time), or None for all."""
    if seconds <= 0:
        return None
    return (time.time() if now is None else now) - seconds


def _when(entry: dict) -> float | None:
    stamp = entry.get("_watched_at")
    if not isinstance(stamp, str) or not stamp:
        return None
    try:
        return datetime.fromisoformat(stamp).timestamp()
    except ValueError:
        return None


def clear_history(history: Any, since: float | None,
                  kinds: frozenset[str] | set[str] | None = None) -> int:
    """Take out of Recently viewed what was played since *since* (all of it
    for None), of *kinds* only when given. Returns how many went. An entry
    with no time it was played goes only when everything is cleared."""
    keep, gone = [], 0
    history._current()
    for e in history.items():
        kind_hit = kinds is None or e.get("_kind") in kinds
        at = _when(e)
        time_hit = since is None or (at is not None and at >= since)
        if kind_hit and time_hit:
            gone += 1
        else:
            keep.append(e)
    if gone:
        history.entries = keep
        history._save()
    return gone


def resume_keys(settings: Any) -> list[str]:
    """Every source's stored positions (one key per source)."""
    try:
        keys = settings.allKeys()
    except Exception:
        return []
    return [k for k in keys if str(k).startswith("resume_positions")]


# When a file's point went - finished, started over, taken off the list,
# cleared -, so an older place a device kept offline does not come back
# (services/server_library.report_left). Under a hash: a file taken off the
# list is not named here. The newest alone.
ENDED = "ended:"
ENDED_MAX = 300


def ended_key(rkey: str) -> str:
    """The mark for the point *rkey* ("local:" and the file's path)."""
    group, _sep, path = rkey.partition(":")
    path = os.path.normcase(os.path.normpath(path))
    return ENDED + hashlib.sha256(f"{group}:{path}".encode("utf-8", "replace")).hexdigest()[:24]


def _stamp(entry: Any) -> float:
    try:
        return float((entry or {}).get("ts") or 0)
    except (AttributeError, TypeError, ValueError):
        return 0.0


def mark_ended(data: dict, rkeys: Iterable[str], at: int) -> None:
    """The files' points *rkeys* gone from *data* since *at*."""
    for rkey in rkeys:
        mark = ended_key(rkey)
        data[mark] = {"ts": max(at, int(_stamp(data.get(mark))))}
    ended = sorted((k for k in data if str(k).startswith(ENDED)),
                   key=lambda k: _stamp(data[k]), reverse=True)
    for k in ended[ENDED_MAX:]:
        del data[k]


def clear_resume(settings: Any, since: float | None) -> int:
    """Forget where playback stopped, for every source, since *since* (all
    for None). Returns how many positions went. That a file's went is kept
    (mark_ended): a device that was away would bring its place back."""
    gone = 0
    sync = getattr(settings, "sync", None)
    if callable(sync):
        sync()                      # a server of its own process writes here too
    for key in resume_keys(settings):
        try:
            data = json.loads(settings.value(key, "") or "{}")
        except (TypeError, ValueError):
            data = {}
        if not isinstance(data, dict):
            continue
        keep = {k: v for k, v in data.items()
                if isinstance(v, dict) and (str(k).startswith(ENDED) or (
                    since is not None and _stamp(v) < since))}
        gone += len(data) - len(keep)
        if len(keep) != len(data):
            mark_ended(keep, [k for k in data if k not in keep and str(k).startswith("local:")],
                       int(time.time()))
            settings.setValue(key, json.dumps(keep))
    return gone


def history_keys(settings: Any) -> list[str]:
    """Every source's Recently viewed (one key per source, "history" for
    the first ever)."""
    try:
        keys = settings.allKeys()
    except Exception:
        return []
    return [k for k in keys if k == "history" or str(k).startswith("history_")]


def clear_recent(settings: Any, resume_settings: Any, history: Any, seconds: int,
                 channels: bool = True, titles: bool = True,
                 positions: bool = True, viewing: Any = None,
                 health: Any = None, podcasts: Any = None) -> dict[str, int]:
    """Clear what was watched in the last *seconds* (0: all), for every
    source - *history* is the active one's store, which the window shows.
    The viewing statistics' time goes with them: *viewing* is the log the
    window counts into (one is read from *settings* without it) - and so do
    the channels' stream health (*health*) and how far the podcasts got
    (*podcasts*), both the same way. Returns the counts per part, for the
    note that says what went."""
    from .stores import HistoryStore
    from . import viewing_stats
    since = cutoff(seconds)
    out = {"channels": 0, "titles": 0, "positions": 0}
    stores = [history]
    for key in history_keys(settings):
        if key != getattr(history, "key", None):
            stores.append(HistoryStore(settings, key))
    for store in stores:
        if channels:
            out["channels"] += clear_history(store, since, CHANNEL_KINDS)
        if titles:
            out["titles"] += clear_history(store, since, TITLE_KINDS)
        if channels and titles:
            # Whatever kind is left over (none known today) goes with both.
            out["titles"] += clear_history(store, since, None)
    if positions:
        from .podcasts import PodcastStore
        out["positions"] = clear_resume(resume_settings, since) + (
            podcasts if podcasts is not None else PodcastStore(settings)).forget_places(since)
    # The first profile's history as the first start with profiles left it
    # under the old names (core/profiles.left_behind): cleared the same, not
    # counted - it is not what the window shows.
    from . import profiles
    old = profiles.left_behind(settings)
    if old is not None:
        for key in history_keys(old):
            store = HistoryStore(old, key)
            if channels:
                clear_history(store, since, CHANNEL_KINDS)
            if titles:
                clear_history(store, since, TITLE_KINDS)
            if channels and titles:
                clear_history(store, since, None)
    old = profiles.left_behind(resume_settings)
    if positions and old is not None:
        clear_resume(old, since)
    kinds: set[str] = set()
    if channels:
        kinds.add(viewing_stats.CHANNEL)
    if titles:
        kinds.update((viewing_stats.FILM, viewing_stats.SERIES, viewing_stats.OTHER))
    if kinds:
        vlog = viewing if viewing is not None else viewing_stats.ViewingLog(settings)
        if vlog.clear(since, kinds):
            vlog.save()
    if channels:
        # When each channel was last played, its failures and its name.
        from .health import StreamHealth
        (health if health is not None else StreamHealth(settings)).forget_since(since)
        # The channels' last observed stream details say which were watched.
        # They carry no time, so any clear of channels takes all of them: a
        # cache that fills again as channels play.
        from . import stream_info
        if settings.value(stream_info.KEY) is not None:
            settings.setValue(stream_info.KEY, "{}")
    log.info("cleared recent history (%s): %s", seconds or "all", out)
    return out
