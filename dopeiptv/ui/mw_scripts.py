"""The person's scripts and player settings, in the window's own list: what
the window is told is told the scripts too (ui/own_scripts.py, read when Nerd
is first on), and the person's player settings are handed to the player.
Only while Nerd is on.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from PyQt6.QtCore import QTimer

from ..core import own_settings
from ..core.log import log
from ..core.player_exec import is_local_file

if TYPE_CHECKING:
    from .own_scripts import Scripts


def _player_settings() -> Any:
    """media/own_player.py, or None where the player is not here or does not
    load (players.embedded_playback_reason says why)."""
    try:
        from ..media import own_player
        return own_player
    except Exception:  # noqa: BLE001 - as media/players.py: a library older than its wrapper is an AttributeError
        return None


class _ScriptsMixin:
    """Before _EventsMixin and _ChannelPrefsMixin in the window's list: what
    they are told is told here too, whether or not anything is sent on."""

    _scripts: Scripts | None = None

    def scripts(self) -> Scripts:
        if self._scripts is None:
            from .own_scripts import Scripts
            self._scripts = Scripts(self)
        return self._scripts

    def _scripts_apply(self) -> None:
        """The settings changed: the person's player settings and scripts as
        they are now, none while Nerd is off."""
        try:
            on = str(self.settings.value("nerd_enabled", "false")).lower() == "true"
            ours = _player_settings()
            if ours is not None:
                ours.main_core(self._scripts_core)
                ours.install(str(self.settings.value(own_settings.KEY, "") or "") if on else "")
            if on or self._scripts is not None:
                self.scripts().load()
        except Exception:
            log.warning("scripts: could not apply the settings", exc_info=True)

    def _scripts_core(self) -> Any:
        player = getattr(self, "player", None)
        return player.video.mpv if player is not None else None

    def _scripts_tell(self, what: str, *given: Any) -> None:
        try:
            if self._scripts is not None:
                getattr(self._scripts, what)(*given)
        except Exception:
            log.warning("scripts: %s", what, exc_info=True)

    def _chanprefs_arm(self, key: Any, item: dict | None, kind: str) -> None:
        super()._chanprefs_arm(key, item, kind)
        try:
            ours = _player_settings()
            if ours is not None:
                ours.now_plays(self._own_playing(kind, item))
        except Exception:
            log.warning("own settings: what plays", exc_info=True)

    def _own_playing(self, kind: str, item: dict | None, title: str = "", outside: bool = False) -> own_settings.Playing:
        """Which headings of the person's settings count: *outside*, none of
        a source's."""
        it = item or {}
        store = getattr(self, "playlist_store", None)
        active = (store.active() if store is not None and not outside else None) or {}
        names = [str(it.get("name") or it.get("title") or ""), title]
        if it and kind == "live":
            names.append(str(self.channel_display_name(it)))
        return own_settings.playing(kind, str(active.get("name") or ""), *names)

    def _own_settings_for(self, url: str, title: str, kind: str, item: dict | None, outside: bool) -> str:
        """(media/players.launch_window) The person's settings that count for
        a window of its own, chosen here: it knows no source and no list."""
        try:
            if str(self.settings.value("nerd_enabled", "false")).lower() != "true":
                return ""
            kind = kind or ("local" if is_local_file(url) else "movie")
            text = str(self.settings.value(own_settings.KEY, "") or "")
            return own_settings.parse(text).text_of(self._own_playing(kind, item, title, outside))
        except Exception:
            log.warning("own settings: for a window of its own", exc_info=True)
            return ""

    def _events_apply(self, started: bool = False) -> None:
        super()._events_apply(started)
        self._scripts_apply()
        if started:
            self._scripts_tell("recordings", self._scripts_jobs())
            self._scripts_tell("happened", "start")

    def _events_quit(self) -> None:
        self._scripts_tell("close")
        super()._events_quit()

    def _events_started(self, key: Any, title: str, item: dict | None, kind: str, catchup: bool) -> None:
        super()._events_started(key, title, item, kind, catchup)
        self._scripts_tell("started", key, title, kind)

    def _events_paused(self, paused: bool) -> None:
        super()._events_paused(paused)
        self._scripts_tell("paused", bool(paused))

    def _events_stopped(self) -> None:
        super()._events_stopped()
        self._scripts_tell("over", "stopped")

    def _events_finished(self) -> None:
        super()._events_finished()
        if (getattr(self, "_last_playback", None) or {}).get("kind") != "live":
            self._scripts_tell("over", "ended")

    def _events_failed(self) -> None:
        super()._events_failed()
        self._scripts_tell("over", "failed")

    def _events_volume(self, *a: Any) -> None:
        super()._events_volume(*a)
        self._scripts_tell("volume_moved")

    def _events_tv_mode(self) -> None:
        super()._events_tv_mode()
        self._scripts_tell("happened", "tv_on" if getattr(self, "_tv_on", False) else "tv_off")

    def _scripts_jobs(self) -> list[dict]:
        return [j for j in self.rec.jobs if not (j.get("_elsewhere") or j.get("_was_elsewhere"))]

    def _events_jobs(self) -> None:
        super()._events_jobs()
        if self._scripts is None:
            return
        try:
            if self._scripts.recordings(self._scripts_jobs()):
                from ..core import events
                QTimer.singleShot(int(events.RecordingWatch.SETTLE_S * 1000) + 200, self._events_jobs)
        except Exception:
            log.warning("scripts: recordings", exc_info=True)
