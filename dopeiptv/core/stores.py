"""Data stores: favorites, history, parental control, and per-playlist overrides.

All stores persist their state via QSettings (JSON-serialized) and are
scoped per-playlist so each provider keeps its own data.
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from collections.abc import Callable, Collection, Iterable, Mapping
from datetime import datetime
from typing import Any

from PyQt6.QtCore import QSettings

from . import fav_look, pins, privacy, site_out, source_load
from .log import log, register_secrets
from .names import collapse_repeats, renamed, source_name
from .num import digits


class PassingSettings:
    """Settings that live in memory and go with the object: what the demo's
    stores write to (ui/main_window.start_demo) - its favorites, history and
    the rest are gone the moment it is left, and never reach a file. The
    part of QSettings the stores use."""

    def __init__(self) -> None:
        self._values: dict[str, Any] = {}

    def value(self, key: str, default: Any = None, type: Any = None) -> Any:  # noqa: A002 - QSettings' name
        got = self._values.get(key, default)
        if type is bool and isinstance(got, str):
            return got.strip().lower() in ("true", "1", "yes", "on")
        if type is not None and got is not None:
            try:
                return type(got)
            except (TypeError, ValueError):
                return default
        return got

    def setValue(self, key: str, value: Any) -> None:  # noqa: N802 - QSettings' name
        self._values[key] = value

    def remove(self, key: str) -> None:
        self._values.pop(key, None)

    def contains(self, key: str) -> bool:
        return key in self._values

    def allKeys(self) -> list[str]:  # noqa: N802 - QSettings' name
        return list(self._values)

    def sync(self) -> None:
        return None


class _Kept:
    """One profile's values in one settings file, shared by every
    KeptValues made for them: what memory holds, each key's version (one
    up with every change), the writes still on their way to the settings,
    and the lock a renewal holds."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.values: dict[str, Any] = {}
        self.versions: dict[str, int] = {}
        self.pending = 0
        self.renewal = threading.Lock()


#: (the settings file's object, profile, keys) -> what they keep; an entry
#: goes with its settings object.
_KEPT: dict[tuple[int, str, tuple[str, ...]], _Kept] = {}
_KEPT_LOCK = threading.Lock()


def _kept_for(settings: Any, keys: tuple[str, ...]) -> _Kept:
    """The values kept for *settings*' file and profile: one for every
    client made for them, from the first. A settings object that cannot
    say which file it is, or cannot be followed, keeps its own."""
    import weakref

    from .profiles import view_of
    view = view_of(settings)
    if view is None:
        return _Kept()
    base, pid = view
    key = (id(base), pid, keys)
    with _KEPT_LOCK:
        kept = _KEPT.get(key)
        if kept is None:
            try:
                # Gone with the object, before its id can be another's.
                weakref.finalize(base, _KEPT.pop, key, None)
            except TypeError:
                return _Kept()
            kept = _KEPT[key] = _Kept()
        return kept


def _register(values: Mapping[str, Any]) -> None:
    """A sign-in's tokens (Trakt's, Simkl's) kept out of every log line."""
    register_secrets(*(str(v) for k, v in values.items() if k.endswith("_token") and v))


class KeptValues:
    """A few keys of a settings object held in memory, for a client whose
    workers read and renew them (Trakt's and Simkl's sign-in). Changed here
    at once, so a worker reads what it has just renewed; written to the
    settings on the window's thread (core/workers.on_gui_thread) - one
    QSettings object is not safe to use from two threads. *settings* may be
    a profile's pinned view (core/profiles.py): written to that profile,
    whichever is in use by then.

    One profile's values in one settings file are kept once, for every
    client made for them: the window makes new clients at a profile switch
    while a worker may still hold an old one, and a renewal that one makes
    - a refresh token is used once - is what the new client must go on
    with. They are read from the settings where a client is made (the
    window's thread), unless a write is still on its way there.

    A renewal starts from a snapshot() and hands its stamp back to put() or
    drop() as *since*: its answer is kept only if none of those keys
    changed meanwhile - not after a sign-out, a new sign-in or a newer
    renewal."""

    def __init__(self, settings: Any, keys: Iterable[str]) -> None:
        self.settings = settings
        keys = tuple(keys)
        self._kept = _kept_for(settings, keys)
        read: dict[str, Any] = {}
        for key in keys:
            try:
                value = settings.value(key, None)
            except Exception:
                value = None
            if value is not None and value != "":
                read[key] = value
        _register(read)
        kept = self._kept
        with kept.lock:
            if kept.pending:
                return            # memory is ahead of the settings
            for key in keys:
                if read.get(key) != kept.values.get(key):
                    kept.versions[key] = kept.versions.get(key, 0) + 1
            kept.values = read

    @property
    def renewal(self) -> threading.Lock:
        """Held while a renewal runs - one at a time for the profile, by
        every client made for it."""
        return self._kept.renewal

    def value(self, key: str, default: Any = None) -> Any:
        with self._kept.lock:
            return self._kept.values.get(key, default)

    def snapshot(self, *keys: str) -> tuple[dict[str, Any], dict[str, int]]:
        """*keys*' values now and where they stand (the stamp), read
        together: what a renewal starts from."""
        kept = self._kept
        with kept.lock:
            return ({k: kept.values.get(k) for k in keys},
                    {k: kept.versions.get(k, 0) for k in keys})

    def put(self, values: Mapping[str, Any], since: Mapping[str, int] | None = None) -> bool:
        """*values* in memory now, in the settings on the window's thread.
        With *since* (a snapshot's stamp) only if none of its keys changed
        meanwhile; False when it came too late and nothing was written."""
        _register(values)
        kept = self._kept
        with kept.lock:
            if not self._still(since):
                return False
            kept.values.update(values)
            self._changed(tuple(values))
        self._flush(tuple(values))
        return True

    def drop(self, *keys: str, since: Mapping[str, int] | None = None) -> bool:
        """*keys* gone from memory now, from the settings on the window's
        thread - with *since*, as put() takes it."""
        kept = self._kept
        with kept.lock:
            if not self._still(since):
                return False
            for key in keys:
                kept.values.pop(key, None)
            self._changed(keys)
        self._flush(keys)
        return True

    def _still(self, since: Mapping[str, int] | None) -> bool:
        versions = self._kept.versions
        return since is None or all(versions.get(k, 0) == v for k, v in since.items())

    def _changed(self, keys: tuple[str, ...]) -> None:
        kept = self._kept
        for key in keys:
            kept.versions[key] = kept.versions.get(key, 0) + 1
        kept.pending += 1

    def _flush(self, keys: tuple[str, ...]) -> None:
        from .workers import on_gui_thread
        on_gui_thread(self._sync, keys)

    def _sync(self, keys: tuple[str, ...]) -> None:
        """(the window's thread) The settings made what memory holds now -
        so a write queued from a worker that lands after a sign-out on the
        window's thread brings nothing back."""
        kept = self._kept
        try:
            with kept.lock:
                now = {k: kept.values[k] for k in keys if k in kept.values}
            # A sign-out of the first profile's: not left under the keys'
            # old names either (core/profiles.left_behind).
            from .profiles import left_behind
            old = left_behind(self.settings)
            for key in keys:
                if key in now:
                    self.settings.setValue(key, now[key])
                else:
                    self.settings.remove(key)
                    if old is not None:
                        old.remove(key)
        finally:
            with kept.lock:
                kept.pending -= 1


# The implicit "just add it here" bucket every category has. Items land
# here on a plain "Add to favorites"; user-made folders are any other group.
# Hidden from the folder list in the sidebar (it's the section's default).
FAV_DEFAULT_GROUP = "all"


def _int_set(value: Any) -> set[int]:
    """The ints in a JSON list read back from settings; anything else - a
    hand-edited value, a null, a lone number - reads as empty rather than
    raising while the window is being built."""
    if not isinstance(value, list):
        return set()
    return {x for x in value if isinstance(x, int)}


def _dict_list(value: Any) -> list[dict]:
    if not isinstance(value, list):
        return []
    return [x for x in value if isinstance(x, dict)]


#: A settings file's path -> the file as it was when last read here.
_READ: dict[str, tuple[int, int]] = {}


def _file_stamp(path: str) -> tuple[int, int] | None:
    try:
        st = os.stat(path)
    except (OSError, ValueError):
        return None
    return st.st_mtime_ns, st.st_size


def stored_now(settings: Any, key: str) -> str:
    """*key*'s text as the settings have it now, another process's change
    among it: what a store that writes its list whole looks at before it
    changes it. The file is read again (QSettings does so in ``sync`` alone)
    only once it changed: a sync writes what waits to be written too, the
    whole file for each of a hundred marks made in a row."""
    sync, name = getattr(settings, "sync", None), getattr(settings, "fileName", None)
    if callable(sync) and callable(name):
        path = str(name())
        stamp = _file_stamp(path)
        if stamp is not None and stamp != _READ.get(path):
            sync()
            stamp = _file_stamp(path)
            if stamp is not None:
                _READ[path] = stamp
    return str(settings.value(key, "") or "")


