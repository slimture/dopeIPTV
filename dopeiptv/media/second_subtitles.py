"""One more language, for this playback only.

The app's own player changes text without asking the server again: a film's
second language is chosen in the menu while it plays, wherever it is.
"""
from __future__ import annotations

from ..core.optional_tools import enabled
from ..i18n import tr
from .menus import submenu

_TEXT = ("subrip", "srt", "webvtt", "mov_text", "text")


def reset(player) -> None:
    """The player drops a file's own options with it: so does the app its choice."""
    player._second_sid = None


def primary_only(m, tracks: list[dict]) -> list[dict]:
    """The player marks both tracks selected. The main menu, phone and TV cycle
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
    m = player.video.mpv
    try:
        if m.path is None or not m.secondary_sub_visibility:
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
    return sid, [t for t in text if t["id"] != sid]


def _set(player, tid: int | None) -> bool:
    m = player.video.mpv
    try:
        m.file_local["secondary-sid"] = tid or "no"
        # The player can silently refuse a selection, e.g. an undecodable track.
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


def clear(player) -> None:
    """Detach before changing the primary: the player ignores sid if that track
    is still the second one. The player is not asked unless a second track was set."""
    if getattr(player, "_second_sid", None) and not _set(player, None):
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
            clear(player)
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
