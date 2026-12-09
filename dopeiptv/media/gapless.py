"""Songs without a pause between them (``GaplessMixin``): while a song of
one's own music plays, the next song of the queue is handed to mpv as the
next entry of its own playlist, so mpv moves on to it with no gap - its
gapless audio keeps the sound device open across the two.

Only ever for one's own music: what plays and what comes next both a file
of this computer's that is music (``own_song``: an absolute path with a
music extension, no address); nothing is appended for anything else, so a
channel, a film or a stream reaches mpv as it always did. The next song is
appended with its own start and title (mpv's options for that file alone),
never a plain append, which would take the song before's start with it -
a libmpv that takes no options for a file gets none appended at all.

The player asks the window which song is next (``next_song``, the
window's: () -> (path, title) or None) once per song, once mpv plays it;
``renew_next`` asks again (the queue changed). When mpv has moved on by
itself, ``gapless_moved`` says so - and the end of the song before is no
end of the queue's (``_gl_eof_ignored``, mpv's end-file and the poll in
either order) - the window then starts that song as
it starts any next song, and ``play`` takes it as already playing
(``_gl_take``): nothing is loaded again. Any other play, and stop, let it
go (``_gl_forget``); a load replaces mpv's playlist, so nothing appended
outlives it.
"""
from __future__ import annotations

import os

from ..core.library import AUDIO_EXTS
from ..core.log import log
from ..core.privacy import url_for_log


def own_song(path) -> bool:
    """A file of this computer's that is music."""
    return (isinstance(path, str) and bool(path) and "://" not in path
            and os.path.isabs(path) and path.lower().endswith(AUDIO_EXTS)
            and os.path.isfile(path))


def append_with_options(m, path: str, options: dict[str, str], value) -> bool:
    """loadfile *path* as the playlist's next entry with *options* for it
    alone, in mpv 0.38's form and the older one; whether it was taken.
    *value*: the player's quoting of an option's value."""
    opts = ",".join(f"{k}={value(v)}" for k, v in options.items())
    for args in ((path, "append", "-1", opts), (path, "append", opts)):
        try:
            m.command("loadfile", *args)
            return True
        except Exception as e:
            log.debug("gapless: append with options (%d args): %s", len(args), e)
    return False


class GaplessMixin:
    next_song = None          # () -> (path, title) | None, the window's

    def _gl_init(self) -> None:
        self._gl_next: str | None = None      # appended after the song that plays
        self._gl_now: str | None = None       # mpv moved on to it by itself
        self._gl_asked: str | None = None     # the song the window was asked for
        self._gl_eof_early = False            # the song before's end came first
        self._gl_eof_owed = False             # ...or is still to come

    def _gl_forget(self) -> None:
        self._gl_next = self._gl_now = self._gl_asked = None
        self._gl_eof_early = self._gl_eof_owed = False

    def _gl_eof_ignored(self) -> bool:
        """(mpv's end of a file) The song that ended had the next one after
        it, which mpv plays by itself: no end of the queue's for the window -
        whichever comes first, this or the poll that sees mpv moved on. So
        the queue never steps twice and skips the song mpv went on to."""
        if self._gl_next is not None:
            self._gl_eof_early = True
            return True
        if self._gl_eof_owed:
            self._gl_eof_owed = False
            return True
        return False

    def renew_next(self) -> None:
        """The queue changed: the next song asked for again, at the next look."""
        self._gl_asked = None

    def _gl_poll(self, m) -> bool:
        """(the position poll) The next song handed over once the one that
        plays has started; True when mpv has moved on to it by itself."""
        cur = self.current_url
        if not own_song(cur):
            return False
        try:
            path = m.path
        except Exception:
            return False
        if self._gl_next and path == self._gl_next and cur != self._gl_next:
            self._gl_now, self._gl_next, self._gl_asked = self._gl_next, None, None
            self._gl_eof_owed, self._gl_eof_early = not self._gl_eof_early, False
            log.info("gapless: on to the next song %s", url_for_log(self._gl_now))
            try:
                self.gapless_moved.emit(self._gl_now)
            except RuntimeError:
                pass
            return True
        if path != cur or self._gl_asked == cur or self._gl_now:
            return False
        self._gl_asked = cur
        self._gl_hand_next(m)
        return False

    def _gl_hand_next(self, m) -> None:
        ask = self.next_song
        try:
            nxt = ask() if callable(ask) else None
        except Exception as e:
            log.debug("gapless: no next song: %s", e)
            nxt = None
        path, title = (nxt if isinstance(nxt, tuple) and len(nxt) == 2 else (None, ""))
        if self._gl_next and self._gl_next != path:
            try:
                m.command("playlist-clear")       # the one that plays stays
            except Exception as e:
                log.debug("gapless: the next song not taken back: %s", e)
            self._gl_next = None
        if not own_song(path) or path == self.current_url or path == self._gl_next:
            return
        try:
            m.command("playlist-clear")
        except Exception as e:
            log.debug("gapless: playlist not cleared: %s", e)
            return
        from .embedded import _option_value
        if append_with_options(m, path, {"start": "0", "force-media-title": title or "dopeIPTV"},
                               _option_value):
            self._gl_next = path

    def _gl_take(self, url: str) -> bool:
        """(play) *url* is the song mpv moved on to by itself: taken as
        playing - this play's one-shot choices let go as play() lets them go
        - and True. Anything else lets the next song go."""
        now, self._gl_now = self._gl_now, None
        m = self.video.mpv
        try:
            playing = m is not None and now is not None and url == now and m.path == url
        except Exception:
            playing = False
        if not playing:
            self._gl_next = self._gl_asked = None
            self._gl_eof_early = self._gl_eof_owed = False
            return False
        self._chan_armed = None
        self._ld_take_armed()
        self._pref_aid = self._pref_sid = None
        self._pref_sub_files = []
        self.current_url = url
        self._ao_path = url
        self._eof_seen = False
        self._gl_asked = None
        return True
