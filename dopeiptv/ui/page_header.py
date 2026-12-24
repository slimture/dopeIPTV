"""A place's header, shared by TV, Movies, Series and the lists: its title and
count, the sort control, the filter field and the segmented switches
(``PageHeader``).
"""

from __future__ import annotations

from typing import Sequence

from PyQt6 import sip
from PyQt6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QActionGroup, QColor, QIcon, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QButtonGroup, QHBoxLayout, QLabel, QLineEdit, QMenu, QPushButton, QSizePolicy, QToolButton, QWidget,
)

from ..i18n import tr
from .theme import P, corner_radius
from .widgets import plain_text


def sort_icon(ink: str, size: int = 14, dpr: float = 1.0) -> QIcon:
    """The sort control's mark, drawn the same on every system: three
    lines, each shorter than the one above."""
    pm = QPixmap(round(size * dpr), round(size * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(ink), max(1.4, size * 0.12))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    s = float(size)
    for y, w in ((0.28, 0.72), (0.5, 0.5), (0.72, 0.28)):
        p.drawLine(QPointF(s * 0.14, s * y), QPointF(s * (0.14 + w), s * y))
    p.end()
    return QIcon(pm)


def size_icon(ink: str, size: int = 14, dpr: float = 1.0) -> QIcon:
    """The size control's mark: a small square and a large one side by
    side on one baseline, drawn the same on every system (overlapping,
    they read as "copy")."""
    pm = QPixmap(round(size * dpr), round(size * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(ink), max(1.3, size * 0.11))
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    s = float(size)
    p.drawRoundedRect(QRectF(s * 0.06, s * 0.56, s * 0.30, s * 0.30), s * 0.05, s * 0.05)
    p.drawRoundedRect(QRectF(s * 0.44, s * 0.22, s * 0.50, s * 0.64), s * 0.08, s * 0.08)
    p.end()
    return QIcon(pm)


#: The header's size steps, their words (core/view_size.SIZES).
def size_options() -> list[tuple[str, str]]:
    return [("small", tr("size_small")), ("medium", tr("option_medium")),
            ("large", tr("option_large")), ("xlarge", tr("size_xlarge"))]


class Segmented(QWidget):
    """A segmented switch: two or three choices side by side on one filled
    track, the chosen one raised (grid / list, compact / airy). Arrows move
    between them."""

    #: Left and Right are its own, never a seek of what plays
    #: (media/embedded.sideways_view).
    takes_sideways = True

    changed = pyqtSignal(str)

    def __init__(self, options: Sequence[tuple[str, str]] = (), current: str = "",
                 name: str = "", parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("MediaSegmented")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._lay = QHBoxLayout(self)
        self._lay.setContentsMargins(3, 3, 3, 3)
        self._lay.setSpacing(2)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._group.idClicked.connect(self._picked)
        self._keys: list[str] = []
        self.buttons: list[QPushButton] = []
        if name:
            self.setAccessibleName(name)
        self.set_options(options, current)
        self.restyle()

    def set_options(self, options: Sequence[tuple[str, str]], current: str = "") -> None:
        for b in self.buttons:
            self._group.removeButton(b)
            self._lay.removeWidget(b)
            b.hide()
            b.deleteLater()
        self.buttons = []
        self._keys = []
        for i, (key, label) in enumerate(options):
            b = QPushButton(label)
            b.setObjectName("MediaSegment")
            b.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            # Tab reaches it, a click does not take the focus: its ring
            # (restyle) is the keyboard's alone.
            b.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            b.setAccessibleName(label)
            self._group.addButton(b, i)
            self._lay.addWidget(b)
            self.buttons.append(b)
            self._keys.append(key)
        # Tab reaches them where the switch is: a button made now joins the
        # window's focus chain at its end, after the cards under the header.
        # Chained after the control before the switch (setTabOrder takes no
        # widget without a focus of its own, as the switch itself is).
        prev = self.previousInFocusChain()
        for _ in range(500):
            if prev is None or prev is self or (
                    prev.focusPolicy() & Qt.FocusPolicy.TabFocus and not self.isAncestorOf(prev)):
                break
            prev = prev.previousInFocusChain()
        if prev is not None and prev is not self and self.buttons:
            for b in self.buttons:
                QWidget.setTabOrder(prev, b)
                prev = b
        self.set_current(current or (self._keys[0] if self._keys else ""))
        self.setVisible(bool(self._keys))

    def restyle(self) -> None:
        r = round(corner_radius(10))
        ri = max(0, r - 3)
        self.setStyleSheet(
            f"QWidget#MediaSegmented {{ background:{P['input']}; border-radius:{r}px; }}"
            f"QPushButton#MediaSegment {{ background:transparent; color:{P['muted']};"
            f" border:none; border-radius:{ri}px; padding:5px 12px; font-size:12px;"
            " font-weight:600; }"
            f"QPushButton#MediaSegment:hover {{ color:{P['text']}; }}"
            f"QPushButton#MediaSegment:checked {{ background:{P['btn_hover']};"
            f" color:{P['text']}; }}"
            f"QPushButton#MediaSegment:focus {{ outline:none; color:{P['text']};"
            f" border:2px solid {P['accent_hi']}; padding:3px 10px; }}")

    def current(self) -> str:
        i = self._group.checkedId()
        return self._keys[i] if 0 <= i < len(self._keys) else ""

    def keys(self) -> list[str]:
        return list(self._keys)

    def set_current(self, key: str) -> None:
        if key in self._keys:
            self.buttons[self._keys.index(key)].setChecked(True)

    def _picked(self, i: int) -> None:
        if 0 <= i < len(self._keys):
            self.changed.emit(self._keys[i])

    def keyPressEvent(self, e) -> None:
        if e.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right) and self._keys:
            step = -1 if e.key() == Qt.Key.Key_Left else 1
            if self.isRightToLeft():
                step = -step
            i = max(0, min(len(self._keys) - 1, self._group.checkedId() + step))
            if self._keys[i] != self.current():
                self.buttons[i].setChecked(True)
                self.buttons[i].setFocus()
                self.changed.emit(self._keys[i])
            return
        super().keyPressEvent(e)


#: A place's filter in its header: its least and its most.
FILTER_MIN, FILTER_MAX = 96, 240


def header_filter(header: "PageHeader") -> QLineEdit:
    """The filter in a place's header, one for TV, Movies and Series alike
    (Series' was wider than the others, a size hint of its own): its
    placeholder, a clear button, as wide as there is room for between
    FILTER_MIN and FILTER_MAX - giving way first on a narrow pane, as the
    header's title and count do too, so nothing in the header makes the
    place wider than the pane (a grid ran off its edge). Put in *header*."""
    f = QLineEdit()
    f.setObjectName("Search")
    f.setClearButtonEnabled(True)
    f.setPlaceholderText(tr("list_filter_placeholder"))
    f.setAccessibleName(tr("list_filter_placeholder"))
    f.setMinimumWidth(FILTER_MIN)
    f.setMaximumWidth(FILTER_MAX)
    f.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    for label in (header.title, header.count):
        label.setMinimumWidth(0)
        label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    header.add_widget(f)
    return f


def mirror_filter(field: QLineEdit, text: str) -> None:
    """The list's filter as typed elsewhere, put in a header's filter
    (TV's, Movies', Series'). Never with the field's signals blocked: Qt's
    clear button follows only its own textChanged, and a field emptied with
    them blocked kept its ✕ - Series' header had one beside Movies' without.
    Said back it does nothing: the list's field holds that text already,
    and a field set to the text it has says nothing."""
    if field.text() != text:
        field.setText(text)


class PageHeader(QWidget):
    """A place's header, one line at one height: what the place shows (the
    category, the folder: ``set_title``) small and calm at its start, cut
    with "…" to its room, a way back before it where there is one
    (`add_lead`), and at the end the page's own controls (a filter), the
    sort (its mark alone - the order picked checked in its menu, named in
    its tooltip) and a segmented switch. Empty choices hide their control.
    How many (``set_count``) the status line says: kept (``count``) as a
    screen reader's description, written only with ``show_count`` -
    "Drama · 30 series", the name cut first, never over the count. Each
    label is put in place by hand (`_fit_line`): one line, nothing over
    anything."""

    sort_changed = pyqtSignal(str)
    view_changed = pyqtSignal(str)
    #: The size picked (``set_sizes``: Small ... Extra large).
    size_changed = pyqtSignal(str)
    #: The switch at the foot of the sort's menu (``set_sort_toggle``).
    sort_toggled = pyqtSignal(bool)
    sort_command = pyqtSignal()
    sort_extra_command = pyqtSignal()

    #: The line's words in pixels: what is shown, its count.
    TITLE_PX = 13
    #: Every control at the header's end is this tall (the sort, the
    #: switch, a filter) - and so is the header: one line, whatever the
    #: system's font makes of each.
    CONTROL_H = 32
    #: Whether what the place shows and how many are written on the line.
    show_title = True
    show_count = False
    #: The least of a long name shown before the count is cut too.
    TITLE_MIN = 56
    #: Between the name, the dot and the count.
    GAP = 6

    def __init__(self, title: str = "", parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("MediaPageHeader")
        self.setAccessibleName(title)
        self._title_full = title
        self._count_full = ""
        self._compact = False
        self._filter_max: dict[int, int] = {}
        self._badge: QWidget | None = None
        self._badge_on = False
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        self._lead = QHBoxLayout()
        self._lead.setSpacing(8)
        lay.addLayout(self._lead)
        # The line: its labels as wide as `_fit_line` makes them, the rest of
        # its room left empty - it never holds the header wider than the pane.
        # No layout of its own: `_fit_line` puts each label where it goes, so
        # they can never be laid over one another (a box layout given less
        # room than its fixed widths placed them so, on a Mac).
        self._line = QWidget()
        self._line.setObjectName("MediaPageLine")
        self._line.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._line.setMinimumWidth(1)
        self.title = QLabel(title)
        self.title.setObjectName("MediaPageTitle")
        self.title.setAccessibleName(title)
        self._dot = QLabel("·")
        self._dot.setObjectName("MediaPageDot")
        self._dot.setAccessibleName("")
        self.count = QLabel("")
        self.count.setObjectName("MediaPageCount")
        self.count.hide()
        for lab in (self.title, self._dot, self.count):
            lab.setParent(self._line)
            lab.setTextFormat(Qt.TextFormat.PlainText)
        self._line.installEventFilter(self)
        lay.addWidget(self._line, 1)
        self._extra = QHBoxLayout()
        self._extra.setSpacing(8)
        lay.addLayout(self._extra)
        self.sort_btn = QToolButton()
        self.sort_btn.setObjectName("MediaSort")
        self.sort_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.sort_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.sort_btn.setIconSize(QSize(14, 14))
        self.sort_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sort_btn.setAccessibleName(tr("label_sort"))      # the order's words once set
        self._sort_menu = QMenu(self.sort_btn)
        self.sort_btn.setMenu(self._sort_menu)
        self._sort_group = QActionGroup(self)
        self._sort_group.setExclusive(True)
        self._sort_opts: list[tuple[str, str]] = []
        self._sort_key = ""
        self._toggle: tuple[str, bool] = ("", False)
        self._toggle_acts: list[QAction] = []
        self._command_acts: list[QAction] = []
        self.sort_btn.hide()
        self.sort_btn.setFixedSize(self.CONTROL_H, self.CONTROL_H)
        lay.addWidget(self.sort_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        # The size beside the sort, the same kind of button (TV, Movies and
        # Series alike): its steps checked in its menu, named in its tooltip.
        self.size_btn = QToolButton()
        self.size_btn.setObjectName("MediaSort")
        self.size_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.size_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.size_btn.setIconSize(QSize(14, 14))
        self.size_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.size_btn.setAccessibleName(tr("label_size"))
        self._size_menu = QMenu(self.size_btn)
        self.size_btn.setMenu(self._size_menu)
        self._size_group = QActionGroup(self)
        self._size_group.setExclusive(True)
        self._size_opts: list[tuple[str, str]] = []
        self._size_key = ""
        self.size_btn.hide()
        self.size_btn.setFixedSize(self.CONTROL_H, self.CONTROL_H)
        lay.addWidget(self.size_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self.switch = Segmented(name=tr("card_view_switch_a11y"))
        self.switch.setFixedHeight(self.CONTROL_H)
        self.switch.changed.connect(self.view_changed)
        lay.addWidget(self.switch, 0, Qt.AlignmentFlag.AlignVCenter)
        # The window's own buttons last (hide the categories, give the
        # player the room): ``add_tail``.
        self._tail = QHBoxLayout()
        self._tail.setSpacing(8)
        lay.addLayout(self._tail)
        self._tails: list[QWidget] = []
        #: What steps aside on a narrow pane, first to last (``_fit_controls``).
        self._stepped: set[int] = set()
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(self.CONTROL_H)
        self.restyle()
        self._fit_line()

    def restyle(self) -> None:
        px = self.TITLE_PX
        self.title.setStyleSheet(f"color:{P['text2']}; font-size:{px}px; font-weight:600;"
                                 " background:transparent;")
        for lab in (self._dot, self.count):
            lab.setStyleSheet(f"color:{P['muted']}; font-size:{px}px; background:transparent;")
        self.sort_btn.setStyleSheet(self._tool_css("MediaSort"))
        self.sort_btn.setIcon(sort_icon(P["text2"], 14, self.devicePixelRatioF() or 1.0))
        self.size_btn.setStyleSheet(self._tool_css("MediaSort"))
        self.size_btn.setIcon(size_icon(P["text2"], 14, self.devicePixelRatioF() or 1.0))
        for t in self._tails:
            if isinstance(t, QToolButton):
                t.setStyleSheet(self._tool_css(t.objectName()))
        self.switch.restyle()
        self._fit_line()

    @staticmethod
    def _tool_css(name: str) -> str:
        """The look of the header's square buttons - the sort's, the size's
        and the window's own at its end - for the button named *name*."""
        r = round(corner_radius(10))
        sel = f"QToolButton#{name}" if name else "QToolButton"
        return (
            f"{sel} {{ background:{P['input']}; color:{P['text2']};"
            f" border:none; border-radius:{r}px; padding:0; font-size:12px;"
            " font-weight:600; }"
            f"{sel}:hover {{ color:{P['text']}; background:{P['btn']}; }}"
            # A tool button takes the focus from Tab alone: the keyboard's ring.
            f"{sel}:focus {{ border:2px solid {P['accent_hi']}; }}"
            f"{sel}::menu-indicator {{ image:none; width:0; }}")

    def add_lead(self, w: QWidget) -> None:
        """Something before the line (the way back), as tall as the line."""
        self._lead.addWidget(w, 0, Qt.AlignmentFlag.AlignVCenter)

    def set_badge(self, w: QWidget | None) -> None:
        """A small mark on the line right after the name - whose library
        this is -, put in place by `_fit_line` as the labels are, in the dot's
        stead; shown only while ``show_badge`` says so and there is room."""
        self._badge = w
        if w is not None:
            w.setParent(self._line)
            w.hide()
        self._fit_line()

    def show_badge(self, on: bool) -> None:
        """The badge shown or not; the line fitted again either way (its
        words may have changed)."""
        self._badge_on = bool(on)
        self._fit_line()

    def badge_shown(self) -> bool:
        return self._badge is not None and self._badge_on

    def set_title(self, text: str) -> None:
        """What the place shows: the category, the folder, the list."""
        self._title_full = text
        self.title.setAccessibleName(text)
        self.setAccessibleName(text)
        self._fit_line()

    def title_text(self) -> str:
        """The name in full (the label may hold it cut)."""
        return self._title_full

    def set_count(self, text: str) -> None:
        self._count_full = text
        self.setAccessibleDescription(text)
        self._fit_line()

    def line_text(self) -> str:
        """The whole line as it would read with room: "30 series" (with
        ``show_title``: "Drama · 30 series")."""
        title = self._title_full if self.show_title else ""
        count = self._count_full if self.show_count else ""
        return " · ".join(t for t in (title, count) if t)

    # -- compact ----------------------------------------------------------------

    def set_compact(self, on: bool) -> None:
        """Just the list: kept for the page round the header (its room);
        the line is the same."""
        self._compact = bool(on)

    def is_compact(self) -> bool:
        return self._compact

    def is_inline(self) -> bool:
        """The count is always on the name's line."""
        return True

    def eventFilter(self, obj, e) -> bool:  # noqa: N802 - Qt's name
        if obj is self._line and e.type() == QEvent.Type.Resize:
            self._fit_line()
        return super().eventFilter(obj, e)

    def _fit_line(self) -> None:
        """The name and the count in the line's room: the name cut with "…"
        first, the count whole while the name keeps `TITLE_MIN`, then the
        count cut too - never cut off mid-letter where the controls begin."""
        if not (self.show_title or self.show_count):
            # Nothing written: the words kept on the labels, out of sight.
            for lab, text in ((self.title, self._title_full), (self.count, self._count_full)):
                if lab.text() != text:
                    lab.setText(text)
            for lab in (self.title, self._dot, self.count):
                lab.hide()
            if self._badge is not None:
                self._badge.hide()
            self._give_room(0)
            return
        title = self._title_full if self.show_title else ""
        count = self._count_full if self.show_count else ""
        both = bool(title and count)
        for lab in (self.title, self._dot, self.count):
            lab.ensurePolished()            # measured in the font it draws with
        fm_t, fm_c = self.title.fontMetrics(), self.count.fontMetrics()
        tw = fm_t.horizontalAdvance(title) + 2 if title else 0
        cw = fm_c.horizontalAdvance(count) + 2 if count else 0
        dot = fm_c.horizontalAdvance("·") + 2
        # A badge stands after the name in the dot's stead, at its own width.
        badge = self._badge if self._badge_on else None
        bw = badge.sizeHint().width() if badge is not None else 0
        if badge is not None:
            dw = bw + (self.GAP if title else 0) + (self.GAP if count else 0)
        else:
            dw = dot + 2 * self.GAP if both else 0
        self._give_room(tw + dw + cw)
        room = self._line.width() if self._line.isVisible() else 0
        if badge is not None and 0 < room < dw + min(tw, self.TITLE_MIN):
            # No room for it beside the least of the name: the dot again.
            badge, bw = None, 0
            dw = dot + 2 * self.GAP if both else 0
        full_t, full_c = tw, cw
        if room > 0 and tw + dw + cw > room:
            if not count:
                tw = max(1, room - dw)
            elif not title:
                cw = max(1, room - dw)
            elif room - dw - cw >= min(tw, self.TITLE_MIN):
                tw = room - dw - cw
            else:
                tw = min(tw, self.TITLE_MIN)
                cw = max(1, room - dw - tw)
        shown_t = (fm_t.elidedText(title, Qt.TextElideMode.ElideRight, max(1, tw - 2))
                   if tw < full_t else title)
        shown_c = (fm_c.elidedText(count, Qt.TextElideMode.ElideRight, max(1, cw - 2))
                   if cw < full_c else count)
        # Each label at its own place along the line, one after the other
        # (from the right in a right-to-left window), centred in its height.
        line_w, line_h = self._line.width(), max(1, self._line.height())
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        x = 0
        if self._badge is not None and badge is None:
            self._badge.hide()
        for lab, text, width, shown in ((self.title, shown_t, tw, bool(shown_t)),
                                        (badge, "", bw, badge is not None),
                                        (self._dot, "·", dot, both and badge is None),
                                        (self.count, shown_c, cw, bool(shown_c))):
            if lab is None:
                continue
            if lab is badge:
                h = min(line_h, max(1, lab.sizeHint().height()))
                left = (line_w - x - width) if rtl else x
                lab.setGeometry(left, (line_h - h) // 2, max(1, width), h)
                lab.show()
                x += width + self.GAP
                continue
            if not shown:
                # Not written: its words kept on it all the same, out of sight.
                text = {id(self.title): self._title_full,
                        id(self.count): self._count_full}.get(id(lab), text)
            if lab.text() != text:
                lab.setText(text)
            lab.setVisible(shown)
            if not shown:
                continue
            h = min(line_h, max(1, lab.sizeHint().height()))
            left = (line_w - x - width) if rtl else x
            lab.setGeometry(left, (line_h - h) // 2, max(1, width), h)
            x += width + self.GAP
        cut = (shown_t != title) or (shown_c != count)
        tip = self.line_text() if cut else ""
        for lab in (self.title, self.count):
            if lab.toolTip() != tip:
                lab.setToolTip(plain_text(tip))

    def _give_room(self, need: int) -> None:
        """A filter beside the line gives up its room first - down to its
        least - so the whole line stays where it can; it never asks the
        header for more than the pane gives it."""
        if not self._line.isVisible():
            return
        filters = [w for w in (self._extra.itemAt(i).widget() for i in range(self._extra.count()))
                   if isinstance(w, QLineEdit) and not w.isHidden()]
        if not filters:
            return
        avail = self._line.width() + sum(f.width() for f in filters)
        share = (avail - need) // len(filters)
        for f in filters:
            base = self._filter_max.setdefault(id(f), f.maximumWidth())
            width = max(f.minimumWidth(), min(base, share))
            if f.maximumWidth() != width:
                f.setMaximumWidth(width)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._fit_controls()
        self._fit_line()

    def showEvent(self, e) -> None:
        super().showEvent(e)
        QTimer.singleShot(0, lambda: None if sip.isdeleted(self) else self._refit())

    def _refit(self) -> None:
        self._fit_controls()
        self._fit_line()

    # -- a narrow pane ------------------------------------------------------------

    def _wanted(self, w: QWidget) -> bool:
        """Whether *w* would show with room enough."""
        if w is self.size_btn:
            return bool(self._size_opts)
        if w is self.switch:
            return bool(self.switch.current()) and not getattr(self.switch, "_off", False)
        return not getattr(w, "_off", False)

    def _fit_controls(self) -> None:
        """Nothing in the header holds the pane wider than it is: on a
        narrow one the size steps aside first, then the switch, then the
        window's own buttons (focus mode before the category column: they
        give the room back) - never the way back, the filter (it narrows,
        `_give_room`) or the sort. Strictly in that order, each back as the
        room is."""
        width = self.width()
        if width <= 0:
            return
        spacing = self.layout().spacing()
        need = 0
        for i in range(self._lead.count()):
            w = self._lead.itemAt(i).widget()
            if w is not None and not w.isHidden():
                need += w.sizeHint().width() + spacing
        for i in range(self._extra.count()):
            w = self._extra.itemAt(i).widget()
            if w is not None and not w.isHidden():
                least = w.minimumWidth() if isinstance(w, QLineEdit) else w.sizeHint().width()
                need += least + spacing
        if self._sort_opts:
            need += self.CONTROL_H + spacing
        # Kept longest first: the window's own buttons - they give the pane
        # room back, which a narrow pane is when they are wanted - in the
        # order added, then the switch, then the size (the first to go).
        optional = [*self._tails, self.switch, self.size_btn]
        shown: list[QWidget] = []
        for w in optional:
            if not self._wanted(w):
                continue
            cost = (w.sizeHint().width() if w is self.switch else max(self.CONTROL_H,
                                                                       w.sizeHint().width()))
            # The window's own buttons may take the line's least too - the
            # sidebar names the place, and on a pane this narrow hiding the
            # categories is what gives it room; the rest leave it its least.
            line = 0 if w in self._tails else self.TITLE_MIN
            if need + cost + spacing + line > width:
                break                   # in order: none after one that does not fit
            need += cost + spacing
            shown.append(w)
        for w in optional:
            on = w in shown
            if on != (not w.isHidden()):
                w.setVisible(on)
            if self._wanted(w) and not on:
                self._stepped.add(id(w))
            else:
                self._stepped.discard(id(w))

    def stepped_aside(self, w: QWidget) -> bool:
        """Whether *w* is hidden for want of room (it is wanted)."""
        return id(w) in self._stepped

    def add_tail(self, w: QWidget, before: bool = False) -> None:
        """One of the window's own buttons at the header's end (hide the
        categories, give the player the room), styled as the sort; the last
        to step aside on a narrow pane - the last added before the first.
        *before*: shown before those added already, still the first of them
        to step aside (a page's own, such as a folder's Edit folder)."""
        if isinstance(w, QToolButton):
            w.setFixedSize(self.CONTROL_H, self.CONTROL_H)
            w.setStyleSheet(self._tool_css(w.objectName()))
            w.setCursor(Qt.CursorShape.PointingHandCursor)
        self._tails.append(w)
        self._tail.insertWidget(0 if before else self._tail.count(), w, 0,
                                Qt.AlignmentFlag.AlignVCenter)
        self._fit_controls()

    def set_off(self, w: QWidget, off: bool) -> None:
        """*w* (the switch, a tail button) not shown whatever the room: a
        page that has no use for it now."""
        w._off = bool(off)  # type: ignore[attr-defined]
        self._fit_controls()

    # -- the size -------------------------------------------------------------------

    def set_sizes(self, options: Sequence[tuple[str, str]], current: str = "") -> None:
        """The steps as (key, words) - ``size_options()``; [] hides the
        control."""
        options = list(options)
        if options != self._size_opts:
            self._size_menu.clear()
            for a in self._size_group.actions():
                self._size_group.removeAction(a)
            self._size_opts = options
            for key, label in options:
                act = QAction(label, self._size_menu)
                act.setCheckable(True)
                act.setData(key)
                act.triggered.connect(lambda _c=False, k=key: self._size_picked(k))
                self._size_group.addAction(act)
                self._size_menu.addAction(act)
        self._set_size_key(current or (options[0][0] if options else ""))
        self._fit_controls()

    def size_key(self) -> str:
        return self._size_key

    def set_size_key(self, key: str) -> None:
        self._set_size_key(key)

    def _set_size_key(self, key: str) -> None:
        labels = dict(self._size_opts)
        if key not in labels:
            return
        self._size_key = key
        for a in self._size_group.actions():
            a.setChecked(a.data() == key)
        words = tr("card_size_a11y", size=labels[key])
        self.size_btn.setToolTip(words)
        self.size_btn.setAccessibleName(words)

    def _size_picked(self, key: str) -> None:
        if key != self._size_key:
            self._set_size_key(key)
            self.size_changed.emit(key)

    def set_sort(self, options: Sequence[tuple[str, str]], current: str = "",
                 shown: str = "") -> None:
        """The orders as (key, words); [] hides the control. *shown* is what
        the button says when it is not the picked entry's words (the order
        "As in all categories" stands for)."""
        self._sort_menu.clear()
        for a in self._sort_group.actions():
            self._sort_group.removeAction(a)
        self._sort_opts = list(options)
        for key, label in self._sort_opts:
            act = QAction(label, self._sort_menu)
            act.setCheckable(True)
            act.setData(key)
            act.triggered.connect(lambda _c=False, k=key: self._sort_picked(k))
            self._sort_group.addAction(act)
            self._sort_menu.addAction(act)
        self._command_acts = []
        self._toggle_acts = []              # cleared with the menu
        self._put_toggle()
        self.sort_btn.setVisible(bool(self._sort_opts))
        self._set_sort_key(current or (self._sort_opts[0][0] if self._sort_opts else ""), shown)

    def set_sort_command(self, text: str, extra: str = "") -> None:
        """Optional commands after the orders. Refresh without adding
        duplicate actions or rebuilding the list of orders."""
        commands = [(label, signal) for label, signal in
                    ((text, self.sort_command), (extra, self.sort_extra_command)) if label]
        if [a.text() for a in self._command_acts[1:]] == [label for label, _ in commands]:
            return
        for action in self._command_acts:
            self._sort_menu.removeAction(action)
            action.deleteLater()
        self._command_acts = []
        if commands and self._sort_opts:
            self._command_acts.append(self._sort_menu.addSeparator())
            for label, signal in commands:
                action = self._sort_menu.addAction(label)
                action.triggered.connect(signal)
                self._command_acts.append(action)

    def set_sort_toggle(self, text: str, on: bool = False) -> None:
        """A switch at the foot of the sort's menu, under a line ("Unwatched
        only"); "" takes it away. Said as ``sort_toggled``."""
        if (text, bool(on)) == self._toggle and (bool(self._toggle_acts) == bool(text)):
            return
        self._toggle = (text, bool(on))
        self._put_toggle()

    def _put_toggle(self) -> None:
        for act in self._toggle_acts:
            self._sort_menu.removeAction(act)
        self._toggle_acts = []
        text, on = self._toggle
        if not text or not self._sort_opts:
            return
        sep = self._sort_menu.addSeparator()
        act = QAction(text, self._sort_menu)
        act.setCheckable(True)
        act.setChecked(on)
        act.toggled.connect(self.sort_toggled)
        self._sort_menu.addAction(act)
        self._toggle_acts = [sep, act]

    def sort_key(self) -> str:
        return self._sort_key

    def set_sort_key(self, key: str, shown: str = "") -> None:
        self._set_sort_key(key, shown)

    def _set_sort_key(self, key: str, shown: str = "") -> None:
        labels = dict(self._sort_opts)
        if key not in labels:
            return
        self._sort_key = key
        for a in self._sort_group.actions():
            a.setChecked(a.data() == key)
        said = shown or labels[key]
        self.sort_btn.setText(said)
        words = tr("card_sort_a11y", order=said)
        self.sort_btn.setToolTip(words)
        self.sort_btn.setAccessibleName(words)

    def _sort_picked(self, key: str) -> None:
        if key != self._sort_key:
            self._set_sort_key(key)
            self.sort_changed.emit(key)

    def set_views(self, options: Sequence[tuple[str, str]], current: str = "") -> None:
        """The switch's choices as (key, words) - grid / list; [] hides it."""
        self.switch.set_options(options, current)
        self._fit_controls()

    def view_key(self) -> str:
        return self.switch.current()

    def set_view_key(self, key: str) -> None:
        self.switch.set_current(key)

    def add_widget(self, w: QWidget) -> None:
        """Something of the page's own beside the controls (a filter, a
        button): as tall as they are, on their line."""
        if isinstance(w, QLineEdit):
            w.setFixedHeight(self.CONTROL_H)
            # Its widest; `_give_room` narrows it for the line and back.
            self._filter_max[id(w)] = w.maximumWidth()
            # The app's filter field pads for a taller box; this one's room.
            name = w.objectName()
            if name:
                w.setStyleSheet(f"QLineEdit#{name} {{ padding: 4px 10px; }}")
        self._extra.addWidget(w, 0, Qt.AlignmentFlag.AlignVCenter)
