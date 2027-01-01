"""Opt-in looping channels on the paired API. Only the server chooses a file.

The guide and a play use the owner's saved clock and order. The client
quotes the start of the slot it saw, so a late seek never reads the next
video by mistake. No provider, resume store, play key or transcoder.
"""
from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass
from typing import Any

from ..core import optional_tools, privacy, profiles, safe_json, server_devices as sd
from ..core import virtual_channels as vc
from ..core.file_watch import Played
from . import server_rec

_SLOT = re.compile(r"virtual/([0-9a-f]{32})/([0-9]{1,14})")


def _owner(settings: Any) -> profiles.PinnedSettings | None:
    if privacy.private() or privacy.keeping_nothing() or settings.value("parental_pin_hash", ""):
        return None
    store = profiles.ProfileStore(settings)
    pid = str(settings.value(profiles.K_ACTIVE, "") or store.active_id)
    if pid or settings.value(profiles.K_LIST, ""):
        p = store.get(pid)
        if p is None or p.kids or p.has_pin:
            return None
    owner = profiles.PinnedSettings(settings, pid)
    return owner if optional_tools.enabled(owner, "virtual") else None


def can_share(settings: Any) -> bool:
    """The owner may turn sharing on. Turning it off needs no extra check."""
    owner = _owner(settings)
    if owner is None:
        return False
    if isinstance(settings, profiles.ProfileSettings):
        return owner.pid == profiles.active_id()
    return not isinstance(settings, profiles.PinnedSettings) or owner.pid == settings.pid


def permitted(api: Any, dev: sd.Device) -> bool:
    """A paired adult device. A chosen viewer cannot become a child's or expire."""
    if dev.local or dev.kids or not dev.may("watch") or dev.kind == sd.BROWSER:
        return False
    if dev.viewer:
        from .server_continue import viewer
        p = viewer(api, dev)
        return p is not None and not p.kids
    return True


def _roots(raw: Any) -> list[str]:
    if not isinstance(raw, str) or not raw or len(raw) > vc.MAX_BYTES:
        return []
    try:
        paths = safe_json.loads(raw)
    except ValueError:
        return []
    return [p for p in paths if isinstance(p, str)] if isinstance(paths, list) else []


@dataclass(frozen=True)
class _Snapshot:
    owner: str
    raw: str
    folders: str
    recordings: str


@dataclass(frozen=True)
class _Share:
    snapshot: _Snapshot
    channels: list[vc.Channel]
    roots: list[str]
    recordings: str
    busy: set[str] | None


def _snapshot(api: Any) -> _Snapshot | None:
    store = api.store
    with store.lock:
        settings = store.settings
        settings.sync()
        owner = _owner(settings)
        if owner is None or (api.home.host.kind == "window" and owner.pid != profiles.active_id()):
            return None
        return _Snapshot(owner.pid, owner.value(vc.KEY, ""), settings.value("local_dirs", ""),
                         str(settings.value("recordings_dir", "") or ""))


def _still_allowed(h: Any, dev: sd.Device, snapshot: _Snapshot) -> bool:
    """Recheck after waiting for the recorder, the disk and the source filters."""
    api = h.api
    if _snapshot(api) != snapshot:
        return False
    current = api.store.get(dev.id)
    return (current is not None and current.may("admin") == dev.may("admin")
            and current.may("recordings") == dev.may("recordings")
            and api.holds(current, h._token_now, str(h.client_address[0]))
            and permitted(api, current))


def _shared(api: Any, uid: str = "", previous: _Share | None = None) -> _Share | None:
    from .server_api import ApiError

    snapshot = _snapshot(api)
    if snapshot is None:
        return None
    # A running transfer can reuse its one decoded channel. Its settings
    # and the files still get checked every time.
    if previous is not None and previous.snapshot == snapshot:
        rows = previous.channels
        roots = previous.roots
    else:
        rows = [c for c in vc.decode(snapshot.raw) if c.shared and (not uid or c.uid == uid)]
        roots = _roots(snapshot.folders) if rows else []
    if not rows:
        return None
    # Ask for the live jobs on the recorder's own thread. Never wait for
    # the window while holding the settings lock.
    try:
        directory, busy = server_rec.call(api, server_rec.recorder_state)
    except ApiError as e:
        if e.code != "unavailable":
            raise
        # A server with no recorder can still share ordinary local videos.
        # Omit the recordings folder entirely when busy files are unknown.
        from ..core.app_folders import recordings
        directory = snapshot.recordings or recordings()
        busy = None
    return _Share(snapshot, rows, roots, directory, busy)


