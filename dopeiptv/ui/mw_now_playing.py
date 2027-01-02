"""Now playing in the window (``_NowPlayingMixin``): what plays when it is
sound alone - one's own music, a radio station or a podcast episode, a
stream the player found to have no picture - shown in the picture's place instead
of a black box (media/now_playing.py draws it; a station or an episode
the player finds a picture in shows it), unless the person chose a visualiser
there (Settings' and the player's own menu: ``COVER_KEY``). In Music
that choice only changes the artwork above the transport.

What it says comes from what the window holds already - the row played,
the queue, the station - at once, then from the song's own file on a
worker: its tags, its embedded cover, its words (core/audiotags.py,
core/lyrics.py), shown only while that song still plays. A station's
logo and what it says is on (its ICY title, "Artist - Title" split) follow
the station. Nothing here plays, stops or fetches anything from the
network: a picture is only one the loaders have, or a file of one's own.
"""
from __future__ import annotations

import os
from collections.abc import Callable, Sequence

from PyQt6.QtGui import QImage, QPixmap

from ..core import audiotags, lyrics
from ..core.disk_look import file_there
from ..core.log import log
from ..core.workers import run_async
from ..media.now_playing import NowPlaying
from ..media.song_queue import SongRow
from .mw_music_server import server_song

#: The household's choice: the cover and words (True) or a visualiser.
COVER_KEY = "music_cover"
#: Even loudness for one's own music (ReplayGain from its tags).
LEVEL_KEY = "music_replaygain"
#: The kinds that are sound alone by what they are.
SOUND_KINDS = ("radio", "podcast")


def split_icy(text: str) -> tuple[str, str]:
    """A station's "Artist - Title" as (title, artist); a line that is no
    pair as (it, "")."""
    text = (text or "").strip()
    for sep in (" - ", " – ", " — "):
        if sep in text:
            artist, _, title = text.partition(sep)
            if artist.strip() and title.strip():
                return title.strip(), artist.strip()
    return text, ""


class _Coming(Sequence):
    """The queue's coming songs as Now playing's list draws them, each made
    as it is asked for: a whole library may be the queue, and a few rows
    show."""

    def __init__(self, queue: list[dict], cached: Callable[[object], QPixmap | None],
                 mark: Callable[[], QPixmap]) -> None:
        self._queue, self._cached, self._mark = queue, cached, mark
        self._server: QPixmap | None = None

    def __len__(self) -> int:
        return len(self._queue)

    def __getitem__(self, i):
        if isinstance(i, slice):
            return tuple(self[n] for n in range(*i.indices(len(self))))
        it = self._queue[i]
        # A server song has no star here: the server's mark in its place.
        server = bool(it.get("_srv_song"))
        if server and self._server is None:
            self._server = self._mark()
        return SongRow(it.get("_artist", ""), it.get("_seconds"),
                       "" if server else it.get("_song_id", ""),
                       self._cached(it.get("stream_icon")), self._server if server else None)


