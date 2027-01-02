"""ResumeStore: remember how far into a title the user watched.

A small window-agnostic persistence service. It owns the resume-position
dict and its JSON storage in QSettings, plus the rule for when a position
is worth keeping. The window still reads the live position/duration from
the player and shows the "resume or restart?" dialog - this store only
decides what to persist and what offset a title should resume from.
"""

from __future__ import annotations

import hashlib
import json
import ntpath
import os
import time
from typing import Any

from ..core import privacy
from ..core.library import AUDIO_EXTS
from ..core.names import collapse_repeats
from ..core.series_view import without_series

# Local songs start at the beginning, including in an album queue.
# Keep audiobook positions and leave old song positions untouched on disk.
_SONGS = tuple(ext for ext in AUDIO_EXTS if ext != ".m4b")


def is_song(group: str | None, key: object) -> bool:
    return group == "local" and isinstance(key, str) and key.lower().endswith(_SONGS)


# When a file's point went - finished, started over, taken off the list -, so an
# older place a device kept offline does not come back (server_library.report_left).
# Under a hash: a file taken off the list is not named here. The newest alone.
_ENDED = "ended:"
ENDED_MAX = 300


def _ended_key(group: str, key: Any) -> str:
    path = os.path.normcase(os.path.normpath(str(key)))
    return _ENDED + hashlib.sha256(f"{group}:{path}".encode("utf-8", "replace")).hexdigest()[:24]


#: Windows: a path is one file however its letters and slashes are written.
#: Elsewhere two spellings are two files.
_ONE_SPELLING = os.name == "nt"


def _spelled(rkey: str) -> str:
    """A kept key as two spellings of one file's compare: a file's own on
    Windows, any other as it is."""
    if not _ONE_SPELLING or not rkey.startswith("local:"):
        return rkey
    return "local:" + ntpath.normcase(ntpath.normpath(rkey[len("local:"):]))


# Fields worth keeping in a resume snapshot so the "Continue watching" list
# can render a row (and replay it) without re-fetching the provider.
# _key and _url matter for rows that came from History: those carry no
# provider stream_id, so dropping them left a snapshot with NO identity (its
# history entry then got key=None and stacked up as a DUPLICATE that could not
# resume) and no way to build a URL (Continue watching played
# /movie/user/pass/None.mp4 -> stream error).
# _ms_id: a media server's own id of the title, so what plays from this list
# is still reported to the server (ui/mw_media.py).
_SNAP_FIELDS = ("name", "title", "stream_id", "series_id", "id",
                "container_extension", "stream_icon", "cover", "category_id",
                "season", "episode_num", "_tmdb_id", "_key", "_url", "_ms_id")
# Series-context fields kept for an episode so it can be replayed from the
# flat Continue-watching list (episode_url needs the series id) and so the row
# can show the series' name + artwork instead of a bare episode title.
# category_id lets backing out of the episode list land in the series' own
# category after a continue-watching drill.
_CTX_FIELDS = ("series_id", "name", "title", "cover", "stream_icon",
               "category_id", "_tmdb_id")


def kept_of(item: Any, ctx: Any) -> dict[str, dict]:
    """What a resume point keeps of a title and its series - for one kept
    later than it plays (ui/mw_own_window.py): {"item": ..., "ctx": ...}."""
    return {name: {k: got[k] for k in fields if got.get(k) is not None}
            for name, got, fields in (("item", item, _SNAP_FIELDS), ("ctx", ctx, _CTX_FIELDS))
            if isinstance(got, dict)}