class FavoriteStore:
    """Favorites in user-defined groups, persisted via QSettings.

    Used three times over - channels (keyed on ``stream_id``), movies
    (``stream_id``) and series (``series_id``) - each with the same default
    bucket + optional user folders + parental-lock support. The ``id_key``
    selects which provider field identifies an item so the same code drives
    all three. Another store may be open on the same key (sync's, a second
    window's): every change is made to what is stored then."""

    def __init__(self, settings: QSettings, key: str = "favorites",
                 id_key: str = "stream_id") -> None:
        self.settings = settings
        self.key = key
        self.id_key = id_key
        self._read(str(settings.value(key, "") or ""))

    def _read(self, text: str) -> None:
        self._text = text
        try:
            raw = json.loads(text or "{}")
        except Exception:
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        # Sanitize what came off disk: corrupt/hand-edited settings can hold
        # non-list groups or non-dict rows, and every lookup does
        # row.get(id_key) - one junk row would crash favorites at startup.
        self.groups: dict[str, list[dict]] = {
            str(g): self._unique(items)
            for g, items in raw.items() if isinstance(items, list)}

    def _current(self) -> None:
        """What is stored, where something else wrote it since."""
        text = stored_now(self.settings, self.key)
        if text != self._text:
            self._read(text)
            self.version += 1

    def _row_id(self, item: dict) -> str | None:
        # A provider may return 42 or "42". Match sync's text identity
        # without changing the saved row or conflating "042" with "42".
        value = item.get(self.id_key)
        return str(value) if value is not None else None

    def _unique(self, rows: list) -> list[dict]:
        seen: set[str] = set()
        out = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            ident = self._row_id(row)
            if ident is not None:
                if ident in seen:
                    continue
                seen.add(ident)
            out.append(row)
        return out

    #: Told after every change (the window passes the list on to Home
    #: Assistant); never allowed to break the save.
    on_change: Any = None
    #: One more with every change of any store, whichever store it was
    #: (the window's copy of every folder's lock is read again only then).
    edits = 0
    _version = 0

    @property
    def version(self) -> int:
        """One more with every change and every folder locked or opened (the
        phone remote's stamp is worked out again only then)."""
        return self._version

    @version.setter
    def version(self, value: int) -> None:
        self._version = value
        FavoriteStore.edits += 1

    def _save(self) -> None:
        self._text = json.dumps(self.groups)
        self.settings.setValue(self.key, self._text)
        self.version += 1
        if self.on_change is not None:
            try:
                self.on_change()
            except Exception:
                pass

    def group_names(self) -> list[str]:
        """The folders in the person's order (core/fav_look.ORDER_KEY, the
        same everywhere they are listed), one it does not name after those
        by name."""
        return fav_look.in_order(self.groups, self.folder_order())

    def folder_order(self) -> list[str]:
        """The folders' order as kept for the profile these favourites are
        of (core/fav_look.parse_order: read as from outside)."""
        try:
            raw = self.settings.value(fav_look.ORDER_KEY, "")
        except Exception:
            return []
        if raw == self._order_raw:
            return list(self._order)
        self._order_raw, self._order = raw, fav_look.parse_order(raw)
        return list(self._order)

    _order_raw: Any = None
    _order: list[str] = []

    def add(self, group: str, item: dict) -> None:
        self._current()
        items = self.groups.setdefault(group, [])
        ident = self._row_id(item)
        if not any(self._row_id(x) == ident for x in items):
            items.append(item)
        self._save()

    def add_all(self, found: Any) -> int:
        """Every row of *found* (folder -> rows) filed in its folder, each
        once there, saved once; how many were new."""
        self._current()
        added = 0
        for group, rows in found.items():
            items = self.groups.setdefault(str(group), [])
            have = {self._row_id(x) for x in items}
            for item in rows:
                ident = self._row_id(item) if isinstance(item, dict) else None
                if ident is None or ident in have:
                    continue
                have.add(ident)
                items.append(item)
                added += 1
        self._save()
        return added

    def remove(self, ident: Any, group: str | None = None) -> None:
        self.remove_all((ident,), group)

    def remove_all(self, idents: Iterable[Any], group: str | None = None) -> None:
        """One pass and one write for a selection of favourites."""
        self._current()
        removed = {str(i) if i is not None else None for i in idents}
        for g in ([group] if group else list(self.groups)):
            if g not in self.groups:
                continue        # never conjure an empty folder into being
            self.groups[g] = [x for x in self.groups[g]
                              if self._row_id(x) not in removed]
        self._save()

    def move(self, items: list[dict], target: str,
             source: str | None = None) -> None:
        """File *items* into *target*, taking them out of *source*. Without a
        source (the item came from a view that merges folders) only the
        default bucket gives it up - a copy the user filed elsewhere stays."""
        source = source or FAV_DEFAULT_GROUP
        if source == target:
            return
        self._current()
        dest = self.groups.setdefault(target, [])
        have = {self._row_id(x) for x in dest}
        moved: set[str] = set()
        for item in items:
            ident = self._row_id(item)
            if ident is None:
                continue
            moved.add(ident)
            if ident not in have:
                have.add(ident)
                dest.append(item)
        if source in self.groups:
            self.groups[source] = [x for x in self.groups[source]
                                   if self._row_id(x) not in moved]
        self._save()

    def reorder(self, group: str, idents: list) -> None:
        """Put the listed items of *group* in the given order. They take the
        slots they already held, so rows the view did not show (hidden
        channels) keep their place among the rest."""
        self._current()
        rows = self.groups.get(group)
        if not rows:
            return
        # One row per item. A folder renamed onto another used to hold some
        # items twice, and the second copy had no slot left in the queue.
        rows = self._unique(rows)
        by_id = {self._row_id(x): x for x in rows}
        wanted = [by_id[i] for i in dict.fromkeys(map(str, idents)) if i in by_id]
        moving = {self._row_id(x) for x in wanted}
        queue = iter(wanted)
        self.groups[group] = [next(queue, x) if self._row_id(x) in moving
                              else x for x in rows]
        self._save()

    def is_favorite(self, ident) -> bool:
        key = str(ident) if ident is not None else None
        for items in self.groups.values():
            if any(self._row_id(x) == key for x in items):
                return True
        return False

    def folders_of(self, ident: Any) -> list[str]:
        """The folders of one's own that hold *ident*, in the person's order
        (the default bucket left out) - from an index made again only once
        the store changed (``version``), so a list asks it for every row it
        paints."""
        cached = getattr(self, "_folders_index", None)
        if cached is None or cached[0] != self.version:
            index: dict[str, list[str]] = {}
            for g in self.group_names():
                if g == FAV_DEFAULT_GROUP:
                    continue
                for x in self.groups.get(g, ()):
                    names = index.setdefault(str(x.get(self.id_key)), [])
                    if g not in names:
                        names.append(g)
            cached = self._folders_index = (self.version, index)
        return list(cached[1].get(str(ident), ()))

    def remove_group(self, group: str) -> None:
        self._current()
        self.groups.pop(group, None)
        if group in self.locked_groups():
            self.set_group_locked(group, False)
        # A new folder given the same name must not come back coloured.
        self._drop_group_color(group)
        self._save()

    def ensure_group(self, group: str) -> None:
        """Create an empty folder so it shows in the sidebar before anything
        is filed into it."""
        self._current()
        self.groups.setdefault(group, [])
        self._save()

    def rename_group(self, old: str, new: str) -> None:
        """Rename a folder, carrying its items, parental lock and colour
        over. Renaming onto a folder that exists merges the two, and an item
        that was in both is filed there once."""
        new = (new or "").strip()
        self._current()
        if old not in self.groups or not new or new == old:
            return
        dest = self.groups.setdefault(new, [])
        have = {self._row_id(x) for x in dest}
        for item in self.groups.pop(old):
            if self._row_id(item) not in have:
                have.add(self._row_id(item))
                dest.append(item)
        if self.is_locked(old):
            self.set_group_locked(old, False)
            self.set_group_locked(new, True)
        colour = self.group_color(old)
        if colour:
            self._drop_group_color(old)
            if not self.group_color(new):
                self.set_group_color(new, **colour)
        self._save()

    def custom_groups(self) -> list[str]:
        """Folder names the user made - every group except the default
        bucket, which the sidebar represents with the section row itself."""
        return [g for g in self.group_names() if g != FAV_DEFAULT_GROUP]

    def locked_groups(self) -> set[str]:
        try:
            locked = json.loads(
                self.settings.value(f"{self.key}_locked", "") or "[]")
        except Exception:
            locked = []
        return set(locked) if isinstance(locked, list) else set()

    def set_group_locked(self, group: str, locked: bool) -> None:
        current = self.locked_groups()
        (current.add if locked else current.discard)(group)
        self.settings.setValue(f"{self.key}_locked",
                               json.dumps(sorted(current)))
        self.version += 1
        if self.on_change is not None:
            try:
                self.on_change()
            except Exception:
                pass

    def is_locked(self, group: str) -> bool:
        return group in self.locked_groups()

    def group_color(self, group: str) -> dict:
        """Per-folder {'color':..,'bgcolor':..} - applied to every favourite
        in the folder. Stored beside the favourites, keyed by folder name."""
        try:
            data = json.loads(
                self.settings.value(f"{self.key}_colors", "") or "{}")
        except Exception:
            data = {}
        got = data.get(group) if isinstance(data, dict) else None
        return dict(got) if isinstance(got, dict) else {}

    def set_group_color(self, group: str, **fields: Any) -> None:
        try:
            data = json.loads(
                self.settings.value(f"{self.key}_colors", "") or "{}")
        except Exception:
            data = {}
        if not isinstance(data, dict):
            data = {}
        entry = data.get(group)
        entry = dict(entry) if isinstance(entry, dict) else {}
        entry.update(fields)
        # What is emptied goes: the folder's dict keeps only what it has.
        entry = {k: v for k, v in entry.items() if v}
        if entry:
            data[group] = entry
        else:
            data.pop(group, None)
        self.settings.setValue(f"{self.key}_colors", json.dumps(data))

    def group_look(self, group: str) -> fav_look.Look:
        """Folder *group*'s icon and accent (core/fav_look.look_of: an old
        colour read as the accent it was) - the stored text parsed again
        only when it changed (a list asks for every favourite it paints)."""
        raw = self.settings.value(f"{self.key}_colors", "") or "{}"
        raw = raw if isinstance(raw, str) else "{}"
        cached = getattr(self, "_looks_read", None)
        if cached is None or cached[0] != raw:
            try:
                data = json.loads(raw)
            except Exception:
                data = {}
            cached = self._looks_read = (raw, data if isinstance(data, dict) else {})
        return fav_look.look_of(cached[1].get(group))

    def set_group_look(self, group: str, icon: str | None = None,
                       accent: str | None = None) -> None:
        """Folder *group*'s icon and/or accent (None leaves one as it is, ""
        takes it away). An accent given takes the old text and background
        colours' place: the folder's rows are no longer tinted by them."""
        fields: dict[str, Any] = {}
        if icon is not None:
            fields["icon"] = fav_look.clean_icon(icon)
        if accent is not None:
            fields.update(accent=fav_look.clean_accent(accent), color="", bgcolor="")
        if fields:
            self.set_group_color(group, **fields)
            self.version += 1
            if self.on_change is not None:
                try:
                    self.on_change()
                except Exception:
                    pass

    def _drop_group_color(self, group: str) -> None:
        try:
            data = json.loads(
                self.settings.value(f"{self.key}_colors", "") or "{}")
        except Exception:
            return
        if isinstance(data, dict) and data.pop(group, None) is not None:
            self.settings.setValue(f"{self.key}_colors", json.dumps(data))

    def items(self, group: str | None = None,
              exclude_groups: tuple[str, ...] = ()) -> list[dict]:
        if group:
            return list(self.groups.get(group, []))
        result: list[dict] = []
        seen: set = set()
        for g in self.group_names():
            if g in exclude_groups:
                continue
            for it in self.groups[g]:
                ident = self._row_id(it)
                if ident not in seen:
                    seen.add(ident)
                    result.append(it)
        return result


