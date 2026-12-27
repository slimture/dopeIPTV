"""One more language, for this playback only.

Choosing a track on a playing stream can make mpv discard its buffer and
issue another HTTP request. With permission, let mpv choose a second track
before playback, hidden. The menu can only show or hide that track. A
local video also allows changing tracks, including already loaded files.
"""
from __future__ import annotations

import weakref

from ..core.optional_tools import enabled
from ..i18n import tr
from . import open_guard
from ..ui.widgets import submenu

_TEXT = ("subrip", "srt", "webvtt", "mov_text", "text")


def _embedded(t: dict) -> bool:
    return (t.get("external") is False and not t.get("external-filename")
            and t.get("codec") in _TEXT and type(t.get("id")) is int and t["id"] > 0)


def _stream(m, path: str) -> bool:
    return (m.path == path and m.stream_open_filename == path
            and m.demuxer_via_network is True and not m.playlist_path
            and m.file_format.split(",")[0] in ("mkv", "matroska", "webm", "mov", "mp4"))


class _Preload:
    """One hook per opted-in core. Only mpv and this play's token on its
    event thread, never the player widget or its settings."""

    pending: open_guard.Opened | None = None
    ready: open_guard.Opened | None = None

    def __init__(self, m) -> None:
        self.core = weakref.ref(m)

    def __call__(self, m) -> None:
        opened = self.pending
        if (opened is None or open_guard.expected(m) is not opened
                or not _stream(m, opened.address) or not m.sid
                or m.file_local["secondary-sid"] is not False
                or m.file_local["secondary-sub-visibility"] is not True):
            return
        tracks = m.track_list or []
        if not any(t.get("type") == "video" and not t.get("image")
                   and t.get("external") is False for t in tracks):
            return
        # "auto" leaves the primary decision to mpv. Every possible pick
        # must be safe, with no sidecar or alternate rendition to open.
        subs = [t for t in tracks if t.get("type") == "sub"]
        if len(subs) < 2 or not all(_embedded(t) for t in subs):
            return
        m.file_local["secondary-sub-visibility"] = False
        if (m.secondary_sub_visibility is False and self.pending is opened
                and open_guard.expected(m) is opened):
            m.file_local["secondary-sid"] = "auto"
            self.ready = opened


def _opted_in(settings) -> bool:
    return (settings is not None
            and settings.value("_prepare_second_subtitle", "false") == "true"
            and settings.value("sub_mode", "auto") != "off"
            and enabled(settings, "subtitles"))


def arm(player, m, address: str) -> None:
    """After open_guard.expect and before the player's single load."""
    try:
        if not address.lower().startswith(("http://", "https://")) or not _opted_in(player._settings):
            return
        if getattr(m, "file_local", None) is None:
            return
        if player._sub_rule is None and not m["sub-visibility"]:
            return  # The title's remembered Off.
        opened = open_guard.expected(m)
        if not opened or opened.web or opened.address != address:
            return
        hook = getattr(player, "_second_hook", None)
        if hook is None or hook.core() is not m:
            hook = _Preload(m)
            if not open_guard.on_preloaded(m, hook):
                return
            player._second_hook = hook
        hook.pending = opened
    except Exception:
        pass  # Optional. Missing hook support must never stop playback.


def reset(player) -> None:
    """mpv restores file-local options on unload. Drop the app's choice."""
    player._second_sid = None
    hook = getattr(player, "_second_hook", None)
    if hook is not None:
        hook.pending = hook.ready = None


def _prepared(player) -> open_guard.Opened | None:
    hook = getattr(player, "_second_hook", None)
    if (hook is not None and hook.ready is not None and hook.ready is hook.pending
            and hook.core() is player.video.mpv
            and open_guard.expected(player.video.mpv) is hook.ready):
        return hook.ready
    return None


def primary_only(m, tracks: list[dict]) -> list[dict]:
    """mpv marks both tracks selected. The main menu, phone and TV cycle
    the primary, irrespective of the order the tracks are listed in."""
    if sum(bool(t.get("selected")) for t in tracks) < 2:
        return tracks
    try:
        sid = m.sid
    except Exception:
        sid = None
    return [dict(t, selected=t.get("id") == sid if sid else t.get("main-selection") == 0)
            for t in tracks]


