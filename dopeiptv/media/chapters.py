"""A title's chapters in the player.

When what plays has chapters (core/chapters.py: a media server's film, one's
own file), the options menu's group of how it plays on has "Chapters":
each by its title or "Chapter n", with where it starts, the one on screen
checked - a pick goes there. The window's keys go to the next and the
previous one. Small ticks on the seek bars mark where each starts. Nothing
of it without chapters, nor for a live channel or a programme from the
archive (its bar is the programme's, not the stream's). The list is read
from the player once per stream, as soon as its length is known (``_chapters_poll``,
from the position poll), and again as the menu opens.

Mixed into EmbeddedPlayer; it reads the player's attributes.
"""
from __future__ import annotations

from ..core import chapters
from ..core.log import log
from ..i18n import tr
from .seek_slider import _format_time
from .menus import submenu


class ChaptersMixin:
    def _chapters_init(self) -> None:
        self._chapters: list[chapters.Chapter] = []
        self._chapters_read = False

    def _chapters_fresh(self) -> None:
        """A new stream: none known until the player lists them."""
        self._chapters = []
        self._chapters_read = False
        self._chapter_ticks()

    def _chapters_read_now(self) -> list:
        """The player's chapters for what plays, read now; [] where none apply."""
        m = self.video.mpv
        if m is None or self.current_url is None or self._seek_mode != "vod":
            return []
        try:
            raw, duration = m.chapter_list, m.duration
        except Exception as e:
            log.debug("chapters not read: %s", e)
            return []
        return chapters.parse(raw, duration)

    def chapter_list(self) -> list:
        """What plays' chapters (read again now)."""
        self._chapters = self._chapters_read_now()
        self._chapters_read = True
        self._chapter_ticks()
        return self._chapters

    def _chapters_poll(self, duration) -> None:
        """The position poll: the list read once per stream, as soon as its
        length is known - nothing more on every other poll."""
        if self._chapters_read or not duration or self._seek_mode != "vod":
            return
        self.chapter_list()

    def _chapter_ticks(self) -> None:
        dur = None
        m = self.video.mpv
        if self._chapters and m is not None:
            try:
                dur = m.duration
            except Exception:
                dur = None
        marks = chapters.fractions(self._chapters, dur) if self._seek_mode == "vod" else []
        for bar in (self.seek, self.fs_seek):
            bar.set_markers(marks)

    def chapter_label(self, ch) -> str:
        """A chapter as the person reads it: its title, or "Chapter n"."""
        n = next((i for i, c in enumerate(self._chapters) if c.place == ch.place), 0) + 1
        return ch.title or tr("chapter_n", n=n)

    def chapter_go(self, ch) -> bool:
        """Play on from chapter *ch*."""
        m = self.video.mpv
        if m is None or self.current_url is None:
            return False
        try:
            m.chapter = ch.place
            return True
        except Exception as e:
            log.debug("chapter %s not reached: %s", ch.place, e)
            return False

    def chapter_step(self, direction: int):
        """The next (> 0) or previous (< 0) chapter: the one gone to, or
        None (none, or past the last)."""
        chs = self._chapters if self._chapters_read else self.chapter_list()
        if not chs:
            return None
        try:
            pos = self.video.mpv.playback_time
        except Exception:
            pos = 0.0
        ch = chapters.target(chs, pos, direction)
        return ch if ch is not None and self.chapter_go(ch) else None

    def fill_chapters(self, menu) -> None:
        """The options menu's "Chapters", only where what plays has some."""
        chs = self.chapter_list()
        if not chs:
            return
        try:
            pos = self.video.mpv.playback_time
        except Exception:
            pos = None
        now = chapters.current(chs, pos)
        sub = submenu(menu, tr("opt_chapters"))
        for ch in chs:
            # A title from the file: "&" is a word, not Qt's shortcut mark.
            text = self.chapter_label(ch).replace("&", "&&")
            a = sub.addAction(f"{text}\t{_format_time(ch.start)}")
            a.setCheckable(True)
            a.setChecked(now is not None and ch.place == now.place)
            a.triggered.connect(lambda _c=False, c=ch: self.chapter_go(c))