def _visible(api: Any, dev: sd.Device, share: _Share, videos: set[vc.Video]) -> set[vc.Video]:
    from ..core.recording import RecordingManager, read_info

    allowed = set()
    recordings: dict[vc.Video, tuple[str, bool]] = {}
    root = share.recordings
    for v in videos:
        if share.busy is not None and os.path.normcase(v.path) in share.busy:
            continue
        roots = [root] if v.recording else share.roots
        if vc.fingerprint(v.path, roots, ()) != (v.size, v.modified, v.device, v.inode):
            continue
        # A recordings folder registered in Local files still has all the
        # recorder's restrictions, including hidden channels.
        if not v.recording and not (root and os.path.normcase(v.path).startswith(
                os.path.normcase(os.path.join(root, "")))):
            allowed.add(v)
            continue
        if share.busy is None or not dev.may("recordings"):
            continue
        parts = os.path.relpath(v.path, root).split(os.sep)
        if (len(parts) > server_rec.DEPTH_MAX + 1 or any(p.startswith(".") for p in parts)
                or v.ext not in RecordingManager.VIDEO_EXTS
                or time.time() - v.modified / 1e9 < server_rec.SETTLE_S):
            continue
        info = read_info(v.path)
        recordings[v] = str(info.get("channel") or ""), info.get("hidden") is True
    admin = dev.may("admin")
    wanted = {name.casefold() for name, _hidden in recordings.values() if name}
    names = api.home.cached_recording_names(wanted) if wanted and not admin else set()
    allowed.update(v for v, (name, hidden) in recordings.items()
                   if server_rec.recording_visible(name, admin, names, hidden))
    return allowed


def _label(text: str) -> str:
    # A title may itself be the player's fallback file name.
    return "…" if "/" in text or "\\" in text or text.lower().endswith(vc.EXTENSIONS) else text


def _listing(h: Any, dev: sd.Device) -> dict[str, Any]:
    api = h.api
    share = _shared(api)
    now = time.time()
    items = []
    if share is not None:
        schedules = [(c, vc.guide(c, now)) for c in share.channels]
        allowed = _visible(api, dev, share, {s.video for _, slots in schedules for s in slots})
        for channel, slots in schedules:
            guide = []
            for slot in slots:
                if slot.video not in allowed:
                    break
                guide.append({"title": _label(slot.video.title), "start": slot.start,
                              "end": slot.end, "fmt": slot.video.ext[1:]})
            if guide:
                items.append({"id": channel.uid, "name": _label(channel.name), "guide": guide})
        if items and not _still_allowed(h, dev, share.snapshot):
            items.clear()
    return {"now": now, "items": items}


def _current(api: Any, dev: sd.Device, uid: str, start: str,
             previous: _Share | None = None) -> tuple[_Share, vc.Slot] | None:
    share = _shared(api, uid, previous)
    if share is None:
        return None
    slot = vc.at(share.channels[0], time.time())
    if (str(round(slot.start * 1000)) != start
            or not _visible(api, dev, share, {slot.video})):
        return None
    return share, slot


def _serve(h: Any, dev: sd.Device, uid: str, start: str, head: bool) -> None:
    from .server_api import ApiError

    api = h.api
    current = _current(api, dev, uid, start)
    if current is None:
        raise ApiError(404, "not_found", "no such programme")
    share, slot = current
    v = slot.video

    def alive() -> bool:
        try:
            now = _current(api, dev, uid, start, share)
            return (now is not None and now[0].snapshot.owner == share.snapshot.owner
                    and now[1] == slot and _still_allowed(h, dev, now[0].snapshot)
                    and slot.start <= time.time() < slot.end)
        except Exception:
            return False

    def check(fd: int, st: os.stat_result) -> bool:
        return ((st.st_size, st.st_mtime_ns, st.st_dev, st.st_ino)
                == (v.size, v.modified, v.device, v.inode)
                and vc.video_header(os.read(fd, 512)) and _still_allowed(h, dev, share.snapshot)
                and slot.start <= time.time() < slot.end)

    with api.home.media_traffic.reading(h, dev, "virtual", Played(v.path, v.title)):
        server_rec.serve_file(h, v, head=head, alive=alive, check=check)


def answer(h: Any, route: str, method: str, dev: sd.Device, q: dict[str, str]) -> bool:
    if route != "virtual" and not route.startswith("virtual/"):
        return False
    from .server_api import ApiError

    h._need(dev, "watch")
    if not permitted(h.api, dev):
        raise ApiError(403, "scope", "only a paired adult viewer may watch")
    match = _SLOT.fullmatch(route)
    if q or (route != "virtual" and not match):
        raise ApiError(404, "not_found", "no such programme")
    if match:
        h._only(method, "GET", "HEAD")
        _serve(h, dev, match[1], match[2], method == "HEAD")
    else:
        h._only(method, "GET")
        h._send(200, _listing(h, dev), compress=True)
    return True
