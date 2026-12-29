"""Playback speed in the player, and its pill over the picture.

What has a length (a film, an episode, a recording, one's own file) or is
played from the archive (a programme of catch-up) plays at one of
core/play_speed.SPEEDS, chosen in the options menu's "Speed" (the speed in
force checked) or with the window's keys; the player keeps the pitch. Never for a
live channel: the entry is not there, and the keys do nothing. While the
speed is not normal a calm pill in the picture's top-left corner says it
("1.5×"), in the TIMESHIFT pill's look and beside it, gone at normal
speed; it rides into the pop-out with the picture. Every stream starts at
normal speed (``_speed_fresh``, from play(): written to the player only when the
last one was not at normal speed, so an ordinary play tells the player nothing
more) - but the same title opened again (a reconnect, a programme from the
archive sought) plays on at its speed. The window says why it cannot be changed now (``speed_lock``:
Watch together's room keeps everyone in step) - the menu's entry is then
there, greyed, saying why.

Mixed into EmbeddedPlayer; it reads the player's attributes.
"""
from __future__ import annotations

from PyQt6.QtCore import QLocale, Qt
from PyQt6.QtWidgets import QLabel

from ..core import play_speed
from ..core.log import log
from ..i18n import tr
from .menus import submenu


class SpeedMixin:
    def _speed_init(self) -> None:
        self._speed = play_speed.NORMAL
        # The title the speed was chosen for (play()'s buffer_key): opened
        # again - a reconnect, a programme's archive sought - it keeps it.
        self._speed_key: str | None = None
        # The window's: why the speed cannot change now, in the person's
        # words ("" for none) - None: nothing ever stops it.
        self.speed_lock = None
        # A sibling of the video like the TIMESHIFT pill (never a child of
        # the GL surface), anchored to the surface that has the picture.
        b = self.speed_badge = QLabel("", self)
        b.setObjectName("SpeedBadge")
        b.setTextFormat(Qt.TextFormat.PlainText)
        b.hide()

    def speed(self) -> float:
        """The speed what plays plays at now."""
        return self._speed

    def speed_locked(self) -> str:
        """Why the speed cannot be changed now ("" for none)."""
        fn = self.speed_lock
        if not callable(fn):
            return ""
        try:
            return str(fn() or "")
        except Exception as e:
            log.debug("speed: the window's lock not read: %s", e)
            return ""

    def speed_offered(self) -> bool:
        """Whether a speed may be chosen for what plays now: a title with a
        length, or a programme from the archive - never a live channel."""
        m = self.video.mpv
        if m is None or self.current_url is None or getattr(self, "_local_buffer_enabled", False):
            return False
        try:
            duration = m.duration
        except Exception:
            duration = None
        return play_speed.offered(self._seek_mode, duration)

    def set_speed(self, value) -> bool:
        """What plays, at *value* (snapped to one of SPEEDS) from now on;
        True when it does. Normal speed is always to be had; any other only
        where a speed is offered and nothing locks it."""
        v = play_speed.snap(value)
        if v != play_speed.NORMAL and (self.speed_locked() or not self.speed_offered()):
            return False
        m = self.video.mpv
        if m is None:
            return False
        if v != self._speed:
            try:
                self._by_hand("speed")
                m["speed"] = v
            except Exception as e:
                log.debug("speed %s not set: %s", v, e)
                return False
            self._speed = v
            log.info("playback speed %s", v)
        self._sync_speed_badge()
        return True

    def speed_step(self, direction: int) -> float | None:
        """One step slower (< 0) or faster (> 0), normal for 0: the speed it
        plays at then, None when nothing changed (not offered, locked)."""
        target = play_speed.NORMAL if direction == 0 else play_speed.step(self._speed, direction)
        return target if self.set_speed(target) else None

    def speed_label(self, speed=None) -> str:
        """*speed* (the one in force) as the person reads it: "1.5×"."""
        return play_speed.label(self._speed if speed is None else speed,
                                QLocale().decimalPoint() or ".")

    def _speed_fresh(self, m, key: str | None = None) -> None:
        """A new stream starts at normal speed: written to *m* only when the
        last one did not play at it. The same title (*key*, play()'s
        buffer_key) opened again - the app's reconnect, a programme from the
        archive sought, which loads it anew - plays on at its speed; a live
        mode set on it later puts it back (player_overlays.set_seek_mode)."""
        same = key is not None and key == self._speed_key
        self._speed_key = key
        if same or self._speed == play_speed.NORMAL:
            return
        self._speed = play_speed.NORMAL
        try:
            m["speed"] = play_speed.NORMAL
        except Exception as e:
            log.debug("speed not put back: %s", e)
        self.speed_badge.hide()

    def _speed_from_menu(self, value: float) -> None:
        self.set_speed(value)

    def fill_speed_menu(self, menu) -> None:
        """The options menu's "Speed" with the speed in force checked - only
        where a speed is offered; greyed with the window's reason while it
        is locked."""
        if not self.speed_offered():
            return
        sub = submenu(menu, tr("opt_speed"))
        why = self.speed_locked()
        if why:
            act = sub.menuAction()
            act.setEnabled(False)
            act.setToolTip(why)
            act.setStatusTip(why)
            menu.setToolTipsVisible(True)
            return
        for v in play_speed.SPEEDS:
            text = tr("opt_speed_normal") if v == play_speed.NORMAL else self.speed_label(v)
            a = sub.addAction(text)
            a.setCheckable(True)
            a.setChecked(v == self._speed)
            a.triggered.connect(lambda _c=False, s=v: self._speed_from_menu(s))

    # -- the pill ----------------------------------------------------------------

    def _sync_speed_badge(self) -> None:
        b = self.speed_badge
        if self._speed == play_speed.NORMAL or self.current_url is None:
            b.hide()
            return
        b.setText(self.speed_label())
        b.setAccessibleName(tr("opt_speed") + " " + self.speed_label())
        # The TIMESHIFT pill's look (player_overlays.set_live_badge).
        b.setStyleSheet(
            "background: rgba(0,0,0,150); color: #FFFFFF;"
            "border-radius: 9px; padding: 3px 9px;"
            "font-size: 11px; font-weight: 700;")
        b.adjustSize()
        self._place_speed_badge()
        b.show()
        b.raise_()

    def _place_speed_badge(self) -> None:
        """In the picture's top-left corner - beside the TIMESHIFT pill and
        the origin's when they show over the same picture."""
        b = self.speed_badge
        g = self._ov_surface.geometry()
        x, y = g.left() + 12, g.top() + 12
        # After the origin's pill when that one is up (media/origin_pill.py).
        beside = self._origin_beside(b)
        if beside is not None:
            x, y = beside
        live = self.live_badge
        if live.isVisible() and live.parent() is b.parent():
            x = max(x, live.geometry().right() + 8)
        b.move(x, y)
