"""Xtream Codes API client and EPG helper functions."""

from __future__ import annotations

import base64
import dataclasses
import os
import re
import sys
import threading
import time
import weakref
from datetime import datetime, timezone
from collections.abc import Callable
from typing import Any
from urllib.parse import quote, urlencode

from ..core._lazy_requests import requests

from ..core import (dest_guard, m3u_ids, mirrors, playlist_extras, source_load, stream_address,
                   stream_extras, tagless)
from ..core.log import log, register_secrets
from ..i18n import LocalizedError, tr


class PlaylistTooLarge(LocalizedError, ValueError):
    """A playlist past what is read of one (core/_lazy_requests.LIST_MAX):
    said in the user's language, a ValueError as it always was."""


class NoList(LocalizedError):
    """A list action answered with something that is no list - a refused
    login's {"user_info": {"auth": 0}}, an error object. Treated as a failed
    request: nothing is stored, the last good copy is served if there is
    one, else the load fails with the reason."""


def wrong_login(e: BaseException | None) -> bool:
    """Whether a source's login *e* was the account's login refused - by
    its key (every client raises LocalizedError("err_wrong_login")), else a
    server's own words in a RuntimeError, "username" or "user name". What
    the start (app.py) and the login as offline mode ends (ui/mw_offline.py)
    tell apart from a network that failed."""
    if not isinstance(e, RuntimeError):
        return False
    if getattr(e, "key", "") == "err_wrong_login":
        return True
    words = str(e).lower()
    return "user name or password" in words or "username or password" in words


def list_rows(data: Any) -> list | None:
    """A list action's answer as rows: a list as it is, with anything in it
    that is no object left out; an object of rows keyed by id (some panels
    answer so) as its rows; anything else - a refused login's user_info, an
    error object, a number - None."""
    if isinstance(data, list):
        if all(isinstance(r, dict) for r in data):
            return data
        return [r for r in data if isinstance(r, dict)]
    if (isinstance(data, dict) and data and "user_info" not in data
            and all(isinstance(v, dict) for v in data.values())):
        return list(data.values())
    return None


_FIELD = re.compile(r"[^\w-]")


def answer_shape(data: Any) -> str:
    """What an answer that is not what was asked for is, for the log: its
    type, an object's first field names - letters, digits, "_" and "-"
    alone, each cut short - and never a value, which may hold anything;
    the account's details where the list was asked for said so (a panel
    that answers every action so while it is busy)."""
    if isinstance(data, dict):
        if isinstance(data.get("user_info"), dict):
            return "the account's details instead"
        names = [_FIELD.sub("", str(k))[:24] for k in list(data)[:6]]
        named = ", ".join(n for n in names if n)
        return f"an object with {named}" if named else "an empty object"
    return type(data).__name__


def guide_keys_of(rows: Any) -> frozenset[tuple[str, str]]:
    """The channels *rows* hold as the guide finds them: (guide id in
    lower case, name) per row - providers/epg.channel_key's rule."""
    out = set()
    for r in rows:
        if isinstance(r, dict):
            out.add((str(r.get("epg_channel_id") or "").strip().lower(),
                     str(r.get("name") or "")))
    return frozenset(out)


#: What a row is called: always text (json_object).
_WORDS = ("name", "title", "category_name")


def json_object(pairs: list[tuple[str, Any]]) -> dict:
    """object_pairs_hook for the big lists. json.loads() is one C call that
    holds the interpreter (the GIL) to the end: a 30 MB movie list stopped
    the window, and the player's frames with it, for a third of a second.
    A Python call per object lets the window in between objects (6 ms at
    most), for a fifth more parse time. Keys stay shared between rows, as
    with a plain json.loads(). A name some panels send as a number (the film
    "1917") is text from here on: one such row stopped the filter and the
    A-Z order of its whole list."""
    row = dict(pairs)
    for key in _WORDS:
        if isinstance(row.get(key), (int, float)):
            row[key] = str(row[key])
    return row


class Rows(list):
    """A list cache's list: one a weak reference can follow, so what only
    remembers having looked at it (_picture_call) never keeps it alive once
    the cache let it go (ListCache.let_go)."""
    __slots__ = ("__weakref__",)


def _rows_of(data: Any) -> Any:
    """*data* as the list cache keeps it: a plain list as Rows."""
    return Rows(data) if type(data) is list else data


#: Every list cache this run made, for let_go_lists.
_CACHES: weakref.WeakSet[ListCache] = weakref.WeakSet()
_CACHES_LOCK = threading.Lock()
#: How many of a list's rows are looked at for another holder (_refs).
_SAMPLES = 16


