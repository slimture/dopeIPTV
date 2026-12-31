"""What floats over the picture, as the player shows it.

The big play/pause disc in the centre, the docked hover scrubber, the
TIMESHIFT pill, which seek bar a stream uses (and a catch-up programme's
virtual window), the "Next episode" card over an episode's last stretch,
and fullscreen's controls and info text with the pointer hidden while
idle. Each is a sibling of the video, never a child of the GL surface,
placed against the surface that has the picture (the docked video, or the
pop-out's mirror).

Mixed into EmbeddedPlayer; it reads the player's attributes.
"""
from __future__ import annotations

import sys
from collections.abc import Callable

from PyQt6.QtCore import QPoint, QSize, Qt, QTimer
from PyQt6.QtWidgets import QApplication

from ..core.log import log
from ..i18n import tr
from .control_icons import _control_icon


class PlayerOverlaysMixin:
    # -- centre play/pause button ---------------------------------------------

    def _position_center_btn(self) -> None:
        b = self.center_btn
        b.move((self.width() - b.width()) // 2,
               (self.height() - b.height()) // 2)

    def _update_center_icon(self) -> None:
        paused = bool(getattr(self, "_paused", False))
        # Single source of truth for "which glyph is on the button" - _reveal_
        # center reads it to know whether the icon needs redrawing at all.
        self._center_icon_paused = paused
        glyph = "play" if paused else "pause"
        self.center_btn.setIcon(_control_icon(glyph, "#FFFFFF", 30))
        self.center_btn.setIconSize(QSize(30, 30))
        self._name_pause()

    def _reveal_center(self) -> None:
        """Show the centre button and, while playing, arm its fade. While
        paused it stays up until the user resumes.

        This runs on EVERY pointer event over the video, so it must do nothing
        when nothing changed. Redrawing the glyph, re-placing and re-raising
        the button on each event dirtied the region under it as fast as the
        mouse reports - and every one of those repaints costs a slice of a
        video blit, which is why dragging the pointer across a maximized
        video felt sluggish. Placement is handled by the resize path."""
        card = getattr(self, "_np_card", None)
        if (getattr(self, "current_url", None) is None
                or (card is not None and card.showing and card.showing.music)):
            self.center_btn.hide()
            return
        paused = bool(getattr(self, "_paused", False))
        if not paused and self.loading_shown():
            return      # the loading indicator has the centre
        said = getattr(self, "account_card_shown", None)
        if said is not None and said():
            self.center_btn.hide()
            return      # ... and so has the account's card
        if paused is not getattr(self, "_center_icon_paused", None):
            self._update_center_icon()
        if not self.center_btn.isVisible():
            self._position_center_btn()
            self.center_btn.show()
            self.center_btn.raise_()
        if paused:
            self._center_hide_timer.stop()
        else:
            self._center_hide_timer.start()

    def _maybe_hide_center(self) -> None:
        # Keep it up while paused; otherwise let it fade.
        if not getattr(self, "_paused", False):
            self.center_btn.hide()

    # -- a move over the picture ------------------------------------------------

    def _pointer_over_picture(self) -> None:
        """The pointer really moved over the picture, whatever widget it is
        over - the video, a control, the centre button, the stats (told by
        the app-wide filter, embedded._MacInputFilter). Everything a move
        brings up comes up together, in every mode: the full screen's
        controls, the docked scrubber, the rewind row, a catch-up channel's
        timeline, the pop-out's bar and the sleep timer's pill. Keep the
        picture clear while playing. A click can still reveal the disc."""
        if self.tv_pointer is not None:
            self._show_overlay()                # the pointer alone
            self.tv_pointer()
            if getattr(self, "_paused", False):
                self._reveal_center()
            self._reveal_sleep_badge()
            self._reveal_skip()
            self._origin_reveal()
            return
        if self._fs_ui:
            if self.fs_controls.isVisible():
                self._overlay_timer.start()     # up already: only its fade
            else:
                self._show_overlay()
        elif self._seekable:
            self._show_seek_overlay()
        self._reveal_local_buffer()
        if self._seek_mode == "timeline":
            self._show_ts_timeline()
        if self._in_popout():
            self._reveal_popout_bar()           # nothing unless it auto-hides
        if getattr(self, "_paused", False):
            self._reveal_center()
        self._reveal_sleep_badge()              # nothing without a timer
        self._reveal_skip()                     # nothing outside a marked stretch
        self._origin_reveal()                   # nothing without another's stream

    # -- timeline in the docked bar -------------------------------------------

    def _show_seek_overlay(self) -> None:
        if (self._fs_ui or getattr(self, "_song_transport", False)
                or self._seek_mode in ("live", "timeline") or not self._seekable
                or not self.seek_overlay.isHidden()):
            return
        self.seek.show()
        self.time_lbl.show()
        self.seek_overlay.show()
        self._lock_video_box()

    def _hide_seek_overlay(self, force: bool = False) -> None:
        if not self.seek_overlay.isHidden() and (force or not self.seek.dragging):
            self.seek_overlay.hide()
            self._lock_video_box()

    # -- overlay ---------------------------------------------------------------

    def set_live_badge(self, kind: str | None) -> None:
        """Show a top-left 'not live' pill when watching the catch-up archive or
        while a live stream is paused (behind the live edge). Anything else -
        including the live edge itself - hides it (no permanent LIVE tag)."""
        b = self.live_badge
        if kind != "timeshift":
            b.hide()
            self._resettle_speed_badge()
            return
        b.setText("⧗ " + tr("player_timeshift"))
        b.setStyleSheet(
            "background: rgba(0,0,0,150); color: #FFFFFF;"
            "border-radius: 9px; padding: 3px 9px;"
            "font-size: 11px; font-weight: 700;")
        b.adjustSize()
        self._place_live_badge()
        b.show()
        b.raise_()
        self._resettle_speed_badge()

    def _place_live_badge(self) -> None:
        """In the video's top-left corner - right of the origin's pill when
        that one is up over the same picture (media/origin_pill.py)."""
        b = self.live_badge
        beside = self._origin_beside(b)
        if beside is not None:
            b.move(*beside)
            return
        tl = self.video.geometry().topLeft()
        b.move(tl.x() + 12, tl.y() + 12)

    def _resettle_speed_badge(self) -> None:
        # The speed's pill sits beside this one (media/speed.py).
        badge = getattr(self, "speed_badge", None)
        if badge is not None and badge.isVisible():
            self._place_speed_badge()

    def set_seek_mode(self, mode: str) -> None:
        """Pick which seek UI this stream uses (see _seek_mode). Hides the VOD
        seek overlay for live/timeline so only one bar is ever shown."""
        self._seek_mode = mode
        self._relayout_controls()
        # A programme from the archive has its own LIVE on its bars.
        for b in (getattr(self, "prog_live_btn", None), getattr(self, "fs_live_btn", None)):
            if b is not None:
                b.setVisible(mode == "program")
        if mode != "timeline":
            self.exit_timeshift()
        if mode != "program":
            self._program_window = 0.0
            self._program_base = 0.0
        if mode in ("live", "timeline"):
            self._hide_seek_ui()
            # A live channel plays at normal speed (media/speed.py).
            m = self.video.mpv
            if m is not None:
                self._speed_fresh(m)
        elif mode == "program" and self._fs_ui:
            # A program-scrub re-load runs play() -> _hide_seek_ui(); re-show the
            # fullscreen scrubber right away so the full-width bar isn't left as
            # an empty gap until the next position poll.
            for w in self._seek_widgets():
                w.setVisible(True)

    def set_program_window(self, secs: float, base: float = 0.0) -> None:
        """In 'program' mode, present the seek bar as the whole picked programme
        (*secs* long), with the currently loaded archive segment beginning
        *base* seconds into it. The provider's archive stream usually runs on
        past the programme to the live edge - and in-stream seeking on it snaps
        to live - so the bar is a *virtual* timeline: scrubbing it re-loads the
        archive at the chosen offset (program_seek) instead of seeking the player."""
        self._program_steps.stop()
        self._program_to = None
        self._program_window = max(0.0, float(secs or 0.0))
        self._program_base = max(0.0, float(base or 0.0))

    def set_overlay_info(self, text: str) -> None:
        self._overlay_text = text or ""
        if self._fs_ui and self.overlay.isVisible():
            self.overlay.setText(self._overlay_text)
            self._place_overlay()

    # How close to the end the "Next episode" card appears, in seconds.
    # The user's choice, from Settings > Playback; 0 turns the card off.
    #
    # Not computed here any more. It was a fixed minute, then six percent of
    # the runtime capped at three minutes, and the answer both times was
    # "still too late" - because where the credits start is a property of
    # the show, not of its length, and nothing in the file says where.
    NEXTUP_DEFAULT_SECS = 180
    # How far the card sits from the corner of the picture. Hard into the
    # corner reads as a system control rather than an offer.
    NEXTUP_INSET = 28

    def _nextup_window(self, dur: float) -> float:
        """Seconds before the end at which the card appears, or 0 for off."""
        try:
            v = int(self._settings.value(
                "nextup_lead_secs", self.NEXTUP_DEFAULT_SECS)) \
                if self._settings else self.NEXTUP_DEFAULT_SECS
        except (TypeError, ValueError):
            v = self.NEXTUP_DEFAULT_SECS
        # Never past the start of what it is offering to skip.
        return max(0, min(v, dur * 0.5)) if dur > 0 else 0

    def set_next_available(self, available: bool) -> None:
        """Whether a next episode (or a next queued file) is there to go to.
        The app calls this when it starts a stream. It brings up the "Next
        episode" card near the end and full screen's menu entry, and while
        ◀ ▶ step the episodes (set_zap_kind) it lets ▶ be pressed. ▶ is the
        next one then and a queued file's next too, so there is no button
        of its own for it (#66: two ⏭ side by side)."""
        self._next_available = bool(available)
        episode = getattr(self, "_zap_kind", "channel") == "episode"
        # An episode's ◀ ▶ only where there is one to go to.
        before = not episode or getattr(self, "_prev_available", False)
        after = not episode or self._next_available
        for b, ok in ((getattr(self, "prev_btn", None), before),
                      (getattr(self, "fs_prev_btn", None), before),
                      (getattr(self, "next_btn", None), after),
                      (getattr(self, "fs_next_btn", None), after)):
            if b is not None:
                b.setEnabled(ok)
        if not available:
            self._hide_nextup()

    def set_zap_kind(self, kind: str, prev: bool = False) -> None:
        """What ◀ ▶ step through: "episode" while one plays - the one before
        and after in its series, as the media keys and the phone remote
        have it (*prev*: there is one before) - else "channel"."""
        self._zap_kind = "episode" if kind == "episode" else "channel"
        self._prev_available = bool(prev) and self._zap_kind == "episode"
        self._zap_words()
        self.set_next_available(getattr(self, "_next_available", False))

    def _zap_words(self) -> None:
        """◀ ▶'s tooltips and what a screen reader calls them, by what they
        step through."""
        episode = getattr(self, "_zap_kind", "channel") == "episode"
        prev = tr("tooltip_previous_episode" if episode else "tooltip_previous_channel")
        nxt = tr("tooltip_next_episode" if episode else "tooltip_next_channel")
        for btn, words, key in (
                (getattr(self, "prev_btn", None), prev, "Ctrl+Left"),
                (getattr(self, "next_btn", None), nxt, "Ctrl+Right"),
                (getattr(self, "fs_prev_btn", None), prev, "Ctrl+Left" if episode else "Left"),
                (getattr(self, "fs_next_btn", None), nxt, "Ctrl+Right" if episode else "Right")):
            if btn is not None:
                btn.setToolTip(f"{words} ({key})")
                btn.setAccessibleName(words)

    def _on_nextup_clicked(self) -> None:
        self._hide_nextup()
        self.next_episode.emit()

    def _hide_nextup(self) -> None:
        b = getattr(self, "nextup_btn", None)
        if b is not None and not b.isHidden():
            b.hide()

    def _update_nextup(self, pos: float, dur: float) -> None:
        """Show the card over the closing stretch of an episode.

        Only where there IS a next episode and the length is known, so a
        live channel (no duration) and the last episode of a series never
        show it. Never over music - sound with no picture: its queue goes on
        by itself, and ▶ is the next song. Seeking back out of the window
        takes it away again."""
        b = getattr(self, "nextup_btn", None)
        if b is None:
            return
        left = (dur - pos) if (dur and dur > 0 and pos >= 0) else -1
        sound = getattr(self, "audio_only", None)
        if not (self._next_available and not (callable(sound) and sound())
                and 0 < left <= self._nextup_window(dur)):
            self._hide_nextup()
            return
        if b.isHidden():
            b.adjustSize()
            b.show()
        b.raise_()
        self._place_nextup()

    def _place_nextup(self) -> None:
        """Bottom-right of whatever surface is showing the picture - the
        docked video, or the mirror while popped out.

        Mapped rather than read off geometry(): the card and the surface do
        not always share a parent (docked the card sits on the player, in
        the pop-out on the pop-out window), and geometry() is relative to
        the SURFACE's parent. Reading it raw put the card adrift in the
        middle of the picture."""
        b = self.nextup_btn
        surf = self._ov_surface
        b.adjustSize()
        par = b.parentWidget()
        try:
            tl = surf.mapTo(par, QPoint(0, 0)) if par is not None \
                else surf.geometry().topLeft()
        except (RuntimeError, TypeError):
            tl = surf.geometry().topLeft()
        # Clear whatever floats over the bottom of the picture, and nothing
        # more. Only fullscreen has anything there - the control bar - and the
        # flat 88 px was sized for that case, so docked and popped out the card
        # rode a bar's height too high over empty picture. The bar's sizeHint
        # rather than its height, because it auto-hides after a few idle
        # seconds and the card must not hop down when it goes.
        gap = self.NEXTUP_INSET
        if getattr(self, "tv_floor", None) is not None:
            gap = self.height() - self._fs_floor()          # above TV mode's info bar
        elif self._fs_ui:
            gap += self.fs_controls.sizeHint().height() + 12
        elif getattr(self, "_seek_mode", "") in ("vod", "program"):
            # Docked and popped out the hover scrubber comes up over the
            # picture's bottom (_place_seek_overlay: 10 px in): at 28 px
            # the card lay over its timeline.
            scrub = getattr(self, "seek_overlay", None)
            gap += (scrub.sizeHint().height() + 10) if scrub is not None else 0
        b.move(tl.x() + surf.width() - b.width() - self.NEXTUP_INSET,
               tl.y() + surf.height() - b.height() - gap)

    def set_fullscreen_ui(self, fullscreen: bool) -> None:
        log.info("VID set_fullscreen_ui(%s): video=%dx%d ctx=%s popout=%s",
                 fullscreen, self.video.width(), self.video.height(),
                 self.video._ctx is not None, self._popout_mode)
        self._fs_ui = fullscreen
        self._sync_bar_switch()
        self.bar.setVisible(not fullscreen)
        if fullscreen:
            self._hide_seek_overlay(force=True)
            self._set_local_buffer_visible(False)   # fullscreen has its own
            self._lock_video_box()
            # Before the controls: they are raised over it, never under.
            self._keep_stats_up()
            self._show_overlay()
            # Focus the surface that is actually on screen: with a mirror up
            # the docked widget is behind a placeholder in another window,
            # so focusing it sent every key press to the wrong window.
            (getattr(self, "_mirror", None) or self.video).setFocus(
                Qt.FocusReason.OtherFocusReason)
        else:
            self._hide_fs_ui()
            self._overlay_timer.stop()
            for w in self._cursor_surfaces():
                w.unsetCursor()
            self._mac_show_cursor()
            self._mac_follow_pointer()
            # The docked height is now a constant, not derived from
            # self.height(), so restoring it doesn't depend on the window
            # having finished its async resize back from fullscreen - it
            # can't lock in a stale size. Re-apply once now and once on the
            # next tick to be robust against the transition ordering.
            self._lock_video_box()
            QTimer.singleShot(0, self._lock_video_box)
            self._keep_stats_up()

    def _cursor_surfaces(self) -> list:
        """Every surface the pointer can actually be over.

        A pop-out's picture lives in the MIRROR, in its own
        window - so blanking the cursor on the player and the docked video
        left the pointer sitting visibly over the video, which is what it
        was doing there."""
        out = [self, self.video]
        m = getattr(self, "_mirror", None)
        if m is not None:
            out.append(m)
        return out

    def _hide_fs_ui(self) -> None:
        # Never take the controls and cursor away under an open menu or
        # dialog (subtitle/audio pickers, the right-click menu): the user is
        # mid-choice, and blanking the cursor there strands them without a
        # pointer. Re-arm and try again once the popup is gone.
        if self._fs_ui and (QApplication.activePopupWidget() is not None
                            or QApplication.activeModalWidget() is not None):
            self._overlay_timer.start()
            return
        self.overlay.hide()
        self.fs_controls.hide()
        self._origin_sync()             # the origin's pill goes with them
        if self._fs_ui:
            if sys.platform == "darwin":
                self._mac_hide_cursor()     # one way alone: two had to agree
                return                      # before it was seen again
            for w in self._cursor_surfaces():
                w.setCursor(Qt.CursorShape.BlankCursor)

    def tv_over(self, pointer: Callable[[], None] | None = None,
                floor: Callable[[], int] | None = None) -> None:
        """TV mode's picture has an info bar of its own where full screen's
        controls would be: they stay away, *pointer* is told of each move
        instead, and the rewind rows go above *floor*. None: as usual."""
        self.tv_pointer, self.tv_floor = pointer, floor
        if pointer is not None:
            self.overlay.hide()
            self.fs_controls.hide()

    def _fs_floor(self) -> int:
        """Full screen: where what floats at the bottom begins, kept even
        while it is hidden - the rewind rows go above it."""
        if self.tv_floor is not None:
            return self.tv_floor() - 12
        return self.height() - 24 - self.fs_controls.sizeHint().height() - 12

    def _show_overlay(self) -> None:
        for w in self._cursor_surfaces():
            w.unsetCursor()
        if self.tv_pointer is not None:
            self._overlay_timer.start()         # the pointer goes again
            return
        if self._overlay_text:
            self.overlay.setText(self._overlay_text)
            self.overlay.show()
        self.fs_controls.show()
        self._place_overlay()
        self.overlay.raise_()
        self.fs_controls.raise_()
        self._origin_sync()             # and comes with them
        self._overlay_timer.start()

    def _place_overlay(self) -> None:
        margin = 12 if self.width() < 420 else 24
        self.fs_controls.setFixedWidth(max(80, self.width() - 2 * margin))
        self.fs_controls.adjustSize()
        self.fs_controls.move(
            self.width() - self.fs_controls.width() - margin,
            self.height() - self.fs_controls.height() - margin)
        # Hug the text instead of always reserving a wide box: measure the
        # widest line and only wrap (up to the cap) when it's genuinely long.
        fm = self.overlay.fontMetrics()
        lines = (self.overlay.text() or "").split("\n")
        text_w = max((fm.horizontalAdvance(ln) for ln in lines), default=0)
        cap = min(self.width() - 2 * margin, 640)
        self.overlay.setFixedWidth(max(120, min(text_w + 34, cap)))
        self.overlay.adjustSize()
        self._position_overlay_info()

    def _position_overlay_info(self) -> None:
        """Keep the text above the highest visible row, whichever appeared first."""
        if self.overlay.isHidden():
            return
        top = self.fs_controls.y()
        for row in (self.local_buffer_bar, self.ts_timeline):
            if row.isVisible():
                top = min(top, row.y())
        self.overlay.move(self.fs_controls.x(), top - 8 - self.overlay.height())
