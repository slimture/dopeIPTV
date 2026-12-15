"""Music beside a video (#93), in the window (`_SideMusicMixin`).

One's own songs and the home server's play on beside a video instead of
taking its place, on a sound-only core of their own (media/side_music.py):

- a song started while a video plays here goes beside it - the video goes
  on without its sound;
- a video started while a song plays here takes the player, and the song
  goes on beside it from where it was - the video starts without its sound.

The video's sound is the player's own mute, so its sound button turns it on
again and the music plays on: both are heard, each with its own volume.
Muted by the app, it is unmuted again when the music ends - not when the
person turned the sound on or off themselves meanwhile. Settings > Picture
and sound > Music turns it off (`KEY`): one at a time, as before.

The queue: while the side core plays, the window's queue (`_track_queue`,
mw_queue) is the music's whenever it holds the song playing here - the
Music place's queue edits it, the side steps it (`_sm_adopt`); a video
that made the window's queue its own (a local series) leaves the side its
own copy. The player's own previous / next and a local video's next file
never step the music: `_local_is_playing` is False for a video beside it.

The strip's cover and words open Music on the song (`_sm_open`); Now
playing stays the video's.

The video gone - its Stop, or played to its end with nothing after it -
the song goes back into the player from where it is, paused if it was, and
the strip goes (`_sm_video_stopped`, `_sm_video_ended`, `_sm_take_back`):
the player is the music's again, as if the song had been started there. Not
while the window waits to follow the home server's next title, nor for a
Stop made so the server can open a channel here (`_sm_held`, mw_home_watch)
- unless nothing came in its place (`HELD_MS`).

What stops it: its strip's Stop, the last song played, a station, a podcast
or a song played in the player (one at a time), TV mode, another profile,
the window closing. Nothing of it is kept - no History, no resume point -
and it opens no account connection: a file, or the home server's relay on
this computer. The system's media keys drive the music while the video is
muted (what is heard is what they drive)."""

from __future__ import annotations

import os
from typing import Any

from PyQt6 import sip
from PyQt6.QtCore import QTimer

from ..core import sound_output
from ..core.log import log
from ..i18n import tr
from .mw_music_server import server_song

#: The household's switch: music plays on beside a video ("true", the
#: default) or one at a time ("false").
KEY = "music_with_video"
#: How often the strip's time and the mute's owner are looked at.
TICK_MS = 1000
#: Previous within this many seconds of a song's start goes to the song
#: before; later, back to its start.
RESTART_S = 3.0
#: After a video's own end, how long the window waits before the music takes
#: the player back: what comes next there (the next episode, the next file)
#: begins in that time, and the music stays beside it.
END_LOOK_MS = 1500
#: A Stop made so the home server can open a channel here (_sm_held): the
#: music stays beside it, unless nothing came in the player's place by then.
HELD_MS = 10000