class _NowPlayingMixin:

    def _np_cover_on(self) -> bool:
        return str(self.settings.value(COVER_KEY, "true")) == "true"

    def _np_cover_choose(self, on: bool = True) -> None:
        """(the player's menu) The cover and words in the picture's place:
        a visualiser up for what plays taken down, Now playing put up."""
        if not on:
            self._np_cover_off()
            return
        self.settings.setValue(COVER_KEY, "true")
        pl = getattr(self, "player", None)
        if pl is None:
            return
        if getattr(self, "_vis_active", False):
            self._vis_active = self._vis_tracks = False
            try:
                pl.set_visualiser(False, playing=True)
            except Exception as e:
                log.debug("visualiser teardown failed: %s", e)
        lp = getattr(self, "_last_playback", None) or {}
        if lp.get("url") and getattr(pl, "current_url", None):
            self._np_follow(lp["url"], self._playing_audio_only())

    def _np_cover_off(self) -> None:
        """Only radio and other audio-only streams give up the whole card."""
        self.settings.setValue(COVER_KEY, "false")
        pl = getattr(self, "player", None)
        card = pl.now_playing() if pl is not None else None
        if card is not None and card.music:
            return
        if card is not None:
            pl.set_now_playing(None)
        self._np_layout()

    def _np_layout(self) -> None:
        handle = getattr(self, "_player_resize", None)
        if handle is not None:
            handle.show_music(self._place == "music" and self._local_is_playing()
                              and self._np_is_song(self._last_playback.get("url"))
                              and self.player.now_playing() is not None)

    def _np_level_on(self) -> bool:
        return str(self.settings.value(LEVEL_KEY, "true")) == "true"

    def _np_is_song(self, url) -> bool:
        """A song of one's own: a music file, or the relay's address of a
        song of the home server's music (mw_music_server)."""
        if not isinstance(url, str) or not url.lower().endswith(self.AUDIO_EXTS):
            return False
        return "://" not in url or getattr(self, "_mu_srv_address", lambda _u: False)(url)

    def _np_kind_sound(self, url, kind: str) -> bool:
        return kind in SOUND_KINDS or (kind == "local" and self._np_is_song(url))

    def _np_follow(self, url, audio: bool) -> None:
        """(_apply_audio_visuals, every play) Now playing for what starts:
        shown for one's own music, a station, a podcast; gone for anything
        else - and only taken down where it was up."""
        pl = getattr(self, "player", None)
        if pl is None:
            return
        lp = getattr(self, "_last_playback", None) or {}
        kind = str(lp.get("kind") or "")
        sound = audio or self._np_kind_sound(url, kind)
        item = lp.get("item")
        music = kind == "local" and isinstance(item, dict) and item.get("_music")
        if not sound or not (music or self._np_cover_on()) or lp.get("url") != url:
            if pl.now_playing() is not None:
                pl.set_now_playing(None)
            self._np_layout()
            return
        self._np_gen = getattr(self, "_np_gen", 0) + 1
        pl.set_now_playing(self._np_from_row(lp))
        self._np_layout()
        if kind == "local" and "://" in str(url):
            # A server song: no file here to read - its row says what it
            # is, its cover comes from the server where the row had none.
            now = pl.now_playing()
            if now is not None and now.art is None:
                self._mu_srv_now_cover(item, self._np_gen)
        elif kind == "local":
            self._np_read_song(url, self._np_gen)

    def _np_stream_without_picture(self, audio_only: bool) -> None:
        """(_on_audio_only) a stream the player found to be sound alone: Now playing
        for it - its name and logo -, or gone when it has a picture after all."""
        pl = getattr(self, "player", None)
        if pl is None:
            return
        lp = getattr(self, "_last_playback", None) or {}
        if audio_only and self._np_cover_on():
            if pl.now_playing() is None:
                self._np_gen = getattr(self, "_np_gen", 0) + 1
                pl.set_now_playing(self._np_from_row(lp))
            self._np_cover_inside(pl)
        elif not audio_only and not (lp.get("kind") == "local"
                                     and self._np_is_song(lp.get("url"))):
            # A picture after all - a video podcast, a station with one: it
            # is shown. Only one's own song keeps the card, its cover art
            # being no picture.
            if pl.now_playing() is not None:
                pl.set_now_playing(None)

    def _np_cover_inside(self, pl) -> None:
        """The picture inside what plays (an episode's, a song's off the
        network), as our own player has read it, where there is no other."""
        now, cover = pl.now_playing(), getattr(pl.video.mpv, "cover", None)
        if now is None or now.art is not None or not callable(cover):
            return
        gen = getattr(self, "_np_gen", 0)

        def read() -> QImage | None:
            data = cover()
            return QImage.fromData(data) if data and len(data) <= 20_000_000 else None

        def got(image) -> None:
            now = pl.now_playing()
            if image is not None and not image.isNull() and gen == getattr(self, "_np_gen", 0) \
                    and now is not None and now.art is None:
                self._np_update(art=QPixmap.fromImage(image))

        run_async(self.pool, read, got, lambda _e: None)

    def _np_from_row(self, lp: dict) -> NowPlaying:
        """What the window holds of what plays, at once."""
        item = lp.get("item") if isinstance(lp.get("item"), dict) else {}
        kind = str(lp.get("kind") or "")
        title = str(lp.get("title") or item.get("name") or "")
        icon = lp.get("icon_url") or item.get("stream_icon") or ""
        art = self._np_cached(icon)
        if kind == "podcast":
            # The episode, its show under it, the show's own picture.
            if art is None and icon:
                self._np_fetch(icon, self._np_gen)
            show = str(item.get("podcast") or "")
            return NowPlaying(str(item.get("name") or title), [show] if show else [], art=art)
        if kind in SOUND_KINDS or kind == "live":
            lines = [str(item.get("country") or item.get("tags") or "").split(",")[0].strip()]
            icy = getattr(self, "_radio_icy_now", "") if kind == "radio" else ""
            if icy:
                song, artist = split_icy(icy)
                return NowPlaying(song, [artist, title], art=art, logo=True)
            if art is None and icon:
                self._np_fetch(icon, self._np_gen)
            return NowPlaying(title, [x for x in lines if x], art=art, logo=True)
        artist = str(item.get("_artist") or item.get("artist") or "")
        album = str(item.get("_album") or item.get("album") or "")
        if item.get("_srv_song"):
            # A server song's tags are not read here: its year from its row.
            album = " · ".join(x for x in (album, str(item.get("_year") or "")) if x)
        if art is None and icon:
            self._np_fetch(icon, self._np_gen)
        coming = self._np_upcoming()
        music = bool(kind == "local" and item.get("_music"))
        if music and hasattr(self, "_mu_list_timer"):
            self._mu_list_timer.start()
        return NowPlaying(str(item.get("_title") or title), [artist, album], art=art,
                          coming=coming[0] if coming else "", following=coming[1:],
                          music=music, song_key=item.get("_song_id", ""),
                          songs=self._np_song_rows() if music else (),
                          favorites=frozenset(self._mu_all_stars()) if music else frozenset(),
                          stars=not item.get("_srv_song") or self._mu_stars_kept())

    def _np_cached(self, icon) -> QPixmap | None:
        if not isinstance(icon, str) or not icon:
            return None
        for loader in (getattr(self, "poster_art", None), getattr(self, "logos", None)):
            try:
                hit = getattr(loader, "cache", {}).get(icon)
            except Exception:
                hit = None
            if hit is not None and not hit.isNull():
                return hit
        return None

    def _np_fetch(self, icon: str, gen: int) -> None:
        """The cover or logo through the loaders - a station's from where it
        lives, a song's from its folder - shown if it still plays."""
        loader = getattr(self, "poster_art", None) or getattr(self, "logos", None)
        if loader is None:
            return

        def got(pm) -> None:
            if gen == getattr(self, "_np_gen", 0) and pm is not None and not pm.isNull():
                self._np_update(art=pm)
        try:
            loader.get(icon, got)
        except Exception as e:
            log.debug("now playing: no picture: %s", e)

    def _np_upcoming(self) -> tuple[str, ...]:
        q = getattr(self, "_track_queue", []) or []
        i = getattr(self, "_track_index", -1)
        if not -1 <= i < len(q):
            return ()
        return tuple(str(it.get("_title") or it.get("name") or "♪") for it in q[i + 1:])

    def _np_song_rows(self) -> _Coming:
        queue = getattr(self, "_track_queue", []) or []
        index = getattr(self, "_track_index", -1)

        def mark() -> QPixmap:
            from .theme import P
            return self._action_pixmap("server", 16, P["accent"])
        return _Coming(queue[index + 1:], self._np_cached, mark)

    def _np_read_song(self, path: str, gen: int) -> None:
        """The song's own tags, cover and words, read on the pool."""
        embedded = getattr(self, "_embedded_cover", None)

        def work():
            got = audiotags.probe(path)
            cover = ""
            if callable(embedded):
                try:
                    cover = embedded(path) or ""
                except Exception:
                    cover = ""
            image = None
            if cover and os.path.isfile(cover):
                img = QImage(cover)
                image = img if not img.isNull() else None
            return got, lyrics.of(path, got.lyrics), image

        def done(result) -> None:
            if gen != getattr(self, "_np_gen", 0):
                return
            got, words, image = result
            tags = got.tags
            changes: dict = {"words": words or None}
            if tags.get("title"):
                changes["title"] = tags["title"]
            line = [tags.get("artist") or tags.get("albumartist") or "",
                    " · ".join(x for x in (tags.get("album") or "",
                                           (tags.get("date") or "")[:4]) if x)]
            if any(line):
                changes["lines"] = line
            pl = getattr(self, "player", None)
            now = pl.now_playing() if pl is not None else None
            if image is not None and (now is None or now.art is None):
                changes["art"] = QPixmap.fromImage(image)
            self._np_update(**changes)
            lp = getattr(self, "_last_playback", None) or {}
            item = lp.get("item") or {}
            if (image is None and now is not None and now.music and now.art is None
                    and not lp.get("icon_url") and isinstance(item, dict) and not item.get("stream_icon")
                    and self.settings.value("music_art_online", "true") == "true"):
                from ..providers import album_art

                def found(url):
                    if (url and gen == self._np_gen and album_art.allowed(path)
                            and self.settings.value("music_art_online", "true") == "true"
                            and now.art is None):
                        self._np_fetch(url, gen)

                run_async(self.pool, lambda: album_art.lookup(path, tags), found, lambda _e: None)

        run_async(self.pool, work, done, lambda _e: None)

    def _np_update(self, **changes) -> None:
        pl = getattr(self, "player", None)
        now = pl.now_playing() if pl is not None else None
        if now is None:
            return
        for k, v in changes.items():
            setattr(now, k, v)
        pl.set_now_playing(now)

    def _np_queue_changed(self) -> None:
        """The queue changed: what comes next said again, and handed to the player
        again for the next song (media/gapless.py)."""
        pl = getattr(self, "player", None)
        if pl is None:
            return
        pl.renew_next()
        now = pl.now_playing()
        if now is not None and self._local_is_playing():
            coming = self._np_upcoming()
            self._np_update(coming=coming[0] if coming else "", following=coming[1:],
                            songs=self._np_song_rows() if now.music else ())

    def _np_icy(self, text: str) -> None:
        """(the ICY poll) What the station says is on changed."""
        pl = getattr(self, "player", None)
        now = pl.now_playing() if pl is not None else None
        if now is None or not now.logo:
            return
        lp = getattr(self, "_last_playback", None) or {}
        station = str(lp.get("title") or "")
        if text:
            song, artist = split_icy(text)
            self._np_update(title=song, lines=[artist, station])
        else:
            self._np_update(title=station, lines=[])

    # -- the next song without a pause (media/gapless.py) ---------------------------------

    def _np_next_song(self):
        """The song the player may play next without a pause: the queue's next
        playable song after the one that plays - the one the queue would
        play itself."""
        if not self._local_is_playing():
            return None
        q = getattr(self, "_track_queue", []) or []
        i = getattr(self, "_track_index", -1)
        if not (0 <= i < len(q)):
            return None
        for it in q[i + 1:]:
            path = it.get("_path")
            if server_song(path):
                return None     # the server's next song starts as the queue starts it
            # Not made ready when its disk has yet to answer: the queue starts it.
            if file_there(path, unsure=False):
                if not self._np_is_song(path):
                    return None
                return path, str(it.get("_title") or it.get("name") or os.path.basename(path))
        return None

    def _np_gapless_moved(self, path: str) -> None:
        """The player moved on to the next song by itself: started as the queue
        starts its next song - the player takes it as playing already. Not
        taken (it may not start here), it is stopped as Stop stops it."""
        if not self._queue_step(1) or getattr(self.player, "_gl_now", None):
            log.info("gapless: the next song was not taken - stopped")
            self.player._gl_forget()
            self._stop_playback() if hasattr(self, "_stop_playback") else self.player.stop()

    def _np_level(self, url, audio: bool) -> None:
        """Even loudness for one's own music; put back for anything else,
        and only where it was set (the player's set_replaygain)."""
        pl = getattr(self, "player", None)
        if pl is None or not hasattr(pl, "set_replaygain"):
            return
        lp = getattr(self, "_last_playback", None) or {}
        song = lp.get("kind") == "local" and self._np_is_song(url)
        pl.set_replaygain("album" if song and self._np_level_on() else "no")