class HistoryStore:
    """Recently played items, persisted via QSettings."""

    MAX_ENTRIES: int = 300

    def __init__(self, settings: QSettings, key: str = "history") -> None:
        self.settings = settings
        self.key = key
        self._read(str(settings.value(key, "") or ""))

    def _read(self, text: str) -> None:
        self._text = text
        try:
            raw = json.loads(text or "[]")
        except Exception:
            raw = []
        if not isinstance(raw, list):
            raw = []
        # Drop non-dict rows from corrupt/hand-edited settings: every consumer
        # (and the healing pass below) calls e.get(...), so one junk row would
        # crash History at startup.
        self.entries: list[dict] = [e for e in raw if isinstance(e, dict)]
        # A name that repeats itself ("Show · Show · S2 E3"), kept by an
        # older app: said once (core/names.py). Saved with the next add.
        for e in self.entries:
            if isinstance(e.get("name"), str):
                e["name"] = collapse_repeats(e["name"])
        # Heal entries mis-recorded as 'live' by the old favorites bug (a
        # movie played from Favorites was filed as a TV channel). The stored
        # URL knows the truth: Xtream VOD urls contain /movie/, series
        # episodes /series/. Without this the History view treats the movie
        # as a channel - grouping it under TV channels and auto-previewing a
        # garbage live URL built from its VOD id.
        fixed = False
        for e in self.entries:
            if e.get("_kind") == "live":
                u = e.get("_url") or ""
                if "/movie/" in u:
                    e["_kind"] = "movie"
                    fixed = True
                elif "/series/" in u:
                    e["_kind"] = "episode"
                    fixed = True
        if fixed:
            self._save()

    def _current(self) -> None:
        """What is stored, where something else wrote it since - sync, while
        a cast still held this store for the play it was to note."""
        text = stored_now(self.settings, self.key)
        if text != self._text:
            self._read(text)

    def _save(self) -> None:
        self._text = json.dumps(self.entries[:self.MAX_ENTRIES])
        self.settings.setValue(self.key, self._text)

    def add(self, url: str, title: str, icon_url: str | None,
            key: str, kind: str, extra: dict | None = None) -> None:
        # Private viewing: nothing played is kept - nor the private playback
        # going on after it ends (a live channel's reconnect starts it again).
        if not url or privacy.playback_private(kind, key):
            return
        self._current()
        # str() both sides: providers mix int and str ids, and a key that
        # round-tripped through JSON elsewhere may come back the other type -
        # a raw == then missed and the same title stacked up as duplicates.
        self.entries = [e for e in self.entries
                        if not (str(e.get("_key")) == str(key)
                                and e.get("_kind") == kind)]
        entry = {
            "name": collapse_repeats(title), "stream_icon": icon_url,
            "_url": url, "_key": key, "_kind": kind,
            "_watched_at": datetime.now().isoformat(),
        }
        # Carry through extra channel fields (e.g. stream_id, tv_archive) so a
        # live channel replayed from History keeps its catch-up/timeshift.
        if extra:
            entry.update({k: v for k, v in extra.items() if v is not None})
        self.entries.insert(0, entry)
        self.entries = self.entries[:self.MAX_ENTRIES]
        self._save()

    def remove(self, key: str, kind: str) -> None:
        # str() both sides, as add() does: an int key missed a str one.
        def stays(e: Any) -> bool:
            return not (isinstance(e, dict) and str(e.get("_key")) == str(key)
                        and e.get("_kind") == kind)
        self._current()
        self.entries = [e for e in self.entries if stays(e)]
        self._save()
        self._drop_left_behind(stays)

    def clear(self) -> None:
        self.entries = []
        self._save()
        self._drop_left_behind(lambda _e: False)

    def _drop_left_behind(self, stays: Callable[[Any], bool]) -> None:
        """What was taken out, out of the first profile's copy under the old
        name too (core/profiles.left_behind): not kept there for a
        downgrade, nor in every backup made after."""
        from .profiles import drop_left_behind
        drop_left_behind(self.settings, self.key,
                         lambda rows: [e for e in rows if stays(e)]
                         if isinstance(rows, list) else rows)

    def items(self) -> list[dict]:
        return list(self.entries)


class ParentalControl:
    """A PIN gating locked categories and favorite groups, kept as
    core/pins.py keeps one: PBKDF2 with a salt of its own, never the PIN."""

    def __init__(self, settings: QSettings) -> None:
        self.settings = settings
        self._unlocked = False
        #: Told whenever the lock is shut or opened, whatever did it (the
        #: window's lists outside the category column follow it).
        self.on_change: Callable[[], None] | None = None

    @property
    def session_unlocked(self) -> bool:
        return self._unlocked

    @session_unlocked.setter
    def session_unlocked(self, value: bool) -> None:
        changed = bool(value) != self._unlocked
        self._unlocked = bool(value)
        if changed and self.on_change is not None:
            self.on_change()

    def has_pin(self) -> bool:
        return bool(self.settings.value("parental_pin_hash", ""))

    def _keep(self, pin: str) -> None:
        salt, stored = pins.make(pin)
        self.settings.setValue("parental_salt", salt)
        self.settings.setValue("parental_pin_hash", stored)

    #: The shortest PIN taken: fewer were tried in a moment (core/pins.py).
    SHORTEST = 4

    def set_pin(self, pin: str) -> None:
        if len(pin or "") < self.SHORTEST:
            raise ValueError("a PIN of at least four characters")
        self._keep(pin)
        self.session_unlocked = False

    def clear_pin(self) -> None:
        self.settings.remove("parental_pin_hash")
        self.settings.remove("parental_salt")
        self.session_unlocked = False

    def verify(self, pin: str) -> bool:
        """Whether *pin* is the parental PIN. One kept the way versions up
        to 1.6.8 kept it (one SHA-256) is still taken, and written anew
        now that it is known to be right."""
        stored = self.settings.value("parental_pin_hash", "")
        if not pins.check(stored, self.settings.value("parental_salt", ""), pin):
            return False
        if pins.outdated(stored):
            self._keep(pin)
        return True

    def lock_session(self) -> None:
        self.session_unlocked = False


class CategoryOverrides:
    """Per-playlist category customizations (hide, rename, lock)."""

    def __init__(self, settings: QSettings,
                 key: str = "category_overrides") -> None:
        self.settings = settings
        self.key = key
        self._read(str(settings.value(key, "") or ""))

    def _read(self, text: str) -> None:
        self._text = text
        try:
            self.data: dict[str, dict] = json.loads(text or "{}")
        except Exception:
            self.data = {}
        if not isinstance(self.data, dict):
            self.data = {}
        # The source's hidden categories for its clients (core/source_load.py):
        # their rows are kept nowhere.
        source_load.note_overrides(self.key, self.data)

    def _current(self) -> None:
        """What is stored, where another window wrote it since: a lock set
        there is not taken off again by a name given here."""
        text = stored_now(self.settings, self.key)
        if text != self._text:
            self._read(text)

    def _save(self) -> None:
        self._text = json.dumps(self.data)
        self.settings.setValue(self.key, self._text)
        source_load.note_overrides(self.key, self.data)

    def get(self, mode: str, cid: str | int) -> dict:
        return self.data.get(mode, {}).get(str(cid), {})

    def update(self, mode: str, cid: str | int, **fields: Any) -> None:
        self.update_many(mode, [cid], **fields)

    def update_many(self, mode: str, cids: Iterable[str | int],
                    **fields: Any) -> None:
        """The same change to many categories, saved once."""
        self._current()
        for cid in cids:
            entry = self.data.setdefault(mode, {}).setdefault(str(cid), {})
            entry.update(fields)
            if not any(entry.values()):
                del self.data[mode][str(cid)]
        self._save()

    def display_name(self, mode: str, cid: str | int,
                     default: str) -> str:
        return self.get(mode, cid).get("name") or default

    def names(self, mode: str) -> dict[str, str]:
        """The names given in the app to *mode*'s categories: {id: name}."""
        got = self.data.get(mode)
        if not isinstance(got, dict):
            return {}
        return {str(cid): e["name"] for cid, e in got.items()
                if isinstance(e, dict) and isinstance(e.get("name"), str) and e["name"]}

    def is_hidden(self, mode: str, cid: str | int) -> bool:
        return bool(self.get(mode, cid).get("hidden"))

    def is_locked(self, mode: str, cid: str | int) -> bool:
        return bool(self.get(mode, cid).get("locked"))

    def excluded_ids(self, mode: str, include_locked: bool = True) -> set[str]:
        """Category ids whose contents should be excluded from 'All' - with
        what a row of no category's id reads as when that category is one
        of them (core/source_load.with_none, #62)."""
        out: set[str] = set()
        for cid, entry in self.data.get(mode, {}).items():
            if not isinstance(entry, dict):
                continue
            if entry.get("hidden") or (include_locked and entry.get("locked")):
                out.add(str(cid))
        return source_load.with_none(out)

    def locked_ids(self, mode: str) -> frozenset[str]:
        """The ids of the categories of *mode* that are locked - a row of no
        category's among them when that category is locked."""
        given = self.data.get(mode)
        return frozenset(source_load.with_none(
            str(cid) for cid, entry in (given or {}).items()
            if isinstance(entry, dict) and entry.get("locked")))