class _SideMusicMixin:
    """Music beside a video: routed here from the playback path
    (`_sm_takes`, `_sm_hand_over`)."""

    _sm: Any = None
    _sm_queue: list = []
    _sm_index: int = -1
    _sm_muted_main: bool = False
    _sm_strip: Any = None
    _sm_timer: Any = None
    _sm_level: int | None = None
    _sm_tries: int = 0
    #: The next Stop is made for something else to start (mw_home_watch's
    #: _hsw_stop_first): the music waits beside it.
    _sm_held: bool = False

    # -- what is so now --------------------------------------------------------------------
    def _sm_wanted(self) -> bool:
        try:
            return str(self.settings.value(KEY, "true")) != "false"
        except Exception:
            return True

    def _sm_on(self) -> bool:
        """Music plays (or waits paused) beside the player."""
        side = self._sm
        return bool(side is not None and side.made and side.url)

    def _sm_song_row(self, row: Any) -> bool:
        path = row.get("_path") if isinstance(row, dict) else None
        return bool(path) and (server_song(path) or self._is_audio(path))

    def _sm_video_plays(self) -> bool:
        """A video (a channel, a film, a file, a web page...) is in the
        player - playing or paused -, never in TV mode."""
        p = getattr(self, "player", None)
        if p is None or not getattr(p, "current_url", None) or self._playing_key is None:
            return False
        if getattr(self, "_tv_on", False):
            return False
        lp = getattr(self, "_last_playback", None) or {}
        return not self._np_kind_sound(lp.get("url"), str(lp.get("kind") or ""))

    def _sm_song_plays(self) -> bool:
        """One's own song plays in the player now, not paused."""
        p = getattr(self, "player", None)
        if p is None or not getattr(p, "current_url", None) or self._playing_key is None:
            return False
        if getattr(p, "_paused", False):
            return False
        lp = getattr(self, "_last_playback", None) or {}
        return lp.get("kind") == "local" and self._np_is_song(lp.get("url"))

    def _sm_beside_video(self) -> bool:
        """(mw_queue) Music on the side while a video holds the player: the
        player's own queue steps leave the music alone."""
        return self._sm_on() and self._sm_video_plays()

    # -- the playback path's two steps -----------------------------------------------------
    def _sm_takes(self, url: str, title: str, icon_url, key, kind: str, item) -> bool:
        """(_start_playback, before the guards) A song started while a
        video plays: beside it, the video on without its sound. True when it
        is taken here - the player is not touched."""
        if kind != "local" or not self._np_is_song(url):
            return False
        if not self._sm_wanted() or not self._sm_video_plays():
            if self._sm_on():
                self._sm_end()        # the player is the music's again
            return False
        if not self._kids_may_play(kind, item, key) or not self._offline_may_play(url, kind):
            return True
        rows, at = self._sm_rows_for(url, title, item)
        if not self._sm_play_row(rows, at, url):
            hub = self._sm_hub()
            if hub is not None:
                hub.post(tr("side_music_failed"), ms=4000)
            return True
        self._sm_mute_main()
        return True

    def _sm_hand_over(self, url: str, kind: str) -> None:
        """(_start_playback, as the player is to change) A station, a
        podcast or a song for the player ends the music beside it; a video
        over a song that plays takes the player, the song going on beside it
        from where it is."""
        sound = self._np_kind_sound(url, kind)
        if self._sm_on():
            if sound or not self._sm_wanted():
                self._sm_end()          # one at a time (or the setting is off now)
            return
        if sound or not self._sm_wanted() or getattr(self, "_tv_on", False):
            return
        if not self._sm_song_plays():
            return
        lp = getattr(self, "_last_playback", None) or {}
        item = lp.get("item") if isinstance(lp.get("item"), dict) else {}
        path = item.get("_path") if server_song(item.get("_path")) else lp.get("url")
        try:
            at = float(self.player.playback_position() or 0.0)
        except Exception:
            at = 0.0
        rows, i = self._sm_queue_holding(path)
        if i < 0:
            rows, i = [dict(item or {}, _path=path, name=lp.get("title") or "")], 0
        # The player's sound off first: never the song twice.
        self._sm_mute_main()
        if not self._sm_play_row(rows, i, None, start=at, carry=True):
            self._sm_lift_mute()
            return
        hub = self._sm_hub()
        if hub is not None:
            hub.note(tr("side_music_note"))

    # -- the video gone: the player the music's again ------------------------------------------
    def _sm_video_stopped(self) -> None:
        """(the player's stopped) Once the window's own handlers are through,
        the music takes the player back - later for a Stop made so something
        else can start there (`_sm_held`)."""
        held, self._sm_held = self._sm_held, False
        if not self._sm_on():
            return
        QTimer.singleShot(HELD_MS if held else 0, self._sm_back_if_idle)

    def _sm_video_ended(self) -> None:
        """(the player's finished) A video played to its end: the music takes
        the player back unless what comes next began meanwhile. A live
        channel's end is a drop the window reconnects."""
        if not self._sm_on():
            return
        lp = getattr(self, "_last_playback", None)
        if not lp or lp.get("kind") == "live":
            return
        QTimer.singleShot(END_LOOK_MS, lambda lp=lp: self._sm_back_if_idle(lp))

    def _sm_following_server(self) -> bool:
        """The window follows the home server: it waits for its next title,
        or plays the server's own and takes what it plays next."""
        if getattr(self, "_hs_wait_host", None):
            return True
        ctx = getattr(self, "_hs_media_context", None) or ()
        try:
            current = getattr(self, "_hs_media_current", None)
            return bool(len(ctx) > 4 and ctx[4] and callable(current) and current())
        except Exception:
            return False

    def _sm_back_if_idle(self, ended: Any = None) -> None:
        """The music back in the player where nothing took the video's place:
        after a Stop the player empty; after an end (*ended*, the playback
        that ended) that playback still at its end, then stopped."""
        if not self._sm_on() or getattr(self, "_tv_on", False):
            return
        if self._sm_following_server():
            return
        p = getattr(self, "player", None)
        if p is None:
            return
        if ended is not None:
            if getattr(self, "_last_playback", None) is not ended \
                    or not getattr(p, "_eof_seen", False):
                return          # played again, sought back, or the next began
            # The video at its end still holds the player: it goes as Stop
            # ends it (where it got to, watched), and Stop's way hands the
            # music back (_sm_video_stopped).
            p.stop_btn.click()
            return
        if getattr(p, "current_url", None) or self._sm_video_plays():
            return
        self._sm_take_back()

    def _sm_take_back(self) -> bool:
        """The song beside the video goes on in the player from where it is -
        paused if it was -, its strip gone: the player is the music's again,
        as a song started in it (Now playing, the Music place, the media
        keys). Its listen goes with it (ListenBrainz); its level is the
        player's; what was heard is heard (the player's mute lifted)."""
        side = self._sm
        if not self._sm_on() or not (0 <= self._sm_index < len(self._sm_queue)):
            return False
        self._sm_adopt()
        rows, index = list(self._sm_queue), self._sm_index
        path = rows[index].get("_path")
        at, paused, level = max(0.0, side.position()), side.paused, self._sm_volume()
        away = getattr(self, "_lb_side_away", None)
        if callable(away):
            away()
        self._sm_end(lift=True)
        _wq, wi = self._sm_queue_holding(path)
        if wi < 0:
            self._track_queue, wi = rows, index
        p = self.player
        try:
            if getattr(p, "_muted", False):
                p.toggle_mute()
            if int(p.vol.value()) != int(level):
                p.vol.setValue(int(level))
        except Exception as e:
            log.debug("side music: the player's level not set (%s)", type(e).__name__)
        # Where it got to, without the resume question (_play_start_at).
        self._sp_start_once = (path, at)
        try:
            went = self._play_queued(wi)
        finally:
            self._sp_start_once = None
        if not went:
            self._lb_coming_back = None
            log.info("side music: the song could not go back to the player")
            return False
        if paused and getattr(p, "current_url", None) and not getattr(p, "_paused", False):
            p.toggle_pause()
        self._sm_mark()                 # the Music place marks it in the player now
        log.info("side music: back in the player")
        return True

    # -- the queue ---------------------------------------------------------------------------
    def _sm_queue_holding(self, path: Any) -> tuple[list, int]:
        q = list(getattr(self, "_track_queue", []) or [])
        at = next((n for n, r in enumerate(q)
                   if isinstance(r, dict) and r.get("_path") == path), -1)
        return q, at

    def _sm_rows_for(self, url: str, title: str, item) -> tuple[list, int]:
        """The music's queue for a song taken here: the window's where it
        holds it (Music's, a queue built by hand), else made as the player
        makes it (the listing on screen)."""
        path = item.get("_path") if isinstance(item, dict) and server_song(item.get("_path")) \
            else url
        rows, at = self._sm_queue_holding(path)
        if at < 0:
            self._place_in_queue(url, title, item)
            rows, at = self._sm_queue_holding(path)
        if at < 0:
            rows, at = [dict(item or {}, _path=path, name=title)], 0
        return rows, at

    def _sm_adopt(self) -> None:
        """The window's queue taken again while it holds the song playing
        here: what the Music place did to it meanwhile (moved, removed,
        Play next) is what plays."""
        if not (0 <= self._sm_index < len(self._sm_queue)):
            return
        now = self._sm_queue[self._sm_index].get("_path")
        rows, at = self._sm_queue_holding(now)
        if at >= 0:
            self._sm_queue, self._sm_index = rows, at

    def _sm_url(self, row: dict) -> str:
        path = row.get("_path")
        if server_song(path):
            url = self._mu_srv_url(path)
            if not url:
                log.info("side music: skipping a song of a server no longer paired")
            return url
        if not path or not os.path.isfile(path):
            log.info("side music: skipping a missing song")
            return ""
        return str(path)

    # -- playing -----------------------------------------------------------------------------
    def _sm_core(self):
        if self._sm is None:
            from ..media.side_music import SideMusic
            side = SideMusic(self)
            side.ended.connect(self._sm_ended)
            side.failed.connect(self._sm_failed)
            self._sm = side
        return self._sm

    def _sm_play_row(self, rows: list, at: int, url: str | None, start: float = 0.0,
                     carry: bool = False) -> bool:
        """Row *at* of *rows* played here - from *start* - with the
        person's level, sound output, even loudness and equaliser; told to
        ListenBrainz as a song of its own, or - *carry* - as the player's
        song going on here."""
        if not (0 <= at < len(rows)):
            return False
        row = rows[at]
        url = url or self._sm_url(row)
        if not url:
            return False
        side = self._sm_core()
        if not side.play(url, start=start, volume=self._sm_volume(),
                         device=sound_output.chosen(self.settings),
                         replaygain="album" if self._np_level_on() else "no",
                         af=self._sm_af()):
            return False
        self._sm_queue, self._sm_index = list(rows), at
        if server_song(row.get("_path")):
            self._hs_hold_relay()
        wq, wi = self._sm_queue_holding(row.get("_path"))
        if wi >= 0:
            self._track_index = wi
        self._sm_tries = 0
        self._sm_show(row)
        lb_song = getattr(self, "_lb_side_song", None)
        if lb_song is not None:
            lb_song(row.get("_path"), row, carry)
        self._sm_mark()
        return True

    def _sm_song_path(self) -> str | None:
        """The song music beside a video plays, as the Music place knows it
        (its file's path, a server song's name) - None while none does."""
        if not self._sm_on() or not (0 <= self._sm_index < len(self._sm_queue)):
            return None
        path = self._sm_queue[self._sm_index].get("_path")
        return str(path) if path else None

    def _sm_open(self) -> None:
        """The strip's cover and words: the Music place on the song beside
        the video - its album, Songs or the queue -, as Now playing opens a
        song the player plays (mw_music's _mu_jump). Now playing itself
        stays the video's."""
        path = self._sm_song_path()
        if not path or "music" in self._kids_never_places():
            return
        _rows, at = self._sm_queue_holding(path)
        self._mu_jump(path, queue_at=at)

    def _sm_mark(self) -> None:
        """The Music place marks the song beside the video, as it marks the
        player's (mw_music's _mu_mark_playing)."""
        try:
            if getattr(self, "_mu_showing", lambda: False)():
                self._mu_mark_playing()
        except Exception as e:
            log.debug("side music: the Music place not marked (%s)", type(e).__name__)

    def _sm_volume(self) -> int:
        if self._sm_level is None:
            p = getattr(self, "player", None)
            try:
                level = (getattr(p, "_vol_before_mute", None) if getattr(p, "_muted", False)
                         else p.vol.value())
                self._sm_level = int(level if level is not None else 80)
            except Exception:
                self._sm_level = 80
        return int(self._sm_level)

    def _sm_af(self) -> str:
        """The equaliser's filter as the player builds it ("" for none)."""
        try:
            gains, on = self._eq_settings()
        except Exception:
            return ""
        if not on or not any(abs(g) > 0.05 for g in gains):
            return ""
        from ..media.audio_effects import AudioEffectsMixin
        parts = [f"equalizer=f={f}:width_type=o:width=1:g={max(-12.0, min(12.0, g)):.1f}"
                 for f, g in zip(AudioEffectsMixin.EQ_BANDS, gains, strict=False)]
        return f"@{AudioEffectsMixin.EQ_LABEL}:lavfi=[" + ",".join(parts) + "]"

    def _sm_step(self, direction: int) -> bool:
        """The next or previous song that plays; previous after the first
        seconds starts this one again."""
        side = self._sm
        if side is None or not side.made:
            return False
        if direction < 0 and side.position() > RESTART_S:
            side.seek(0.0)
            return True
        self._sm_adopt()
        step = 1 if direction > 0 else -1
        j = self._sm_index + step
        while 0 <= j < len(self._sm_queue):
            if self._sm_play_row(self._sm_queue, j, None):
                return True
            j += step
        return False

    def _sm_ended(self) -> None:
        """A song played to its end: the next, or the music is over."""
        side = self._sm
        if side is None or not side.made or not side.idle:
            return                  # another song took its place meanwhile
        if not self._sm_step(1):
            self._sm_end()

    def _sm_failed(self, why: str) -> None:
        log.info("side music: a song did not play (%s)", why)
        side = self._sm
        if side is None or not side.made or not side.idle:
            return
        self._sm_tries += 1
        if self._sm_tries <= 3 and self._sm_step(1):
            return
        self._sm_end()
        hub = self._sm_hub()
        if hub is not None:
            hub.post(tr("side_music_failed"), ms=4000)

    def _sm_toggle(self) -> None:
        if self._sm is not None and self._sm.made:
            self._sm.toggle_pause()
            self._sm_tick()

    def _sm_set_level(self, level: int) -> None:
        self._sm_level = int(level)
        if self._sm is not None:
            self._sm.set_volume(level)

    def _sm_end(self, lift: bool = True) -> None:
        """The music beside the video ends: its core let go, the strip gone,
        and the video's sound back where the app took it away."""
        side = self._sm
        self._sm = None
        if side is not None:
            try:
                side.ended.disconnect(self._sm_ended)
                side.failed.disconnect(self._sm_failed)
            except (TypeError, RuntimeError):
                pass
            side.close()
            side.deleteLater()
        self._sm_queue, self._sm_index = [], -1
        lb_end = getattr(self, "_lb_end", None)
        if lb_end is not None:
            lb_end(side=True)
        if self._sm_timer is not None:
            self._sm_timer.stop()
        strip = self._sm_strip
        if strip is not None and not sip.isdeleted(strip):
            strip.hide()
        if lift:
            self._sm_lift_mute()
        self._sm_muted_main = False
        self._sm_mark()
        self._mpris_soon()

    # -- the video's sound --------------------------------------------------------------------
    def _sm_mute_main(self) -> None:
        p = getattr(self, "player", None)
        if p is None or getattr(p, "_muted", False):
            return
        p.toggle_mute()
        self._sm_muted_main = True

    def _sm_lift_mute(self) -> None:
        """Unmuted again only where the app muted it and it still is."""
        p = getattr(self, "player", None)
        if self._sm_muted_main and p is not None and getattr(p, "_muted", False):
            p.toggle_mute()
        self._sm_muted_main = False

    # -- the strip ------------------------------------------------------------------------------
    def _sm_build_strip(self):
        """Under the video, above the details - only while music plays
        beside it (Watch together's place)."""
        strip = self._sm_strip
        if strip is not None and not sip.isdeleted(strip):
            return strip
        from .side_music_strip import SideMusicStrip
        info = getattr(self, "_info_scroll", None)
        host = info.parentWidget() if info is not None else None
        lay = host.layout() if host is not None else None
        if lay is None:
            return None
        strip = SideMusicStrip(host)
        lay.insertWidget(max(0, lay.indexOf(info)), strip)
        strip.previous.connect(lambda: self._sm_step(-1))
        strip.next.connect(lambda: self._sm_step(1))
        strip.toggled.connect(self._sm_toggle)
        strip.stopped.connect(self._sm_end)
        strip.volume.connect(self._sm_set_level)
        strip.opened.connect(self._sm_open)
        self._sm_strip = strip
        return strip

    def _sm_show(self, row: dict) -> None:
        strip = self._sm_build_strip()
        if self._sm_timer is None:
            self._sm_timer = QTimer(self)
            self._sm_timer.setInterval(TICK_MS)
            self._sm_timer.timeout.connect(self._sm_tick)
        self._sm_timer.start()
        if strip is None:
            return
        name = str(row.get("_title") or row.get("name") or
                   os.path.splitext(os.path.basename(str(row.get("_path") or "")))[0])
        artist = str(row.get("_artist") or row.get("artist") or "")
        icon = str(row.get("stream_icon") or "")
        strip.show_song(name, artist, None)
        strip.set_art(self._np_cached(icon))
        if icon and self._np_cached(icon) is None:
            loader = getattr(self, "poster_art", None) or getattr(self, "logos", None)
            index = self._sm_index
            if loader is not None:
                def got(pm, i=index) -> None:
                    if self._sm_index == i and pm is not None and not pm.isNull():
                        s = self._sm_strip
                        if s is not None and not sip.isdeleted(s):
                            s.set_art(pm)
                try:
                    loader.get(icon, got)
                except Exception as e:
                    log.debug("side music: no cover: %s", e)
        strip.set_volume(self._sm_volume())
        strip.set_paused(False)
        strip.show_time(0.0, 0.0)
        strip.show()
        self._mpris_soon()

    def _sm_tick(self) -> None:
        side = self._sm
        if side is None or not side.made:
            if self._sm_timer is not None:
                self._sm_timer.stop()
            return
        strip = self._sm_strip
        if strip is not None and not sip.isdeleted(strip):
            strip.set_paused(side.paused)
            strip.show_time(side.position(), side.duration())
            strip.next_btn.setEnabled(self._sm_index + 1 < len(self._sm_queue))
        lb_paused = getattr(self, "_lb_side_paused", None)
        if lb_paused is not None:
            lb_paused(side.paused)
        # The person turned the video's sound on (or off) themselves: it is
        # theirs from then on - not unmuted again when the music ends.
        p = getattr(self, "player", None)
        if self._sm_muted_main and p is not None and not getattr(p, "_muted", False):
            self._sm_muted_main = False

    def _sm_restyle(self) -> None:
        strip = self._sm_strip
        if strip is not None and not sip.isdeleted(strip):
            strip.restyle()

    # -- the system's media keys (mw_mpris) -----------------------------------------------------
    def _sm_keys(self) -> bool:
        """Whether the media keys drive the music: it plays beside the
        player, and the player is not heard (muted, or nothing in it)."""
        if not self._sm_on():
            return False
        p = getattr(self, "player", None)
        return p is None or getattr(p, "_muted", False) or not getattr(p, "current_url", None)

    def _sm_snapshot(self) -> dict[str, Any] | None:
        if not self._sm_keys():
            return None
        side = self._sm
        row = self._sm_queue[self._sm_index] if 0 <= self._sm_index < len(
            self._sm_queue) else {}
        length = side.duration()
        return {
            "status": "Paused" if side.paused else "Playing",
            "track": f"side:{row.get('_path') or ''}",
            "title": str(row.get("_title") or row.get("name") or ""),
            "artist": str(row.get("_artist") or row.get("artist") or ""),
            "album": str(row.get("_album") or row.get("album") or ""),
            "art": self._media_art(row.get("stream_icon")),
            "length": length,
            "position": side.position() if length > 0 else 0.0,
            "can_seek": length > 0,
            "can_next": self._sm_index + 1 < len(self._sm_queue),
            "can_prev": True,
            "volume": self._sm_volume() / 100.0,
            "live": False,
            "audio": True,
        }

    def _sm_command(self, name: str, arg: Any = None) -> bool:
        """A media key for the music; False when it is the player's."""
        if not self._sm_keys():
            return False
        side = self._sm
        if name in ("playpause", "play", "pause"):
            if name == "playpause" or (name == "play") == side.paused:
                self._sm_toggle()
        elif name == "next":
            self._sm_step(1)
        elif name == "previous":
            self._sm_step(-1)
        elif name == "stop":
            self._sm_end()
        elif name == "seek":
            side.seek(side.position() + float(arg or 0.0))
        elif name == "set_position":
            side.seek(float(arg or 0.0))
        elif name == "volume":
            level = int(max(0.0, min(1.0, float(arg or 0.0))) * 100)
            self._sm_set_level(level)
            strip = self._sm_strip
            if strip is not None and not sip.isdeleted(strip):
                strip.set_volume(level)
        else:
            return False
        return True

    def _mpris_soon(self) -> None:
        soon = getattr(self, "_mpris_refresh_soon", None)
        if callable(soon):
            soon()

    def _sm_hub(self):
        try:
            from .notices import hub_of
            return hub_of(self)
        except Exception:
            return None
