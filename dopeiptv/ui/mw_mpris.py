"""MainWindow mixin: the system's media controls and the media keys.

The window's half of services/media_session.py: what is playing, and doing
what the system asks - on Linux MPRIS (GNOME's and KDE's media controls,
headphone buttons, KDE Connect), on macOS Now Playing (Control Center, the
lock screen, AirPods), on Windows the System Media Transport Controls (the
media box by the volume, the lock screen). The keyboard's media keys also
work in the window itself on every system; the system may route them
through its media controls instead, and a key that arrives both ways is
acted on once.
"""
from __future__ import annotations

import sys
import time
from typing import Any

from PyQt6.QtCore import Qt, QTimer, QUrl
from PyQt6.QtGui import QKeySequence, QShortcut

from ..core import privacy
from ..core.log import log

# The same action from the key and from MPRIS inside this window counts once.
_SAME_PRESS_S = 0.35
# Never these: they say where to go, come from the desktop alone and many a
# second - a slider dragged, a wheel turned -, and the last one is the one
# meant.
_EVERY_ONE = ("volume", "seek", "set_position")
# Off Linux, the system's session starts a moment after the window: importing
# its bridge (PyObjC, PyWinRT) is no reason to keep the first paint waiting.
_JOIN_LATER_MS = 1000
_MEDIA_KEYS = (
    (Qt.Key.Key_MediaTogglePlayPause, "playpause"),
    (Qt.Key.Key_MediaPlay, "play"),
    (Qt.Key.Key_MediaPause, "pause"),
    (Qt.Key.Key_MediaStop, "stop"),
    (Qt.Key.Key_MediaNext, "next"),
    (Qt.Key.Key_MediaPrevious, "previous"),
)


class _SessionHost:
    """The window as the system's media session sees it: everything the
    window's own, but what plays as the system may be told it
    (_session_snapshot)."""

    def __init__(self, window: Any) -> None:
        self._window = window

    def mpris_snapshot(self) -> dict[str, Any]:
        return self._window._session_snapshot()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._window, name)