#: A kept row's own kind (History's, Continue watching's) -> the catalogue
#: its category is one of; an episode's is its series'.
_KEPT_MODE = {"live": "live", "catchup": "live", "movie": "vod", "vod": "vod",
              "series": "series", "episode": "series"}


def kept_place(row: Any) -> tuple[str, str, str] | None:
    """Where a kept row - History's, Continue watching's - is in its
    source's catalogue: (mode, its category id, the id the catalogue lists
    it by: a channel's or a film's stream id, an episode's series id). The
    category is "" when the row does not say it (History kept none for a
    channel or a film before). None for a row of no catalogue: a file, a
    station, a recording, a web address."""
    if not isinstance(row, dict):
        return None
    kind = str(row.get("_kind") or "")
    mode = _KEPT_MODE.get(kind)
    if mode is None:
        return None
    if kind == "episode":
        ctx = row.get("_series_ctx")
        ctx = ctx if isinstance(ctx, dict) else {}
        cid, ident = ctx.get("category_id"), ctx.get("series_id")
        if cid in (None, ""):
            cid = row.get("category_id")
        if ident is None:
            ident = row.get("series_id")
    elif mode == "series":
        cid, ident = row.get("category_id"), row.get("series_id")
    else:
        cid, ident = row.get("category_id"), row.get("stream_id")
        if ident is None:
            ident = row.get("_key")
    return (mode, "" if cid in (None, "") else str(cid),
            "" if ident in (None, "") else str(ident))


def lock_hides(row: Any, shut: Mapping[str, Any],
               found: Mapping[str, Mapping[str, str]] | None = None) -> bool | None:
    """Whether the parental lock leaves a kept row out now, as the lists
    leave its category's rows out: True when its category is one of *shut*
    (per mode, the categories locked while the lock is shut), False when
    not. A row that does not say its category is looked up in *found*
    (per mode, the catalogue's id -> its category, "" for one the catalogue
    does not have); None when a category of its mode is shut and *found*
    has not told it yet - held back until it has."""
    place = kept_place(row)
    if place is None:
        return False
    mode, cid, ident = place
    ids = shut.get(mode)
    if not ids:
        return False
    if not cid:
        if not ident:
            return False
        known = (found or {}).get(mode)
        if known is None or ident not in known:
            return None
        cid = known[ident]
    return cid in ids


#: A catalogue's lists and the id each lists its rows by, per mode.
_CATALOGUE = {"live": ("live_streams", "stream_id"), "vod": ("vod_streams", "stream_id"),
              "series": ("series_list", "series_id")}


def catalogue_cats(client: Any, mode: str, ids: Iterable[str]) -> dict[str, str]:
    """(a worker) The category of each of *ids* in *client*'s catalogue of
    *mode* - its whole list as the client holds it, a portal's only as
    loaded before (``paged_lists``: it is never paged through) - "" for one
    it does not list. A list that cannot be read raises."""
    want = {str(i) for i in ids}
    name, key = _CATALOGUE[mode]
    if getattr(client, "paged_lists", False):
        loaded = getattr(client, "loaded", None)
        rows = loaded(mode)[0] if callable(loaded) else []
    else:
        fn = getattr(client, name, None)
        rows = fn(None) if callable(fn) else []
    out = dict.fromkeys(want, "")
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        ident = r.get(key)
        if ident is None or str(ident) not in want:
            continue
        cid = r.get("category_id")
        out[str(ident)] = "" if cid in (None, "") else str(cid)
    return out


class ChannelOverrides:
    """Per-playlist channel customizations (rename, hide)."""

    def __init__(self, settings: QSettings,
                 key: str = "channel_overrides") -> None:
        self.settings = settings
        self.key = key
        self._read(str(settings.value(key, "") or ""))

    def _read(self, text: str) -> None:
        self._text = text
        try:
            self.data: dict[str, dict] = json.loads(text or "{}")
        except Exception:
            self.data = {}
        if not isinstance(self.data, dict):
            self.data = {}

    def _current(self) -> None:
        """What is stored, where another window wrote it since: what was
        hidden or named there stays so."""
        text = stored_now(self.settings, self.key)
        if text != self._text:
            self._read(text)

    def _save(self) -> None:
        self._text = json.dumps(self.data)
        self.settings.setValue(self.key, self._text)

    def get(self, mode: str, key: str) -> dict:
        return self.data.get(mode, {}).get(str(key), {})

    def update(self, mode: str, key: str, **fields: Any) -> None:
        self._current()
        entry = self.data.setdefault(mode, {}).setdefault(str(key), {})
        entry.update(fields)
        if not any(entry.values()):
            del self.data[mode][str(key)]
        self._save()

    def display_name(self, mode: str, key: str, default: str) -> str:
        return self.get(mode, key).get("name") or default

    def is_hidden(self, mode: str, key: str) -> bool:
        return bool(self.get(mode, key).get("hidden"))

    def has_overrides(self, mode: str) -> bool:
        return bool(self.data.get(mode))

    def anything_hidden(self) -> bool:
        """Whether any row of any kind is hidden. Most lists have none, and
        a list then needn't ask each of its rows."""
        return any(e.get("hidden") for d in self.data.values()
                   if isinstance(d, dict) for e in d.values()
                   if isinstance(e, dict))

    def anything_renamed(self, mode: str) -> bool:
        """Whether any row of *mode* carries a name of the user's."""
        d = self.data.get(mode)
        return isinstance(d, dict) and any(
            e.get("name") for e in d.values() if isinstance(e, dict))

    def reset_mode(self, mode: str) -> None:
        self._current()
        self.data.pop(mode, None)
        self._save()


class PlaylistStore:
    """Multiple playlists/providers, persisted via QSettings.

    Migrates single-account legacy settings into a 'Default' playlist on
    first run.
    """

    def __init__(self, settings: QSettings) -> None:
        self.settings = settings
        self.items: list[dict] = []
        self._read(str(settings.value("playlists", "") or ""))
        self.active_id: str = settings.value("active_playlist", "")
        if not self.items:
            server = settings.value("server", "")
            user = settings.value("username", "")
            pw = settings.value("password", "")
            if server and user and pw:
                self.items = [{"id": "default", "name": "Default",
                               "server": server, "username": user,
                               "password": pw, "epg_url": "",
                               "refresh": "never"}]
                self.active_id = "default"
                for legacy in ("favorites", "history"):
                    value = settings.value(legacy, "")
                    if value:
                        settings.setValue(f"{legacy}_default", value)
                self._save()
        # Every source's login known to the log's mask and to what goes to
        # dopeiptv.org (core/site_out.py) before any client is made.
        site_out.learn(self.items, settings)

    def _read(self, text: str) -> None:
        self._text = text
        try:
            data = json.loads(text or "[]")
        except Exception:
            data = []
        self.items = ([p for p in data if isinstance(p, dict)]
                      if isinstance(data, list) else [])

    def _current(self) -> None:
        """The sources as they are stored, where another window wrote them
        since: one added there stays when something is changed here."""
        text = stored_now(self.settings, "playlists")
        if text != self._text:
            self._read(text)
            site_out.learn(self.items)

    def _save(self) -> None:
        self._text = json.dumps(self.items)
        self.settings.setValue("playlists", self._text)
        self.settings.setValue("active_playlist", self.active_id)
        site_out.learn(self.items)

    def rename_login_names(self) -> int:
        """(the start) A source the person gave no name was named by an
        older release (up to 1.6.12) from its address with the login in it -
        "user:password@host:8080": named by its host and port now
        (core/names.renamed), so the status line, a list's heading, a
        download's sidecar never show it. Saved once; how many."""
        changed = 0
        for p in self.items:
            new = renamed(str(p.get("name") or ""), str(p.get("server") or ""))
            if new is None:
                continue
            if not new:
                from ..i18n import tr
                new = tr("playlist_default_name")
            p["name"] = new
            changed += 1
        if changed:
            self._save()
            log.info("sources: %d named by an address with its login - named by its host now",
                     changed)
        return changed

    def playlists(self) -> list[dict]:
        return list(self.items)

    def get(self, pid: str) -> dict | None:
        return next((p for p in self.items if p.get("id") == pid), None)

    def active(self) -> dict | None:
        return self.get(self.active_id) or (
            self.items[0] if self.items else None)

    def add(self, playlist: dict) -> dict:
        self._current()
        playlist.setdefault("id", uuid.uuid4().hex[:8])
        self.items.append(playlist)
        if not self.active_id:
            self.active_id = playlist["id"]
        self._save()
        return playlist

    def replace(self, new: dict) -> None:
        """*new* in the place of the playlist with its id."""
        self._current()
        self.items = [new if p.get("id") == new.get("id") else p for p in self.items]
        self._save()

    def update(self, pid: str, **fields: Any) -> None:
        self._current()
        p = self.get(pid)
        if p:
            p.update(fields)
            self._save()

    def remove(self, pid: str) -> None:
        from . import guide_files
        guide_files.choose(self.settings, {"id": pid}, "")
        self._current()
        self.items = [p for p in self.items if p.get("id") != pid]
        if self.active_id == pid:
            self.active_id = self.items[0]["id"] if self.items else ""
        self._save()

    def set_active(self, pid: str) -> None:
        self._current()
        if self.get(pid):
            self.active_id = pid
            self._save()

    #: What an export file holds per playlist, and an import reads back.
    EXPORT_FIELDS = ("name", "kind", "server", "username", "password",
                     "epg_url", "refresh", "mac")

    def export_data(self) -> list[dict]:
        """The playlists for an export file. The kind goes along: without
        it an M3U playlist came back as an Xtream one - or not at all."""
        out = []
        for p in self.items:
            row = {k: p.get(k, "") for k in self.EXPORT_FIELDS}
            row["kind"] = p.get("kind") or "xtream"
            row["refresh"] = p.get("refresh") or "never"
            if p.get("token"):
                # A media server's sign-in, as a password goes along.
                row["token"] = p["token"]
            if p.get("options"):
                row["options"] = dict(p["options"])
            out.append(row)
        return out

    def import_data(self, data: Any) -> int:
        """Add the playlists of an export file; returns how many were new.

        An Xtream playlist needs its server, user name and password; an M3U
        one only its address (it has no account - the import used to skip
        every one of them); a Stalker / Ministra portal its address and MAC.
        One that is already here is not added twice.
        Raises ValueError when *data* is not an export at all."""
        if not isinstance(data, list):
            raise ValueError("not a list of playlists")
        added = 0
        for entry in data:
            if not isinstance(entry, dict):
                continue

            def field(key: str, entry: dict = entry) -> str:
                value = entry.get(key, "")
                return value.strip() if isinstance(value, str) else ""

            kind = field("kind") if field("kind") in (
                "m3u", "stalker", "enigma2", "tvheadend", "hdhomerun",
                "vdr", "dvbviewer", "nextpvr", "mythtv", "satip", "dvb",
                "jellyfin", "emby", "plex") \
                else "xtream"
            server = field("server")
            user, pw = field("username"), field("password")
            mac = field("mac").upper()
            if not server or (kind == "xtream" and not (user and pw)) \
                    or (kind == "stalker" and not mac):
                continue
            if any((p.get("kind") or "xtream") == kind
                   and p.get("server") == server
                   and (p.get("username") or "") == user
                   and (p.get("mac") or "").upper() == mac
                   for p in self.items):
                continue
            # An older release's export names an unnamed source by its
            # address with the login in it: by its host here.
            name = field("name")
            fixed = renamed(name, server)
            name = (fixed if fixed is not None else name) or source_name(server)
            row: dict[str, Any] = {"name": name,
                   "kind": kind, "server": server, "username": user,
                   "password": pw, "epg_url": field("epg_url"),
                   "refresh": field("refresh") or "never"}
            if kind == "stalker":
                row["mac"] = mac
            if field("token"):
                row["token"] = field("token")
            if isinstance(entry.get("options"), dict):
                row["options"] = {str(k): v for k, v in entry["options"].items()
                                  if isinstance(v, (str, int, float, bool))}
            self.add(row)
            added += 1
        return added

    def reorder(self, pids: list[str]) -> None:
        """Put the playlists in the order of *pids* (dragged in Settings).
        One that is not named keeps its turn after the named ones."""
        self._current()
        by_id = {p.get("id"): p for p in self.items}
        ordered = [by_id[i] for i in dict.fromkeys(pids) if i in by_id]
        named = {p.get("id") for p in ordered}
        self.items = ordered + [p for p in self.items
                                if p.get("id") not in named]
        self._save()