def _choices(player, tracks: list[dict]) -> tuple[int | None, list[dict]] | None:
    """Visible primary (None when hidden) and eligible alternatives."""
    if (len(tracks) < 2 or not player.current_url or player._seek_mode != "vod" or player._ttx_live):
        return None
    from ..core.whisper import looks_local
    prepared = _prepared(player)
    path = player.current_url
    m = player.video.mpv
    # The app's own player changes text without asking the server again.
    free = getattr(m, "changes_text_freely", False) is True
    if not prepared and not free and ("://" in path or not looks_local(path)):
        return None
    try:
        if prepared:
            second = m.secondary_sid
            if (type(second) is not int or second == m.sid
                    or not _opted_in(player._settings) or not _stream(m, prepared.address)
                    or not all(_embedded(t) for t in tracks)
                    or not any(t["id"] == second for t in tracks)):
                return None
        elif free:
            if m.path is None or not m.secondary_sub_visibility:
                return None
        elif (m.path != path or m.stream_open_filename != path
                or m.demuxer_via_network is not False
                or m.file_format.split(",")[0] not in (
                    "mkv", "matroska", "webm", "mov", "mp4", "avi", "mpeg", "mpegts")
                or m.file_local["secondary-sid"] is None or m.secondary_sid is None
                or not m.secondary_sub_visibility):
            return None
        shown = m["sub-visibility"]
        sid = m.sid
    except Exception:
        return None
    text = [t for t in tracks if t.get("codec") in _TEXT
            and type(t.get("id")) is int and t["id"] > 0
            and (not t.get("external") or looks_local(t.get("external-filename")))]
    if len(text) < 2:
        return None
    if not shown or not sid:
        return None, text
    if not any(t["id"] == sid and t.get("selected") for t in text):
        return None
    return sid, [t for t in text if t["id"] != sid and (not prepared or t["id"] == second)]


def _visibility(player, tid: int | None) -> bool:
    m = player.video.mpv
    try:
        if tid is not None and m.secondary_sid != tid:
            return False
        m.file_local["secondary-sub-visibility"] = bool(tid)
        if m.secondary_sub_visibility is bool(tid):
            player._second_sid = tid
            return True
    except Exception:
        pass
    return False


def _set(player, tid: int | None) -> bool:
    m = player.video.mpv
    if tid is not None:
        if _prepared(player):
            return _visibility(player, tid)
        if "://" in player.current_url and getattr(m, "changes_text_freely", False) is not True:
            return False
    try:
        m.file_local["secondary-sid"] = tid or "no"
        # mpv can silently refuse a selection, e.g. an undecodable track.
        if m.secondary_sid == (tid or False):
            player._second_sid = tid
            return True
    except Exception:
        pass
    if tid is not None:
        # A core may accept the option but fail to start decoding. Do not
        # leave a choice armed for a late-arriving track of the same id.
        try:
            m.file_local["secondary-sid"] = player._second_sid or "no"
        except Exception:
            pass
    return False


def clear(player, *, hide: bool = False) -> None:
    """Detach before changing the primary: mpv ignores sid if that track
    is still the second one. No mpv call unless a second track was set."""
    if _prepared(player):
        if hide:
            if getattr(player, "_second_sid", None) and not _visibility(player, None):
                player.set_overlay_info(tr("opt_sub_second_failed"))
            return
        if _set(player, None):
            reset(player)
            return
        player.set_overlay_info(tr("opt_sub_second_failed"))
    elif getattr(player, "_second_sid", None) and not _set(player, None):
        player.set_overlay_info(tr("opt_sub_second_failed"))


def add_menu(player, menu, tracks: list[dict]) -> None:
    """Desktop only, separate from the entries used by the phone remote."""
    current = getattr(player, "_second_sid", None)
    choices = _choices(player, tracks) if enabled(player._settings, "subtitles") else None
    if choices is None and not current:
        return
    primary, others = choices or (None, [])
    sub = submenu(menu, tr("opt_sub_second"))
    if primary is None and not current:
        sub.addAction(tr("opt_sub_second_first")).setEnabled(False)
        return
    gen = player._play_gen

    def choose(tid: int | None) -> None:
        if gen != player._play_gen or not player.current_url:
            return
        if tid is None:
            clear(player, hide=True)
            return
        if not enabled(player._settings, "subtitles"):
            return
        now = _choices(player, player._tracks_of("sub"))
        if now and now[0] == primary and any(t["id"] == tid for t in now[1]):
            if _set(player, tid):
                player._sub_rule = None
                return
        player.set_overlay_info(tr("opt_sub_second_failed"))

    off = sub.addAction(tr("opt_off"))
    off.setCheckable(True)
    off.setChecked(current is None)
    off.triggered.connect(lambda: choose(None))
    if primary is None:
        return
    for track in others:
        action = sub.addAction(player.track_label(track).replace("&", "&&"))
        action.setCheckable(True)
        action.setChecked(track["id"] == current)
        action.triggered.connect(lambda _checked=False, tid=track["id"]: choose(tid))