class _MprisMixin:
    """MainWindow mixin: the media session's host and the media keys."""

    def _start_media_session(self) -> None:
        for key, name in _MEDIA_KEYS:
            sc = QShortcut(QKeySequence(key), self,
                           activated=lambda n=name: self._media_key(n))
            sc.setContext(Qt.ShortcutContext.ApplicationShortcut)
        self._mpris = None
        # The player says at once when a stream starts, pauses or stops; the
        # service's own poll - every few seconds while nothing plays
        # (media_session.IDLE_POLL_MS) - would otherwise tell the desktop late.
        if self.player is not None:
            for signal in (self.player.paused_changed, self.player.stopped,
                           self.player.finished, self.player.first_frame,
                           self.player.stream_info_changed,
                           self.player.audio_only_changed):
                signal.connect(self._mpris_refresh_soon)
        if self.settings.value("mpris", "true") == "true":
            if sys.platform.startswith("linux"):
                self._join_media_session()
            else:
                t = self._media_join_timer = QTimer(self)
                t.setSingleShot(True)
                t.setInterval(_JOIN_LATER_MS)
                t.timeout.connect(self._join_media_session_later)
                t.start()

    def _join_media_session_later(self) -> None:
        if (getattr(self, "_mpris", None) is None
                and self.settings.value("mpris", "true") == "true"):
            self._join_media_session()

    def _join_media_session(self) -> None:
        from ..services.media_session import create_session
        svc = create_session(_SessionHost(self), self)
        if svc is None:
            return
        if svc.start():
            self._mpris = svc
        else:
            svc.deleteLater()

    def _stop_media_session(self) -> None:
        later = getattr(self, "_media_join_timer", None)
        if later is not None:
            later.stop()
        svc = getattr(self, "_mpris", None)
        if svc is not None:
            svc.stop()
            self._mpris = None

    def _apply_media_session_setting(self) -> None:
        """Settings changed the switch: join or leave the bus now."""
        want = self.settings.value("mpris", "true") == "true"
        if want and getattr(self, "_mpris", None) is None:
            self._join_media_session()
        elif not want:
            self._stop_media_session()

    def _mpris_refresh_soon(self, *_args) -> None:
        svc = getattr(self, "_mpris", None)
        if svc is not None:
            QTimer.singleShot(0, svc.refresh)

    def _media_key(self, name: str) -> None:
        self.mpris_command(name)

    @staticmethod
    def _media_press_key(name: str) -> str:
        """What counts as one press. Windows turns the play/pause key into
        Play or Pause by what its controls show, while the window hears the
        key itself as play/pause: off Linux the three are one press."""
        if not sys.platform.startswith("linux") and name in (
                "play", "pause", "playpause"):
            return "playpause"
        return name

    # -- MprisHost -------------------------------------------------------------

    def _media_active(self) -> bool:
        p = self.player
        return bool(p is not None and getattr(p, "current_url", None)
                    and self._playing_key is not None)

    def _media_cast_channel(self) -> bool:
        """A channel on a cast (mw_cast): next and previous zap it there."""
        casting = getattr(self, "_cast_live_item", None)
        return bool(callable(casting) and casting() is not None)

    def _media_cast(self) -> dict[str, Any] | None:
        """A cast running while nothing plays here (mw_cast's _cast_media):
        what the controls show and drive then - the TV, not the player."""
        if self._media_active():
            return None
        media = getattr(self, "_cast_media", None)
        return media() if callable(media) else None

    def mpris_position(self) -> float:
        keys = getattr(self, "_sm_keys", None)
        if callable(keys) and keys():
            return self._sm.position()      # the music beside a video
        p = self.player
        if p is None or not self._media_active():
            cast = self._media_cast()
            return float(cast["position"]) if cast is not None else 0.0
        return p.playback_position()

    def _session_snapshot(self) -> dict[str, Any]:
        """What the system's media controls (MPRIS, Now Playing, the SMTC)
        are told plays - here or on a TV. Any program on the desktop can
        read it there, and some keep it or send it on: a private playback
        (core/privacy.py) shows as playing, with the controls, place and
        length it has, and says nothing of what it is - no title,
        programme, series, album or artwork, no track id that names it."""
        snap = self.mpris_snapshot()
        if snap.get("status") in ("Playing", "Paused") and privacy.playing_private():
            snap = dict(snap, track="private", title="dopeIPTV", artist="", album="", art="")
        return snap

    def _cast_snapshot(self, cast: dict[str, Any]) -> dict[str, Any]:
        """What plays on the TV as the controls show it: its title and what
        it is showing, paused or playing there, its length and place, the
        TV's volume - the same keys as a title playing here."""
        kind = cast["kind"]
        item = cast["item"] or {}
        artist = ""
        if kind == "live":
            try:
                prog = self.xmltv.current_programme(item) if item else None
            except Exception:
                prog = None
            artist = (prog or {}).get("title") or ""
        elif kind == "episode":
            sctx = cast.get("series_ctx") or {}
            artist = sctx.get("name") or sctx.get("title") or ""
        live = kind == "live"
        return {
            "status": "Paused" if cast["paused"] else "Playing",
            "track": f"cast:{kind}:{cast.get('key')}",
            "title": cast["title"],
            "artist": artist,
            "album": "",
            "art": self._media_art(cast.get("icon_url")),
            "length": cast["length"],
            "position": cast["position"],
            "can_seek": cast["length"] > 0,
            "can_next": live,
            "can_prev": live,
            "volume": cast["volume"],
            "live": live,
            "audio": False,
            # Where it plays, and what the TV lets the app do there.
            "cast": cast["device"],
            "can_pause": cast["can_pause"],
            "has_volume": cast["has_volume"],
            "muted": cast["muted"],
            "kind": kind,
        }

    def mpris_snapshot(self) -> dict[str, Any]:
        # Music beside a video, the video not heard: what is heard is what
        # the controls show and drive (mw_side_music).
        snapshot = getattr(self, "_sm_snapshot", None)
        side = snapshot() if callable(snapshot) else None
        if side is not None:
            return side
        p = self.player
        if p is None or not self._media_active():
            cast = self._media_cast()
            if cast is not None:
                # Nothing plays here; it plays on the TV.
                return self._cast_snapshot(cast)
            return {"status": "Stopped",
                    "volume": (p.vol.value() / 100.0) if p is not None else 0}
        last = getattr(self, "_last_playback", None) or {}
        kind = last.get("kind") or ""
        title = last.get("title") or ""
        artist = album = ""
        item = last.get("item") or {}
        if kind == "live":
            # The channel is what you tuned; what it is showing is the line
            # under it - as a radio's station and song.
            prog = None
            try:
                prog = self.xmltv.current_programme(item) if item else None
            except Exception:
                prog = None
            artist = (prog or {}).get("title") or ""
        elif kind == "episode":
            # The series as the artist, the episode's own words as the
            # title - never the series' name again in front of them.
            try:
                artist, label = self._episode_words(title, item)
            except Exception:
                sctx = last.get("series_ctx") or {}
                artist, label = sctx.get("name") or sctx.get("title") or "", ""
            title = label or title
        elif kind == "local":
            artist = item.get("_artist") or ""
            album = item.get("_album") or ""
        audio = kind == "local" and bool(
            artist or album or str(item.get("_path") or "").lower().endswith(
                tuple(getattr(self, "AUDIO_EXTS", ()))))
        seekable = getattr(p, "_seek_mode", "vod") == "vod"
        length = p.playback_duration() if seekable else 0.0
        if kind == "episode":
            can_next = self._has_next_episode()
        else:
            can_next = kind in ("live", "local")
        return {
            "status": ("Paused" if getattr(p, "_paused", False)
                       else "Playing"),
            "track": f"{kind}:{self._playing_key}",
            "title": title,
            "artist": artist,
            "album": album,
            "art": self._media_art(last.get("icon_url")),
            "length": length,
            "position": p.playback_position() if length > 0 else 0.0,
            "can_seek": length > 0,
            "can_next": can_next,
            "can_prev": (self._has_previous_episode() if kind == "episode"
                         else kind in ("live", "local")),
            "volume": p.vol.value() / 100.0,
            "live": kind == "live",
            "audio": audio,
            "rate": p.speed() if hasattr(p, "speed") else 1.0,
        }

    def _media_art(self, url) -> str:
        """A local copy where the image cache has one - not every desktop
        fetches a picture from the network itself."""
        if not url:
            return ""
        try:
            path = self.logos.disk_file(url)
        except Exception:
            path = None
        if path is not None:
            return QUrl.fromLocalFile(str(path)).toString()
        # MPRIS takes a web address and the desktop fetches it - but never
        # one with a login in it (a media server's pictures carry the
        # account's token): that one is fetched here like the others'.
        from ..services.media_session import carries_login
        if not sys.platform.startswith("linux") or carries_login(str(url)):
            self._fetch_media_art(str(url))
        return str(url)

    def _fetch_media_art(self, url: str) -> None:
        """macOS and Windows are only handed a picture on this computer:
        one not in the image cache yet is fetched there - once - the way the
        lists fetch theirs, and shown on the next refresh."""
        if not url.startswith(("http://", "https://")):
            return
        asked = self.__dict__.setdefault("_media_art_asked", set())
        if url in asked:
            return
        if len(asked) > 256:
            asked.clear()
        asked.add(url)
        try:
            self.logos.get(url, self._media_art_fetched)
        except Exception as e:
            log.debug("media art: %s", e)

    def _media_art_fetched(self, _pixmap) -> None:
        self._mpris_refresh_soon()

    def mpris_command(self, name: str, arg: Any = None) -> None:
        now = time.monotonic()
        pressed = self.__dict__.setdefault("_media_pressed", {})
        key = self._media_press_key(name)
        if name not in _EVERY_ONE and now - pressed.get(key, 0.0) < _SAME_PRESS_S:
            return
        pressed[key] = now
        p = self.player
        log.info("media control: %s", name)
        if name == "raise":
            if self.isMinimized():
                self.showNormal()
            self.show()
            self.raise_()
            self.activateWindow()
            return
        if name == "quit":
            self.close()
            return
        if p is None:
            return
        if name in ("playpause", "play", "next", "previous") \
                and getattr(self, "_profile_locked", lambda: False)():
            # "Who's watching?" waits for the PIN at start: Play would start
            # the profile's last title, next and previous zap.
            log.info("media control: %s left - who is watching is not chosen yet", name)
            return
        side_key = getattr(self, "_sm_command", None)
        if callable(side_key) and side_key(name, arg):
            self._mpris_refresh_soon()      # the music beside a video (mw_side_music)
            return
        mv = self._multiview_active()
        if mv is not None and name in ("playpause", "play", "pause"):
            self._toggle_pause_shortcut()
            return
        cast = self._media_cast()
        if cast is not None and name in ("playpause", "play", "pause", "stop", "seek",
                                         "set_position", "volume", "mute"):
            # A cast runs and nothing plays here: the TV is what the keys
            # drive. Play must never start the player here beside it - a
            # second connection to the account.
            run = getattr(self, "_cast_command", None)
            if callable(run):
                run(name, arg, cast)
            self._mpris_refresh_soon()
            return
        active = self._media_active()
        paused = getattr(p, "_paused", False)
        kind = (getattr(self, "_last_playback", None) or {}).get("kind")
        if name == "playpause" or (name == "play" and (paused or not active)) \
                or (name == "pause" and active and not paused):
            # Toggling after a Stop plays the last title again, as the
            # player's own button does.
            p.toggle_pause()
        elif name == "stop":
            if active or self._stoppable():
                # The button, not player.stop(): it is what also ends the
                # recording, the Trakt scrobble and the wake lock - and puts
                # off a reconnect that waits (the phone remote's Stop, Home
                # Assistant's, TV mode's keys while it is off come here too).
                p.stop_btn.click()
        elif name in ("next", "previous") and not active \
                and (self._media_cast_channel() or self._hs_zap_anchor() is not None):
            # The channel on the cast, from the one it shows (mw_commands) -
            # or, while the window waits for the home server's channel that
            # gave no picture, from that one.
            self._play_channel_step(1 if name == "next" else -1)
        elif name == "next":
            if kind == "episode":
                if self._has_next_episode():
                    self._play_next_episode()
            elif active:
                self._zap(1)
        elif name == "previous":
            if kind == "episode":
                if self._has_previous_episode():
                    self._advance_episode(-1)
            elif active:
                self._zap(-1)
        elif name == "seek" and active:
            p._relative_seek(float(arg or 0.0))
        elif name == "set_position" and active:
            p._do_seek(max(0.0, float(arg or 0.0)))
        elif name == "volume":
            p._set_volume(int(round(max(0.0, min(1.0, float(arg))) * 100)))
        self._mpris_refresh_soon()