class _BySource:
    """A profile's marks and Watch later hold every source's titles, and a
    stream id says which title only within its source: "5" is one film at
    one provider and another at the next. *place* (the window's) says which
    source is in use and which there are. What is kept without a source -
    by a version up to 2.0.3 - or of one that is no longer here counts for
    the source in use, as it always did."""

    #: (the source in use's id, every source's); "" where there is none.
    place: Callable[[], tuple[str, Collection[str]]] = staticmethod(lambda: ("", ()))

    def _source_of(self, source: str | None) -> tuple[str, Collection[str]]:
        used, there = self.place()
        return (source if source and source in there else used) or "", there

    def is_here(self, row: Mapping[str, Any], source: str | None = None) -> bool:
        """Whether a kept row is *source*'s (None: the source in use's)."""
        used, there = self._source_of(source)
        own = row.get("_source")
        return not own or own == used or own not in there


class WatchedStore(_BySource):
    """Watched-history cache with two overlaid layers: what Trakt says
    (synced from the account, wiped on each sync) and what the user has
    locally toggled 'seen' inside dopeIPTV (survives sync).

    The `is_*_watched` predicates return true if the tmdb id appears in
    either layer, so a Trakt-only user, a local-only user, and a hybrid
    user all get the same badge behaviour without having to think about
    which layer wrote it. Persisted as one JSON blob in QSettings so
    both layers survive shutdown and startup is a single read."""

    def __init__(self, settings: QSettings) -> None:
        self.settings = settings
        self.trakt_movies: set[int] = set()
        self.local_movies: set[int] = set()
        # show_tmdb_id -> set of (season, episode) tuples
        self.trakt_episodes: dict[int, set[tuple[int, int]]] = {}
        self.local_episodes: dict[int, set[tuple[int, int]]] = {}
        # Local marks keyed on the provider's stream_id / series_id
        # instead of TMDB id, for when TMDB hasn't resolved (or has no
        # match at all - e.g. a sport rerun filed under Movies). Trakt
        # push is not available for these but the local badge is.
        self.local_movie_streams: set[int] = set()
        self.local_series_streams: set[int] = set()
        # Provider episode-id set for the same reason.
        self.local_episode_streams: set[int] = set()
        # Which sources each of those three's ids was marked in; one without
        # is an older version's (_BySource).
        self.stream_sources: dict[str, dict[int, set[str]]] = {}
        # Whole-show 'seen the series' marks keyed on the show's TMDB id,
        # plus the subset already pushed to Trakt so we never re-POST
        # (which would add duplicate watched entries for every episode).
        self.local_shows: set[int] = set()
        self.synced_shows: set[int] = set()
        # Item snapshots for everything marked watched locally in-app, so
        # the 'Watched -> Local' list can render straight from the store
        # (one entry per movie / per series). Newest first.
        self.local_items: list[dict] = []
        # tmdb id -> display title from Trakt, so the Watched list can name a
        # row even when there's no TMDB key to resolve a poster (Trakt's API is
        # tmdb-keyed but also returns the title/year, which we'd otherwise drop
        # and render an anonymous placeholder for).
        self.trakt_movie_titles: dict[int, str] = {}
        self.trakt_show_titles: dict[int, str] = {}
        self.last_sync_at: int = 0
        self._load()

    # -- unions used by every predicate --------------------------------------

    @property
    def movies(self) -> set[int]:
        return self.trakt_movies | self.local_movies

    def episodes_for(self, show_tmdb_id: int) -> set[tuple[int, int]]:
        return ((self.trakt_episodes.get(show_tmdb_id) or set())
                | (self.local_episodes.get(show_tmdb_id) or set()))

    @property
    def episodes(self) -> dict[int, set[tuple[int, int]]]:
        keys = set(self.trakt_episodes) | set(self.local_episodes)
        return {k: self.episodes_for(k) for k in keys}

    # -- persistence ---------------------------------------------------------

    @staticmethod
    def _load_eps(raw) -> dict[int, set[tuple[int, int]]]:
        eps: dict[int, set[tuple[int, int]]] = {}
        if not isinstance(raw, dict):
            return eps
        for sid, pairs in raw.items():
            try:
                key = int(sid)
            except (ValueError, TypeError):
                continue
            if not isinstance(pairs, list):
                continue
            eps[key] = {(p[0], p[1]) for p in pairs
                        if isinstance(p, (list, tuple)) and len(p) == 2
                        and isinstance(p[0], int) and isinstance(p[1], int)}
        return eps

    @staticmethod
    def _load_titles(raw) -> dict[int, str]:
        out: dict[int, str] = {}
        if not isinstance(raw, dict):
            return out
        for k, v in raw.items():
            try:
                out[int(k)] = str(v)
            except (ValueError, TypeError):
                continue
        return out

    @staticmethod
    def _load_sources(raw: Any) -> dict[str, dict[int, set[str]]]:
        out: dict[str, dict[int, set[str]]] = {}
        for kind, marks in raw.items() if isinstance(raw, dict) else ():
            for sid, sources in marks.items() if isinstance(marks, dict) else ():
                try:
                    key = int(sid)
                except (ValueError, TypeError):
                    continue
                own = {str(x) for x in sources if x} if isinstance(sources, list) else set()
                if own:
                    out.setdefault(str(kind), {})[key] = own
        return out

    def _load(self) -> None:
        self._text = str(self.settings.value("trakt_watched_cache", "") or "")
        if not self._text:
            return
        try:
            data = json.loads(self._text)
        except (ValueError, TypeError):
            return
        # One malformed value in a hand-edited or half-written cache used to
        # raise here, and the store is built while the window starts.
        if not isinstance(data, dict):
            return
        # Back-compat: old versions stored a flat "movies"/"episodes"
        # (Trakt-only). Read those into the Trakt layer if the new
        # layered keys aren't present.
        self.trakt_movies = _int_set(
            data.get("trakt_movies", data.get("movies")))
        self.local_movies = _int_set(data.get("local_movies"))
        self.trakt_episodes = self._load_eps(
            data.get("trakt_episodes") or data.get("episodes"))
        self.local_episodes = self._load_eps(data.get("local_episodes"))
        self.local_movie_streams = _int_set(data.get("local_movie_streams"))
        self.local_series_streams = _int_set(data.get("local_series_streams"))
        self.local_episode_streams = _int_set(
            data.get("local_episode_streams"))
        self.stream_sources = self._load_sources(data.get("stream_sources"))
        self.local_shows = _int_set(data.get("local_shows"))
        self.synced_shows = _int_set(data.get("synced_shows"))
        self.local_items = _dict_list(data.get("local_items"))
        self.trakt_movie_titles = self._load_titles(
            data.get("trakt_movie_titles"))
        self.trakt_show_titles = self._load_titles(
            data.get("trakt_show_titles"))
        try:
            self.last_sync_at = int(data.get("last_sync_at") or 0)
        except (ValueError, TypeError):
            self.last_sync_at = 0

    def _current(self) -> None:
        """What is stored, where another window wrote it since."""
        if stored_now(self.settings, "trakt_watched_cache") != self._text:
            self._empty()
            self._load()

    def _save(self) -> None:
        def dump_eps(eps):
            return {str(k): sorted(v) for k, v in eps.items()}
        payload = {
            "trakt_movies": sorted(self.trakt_movies),
            "local_movies": sorted(self.local_movies),
            "trakt_episodes": dump_eps(self.trakt_episodes),
            "local_episodes": dump_eps(self.local_episodes),
            "local_movie_streams": sorted(self.local_movie_streams),
            "local_series_streams": sorted(self.local_series_streams),
            "local_episode_streams": sorted(self.local_episode_streams),
            "stream_sources": {k: {str(i): sorted(s) for i, s in m.items()}
                               for k, m in self.stream_sources.items() if m},
            "local_shows": sorted(self.local_shows),
            "synced_shows": sorted(self.synced_shows),
            "local_items": self.local_items,
            "trakt_movie_titles": {str(k): v
                                   for k, v in self.trakt_movie_titles.items()},
            "trakt_show_titles": {str(k): v
                                  for k, v in self.trakt_show_titles.items()},
            "last_sync_at": self.last_sync_at,
        }
        self._text = json.dumps(payload, separators=(",", ":"))
        self.settings.setValue("trakt_watched_cache", self._text)

    # -- Trakt-sync layer ----------------------------------------------------

    def replace(self, movies: list[int],
                shows: dict[int, list[list[int]]],
                movie_titles: dict[int, str] | None = None,
                show_titles: dict[int, str] | None = None) -> None:
        """Rebuild the Trakt layer from a fresh sync payload. Leaves the
        local layer untouched. The optional title maps (tmdb id -> title)
        let the Watched list name a row without a TMDB lookup."""
        self._current()
        self.trakt_movies = set(movies)
        self.trakt_episodes = {
            sid: {(s, e) for s, e in pairs}
            for sid, pairs in shows.items()
        }
        if movie_titles is not None:
            self.trakt_movie_titles = dict(movie_titles)
        if show_titles is not None:
            self.trakt_show_titles = dict(show_titles)
        self.last_sync_at = int(datetime.now().timestamp())
        # Persist it. This call had drifted below the return of the next
        # method, where it could never run - so a completed Trakt sync
        # updated memory only and was lost on restart, and last_sync_at
        # never stuck either (re-syncing on every start).
        self._save()

    def trakt_title(self, tmdb_id: int, kind: str) -> str | None:
        """The Trakt-provided title for a watched tmdb id, if we have it."""
        src = (self.trakt_show_titles if kind == "series"
               else self.trakt_movie_titles)
        return src.get(int(tmdb_id))

    # -- local layer (right-click 'Mark as watched (local)') -----------------

    def mark_movie_local(self, tmdb_id: int) -> None:
        self._current()
        self.local_movies.add(int(tmdb_id))
        self._save()

    def unmark_movie(self, tmdb_id: int) -> None:
        """Remove from BOTH layers so the badge disappears immediately.
        The next Trakt sync will re-add it if it's still on Trakt - the
        caller decides whether to also POST /sync/history/remove."""
        self._current()
        tid = int(tmdb_id)
        self.trakt_movies.discard(tid)
        self.local_movies.discard(tid)
        self._save()

    def mark_episode_local(self, show_tmdb_id: int,
                           season: int, episode: int) -> None:
        self._current()
        eps = self.local_episodes.setdefault(int(show_tmdb_id), set())
        eps.add((int(season), int(episode)))
        self._save()

    def mark_episodes_local(self, show_tmdb_id: int | None,
                            pairs: list[tuple[int, int]],
                            stream_ids: list[int]) -> None:
        """Several episodes marked at once, saved once: a series' whole mark
        turned into marks of their own (TMDB's season and number where the
        show is known, else the episodes' own ids)."""
        self._current()
        known = bool(pairs) and isinstance(show_tmdb_id, int)
        if known and isinstance(show_tmdb_id, int):
            eps = self.local_episodes.setdefault(show_tmdb_id, set())
            eps.update((int(s), int(e)) for s, e in pairs)
        for i in stream_ids:
            self._mark_stream("episode", self.local_episode_streams, int(i))
        if known or stream_ids:
            self._save()

    # -- local -> Trakt push (cross-device sync of local-only marks) ----------

    def pending_trakt_pushes(self) -> tuple[list[int],
                                            list[tuple[int, int, int]]]:
        """Local marks that carry a TMDB id but Trakt doesn't know about
        yet - the set the periodic sync should POST up so a title first
        marked 'seen (local)' also lands on the user's Trakt account.
        Stream-id-only marks (no TMDB match) are intentionally excluded:
        Trakt's API is tmdb-keyed and has nothing to receive them."""
        movies = sorted(self.local_movies - self.trakt_movies)
        episodes: list[tuple[int, int, int]] = []
        for show_id, pairs in self.local_episodes.items():
            already = self.trakt_episodes.get(show_id) or set()
            for season, episode in sorted(pairs - already):
                episodes.append((show_id, season, episode))
        return movies, episodes

    def mark_movie_synced(self, tmdb_id: int) -> None:
        """A local movie mark has been accepted by Trakt: promote it to
        the Trakt layer so the next sync's pull keeps it and we never
        POST it a second time (which would add a duplicate watch)."""
        self._current()
        tid = int(tmdb_id)
        self.local_movies.discard(tid)
        self.trakt_movies.add(tid)
        self._save()

    def mark_episode_synced(self, show_tmdb_id: int,
                            season: int, episode: int) -> None:
        self._current()
        sid = int(show_tmdb_id)
        key = (int(season), int(episode))
        eps = self.local_episodes.get(sid)
        if eps:
            eps.discard(key)
            if not eps:
                del self.local_episodes[sid]
        self.trakt_episodes.setdefault(sid, set()).add(key)
        self._save()

    def unmark_episode(self, show_tmdb_id: int,
                       season: int, episode: int) -> None:
        self._current()
        sid = int(show_tmdb_id)
        key = (int(season), int(episode))
        for layer in (self.trakt_episodes, self.local_episodes):
            eps = layer.get(sid)
            if eps and key in eps:
                eps.discard(key)
                if not eps:
                    del layer[sid]
        self._save()

    # -- predicates the delegate calls once per paint ------------------------

    def is_movie_watched(self, tmdb_id: int | None) -> bool:
        return isinstance(tmdb_id, int) and tmdb_id in self.movies

    def is_episode_watched(self, show_tmdb_id: int | None,
                           season: int | None,
                           episode: int | None) -> bool:
        if not isinstance(show_tmdb_id, int):
            return False
        if not isinstance(season, int) or not isinstance(episode, int):
            return False
        return (season, episode) in self.episodes_for(show_tmdb_id)

    def show_watched_count(self, show_tmdb_id: int | None) -> int:
        if not isinstance(show_tmdb_id, int):
            return 0
        return len(self.episodes_for(show_tmdb_id))

    # -- stream-id-based local marks (used when TMDB hasn't resolved) ---------

    def _mark_stream(self, kind: str, ids: set[int], stream_id: int,
                     source: str | None = None) -> None:
        used, _there = self._source_of(source)
        # One an older version kept, for no source, goes on counting for them
        # all: said to be this one's, another's title would lose its mark.
        if used and (stream_id not in ids or stream_id in self.stream_sources.get(kind, {})):
            self.stream_sources.setdefault(kind, {}).setdefault(stream_id, set()).add(used)
        ids.add(stream_id)

    def _unmark_stream(self, kind: str, ids: set[int], stream_id: int,
                       source: str | None = None) -> None:
        used, there = self._source_of(source)
        marks = self.stream_sources.get(kind, {})
        # The other sources' own marks of that id stay.
        left = {s for s in marks.get(stream_id, ()) if s != used and s in there}
        if left:
            marks[stream_id] = left
            return
        marks.pop(stream_id, None)
        ids.discard(stream_id)

    def _stream_marked(self, kind: str, ids: set[int], stream_id: int | None,
                       source: str | None = None) -> bool:
        if not isinstance(stream_id, int) or stream_id not in ids:
            return False
        own = self.stream_sources.get(kind, {}).get(stream_id)
        used, there = self._source_of(source)
        if not own:
            return True             # an older version's, for no source: counts for all
        return used in own or not any(s in there for s in own)

    def mark_movie_local_by_stream(self, stream_id: int, source: str | None = None) -> None:
        self._current()
        self._mark_stream("movie", self.local_movie_streams, int(stream_id), source)
        self._save()

    def unmark_movie_by_stream(self, stream_id: int, source: str | None = None) -> None:
        self._current()
        self._unmark_stream("movie", self.local_movie_streams, int(stream_id), source)
        self._save()

    def is_movie_watched_by_stream(self, stream_id: int | None,
                                   source: str | None = None) -> bool:
        return self._stream_marked("movie", self.local_movie_streams, stream_id, source)

    def mark_series_local_by_stream(self, series_id: int, source: str | None = None) -> None:
        self._current()
        self._mark_stream("series", self.local_series_streams, int(series_id), source)
        self._save()

    # -- whole-show 'seen the series' marks (tmdb-keyed, push to Trakt) --------

    def mark_show_local(self, show_tmdb_id: int) -> None:
        self._current()
        self.local_shows.add(int(show_tmdb_id))
        self._save()

    def unmark_show(self, show_tmdb_id: int) -> None:
        self._current()
        tid = int(show_tmdb_id)
        self.local_shows.discard(tid)
        self.synced_shows.discard(tid)
        self._save()

    def pending_show_pushes(self) -> list[int]:
        """Whole-show local marks not yet pushed to Trakt."""
        return sorted(self.local_shows - self.synced_shows)

    def mark_show_synced(self, show_tmdb_id: int) -> None:
        self._current()
        tid = int(show_tmdb_id)
        self.local_shows.add(tid)
        self.synced_shows.add(tid)
        self._save()

    def unmark_series_by_stream(self, series_id: int, source: str | None = None) -> None:
        self._current()
        self._unmark_stream("series", self.local_series_streams, int(series_id), source)
        self._save()

    def is_series_watched_by_stream(self, series_id: int | None,
                                    source: str | None = None) -> bool:
        return self._stream_marked("series", self.local_series_streams, series_id, source)

    def mark_episode_local_by_stream(self, episode_id: int) -> None:
        self._current()
        self._mark_stream("episode", self.local_episode_streams, int(episode_id))
        self._save()

    def unmark_episode_by_stream(self, episode_id: int) -> None:
        self._current()
        self._unmark_stream("episode", self.local_episode_streams, int(episode_id))
        self._save()

    def unmark_episodes_by_stream(self, episode_ids: list[int]) -> None:
        """Several episodes' own marks lifted at once, saved once (a whole
        series unmarked)."""
        self._current()
        ids = {int(i) for i in episode_ids} & self.local_episode_streams
        if ids:
            for i in ids:
                self._unmark_stream("episode", self.local_episode_streams, i)
            self._save()

    def is_episode_watched_by_stream(self, episode_id: int | None) -> bool:
        return self._stream_marked("episode", self.local_episode_streams, episode_id)

    # -- local watched snapshots (the 'Watched -> Local' list) ---------------

    def _snapshot(self, item: dict, kind: str, tmdb_id: int | None) -> dict:
        snap = {
            "name": item.get("name") or item.get("title"),
            "title": item.get("title") or item.get("name"),
            "stream_id": item.get("stream_id"),
            "series_id": item.get("series_id"),
            "container_extension": item.get("container_extension"),
            "stream_icon": item.get("stream_icon"),
            "cover": item.get("cover"),
            "category_id": item.get("category_id"),
            "_kind": kind,
            "_tmdb_id": tmdb_id,
            "_source": item.get("_source") or self.place()[0] or None,
        }
        return {k: v for k, v in snap.items() if v is not None}

    def _same_item(self, a: dict, kind: str, tmdb_id: int | None,
                   ident, source: str | None = None) -> bool:
        if a.get("_kind") != kind:
            return False
        if isinstance(tmdb_id, int) and a.get("_tmdb_id") == tmdb_id:
            return True
        id_field = "stream_id" if kind == "vod" else "series_id"
        return ident is not None and a.get(id_field) == ident and self.is_here(a, source)

    def add_local_item(self, item: dict, kind: str,
                       tmdb_id: int | None) -> None:
        """Record (or refresh) a locally-watched movie/series snapshot -
        one row per title. kind is 'vod' or 'series'."""
        self._current()
        ident = (item.get("stream_id") if kind == "vod"
                 else item.get("series_id"))
        self.local_items = [
            x for x in self.local_items
            if not self._same_item(x, kind, tmdb_id, ident, item.get("_source"))]
        self.local_items.insert(0, self._snapshot(item, kind, tmdb_id))
        self._save()

    def remove_local_item(self, kind: str, tmdb_id: int | None,
                          ident, source: str | None = None) -> None:
        self._current()
        self.local_items = [
            x for x in self.local_items
            if not self._same_item(x, kind, tmdb_id, ident, source)]
        self._save()

    def local_watched_items(self) -> list[dict]:
        return list(self.local_items)

    def _empty(self) -> None:
        self.trakt_movies = set()
        self.local_movies = set()
        self.trakt_episodes = {}
        self.local_episodes = {}
        self.local_movie_streams = set()
        self.local_series_streams = set()
        self.local_episode_streams = set()
        self.stream_sources = {}
        self.local_shows = set()
        self.synced_shows = set()
        self.local_items = []
        self.trakt_movie_titles = {}
        self.trakt_show_titles = {}
        self.last_sync_at = 0

    def clear(self) -> None:
        self._empty()
        self._text = ""
        self.settings.remove("trakt_watched_cache")


