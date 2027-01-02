"""The player's seek bar: a click lands where it points, a drag scrubs,
the seek goes on release, and hovering names the time - and on a timeline
the programme - under the pointer. Used by the player's bars, the cast
strip and multiview. The player's volume is one too (`VolumeSlider`)."""
from __future__ import annotations

import sys

from PyQt6.QtCore import QEvent, QPoint, QRect, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFontMetrics, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import QLabel, QSlider, QStyle, QStyleOptionSlider, QWidget

#: The picture drawn on its own thread is a native window over the window's
#: widgets (media/video_thread.py): a label among those widgets is drawn
#: under it - the time under the pointer went behind the picture, over the
#: scrubber that floats on it.
#:
#: On macOS the tip is a small window of its own, always on top. Elsewhere a
#: window of its own was a popup the desktop placed and drew as it saw fit:
#: on GNOME it never showed and in weston it lost its background. There the
#: tip is a label beside the picture (`set_tip_host`), so the surface draws it
#: into the picture with the scrubber it belongs to (video_thread._Overlays),
#: and Qt draws whatever of it lies off the picture.
TIP_WINDOW = sys.platform == "darwin"


#: The width a picture on the timeline is shown at in the tip (px).
TIP_PICTURE_W = 192


def _format_time(seconds: float | None) -> str:
    seconds = max(0, int(seconds or 0))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


