"""What the player is told of a title as it starts that only its source
knows (_play_open, once the player took the stream).

Where to skip: a recording's advert breaks comskip found (core/comskip.py,
read from the app's cache off the window's thread); a media server's marks
for a film's or an episode's intro,
recap and credits (providers/mediaserver.marks_of, read from what loading
the title brought), handed to the player's "Skip intro"
(media/skip_intro.py) at once; then the server - a media server at home,
never an IPTV provider - is asked once, off the window's thread, for its
own marks of that title as it starts playing (mediaserver.fetch_marks:
Jellyfin's media segments, Plex's item with its markers), handed over too
while the same stream still plays. Nothing is asked for a private
playback. A file's chapters the player reads itself.

The pictures along its timeline (media/thumbs.py): a media server's - its
trickplay tiles or index file (mediaserver.thumbs_of), fetched from that
server as the seek bar is hovered -, or a recording's own file's frames, or
those of one of the person's own videos (Local files' kind, a video by its
name - never music). Never for a live channel, and none at all for a
playback that is private (core/privacy.playback_private) - asked again
before each fetch, as private viewing may begin while it plays.

Mixed into MainWindow; every step swallows its own errors - nothing here
may keep a stream from playing.
"""
from __future__ import annotations

from functools import partial
from typing import Any

from ..core import privacy
from ..core.log import log
from ..core.workers import run_async
from . import playing_source


class _PlayExtrasMixin:
    def _player_extras(self, url: str, key: Any, kind: str, item: Any) -> None:
        """The player took *url*: what the source says of it besides."""
        p = getattr(self, "player", None)
        if p is None:
            return
        client = playing_source.client_for(self, item)      # its own source's, another in use or not
        try:
            marks: list = []
            fn = getattr(client, "marks_of", None)
            if kind in ("movie", "episode") and callable(fn) and key is not None:
                marks = list(fn(kind, key) or [])
            if marks:
                p.set_skip_marks(marks)
            ask = getattr(client, "fetch_marks", None)
            if (kind in ("movie", "episode") and callable(ask) and key is not None
                    and not privacy.playback_private(kind, key)):
                run_async(self.pool, partial(ask, kind, key),
                          partial(self._extras_marks_in, url, kind, key), self._extras_marks_failed)
        except Exception as e:
            log.debug("play extras: the marks to skip not handed over: %s", e)
        rec = getattr(self, "rec", None)
        if kind == "recording" and rec is not None:
            # The advert breaks comskip found in it (core/comskip.py): read
            # from the app's cache off this thread - nothing is asked of
            # anyone, so a private playback has them too.
            try:
                run_async(self.pool, partial(rec.ad_marks, str(url or "")),
                          partial(self._extras_ads_in, url), self._extras_marks_failed)
            except Exception as e:
                log.debug("play extras: the advert breaks not looked for: %s", e)
        try:
            is_video = getattr(self, "_is_video", None)
            video = kind == "local" and callable(is_video) and bool(is_video(str(url or "")))
            src = self._timeline_thumbs(url, key, kind, item, client, video=video)
            if src is not None:
                p.set_thumbs(src)
        except Exception as e:
            log.debug("play extras: no pictures on the timeline: %s", e)

    def _extras_marks_in(self, url: str, kind: str, key: Any, marks: Any) -> None:
        """The server's own marks came: to the player while that same
        stream plays (and is not private meanwhile)."""
        p = getattr(self, "player", None)
        if (p is None or not marks or getattr(p, "current_url", None) != url
                or privacy.playback_private(kind, key)):
            return
        try:
            p.set_skip_marks(list(marks))
        except Exception as e:
            log.debug("play extras: the server's marks not handed over: %s", e)

    def _extras_ads_in(self, url: str, marks: Any) -> None:
        """A recording's advert breaks came: to the player while it still
        plays that recording - "Skip ad" at each (media/skip_intro.py)."""
        p = getattr(self, "player", None)
        if p is None or not marks or getattr(p, "current_url", None) != url:
            return
        try:
            p.set_skip_marks(list(marks))
        except Exception as e:
            log.debug("play extras: the advert breaks not handed over: %s", e)

    @staticmethod
    def _extras_marks_failed(_err: Any = None) -> None:
        log.debug("play extras: the server's marks not asked: %s", _err)

    @staticmethod
    def _timeline_thumbs(url: str, key: Any, kind: str, item: Any, client: Any,
                         video: bool = False):
        """The pictures along this title's timeline (media/thumbs.py), or
        None: none for a live channel, none for a local file that is not a
        video by its name (*video*: music), none at all while it is private."""
        if kind not in ("movie", "episode", "recording", "local") \
                or (kind == "local" and not video) or privacy.playback_private(kind, key):
            return None

        def allowed() -> bool:
            return not privacy.playback_private(kind, key)
        from ..media import thumbs
        if kind == "recording":
            return thumbs.recording_thumbs(str(url or ""), allowed)    # the file itself
        if kind == "local":
            return thumbs.local_thumbs(str(url or ""), allowed)        # the person's own
        spec_of = getattr(client, "thumbs_of", None)
        get = getattr(client, "thumb_bytes", None)
        spec = spec_of(kind, key) if callable(spec_of) and key is not None else None
        if spec is None or not callable(get):
            return None
        from ..core import trickplay
        if spec.get("kind") == trickplay.TILES:
            return thumbs.TileThumbs(spec, get, allowed)
        return thumbs.BifThumbs(spec, get, allowed)