class WatchlistStore(_BySource):
    """'Watch later' list. Each entry is a full provider item dict so
    the sidebar's Watch Later category can render straight from the
    store without another vod_streams / series_list round-trip. Trakt
    ids come along for the ride so a Trakt-side add/remove has
    something to POST."""

    def __init__(self, settings: QSettings) -> None:
        self.settings = settings
        # kind ("movie" | "show") -> list of item dicts (newest first).
        self.movies: list[dict] = []
        self.shows: list[dict] = []
        # Sets of tmdb-ids known to Trakt (populated by replace()),
        # used to answer 'is on Trakt watchlist' for the badge in the
        # right-click menu.
        self.trakt_movies: set[int] = set()
        self.trakt_shows: set[int] = set()
        #: Those of the titles kept here that have been on the account: one
        #: gone from it since was taken off it - on the phone, on its site,
        #: watched - and is not put back (pending_trakt_pushes).
        self.been_movies: set[int] = set()
        self.been_shows: set[int] = set()
        self.last_sync_at: int = 0
        self._load()

    def _load(self) -> None:
        self._text = str(self.settings.value("trakt_watchlist_cache", "") or "")
        if not self._text:
            return
        try:
            data = json.loads(self._text)
        except (ValueError, TypeError):
            return
        if not isinstance(data, dict):
            return
        self.movies = _dict_list(data.get("movies"))
        self.shows = _dict_list(data.get("shows"))
        self.trakt_movies = _int_set(data.get("trakt_movies"))
        self.trakt_shows = _int_set(data.get("trakt_shows"))
        # A list from before they were kept: what was on it at the last sync.
        self.been_movies = _int_set(data.get("been_movies", data.get("trakt_movies")))
        self.been_shows = _int_set(data.get("been_shows", data.get("trakt_shows")))
        try:
            self.last_sync_at = int(data.get("last_sync_at") or 0)
        except (ValueError, TypeError):
            self.last_sync_at = 0

    def _current(self) -> None:
        """What is stored, where another window wrote it since."""
        if stored_now(self.settings, "trakt_watchlist_cache") != self._text:
            self._empty()
            self._load()

    def _save(self) -> None:
        payload = {
            "movies": self.movies,
            "shows": self.shows,
            "trakt_movies": sorted(self.trakt_movies),
            "trakt_shows": sorted(self.trakt_shows),
            "been_movies": sorted(self.been_movies),
            "been_shows": sorted(self.been_shows),
            "last_sync_at": self.last_sync_at,
        }
        self._text = json.dumps(payload, separators=(",", ":"))
        self.settings.setValue("trakt_watchlist_cache", self._text)

    # -- Trakt-sync layer ---------------------------------------------------

    def replace(self, movies: list[int], shows: list[int]) -> None:
        """Rebuild the known-on-Trakt sets. Doesn't touch the item
        snapshots the user added locally - that's a separate concern."""
        self._current()
        self.trakt_movies = set(movies)
        self.trakt_shows = set(shows)
        self.been_movies = (self.been_movies | self.trakt_movies) & {
            m.get("_tmdb_id") for m in self.movies}
        self.been_shows = (self.been_shows | self.trakt_shows) & {
            x.get("_tmdb_id") for x in self.shows}
        self.last_sync_at = int(datetime.now().timestamp())
        self._save()

    def forget_account(self) -> None:
        """Signed out: the next account has had none of it."""
        self._current()
        self.been_movies, self.been_shows = set(), set()
        self._save()

    # -- lookups ------------------------------------------------------------

    def _match(self, item: dict, tmdb_id: int | None,
               stream_id: int | None, source: str | None = None) -> bool:
        if isinstance(tmdb_id, int) and item.get("_tmdb_id") == tmdb_id:
            return True
        if isinstance(stream_id, int) and self.is_here(item, source):
            for key in ("stream_id", "series_id"):
                if item.get(key) == stream_id:
                    return True
        return False

    def has_movie(self, tmdb_id: int | None,
                  stream_id: int | None = None, source: str | None = None) -> bool:
        if isinstance(tmdb_id, int) and tmdb_id in self.trakt_movies:
            return True
        return any(self._match(m, tmdb_id, stream_id, source) for m in self.movies)

    def has_show(self, tmdb_id: int | None,
                 stream_id: int | None = None, source: str | None = None) -> bool:
        if isinstance(tmdb_id, int) and tmdb_id in self.trakt_shows:
            return True
        return any(self._match(s, tmdb_id, stream_id, source) for s in self.shows)

    # -- add / remove ------------------------------------------------------

    def _make_entry(self, item: dict, tmdb_id: int | None) -> dict:
        """Store a shallow snapshot of just the fields the delegate
        and playback code touch, so a bulky provider payload doesn't
        blow up QSettings JSON."""
        snap = {
            "name": item.get("name") or item.get("title"),
            "title": item.get("title") or item.get("name"),
            "stream_id": item.get("stream_id"),
            "series_id": item.get("series_id"),
            "container_extension": item.get("container_extension"),
            "stream_icon": item.get("stream_icon"),
            "cover": item.get("cover"),
            "category_id": item.get("category_id"),
            "_tmdb_id": tmdb_id,
            "_source": item.get("_source") or self.place()[0] or None,
        }
        return {k: v for k, v in snap.items() if v is not None}


    def add_movie_local(self, item: dict, tmdb_id: int | None) -> None:
        self._current()
        if self.has_movie(tmdb_id, item.get("stream_id"), item.get("_source")):
            return
        self.movies.insert(0, self._make_entry(item, tmdb_id))
        self.been_movies -= {tmdb_id}       # added anew: for the account too
        self._save()

    def add_show_local(self, item: dict, tmdb_id: int | None) -> None:
        self._current()
        if self.has_show(tmdb_id, item.get("series_id"), item.get("_source")):
            return
        self.shows.insert(0, self._make_entry(item, tmdb_id))
        self.been_shows -= {tmdb_id}
        self._save()

    # -- local -> Trakt push -------------------------------------------------

    def pending_trakt_pushes(self) -> tuple[list[int], list[int]]:
        """TMDB ids of locally-added Watch Later entries that Trakt
        has never had, so the periodic sync can POST them up. One it had
        and has no more was removed there, and stays so."""
        movies = sorted({
            m["_tmdb_id"] for m in self.movies
            if isinstance(m.get("_tmdb_id"), int)
            and m["_tmdb_id"] not in self.trakt_movies | self.been_movies})
        shows = sorted({
            s["_tmdb_id"] for s in self.shows
            if isinstance(s.get("_tmdb_id"), int)
            and s["_tmdb_id"] not in self.trakt_shows | self.been_shows})
        return movies, shows

    def mark_movie_synced(self, tmdb_id: int) -> None:
        self._current()
        self.trakt_movies.add(int(tmdb_id))
        self._save()

    def mark_show_synced(self, tmdb_id: int) -> None:
        self._current()
        self.trakt_shows.add(int(tmdb_id))
        self._save()

    def remove_movie(self, tmdb_id: int | None,
                     stream_id: int | None = None, source: str | None = None) -> None:
        self._current()
        if isinstance(tmdb_id, int):
            self.trakt_movies.discard(tmdb_id)
        self.movies = [m for m in self.movies
                       if not self._match(m, tmdb_id, stream_id, source)]
        self._save()

    def remove_show(self, tmdb_id: int | None,
                    stream_id: int | None = None, source: str | None = None) -> None:
        self._current()
        if isinstance(tmdb_id, int):
            self.trakt_shows.discard(tmdb_id)
        self.shows = [s for s in self.shows
                      if not self._match(s, tmdb_id, stream_id, source)]
        self._save()

    def _empty(self) -> None:
        self.movies = []
        self.shows = []
        self.trakt_movies = set()
        self.trakt_shows = set()
        self.been_movies = set()
        self.been_shows = set()
        self.last_sync_at = 0

    def clear(self) -> None:
        self._empty()
        self._text = ""
        self.settings.remove("trakt_watchlist_cache")


