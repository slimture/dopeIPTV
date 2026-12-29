"""Skip intro - and a recap or the credits where they are marked - in the
player.

While the picture is in a stretch core/skip_marks.py knows of - a media
server's own marks (``set_skip_marks``, from the window as the title starts)
or a chapter of the file's whose title says so (media/chapters.py's list,
read once per stream) - a small pill over the picture offers to skip it:
"Skip intro", "Skip recap", "Skip credits" - "Skip ad" at an advert break
comskip found in a recording (core/comskip.py) - in the "Next episode"
card's look and corner. A click - or, only while the pill is on screen, Enter on
the picture or the remote's OK (TV mode, the phone remote through it) -
goes to the stretch's end. It fades after ``SHOW_MS``; a move over the
picture brings it back while the stretch lasts, and so does Enter or OK,
which then does what it always did (``skip_reveal``): the next one skips.
Never anything skipped by itself, never on live TV or a programme from the
archive (its bar is the programme's), and not at all while Settings >
Playback's "Show Skip intro" is off. Credits give way to the "Next episode"
card when it is up: it offers more.

Nothing is told to the player at a stream's start (``_skip_fresh`` only forgets the
last title's marks); a skip is one absolute seek. The player takes it a moment
later, so until the picture has left the stretch skipped - or ``SETTLE_S``
has gone by - that stretch's pill stays away (``_skip_landing``): one press
is enough, and a recap skipped into an intro offers the intro once it is
there.

Mixed into EmbeddedPlayer; it reads the player's attributes.
"""
from __future__ import annotations

import time

from PyQt6.QtCore import QPoint, Qt, QTimer
from PyQt6.QtWidgets import QPushButton

from ..core import skip_marks
from ..core.log import log
from ..i18n import tr

#: The setting: "false" shows no pill.
SETTING = "skip_intro_show"
#: How long the pill stays up untouched (ms).
SHOW_MS = 8000
#: How long a stretch just skipped stays without its pill while the player's seek
#: is on its way (s) - the position poll still reads the old place meanwhile.
SETTLE_S = 5.0
_WORDS = {skip_marks.INTRO: "skip_intro", skip_marks.RECAP: "skip_recap",
          skip_marks.CREDITS: "skip_credits", skip_marks.AD: "skip_ad"}