class ResumeStore:
    """Persisted resume points backing 'Continue watching' (JSON on disk)."""
    # Playback kinds whose position is worth remembering, mapped to the
    # storage group prefix used in the persisted keys.
    # The play kind the window uses -> the group positions are filed under.
    # "local" was missing here, so a local file recorded its position under
    # group "local" and then looked it up under nothing: every play started
    # from the beginning however well the rest of the chain worked.
    _KIND_TO_GROUP = {"movie": "vod", "episode": "episode",
                      "recording": "rec", "local": "local"}

    def __init__(self, settings, playlist_id: str | None) -> None:
        self._settings = settings
        self._key = (f"resume_positions_{playlist_id}" if playlist_id
                     else "resume_positions")
        self._raw: Any = None
        self._data: dict = {}
        #: The key each file's point is kept under, by its one spelling.
        self._under: dict[str, str] = {}
        self._fresh()

    def _fresh(self, look: bool = False) -> None:
        """What is kept now taken in, when another hand wrote it since: the
        home server's for a paired device (services/server_resume.py), on
        this computer's own file - the window's own store and the server's
        each write what the other wrote too, never over it. *look*: the
        file read again first (QSettings.sync), as a write does - another
        process's change is seen only then."""
        if look:
            sync = getattr(self._settings, "sync", None)
            if callable(sync):
                try:
                    sync()
                except Exception:  # noqa: BLE001 - what the object has, then
                    pass
        try:
            raw = self._settings.value(self._key, "") or ""
        except Exception:  # noqa: BLE001 - what was read before, then
            return
        if raw == self._raw:
            return
        try:
            data = json.loads(raw or "{}")
        except (ValueError, TypeError):
            data = None
        self._raw = raw
        self._data = data if isinstance(data, dict) else {}
        self._one_each()

    def _one_each(self) -> None:
        """Points kept under several spellings of one file made one, the
        later standing - none where the file was finished since."""
        self._under = {}
        if not _ONE_SPELLING:
            return
        for rkey in [k for k in self._data if str(k).startswith("local:")]:
            one = _spelled(rkey)
            had = self._under.get(one)
            if had is not None and self._ts(had) > self._ts(rkey) \
                    or 0 < self.ended_at("local", rkey[len("local:"):]) >= self._ts(rkey):
                del self._data[rkey]
                continue
            if had is not None:
                del self._data[had]
            self._under[one] = rkey

    def _kept_as(self, group: str | None, key: Any) -> str:
        """The key the point of *group:key* is kept under, its own if none is."""
        rkey = f"{group}:{key}"
        return self._under.get(_spelled(rkey), rkey) if _ONE_SPELLING else rkey

    def _take(self, group: str | None, key: Any) -> Any:
        """The point of *group:key* taken out."""
        rkey = self._kept_as(group, key)
        self._under.pop(_spelled(rkey), None)
        return self._data.pop(rkey, None)

    def _put(self, rkey: str, entry: Any) -> None:
        self._data[rkey] = entry
        if _ONE_SPELLING and rkey.startswith("local:"):
            self._under[_spelled(rkey)] = rkey

    def _write(self) -> None:
        text = json.dumps(self._data)
        self._settings.setValue(self._key, text)
        self._raw = text

    def record(self, group: str, key, pos: float, dur: float,
               item: dict | None = None,
               series_ctx: dict | None = None, at: int | None = None) -> None:
        """Store (or drop) a resume point for *group:key*. Positions in the
        first minute or past 95% of the runtime are dropped, not saved - the
        user is effectively at the start or the end. For movies and episodes an
        *item* snapshot is kept (plus the episode's *series_ctx*) so the
        'Continue watching' list can render and replay it. *at*: when it was
        left there, now unless said."""
        if is_song(group, key) or privacy.private_key(key):
            # Private viewing, or the private playback of this title going
            # on after it ended: where it stopped is not kept - the store's
            # own check, whoever calls.
            return
        self._fresh(look=True)
        rkey = f"{group}:{key}"
        if dur > 0 and 60 < pos < dur * 0.95:
            entry: dict[str, Any] = {"pos": round(pos), "dur": round(dur),
                                     "ts": int(time.time()) if at is None else at}
            if group in ("vod", "episode") and item:
                snap = {k: item[k] for k in _SNAP_FIELDS
                        if item.get(k) is not None}
                sname = (series_ctx or {}).get("name") or (series_ctx or {}).get("title")
                if isinstance(snap.get("name"), str):
                    snap["name"] = collapse_repeats(snap["name"])
                if group == "episode" and sname and snap.get("name"):
                    # The episode's own name: a Continue watching row has the
                    # series' in front, and kept so it would say it twice.
                    snap["name"] = without_series(str(snap["name"]), str(sname)) or snap["name"]
                if snap:
                    entry["item"] = snap
                if group == "episode" and series_ctx:
                    ctx = {k: series_ctx[k] for k in _CTX_FIELDS
                           if series_ctx.get(k) is not None}
                    if ctx:
                        entry["ctx"] = ctx
            else:
                # Preserve any existing snapshot when we only have position.
                old = self._data.get(self._kept_as(group, key)) or {}
                if old.get("item"):
                    entry["item"] = old["item"]
                if old.get("ctx"):
                    entry["ctx"] = old["ctx"]
            self._take(group, key)
            self._put(rkey, entry)
            if group == "local":
                self._data.pop(_ended_key(group, key), None)
        else:
            self._take(group, key)
            self._end(group, key, at)
        self._write()

    def _end(self, group: str, key: Any, at: int | None = None) -> None:
        """A file's point is gone since *at*, now unless said."""
        if group != "local":
            return
        when = int(time.time()) if at is None else at
        self._data[_ended_key(group, key)] = {"ts": max(when, self.ended_at(group, key))}
        ended = sorted((k for k in self._data if str(k).startswith(_ENDED)),
                       key=self._ts, reverse=True)
        for k in ended[ENDED_MAX:]:
            del self._data[k]

    def _ts(self, rkey: str) -> int:
        try:
            return int((self._data.get(rkey) or {}).get("ts") or 0)
        except (AttributeError, TypeError, ValueError):
            return 0

    def ended_at(self, group: str, key: Any) -> int:
        """When a file's point went (Unix time), 0 when that is not known:
        a place left before then is not taken."""
        return self._ts(_ended_key(group, key))

    def continue_watching(self) -> list[dict]:
        """Partly-watched movies and episodes as list rows, newest first. Each
        row carries the saved snapshot plus _resume_pos / _resume_dur /
        _progress_pct (for the delegate's progress bar); episode rows also carry
        _series_ctx so they can be replayed from this flat list."""
        self._fresh()
        out: list[dict] = []
        for rkey, v in self._data.items():
            if not isinstance(v, dict):
                continue
            if rkey.startswith("vod:"):
                kind = "vod"
            elif rkey.startswith("episode:"):
                kind = "episode"
            else:
                continue
            snap = v.get("item")
            if not snap:
                continue
            dur = float(v.get("dur") or 0)
            pos = float(v.get("pos") or 0)
            row = dict(snap)
            row["_kind"] = kind
            row["_resume_pos"] = pos
            row["_resume_dur"] = dur
            row["_progress_pct"] = round(100 * pos / dur) if dur else 0
            row["_ts"] = int(v.get("ts") or 0)
            if kind == "episode":
                ctx = v.get("ctx") or {}
                row["_series_ctx"] = ctx
                # Episodes rarely carry their own artwork/name, so borrow the
                # series' so the row shows which show it is (poster + name).
                art = ctx.get("cover") or ctx.get("stream_icon")
                if art:
                    row.setdefault("stream_icon", art)
                    row.setdefault("cover", art)
                if ctx.get("_tmdb_id") is not None:
                    row.setdefault("_tmdb_id", ctx["_tmdb_id"])
                sname = ctx.get("name") or ctx.get("title")
                ep = row.get("name") or ""
                if sname:
                    # Once: the episode's own name without the series' in
                    # front - a row played from here was kept again with it,
                    # and the name grew a "Show · " every time.
                    ep = without_series(collapse_repeats(str(ep)), str(sname))
                    row["name"] = f"{sname} · {ep}" if ep else sname
                    # The cover pipeline resolves an episode's poster from the
                    # SERIES title (searching TMDB for "Show · S1 * E2 - ..."
                    # never matches). Drilled episode lists stamp this in
                    # _enter_series; stamp it here too so a Continue-watching
                    # row resolves the same stable series poster.
                    row.setdefault("_series_title", sname)
            out.append(row)
        out.sort(key=lambda r: r.get("_ts", 0), reverse=True)
        return out

    def clear(self, group: str, key) -> None:
        """Drop a single resume point (e.g. 'Remove from Continue watching')."""
        self._fresh(look=True)
        rkey = f"{group}:{key}"
        if self._take(group, key) is not None:
            self._end(group, key)
            self._write()
        # Nor kept in the first profile's copy under the old name
        # (core/profiles.left_behind).
        from ..core.profiles import drop_left_behind
        drop_left_behind(self._settings, self._key,
                         lambda d: {k: v for k, v in d.items() if _spelled(str(k)) != _spelled(rkey)}
                         if isinstance(d, dict) else d)

    def moved(self, old: str, new: str, kind: str = "recording") -> None:
        """A file renamed, moved or saved as MP4: where it got to, kept
        under its path, goes with it."""
        group = self._KIND_TO_GROUP.get(kind)
        self._fresh(look=True)
        saved = self._take(group, old)
        if saved is not None:
            self._put(f"{group}:{new}", saved)
            self._write()

    def _point(self, key: Any, kind: str) -> dict | None:
        group = self._KIND_TO_GROUP.get(kind)
        if not group or is_song(group, key):
            return None
        self._fresh()
        saved = self._data.get(self._kept_as(group, key))
        return saved if isinstance(saved, dict) else None

    def saved_position(self, key, kind: str) -> float:
        """The saved start offset in seconds for a title, or 0.0 when there
        is nothing worth resuming (unknown kind, no saved point, or a point
        too near the start)."""
        saved = self._point(key, kind)
        if not saved:
            return 0.0
        pos = float(saved.get("pos") or 0)
        return pos if pos > 60 else 0.0

    def progress(self, key, kind: str) -> tuple[float, float, int]:
        """(position, length, when kept) of a title's resume point in
        seconds and Unix time; zeros when there is none (a series' page
        draws its episodes' bars from it)."""
        saved = self._point(key, kind)
        if not isinstance(saved, dict):
            return 0.0, 0.0, 0
        try:
            return (float(saved.get("pos") or 0), float(saved.get("dur") or 0),
                    int(saved.get("ts") or 0))
        except (TypeError, ValueError):
            return 0.0, 0.0, 0

    def positions(self, group: str) -> list[tuple[str, float, float, int]]:
        """(key, position, length, when kept) of every resume point filed
        under *group* ("local": the files' own) - Mine's Continue lists
        them beside the films and episodes."""
        self._fresh()
        out: list[tuple[str, float, float, int]] = []
        head = f"{group}:"
        for rkey, v in self._data.items():
            if not str(rkey).startswith(head) or not isinstance(v, dict) or is_song(group, rkey):
                continue
            try:
                out.append((str(rkey)[len(head):], float(v.get("pos") or 0),
                            float(v.get("dur") or 0), int(v.get("ts") or 0)))
            except (TypeError, ValueError):
                continue
        return out

    def saved_at(self, key, kind: str) -> int:
        """When a title's resume point was kept here (Unix time), 0 for none:
        a media server's own point wins when it is newer."""
        saved = self._point(key, kind)
        try:
            return int((saved or {}).get("ts") or 0)
        except (TypeError, ValueError):
            return 0