def episode_rows(info: Any) -> list[dict]:
    """Every episode in a get_series_info answer, slimmed to what a new
    episode needs: id, season, number, title, when the provider added it.
    Panels answer with seasons as a dict, or occasionally a flat list."""
    eps = (info or {}).get("episodes") if isinstance(info, dict) else None
    if isinstance(eps, dict):
        groups = list(eps.items())
    elif isinstance(eps, list):
        groups = [(None, eps)]
    else:
        return []
    out = []
    for season, items in groups:
        for ep in items or []:
            if not isinstance(ep, dict) or ep.get("id") in (None, ""):
                continue
            try:
                added = int(ep.get("added") or 0)
            except (TypeError, ValueError):
                added = 0
            out.append({"id": str(ep["id"]),
                        "season": str(ep.get("season") or season or ""),
                        "episode_num": str(ep.get("episode_num") or ""),
                        "title": str(ep.get("title") or ""),
                        "added": added})
    return out


def series_about(info: Any) -> dict:
    """What a provider's answer about a series says of the series itself, as
    a followed one is kept (FollowedSeriesStore)."""
    got = info.get("info") if isinstance(info, dict) else None
    got = got if isinstance(got, dict) else {}
    return {k: got[k] for k in ("name", "title", "cover", "stream_icon", "category_id")
            if isinstance(got.get(k), (str, int)) and not isinstance(got[k], bool) and got[k] != ""}