class SkipIntroMixin:
    def _skip_init(self) -> None:
        self._skip_source: list[skip_marks.Mark] = []
        self._skip_chapters: list[skip_marks.Mark] | None = None
        self._skip_now: skip_marks.Mark | None = None
        # The stretch just skipped and until when it waits for the seek.
        self._skip_left: skip_marks.Mark | None = None
        self._skip_settle = 0.0
        # A sibling of the video like the "Next episode" card, never a child
        # of the GL surface (see EmbeddedPlayer's _blackout).
        b = self.skip_btn = QPushButton(tr("skip_intro"), self, objectName="SkipIntro")
        b.setAccessibleName(tr("skip_intro"))
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        b.setStyleSheet(
            "QPushButton#SkipIntro { background: rgba(20,20,26,220);"
            " color: #FFFFFF; border: 1px solid rgba(255,255,255,60);"
            " border-radius: 8px; padding: 10px 16px; font-size: 13px;"
            " font-weight: 600; }"
            "QPushButton#SkipIntro:hover { background: rgba(40,40,50,235); }")
        b.clicked.connect(self.skip_take)
        b.hide()
        self._skip_fade = QTimer(self)
        self._skip_fade.setSingleShot(True)
        self._skip_fade.setInterval(SHOW_MS)
        self._skip_fade.timeout.connect(b.hide)

    def _skip_fresh(self) -> None:
        """A new title: none of the last one's marks, no pill."""
        self._skip_source = []
        self._skip_chapters = None
        self._skip_left = None
        self._skip_drop()

    def _skip_drop(self) -> None:
        self._skip_now = None
        self._skip_fade.stop()
        if not self.skip_btn.isHidden():
            self.skip_btn.hide()

    def set_skip_marks(self, marks) -> None:
        """The source's marks for what plays now (core/skip_marks, as a row
        keeps them) - read as from outside."""
        self._skip_source = skip_marks.clean(marks)

    def _skip_wanted(self) -> bool:
        s = self._settings
        try:
            return s is None or str(s.value(SETTING, "true")) != "false"
        except Exception:
            return True

    def _skip_marks_now(self, dur: float) -> list[skip_marks.Mark]:
        """The source's marks, and a chapter's where it has none - the
        chapters' worked out once, as soon as they are read."""
        if self._skip_chapters is None and getattr(self, "_chapters_read", False):
            self._skip_chapters = skip_marks.from_chapters(self._chapters, dur or None)
        source = skip_marks.clean(self._skip_source, dur or None) if dur else self._skip_source
        return skip_marks.merged(source, self._skip_chapters or [])

    def _update_skip(self, pos: float, dur: float) -> None:
        """The position poll: the pill up while the picture is in a marked
        stretch of a title with a length, else away."""
        if (self.current_url is None or self._seek_mode != "vod" or not dur
                or not self._skip_wanted()):
            self._skip_drop()
            return
        marks = self._skip_marks_now(dur)
        mark = skip_marks.at(marks, pos) if marks else None
        if self._skip_landing(pos) and mark == self._skip_left:
            mark = None             # the seek out of it has not landed yet
        nextup = getattr(self, "nextup_btn", None)
        if mark is not None and mark.kind == skip_marks.CREDITS and nextup is not None \
                and not nextup.isHidden():
            mark = None             # the "Next episode" card offers more
        if mark is None:
            self._skip_drop()
            return
        if mark != self._skip_now:
            self._skip_now = mark
            words = tr(_WORDS[mark.kind])
            self.skip_btn.setText(words)
            self.skip_btn.setAccessibleName(words)
            self._skip_show()
        elif not self.skip_btn.isHidden():
            self._place_skip()

    def _skip_landing(self, pos: float) -> bool:
        """Whether a skip's seek is still on its way: the picture still in
        the stretch skipped and ``SETTLE_S`` not gone by. Landed - or given
        up - the stretch is forgotten, so a seek back into it offers it
        again."""
        left = self._skip_left
        if left is None:
            return False
        if skip_marks.at([left], pos) is None or time.monotonic() >= self._skip_settle:
            self._skip_left = None
            return False
        return True

    def _skip_show(self) -> None:
        b = self.skip_btn
        b.adjustSize()
        b.show()
        b.raise_()
        self._place_skip()
        self._skip_fade.start()

    def _reveal_skip(self) -> None:
        """A move over the picture: the pill back while the stretch lasts."""
        if self._skip_now is not None and self.skip_btn.isHidden():
            self._skip_show()
        elif self._skip_now is not None:
            self._skip_fade.start()

    def skip_offered(self) -> bool:
        """Whether Enter or the remote's OK skips now: in a marked stretch
        with the pill on screen - never once it has faded."""
        return (self._skip_now is not None and self.current_url is not None
                and not self.skip_btn.isHidden())

    def skip_reveal(self) -> bool:
        """Enter or OK with the pill faded: the pill back for the rest of
        the stretch, nothing skipped. True when it came back."""
        if self._skip_now is None or self.current_url is None or not self.skip_btn.isHidden():
            return False
        self._skip_show()
        return True

    def skip_take(self) -> bool:
        """Go to the end of the stretch the pill offers; True when asked."""
        mark = self._skip_now
        m = self.video.mpv
        self._skip_drop()
        if mark is None or m is None or self.current_url is None:
            return False
        try:
            m.command("seek", round(mark.end, 3), "absolute")
        except Exception as e:
            log.debug("skip: the seek was not taken: %s", e)
            return False
        self._skip_left = mark
        self._skip_settle = time.monotonic() + SETTLE_S
        log.info("skip: %s skipped (%.0f s)", mark.kind, mark.end - mark.start)
        return True

    def _place_skip(self) -> None:
        """Bottom-right of the surface that has the picture, as the "Next
        episode" card sits - over it when that is up too."""
        b = self.skip_btn
        surf = self._ov_surface
        par = b.parentWidget()
        try:
            tl = surf.mapTo(par, QPoint(0, 0)) if par is not None else surf.geometry().topLeft()
        except (RuntimeError, TypeError):
            tl = surf.geometry().topLeft()
        gap = self.NEXTUP_INSET
        if getattr(self, "tv_floor", None) is not None:
            gap = self.height() - self._fs_floor()          # above TV mode's info bar
        elif self._fs_ui:
            gap += self.fs_controls.sizeHint().height() + 12
        else:
            scrub = getattr(self, "seek_overlay", None)
            gap += (scrub.sizeHint().height() + 10) if scrub is not None else 0
        nextup = getattr(self, "nextup_btn", None)
        if nextup is not None and not nextup.isHidden():
            gap += nextup.height() + 10
        b.move(tl.x() + surf.width() - b.width() - self.NEXTUP_INSET,
               tl.y() + surf.height() - b.height() - gap)