def _refs(cache: dict, key: Any) -> tuple[int, int, int]:
    """The references to *cache[key]* - a (time, list) entry -, to its
    list and to the most held of a few of its rows. Measured the same way
    for a probe that nothing else holds (_alone), so whatever the Python
    counts of its own is in both."""
    entry = cache[key]
    data = entry[1]
    most = 0
    if isinstance(data, list) and data:
        n = len(data)
        for i in {0, n - 1, *range(0, n, max(1, n // _SAMPLES))}:
            most = max(most, sys.getrefcount(data[i]))
    return sys.getrefcount(entry), sys.getrefcount(data), most


def _alone(cache: dict, key: Any) -> bool:
    """Whether nothing but *cache* holds *cache[key]*, its list or a row
    of it looked at - a window's list, a search's index. Letting it go then
    frees it; letting go of a list something holds would free nothing, and
    read its rows in a second time when it is wanted again."""
    probe: dict[int, tuple[float, list[dict]]] = {0: (0.0, [{}, {}])}
    mine, theirs = _refs(cache, key), _refs(probe, 0)
    return all(a <= b for a, b in zip(mine, theirs, strict=True))


def let_go_lists() -> int:
    """(a worker) What every client's list cache holds for nothing let go
    (ListCache.let_go): the rows let go."""
    with _CACHES_LOCK:
        caches = list(_CACHES)
    gone = 0
    for cache in caches:
        try:
            gone += cache.let_go()
        except Exception:
            log.debug("%s list cache: nothing let go", cache.LOG_NAME, exc_info=True)
    return gone


class _Flight:
    """A list being fetched: when it was asked for, and - once *done* - its
    rows with the hidden categories left out of them, or why there are
    none (ListCache._cached_list)."""
    __slots__ = ("data", "done", "drop", "error", "started")

    def __init__(self, started: float) -> None:
        self.started = started
        self.done = threading.Event()
        self.data: Any = None
        self.drop: frozenset[str] | None = None
        self.error: Exception | None = None


class ListCache:
    """The short list cache a provider client keeps, with its on-disk copy
    per playlist: shared by the clients whose lists come from a provider's
    API (Xtream, Stalker), so each degrades the same way when it is down."""

    # How long a fetched channel/movie/series list stays served from memory.
    # Lineups change rarely, and every consumer (mode switch, EPG guide, Home
    # shelves) used to re-download the entire multi-thousand-row list on each
    # visit - the dominant cost of "switching to TV feels slow". The Refresh
    # button clears this (see clear_list_cache), so a manual refresh is
    # always a real re-fetch.
    LIST_CACHE_SECS = 300
    #: How long a provider has to go on answering an empty list where it had
    #: one before it is believed: a busy or half-started panel answers []
    #: for everything, and the good line-up - and its copy on disk - went.
    EMPTY_SURE_SECS = 86400
    # What this client's log lines start with.
    LOG_NAME = "list"
    #: Whether a list only a provider that does not answer would be served
    #: is let go from memory while its copy on disk serves that as well
    #: (let_go). A client whose plays look their rows up in memory - a
    #: portal's create_link - keeps every list.
    LETS_GO = False
    #: The categories whose rows a list of *mode* keeps nowhere - hidden, not
    #: locked (core/source_load.hidden) - or None, every row kept: make_client
    #: sets it, from the source's category settings.
    hidden_of: Callable[[str], frozenset[str] | None] | None = None

    server: str

    def __init__(self, cache_path: str | None = None) -> None:
        self._list_cache: dict[tuple, tuple[float, list]] = {}
        self._list_lock = threading.Lock()
        # The lists being fetched now (_cached_list): asked for by several at
        # once, a list is fetched once.
        self._flights: dict[tuple, _Flight] = {}
        # Per list in memory, the categories its rows were left out of
        # (hidden_of): a copy read whole - fetched, or from the disk - none.
        self._dropped: dict[tuple, frozenset[str]] = {}
        # The whole channel list's (guide id, name) pairs as the provider
        # sent it - hidden categories' too (guide_keys).
        self._guide_keys: dict[tuple, frozenset[tuple[str, str]]] = {}
        # Optional on-disk copy of the list cache (per playlist): lets the app
        # start with the last session's channel lineup when the provider is
        # down/overloaded, instead of empty lists and timeouts. One file per
        # list in <cache_path minus .json>.d/; cache_path itself is the
        # single file older versions wrote, read only as a last resort.
        self._cache_path = cache_path
        self._disk_loaded = cache_path is None
        # The reply behind the list _cached_list is fetching, per thread:
        # its bytes go to the disk copy as they came.
        self._tls = threading.local()
        # Wall-clock time of the last clear_list_cache(): a cached entry older
        # than this (the re-merged disk copy) is NOT treated as a fresh hit, so
        # Refresh forces a real re-fetch while the disk copy stays as a
        # network-failure fallback.
        self._refetch_after = 0.0
        # Lists answered empty while a good copy is kept: when it was first
        # so (on disk too, _empty_believed), and when last asked.
        self._empty_first: dict[tuple, float] = {}
        self._empty_asked: dict[tuple, float] = {}
        with _CACHES_LOCK:
            _CACHES.add(self)

    def _load_disk_lists(self) -> None:
        """(under _list_lock) The single file of every list that older
        versions wrote, merged in as stale entries: the last resort when the
        provider doesn't answer and a list has no file of its own yet."""
        if self._disk_loaded or self._cache_path is None:
            return
        self._disk_loaded = True
        try:
            import json
            with open(self._cache_path, encoding="utf-8") as fh:
                raw = json.load(fh, object_pairs_hook=json_object)
            for k, (t, data) in raw.items():
                key = tuple(None if p == "" else p for p in k.split("\x1f"))
                self._list_cache.setdefault(key, (float(t), _rows_of(data)))
            log.info("%s list cache: loaded %d lists from disk",
                     self.LOG_NAME, len(raw))
        except FileNotFoundError:
            pass
        except Exception as e:
            log.warning("%s list cache: could not read %s: %s",
                        self.LOG_NAME, self._cache_path, e)

    def _list_file(self, key: tuple) -> str | None:
        """The disk copy of one list. A file per list: with one file for
        all of them, every fetch - a category opened - wrote the whole
        catalogue again (tens of MB for a big provider), and every start
        read all of it back in, wanted or not."""
        if self._cache_path is None:
            return None
        import hashlib
        import os
        base = self._cache_path
        if base.endswith(".json"):
            base = base[:-5]
        name = "\x1f".join("" if p is None else str(p) for p in key)
        return os.path.join(base + ".d", hashlib.sha1(
            name.encode("utf-8")).hexdigest()[:24] + ".json")

    def _disk_copy(self, key: tuple, fresh_after: float | None = None
                   ) -> tuple[float, Any] | None:
        """*key*'s disk copy - the provider's reply as it came, every row -
        written after *fresh_after* (None: whatever its age); memory left as
        it is."""
        import json
        import os
        path = self._list_file(key)
        if path is None:
            return None
        try:
            t = os.stat(path).st_mtime
            if fresh_after is not None and t < fresh_after:
                return None
            with open(path, "rb") as fh:
                body = fh.read()
            data = _rows_of(json.loads(body, object_pairs_hook=json_object) or [])
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as e:
            log.warning("%s list cache: could not read %s: %s",
                        self.LOG_NAME, path, e)
            return None
        self._note_guide_keys(key, data)
        return t, data

    def _disk_hit(self, key: tuple, fresh_after: float | None = None
                  ) -> tuple[float, Any] | None:
        """*key*'s disk copy as a cache entry, read only when it will be
        used: written after *fresh_after* (None: whatever its age)."""
        got = self._disk_copy(key, fresh_after)
        if got is None:
            return None
        with self._list_lock:
            hit = self._list_cache.get(key)
            if hit is None or hit[0] < got[0]:
                hit = self._list_cache[key] = got
                self._dropped.pop(key, None)        # read whole
        return hit

    # -- what the guide keeps ------------------------------------------------------

    def _whole_live_key(self) -> tuple | None:
        """The key of the list of every channel - None for a client that
        has none."""
        return None

    def held_live(self) -> list[dict]:
        """Channels already listed, on a worker. Never ask the provider."""
        key = self._whole_live_key()
        return (list_rows(self.held(key)) or []) if key is not None else []

    def _note_guide_keys(self, key: tuple, data: Any) -> None:
        """The whole channel list *data* - every row, as the provider sent
        it - noted as the channels the guide keeps (guide_keys)."""
        if key != self._whole_live_key():
            return
        keys = guide_keys_of(list_rows(data) or [])
        with self._list_lock:
            self._guide_keys[key] = keys

    def guide_keys(self) -> frozenset[tuple[str, str]] | None:
        """Every channel the source lists as the guide finds it - (guide
        id, name) - hidden categories' too, as last read; None while the
        whole list was never read (providers/epg.py keeps every channel)."""
        key = self._whole_live_key()
        if key is None:
            return None
        with self._list_lock:
            return self._guide_keys.get(key)

    # -- the rows of hidden categories, kept nowhere -----------------------------------

    def _list_mode(self, key: tuple) -> str | None:
        """The kind of catalogue *key*'s list is of, when its rows are of
        categories (live, vod, series) - None for any other list."""
        return None

    def _drop_for(self, key: tuple) -> frozenset[str] | None:
        """The categories whose rows *key*'s list keeps nowhere, or None:
        no word on them, every row kept as it is."""
        mode = self._list_mode(key)
        fn = self.hidden_of
        if mode is None or fn is None:
            return None
        try:
            got = fn(mode)
        except Exception:
            log.debug("%s list cache: hidden categories not read", self.LOG_NAME,
                      exc_info=True)
            return None
        return got if isinstance(got, frozenset) else None

    def _as_kept(self, key: tuple, hit: tuple[float, Any], drop: frozenset[str] | None,
                 whole: bool = False) -> Any:
        """*hit*'s rows without those of the categories *drop* names, kept so
        in memory - None when *hit* left out rows of a category shown again
        since (its rows are not in it). *whole*: *hit* is a whole copy (the
        disk's), never in memory as it is."""
        if drop is None:
            return hit[1]
        with self._list_lock:
            had = frozenset() if whole else self._dropped.get(key, frozenset())
        if had - drop:
            return None
        data = _rows_of(source_load.without_hidden(hit[1], drop)) if drop - had else hit[1]
        if whole or data is not hit[1]:
            with self._list_lock:
                now = self._list_cache.get(key)
                if whole or now is hit or now is None:
                    self._list_cache[key] = (hit[0], data)
                    self._dropped[key] = drop
        return data

    def _save_list(self, key: tuple, t: float, body: bytes) -> None:
        """(worker thread) Keep one list's reply on disk, as it came: bytes
        out, nothing to encode. Whole or not at all; the file's time is
        the fetch's."""
        from ..core.source_files import write_private
        path = self._list_file(key)
        if path is None:
            return
        # This user's alone (0600, in a 0700 folder): a portal's lists and
        # known links name its MAC or a play token. A temp of its own per
        # writer: the same list fetched twice at once must not have one
        # writer's replace consume the other's file; none left if it fails.
        try:
            write_private(path, body, t)
            self._retire_single_file()
        except Exception as e:
            log.warning("%s list cache: could not write %s: %s",
                        self.LOG_NAME, path, e)

    # The single file of all lists that older versions wrote: read when a
    # list has no file of its own and the provider is down, and deleted once
    # it is this old - by then the lists have files of their own.
    SINGLE_FILE_KEEP_SECS = 14 * 86400

    def _retire_single_file(self) -> None:
        import os
        if self._cache_path is None or getattr(self, "_single_checked", False):
            return
        self._single_checked = True
        try:
            if (time.time() - os.stat(self._cache_path).st_mtime
                    > self.SINGLE_FILE_KEEP_SECS):
                os.unlink(self._cache_path)
                log.info("%s list cache: removed the old single file %s",
                         self.LOG_NAME, self._cache_path)
        except OSError:
            pass

    @staticmethod
    def _reply_body(data: Any, got: tuple | None) -> bytes:
        """The bytes of the reply *data* was parsed from (*got*: the reply
        and what it parsed to) - as the provider sent them, unless they were
        read in a declared non-UTF-8 charset - or else *data* encoded."""
        import json
        if got is not None and got[1] is data:
            r = got[0]
            enc = (r.encoding or "").lower().replace("-", "").replace("_", "")
            if enc in ("", "utf8", "utf8sig"):
                return r.content
            return r.text.encode("utf-8")
        return json.dumps(data).encode("utf-8")

    #: How long a list another thread is fetching is waited for, at most.
    FLIGHT_WAIT_SECS = 180

    def _cached_list(self, key: tuple, fetch) -> list:
        """Serve *key* from the short list cache, else *fetch* and store.
        Asked for while another thread fetches it - a place and its shelves
        ask for the same long list as they open - that answer, or that
        failure, is this one's too. Never waited for on the window's thread,
        by a thread that is fetching a list itself (so no two can wait for
        each other), nor when a refresh came since it was asked for.

        On a network failure a STALE copy (older than the TTL) is served when
        one exists - including the previous session's disk copy - so a down
        or overloaded provider degrades to slightly-old data, not to an error
        and an empty list. Thread-safe - list loads run on the worker pool."""
        waited = (threading.current_thread() is threading.main_thread()
                  or getattr(self._tls, "fetching", 0) > 0)
        flight: _Flight | None
        while True:
            now = time.time()
            # A hit counts as fresh only if it is under the TTL AND was
            # fetched since the last Refresh - otherwise Refresh would never
            # re-fetch.
            fresh_after = max(now - self.LIST_CACHE_SECS, self._refetch_after)
            drop = self._drop_for(key)
            got = self._fresh_list(key, fresh_after, drop)
            if got is not None:
                return got[0]
            with self._list_lock:
                hit = self._list_cache.get(key)
                if hit is not None and hit[0] > fresh_after and not waited \
                        and self._dropped.get(key, frozenset()) <= (drop or frozenset()):
                    continue            # it came just now
                flight = self._flights.get(key)
                if flight is None or flight.started <= self._refetch_after:
                    flight = self._flights[key] = _Flight(now)
                    break
            if waited:
                flight = None           # its own request, as nobody's to wait for
                break
            waited = True
            if flight.done.wait(self.FLIGHT_WAIT_SECS):
                if flight.error is not None:
                    raise flight.error
                if flight.drop == drop:
                    return flight.data
        self._tls.fetching = getattr(self._tls, "fetching", 0) + 1
        try:
            data = self._fetch_list(key, fetch, now, drop)
            if flight is not None:
                flight.data, flight.drop = data, drop
            return data
        except BaseException as e:
            if flight is not None:
                flight.error = e if isinstance(e, Exception) else NoList("err_unexpected_response")
            raise
        finally:
            self._tls.fetching -= 1
            if flight is not None:
                with self._list_lock:
                    if self._flights.get(key) is flight:
                        del self._flights[key]
                flight.done.set()

    def _fresh_list(self, key: tuple, fresh_after: float,
                    drop: frozenset[str] | None) -> tuple[Any] | None:
        """*key*'s list (in a tuple of its own) as kept since *fresh_after*,
        in memory or on disk - or as kept while the provider answered it
        empty -, None when it is to be fetched."""
        with self._list_lock:
            hit = self._list_cache.get(key)
        if hit is None:
            hit = self._disk_hit(key, fresh_after)
        if hit and hit[0] > fresh_after:
            kept = self._as_kept(key, hit, drop)
            if kept is not None:
                return (kept,)
            # A category shown again whose rows this copy left out: the
            # disk's whole copy while it is fresh, else the provider's.
            disk = self._disk_copy(key, fresh_after)
            if disk is not None:
                return (self._as_kept(key, disk, drop, whole=True),)
        if self._empty_asked.get(key, 0.0) > fresh_after:
            good = self._good_copy(key, drop)
            if good is not None:        # answered empty a moment ago
                return (good[1],)
        return None

    def _fetch_list(self, key: tuple, fetch, now: float, drop: frozenset[str] | None) -> Any:
        """*key*'s list from the provider, kept as fetched at *now* - or the
        copy there is when it does not answer."""
        self._tls.want_reply = True
        self._tls.reply = None
        try:
            data = fetch() or []
        except (requests.RequestException, NoList):
            self._tls.reply = None
            with self._list_lock:
                hit = self._list_cache.get(key)
            if hit is None:
                hit = self._disk_hit(key)
            if hit is None:
                with self._list_lock:
                    self._load_disk_lists()
                    hit = self._list_cache.get(key)
            if hit is not None:
                log.warning(
                    "%s %s @ %s: network failure - serving the cached "
                    "list from %.0f min ago instead", self.LOG_NAME, key[0],
                    self.server, (now - hit[0]) / 60)
                return self._served(key, hit, drop)
            raise
        finally:
            self._tls.want_reply = False
        got, self._tls.reply = self._tls.reply, None
        if not data:
            good = self._good_copy(key, drop)
            if good is not None and not self._empty_believed(key, now):
                log.warning("%s %s @ %s: an empty answer - keeping the list from %.0f min ago",
                            self.LOG_NAME, key[0], self.server, (now - good[0]) / 60)
                self._empty_asked[key] = now
                return good[1]
        self._empty_over(key)
        # The disk keeps the reply whole, as it came; memory keeps no row of
        # a hidden category (core/source_load.py).
        body = self._reply_body(data, got)
        self._note_guide_keys(key, data)
        if drop:
            data = source_load.without_hidden(data, drop)
        data = _rows_of(data)
        with self._list_lock:
            self._list_cache[key] = (now, data)
            self._dropped[key] = drop or frozenset()
        self._save_list(key, now, body)
        return data

    def _good_copy(self, key: tuple, drop: frozenset[str] | None) -> tuple[float, Any] | None:
        """*key*'s last list that had anything in it, in memory or on disk -
        its time, and its rows as memory keeps them - or None."""
        with self._list_lock:
            hit = self._list_cache.get(key)
        if hit is not None and hit[1]:
            return hit[0], self._served(key, hit, drop)
        disk = self._disk_copy(key)
        if disk is None or not disk[1]:
            return None
        if drop is not None:
            return disk[0], self._as_kept(key, disk, drop, whole=True)
        with self._list_lock:
            self._list_cache[key] = disk
            self._dropped.pop(key, None)
        return disk

    def _empty_believed(self, key: tuple, now: float) -> bool:
        """Whether *key* has been answered empty for EMPTY_SURE_SECS, across
        restarts: noted beside its copy on disk, with nothing but its time."""
        from ..core.source_files import write_private
        path = self._list_file(key)
        first = self._empty_first.get(key)
        if first is None and path is not None:
            try:
                first = os.stat(path + ".empty").st_mtime
            except OSError:
                pass
        if first is None or first > now + 60:       # a clock set back
            first = now
            if path is not None:
                try:
                    write_private(path + ".empty", b"", now)
                except Exception:
                    log.debug("%s list cache: empty answer not noted", self.LOG_NAME,
                              exc_info=True)
        self._empty_first[key] = first
        return now - first >= self.EMPTY_SURE_SECS

    def _empty_over(self, key: tuple) -> None:
        """*key* answered with rows, or its emptiness is believed."""
        self._empty_first.pop(key, None)
        self._empty_asked.pop(key, None)
        path = self._list_file(key)
        if path is not None:
            try:
                os.unlink(path + ".empty")
            except OSError:
                pass

    def held(self, key: tuple) -> Any:
        """*key*'s list as this client holds it - in memory, else its disk
        copy, whatever its age - or None: never a request (a worker reads
        the disk)."""
        with self._list_lock:
            hit = self._list_cache.get(key)
        if hit is None:
            hit = self._disk_hit(key)
        return self._served(key, hit, self._drop_for(key)) if hit is not None else None

    def _served(self, key: tuple, hit: tuple[float, Any], drop: frozenset[str] | None) -> Any:
        """*hit* as memory keeps it (_as_kept) - or, when it left out the
        rows of a category shown again since, the disk's whole copy so, else
        *hit* as it is."""
        kept = self._as_kept(key, hit, drop)
        if kept is None:
            disk = self._disk_copy(key)
            kept = self._as_kept(key, disk, drop, whole=True) if disk is not None else hit[1]
        return kept

    def let_go(self, now: float | None = None) -> int:
        """(a worker) The lists in memory that only a provider that does not
        answer would be served - fetched more than LIST_CACHE_SECS ago or
        before the last Refresh, so the next call fetches them again anyway
        - let go while their copy on disk is as new and holds the same, and
        nothing else holds them (_alone): read back from the disk if it
        comes to that (_disk_hit). The rows let go.

        Before, every list fetched stayed in memory for the session: a
        film list of 200,000 titles, read once for an actor's other films,
        held a quarter of a gigabyte to the end (#57)."""
        if not self.LETS_GO or self._cache_path is None:
            return 0
        now = time.time() if now is None else now
        stale = max(now - self.LIST_CACHE_SECS, self._refetch_after)
        with self._list_lock:
            old = [(k, t) for k, (t, _d) in self._list_cache.items() if t <= stale]
        gone: list[Any] = []
        for key, t in old:
            path = self._list_file(key)
            try:
                # The disk's copy is written with the fetch's time; an older
                # one (a write that failed) is not the same list.
                if path is None or os.stat(path).st_mtime < t - 2:
                    continue
            except OSError:
                continue
            with self._list_lock:
                # No name here holds the entry: _alone counts what does.
                if (key not in self._list_cache or self._list_cache[key][0] > stale
                        or not _alone(self._list_cache, key)):
                    continue
                gone.append(self._list_cache.pop(key)[1])
                self._dropped.pop(key, None)
        rows = sum(len(d) for d in gone if isinstance(d, list))
        if gone:
            log.debug("%s list cache: let go of %d lists, %d rows (on disk)",
                      self.LOG_NAME, len(gone), rows)
        return rows

    def clear_list_cache(self) -> None:
        """Make the next call of every list re-fetch it (Refresh). The lists
        in memory stay as the last resort for a provider that doesn't
        answer - the same lists the disk copy holds. Dropping them meant
        reading that copy back in, tens of MB in one go for a big provider,
        on every refresh."""
        with self._list_lock:
            # Any entry older than now is no longer "fresh", so the next
            # call actually re-fetches.
            self._refetch_after = time.time()


#: Making a client's session, or asking something of it, one thread at a time.
_SESSION_LOCK = threading.RLock()


def _agent(name: str) -> Any:
    """A session's User-Agent as *name* (Mirrored.on_session)."""
    def put(session: Any) -> None:
        session.headers["User-Agent"] = name
    return put


class Mirrored:
    """Nerd's backup addresses on a client (core/mirrors.py): the addresses
    a request tries, the one that answered kept as ``server``. Without a
    Picker - no backup addresses, or Nerd off - a request asks ``server``
    alone, as it always did."""

    server: str
    picker: mirrors.Picker | None = None
    LOG_NAME = "list"

    # -- the requests session, made at its first use ---------------------------------

    @property
    def session(self) -> Any:
        """The client's requests session - made as it is first used (on the
        first request, usually on a worker), with what was asked of it so
        far (on_session) put on it then: a client is made before the window
        at every start, and making the session there brought requests,
        urllib3 and certifi onto the start's import chain, before the first
        frame (docs/PERFORMANCE.md)."""
        made = self.__dict__.get("_session")
        if made is None:
            with _SESSION_LOCK:
                made = self.__dict__.get("_session")
                if made is None:
                    made = requests.Session()
                    # Kept until every one has taken: a setup that failed
                    # is tried again with the next session, never left out.
                    for setup in self.__dict__.get("_session_setup", ()):
                        setup(made)
                    self.__dict__.pop("_session_setup", None)
                    self.__dict__["_session"] = made
        return made

    @session.setter
    def session(self, value: Any) -> None:
        self.__dict__["_session"] = value

    def on_session(self, setup: Any) -> None:
        """*setup(session)* on the client's session: at once when it is
        made, else as it is made - in the order asked."""
        with _SESSION_LOCK:
            made = self.__dict__.get("_session")
            if made is None:
                self.__dict__.setdefault("_session_setup", []).append(setup)
                return
        setup(made)

    def use_mirrors(self, picker: mirrors.Picker | None) -> None:
        self.picker = picker
        if picker is not None:
            self.server = picker.current

    def _bases(self) -> list[str]:
        """The addresses a request tries, the one in use first."""
        m = self.picker
        if m is None or len(m.addresses) < 2:
            return [self.server]
        from ..core import nerd
        if not nerd.current().on:
            # Nerd turned off since: the source's own address again.
            self.server = m.primary
            return [self.server]
        return m.order()

    def _landed(self, base: str) -> None:
        m = self.picker
        if m is not None and m.worked(base):
            self.server = base

    def _next_address(self, what: str, base: str, after: str, why: str) -> None:
        log.warning("%s %s @ %s: %s - trying the next address, %s",
                    self.LOG_NAME, what, mirrors.shown(base), why,
                    mirrors.shown(after))

    def get_from_server(self, path: str, params: dict[str, Any] | None,
                        timeout: Any, what: str = "", stream: bool = False) -> Any:
        """GET *path* of the server - of the next address when the one in
        use cannot be reached or answers 5xx. Raises what the last address
        tried raised; an answer that is not 5xx (401, 404...) is returned
        as it came, from the address that gave it."""
        bases = self._bases()
        for i, base in enumerate(bases):
            after = bases[i + 1] if i + 1 < len(bases) else None
            kw: dict[str, Any] = {"params": params, "timeout": timeout}
            if stream:
                kw["stream"] = True
            try:
                r = self.session.get(base + path, **kw)
            except (requests.Timeout, requests.ConnectionError) as e:
                if after is not None and mirrors.fails_over_error(e):
                    self._next_address(what, base, after, type(e).__name__)
                    continue
                raise
            if after is not None and mirrors.fails_over_status(r.status_code):
                self._next_address(what, base, after, f"HTTP {r.status_code}")
                try:
                    r.close()
                except Exception:
                    pass
                continue
            if len(bases) > 1:
                self._landed(base)
            return r
        raise requests.ConnectionError("no address to ask")

    def stream_failover(self, url: str, status: int | None) -> str | None:
        """(worker thread) A stream of this client did not play, and asked
        again it answered *status* (None: it could not be reached at all).
        When that says the address in use is down, the next address that
        serves the same stream is used from now on - its address returned;
        None when nothing changed."""
        bases = self._bases()
        if len(bases) < 2 or (status is not None and not mirrors.fails_over_status(status)):
            return None
        rest = mirrors.tail(url, bases[0])
        if rest is None:
            return None                 # rewritten elsewhere: not this server's
        for base in bases[1:]:
            try:
                r = self.session.get(base + rest, stream=True, timeout=(4, 4))
                code = r.status_code
                r.close()
            except requests.RequestException as e:
                log.info("%s stream @ %s: %s", self.LOG_NAME, mirrors.shown(base),
                         type(e).__name__)
                continue
            if 200 <= code < 400:
                self._landed(base)
                return base
            log.info("%s stream @ %s: HTTP %s", self.LOG_NAME, mirrors.shown(base), code)
        return None


class XtreamClient(Mirrored, ListCache):
    """HTTP client for the Xtream Codes player_api.php endpoint."""

    LOG_NAME = "xtream"
    # Its plays need no list: a stream's address is made of its id.
    LETS_GO = True

    def __init__(self, server: str, username: str, password: str,
                 cache_path: str | None = None) -> None:
        self.server = server.rstrip("/")
        if not self.server.startswith(("http://", "https://")):
            self.server = "http://" + self.server
        self.username = username
        self.password = password
        self.max_connections: int | None = None
        # From here on these two strings are masked out of every log record,
        # wherever they turn up - a stream URL, a requests exception, a line
        # written long after this call.
        register_secrets(username, password)
        self.on_session(_agent("dopeIPTV/1.0"))
        super().__init__(cache_path)
        # Monotonic deadline for the fail-fast cooldown after a network error.
        self._net_down_until = 0.0

    def _redact(self, text: str) -> str:
        """Strip the username/password from a string before logging it -
        requests embeds the full credentialed URL in its exception messages,
        and these logs are meant to be shared in bug reports."""
        for secret in (self.password, self.username):
            # The same floor as core.log.register_secrets: a one- or two-
            # letter value would mask every "p" or "u" in the line.
            if secret and len(secret) > 3:
                text = text.replace(secret, "***")
        return text

    # Actions whose replies are large (the full stream/series lists, often
    # several MB from a slow provider): these get a long read timeout. Small
    # calls (authenticate, categories, short_epg, ...) keep a short one so a
    # struggling server can't pin "Connecting to ..." at startup for a minute.
    _BIG_ACTIONS = ("get_live_streams", "get_vod_streams", "get_series")

    # After a network-level failure, further calls fail IMMEDIATELY for this
    # long instead of each waiting out its own full timeout. Without this, a
    # degraded link (heavy packet loss) had every consumer (channels, movies,
    # series, EPG) queue a fresh long wait behind the last one and the app
    # felt dead for minutes; with it, failures surface in seconds, the cached
    # lists take over, and one call re-probes the server every cooldown.
    NET_COOLDOWN_SECS = 30

    def _api(self, **params: Any) -> Any:
        # Single choke point for every Xtream call, so log here for
        # troubleshooting: which action, to which server, the HTTP status and
        # timing. Credentials are never logged (only the server host). Turn it
        # on with DOPEIPTV_LOG=debug (successes) - warnings always show.
        base: dict[str, Any] = {"username": self.username, "password": self.password}
        base.update(params)
        action = params.get("action") or "authenticate"
        now = time.monotonic()
        if now < self._net_down_until:
            raise requests.ConnectionError(tr(
                "err_provider_cooldown",
                secs=f"{self._net_down_until - now:.0f}"))
        t0 = time.monotonic()
        read_to = 60 if action in self._BIG_ACTIONS else 20
        try:
            # Nerd's backup addresses, when the source has them: the next
            # one when this one is down (core/mirrors.py).
            r = self.get_from_server("/player_api.php", base, (10, read_to), action)
        except (requests.Timeout, requests.ConnectionError) as e:
            self._net_down_until = time.monotonic() + self.NET_COOLDOWN_SECS
            log.warning("xtream %s @ %s: request failed - %s: %s "
                        "(failing fast for the next %d s)",
                        action, self.server, type(e).__name__,
                        self._redact(str(e)), self.NET_COOLDOWN_SECS)
            raise
        except requests.RequestException as e:
            log.warning("xtream %s @ %s: request failed - %s: %s",
                        action, self.server, type(e).__name__,
                        self._redact(str(e)))
            raise
        self._net_down_until = 0.0   # the server answered - lift any cooldown
        dt = (time.monotonic() - t0) * 1000
        if r.status_code != 200:
            log.warning("xtream %s @ %s: HTTP %s (%.0f ms)",
                        action, self.server, r.status_code, dt)
        else:
            log.debug("xtream %s @ %s: HTTP 200 (%.0f ms, %d bytes)",
                      action, self.server, dt, len(r.content))
        r.raise_for_status()
        try:
            data = r.json(object_pairs_hook=json_object)
        except ValueError:
            log.warning(
                "xtream %s @ %s: non-JSON reply (content-type=%s, %d bytes) - "
                "usually a captive portal, wrong URL, or the provider is down",
                action, self.server, r.headers.get("content-type", "?"),
                len(r.content))
            raise
        if getattr(self._tls, "want_reply", False):
            self._tls.reply = (r, data)     # for _cached_list's disk copy
        return data

    def authenticate(self) -> dict:
        data = self._api()
        # A user_info that is no object ("", [], a number) is none: asked
        # .get() it raised (tests/test_fuzz_xtream.py).
        ui = data.get("user_info") if isinstance(data, dict) else None
        if not isinstance(ui, dict):
            log.warning("xtream auth @ %s: unexpected response (no user_info)",
                        self.server)
            raise LocalizedError("err_unexpected_response")
        if str(ui.get("auth", 0)) != "1":
            log.warning("xtream auth @ %s: rejected (auth != 1, status=%s)",
                        self.server, ui.get("status"))
            raise LocalizedError("err_wrong_login")
        # How many streams the account allows at once, when it says: a
        # recording that would need a second one is not offered with one.
        from ..core import connections
        self.max_connections = connections.limit_of(ui)
        log.info(
            "xtream auth @ %s: ok - status=%s exp=%s connections=%s/%s trial=%s",
            self.server, ui.get("status"), ui.get("exp_date"),
            ui.get("active_cons"), ui.get("max_connections"),
            ui.get("is_trial"))
        return data

    def account_info(self) -> dict:
        """The Xtream account status: user_info (expiry, active/max
        connections, trial, status) plus server_info. Used by the Account
        panel. Returns {} on any error rather than raising."""
        try:
            data = self._api()
        except Exception as e:
            log.warning("xtream account_info @ %s failed: %s: %s",
                        self.server, type(e).__name__,
                        self._redact(str(e)))
            return {}
        if not isinstance(data, dict):
            return {}
        ui = data.get("user_info") or {}
        if isinstance(ui, dict):
            from ..core import connections
            self.max_connections = connections.limit_of(ui) or self.max_connections
        return {"user_info": ui,
                "server_info": data.get("server_info") or {}}

    #: The list actions whose rows are of categories, and their catalogue.
    _MODES = {"get_live_streams": "live", "get_vod_streams": "vod", "get_series": "series"}

    def _list_mode(self, key: tuple) -> str | None:
        return self._MODES.get(key[0]) if key else None

    def _whole_live_key(self) -> tuple | None:
        return ("get_live_streams", None)

    def _rows(self, key: tuple, **params: Any) -> list[dict]:
        """A list action through the list cache, as rows (list_rows): what
        the panel answered, or the copy kept from before - an old copy that
        is no list (an older version stored a refused login's answer) is
        none."""
        return list_rows(self._cached_list(key, lambda: self._list_api(**params))) or []

    def _list_api(self, **params: Any) -> list:
        """A list action asked of the panel. A panel that refuses the login
        answers it with {"user_info": {"auth": 0}} - an object, not a list:
        its keys walked as rows crashed the category list. That, or any
        other answer that is no list, is a failed request (NoList)."""
        data = self._api(**params)
        rows = list_rows(data)
        if rows is not None:
            return rows
        ui = data.get("user_info") if isinstance(data, dict) else None
        refused = isinstance(ui, dict) and str(ui.get("auth", 0)) != "1"
        log.warning("xtream %s @ %s: no list in the answer (%s)",
                    params.get("action"), self.server,
                    "the login was refused" if refused else answer_shape(data))
        raise NoList("err_wrong_login" if refused else "err_unexpected_response")

    def live_categories(self) -> list[dict]:
        return self._rows(("get_live_categories",), action="get_live_categories")

    def live_streams(self, category_id: str | None = None) -> list[dict]:
        p: dict[str, Any] = {"action": "get_live_streams"}
        if category_id:
            p["category_id"] = category_id
        return self._rows(("get_live_streams", category_id), **p)

    def vod_categories(self) -> list[dict]:
        return self._rows(("get_vod_categories",), action="get_vod_categories")

    def vod_streams(self, category_id: str | None = None) -> list[dict]:
        p: dict[str, Any] = {"action": "get_vod_streams"}
        if category_id:
            p["category_id"] = category_id
        return self._rows(("get_vod_streams", category_id), **p)

    def series_categories(self) -> list[dict]:
        return self._rows(("get_series_categories",), action="get_series_categories")

    def series_list(self, category_id: str | None = None) -> list[dict]:
        p: dict[str, Any] = {"action": "get_series"}
        if category_id:
            p["category_id"] = category_id
        return self._rows(("get_series", category_id), **p)

    def held_series(self) -> tuple[list[dict], list[dict]] | None:
        """Every series and their categories as held already (memory or the
        disk copy), or None - never a request (the command palette)."""
        rows = list_rows(self.held(("get_series", None)))
        if rows is None:
            return None
        return rows, list_rows(self.held(("get_series_categories",))) or []

    def held_vod(self) -> tuple[list[dict], list[dict]] | None:
        """Every film and their categories as held already (memory or the
        disk copy), or None - never a request (the actor lookup)."""
        rows = list_rows(self.held(("get_vod_streams", None)))
        if rows is None:
            return None
        return rows, list_rows(self.held(("get_vod_categories",))) or []

    def series_info(self, series_id: int | str) -> dict:
        return self._info(self._api(action="get_series_info", series_id=series_id))

    def vod_info(self, vod_id: int | str) -> dict:
        return self._info(self._api(action="get_vod_info", vod_id=vod_id))

    @staticmethod
    def _info(data: Any) -> dict:
        """An info answer as the object it is meant to be: a panel's [] (or
        a list of anything, a number) for an unknown title is none - every
        reader asks it .get() (tests/test_fuzz_xtream.py)."""
        return data if isinstance(data, dict) else {}

    def short_epg(self, stream_id: int | str, limit: int = 8) -> list[dict]:
        data = self._api(action="get_short_epg", stream_id=stream_id, limit=limit)
        return self._listings(data)

    @staticmethod
    def _listings(data) -> list[dict]:
        # Some panels answer an unknown stream with a bare [] instead of an
        # object; .get on it raised and lost the whole info panel.
        # And a row that is no object is none: each is asked .get().
        rows = data.get("epg_listings") if isinstance(data, dict) else None
        return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []

    def epg_table(self, stream_id: int | str) -> list[dict]:
        """Full EPG table - fallback when get_short_epg returns nothing."""
        data = self._api(action="get_simple_data_table", stream_id=stream_id)
        return self._listings(data)

    def xmltv(self) -> bytes:
        """The provider's full XMLTV guide."""
        t0 = time.monotonic()
        try:
            r = self.get_from_server("/xmltv.php",
                                     {"username": self.username,
                                      "password": self.password},
                                     (20, 180), "xmltv")
        except requests.RequestException as e:
            log.warning("xtream xmltv @ %s: request failed - %s: %s",
                        self.server, type(e).__name__,
                        self._redact(str(e)))
            raise
        if r.status_code != 200:
            log.warning("xtream xmltv @ %s: HTTP %s", self.server, r.status_code)
        r.raise_for_status()
        log.debug("xtream xmltv @ %s: %d bytes (%.0f ms)",
                  self.server, len(r.content), (time.monotonic() - t0) * 1000)
        return r.content

    def _stream_base(self, kind: str) -> str:
        # Imported path components are decoded by parse_xtream_url.
        user = quote(self.username, safe="", errors="replace")
        password = quote(self.password, safe="", errors="replace")
        return f"{self.server}/{kind}/{user}/{password}"

    def _stream_url(self, kind: str, stream_id: int | str, ext: str) -> str:
        name = quote(f"{stream_id}.{ext}", safe="", errors="replace")
        return f"{self._stream_base(kind)}/{name}"

    def live_url(self, stream_id: int | str, fmt: str = "ts") -> str:
        ext = "m3u8" if fmt == "m3u8" else "ts"
        return self._stream_url("live", stream_id, ext)

    def vod_url(self, stream_id: int | str, ext: str | None = None) -> str:
        return self._stream_url("movie", stream_id, ext or "mp4")

    def episode_url(self, episode_id: int | str, ext: str | None = None) -> str:
        return self._stream_url("series", episode_id, ext or "mp4")

    def timeshift_urls(self, stream_id: int | str, start_dt: datetime,
                       duration_min: int) -> list[str]:
        """Candidate catch-up URLs in preference order. Panels differ in how
        they expose archive - the standard /timeshift .ts path, an .m3u8 (HLS)
        variant, and the older timeshift.php form - so the player tries each in
        turn and keeps the first that actually plays, instead of the caller
        having to know which scheme a given provider uses."""
        dur = int(duration_min)
        start = int(start_dt.timestamp())
        # The /timeshift/ path takes a formatted stamp; panels disagree on
        # whether it's local or UTC, so try both (a wrong-timezone stamp points
        # outside the archive and comes back as "unrecognized file format").
        stamp = start_dt.strftime("%Y-%m-%d:%H-%M")
        stamp_utc = datetime.fromtimestamp(start, timezone.utc).strftime(
            "%Y-%m-%d:%H-%M")
        base = self._stream_base("timeshift")
        quoted_stream_id = quote(str(stream_id), safe="", errors="replace")

        def php(s: str) -> str:
            query = urlencode({"username": self.username, "password": self.password,
                               "stream": stream_id, "start": s, "duration": dur},
                              errors="replace")
            return f"{self.server}/streaming/timeshift.php?{query}"

        # Archive-specific endpoints only. The utc/lutc-on-the-live-URL forms
        # were dropped: many panels ignore those params and just serve live,
        # which is worse than a clean "not available" - and the background probe
        # can't tell that apart, so we don't offer them for Xtream.
        out = [f"{base}/{dur}/{stamp}/{quoted_stream_id}.ts",
               f"{base}/{dur}/{stamp}/{quoted_stream_id}.m3u8"]
        if stamp_utc != stamp:
            out += [f"{base}/{dur}/{stamp_utc}/{quoted_stream_id}.ts",
                    f"{base}/{dur}/{stamp_utc}/{quoted_stream_id}.m3u8"]
        out += [php(stamp)]
        if stamp_utc != stamp:
            out += [php(stamp_utc)]
        return out


class OfflineClient(Mirrored):
    """A do-nothing stand-in for :class:`XtreamClient`, used when the app is
    opened without a provider (first-run "explore" mode).

    It exposes the exact same interface but every data call returns empty, so
    the whole UI works with no server configured - lists are simply empty and
    nothing hits the network. It is a Null Object: the window never has to
    special-case a missing client, and swapping in a real client later
    (``MainWindow.switch_playlist``) needs no teardown.
    """

    def __init__(self) -> None:
        self.server = ""
        self.username = ""
        self.password = ""

    def authenticate(self) -> dict:
        return {}

    def account_info(self) -> dict:
        # M3U / demo / offline providers have no account to report.
        return {}

    def clear_list_cache(self) -> None:
        # Interface parity with XtreamClient's short list cache; this client
        # serves nothing, so there is nothing to drop.
        return None

    def held(self, key: tuple) -> Any:
        # Interface parity with XtreamClient's list cache: nothing is held.
        return None

    def held_live(self) -> list[dict]:
        return []

    def held_series(self) -> tuple[list[dict], list[dict]] | None:
        """Interface parity: no list held ahead of a request - the command
        palette asks series_list as before (not a slow source)."""
        return None

    def guide_keys(self) -> frozenset[tuple[str, str]] | None:
        """Interface parity: no channel list read here, so none said - the
        guide keeps every channel (providers/epg.py)."""
        return None

    def held_vod(self) -> tuple[list[dict], list[dict]] | None:
        """Interface parity: no list held ahead of a request."""
        return None

    def let_go(self, now: float | None = None) -> int:
        """Interface parity: no list kept, none to let go."""
        return 0

    def live_categories(self) -> list[dict]:
        return []

    def live_streams(self, category_id: str | None = None) -> list[dict]:
        return []

    def vod_categories(self) -> list[dict]:
        return []

    def vod_streams(self, category_id: str | None = None) -> list[dict]:
        return []

    def series_categories(self) -> list[dict]:
        return []

    def series_list(self, category_id: str | None = None) -> list[dict]:
        return []

    def series_info(self, series_id: int | str) -> dict:
        return {}

    def vod_info(self, vod_id: int | str) -> dict:
        return {}

    def short_epg(self, stream_id: int | str, limit: int = 8) -> list[dict]:
        return []

    def epg_table(self, stream_id: int | str) -> list[dict]:
        return []

    def xmltv(self) -> bytes:
        return b""

    def live_url(self, stream_id: int | str, fmt: str = "ts") -> str:
        return ""

    def vod_url(self, stream_id: int | str, ext: str | None = None) -> str:
        return ""

    def episode_url(self, episode_id: int | str, ext: str | None = None) -> str:
        return ""

    def timeshift_urls(self, stream_id: int | str, start_dt: datetime,
                       duration_min: int) -> list[str]:
        return []


class M3UClient(OfflineClient):
    """Backed by a plain M3U/M3U8 playlist (a URL or local file) instead of an
    Xtream API. Exposes the same interface as XtreamClient but Live-only -
    M3U lists have no movies/series/EPG API, so those stay empty (the guide
    can still come from the playlist's separate EPG URL). Channels are grouped
    by their ``group-title`` into categories."""

    LOG_NAME = "m3u"

    # A quoted attribute may hold a comma (group-title="News, Sports"); the
    # loose form still reads a line whose quotes do not balance. Possessive
    # (*+): what one part takes no other part takes back - the same match,
    # in linear time on a provider's line of any length (a run of digits
    # with no comma took quadratic time, the whole window waiting).
    _EXTINF = re.compile(
        r'#EXTINF:\s*+-?[\d.]*+(?P<attrs>(?:[^,"]|"[^"]*")*+),(?P<name>.*)')
    _EXTINF_LOOSE = re.compile(r'#EXTINF:-?\d*+\s*+(?P<attrs>[^,]*+),(?P<name>.*)')
    # A failed download is tried again after this long, not on every call.
    RETRY_SECS = 60.0
    # An attribute begins where a word begins: findall never starts again
    # inside a long word that is no attribute.
    _ATTR = re.compile(r'(?<![\w-])([\w-]++)="([^"]*)"')
    #: The groups whose channels the list keeps nowhere - hidden, not locked
    #: (core/source_load.hidden) - or None, every channel kept: make_client
    #: sets it. Such a channel keeps what plays, records and goes back in
    #: time (_slim), by its id: a favourite of it still plays.
    hidden_of: Callable[[str], frozenset[str] | None] | None = None
    #: What a channel of a hidden group keeps (live_url, timeshift_urls).
    _SLIM_KEYS = ("stream_id", "num", "_line", "category_id", "_url", "catchup",
                  "catchup_source", "catchup_id", "tvg_shift", "drm", "clearkey")
    #: The most guides a playlist's own #EXTM3U names that are fetched.
    GUIDES_MAX = 5
    #: The farthest a playlist's tvg-shift moves a channel's guide (hours).
    SHIFT_MAX_H = 24

    def _guide_ok(self, url: str) -> bool:
        """The playlist's own guide address (url-tvg) - and a ClearKey key
        server's - as the app may fetch it itself: from a playlist over the
        network only http(s), and from one on the internet never a host on
        this computer or a link-local one (core/stream_address.py, as for
        its streams). A playlist file on this computer names what it likes,
        as before - but a network share only at home (Windows signs in to
        one: core/stream_address.share_refusal)."""
        if not self.server.lower().startswith(("http://", "https://")):
            return not stream_address.share_refusal(url)
        if not url.lower().startswith(("http://", "https://")):
            return False
        if not stream_address.on_internet(self.server):
            return True
        if stream_address.host_refusal(url, home=not self.home_ok):
            return False
        if not self.home_ok:
            dest_guard.note_outside(url)
        return True

    def __init__(self, url: str, stable: bool = False, map_path: str = "") -> None:
        super().__init__()
        self.server = (url or "").strip()
        #: The source's own option (core/stream_address.HOME_OPTION), set by
        #: make_client: a list on the internet may name devices at home.
        self.home_ok = False
        # core/m3u_ids.py: *stable* - a channel's id made from the channel,
        # else its place in the list (and *map_path* told what each place's
        # stable id is, for the move at the next start).
        self.stable = stable
        self.map_path = map_path
        self._channels: list[dict] = []
        self._by_stream_id: dict[int, dict] = {}
        self._by_line: dict[int, dict] = {}
        # Every group in list order, hidden ones too (live_categories), and
        # the hidden groups whose channels _channels left out.
        self._groups: list[str] = []
        self._groups_dropped: frozenset[str] = frozenset()
        self._guide_keys: frozenset[tuple[str, str]] = frozenset()
        # What the playlist says of each channel beyond its row (headers,
        # keys, a DRM - core/playlist_extras.py), by its stream id; the
        # addresses noted with them (core/stream_extras.py).
        self._extras: dict[int, playlist_extras.Extras] = {}
        self._noted: list[str] = []
        self._loaded = False
        self._stale = False
        self._failed_at = 0.0
        self._load_lock = threading.Lock()
        # Each try to load, counted, with what it failed with: the first
        # login and the first list asked for at once share it.
        self._tries = 0
        self._load_error: Exception | None = None
        self._login_due = True
        # EPG URL advertised by the playlist's #EXTM3U header
        # (url-tvg / x-tvg-url), auto-detected while parsing.
        self.epg_url = ""

    # -- fetch + parse --------------------------------------------------------

    def _fetch(self) -> str:
        url = self.server
        if url.startswith(("http://", "https://")):
            # Nerd's backup addresses are other addresses of the playlist
            # itself: the next one when this one is down.
            r = self.get_from_server("", None, (20, 180), "playlist")
            r.raise_for_status()
            body = r.content
            if body[:2] == b"\x1f\x8b":
                # A playlist sent as a .gz file (not as the transfer's own
                # gzip, which requests unpacks): unpacked, as far as a
                # playlist is read.
                return self._text(self._gunzip(body))
            # UTF-8 first, whatever the server claims: requests falls back to
            # ISO-8859-1 for a text/* type without a charset, which turned
            # every å, ö and ü in a channel name into "Ã¥"-style junk.
            try:
                return body.decode("utf-8-sig")
            except UnicodeDecodeError:
                return r.text           # a declared charset, or a good guess
        if url.startswith("file:"):
            # A dropped file arrives as file:///C:/My%20Lists/tv.m3u - the
            # path has to be unquoted, and on Windows lose its leading slash.
            from urllib.parse import urlparse
            from urllib.request import url2pathname
            url = url2pathname(urlparse(url).path)
        from ..core import picture_files
        from ..core._lazy_requests import LIST_MAX
        with open(url, "rb") as fh:
            # As far as a playlist from the network is read, and no further
            # (a path that is no file - a device - never ends).
            raw = fh.read(LIST_MAX + 1)
        if len(raw) > LIST_MAX:
            raise PlaylistTooLarge("err_m3u_too_large", mb=LIST_MAX >> 20)
        # A playlist file of the person's own may name logos beside it:
        # its folder is one the image loader reads pictures from
        # (core/picture_files.py).
        picture_files.trust_also("playlists", os.path.dirname(os.path.abspath(url)))
        if raw[:2] == b"\x1f\x8b":
            raw = self._gunzip(raw)
        return self._text(raw)

    @staticmethod
    def _text(raw: bytes) -> str:
        try:
            return raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            return raw.decode("cp1252", errors="replace")

    @staticmethod
    def _gunzip(raw: bytes) -> bytes:
        """A gzip file's playlist, unpacked no further than a playlist is
        read (core/_lazy_requests.LIST_MAX)."""
        import zlib
        from ..core._lazy_requests import LIST_MAX
        unpack = zlib.decompressobj(16 + zlib.MAX_WBITS)
        try:
            out = unpack.decompress(raw, LIST_MAX + 1)
        except zlib.error:
            raise LocalizedError("err_m3u_no_channels") from None
        if len(out) > LIST_MAX or unpack.unconsumed_tail:
            raise PlaylistTooLarge("err_m3u_too_large", mb=LIST_MAX >> 20)
        return out

    @staticmethod
    def _says_none(value: str) -> bool:
        """Whether an archive attribute says there is none: 0 or a no."""
        v = value.lower()
        return v in ("no", "none", "false", "off", "disabled") or (
            v.lstrip("-").isdecimal() and (v.startswith("-") or not v.strip("0")))

    def _parse(self, text: str) -> int:
        from .epg import split_guide_urls
        channels: list[dict] = []
        extras: list[playlist_extras.Extras | None] = []
        pending: dict | None = None
        # The lines other players read (headers, keys, a DRM), for the next
        # channel; #EXTGRP's group, for every channel after it that names
        # none; #EXTM3U's tvg-shift, for every channel without its own.
        extra = playlist_extras.Pending()
        group = ""
        shift_all = 0
        guides: list[str] = []
        sid = 0
        for raw in text.splitlines():
            line = raw.strip()
            if not line:
                continue
            if line.startswith("#EXTINF"):
                m = (self._EXTINF.match(line)
                     or self._EXTINF_LOOSE.match(line))
                if not m:
                    pending = None
                    extra.build()               # its lines go with it
                    continue
                attrs = dict(self._ATTR.findall(m.group("attrs")))
                name = (m.group("name").strip()
                        or attrs.get("tvg-name", "")).strip() or "?"
                # Catch-up / archive metadata (IPTV M3U convention): a channel
                # advertises archive via catchup / catchup-source / catchup-days
                # (or the older timeshift / tvg-rec). Keep the raw type+template
                # so timeshift_urls can build the archive URL this provider
                # actually uses, and expose tv_archive(+duration) so the generic
                # timeshift detection lights up just like on Xtream.
                catchup = (attrs.get("catchup")
                           or attrs.get("catchup-type", "")).strip()
                catchup_src = attrs.get("catchup-source", "").strip()
                said = [v for v in ((attrs.get(k) or "").strip()
                                    for k in ("catchup-days", "timeshift", "tvg-rec")) if v]
                days = next((v for v in said if not self._says_none(v)), "")
                # tvg-rec="0" and the like say there is no archive; read as
                # one of no length, it was offered as a day.
                has_archive = (bool(catchup or catchup_src or days)
                               and not self._says_none(catchup) and not (said and not days))
                extra.attrs(attrs)
                pending = {
                    "name": name,
                    "stream_icon": attrs.get("tvg-logo", ""),
                    "epg_channel_id": attrs.get("tvg-id", ""),
                    "category_name": attrs.get("group-title", "").strip(),
                    "catchup": catchup,
                    "catchup_source": catchup_src,
                    "tv_archive": 1 if has_archive else 0,
                    "tv_archive_duration": int(days) if days.isdecimal() and len(days) <= 9 else (
                        7 if has_archive else 0),
                }
                # Preserve regional and language differences for channel
                # grouping, even when two feeds share a name and guide id.
                for tag in ("tvg-language", "tvg-country", "region"):
                    if attrs.get(tag):
                        pending[tag] = attrs[tag]
                if attrs.get("tvg-region") and not pending.get("region"):
                    pending["region"] = attrs["tvg-region"]
                # What a Nerd catch-up template's {catchup-id} stands for.
                cid = attrs.get("catchup-id", "").strip()
                if cid:
                    pending["catchup_id"] = cid
                # The channel's own number (tvg-chno) and how far its guide
                # is moved (tvg-shift, hours).
                chno = attrs.get("tvg-chno", "").strip()
                if chno.isdecimal() and 0 < len(chno) <= 6 and int(chno) > 0:
                    pending["_chno"] = int(chno)
                shift = self._shift_of(attrs.get("tvg-shift"))
                if shift is not None:
                    pending["tvg_shift"] = shift
            elif line.startswith("#EXTM3U"):
                # Header line: many playlists advertise their XMLTV guide here
                # as url-tvg="..." (or x-tvg-url="..."), several parted by
                # commas - each one the app may fetch, GUIDES_MAX at most,
                # fetched and read as one (providers/epg.py).
                hdr = dict(self._ATTR.findall(line))
                url = (hdr.get("url-tvg") or hdr.get("x-tvg-url") or "").strip()
                for one in split_guide_urls(url):
                    if len(guides) < self.GUIDES_MAX and one not in guides and self._guide_ok(one):
                        guides.append(one)
                shift_all = self._shift_of(hdr.get("tvg-shift")) or shift_all
            elif line[:8].upper() == "#EXTGRP:":
                group = line[8:].strip()
            elif extra.line(line):
                continue                       # a header, a key, a DRM
            elif line.startswith("#"):
                continue                       # other directives: ignore
            elif pending is not None or "://" in line[:24]:
                # Kodi's headers after "|" are the channel's, not its address.
                address = extra.address(line)
                if pending is None:
                    # A playlist of bare addresses, one per line, no
                    # #EXTINF: each a channel named from its address.
                    pending = self._bare(address)
                sid += 1
                pending["stream_id"] = sid
                pending["_line"] = sid
                pending["num"] = pending.pop("_chno", sid)
                pending["category_name"] = (pending["category_name"] or group
                                            or "Uncategorized")
                pending["category_id"] = pending["category_name"]
                if shift_all and "tvg_shift" not in pending:
                    pending["tvg_shift"] = shift_all
                # What is no stream whoever lists it (an edit list or a
                # filter graph in the address, core/stream_address.py) is no
                # address: the channel keeps its place and does not play.
                pending["_url"] = stream_address.played(address, False, "m3u")
                got = self._extras_ok(extra.build())
                if got is not None and got.protected:
                    pending["drm"] = got.protected
                elif got is not None and got.clearkey:
                    pending["clearkey"] = 1
                channels.append(pending)
                extras.append(got)
                pending = None
        self.epg_url = " ".join(guides)
        stable = m3u_ids.stable_ids(
            m3u_ids.channel_key(c["epg_channel_id"], c["name"]) for c in channels)
        if self.stable:
            for c, new_id in zip(channels, stable, strict=True):
                c["stream_id"] = new_id
        elif self.map_path and channels:
            m3u_ids.save_map(self.map_path, [
                (c["_line"], new_id, c["name"], c["_url"])
                for c, new_id in zip(channels, stable, strict=True)])
        read = len(channels)
        if channels:
            self._note_extras(channels, extras)
        groups = list(dict.fromkeys(c["category_id"] for c in channels))
        self._guide_keys = guide_keys_of(channels)
        # A hidden group's channels kept nowhere but by their id, with what
        # plays them (core/source_load.py); every one of them indexed.
        drop = self._drop_now() or frozenset()
        records = [self._slim(c) if c["category_id"] in drop else c for c in channels]
        self._channels = [c for c in channels if c["category_id"] not in drop]
        self._groups = groups
        self._groups_dropped = drop
        # Index by stream_id for O(1) lookup - _channel() (and thus stream_url,
        # hit on every zap) would otherwise linear-scan the whole list. Rebuilt
        # here, the only place _channels is (re)assigned, so it can't go stale.
        self._by_stream_id = {c["stream_id"]: c for c in records}
        # The other kind of id still plays its channel: read with stable
        # ids, one by place (kept by an older version on another computer, a
        # tuner's old lineup) the channel at that place; read by place, a
        # stable one that sync brought from a computer that moved already.
        self._by_line = ({c["_line"]: c for c in records} if self.stable else
                         dict(zip(stable, records, strict=True)))
        return read

    def guide_keys(self) -> frozenset[tuple[str, str]] | None:
        """Every channel the playlist lists as the guide finds it, hidden
        groups' too (ListCache.guide_keys) - None before it was read."""
        return self._guide_keys if self._loaded else None

    def _drop_now(self) -> frozenset[str] | None:
        """The groups whose channels the list keeps nowhere now, or None."""
        fn = self.hidden_of
        if fn is None:
            return None
        try:
            got = fn("live")
        except Exception:
            log.debug("m3u: hidden groups not read", exc_info=True)
            return None
        return got if isinstance(got, frozenset) else None

    @classmethod
    def _slim(cls, channel: dict) -> dict:
        """What a channel of a hidden group keeps: what plays it."""
        return {k: channel[k] for k in cls._SLIM_KEYS if k in channel}

    def _keep_shown(self) -> None:
        """The list as the hidden groups are now: a group hidden since let
        go of; one shown again - its channels let go - read once more."""
        drop = self._drop_now()
        if drop is None or not self._loaded:
            return
        if self._groups_dropped - drop:
            self._stale = True
            self._ensure()
            return
        more = drop - self._groups_dropped
        if not more:
            return
        with self._load_lock:
            gone = {id(c): self._slim(c) for c in self._channels if c["category_id"] in more}
            if gone:
                self._channels = [c for c in self._channels if id(c) not in gone]
                self._by_stream_id = {k: gone.get(id(c), c) for k, c in self._by_stream_id.items()}
                self._by_line = {k: gone.get(id(c), c) for k, c in self._by_line.items()}
            self._groups_dropped = self._groups_dropped | more

    @classmethod
    def _shift_of(cls, text: Any) -> int | None:
        """tvg-shift (hours, "+1", "-2.5") as seconds, or None: a number
        within SHIFT_MAX_H, on the quarter hour."""
        t = str(text or "").strip().replace(",", ".")
        if not t or len(t) > 8:
            return None
        try:
            hours = float(t)
        except ValueError:
            return None
        if hours != hours or abs(hours) > cls.SHIFT_MAX_H:
            return None
        seconds = int(round(hours * 4)) * 900
        return seconds or None

    def _extras_ok(self, extras: playlist_extras.Extras | None) -> playlist_extras.Extras | None:
        """A channel's extras as the app may use them: a ClearKey key server
        only where the app may fetch from it (_guide_ok's rule), else none."""
        if extras is None or not extras.license_url or self._guide_ok(extras.license_url):
            return extras
        return dataclasses.replace(extras, license_url="", license_headers=())

    def _note_extras(self, channels: list[dict], extras: list) -> None:
        """Each channel's extras by its stream id, and by its address for
        whoever opens it (core/stream_extras.py) - those of the list before
        forgotten."""
        stream_extras.forget(self._noted)
        found: dict[int, playlist_extras.Extras] = {}
        noted: list[str] = []
        first: dict[str, playlist_extras.Extras] = {}
        shared = 0
        for c, e in zip(channels, extras, strict=True):
            if e is None:
                continue
            found[c["stream_id"]] = e
            url = c.get("_url") or ""
            if url:
                if url in first and first[url] != e:
                    shared += 1
                first.setdefault(url, e)
                stream_extras.note(url, e)
                noted.append(url)
        if shared:
            # Each is told again as its channel is played (make_client's
            # carry) and at its buffer's every connection (dvr_ingest).
            log.info("playlist extras: %d channel(s) share an address with another of other "
                     "headers or keys - each channel's own are used as it opens", shared)
        self._extras = found
        self._noted = noted

    def stream_extras(self, stream_id: int | str) -> playlist_extras.Extras | None:
        """What the playlist says of a channel beyond its row, or None."""
        ch = self._channel(stream_id)
        return self._extras.get(ch["stream_id"]) if ch is not None else None

    @staticmethod
    def _bare(line: str) -> dict:
        """A channel for an address alone on its line: named by the last
        part of its path (no extension), else its host - never its login."""
        from urllib.parse import unquote, urlsplit
        try:
            parts = urlsplit(line)
            leaf = unquote(parts.path.rstrip("/").rsplit("/", 1)[-1])
            name = leaf.rsplit(".", 1)[0] if "." in leaf[1:] else leaf
            name = name.strip() or (parts.hostname or "")
        except ValueError:
            name = ""
        return {"name": name[:120] or "?", "stream_icon": "", "epg_channel_id": "",
                "category_name": "Uncategorized", "catchup": "", "catchup_source": "",
                "tv_archive": 0, "tv_archive_duration": 0}

    def authenticate(self) -> dict:
        # Fetching + parsing the list is this provider's "auth": it proves the
        # URL is reachable and yields at least one channel. The start's login
        # and its first list want it at the same moment: whichever comes
        # second takes what the first one brought, its error too. A login
        # asked for again later downloads the list again.
        tries = self._tries
        with self._load_lock:
            first, self._login_due = self._login_due, False
            if self._tries != tries and self._load_error is not None:
                raise self._load_error
            if (self._loaded and not self._stale
                    and (first or self._tries != tries)):
                return {"user_info": {"auth": 1}}
            self._load()
        return {"user_info": {"auth": 1}}

    def _load(self) -> None:
        """(under _load_lock) The list fetched and parsed, once."""
        try:
            self._load_once()
        except Exception as e:
            self._load_error = e
            self._failed_at = time.monotonic()
            raise
        else:
            self._load_error = None
            self._failed_at = 0.0
        finally:
            self._tries += 1

    def _load_once(self) -> None:
        old = (self._channels, self._by_stream_id, self._by_line, self.epg_url,
               self._groups, self._groups_dropped, self._guide_keys)
        text = self._fetch()
        if not self._parse(text):
            # A refresh that comes back empty keeps the lineup it had (its
            # channels' extras were never forgotten: _note_extras).
            (self._channels, self._by_stream_id, self._by_line, self.epg_url,
             self._groups, self._groups_dropped, self._guide_keys) = old
            raise LocalizedError(self.why_empty(text))
        self._loaded = True
        self._stale = False

    #: What a list with no channel in it is said as (why_empty).
    EMPTY_KEYS = ("err_m3u_empty", "err_m3u_html", "err_m3u_no_channels")

    @staticmethod
    def why_empty(text: str) -> str:
        """Why *text* gave no channel: nothing at all, a web page in its
        place (a login or an error page, a link to the page about the list),
        or a list with no entry that plays."""
        head = text.lstrip("\ufeff \t\r\n")[:4096].lower()
        if not head:
            return "err_m3u_empty"
        if head.startswith(("<!doctype html", "<html", "<head", "<body")) \
                or ("<html" in head and "#extinf" not in head):
            return "err_m3u_html"
        return "err_m3u_no_channels"

    def clear_list_cache(self) -> None:
        # Refresh: download the list again on the next call. The current
        # channels stay served until a new copy has parsed.
        self._stale = True
        self._failed_at = 0.0

    def _ensure(self, refresh: bool = True) -> None:
        """Load the list if there is none; with *refresh* also re-download it
        after clear_list_cache(). URL lookups pass refresh=False: they run on
        the UI thread when something plays, and must never wait on a
        download the category reload is already doing."""
        if self._loaded and (not self._stale or not refresh):
            return
        with self._load_lock:
            if self._loaded and (not self._stale or not refresh):
                return
            if (self._failed_at
                    and time.monotonic() - self._failed_at < self.RETRY_SECS):
                return
            try:
                self._load()
            except Exception as e:
                log.warning("m3u: loading the playlist failed - %s: %s",
                            type(e).__name__, e)

    # -- interface ------------------------------------------------------------

    def live_categories(self) -> list[dict]:
        self._ensure()
        # Each group once, in list order - hidden ones too (Manage categories
        # shows them again), kept as the list was read: looked for in a
        # list, a playlist with a group per channel took time with the
        # square of its length (tests/test_fuzz_m3u.py).
        groups = self._groups
        if stream_extras.hide_protected():
            # A group of protected channels alone goes with them.
            shown = {c["category_id"] for c in self._channels if not c.get("drm")}
            shown |= set(self._groups_dropped or ())
            groups = [g for g in groups if g in shown]
        return [{"category_id": g, "category_name": g} for g in groups]

    def held_live(self) -> list[dict]:
        """The playlist already in memory, even while a refresh is due."""
        hide = stream_extras.hide_protected()
        return [c for c in self._channels if not (hide and c.get("drm"))] if self._loaded else []

    def live_streams(self, category_id: str | None = None) -> list[dict]:
        self._ensure()
        self._keep_shown()
        # A channel only a DRM the app cannot use opens left out where
        # Settings says so (shown with a lock by default) - as it is read,
        # so the switch needs no new download.
        hide = stream_extras.hide_protected()
        return [c for c in self._channels
                if (category_id is None or c["category_id"] == category_id)
                and not (hide and c.get("drm"))]

    @property
    def slow_links(self) -> bool:
        """While the playlist is not in, a play address waits for its
        download: the window asks for one off its thread then
        (MainWindow._links_later), and a recording to come asks as it
        starts. Once it is in, every address answers at once."""
        return not self._loaded

    def link_ready(self, method: str, ident: int | str) -> bool:
        return self._loaded

    def live_url(self, stream_id: int | str, fmt: str = "ts") -> str:
        self._ensure(refresh=False)
        return (self._channel(stream_id) or {}).get("_url", "")

    def _channel(self, stream_id: int | str) -> dict | None:
        try:
            sid = int(stream_id)
        except (TypeError, ValueError):
            return None
        return self._by_stream_id.get(sid) or self._by_line.get(sid)

    def timeshift_urls(self, stream_id: int | str, start_dt: datetime,
                       duration_min: int) -> list[str]:
        """Build catch-up URLs for an M3U channel from its catchup / catchup-
        source tags (the IPTV convention). Handles the common schemes -
        explicit template, ``append``, ``shift`` (utc/lutc) and ``flussonic`` -
        and always adds the utc/lutc and flussonic forms as fallbacks so a
        provider that doesn't spell out a source still gets a fair try."""
        self._ensure(refresh=False)
        ch = self._channel(stream_id)
        if ch is None:
            return []
        base = ch.get("_url", "")
        if not base:
            return []
        start = int(start_dt.timestamp())
        dur = int(duration_min) * 60
        end = start + dur
        now = int(time.time())
        offset = max(0, now - start)
        src = ch.get("catchup_source") or ""

        def subst(t: str) -> str:
            rep = {
                "${start}": str(start), "${end}": str(end),
                "${timestamp}": str(start), "${utc}": str(start),
                "${lutc}": str(now), "${now}": str(now),
                "${duration}": str(dur), "${offset}": str(offset),
                "{utc}": str(start), "{utcend}": str(end),
                "{start}": str(start), "{end}": str(end),
                "{duration}": str(dur), "{offset}": str(offset),
                "{lutc}": str(now),
                "{Y}": start_dt.strftime("%Y"), "{m}": start_dt.strftime("%m"),
                "{d}": start_dt.strftime("%d"), "{H}": start_dt.strftime("%H"),
                "{M}": start_dt.strftime("%M"), "{S}": start_dt.strftime("%S"),
            }
            for k, v in rep.items():
                t = t.replace(k, v)
            return t

        cands: list[str] = []
        if src:
            s = subst(src)
            if s.startswith(("?", "&")):
                if ch.get("catchup") == "append" or s.startswith("&"):
                    from ..core.catchup import template_for
                    url, sep, fragment = base.partition("#")
                    joined = template_for(url, s, "append")
                    if joined:
                        cands.append(joined + sep + fragment)
                else:
                    cands.append(base.split("?")[0] + s)
            elif "://" in s:
                cands.append(s)
            else:
                cands.append(base.rstrip("/") + "/" + s.lstrip("/"))
        # shift / utc query form (also a generic fallback).
        sep = "&" if "?" in base else "?"
        cands.append(f"{base}{sep}utc={start}&lutc={now}")
        # flussonic path forms.
        m = re.match(r"(?P<pre>.*/)[^/]+\.(?P<ext>m3u8|ts)(?P<qs>\?.*)?$", base)
        if m:
            pre, ext, qs = m.group("pre"), m.group("ext"), m.group("qs") or ""
            cands.append(f"{pre}timeshift_abs-{start}.{ext}{qs}")
            cands.append(f"{pre}index-{start}-{dur}.{ext}{qs}")
        seen: set[str] = set()
        out: list[str] = []
        for u in cands:
            if u and u not in seen:
                seen.add(u)
                out.append(u)
        return out


def _list_cache_path(playlist: dict) -> str | None:
    """Where a playlist's lists are kept on disk, or None without an id."""
    pid = (playlist or {}).get("id")
    if not pid:
        return None
    from ..core.source_files import file_part, private_dir
    from .epg import _epg_cache_dir
    try:
        d = _epg_cache_dir()
        private_dir(str(d))
        return str(d / f"lists_{file_part(pid)}.json")
    except Exception:
        return None


# Boxes and servers on the home network (providers/boxes.py): an address,
# an optional login, and their own options under "options".
BOX_KINDS = ("enigma2", "tvheadend", "hdhomerun", "vdr", "dvbviewer", "nextpvr", "mythtv", "satip")


def make_box_client(playlist: dict):
    """The client for a box on the home network (kind in BOX_KINDS)."""
    kind = playlist.get("kind")
    args = (playlist.get("server", ""), playlist.get("username", ""),
            playlist.get("password", ""), playlist.get("options") or {})
    # Imported here, like stalker.py: they build on this module.
    if kind == "enigma2":
        from .enigma2 import Enigma2Client
        return Enigma2Client(*args)
    if kind == "tvheadend":
        from .tvheadend import TvheadendClient
        return TvheadendClient(*args)
    if kind == "vdr":
        from .vdr import VdrClient
        return VdrClient(*args)
    if kind == "dvbviewer":
        from .dvbviewer import DVBViewerClient
        return DVBViewerClient(*args)
    if kind == "nextpvr":
        from .nextpvr import NextPVRClient
        return NextPVRClient(*args)
    if kind == "mythtv":
        from .mythtv import MythTVClient
        return MythTVClient(*args)
    if kind == "satip":
        from .satip import SatIPClient
        return SatIPClient(*args)
    if kind == "dvb":
        from .dvb import DvbClient
        return DvbClient(*args)
    from .hdhomerun import HDHomeRunClient
    return HDHomeRunClient(*args)


# Media servers (providers/mediaserver.py): an address and the token the
# sign-in left ("token"; never a password), their ids under "options".
MEDIA_KINDS = ("jellyfin", "emby", "plex")


def make_media_client(playlist: dict):
    """The client for a media server (kind in MEDIA_KINDS)."""
    kind = playlist.get("kind")
    options = dict(playlist.get("options") or {})
    for key in ("user_id", "server_id", "connections"):
        # The source form's Test hands them over beside the options.
        if not options.get(key) and playlist.get(key):
            options[key] = playlist[key]
    server, token = str(playlist.get("server") or ""), str(playlist.get("token") or "")
    account = str(playlist.get("username") or "")
    if kind == "plex":
        from .plex import PlexClient
        return PlexClient(server, token, str(options.get("server_id") or ""), account, options)
    from .jellyfin import EmbyClient, JellyfinClient
    cls = EmbyClient if kind == "emby" else JellyfinClient
    return cls(server, token, str(options.get("user_id") or ""), account, options)


def make_client(playlist: dict):
    """The client for *playlist* (see _make_client), with the Nerd page's
    user agent, headers and proxy on its session - and the source's own
    route (core/net_route.py: own DNS, IP version, a pinned certificate)
    under it, which its guide download takes too (client.net_route)."""
    client = _make_client(playlist)
    _note_own_names(playlist or {})
    from ..core import nerd, net_route
    source = dict((playlist or {}).get("options") or {},
                  _kind=(playlist or {}).get("kind") or "xtream",
                  _server=str((playlist or {}).get("server") or ""))
    route = net_route.route_for(source)
    # Nerd as it is now, whenever the session is made (Mirrored.session).
    profile = nerd.current()

    def setup(session: Any) -> None:
        # A source's lists and playlists are the largest answers there are:
        # their own ceiling, above any real one (core/_lazy_requests.py).
        from ..core._lazy_requests import LIST_MAX
        session.max_response = LIST_MAX
        profile.apply_session(session, source)
        if route.active:
            from ..core import net_adapter
            net_adapter.mount(session, route)

    later = getattr(client, "on_session", None)
    if callable(later):
        later(setup)
    elif getattr(client, "session", None) is not None:
        setup(client.session)
    try:
        client.net_route = route
    except AttributeError:
        pass
    _use_mirrors(client, playlist or {})
    _nerd_lists(client, source, (playlist or {}).get("id"))
    _no_category(client, playlist or {})
    _load_spar(client, playlist or {})
    _keep_shown(client, playlist or {})
    _guide_by_hand(client, str((playlist or {}).get("id") or ""))
    return client


def _guide_by_hand(client, pid: str) -> None:
    """The guide channels kept for the source's channels - a match kept
    (for everyone) and Nerd's chosen by hand (core/nerd_lists.guide_map) -
    counted among the source's own: the guide keeps them."""
    from ..core import nerd_lists
    keys = getattr(client, "guide_keys", None)
    if not pid or not callable(keys):
        return

    def with_mapped() -> frozenset[tuple[str, str]] | None:
        got = keys()
        if got is None:
            return None
        mapped = nerd_lists.guide_map(pid)
        if mapped:
            got = got | frozenset((str(v).strip().lower(), "") for v in mapped.values() if v)
        return got
    client.guide_keys = with_mapped


def _keep_shown(client, playlist: dict) -> None:
    """The rows of the source's hidden categories kept nowhere by *client*
    (core/source_load.hidden): its lists read as before, those rows left out
    of memory as they arrive."""
    from functools import partial
    pid = str(playlist.get("id") or "")
    if pid and hasattr(client, "hidden_of"):
        client.hidden_of = partial(source_load.hidden, pid)
    if pid and hasattr(client, "locked_of"):
        client.locked_of = partial(source_load.locked, pid)


#: Each catalogue's categories and its rows, by the calls that answer them.
_CATALOGUES = (("live", "live_categories", "live_streams"),
               ("vod", "vod_categories", "vod_streams"),
               ("series", "series_categories", "series_list"))


def _no_category(client, playlist: dict) -> None:
    """The rows the source lists under no category answered as a category
    of their own (core/source_load.NO_CATEGORY, #62): asked for, the whole
    list's rows of none - the provider is never asked for an id it does not
    have; a whole list read, whether it held any noted (for the window,
    ``no_category_found``; for every client of the source, source_load.saw);
    the categories with it at their end while the source has such rows or
    its category settings name it (source_load.listed) - its name in the
    language of the moment. Inside _load_spar: a kind not loaded answers
    nothing still."""
    pid = str(playlist.get("id") or "")
    found: dict[str, bool] = {}

    def rows_of(mode: str, rows: Callable[..., Any]) -> Callable[..., Any]:
        def call(category_id: Any = None, *a: Any, **k: Any) -> Any:
            if category_id is not None and str(category_id) == source_load.NO_CATEGORY:
                got = rows(None, *a, **k)
                return [r for r in got or [] if source_load.no_category(r)]
            got = rows(category_id, *a, **k)
            if category_id is None and isinstance(got, list):
                seen = any(source_load.no_category(r) for r in got)
                found[mode] = seen
                source_load.saw(pid, mode, seen)
            return got
        return call

    def cats_of(mode: str, cats: Callable[..., Any]) -> Callable[..., Any]:
        def call(*a: Any, **k: Any) -> Any:
            got = cats(*a, **k)
            if not isinstance(got, list):
                return got
            if not (found.get(mode) or (pid and source_load.listed(pid, mode))):
                return got
            if any(isinstance(c, dict) and str(c.get("category_id")) == source_load.NO_CATEGORY
                   for c in got):
                return got
            return [*got, {"category_id": source_load.NO_CATEGORY,
                           "category_name": tr("cat_uncategorized")}]
        return call

    for mode, cats_name, rows_name in _CATALOGUES:
        cats, rows = getattr(client, cats_name, None), getattr(client, rows_name, None)
        if not (callable(cats) and callable(rows)):
            continue
        try:
            setattr(client, rows_name, rows_of(mode, rows))
            setattr(client, cats_name, cats_of(mode, cats))
        except AttributeError:
            return
    try:
        client.no_category_found = found.get
    except AttributeError:
        pass


#: What a client answers for each kind of list (core/source_load.py): the
#: calls that ask the provider for that kind, and what each says for none.
_UNLOADED: dict[str, tuple[tuple[str, Any], ...]] = {
    "live": (("live_categories", list), ("live_streams", list), ("held_live", list),
             ("short_epg", list), ("epg_table", list), ("archive_table", list)),
    "vod": (("vod_categories", list), ("vod_streams", list), ("vod_info", dict),
            ("held_vod", type(None))),
    "series": (("series_categories", list), ("series_list", list), ("series_info", dict),
               ("held_series", type(None))),
}


def _load_spar(client, playlist: dict) -> None:
    """The kinds the source does not load (core/source_load.py) answered
    with nothing on *client*, outermost - after every other wrapper, so
    whoever asks, nothing of them is asked of the provider. Without Live TV
    there is no guide either: ``load_off`` says it (providers/epg.py)."""
    from ..core import source_load
    off = source_load.of_playlist(playlist)
    try:
        client.load_off = off
    except AttributeError:
        return
    if not off:
        return

    def nothing(make):
        def call(*_a: Any, **_k: Any) -> Any:
            return make()
        return call

    for kind in off:
        for name, make in _UNLOADED[kind]:
            if callable(getattr(client, name, None)):
                setattr(client, name, nothing(make))
    if source_load.LIVE in off and callable(getattr(client, "xmltv", None)):
        def xmltv(*_a: Any, **_k: Any) -> bytes:
            raise RuntimeError("Live TV is not loaded for this source")
        client.xmltv = xmltv
    loaded = getattr(client, "loaded", None)
    if callable(loaded):
        # A portal's lists as fetched before (the search across sources).
        def loaded_kept(kind: str) -> tuple[list[dict], list[dict], bool]:
            if kind in off:
                return [], [], True
            return loaded(kind)
        client.loaded = loaded_kept


def _note_own_names(playlist: dict) -> None:
    """The names the person gave this source - its own server, its guide's
    address and its backup addresses - as theirs (dest_guard.note_own): a
    server at home by its public name stays reachable, its pictures too."""
    options = playlist.get("options") or {}
    kind = str(playlist.get("kind") or "xtream")
    # A DVB tuner's "server" is no host: the device on this computer.
    for key in ("url", "epg_url", "portal") if kind == "dvb" else ("server", "url", "epg_url", "portal"):
        value = playlist.get(key)
        if isinstance(value, str) and value.strip():
            dest_guard.note_own(value.strip())
    if kind in mirrors.KINDS and options.get(mirrors.KEY):
        try:
            for address in mirrors.parse(options.get(mirrors.KEY), kind):
                dest_guard.note_own(address)
        except Exception:
            pass


def _use_mirrors(client, playlist: dict) -> None:
    """Nerd: the source's backup addresses on its client, starting from the
    one that answered last time (core/mirrors.py) - nothing while Nerd is
    off or the source has none."""
    use = getattr(client, "use_mirrors", None)
    kind = playlist.get("kind") or "xtream"
    primary = str(getattr(client, "server", "") or "")
    if use is None or not primary.startswith(("http://", "https://")):
        return
    found = mirrors.addresses(primary, playlist.get("options") or {}, kind)
    if len(found) < 2:
        return
    from ..core import nerd
    pid = str(playlist.get("id") or "")
    settings: Any = nerd.current().s

    def remember(address: str) -> None:
        # Told on whichever thread got the answer (the lists, the guide,
        # the player's probe): the setting is written on the window's.
        from ..core.workers import on_gui_thread
        on_gui_thread(mirrors.remember, settings, pid, address)
    use(mirrors.Picker(found, mirrors.remembered(settings, pid), remember, name=kind))


def _nerd_lists(client, source: dict, pid: str | None) -> None:
    """Channel lists through Nerd's picons and guide mapping, play
    addresses through the source's rewrite rules (core/url_rewrite.py) and
    then udpxy (core/nerd_lists.py) - each a no-op while Nerd is off or the
    setting is empty. Every address the window plays, records, casts or
    shares comes from these calls."""
    from ..core import nerd_lists
    from ..core.url_rewrite import rewrite
    streams, url = client.live_streams, client.live_url
    kind = str(source.get("_kind") or "xtream")
    server = str(source.get("_server") or "")
    remote = _is_remote(kind, server)
    internet = remote and _on_internet(kind, server, source)
    # A source on the internet never sends the app to a device at home -
    # unless the person said this one's list is their own (its option).
    home_ok = stream_address.home_allowed(source)
    if hasattr(client, "home_ok"):
        client.home_ok = home_ok

    def theirs(address: Any) -> str:
        """*address* as the source's own word may be played: what a stream
        can be from where the source is (core/stream_address.py) - a DVB
        tuner's, only its own channels' (core/dvb_tuner.py)."""
        if kind == "dvb":
            from ..core.dvb_tuner import where
            return str(address) if where(str(address or "")) is not None else ""
        return stream_address.played(address, remote, kind, internet=internet, home_ok=home_ok)

    persons, paths = _rule_hosts(source)

    def theirs_place(out: str) -> bool:
        """Whether *out* goes where a replace text of the person's sends it:
        a media protocol, every reading of its host and its port one they
        typed (the scheme too where they typed it)."""
        scheme = stream_address.scheme_of(out)
        port = _port_of(out)
        hosts = stream_address.hosts_of(out)
        if scheme not in stream_address.MEDIA or port is None or not hosts:
            return False
        return all(any(h == host and port == p and s in ("", scheme) for s, host, p in persons)
                   for h in hosts)

    def persons_own(raw: str, out: str) -> bool:
        """Whether a rule replaced where *raw* goes by the person's own:
        *out* where a replace text of theirs sends it (theirs_place), its
        scheme and host another than *raw*'s - or a path that begins as a
        replace text does - a provider's acestream:// on the engine here, a
        copy on their disk. The source's host then never reaches the
        player."""
        scheme = stream_address.scheme_of(out)
        if not scheme:
            return any(out.startswith(p) for p in paths)
        return theirs_place(out) and (scheme, stream_address.hosts_of(out)) != (
            stream_address.scheme_of(raw), stream_address.hosts_of(raw))

    def handed(raw: Any, udpxy: bool = False) -> Any:
        """What is played for the address the source gave: through the
        person's rewrite rules (and udpxy), and only what a stream can be
        (core/stream_address.py) - the source says what goes to the player,
        the recorder and a cast. The source's word is judged as the
        source's, from the internet as such, always - a rule that changes a
        character never makes it a playlist file's. What a rule made of it
        is judged at the source's level too, but for a host the person
        typed into a rule's replace text (their own proxy or relay at home):
        their word, judged as the home network's (_rule_hosts). Their udpxy
        in front of a multicast group is a stream of the home network's."""
        if not raw:
            return raw
        out = rewrite(raw, source)
        ruled = out != raw
        if udpxy:
            out = nerd_lists.udpxy_url(out, source)
        if ruled and persons_own(raw, out):
            if stream_address.scheme_of(out):
                return stream_address.played(out, remote, kind, home_ok=home_ok)
            return stream_address.played(out, False, kind, listed=False)
        if not theirs(raw):
            return ""
        if not ruled:
            return stream_address.played(out, remote, kind)
        level = internet
        if internet and stream_address.refused_hosts(out, home=not home_ok) and theirs_place(out):
            level = False
        return stream_address.played(out, remote, kind, internet=level, home_ok=home_ok)

    extras_of = getattr(client, "stream_extras", None)

    def carry(stream_id: int | str, out: Any) -> Any:
        """*out* - what a channel's address became through the rules -
        opened with what the playlist said of that channel too
        (core/stream_extras.py: its headers, its keys)."""
        if out and callable(extras_of):
            got = extras_of(stream_id)
            if got:
                stream_extras.note(out, got)
        return out

    def live_streams(category_id: str | None = None) -> list[dict]:
        return nerd_lists.decorate(streams(category_id), source, pid)

    def live_url(stream_id: int | str, fmt: str = "ts") -> str:
        return carry(stream_id, handed(url(stream_id, fmt), udpxy=True))

    client.live_streams = live_streams
    client.live_url = live_url
    vod, episode, archive, copy = (getattr(client, n, None)
                                   for n in ("vod_url", "episode_url", "timeshift_urls", "copy_url"))
    if copy is not None:
        def copy_url(stream_id: int | str) -> str:
            return carry(stream_id, handed(copy(stream_id), udpxy=True))
        client.copy_url = copy_url
    if vod is not None:
        def vod_url(stream_id: int | str, ext: str | None = None) -> str:
            return handed(vod(stream_id, ext))
        client.vod_url = vod_url
    if episode is not None:
        def episode_url(episode_id: int | str, ext: str | None = None) -> str:
            return handed(episode(episode_id, ext))
        client.episode_url = episode_url
    if archive is not None:
        def timeshift_urls(stream_id: int | str, start_dt: datetime,
                           duration_min: int) -> list[str]:
            urls = archive(stream_id, start_dt, duration_min)
            if not urls:
                return urls
            return [carry(stream_id, u) for u in map(handed, urls) if u]
        client.timeshift_urls = timeshift_urls
    link = getattr(client, "archive_link", None)
    if link is not None:
        def archive_link(stream_id: int | str, start: float,
                         stop: float | None = None) -> dict | None:
            # A portal's archive by programme: its link is the portal's word
            # too (not rewritten: it was never one of the source's lists').
            got = link(stream_id, start, stop)
            if got is not None and not theirs(got.get("url")):
                return None
            return got
        client.archive_link = archive_link
    # A whole address the source gave outside these calls (a channel's own
    # catch-up address, ui/mw_timeshift.py): judged as these are.
    client.played_from_source = theirs
    if internet:
        _keep_pictures(client, home=not home_ok)


#: The port an address goes to when it names none, by its scheme.
_SCHEME_PORTS = {"http": 80, "https": 443, "rtsp": 554, "rtsps": 322, "rtmp": 1935, "rtmps": 443,
                 "rtmpt": 80, "rtmpts": 443, "mms": 1755, "mmst": 1755, "mmsh": 80, "mmshttp": 80}


def _port_of(url: str) -> int | None:
    """The port *url* goes to - named, or its scheme's own - None when it
    cannot be read or the scheme has no port of its own."""
    from urllib.parse import urlsplit
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    return port if port is not None else _SCHEME_PORTS.get(parts.scheme.lower())


def _rule_hosts(source: dict) -> tuple[set[tuple[str, str, int]], list[str]]:
    """What the person typed into their own rewrite rules' replace text:
    where a replace text sends an address - (its scheme, "" when it names
    none; its host, lower case, no trailing dot; its port) - only when the
    text fixed the port too, by naming it or its scheme (their proxy,
    their relay, the engine here: http://192.168.1.5:8000/, 10.0.0.7:8000);
    a bare host hands on whatever port and protocol the source wrote and is
    no place of theirs. And a replace text that is a path (a folder of
    theirs). In a regular expression only what comes before its first group
    (\\1): a group's text is the source's. What a rule sends there is their
    word, not the source's."""
    from urllib.parse import urlsplit

    from ..core.url_rewrite import rules_of
    places: set[tuple[str, str, int]] = set()
    paths: list[str] = []
    for rule in rules_of(source):
        text = rule.replace.strip()
        whole = not (rule.regex and "\\" in text)
        if rule.regex:
            text = text.split("\\", 1)[0]
        if not text:
            continue
        if text.startswith(("/", "\\", "~")) or re.match(r"[A-Za-z]:[\\/]", text):
            paths.append(text)
            continue
        scheme, sep, rest = text.partition("://")
        if not whole and not any(c in rest if sep else c in text for c in "/?#"):
            continue                # the host or port may go on in a group's text
        try:
            parts = urlsplit(text) if sep else urlsplit("http://" + text)
            host, port = (parts.hostname or "").lower().rstrip("."), parts.port
        except ValueError:
            continue
        if not host or (not sep and not (_is_ip(host) or ("." in host and not host.startswith(".")))):
            continue                # ".m3u8", "https:" - no host the person named
        if port is None and sep:
            port = _SCHEME_PORTS.get(scheme.lower())
        if port is None:
            continue                # a bare host: the port is the source's
        places.add((scheme.lower() if sep else "", host, port))
    return places, paths


def _is_ip(host: str) -> bool:
    import ipaddress
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        return False


def _is_remote(kind: str, server: str) -> bool:
    """Whether a source's addresses come over the network: every kind but a
    playlist file and a DVB tuner on this computer (core/stream_address.py)."""
    if kind == "dvb":
        return False
    return kind != "m3u" or server.strip().lower().startswith(("http://", "https://"))


#: Where a row or an info answer names a picture the lists fetch: a logo, a
#: poster, a backdrop, a still - by the app's own names for them and the
#: panels' and portals' that come through as they are.
PICTURE_KEYS = frozenset((
    "stream_icon", "cover", "cover_big", "movie_image", "backdrop_path", "backdrop",
    "screenshot_uri", "poster", "poster_path", "poster_url", "logo", "icon", "icon_url",
    "thumb", "image", "still", "still_path", "profile_path"))
#: The calls whose answers carry a source's pictures.
_PICTURE_CALLS = ("live_streams", "vod_streams", "series_list", "series_info", "vod_info",
                  "held_series", "held_vod", "resume_items")
#: How deep an info answer is looked through (a series: its episodes by
#: season, each with its info).
_PICTURE_DEPTH = 6


def _picture_kept(value: Any, home: bool = False) -> Any:
    """*value* (an address or a list of them) without what names this
    computer or a link-local host - with *home*, a device at home too
    (core/stream_address.picture_refusal). With *home* each picture kept
    is noted as an internet source's (dest_guard.note_outside): its public
    name may not lead to the home network when the app fetches it."""
    if isinstance(value, str):
        if value and stream_address.picture_refusal(value, home):
            return ""
        if home and value:
            dest_guard.note_outside(value)
        return value
    if isinstance(value, list):
        kept = [v for v in value if not (isinstance(v, str) and v
                                         and stream_address.picture_refusal(v, home))]
        if home:
            for v in kept:
                if isinstance(v, str) and v:
                    dest_guard.note_outside(v)
        return kept if len(kept) != len(value) else value
    return value


def _row_pictures(row: dict, home: bool = False) -> None:
    for key in row.keys() & PICTURE_KEYS:
        value = row[key]
        kept = _picture_kept(value, home)
        if kept is not value:
            row[key] = kept


def _deep_pictures(found: Any, depth: int = 0, home: bool = False) -> None:
    """An info answer's pictures, at any depth (a series' seasons and its
    episodes' own)."""
    if depth > _PICTURE_DEPTH:
        return
    if isinstance(found, dict):
        _row_pictures(found, home)
        found = found.values()
    elif not isinstance(found, (list, tuple)):
        return
    for value in found:
        if isinstance(value, (dict, list, tuple)):
            _deep_pictures(value, depth + 1, home)


def _pictures_kept(found: Any, home: bool = False) -> Any:
    """*found* - a list of rows, an info answer - with every picture a
    source on the internet named on this computer or a link-local host
    taken out, in place: the app itself fetches a row's pictures, and such
    an address had it send requests to this computer's or the cloud's
    services. With *home* a device of the home network's too (a source the
    person did not let in there). A list's rows are looked at for their own
    pictures; an info answer through and through."""
    if isinstance(found, dict):
        _deep_pictures(found, 0, home)
    elif isinstance(found, (list, tuple)):
        for item in found:
            if isinstance(item, dict):
                _row_pictures(item, home)
            elif isinstance(item, (list, tuple)):
                _pictures_kept(item, home)
    return found


def _picture_call(call: Any, home: bool = False) -> Any:
    """*call* with what it answers through _pictures_kept - a list the
    source's cache hands out again as it was looked at once. A list the
    cache keeps (Rows) is remembered weakly: it goes once the cache let it
    go, and the next one - read back from the disk, unlooked at - is looked
    at again."""
    last: dict[Any, Callable[[], Any]] = {}

    def kept(*args: Any, **kwargs: Any) -> Any:
        got = call(*args, **kwargs)
        key: Any = (args, tuple(sorted(kwargs.items())))
        try:
            seen = last.get(key)
        except TypeError:
            key = seen = None
        if got is not None and seen is not None and seen() is got:
            return got
        _pictures_kept(got, home)
        if key is not None:
            if len(last) >= 64:
                last.clear()
            try:
                last[key] = weakref.ref(got)
            except TypeError:
                last[key] = _strongly(got)
        return got
    return kept


def _strongly(value: Any) -> Callable[[], Any]:
    """*value* behind a call, as a weak reference to it would be."""
    return lambda: value


def _keep_pictures(client: Any, home: bool = False) -> None:
    """A source on the internet's lists and pages handed out with their
    pictures through _pictures_kept (*home*: a device at home's too)."""
    for name in _PICTURE_CALLS:
        call = getattr(client, name, None)
        if call is not None:
            setattr(client, name, _picture_call(call, home))


def _on_internet(kind: str, server: str, options: dict) -> bool:
    """Whether a source is on the internet (core/stream_address.on_internet):
    its own address, or one of the backup addresses its lists may come from
    instead (core/mirrors.py) - a source is the home network's only when
    every address it is read from is."""
    found = [server]
    if kind in mirrors.KINDS and options.get(mirrors.KEY):
        try:
            found += mirrors.parse(options.get(mirrors.KEY), kind)
        except Exception:
            return True
    return any(stream_address.on_internet(a) for a in found)


def _make_client(playlist: dict):
    """Build the right provider client for a stored playlist: an M3U-backed
    client when kind == 'm3u', a box on the home network for the kinds in
    BOX_KINDS, a media server for those in MEDIA_KINDS, a Stalker / Ministra
    portal client when kind == 'stalker',
    otherwise the Xtream API client (the API clients with a
    per-playlist on-disk list cache so a down provider still shows the last
    known lineup)."""
    kind = (playlist or {}).get("kind")
    if kind == "m3u":
        pid = str(playlist.get("id") or "")
        stable = m3u_ids.is_stable(pid)
        cache = _list_cache_path(playlist) if pid and not stable else None
        return M3UClient(playlist.get("server", ""), stable=stable,
                         map_path=m3u_ids.map_path(os.path.dirname(cache), pid)
                         if cache else "")
    if kind in BOX_KINDS or kind == "dvb":
        return make_box_client(playlist)
    if kind in MEDIA_KINDS:
        return make_media_client(playlist)
    if kind == "stalker":
        # Imported here: stalker.py builds on this module, and a playlist
        # of another kind never needs it.
        from .stalker import StalkerClient
        return StalkerClient(playlist.get("server", ""),
                             playlist.get("mac", ""),
                             cache_path=_list_cache_path(playlist))
    return XtreamClient(playlist["server"], playlist["username"],
                        playlist["password"],
                        cache_path=_list_cache_path(playlist))


def __getattr__(name: str) -> Any:
    """``DemoClient`` lives in providers/demo.py (it builds on this module);
    still importable from here."""
    if name == "DemoClient":
        from .demo import DemoClient
        return DemoClient
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


#: The pages of an Xtream panel a provider's link names (parse_xtream_url).
_XTREAM_ENDPOINTS = frozenset(("get.php", "player_api.php", "panel_api.php", "xmltv.php"))


def parse_xtream_url(text: str) -> tuple[str, str, str] | None:
    """Pull ``(server, username, password)`` out of a pasted Xtream link.

    Many providers hand out a single ready-made URL rather than three separate
    fields, e.g. ``http://host:port/get.php?username=U&password=P&type=m3u_plus``
    or the API form ``http://host:port/player_api.php?username=U&password=P``.
    Some instead give a direct stream path ``http://host:port/live/U/P/1.ts``
    (or ``/U/P/1.ts``). This teases the three parts out of any of those so the
    onboarding/playlist form can be filled from a single paste, while manual
    server/username/password entry keeps working untouched.

    ``server`` is normalised to ``scheme://host[:port]`` (no trailing path or
    query) - with the path a panel sits under kept when the link names its
    get.php there (``http://host/iptv/get.php?...``: ``http://host/iptv``).
    Returns ``None`` when *text* isn't a URL carrying credentials, so
    the caller can leave a plain hostname or a half-typed value alone.
    """
    from urllib.parse import parse_qs, urlparse

    s = (text or "").strip()
    if not s or "://" not in s:
        return None
    try:
        u = urlparse(s)
    except ValueError:
        return None
    if not u.scheme or not u.netloc:
        return None
    server = f"{u.scheme}://{u.netloc}"

    # Preferred form: credentials in the query string (get.php / player_api.php
    # and most panel exports). parse_qs lower-cases nothing, so accept the exact
    # Xtream keys.
    q = parse_qs(u.query)
    user = (q.get("username") or [""])[0].strip()
    pw = (q.get("password") or [""])[0].strip()
    if user and pw:
        # A panel under a path of its own (http://host/iptv/get.php?...):
        # its API is beside get.php there, not at the host's root.
        head, _, leaf = u.path.rpartition("/")
        if leaf.lower() in _XTREAM_ENDPOINTS and head.strip("/"):
            server += "/" + head.strip("/")
        return server, user, pw

    # Fallback: path-based stream URLs embed the credentials as the first two
    # path segments — /live/USER/PASS/ID.ext, /movie/..., /series/..., the
    # timeshift form /timeshift/USER/PASS/DURATION/START/ID.ext, or the bare
    # /USER/PASS/ID. What makes it a STREAM url is the numeric stream id at
    # the end; without one, any two-segment path read as credentials - an M3U
    # served at http://host:9191/output/m3u (Dispatcharr and friends) became
    # Xtream user "output", password "m3u", and the form flipped to Xtream
    # the moment the link was pasted (issue #17). A path ending in
    # .m3u/.m3u8 is a plain playlist, not an Xtream stream.
    if u.path.lower().endswith((".m3u", ".m3u8")):
        return None
    parts = [p for p in u.path.split("/") if p]
    if parts and parts[0] in ("live", "movie", "series", "timeshift"):
        parts = parts[1:]
    if (len(parts) >= 3 and parts[0] and parts[1]
            and re.fullmatch(r"\d+(\.[A-Za-z0-9]{1,5})?", parts[-1])):
        # As the panel wrote them into its address: a login with a space or
        # an "@" in it comes percent-encoded (pa%20ss is "pa ss").
        from urllib.parse import unquote
        return server, unquote(parts[0]), unquote(parts[1])
    return None


PLAYLIST_FILE_EXTS = (".m3u", ".m3u8")


def dropped_playlist(sources: list[str]) -> tuple[str, str, str, str] | None:
    """What a drop on the window adds as a playlist, if anything.

    *sources* are the dropped local paths and link addresses. A local
    .m3u/.m3u8 file is an M3U playlist; a link is classified exactly like a
    pasted one (see detect_provider_link). Returns the first that
    qualifies, as ``(kind, server, username, password)``."""
    for src in sources:
        s = (src or "").strip()
        if not s:
            continue
        if "://" not in s:
            if s.lower().endswith(PLAYLIST_FILE_EXTS):
                return ("m3u", s, "", "")
            continue
        if s.lower().startswith(("http://", "https://")):
            found = detect_provider_link(s)
            if found is not None:
                return found
    return None


def detect_provider_link(text: str) -> tuple[str, str, str, str] | None:
    """Classify a pasted provider link for the onboarding/playlist form.

    Returns ``(kind, server, username, password)`` where *kind* is:

    * ``"xtream"`` — the link carried credentials (``get.php`` / ``player_api``
      / a direct stream URL). Xtream is always preferred over M3U because the
      API also serves movies, series and EPG, so even a ``get.php`` *M3U*
      export URL configures an Xtream provider (same host/user/pass drive
      ``player_api.php``). ``username``/``password`` are filled.
    * ``"m3u"`` — a plain playlist URL with no credentials (path ends in
      ``.m3u``/``.m3u8`` or a ``type=m3u`` query). ``username``/``password``
      are empty.
    * ``"stalker"`` — a Stalker / Ministra portal's address (``/c/``,
      ``/stalker_portal/...``, ``portal.php``, ``server/load.php``, from the
      server's root), also within a paste that says more ("Portal: ... MAC:
      ..."); with a MAC in the paste, the server's bare address too, or a
      folder of its own before those (``/portal/c/``). The MAC that came
      with it is ``mac_in``'s to find. ``username``/``password`` are empty.

    Returns ``None`` when *text* isn't a recognisable link (a bare hostname or
    half-typed value), so manually typed server/username/password entry is
    never disturbed.
    """
    s = (text or "").strip()
    local = _playlist_file(s)
    if local:
        return "m3u", local, "", ""
    if "://" not in s:
        return None
    got = _detect_provider_link_once(s)
    if got is not None and _sane_link_netloc(got[1]):
        return got
    portal = _portal_link(s)
    if portal:
        return "stalker", portal, "", ""
    # Pasting a link into a server field that already held text concatenates
    # the old content and the link ("http://old-hosthttp://real-host/get.php?
    # ...", or "my creds: http://real-host/..."), which either "parses" into a
    # garbage host or not at all. The pasted link is the LAST url-shaped run
    # in the text - retry from there (unless that IS the whole text, already
    # tried above), so the paste still auto-fills and the clean server
    # replaces the garbage.
    starts = [m.start() for m in re.finditer(r"https?://", s, re.IGNORECASE)]
    if starts and starts[-1] > 0:
        got = _detect_provider_link_once(s[starts[-1]:])
        if got is not None and _sane_link_netloc(got[1]):
            return got
    return None


def _playlist_file(s: str) -> str:
    """*s* when it names a playlist file on this computer - a path from its
    root (``/home/me/tv.m3u``, ``C:\\Lists\\tv.m3u8``) or a ``file:``
    address of one - else ""."""
    low = s.lower()
    if not low.endswith(PLAYLIST_FILE_EXTS) or "\n" in s:
        return ""
    if low.startswith("file:"):
        return s
    if s.startswith("/") or re.match(r"[A-Za-z]:[\\/]", s) or s.startswith("\\\\"):
        return s
    return ""


def _detect_provider_link_once(s: str) -> tuple[str, str, str, str] | None:
    """One classification pass over exactly the given text (no substring
    rescue) - see detect_provider_link for the semantics."""
    parsed = parse_xtream_url(s)
    if parsed:
        return ("xtream", *parsed)
    from urllib.parse import urlparse

    try:
        u = urlparse(s)
    except ValueError:
        return None
    if u.scheme and u.netloc and (
            u.path.lower().endswith((".m3u", ".m3u8"))
            or "type=m3u" in u.query.lower()):
        return "m3u", s, "", ""
    return None


#: How much of a paste the link and MAC are looked for in: a provider's
#: message, not a book.
PASTE_MAX = 4096
_LINK_RUN = re.compile(r"https?://[^\s<>\"'`]+", re.IGNORECASE)
_LINK_START = re.compile(r"https?://", re.IGNORECASE)
# A portal's address as a box opens it (/c/, /c/index.html), its root under
# /stalker_portal or the API's own endpoint - providers hand out each. From
# the server's root alone: any address may end in "/c".
_PORTAL_PATH = re.compile(
    r"(?:/stalker_portal)?(?:/c(?:/index\.html?)?|/portal\.php|/server/load\.php)/?"
    r"|/stalker_portal/?", re.IGNORECASE)
_MAC_RUN = re.compile(
    r"(?<![0-9A-Fa-f:-])(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}(?![0-9A-Fa-f:-])")
# With a MAC written beside it an address is a portal's from any folder:
# only a box's portal comes with one. The server's bare address too - what
# many providers send ("Portal: http://host:8080  MAC: 00:1A:79:...").
_PORTAL_TAILS = ("/c", "/c/index.html", "/c/index.htm", "/portal.php",
                 "/server/load.php", "/stalker_portal")


def _portal_link(text: str) -> str:
    """The last Stalker portal address in *text* (a whole paste: "Portal:
    http://host:8080/c/ MAC: 00:1A:79:..."), else "". With a MAC in *text*
    the server's bare address is one too, and a portal's under a folder of
    its own (``_PORTAL_TAILS``); without, only from the server's root
    (``_PORTAL_PATH``) - a bare address may be any server's. An address with
    a login in its query is Xtream's, never a portal's."""
    from urllib.parse import parse_qs, urlparse

    with_mac = bool(mac_in(text))
    found = ""
    for run in _LINK_RUN.finditer(text[:PASTE_MAX]):
        link = run.group()
        # Pasted onto what the field held ("http://oldhttp://portal/c/"):
        # the last address in the run is the one meant.
        starts = [m.start() for m in _LINK_START.finditer(link)]
        link = link[starts[-1]:].rstrip(".,;:!?)]}")
        try:
            u = urlparse(link)
        except ValueError:
            continue
        if not (u.netloc and _sane_link_netloc(link) and _portal_path(u.path, with_mac)):
            continue
        q = parse_qs(u.query)
        if q.get("username") or q.get("password"):
            continue
        found = link
    return found


def _portal_path(path: str, with_mac: bool) -> bool:
    """Whether *path* is a portal's: from the server's root, or - a MAC
    beside the address - the server's bare address or any folder's."""
    if _PORTAL_PATH.fullmatch(path):
        return True
    if not with_mac:
        return False
    tail = path.rstrip("/").lower()
    return not tail or tail.endswith(_PORTAL_TAILS)


def mac_in(text: str) -> str:
    """The first MAC address written in *text* - six pairs of hex digits
    between colons or dashes, as a provider sends a portal's - as
    00:1A:79:12:34:56, else "". A run of bare hex is no MAC here: a token
    looks the same."""
    m = _MAC_RUN.search((text or "")[:PASTE_MAX])
    if not m:
        return ""
    digits = re.sub(r"[^0-9A-Fa-f]", "", m.group())
    return ":".join(digits[i:i + 2] for i in range(0, 12, 2)).upper()


def _sane_link_netloc(url: str) -> bool:
    """False for the host artifact of a paste-into-prefilled-field concat: a
    netloc with a second scheme inside ("old-server:1234http:") is never a
    real host, so the caller should retry from the last url start instead."""
    from urllib.parse import urlparse

    try:
        n = urlparse(url).netloc.lower()
    except ValueError:
        return False
    return bool(n) and "http:" not in n and "https:" not in n


def b64(text: str | None) -> str:
    """Decode Xtream's base64-encoded EPG text fields - as plain text, the
    HTML a provider copied in from a web page left out (tagless.plain)."""
    if not text:
        return ""
    try:
        return tagless.plain(base64.b64decode(text).decode("utf-8", "replace")).strip()
    except Exception:
        return str(text)


def epg_times(entry: dict) -> tuple[datetime | None, datetime | None]:
    """Returns (start, stop) as local datetimes, or (None, None)."""
    def parse(ts_key: str, str_key: str) -> datetime | None:
        v = entry.get(ts_key)
        if v:
            try:
                return datetime.fromtimestamp(int(v), tz=timezone.utc).astimezone()
            except Exception:
                pass
        v = entry.get(str_key)
        if v:
            for f in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
                try:
                    return datetime.strptime(v, f).astimezone()
                except Exception:
                    continue
        return None
    return parse("start_timestamp", "start"), parse("stop_timestamp", "end")