class FollowedSeriesStore:
    """Series being followed, and their episodes that arrived since the user
    last looked. Per playlist: a series id means nothing on another provider.

    Each entry keeps a slim snapshot of the series (enough to open it and
    draw its card), the episode ids already seen, and the new ones. The first
    look after following only learns what is there: everything already out
    is not news.
    """

    MAX_NEW = 50

    def __init__(self, settings: QSettings, playlist_id: str | None = None):
        self.settings = settings
        self._key = (f"followed_series_{playlist_id}" if playlist_id
                     else "followed_series")
        self.reload()

    def reload(self) -> None:
        self._text = str(self.settings.value(self._key, "") or "")
        self.series: dict[str, dict] = {}
        try:
            data = json.loads(self._text or "{}")
        except (ValueError, TypeError):
            data = {}
        if isinstance(data, dict):
            self.series = {str(k): v for k, v in data.items()
                           if isinstance(v, dict)
                           and isinstance(v.get("snap"), dict)}

    def _save(self) -> None:
        self._text = json.dumps(self.series, separators=(",", ":"))
        self.settings.setValue(self._key, self._text)

    def _current(self) -> None:
        """What is stored, where something else wrote it since (sync): a
        provider's answer that comes after never puts the old list back."""
        if stored_now(self.settings, self._key) != self._text:
            self.reload()

    def take(self, came: Collection[str], went: Collection[str]) -> bool:
        """The series followed (*came*) and followed no more (*went*) on
        another device (core/sync.py). One that came has no name and no
        episodes until the provider is asked: the first look learns both, and
        what is out by then is no news. True when anything changed."""
        self._current()
        new = [sid for sid in sorted(came) if sid not in self.series]
        gone = [sid for sid in went if sid in self.series]
        for sid in new:
            number = digits(sid)
            self.series[sid] = {
                "snap": {"series_id": number if number is not None and str(number) == sid else sid},
                "known": [], "new": [], "primed": False, "checked": 0}
        self._take_out(gone, bool(new))
        return bool(new or gone)

    def nameless(self) -> list[str]:
        """Those that came from another device and were not asked about yet."""
        return [sid for sid in self.series if not self.title(sid)]

    def title(self, series_id: Any) -> str:
        snap = (self.series.get(str(series_id)) or {}).get("snap") or {}
        return str(snap.get("name") or snap.get("title") or "")

    def is_followed(self, series_id: Any) -> bool:
        return series_id is not None and str(series_id) in self.series

    def ids(self) -> list[str]:
        return list(self.series)

    def snapshot(self, series_id: Any) -> dict:
        return dict((self.series.get(str(series_id)) or {}).get("snap") or {})

    def new_ids(self, series_id: Any) -> list[str]:
        entry = self.series.get(str(series_id)) or {}
        return [e.get("id") for e in entry.get("new") or []]

    def due(self, now: float, min_age: float) -> list[str]:
        """Series with no answer within *min_age* seconds, the longest
        untried first: one that fails every time never keeps those behind it
        from their turn."""
        rows = [(max(int(e.get("checked") or 0), int(e.get("tried") or 0)), sid)
                for sid, e in self.series.items()
                if now - int(e.get("checked") or 0) >= min_age]
        return [sid for _tried, sid in sorted(rows)]

    def trying(self, sids: Iterable[str], now: float) -> None:
        """*sids* are asked about now, whatever comes of it ("checked" is
        when an answer came)."""
        self._current()
        asked = [self.series[s] for s in sids if s in self.series]
        for entry in asked:
            entry["tried"] = int(now)
        if asked:
            self._save()

    def follow(self, item: dict) -> None:
        sid = item.get("series_id")
        self._current()
        if sid is None or self.is_followed(sid):
            return
        snap = {k: item.get(k) for k in (
            "series_id", "name", "title", "cover", "stream_icon",
            "category_id", "_tmdb_id") if item.get(k) is not None}
        self.series[str(sid)] = {"snap": snap, "known": [], "new": [],
                                 "primed": False, "checked": 0}
        self._save()

    def unfollow(self, series_id: Any) -> None:
        self._current()
        self._take_out([str(series_id)])

    def _take_out(self, sids: Collection[str], changed: bool = False) -> None:
        """*sids* followed no more, all saved once (*changed*: there is more
        to save)."""
        out = set(sids)
        kept = {k: v for k, v in self.series.items() if k not in out}
        if changed or len(kept) != len(self.series):
            self.series = kept
            self._save()
        if not out:
            return
        # Nor kept in the first profile's copy under the old name
        # (core/profiles.left_behind).
        from .profiles import drop_left_behind
        drop_left_behind(self.settings, self._key,
                         lambda d: {k: v for k, v in d.items() if k not in out}
                         if isinstance(d, dict) else d)

    def update(self, series_id: Any, info: Any,
               now: float | None = None) -> list[dict]:
        """Record what the provider lists now; return the episodes that
        are new since the last look (none on the first one)."""
        return self.update_rows(series_id, episode_rows(info), now)

    def update_rows(self, series_id: Any, eps: list[dict],
                    now: float | None = None, about: dict | None = None) -> list[dict]:
        """update(), from episode_rows() already taken - the background
        check slims each answer on its own thread. *about*: what the answer
        says of the series (series_about()), for one that has no name yet."""
        self._current()
        entry = self.series.get(str(series_id))
        if entry is None:
            return []
        if about and not self.title(series_id):
            entry["snap"] = {**about, **entry["snap"]}
            self._save()
        if not eps:
            # An empty answer is a provider hiccup, not a series that lost
            # every episode - and treating it as one would announce the
            # whole series as new the next time it answered properly.
            return []
        entry["checked"] = int(now if now is not None else time.time())
        ids = {e["id"] for e in eps}
        if not entry.get("primed"):
            entry["known"] = sorted(ids)
            entry["primed"] = True
            self._save()
            return []
        known = set(entry.get("known") or [])
        fresh = [e for e in eps if e["id"] not in known]
        entry["known"] = sorted(known | ids)
        if fresh:
            have = {e.get("id") for e in entry.get("new") or []}
            entry["new"] = ((entry.get("new") or [])
                            + [e for e in fresh if e["id"] not in have]
                            )[-self.MAX_NEW:]
        self._save()
        return fresh

    def seen(self, series_id: Any, info: Any = None) -> None:
        """The series was opened: its new episodes are new no longer, and
        what it lists now is known."""
        self._current()
        entry = self.series.get(str(series_id))
        if entry is None:
            return
        if info is not None:
            ids = {e["id"] for e in episode_rows(info)}
            if ids:
                entry["known"] = sorted(set(entry.get("known") or []) | ids)
                entry["primed"] = True
        if entry.get("new") or info is not None:
            entry["new"] = []
            self._save()

    def with_new(self) -> list[dict]:
        """{snap, new} for every series with something new, the most
        recently added first."""
        rows = [(e["snap"], e.get("new") or []) for sid, e in self.series.items()
                if e.get("new") and self.title(sid)]
        rows.sort(key=lambda r: max((x.get("added") or 0) for x in r[1]),
                  reverse=True)
        return [{"snap": s, "new": n} for s, n in rows]