class _SeekSlider(QSlider):
    """Horizontal seek bar: click jumps to position, drag scrubs, seek on
    release, and hovering says what is under the cursor.

    Used by the player's own bar and by the cast strip - a slider you have to
    drag, when every other bar of its kind takes a click, reads as broken.
    """

    seek_requested = pyqtSignal(int)
    #: The tip over the bar rather than under it.
    TIP_ABOVE = False

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)
        # Hover without a button held: a widget only gets move events without
        # one when it tracks the mouse itself, and the time under the cursor
        # is exactly what you want BEFORE deciding where to click.
        self.setMouseTracking(True)
        self.dragging = False
        self._markers: list[float] = []   # programme boundaries as 0..1 fractions
        # Nerd's A-B loop: (a, b) as 0..1 fractions, b None while only A is
        # set (media/ab_loop.py); None draws nothing.
        self._span: tuple[float, float | None] | None = None
        self._segments: list = []         # (start_frac, end_frac, title, time)
        # Optional callable frac(0..1) -> label, so hovering the bar can show
        # the wall-clock time at that point (used by the timeshift timeline).
        self._time_for_frac = None
        # Optional callable -> the widget the tip lives in (TIP_WINDOW False):
        # the one the picture's overlays sit in. None: the top-level window.
        self._tip_host = None
        # Optional callable frac(0..1) -> QImage | None: the picture at that
        # point, drawn in the tip above the time (media/thumbs.py).
        self._picture_for_frac = None
        self._hover_x: float | None = None

    def set_tip_host(self, fn) -> None:
        """Install a callable that names the widget the hover tip is a child
        of: for a bar floating on the picture, the widget the picture and its
        overlays are children of - it can change (the pop-out), so it is
        asked on each hover. None (the default) keeps the tip in the
        top-level window, as a bar off the picture wants it."""
        self._tip_host = fn

    def _tip_parent(self) -> QWidget:
        win = self.window()
        if TIP_WINDOW or self._tip_host is None:
            return win
        try:
            host = self._tip_host()
            if isinstance(host, QWidget) and (host is win or win.isAncestorOf(host)):
                return host
        except RuntimeError:
            pass        # the host went with a window that closed: the window then
        return win

    def set_markers(self, fractions) -> None:
        """Programme-boundary ticks along the groove, as fractions 0..1 (left
        to right). Empty (the default) draws nothing, so the plain VOD seek bar
        is unaffected."""
        fr = sorted(f for f in fractions if 0.0 < f < 1.0)
        if fr != self._markers:
            self._markers = fr
            self.update()

    def set_span(self, span) -> None:
        """A stretch of the groove shaded - an A-B loop, as fractions 0..1
        (a, b), b None for A alone; None (the default) draws nothing."""
        if span is not None:
            a, b = span
            a = min(1.0, max(0.0, float(a)))
            span = (a, None if b is None else min(1.0, max(a, float(b))))
        if span != self._span:
            self._span = span
            self.update()

    def set_segments(self, segments) -> None:
        """Programme segments for boundary ticks and hover tooltips, each a
        (start_frac, end_frac, title, time_label) tuple along the groove."""
        self._segments = list(segments)
        self.set_markers(s[0] for s in self._segments)

    def set_time_provider(self, fn) -> None:
        """Install a callable frac(0..1) -> str|None that names the time at a
        hover point, so hovering the bar tells you roughly where a click lands.
        Passing None disables it (the plain VOD bar shows no time)."""
        self._time_for_frac = fn

    def set_picture_provider(self, fn) -> None:
        """Install a callable frac(0..1) -> QImage | None naming the picture
        under the pointer, shown in the tip above its time; None (the
        default) shows none."""
        self._picture_for_frac = fn

    def refresh_hover(self) -> None:
        """The tip drawn again where the pointer is - a picture for it came
        in. Nothing while no tip shows."""
        lbl = getattr(self, "_hover_tip", None)
        try:
            shown = lbl is not None and lbl.isVisible()
        except RuntimeError:
            shown = False
        if shown and self._hover_x is not None and self.underMouse():
            self._show_tip_at(self._hover_x)

    def _segment_at(self, frac: float):
        for seg in self._segments:
            if seg[0] <= frac <= seg[1]:
                return seg
        return None

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self._span is not None:
            self._paint_span()
        if not self._markers:
            return
        w, h = self.width(), self.height()
        painter = QPainter(self)
        pen = QPen(QColor(255, 255, 255, 130))
        pen.setWidth(1)
        painter.setPen(pen)
        y0, y1 = int(h * 0.28), int(h * 0.72)
        for f in self._markers:
            x = int(f * (w - 1))
            painter.drawLine(x, y0, x, y1)
        painter.end()

    def _paint_span(self) -> None:
        a, b = self._span or (0.0, None)
        w, h = self.width(), self.height()
        x0 = int(a * (w - 1))
        painter = QPainter(self)
        y0, y1 = int(h * 0.2), int(h * 0.8)
        if b is not None:
            x1 = int(b * (w - 1))
            painter.fillRect(x0, y0, max(1, x1 - x0), y1 - y0, QColor(255, 255, 255, 50))
        pen = QPen(QColor(255, 255, 255, 200))
        pen.setWidth(2)
        painter.setPen(pen)
        painter.drawLine(x0, y0, x0, y1)
        if b is not None:
            painter.drawLine(int(b * (w - 1)), y0, int(b * (w - 1)), y1)
        painter.end()

    def _value_for(self, event) -> int:
        return self._value_at(event.position().x())

    def _value_at(self, x: float) -> int:
        # Through the style, not a plain fraction of the width. Qt insets
        # the groove by half a handle at each end, because the handle is
        # DRAWN centred on its position - so x/width put a click up to half
        # a handle away from where the handle then landed, which on a strip
        # a couple of hundred pixels wide is several per cent. Dragging hid
        # it: the eye corrects as the handle follows the pointer. Clicking
        # had nothing to correct against, so it simply went to the wrong
        # place, and 0:30 twice in a row was the same wrong place.
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        style = self.style()
        groove = style.subControlRect(
            QStyle.ComplexControl.CC_Slider, opt,
            QStyle.SubControl.SC_SliderGroove, self)
        handle = style.subControlRect(
            QStyle.ComplexControl.CC_Slider, opt,
            QStyle.SubControl.SC_SliderHandle, self)
        span = groove.width() - handle.width()
        pos = int(x) - handle.width() // 2 - groove.x()
        return style.sliderValueFromPosition(
            self.minimum(), self.maximum(), pos, max(1, span),
            opt.upsideDown)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.dragging = True
            self.setValue(self._value_for(event))
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self.dragging:
            self.setValue(self._value_for(event))
            self._show_segment_tooltip(event)
            event.accept()
            return
        self._show_segment_tooltip(event)
        super().mouseMoveEvent(event)

    def _hover_tip_label(self) -> QLabel:
        """A private tooltip label - QToolTip adds an OS-specific offset
        (large on macOS) that either buried the tip far below the bar or
        parked it on the pointer; an own label gives exact placement. Its
        parent is the top-level window, or the tip's host (`set_tip_host`).
        Recreated if the slider was reparented (pop-out)."""
        win = self._tip_parent()
        lbl = getattr(self, "_hover_tip", None)
        try:
            stale = lbl is None or lbl.parent() is not win
        except RuntimeError:
            # The old tip's C++ object went away with a destroyed window
            # (pop-out reparent); treat it as gone and make a fresh one.
            lbl, stale = None, True
        if stale:
            if lbl is not None:
                lbl.deleteLater()
            if TIP_WINDOW:
                lbl = QLabel(win, Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint
                             | Qt.WindowType.WindowTransparentForInput)
                lbl.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
                lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                lbl.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            else:
                lbl = QLabel(win)
                # Never between the pointer and the bar it names.
                lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            lbl.setObjectName("SeekHoverTip")
            lbl.setTextFormat(Qt.TextFormat.PlainText)     # a guide's programme title
            lbl.setStyleSheet(
                "#SeekHoverTip { background: rgba(24,24,30,235);"
                " color: #ECECF1; border: 1px solid rgba(255,255,255,0.14);"
                " border-radius: 6px; padding: 3px 8px; font-size: 11px; }")
            lbl.hide()
            self._hover_tip = lbl
        return lbl

    def _hide_hover_tip(self) -> None:
        lbl = getattr(self, "_hover_tip", None)
        if lbl is not None:
            try:
                lbl.hide()
            except RuntimeError:
                # The tip is parented to the top-level window; when the slider
                # is reparented (pop-out) the old window is destroyed and takes
                # the C++ QLabel with it, leaving a dangling Python wrapper.
                # Drop the stale reference - a fresh tip is made on next hover.
                self._hover_tip = None

    def leaveEvent(self, event) -> None:
        self._hide_hover_tip()
        super().leaveEvent(event)

    def hideEvent(self, event) -> None:
        # Hidden in the middle of a drag (the next title begins), the bar is
        # never told of the button's release: held for good, it stood still.
        self.dragging = False
        self._hide_hover_tip()
        super().hideEvent(event)

    def _show_segment_tooltip(self, event) -> None:
        """On the timeline, show the wall-clock time under the cursor (so you
        can see roughly where a click lands) and, when programme data is known,
        name what was on at that point. Placed just BELOW the bar, centred on
        the cursor - close enough to read as attached, out of the click path.
        With a picture of that point it sits ABOVE the bar, the picture over
        the time."""
        self._hover_x = event.position().x()
        self._show_tip_at(self._hover_x)

    def _show_tip_at(self, x_at: float, value: int | None = None) -> None:
        # The same scale the click uses, or the tip names one time and the
        # click lands on another.
        span = self.maximum() - self.minimum()
        at_x = self._value_at(x_at) if value is None else value
        frac = ((at_x - self.minimum()) / span
                if span else 0.0)
        parts: list[str] = []
        if self._time_for_frac is not None:
            t = self._time_for_frac(frac)
            if t:
                parts.append(t)
        seg = self._segment_at(frac)
        if seg and seg[2]:
            parts.append(seg[2])
        if not parts:
            self._hide_hover_tip()
            return
        lbl = self._hover_tip_label()
        picture = None
        if self._picture_for_frac is not None:
            try:
                picture = self._picture_for_frac(frac)
            except Exception:
                picture = None
        text = " · ".join(parts)
        if picture is not None and not picture.isNull():
            lbl.setPixmap(self._tip_picture(picture, text, lbl))
        else:
            lbl.setText(text)
        lbl.adjustSize()
        win = lbl.parentWidget() or self.window()
        under = QPoint(int(x_at), self.height())
        base = (self.mapTo(win, under) if win.isAncestorOf(self)
                else win.mapFromGlobal(self.mapToGlobal(under)))
        x = max(4, min(base.x() - lbl.width() // 2,
                       win.width() - lbl.width() - 4))
        y = min(base.y() + 6, win.height() - lbl.height() - 4)
        if self.TIP_ABOVE or (picture is not None and not picture.isNull()):
            above = base.y() - self.height() - lbl.height() - 6
            if above >= 4:
                y = above
        at = QPoint(x, y)
        lbl.move(win.mapToGlobal(at) if lbl.isWindow() else at)
        lbl.show()
        lbl.raise_()

    @staticmethod
    def _tip_picture(picture, text: str, lbl: QLabel) -> QPixmap:
        """The picture under the pointer, *text* (its time) under it - drawn
        as one pixmap, the label's own words' font and colour."""
        pm = QPixmap.fromImage(picture)
        if pm.width() > TIP_PICTURE_W:
            pm = pm.scaledToWidth(TIP_PICTURE_W, Qt.TransformationMode.SmoothTransformation)
        if pm.height() > TIP_PICTURE_W:
            pm = pm.scaledToHeight(TIP_PICTURE_W, Qt.TransformationMode.SmoothTransformation)
        fm = QFontMetrics(lbl.font())
        line = fm.height() + 4 if text else 0
        width = max(pm.width(), fm.horizontalAdvance(text) if text else 0)
        out = QPixmap(width, pm.height() + line)
        out.fill(Qt.GlobalColor.transparent)
        painter = QPainter(out)
        painter.drawPixmap((width - pm.width()) // 2, 0, pm)
        if text:
            painter.setFont(lbl.font())
            painter.setPen(QColor("#ECECF1"))
            painter.drawText(QRect(0, pm.height() + 2, width, fm.height()),
                             int(Qt.AlignmentFlag.AlignCenter), text)
        painter.end()
        return out

    def mouseReleaseEvent(self, event) -> None:
        if self.dragging and event.button() == Qt.MouseButton.LeftButton:
            self.dragging = False
            self.seek_requested.emit(self.value())
            event.accept()
            return
        super().mouseReleaseEvent(event)


class VolumeSlider(_SeekSlider):
    """The player's volume (#81): a click lands where it points, a drag is
    heard as it goes, the mouse wheel moves one step a notch, and the level
    is said beside it meanwhile ("Volume 47%") - on a bar forty pixels wide
    every pixel was two or three steps, and nothing said where it stood."""

    #: One notch of a mouse wheel, as Qt counts it.
    NOTCH = 120
    #: How long the level stays said after the wheel's last notch.
    SAID_MS = 1200

    def __init__(self, words, parent: QWidget | None = None, above: bool = False) -> None:
        super().__init__(parent)
        self.TIP_ABOVE = above
        self.setRange(0, 100)
        self.setSingleStep(1)
        self.set_time_provider(lambda f: words(round(f * 100)))
        self._turned = 0
        self._said = QTimer(self)
        self._said.setSingleShot(True)
        self._said.setInterval(self.SAID_MS)
        self._said.timeout.connect(self._hide_hover_tip)

    def _handle_x(self) -> float:
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        return self.style().subControlRect(
            QStyle.ComplexControl.CC_Slider, opt, QStyle.SubControl.SC_SliderHandle,
            self).center().x()

    def event(self, ev) -> bool:
        if ev.type() == QEvent.Type.ToolTip:
            return True                 # the level's own words are up already
        return super().event(ev)

    def mouseMoveEvent(self, event) -> None:
        self._said.stop()
        super().mouseMoveEvent(event)

    def wheelEvent(self, event) -> None:
        turn = event.angleDelta()
        self._turned += turn.y() or turn.x()
        steps = int(self._turned / self.NOTCH)      # toward zero
        self._turned -= steps * self.NOTCH
        if steps:
            self.setValue(self.value() + steps)
            self._say_level()
        event.accept()

    def _say_level(self) -> None:
        self._show_tip_at(self._handle_x(), self.value())
        self._said.start()
