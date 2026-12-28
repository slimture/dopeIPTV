"""Virtualized channel list: model, view, and custom-painted delegate."""

from __future__ import annotations

import time
from functools import lru_cache
from typing import Callable

from PyQt6.QtCore import (
    QAbstractListModel, QEvent, QItemSelectionModel, QLocale, QMimeData, QModelIndex,
    QPointF, QRect, QRectF, QSize, Qt, QTimer, pyqtSignal,
)
from PyQt6.QtGui import (
    QColor, QDrag, QFont, QFontMetrics, QIcon, QPainter, QPainterPath, QPen, QPixmap,
    QPixmapCache,
)
from PyQt6.QtWidgets import (
    QAbstractItemView, QListView, QListWidget, QStyle, QStyledItemDelegate,
    QStyleOptionViewItem, QToolTip,
)

from ..core.log import log
from ..i18n import tr
from .a11y import keyboard_ring, list_move
from .theme import P, corner_radius, on_accent
from .widgets import plain_text
from .category_flags import category_flag, flag_icon
from .media_cards import (
    BADGE_STAR, Pictures, badge_disc, bar_room, fav_mark_width, flat, paint_bar, paint_fav_mark,
    shared_pictures, then_text,
)
from .tv_place import (
    DENSITIES as TV_DENSITIES, TvRow, guide_now, guide_now_next, heading_of, name_need, paint_tv_row,
    tv_row_height,
)

# Marks a drag of favorites rows from the middle list. The rows themselves
# stay on the window (_fav_drag_items) - the drag never leaves the app.
FAV_DRAG_MIME = "application/x-dopeiptv-favorites"


#: Settings > Appearance, "Show channel numbers": the TV list's numbers.
CHANNEL_NUMBERS_KEY = "list_channel_numbers"


def channel_numbers_shown(settings) -> bool:
    """Whether the TV list shows its channels' numbers - off unless turned on."""
    if settings is None:
        return False
    return str(settings.value(CHANNEL_NUMBERS_KEY, "false")).lower() in ("true", "1")


#: Settings > Appearance, "Show what is on in the grid": the programme under
#: a channel's name - TV's grid and Home's favourite folders.
GRID_NOW_KEY = "grid_on_now"


def grid_now_shown(settings) -> bool:
    """Whether a channel's tile says what is on - it does unless turned off."""
    if settings is None:
        return True
    return str(settings.value(GRID_NOW_KEY, "true")).lower() in ("true", "1")


def _is_fav_drag(e) -> bool:
    return e.mimeData().hasFormat(FAV_DRAG_MIME)


def _drag_badge(text: str) -> QPixmap:
    """The pill that follows the pointer while rows are dragged."""
    font = QFont()
    font.setBold(True)
    fm = QFontMetrics(font)
    text = fm.elidedText(text, Qt.TextElideMode.ElideRight, 320)
    w, h = fm.horizontalAdvance(text) + 24, fm.height() + 12
    pm = QPixmap(w, h)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(QColor(_accent()))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawRoundedRect(QRectF(0, 0, w, h), h / 2, h / 2)
    p.setFont(font)
    p.setPen(QColor(on_accent(_accent())))
    p.drawText(QRect(0, 0, w, h), Qt.AlignmentFlag.AlignCenter, text)
    p.end()
    return pm

# Read the accent live from the palette dict (which apply_theme mutates in
# place) rather than importing the module-level ACCENT by value - a plain
# `from .theme import ACCENT` would freeze it at the default and never track
# the user's chosen theme/accent (that's why the EPG progress bar and the
# playing highlights stayed blue).
def _accent() -> str:
    return P.get("accent", "#4C8DFF")


#: A row of the category column set in under its heading by this many
#: pixels (a favourites folder under its section, mw_fav_folders): its icon
#: is that much wider, the room on the side away from its words.
INDENT_ROLE = Qt.ItemDataRole.UserRole + 7
#: The ★ Favourites row of a category column that folds its folders away
#: (ui/mw_fav_folders.py): (folded, how many folders). A chevron at its end
#: folds and unfolds them; folded, the count beside its name.
FOLD_ROLE = Qt.ItemDataRole.UserRole + 8
#: How wide the chevron's place at a row's end is.
FOLD_W = 30
#: A row of the app's own at the top of a category column (All, Every
#: source, Recently added, ★ Favorites and its folders...): under the last
#: of them a hairline sets them apart from the provider's categories.
OWN_ROLE = Qt.ItemDataRole.UserRole + 9
#: The room the hairline takes under that row.
RULE_GAP = 9
#: Every row's icon is this wide - a drawn mark, a flag, a folder's (set
#: in) - or keeps its place empty, so every row's words begin on one line.
ICON_SIDE = 16


@lru_cache(maxsize=1)
def _blank_icon() -> QIcon:
    pm = QPixmap(ICON_SIDE, ICON_SIDE)
    pm.fill(Qt.GlobalColor.transparent)
    return QIcon(pm)


def icon_text_offset(view) -> int:
    """How far a row's words begin from its icon's start in *view* (its
    style's spacing, its stylesheet's): a folder's icon set in by this
    stands right under its heading's words."""
    opt = QStyleOptionViewItem()
    opt.initFrom(view)
    opt.rect = QRect(0, 0, 240, 32)
    opt.features = (QStyleOptionViewItem.ViewItemFeature.HasDisplay
                    | QStyleOptionViewItem.ViewItemFeature.HasDecoration)
    opt.decorationSize = QSize(ICON_SIDE, ICON_SIDE)
    opt.icon = _blank_icon()
    opt.text = "Favorites"
    opt.displayAlignment = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
    opt.direction = Qt.LayoutDirection.LeftToRight
    style = view.style()
    deco = style.subElementRect(QStyle.SubElement.SE_ItemViewItemDecoration, opt, view)
    text = style.subElementRect(QStyle.SubElement.SE_ItemViewItemText, opt, view)
    return max(ICON_SIDE, text.left() - deco.left())


def fold_rect(row: QRect, rtl: bool = False) -> QRect:
    """Where a ★ row's chevron is in the row *row*: its end - the right, the
    left right to left."""
    w = min(FOLD_W, row.width())
    x = row.left() if rtl else row.right() - w + 1
    return QRect(x, row.top(), w, row.height())


def paint_chevron(painter: QPainter, box: QRectF, down: bool, rtl: bool, ink: QColor) -> None:
    """A thin chevron centred in *box*: down (unfolded), else toward the
    end of a line - right, or left right to left (folded)."""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(ink)
    pen.setWidthF(1.6)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    c = box.center()
    a = 4.0
    if down:
        pts = [QPointF(c.x() - a, c.y() - a / 2), QPointF(c.x(), c.y() + a / 2),
               QPointF(c.x() + a, c.y() - a / 2)]
    else:
        k = -1.0 if rtl else 1.0
        pts = [QPointF(c.x() - k * a / 2, c.y() - a), QPointF(c.x() + k * a / 2, c.y()),
               QPointF(c.x() - k * a / 2, c.y() + a)]
    painter.drawPolyline(pts)
    painter.restore()


class CategoryColorDelegate(QStyledItemDelegate):
    """Paints a category/folder row's custom background. The list's stylesheet
    makes a plain QListWidgetItem.setBackground invisible, so fill it here
    (under the normal text painting) for non-selected rows. A row with an
    ``INDENT_ROLE`` shows its icon at that width (ui/mw_fav_folders makes
    it with the room in it). Once any row of the column has an icon - a
    mark, a flag, a folder's - every row has its place, empty where it has
    none, so the words all begin on one line (``ICON_SIDE``). Under the
    last of the app's own rows (``OWN_ROLE``) a hairline."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._slot: bool | None = None
        self._watched = None

    def _icon_slot(self, index) -> bool:
        """Whether any row of the column has an icon (worked out again once
        the rows change)."""
        model = index.model()
        if model is None:
            return False
        if model is not self._watched:
            self._watched = model
            for signal in (model.rowsInserted, model.rowsRemoved, model.modelReset,
                           model.dataChanged, model.layoutChanged):
                signal.connect(self._forget_slot)
            self._slot = None
        if self._slot is None:
            self._slot = any(self._marked(model.index(r, 0)) for r in range(model.rowCount()))
        return self._slot

    def _forget_slot(self, *_args) -> None:
        self._slot = None

    @staticmethod
    def _marked(index) -> bool:
        icon = index.data(Qt.ItemDataRole.DecorationRole)
        if isinstance(icon, QIcon) and not icon.isNull():
            return True
        return bool(category_flag(str(index.data(Qt.ItemDataRole.DisplayRole) or ""))[0])

    @staticmethod
    def _ruled(index) -> bool:
        """The last of the app's own rows, with the provider's after it."""
        if not index.data(OWN_ROLE):
            return False
        nxt = index.siblingAtRow(index.row() + 1)
        return nxt.isValid() and not nxt.data(OWN_ROLE)

    def initStyleOption(self, option, index) -> None:
        super().initStyleOption(option, index)
        indent = index.data(INDENT_ROLE)
        if isinstance(indent, int) and indent > 0 and not option.icon.isNull():
            # The row's icon is drawn set in (its pixmap carries the room).
            option.decorationSize = QSize(ICON_SIDE + indent, ICON_SIDE)
            return
        code, label = category_flag(option.text)
        if code:
            option.text = label
            option.icon = flag_icon(code)
            option.decorationSize = QSize(ICON_SIDE, 12)
            option.features |= option.ViewItemFeature.HasDecoration
        elif not option.icon.isNull():
            option.decorationSize = QSize(ICON_SIDE, ICON_SIDE)
        elif self._icon_slot(index):
            option.icon = _blank_icon()
            option.decorationSize = QSize(ICON_SIDE, ICON_SIDE)
            option.features |= option.ViewItemFeature.HasDecoration

    def sizeHint(self, option, index) -> QSize:
        size = super().sizeHint(option, index)
        if self._ruled(index):
            size.setHeight(size.height() + RULE_GAP)
        return size

    def paint(self, painter, option, index) -> None:
        ruled = self._ruled(index)
        if ruled:
            # The row above its hairline; the selection covers the row alone.
            line_y = option.rect.bottom() - RULE_GAP // 2
            option = QStyleOptionViewItem(option)
            option.rect = option.rect.adjusted(0, 0, 0, -RULE_GAP)
        bg = index.data(Qt.ItemDataRole.BackgroundRole)
        if (bg is not None
                and not (option.state & QStyle.StateFlag.State_Selected)):
            painter.save()
            painter.fillRect(option.rect, bg)
            painter.restore()
        super().paint(painter, option, index)
        fold = index.data(FOLD_ROLE)
        if isinstance(fold, tuple) and len(fold) == 2:
            self._paint_fold(painter, option, index, bool(fold[0]), fold[1])
        keyboard_ring(painter, option)
        if ruled:
            painter.save()
            painter.setPen(QPen(QColor(P.get("border", "#26262E")), 1))
            painter.drawLine(option.rect.left() + 12, line_y, option.rect.right() - 12, line_y)
            painter.restore()

    def _paint_fold(self, painter, option, index, folded: bool, count) -> None:
        """The ★ row's chevron at its end and, folded, how many folders it
        holds beside its name - in the muted ink."""
        widget = option.widget
        rtl = option.direction == Qt.LayoutDirection.RightToLeft
        ink = QColor(P.get("muted", "#8B8B96"))
        box = fold_rect(option.rect, rtl)
        paint_chevron(painter, QRectF(box), not folded, rtl, ink)
        if not folded or not isinstance(count, int) or count <= 0:
            return
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        style = widget.style() if widget is not None else None
        if style is None:
            return
        text = style.subElementRect(QStyle.SubElement.SE_ItemViewItemText, opt, widget)
        fm = opt.fontMetrics
        lead = fm.horizontalAdvance(opt.text + "  ")
        more = f"\u00b7 {count}"
        width = fm.horizontalAdvance(more)
        if rtl:
            left = text.right() - lead - width
            if left <= box.right():
                return                  # no room: the chevron says it is folded
        else:
            left = text.left() + lead
            if left + width >= box.left():
                return
        painter.save()
        painter.setFont(opt.font)
        painter.setPen(ink)
        painter.drawText(QRect(left, text.top(), width, text.height()),
                         int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), more)
        painter.restore()


class FolderDropList(QListWidget):
    """The sidebar's category list. In Favorites it also takes rows dragged
    from the middle list: dropped on a folder, they move there.

    *can_drop(row_data)* says whether a row is a valid target for what is
    being dragged; *on_drop(row_data)* performs the move.

    Enter or Return on a row says ``entered`` - the keyboard's click (the
    arrows only move the current row, as a click's press does)."""

    entered = pyqtSignal(object)
    #: The ★ row's folders folded (True), unfolded (False) or the other way
    #: (None): its chevron clicked, or Left / Right on it (FOLD_ROLE).
    fold_asked = pyqtSignal(object)

    def __init__(self, *a, **kw) -> None:
        super().__init__(*a, **kw)
        self.can_drop = None
        self.on_drop = None
        self._drop_row = -1
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)
        self.setDropIndicatorShown(False)

    def takes_sideways(self) -> bool:
        """Left and Right fold the ★ row, never a seek of what plays
        (media/embedded.sideways_view)."""
        cur = self.currentItem()
        return cur is not None and isinstance(cur.data(FOLD_ROLE), tuple)

    def keyPressEvent(self, e) -> None:      # noqa: N802 - Qt hook
        cur = self.currentItem()
        if e.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right) and cur is not None \
                and isinstance(cur.data(FOLD_ROLE), tuple) \
                and not e.modifiers() & ~Qt.KeyboardModifier.KeypadModifier:
            # The arrow toward the line's start folds, the other unfolds.
            rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
            self.fold_asked.emit((e.key() == Qt.Key.Key_Left) != rtl)
            e.accept()
            return
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and cur is not None:
            self.entered.emit(cur)
        super().keyPressEvent(e)

    def _on_chevron(self, e) -> bool:
        """Whether a mouse event is on a ★ row's chevron."""
        if e.button() != Qt.MouseButton.LeftButton:
            return False
        pos = e.position().toPoint()
        item = self.itemAt(pos)
        if item is None or not isinstance(item.data(FOLD_ROLE), tuple):
            return False
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        return fold_rect(self.visualItemRect(item), rtl).contains(pos)

    def mousePressEvent(self, e) -> None:    # noqa: N802 - Qt hook
        # The chevron folds and unfolds; the row itself stays as it is - a
        # click on the rest of the row shows every favourite, as before.
        if self._on_chevron(e):
            self.fold_asked.emit(None)
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseDoubleClickEvent(self, e) -> None:  # noqa: N802 - Qt hook
        if self._on_chevron(e):
            self.fold_asked.emit(None)          # a quick second click: back again
            e.accept()
            return
        super().mouseDoubleClickEvent(e)

    def mouseReleaseEvent(self, e) -> None:  # noqa: N802 - Qt hook
        if self._on_chevron(e):
            e.accept()
            return
        super().mouseReleaseEvent(e)

    def _target_row(self, e) -> int:
        item = self.itemAt(e.position().toPoint())
        if item is None or self.can_drop is None:
            return -1
        if not self.can_drop(item.data(Qt.ItemDataRole.UserRole)):
            return -1
        return self.row(item)

    def _set_drop_row(self, row: int) -> None:
        if row != self._drop_row:
            self._drop_row = row
            self.viewport().update()

    def dragEnterEvent(self, e) -> None:
        # Anything else (a video file) is the window's to take.
        if _is_fav_drag(e) and self.can_drop is not None:
            e.acceptProposedAction()
        else:
            e.ignore()

    def dragMoveEvent(self, e) -> None:
        if not _is_fav_drag(e):
            e.ignore()
            return
        super().dragMoveEvent(e)      # scrolls when held near an edge
        row = self._target_row(e)
        self._set_drop_row(row)
        if row >= 0:
            e.setDropAction(Qt.DropAction.MoveAction)
            e.accept()
        else:
            e.ignore()

    def dragLeaveEvent(self, e) -> None:
        self._set_drop_row(-1)
        super().dragLeaveEvent(e)

    def dropEvent(self, e) -> None:
        row = self._target_row(e) if _is_fav_drag(e) else -1
        self._set_drop_row(-1)
        if row < 0:
            e.ignore()
            return
        e.setDropAction(Qt.DropAction.MoveAction)
        e.accept()
        self.on_drop(self.item(row).data(Qt.ItemDataRole.UserRole))

    def paintEvent(self, e) -> None:
        super().paintEvent(e)
        item = self.item(self._drop_row) if self._drop_row >= 0 else None
        if item is not None:
            r = QRectF(self.visualItemRect(item)).adjusted(1.5, 1.5, -1.5, -1.5)
            p = QPainter(self.viewport())
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            pen = QPen(QColor(_accent()))
            pen.setWidth(2)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r, corner_radius(6), corner_radius(6))
            p.end()


class ChannelListView(QListView):
    """Right-click never moves the selection (avoids switching the preview).
    In grid mode the columns are stretched to fill the viewport width so the
    last column sits against the right edge instead of leaving a ragged gap."""

    def __init__(self, *a, **kw) -> None:
        super().__init__(*a, **kw)
        self._grid_cell: QSize | None = None
        self._justify_timer: QTimer | None = None
        self._justify_pending = False
        # Kill IconMode's default 4-6 px padding around every item and any
        # frame inset - our justified slots already fill the viewport, so any
        # extra spacing just adds a visible gap on the right.
        self.setSpacing(0)
        self.setContentsMargins(0, 0, 0, 0)
        self.setViewportMargins(0, 0, 0, 0)
        # Smooth, pixel-granular wheel/trackpad scrolling instead of the default
        # jump-a-whole-row - reads as far snappier with thousands of rows.
        # NB: deliberately NOT LayoutMode.Batched - batched layout re-runs its
        # passes asynchronously as posters stream in, which made a big list
        # blank out and jump to the bottom then back to the top mid-scroll.
        # SinglePass (the default) with uniform item sizes lays out in one go
        # and stays put; the real scroll win is the cached scaled artwork.
        self.setVerticalScrollMode(QListView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollMode(QListView.ScrollMode.ScrollPerPixel)
        # Rows can be dragged only in Favorites (set_fav_drag); the line
        # marks where a reorder would land.
        self._fav_drag = False
        self._drop_line: tuple[int, int, int, int] | None = None
        self.setDropIndicatorShown(False)

    def reset(self) -> None:
        # Before the layout the reset starts: uniform rows are laid out from
        # the first one's size instead of one sizeHint call per row.
        self.setUniformItemSizes(bool(getattr(self.model(), "uniform", False)))
        super().reset()

    # -- selection and drag-and-drop ------------------------------------------

    def selectionCommand(self, index, event=None):
        # A programmatic setCurrentIndex (zapping, jump-to-playing) reads the
        # live keyboard state: with Ctrl held for Ctrl+Right it would TOGGLE
        # rows into a multi-selection. Only real input extends a selection.
        if (event is None and self.selectionMode()
                == QAbstractItemView.SelectionMode.ExtendedSelection):
            return (QItemSelectionModel.SelectionFlag.ClearAndSelect
                    | QItemSelectionModel.SelectionFlag.Rows)
        return super().selectionCommand(index, event)

    def set_fav_drag(self, enabled: bool) -> None:
        self._fav_drag = enabled
        self._apply_drag()

    def _apply_drag(self) -> None:
        self.setDragEnabled(self._fav_drag)
        self.viewport().setAcceptDrops(self._fav_drag)

    def setViewMode(self, mode) -> None:
        # Qt turns dragging on for IconMode (to let posters be dragged loose
        # of the grid) and off for ListMode; neither is what we want.
        super().setViewMode(mode)
        self._apply_drag()

    def startDrag(self, _actions) -> None:
        win = self.window()
        start = getattr(win, "_fav_drag_start", None)
        rows = sorted(ix.row() for ix in self.selectionModel().selectedRows())
        label = start(rows) if start else None
        if not label:
            return
        mime = QMimeData()
        mime.setData(FAV_DRAG_MIME, b"1")
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.setPixmap(_drag_badge(label))
        try:
            drag.exec(Qt.DropAction.MoveAction)
        finally:
            self._set_drop_line(None)
            win._fav_drag_finish()

    def _drop_target(self, pos):
        """(insertion row, marker line) for a drop at *pos*, or None."""
        n = self.model().rowCount() if self.model() else 0
        if n == 0:
            return None
        grid = self.viewMode() == QListView.ViewMode.IconMode
        idx = self.indexAt(pos)
        if idx.isValid():
            r = self.visualRect(idx)
            after = (pos.x() > r.center().x() if grid
                     else pos.y() > r.center().y())
            row = idx.row() + (1 if after else 0)
        else:
            # Past the last row: append.
            r = self.visualRect(self.model().index(n - 1, 0))
            after, row = True, n
        if grid:
            x = r.right() if after else r.left()
            return row, (x, r.top() + 4, x, r.bottom() - 4)
        y = r.bottom() if after else r.top()
        return row, (r.left() + 4, y, r.right() - 4, y)

    def _set_drop_line(self, line) -> None:
        if line != self._drop_line:
            self._drop_line = line
            self.viewport().update()

    def _reorder_ok(self) -> bool:
        check = getattr(self.window(), "_fav_can_reorder", None)
        return bool(self._fav_drag and check and check())

    def dragEnterEvent(self, e) -> None:
        if _is_fav_drag(e) and self._fav_drag:
            e.acceptProposedAction()
        else:
            e.ignore()

    def dragMoveEvent(self, e) -> None:
        if not (_is_fav_drag(e) and self._fav_drag):
            e.ignore()
            return
        super().dragMoveEvent(e)      # scrolls when held near an edge
        target = (self._drop_target(e.position().toPoint())
                  if self._reorder_ok() else None)
        self._set_drop_line(target[1] if target else None)
        if target:
            e.setDropAction(Qt.DropAction.MoveAction)
            e.accept()
        else:
            e.ignore()

    def dragLeaveEvent(self, e) -> None:
        self._set_drop_line(None)
        super().dragLeaveEvent(e)

    def dropEvent(self, e) -> None:
        self._set_drop_line(None)
        target = (self._drop_target(e.position().toPoint())
                  if _is_fav_drag(e) and self._reorder_ok() else None)
        if target is None:
            e.ignore()
            return
        e.setDropAction(Qt.DropAction.MoveAction)
        e.accept()
        self.window()._fav_reorder_drop(target[0])

    def paintEvent(self, e) -> None:
        super().paintEvent(e)
        if self._drop_line:
            p = QPainter(self.viewport())
            pen = QPen(QColor(_accent()))
            pen.setWidth(3)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.drawLine(*self._drop_line)
            p.end()

    def keyPressEvent(self, e) -> None:
        # Type a channel number to jump straight to it (classic TV zapping).
        # Digits are routed to the window; Enter confirms immediately. Falls
        # through to the default (arrow navigation etc.) otherwise.
        txt = e.text()
        win = self.window()
        if txt.isdigit() and hasattr(win, "_channel_digit"):
            win._channel_digit(txt)
            e.accept()
            return
        if (e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
                and getattr(win, "_chan_buffer", "")):
            win._channel_jump()
            e.accept()
            return
        # Enter plays the row picked, as a double click does (it did nothing:
        # the view's own activated signal is not what the window listens to).
        plain = not (e.modifiers() & (Qt.KeyboardModifier.ControlModifier
                                      | Qt.KeyboardModifier.AltModifier
                                      | Qt.KeyboardModifier.MetaModifier))
        if (e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and plain
                and self.currentIndex().isValid()):
            self.doubleClicked.emit(self.currentIndex())
            e.accept()
            return
        # Left/Right control the player when one is up, rather than navigating
        # the list and swapping the channel: a bare arrow fine-seeks, Shift+arrow
        # steps the timeshift timeline. (macOS tags arrows with KeypadModifier,
        # so ignore that bit.)
        mods = e.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
        bare = mods == Qt.KeyboardModifier.NoModifier
        shift = mods == Qt.KeyboardModifier.ShiftModifier
        if (e.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right) and (bare or shift)
                and hasattr(win, "_handle_player_arrow")
                and win._handle_player_arrow(e.key(), step=shift)):
            e.accept()
            return
        super().keyPressEvent(e)

    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.MouseButton.RightButton:
            e.accept()
            return
        super().mousePressEvent(e)

    def moveCursor(self, action, modifiers):  # noqa: N802 - Qt's name
        idx = list_move(self, action, modifiers)
        return super().moveCursor(action, modifiers) if idx is None else idx

    def set_grid_cell(self, cell: "QSize | None") -> None:
        """Remember the delegate's base grid cell (or None for list mode) and
        re-justify. Called whenever the view mode / density changes."""
        self._grid_cell = cell
        if cell is None:
            # Rows again: the grid's balancing inset goes with it (Movies'
            # posters left it on TV's rows as an empty strip on their left).
            self._justify_applied = None
            if self.viewportMargins().left():
                self.setViewportMargins(0, 0, 0, 0)
            return
        self._justify_grid()

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        # Coalesce reflow storms. A splitter drag resizes the view on every
        # mouse move, and a full grid relayout (setGridSize+setViewportMargins
        # over thousands of items) per pixel starves the GUI thread - felt as
        # video stutter while dragging the divider. Leading edge reflows
        # immediately (instant feedback), followers within the window collapse
        # into one trailing pass, so a drag reflows at ~20 Hz and the final
        # width always lands exactly.
        t = self._justify_timer
        if t is None:
            t = self._justify_timer = QTimer(self)
            t.setSingleShot(True)
            t.setInterval(50)
            t.timeout.connect(self._justify_trailing)
        if t.isActive():
            self._justify_pending = True
            return
        self._justify_grid()
        t.start()

    def _justify_trailing(self) -> None:
        if self._justify_pending:
            self._justify_pending = False
            self._justify_grid()
            # Keep throttling while the storm lasts (a long drag), so bursts
            # never degenerate back into per-pixel relayouts.
            self._justify_timer.start()

    def _justify_grid(self) -> None:
        cell = self._grid_cell
        if cell is None or cell.width() <= 0:
            return
        # setViewportMargins fires a resizeEvent that would re-enter here;
        # guard against that so we settle on the intended layout in one pass.
        if getattr(self, "_justifying", False):
            return
        self._justifying = True
        try:
            self._do_justify(cell)
        finally:
            self._justifying = False

    def _do_justify(self, cell) -> None:
        # Total width available to the grid = the viewport it could have,
        # whether its scroll bar shows or not, + any margins we set on a
        # previous pass: a stable frame of reference even if Qt hasn't fully
        # rebuilt the layout between our margin edits. The viewport's own
        # width loses the bar's room while it shows, and columns worked out
        # from it flipped the bar on and off (#75).
        m = self.viewportMargins()
        raw_vw = self.maximumViewportSize().width() + m.left() + m.right()
        if raw_vw <= cell.width():
            return
        # Find the largest N of columns that will ACTUALLY render N (not one
        # fewer) after we apply the balancing left shift. Qt's IconMode
        # reserves ~2*N+12 px on the right for its wrap check; the shift eats
        # another 14 px + 2*qt_reserve of headroom. Combining those the
        # constraint reduces to:
        #     slot ≤ (raw_vw - 14 - 2*qt_reserve) / N
        # so we walk N down from the naive maximum until a natural cell fits.
        # Without this the previous version predicted N cols and Qt silently
        # dropped one, leaving the huge right gap the user reported at 2-3
        # cols despite the balancing working fine at 4+ cols.
        cell_w = cell.width()
        slot_w = raw_vw
        cols = 1
        # Qt's own rule over the guess above: its bound is the viewport the
        # margin leaves less the bar's room (media_cards.bar_room - more
        # than guessed on macOS, where the frame counts), and a row wraps
        # once a cell would reach the bound's last pixel. A slot too wide
        # for it: Qt gave a column less than worked out.
        bar = bar_room(self)

        def fits(n: int, slot: int) -> bool:
            return n * slot <= raw_vw - ((raw_vw - n * slot) // 2 + 7) - bar - 1

        for candidate in range(raw_vw // cell_w, 1, -1):
            qt_reserve = 2 * candidate + 12
            max_slot = (raw_vw - 14 - 2 * qt_reserve) // candidate
            while max_slot >= cell_w and not fits(candidate, max_slot):
                max_slot -= 1
            if max_slot >= cell_w:
                cols = candidate
                slot_w = max_slot
                break
        # 1-column fallback: stretch the slot to the full viewport so the icon
        # is naturally centred with no explicit shift.
        if cols == 1:
            slot_w = raw_vw
        leftover = raw_vw - cols * slot_w
        # The +7 fixed offset compensates for Qt's ~14 px vertical-scrollbar
        # reservation on the right of the viewport - even when the scrollbar
        # isn't showing, that space is set aside and would otherwise appear as
        # asymmetric right padding. Same constant applies at every column count.
        left_pad = (leftover // 2 + 7)
        # Skip the (unconditional, full item-relayout) setGridSize /
        # setViewportMargins calls when nothing would change - resize events
        # also fire for pure height changes and re-entrant layout passes, and
        # during a splitter drag every skipped relayout is felt directly.
        applied = (slot_w, cell.height(), left_pad)
        if getattr(self, "_justify_applied", None) == applied:
            return
        self._justify_applied = applied
        self.setGridSize(QSize(slot_w, cell.height()))
        self.setViewportMargins(left_pad, 0, 0, 0)


def _odd_height(it: dict) -> bool:
    """A row that is not as tall as the rows round it: a section header -
    but not a source's heading in Every source (``_tv_head``), which is
    painted as tall as a channel's row (ChannelDelegate)."""
    return bool(it.get("_header")) and not it.get("_tv_head")


class ChannelListModel(QAbstractListModel):
    """Flat data model for the channel/movie/episode list."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._items: list = []
        self.kind: str = "live"
        self.uniform = True
        #: A row's words for a screen reader - the delegate's, which knows
        #: what it paints (``ChannelDelegate.words_for``); else its name.
        self.describe: Callable[[dict, str], str] | None = None
        #: Whether a header row is among them (one not counted as a row).
        self.headed = False
        self.variant_scope = None
        self.variants: dict = {}
        self.variant_preferred: dict[str, str] = {}

    def rowCount(self, parent=QModelIndex()) -> int:
        return len(self._items)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not (0 <= index.row() < len(self._items)):
            return None
        it = self._items[index.row()]
        if role == Qt.ItemDataRole.UserRole:
            return it
        if role == Qt.ItemDataRole.DisplayRole:
            return it.get("name") or it.get("title") or it.get("_header") or "?"
        if role == Qt.ItemDataRole.AccessibleTextRole:
            if it.get("_header"):
                return str(it["_header"])
            words = ""
            if self.describe is not None:
                try:
                    words = self.describe(it, self.kind)
                except Exception:
                    log.debug("channel list: a row's words", exc_info=True)
            words = words or it.get("name") or it.get("title") or "?"
            drm = it.get("drm")
            return f"{words}, {tr('protected_tip', drm=str(drm))}" if drm else words
        if role == Qt.ItemDataRole.ToolTipRole:
            # Where a row is, when it says (a Local files search's match) -
            # the poster wall has no line under the name for it.
            tip = it.get("_tip")
            if tip:
                return plain_text(tip)                  # a file's, a folder's name
            drm = it.get("drm")
            return tr("protected_tip", drm=str(drm)) if drm else None
        return None

    def set_items(self, items: list, kind: str, *, scope=None, grouped=None) -> None:
        self.beginResetModel()
        self.variant_scope = scope
        self.variants = grouped or {}
        self.variant_preferred = {str(r["stream_id"]): primary
                                  for primary, group in self.variants.items() for r in group.rows}
        self._items = items
        self.kind = kind
        # Every row as tall as the next unless a section header is among
        # them: the view then lays the list out without asking each row
        # for its size - 80,000 films took 0.65 s on the GUI thread, now
        # 0.1 s (see ChannelListView.reset). Every source's headings are as
        # tall as its rows (_odd_height).
        self.uniform = not any(_odd_height(it) for it in items)
        self.headed = any(it.get("_header") for it in items)
        self.endResetModel()

    def append_items(self, items: list) -> None:
        """*items* added after the last row (insert_items)."""
        self.insert_items(len(self._items), items)

    def insert_items(self, at: int, items: list) -> None:
        """*items* put in before row *at*, without a reset: the selection,
        the current row and the scroll position stay as they are (Local
        files adds a folder's rows and a search's matches this way as they
        are read). Into the list the model holds - the window's all_items
        is the same list. A section header among them resets instead:
        uniform rows are laid out from the first one's size."""
        if not items:
            return
        at = max(0, min(at, len(self._items)))
        if self.uniform and any(_odd_height(it) for it in items):
            self.set_items(self._items[:at] + list(items) + self._items[at:],
                           self.kind)
            return
        self.beginInsertRows(QModelIndex(), at, at + len(items) - 1)
        self._items[at:at] = items
        self.headed = self.headed or any(it.get("_header") for it in items)
        self.endInsertRows()

    def remove_rows(self, rows) -> None:
        """The rows *rows* (their numbers now) taken out without a reset,
        a run at a time from the last: the selection, the current row and
        the scroll stay (Local files' folder changed on disk). From the
        list the model holds - the window's all_items is the same list."""
        runs: list[list[int]] = []
        for r in sorted({int(r) for r in rows if 0 <= int(r) < len(self._items)}):
            if runs and r == runs[-1][1] + 1:
                runs[-1][1] = r
            else:
                runs.append([r, r])
        for a, b in reversed(runs):
            self.beginRemoveRows(QModelIndex(), a, b)
            del self._items[a:b + 1]
            self.endRemoveRows()

    def item_at(self, row: int):
        if 0 <= row < len(self._items):
            return self._items[row]
        return None

    def items(self) -> list:
        """The rows as the model holds them (not a copy: read, never
        changed in place - the Series place draws them)."""
        return self._items

    def flags(self, index):
        # Section headers are not content: not selectable, not clickable.
        it = self.item_at(index.row())
        if it and it.get("_header"):
            return Qt.ItemFlag.NoItemFlags
        return super().flags(index)

    def refresh_all(self) -> None:
        if self._items:
            self.dataChanged.emit(
                self.index(0), self.index(len(self._items) - 1))

    #: Runs of rows past which refresh_rows draws them all again at once.
    RUNS_MAX = 64

    def refresh_rows(self, rows) -> None:
        """The rows at the places *rows* drawn again - those alone, a run of
        neighbours at a time (Local files' NFO files as they come); many
        runs at once all of them."""
        n = len(self._items)
        at = sorted({r for r in rows if isinstance(r, int) and 0 <= r < n})
        if not at:
            return
        runs: list[list[int]] = []
        for r in at:
            if runs and r == runs[-1][1] + 1:
                runs[-1][1] = r
            else:
                runs.append([r, r])
        if len(runs) > self.RUNS_MAX:
            self.refresh_all()
            return
        for a, b in runs:
            self.dataChanged.emit(self.index(a), self.index(b))


class ChannelDelegate(QStyledItemDelegate):
    """Custom-painted delegate for list and grid modes at three densities."""

    TIMESHIFT_COLOR = "#F2B01E"   # amber: catch-up / timeshift marker

    DENSITIES = {
        "compact": (50, 32, 10, 8),
        "medium":  (66, 44, 11, 9),
        "large":   (92, 64, 13, 10),
        "xlarge":  (130, 90, 15, 11),   # readable from the couch on a TV.
    }
    GRID = {
        "compact": (100, 108, 68, 9),
        "medium":  (130, 140, 96, 10),
        "large":   (170, 182, 132, 11),
        "xlarge":  (240, 260, 200, 13),  # ~200 px icon, big-screen friendly.
    }

    def __init__(self, window, density: str = "medium",
                 grid: bool = False) -> None:
        super().__init__(window)
        self.window = window
        self.grid = grid
        # The TV place's rows (ui/tv_place.py): their density, the logos
        # scaled once per size, and the guide's now and next per channel
        # for the minute - asked only for the rows that paint.
        self.tv_density = "compact"
        self._tv_info = False
        #: The TV list's channel numbers shown (Settings > Appearance; off
        #: by default - zapping by number works either way).
        self.tv_numbers = False
        #: What is on under a channel's name in the grid (grid_now_shown).
        self.grid_now = True
        self._now_type: tuple | None = None
        self._now_cut: dict[tuple[str, int], str] = {}
        self._tv_pics: Pictures | None = None
        self._nn: dict = {}
        self._nn_stamp: tuple | None = None
        self._tv_failed = False
        self._name_w: tuple | None = None       # (the list it was worked out for, the width)
        self.set_density(density)

    def set_density(self, level: str) -> None:
        self.level = level if level in self.DENSITIES else "medium"
        self.row_h, self.logo_sz, self.name_pt, self.sub_pt = \
            self.DENSITIES[self.level]
        from ..core.stream_info import enabled
        settings = getattr(self.window, "settings", None)
        self._tv_info = bool(enabled(settings))
        self.tv_numbers = channel_numbers_shown(settings)
        self.grid_now = grid_now_shown(settings)
        if self._tv_info:
            self.row_h += self.sub_pt + 10
        self.cell_w, self.cell_h, self.grid_logo, self.grid_name_pt = \
            self.GRID[self.level]

    def set_grid(self, grid: bool) -> None:
        self.grid = grid

    # -- the TV place's rows ---------------------------------------------------

    def set_tv_density(self, density: str) -> None:
        """Compact or airy, the TV place's switch (its list relays out)."""
        self.tv_density = density if density in TV_DENSITIES else "compact"

    def tv_row_h(self) -> int:
        return tv_row_height(self.tv_density, self._tv_info)

    def tv_rows(self, model) -> bool:
        """Whether *model*'s rows are the TV place's: a live channel list as
        rows (a grid keeps its tiles)."""
        return not self.grid and getattr(model, "kind", None) == "live"

    #: The rows a name column is sized from: a list of tens of thousands
    #: is read only this far (the column has a ceiling anyway).
    NAME_ROWS = 3000

    def _tv_name_w(self, model) -> int:
        """The name column's width for *model*'s list: its longest names'
        (``tv_place.name_need``), worked out once per list - a category, a
        filter, a renamed row (its count or ends change) works it out again."""
        items = model.items() if hasattr(model, "items") else []
        n = len(items)
        key = (id(model), n, id(items[0]) if n else 0, id(items[-1]) if n else 0)
        if self._name_w is not None and self._name_w[0] == key:
            return self._name_w[1]
        name_of = getattr(self.window, "channel_display_name", None)
        names = []
        sources: set[str] = set()
        for it in items[:self.NAME_ROWS]:
            if it.get("_header"):
                continue
            try:
                name = self._row_name(it, "live") if callable(name_of) else str(it.get("name") or "")
            except Exception:
                name = str(it.get("name") or "")
            if name and heading_of(name) is None:
                names.append(name)
                src = self._source_of(it)
                if src:
                    sources.add(src)
        width = name_need(names, sources=sources)
        self._name_w = (key, width)
        return width

    def helpEvent(self, event, view, option, index) -> bool:  # noqa: N802 - Qt hook
        """A TV row's name whole in a tooltip, only where its column cut it
        ("…"): a tooltip saying again what the row shows was only clutter."""
        model = index.model()
        if event is not None and event.type() == QEvent.Type.ToolTip and self.tv_rows(model):
            it = model.item_at(index.row()) if hasattr(model, "item_at") else None
            if isinstance(it, dict) and not it.get("_tip"):
                name_of = getattr(self.window, "channel_display_name", None)
                name = self._row_name(it, "live") if callable(name_of) else str(it.get("name") or "")
                cut = self.__dict__.get("_tv_cut", {}).get(index.row())
                whole = name if (name and cut == name and not it.get("_header")) else ""
                drm = "" if it.get("_header") else str(it.get("drm") or "")
                lock = tr("protected_tip", drm=drm) if drm else ""
                if whole or lock:
                    QToolTip.showText(event.globalPos(),
                                      plain_text("\n".join(t for t in (whole, lock) if t)), view)
                else:
                    QToolTip.hideText()
                    event.ignore()
                return True
        return super().helpEvent(event, view, option, index)

    def _source_of(self, it: dict) -> str:
        """The source a row names after its name: Every source's all
        together (#47), else none."""
        get = getattr(self.window, "row_source_name", None)
        if get is None:
            return ""
        try:
            return str(get(it) or "")
        except Exception:
            return ""

    def _row_name(self, it: dict, kind: str) -> str:
        name = self.window.channel_display_name(it)
        if kind == "live":
            model = getattr(self.window, "list_model", None)
            group = getattr(model, "variants", {}).get(str(it.get("stream_id")))
            if group:
                return name + " · " + tr("variants_count", count=len(group.rows))
        return name

    def words_for(self, it: dict, kind: str) -> str:
        """What a screen reader says for a row: the words it paints - its
        number where it shows one, its name as the lists show it (renamed,
        never the provider's when the person renamed it), what is on from
        the guide in memory, its line, and its marks (catch-up, playing, a
        favourite, watched, on Watch later, new, how far)."""
        w = self.window
        kind = it.get("_ekind") or kind
        name = self._row_name(it, kind)
        parts: list[str] = []
        live_like = kind in ("live", "fav") or (kind == "history" and it.get("_kind") == "live")
        tv = not self.grid and kind == "live"
        if tv:
            if heading_of(name) is not None:
                return name
            num = it.get("num") if self.tv_numbers else ""
        elif live_like and not self.grid:
            num = w._chno_shown(it) if kind == "fav" else it.get("num")
        else:
            num = ""
        parts.append(f"{num} {name}".strip() if num else name)
        src = self._source_of(it) if tv else ""
        if src:
            parts.append(src)
        if tv:
            nn = self._now_next(it)[0]
            if nn is not None and nn.title:
                parts.append(tr("epg_now_prefix", title=nn.title))
            parts.append(then_text(nn))
            days = w._timeshift_days(it)
            if days > 0:
                parts.append(tr("detail_archive_days_one") if days == 1
                             else tr("detail_archive_days", n=days))
            info_get = getattr(w, "channel_stream_info", None)
            if self._tv_info and info_get is not None:
                parts.append(info_get(it, kind) or "")
        elif kind == "live" and self._now_room():
            nn = self._now_next(it)[0]
            if nn is not None and nn.title:
                parts.append(tr("epg_now_prefix", title=nn.title))
        elif kind in ("live", "fav") and not self.grid:
            now = w.xmltv.now_for(it)
            if now:
                parts.append(tr("epg_now_prefix", title=now[0]))
        if not tv and it.get("_sub"):
            parts.append(str(it["_sub"]))
        if self._is_playing(it, kind):
            parts.append(tr("pill_playing"))
        if w.is_favorite_item(it, kind):
            parts.append(tr("sp_favorite"))
        if not tv:
            if w.watched_source(it, kind):
                parts.append(tr("pill_seen"))
            if w.is_item_on_watchlist(it, kind):
                parts.append(tr("sp_watch_later"))
            if it.get("_new"):
                parts.append(tr("pill_new"))
            pct = it.get("_progress_pct")
            if isinstance(pct, (int, float)) and 0 < pct < 100:
                parts.append(tr("card_progress_a11y", n=round(pct)))
        return ", ".join(str(p) for p in parts if p)

    def forget_guide(self) -> None:
        """A guide came in or changed: what is on asked again."""
        self._nn.clear()
        self._nn_stamp = None

    def _now_next(self, it: dict):
        """(now and next, the guide's time) for *it*, from the guide in
        memory only - kept per channel for the minute. A row of another
        source (Every source) from that source's own (the window's
        ``_guide_for_row``), never the one in use's."""
        main = getattr(self.window, "xmltv", None)
        guide_of = getattr(self.window, "_guide_for_row", None)
        x = guide_of(it) if callable(guide_of) else main
        if x is None:
            return None, 0.0
        try:
            loaded = bool(x.is_loaded()) if hasattr(x, "is_loaded") else True
        except Exception:
            loaded = False
        try:
            main_loaded = bool(main.is_loaded()) if main is not None else False
        except Exception:
            main_loaded = False
        stamp = (int(time.time() // 60), id(main), main_loaded)
        if stamp != self._nn_stamp:
            self._nn.clear()
            self._nn_stamp = stamp
        key = (id(x), loaded, it.get("_key"), it.get("stream_id"), it.get("epg_channel_id"),
               it.get("name"))
        if key in self._nn:
            nn = self._nn[key]
        else:
            nn = guide_now_next(x, it) if loaded else None
            if len(self._nn) > 4000:
                self._nn.clear()
            self._nn[key] = nn
        return nn, guide_now(x)

    def _paint_tv(self, painter, option, index, it: dict) -> None:
        w = self.window
        kind = "live"
        # A source's heading in Every source; else a channel - or a
        # provider's heading "channel" (core/guide_rows).
        own_head = it.get("_header") if it.get("_tv_head") else None
        name = str(own_head) if own_head else self._row_name(it, kind)
        row = TvRow(name=name, playing=False if own_head else self._is_playing(it, kind),
                    heading=name if own_head else heading_of(name), strong=bool(own_head))
        if row.heading is None:
            row.tint_fg, row.tint_bg = w.item_tint(it, kind)
            num = it.get("num")
            row.number = str(num) if num else ""
            url = w.cover.cover_url(it, kind)
            pm = w.logos.cache.get(url) if url else None
            if pm is not None and not pm.isNull():
                row.logo = pm
            elif w.cover.should_fetch(url, it, kind):
                w.logos.get(url, lambda _pm: w.listw.viewport().update())
            row.fav_look = self._fav_look(it, kind)
            row.favourite = row.fav_look is not None
            row.archive = w._timeshift_days(it) > 0
            health_dot = getattr(w, "health_dot", None)
            row.health = health_dot(it, kind) if health_dot is not None else None
            tuner_mark = getattr(w, "tuner_mark", None)
            row.tuner = bool(tuner_mark(it, kind)) if tuner_mark is not None else False
            info_get = getattr(w, "channel_stream_info", None)
            if self._tv_info and info_get is not None:
                row.info = info_get(it, kind) or ""
            row.source = self._source_of(it)
            row.locked = str(it.get("drm") or "")
            row.now, row.now_at = self._now_next(it)
        if self._tv_pics is None:
            self._tv_pics = shared_pictures()
        paint_tv_row(
            painter, option.rect, index.row(), index.model().rowCount(), row,
            self.tv_density, option.direction == Qt.LayoutDirection.RightToLeft,
            hover=bool(option.state & QStyle.StateFlag.State_MouseOver),
            selected=bool(option.state & QStyle.StateFlag.State_Selected),
            pictures=self._tv_pics, name_w=self._tv_name_w(index.model()),
            numbers=self.tv_numbers)
        # Its whole name in a tooltip only where the row cut it (helpEvent).
        cut = self.__dict__.setdefault("_tv_cut", {})
        if row.cut and row.heading is None:
            cut[index.row()] = name
        else:
            cut.pop(index.row(), None)

    @staticmethod
    def _scaled_logo(pm: QPixmap, url: str, size: int, dpr: float = 1.0) -> QPixmap:
        """A smooth-scaled copy of *pm* at *size*, memoised in the global
        QPixmapCache. The raw logo/poster and target size are stable across
        repaints, so scaling it fresh on every paint (the old behaviour) was
        pure per-frame cost during scrolling — the dominant source of list lag.
        Keyed by url+size so the same logo shared by many rows scales once.
        At the screen's pixel ratio *dpr*, so it is drawn pixel for pixel: a
        copy at *size* alone was blown up again by the painter on a screen of
        twice the pixels, without smoothing (#75)."""
        dpr = dpr if dpr > 0 else 1.0
        key = f"chlogo:{size}:{round(dpr * 100)}:{url}"
        cached = QPixmapCache.find(key)
        if cached is not None and not cached.isNull():
            return cached
        px = max(1, round(size * dpr))
        scaled = pm.scaled(
            px, px, Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation)
        scaled.setDevicePixelRatio(dpr)
        QPixmapCache.insert(key, scaled)
        return scaled

    @staticmethod
    def _draw_logo(painter: QPainter, logo_rect: QRect, pm: QPixmap, url: str) -> None:
        """*pm* fitted in the middle of *logo_rect*, at the painter's pixel
        ratio."""
        dev = painter.device()
        dpr = dev.devicePixelRatioF() if dev is not None else 1.0
        scaled = ChannelDelegate._scaled_logo(pm, url, logo_rect.width(), dpr)
        dpr = scaled.devicePixelRatio()
        # On a whole device pixel: drawn pixel for pixel, never resampled.
        x = round((logo_rect.x() + (logo_rect.width() - scaled.width() / dpr) / 2) * dpr) / dpr
        y = round((logo_rect.y() + (logo_rect.height() - scaled.height() / dpr) / 2) * dpr) / dpr
        painter.drawPixmap(QPointF(x, y), scaled)


    def _now_font(self) -> tuple[QFont, QFontMetrics]:
        """The line's font and its measures, made once for a size (every
        tile asks, at every frame of a scroll)."""
        app = QFont()
        key = (self.grid_name_pt, app.key())
        if self._now_type is None or self._now_type[0] != key:
            app.setPointSize(max(8, self.grid_name_pt - 1))
            self._now_type = (key, app, QFontMetrics(app))
            self._now_cut.clear()
        return self._now_type[1], self._now_type[2]

    def _now_room(self) -> int:
        """A tile's room for what is on: its line and the bar under it, in
        TV's grid alone (its cells are all as tall as each other)."""
        if not self.grid_now or getattr(self.window, "mode", "") != "live":
            return 0
        return self._now_font()[1].height() + 11

    def grid_size(self) -> QSize:
        return QSize(self.cell_w, self.cell_h + self._now_room())

    def _header_h(self) -> int:
        # Scale the section header with the density so it stays legible next
        # to Extra-Large rows, but keep the band tight - it used to reserve a
        # lot of empty space above/below the text between sections.
        return min(max(22, self.name_pt * 2), 34)

    def sizeHint(self, option, index) -> QSize:
        it = index.data(Qt.ItemDataRole.UserRole)
        if it and it.get("_header"):
            # Headers only appear in list mode (combined views force it),
            # where they are a full-width row - a source's in Every source
            # as tall as a channel's (the list stays one of uniform rows).
            if it.get("_tv_head") and self.tv_rows(index.model()):
                return QSize(0, self.tv_row_h())
            return QSize(0, self._header_h())
        if self.grid:
            return self.grid_size()
        if self.tv_rows(index.model()):
            return QSize(0, self.tv_row_h())
        return QSize(0, self.row_h)

    def paint(self, painter, option, index) -> None:
        self._paint_row(painter, option, index)
        keyboard_ring(painter, option)

    def _paint_row(self, painter, option, index) -> None:
        it = index.data(Qt.ItemDataRole.UserRole)
        if (it and it.get("_header")
                and not (it.get("_tv_head") and self.tv_rows(index.model()))):
            self._paint_header(painter, option, it["_header"])
        elif self.grid:
            self._paint_grid(painter, option, index)
        elif it and self.tv_rows(index.model()):
            try:
                self._paint_tv(painter, option, index, it)
            except Exception:
                # Never a row left blank (nor an exception out of a paint):
                # the list's own row instead, said once.
                if not self._tv_failed:
                    self._tv_failed = True
                    log.exception("channel list: a TV row could not be painted")
                if it.get("_header"):
                    self._paint_header(painter, option, it["_header"])
                else:
                    self._paint_list(painter, option, index)
        else:
            self._paint_list(painter, option, index)

    def _paint_header(self, painter, option, text: str) -> None:
        painter.save()
        f = QFont()
        f.setBold(True)
        f.setPointSize(self.name_pt + 3)   # scales with the density
        painter.setFont(f)
        painter.setPen(QColor(P["text"]))
        # Bottom-align so the label hugs the item right below it - that reads
        # as "this header belongs to the section under it" and keeps the first
        # poster/row close to its heading, with the breathing room above.
        r = option.rect.adjusted(14, 0, -12, -2)
        painter.drawText(
            r, int(Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignLeft),
            QLocale().toUpper(text or ""))
        painter.restore()

    def _paint_watched_badge(self, painter, anchor: QRect,
                             size: int, source: str = "local") -> None:
        """Small circle with a white check in the top-right corner of
        *anchor* - the 'you've already seen this' marker. Coloured by
        source: the accent colour for a local-only mark, Trakt red when
        the mark is known to Trakt, so the two read distinctly. Painted
        after the logo/poster so it's not clipped by the rounded-rect
        path used for the artwork."""
        pad = 3
        x = anchor.right() - size - pad
        y = anchor.top() + pad
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#ed1c24" if source == "trakt" else _accent()))
        painter.drawEllipse(x, y, size, size)
        # Check mark: two short strokes inside the circle.
        pen = QPen(QColor("#ffffff"))
        pen.setWidth(max(2, size // 6))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        cx, cy = x + size / 2, y + size / 2
        path = QPainterPath()
        path.moveTo(cx - size * 0.22, cy + size * 0.02)
        path.lineTo(cx - size * 0.05, cy + size * 0.20)
        path.lineTo(cx + size * 0.24, cy - size * 0.18)
        painter.drawPath(path)
        painter.restore()

    def _paint_watchlist_badge(self, painter, anchor: QRect,
                               size: int) -> None:
        """Small clock badge in the top-LEFT corner of *anchor* - the
        'on your Watch Later list' marker. Left corner so it never
        collides with the top-right watched check, and a blue disc so
        the two markers read as distinct at a glance."""
        pad = 3
        x = anchor.left() + pad
        y = anchor.top() + pad
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#2f80ed"))
        painter.drawEllipse(x, y, size, size)
        pen = QPen(QColor("#ffffff"))
        pen.setWidth(max(2, size // 7))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        cx, cy = x + size / 2.0, y + size / 2.0
        # Clock hands: one up (12 o'clock), one to the right (~4 o'clock).
        path = QPainterPath()
        path.moveTo(cx, cy)
        path.lineTo(cx, cy - size * 0.26)
        path.moveTo(cx, cy)
        path.lineTo(cx + size * 0.20, cy + size * 0.12)
        painter.drawPath(path)
        painter.restore()

    def _paint_new_badge(self, painter, anchor: QRect, size: int) -> None:
        """Accent dot with a white ring in the top-LEFT corner of *anchor* -
        an episode of a followed series that arrived since the series was
        last opened (ui/mw_follow.py). Episodes are never on Watch Later, so
        the corner is free."""
        pad = 3
        d = max(10, int(size * 0.7))
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor("#ffffff"))
        pen.setWidth(2)
        painter.setPen(pen)
        painter.setBrush(QColor(_accent()))
        painter.drawEllipse(anchor.left() + pad, anchor.top() + pad, d, d)
        painter.restore()

    @staticmethod
    def _country_row(it: dict) -> str:
        """A radio country row's ISO code (lower-case, as the flags are
        named), or ""."""
        grp = it.get("_group") if it.get("_kind") == "radiogroup" else None
        if isinstance(grp, list) and len(grp) == 2 and grp[0] == "country":
            code = str(grp[1]).lower()
            return code if len(code) == 2 and code.isalpha() else ""
        return ""

    def _paint_live_pill(self, painter, rect: QRect, right_used: int) -> int:
        """A small LIVE pill at the row's right, left of what is already
        there (*right_used* px). Returns the width it takes."""
        painter.save()
        f = QFont()
        f.setPointSize(max(7, self.sub_pt - 1))
        f.setBold(True)
        painter.setFont(f)
        fm = painter.fontMetrics()
        label = tr("mv_live")
        w, h = fm.horizontalAdvance(label) + 12, fm.height() + 2
        x = rect.right() - 12 - right_used - w
        y = rect.top() + (rect.height() - h) // 2
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(P["rec"]))
        painter.drawRoundedRect(QRectF(x, y, w, h), h / 2, h / 2)
        painter.setPen(QColor(255, 255, 255))
        painter.drawText(QRect(x, y, w, h), Qt.AlignmentFlag.AlignCenter, label)
        painter.restore()
        return w + 8

    def _fav_look(self, it, kind: str):
        """The favourite's mark for *it* (mw_fav_folders' ``favorite_look``:
        its folder's icon and colour), None for no favourite."""
        look_of = getattr(self.window, "favorite_look", None)
        if callable(look_of):
            return look_of(it, kind)
        if self.window.is_favorite_item(it, kind):
            from ..core.fav_look import Look
            return Look()
        return None

    def _row_ground(self, tint_bg: str, state) -> str:
        """The colour a row's marks are painted on (#rrggbb): the selection's,
        a hover's veil over the row's own colour or the theme's hover, the
        row's own colour as it is painted (any spelling Qt reads, "#fff",
        "red"; one it does not read paints black), else the page."""
        tint = QColor(tint_bg).name() if tint_bg else ""
        if state & QStyle.StateFlag.State_Selected:
            return P["sel"]
        if state & QStyle.StateFlag.State_MouseOver:
            return flat(self._hover_overlay(tint_bg), tint) if tint else P["hover"]
        return tint or P["bg"]

    def _paint_fav_mark(self, painter, box: QRect, look, pt: int, ground: str = "") -> None:
        """A favourite's mark at the right end of *box*, as the cards and the
        TV rows paint it (media_cards.paint_fav_mark): its folder's icon in
        the folder's colour, else the star - in that colour, else the warm
        one - made to read on *ground*, the row's colour."""
        f = QFont()
        f.setPointSize(pt)
        fm = QFontMetrics(f)
        w = min(box.width(), fav_mark_width(fm, look))
        painter.save()
        painter.setFont(f)
        paint_fav_mark(painter, QRect(box.right() + 1 - w, box.y(), w, box.height()),
                       look, fm, ground)
        painter.restore()

    def _paint_fav_star(self, painter, anchor: QRect, size: int, look=None) -> None:
        """The favourite's mark in the bottom-right corner of *anchor* - its
        folder's icon in the folder's colour, else the star (the warm one
        where the folder has no colour; media_cards.paint_fav_mark) - on
        channel tiles and movie/series posters. Bottom-right so it clears
        the watched (top-right) and Watch Later (top-left) badges. On a
        solid dark disc (media_cards.badge_disc), the same whatever the
        poster, so the folder's own colour reads on it as it is."""
        pad = 3
        x = anchor.right() - size - pad
        y = anchor.bottom() - size - pad
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        disc = badge_disc()
        painter.setBrush(QColor(disc))
        painter.drawEllipse(x, y, size, size)
        f = QFont()
        f.setPointSize(max(9, int(size * 0.62)))
        painter.setFont(f)
        paint_fav_mark(painter, QRect(x, y, size, size), look, QFontMetrics(f), disc,
                       side=size - 2 * round(size * 0.2),   # whole pixels, centred
                       toward=QColor(Qt.GlobalColor.white).name(),
                       plain_need=BADGE_STAR)
        painter.restore()

    def _is_current(self, it, kind: str, key, in_group) -> bool:
        """Is *it* the row that *key*/*in_group* refers to?"""
        group = {"live": "live", "fav": "live", "vod": "vod",
                 "episode": "episode", "history": "history",
                 "rec": "rec", "radio": "radio", "web": "web"}.get(kind)
        if key is None:
            return False
        if kind == "history":
            return (it.get("_key") == key
                    and {"live": "live", "movie": "vod",
                         "episode": "episode", "radio": "radio",
                         "web": "web"}.get(it.get("_kind"))
                    == in_group)
        if kind == "live" and in_group == "live":
            model = getattr(self.window, "list_model", None)
            primary = getattr(model, "variant_preferred", {}).get(str(key))
            if primary is not None:
                return str(it.get("stream_id")) == primary
        return group == in_group and self.window._item_key(it) == key

    def _is_playing(self, it, kind: str) -> bool:
        """Playing here, or playing on a TV - the row is what is on, and a
        list that only marks one of the two leaves you hunting for the other.
        """
        w = self.window
        scope = getattr(getattr(w, "list_model", None), "variant_scope", None)
        src = getattr(w, "_playing_src", None)
        elsewhere = kind == "live" and scope and src and src[0] and src[0] != scope.source
        return ((not elsewhere and self._is_current(it, kind, w._playing_key, w._playing_group))
                or self._is_current(it, kind,
                                    getattr(w, "_cast_key", None),
                                    getattr(w, "_cast_group", None)))

    @staticmethod
    def _hover_overlay(tint_hex: str) -> QColor:
        """A faint veil to lay over a row that has a custom background colour,
        so hovering gives feedback without hiding the colour. Dark veil on a
        light colour, light veil on a dark one, so it reads on either."""
        c = QColor(tint_hex)
        lum = 0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue()
        return QColor(0, 0, 0, 40) if lum > 140 else QColor(255, 255, 255, 40)

    def _paint_grid(self, painter, option, index) -> None:
        it = index.data(Qt.ItemDataRole.UserRole) or {}
        kind = it.get("_ekind") or index.model().kind
        rect = option.rect
        logo_sz = self.grid_logo
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        playing = self._is_playing(it, kind)
        tint_fg, tint_bg = self.window.item_tint(it, kind)
        inner = rect.adjusted(3, 3, -3, -3)
        if tint_bg:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(tint_bg))
            painter.drawRoundedRect(inner, corner_radius(12), corner_radius(12))
        if option.state & QStyle.StateFlag.State_Selected:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(P["sel"]))
            painter.drawRoundedRect(inner, corner_radius(12), corner_radius(12))
        elif option.state & QStyle.StateFlag.State_MouseOver:
            painter.setPen(Qt.PenStyle.NoPen)
            # Keep a custom background on hover: veil it instead of covering it.
            painter.setBrush(self._hover_overlay(tint_bg) if tint_bg
                             else QColor(P["hover"]))
            painter.drawRoundedRect(inner, corner_radius(12), corner_radius(12))
        if playing:
            pen = QPen(QColor(_accent()))
            pen.setWidth(2)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(inner, corner_radius(12), corner_radius(12))

        name = self._row_name(it, kind)
        logo_x = rect.left() + (rect.width() - logo_sz) // 2
        logo_y = rect.top() + 8
        logo_rect = QRect(logo_x, logo_y, logo_sz, logo_sz)
        # cover_url picks TMDB (title search), then a TMDB path
        # extracted from the provider's own icon URL, then the raw
        # provider URL - first that isn't blacklisted. is_dead()
        # covers both the single-URL blacklist and the per-host
        # circuit breaker.
        url = self.window.cover.cover_url(it, kind)
        pm = self.window.logos.cache.get(url) if url else None
        paint_logo_tile(painter, logo_rect, pm, url or "", name)
        if not pm:
            # Fetch decision lives on the window: TMDB URLs go now,
            # the raw provider URL waits until the title lookup has
            # answered so pending rows don't burn requests on art
            # that's about to be replaced.
            if self.window.cover.should_fetch(url, it, kind):
                self.window.logos.get(
                    url,
                    lambda _pm: self.window.listw.viewport().update())

        wsrc = self.window.watched_source(it, kind)
        if wsrc:
            self._paint_watched_badge(
                painter, logo_rect, max(18, logo_sz // 5), wsrc)
        if self.window.is_item_on_watchlist(it, kind):
            self._paint_watchlist_badge(
                painter, logo_rect, max(18, logo_sz // 5))
        if it.get("_new"):
            self._paint_new_badge(painter, logo_rect, max(18, logo_sz // 5))
        fav_look = self._fav_look(it, kind)
        if fav_look is not None:
            self._paint_fav_star(painter, logo_rect, max(18, logo_sz // 5), fav_look)

        painter.setPen(
            QColor(_accent()) if playing
            else QColor(tint_fg) if tint_fg else QColor(P["text"]))
        fname = QFont()
        fname.setPointSize(self.grid_name_pt)
        fname.setBold(True)
        painter.setFont(fname)
        text_rect = QRect(
            rect.left() + 4, logo_y + logo_sz + 4,
            rect.width() - 8,
            rect.bottom() - (logo_y + logo_sz + 4))
        fm = painter.fontMetrics()
        painter.drawText(
            text_rect,
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
            fm.elidedText(
                name, Qt.TextElideMode.ElideRight, text_rect.width()))
        if kind == "live" and self._now_room():
            self._paint_grid_now(painter, it, QRect(
                text_rect.x(), text_rect.y() + fm.height() + 1, text_rect.width(),
                self._now_room()), logo_rect, option.direction)
        painter.restore()

    def _paint_grid_now(self, painter, it: dict, box: QRect, logo: QRect, direction) -> None:
        """What is on under a tile's name, from the guide in memory, and how
        far it got, as wide as the logo; nothing for a channel with no
        guide."""
        nn, now = self._now_next(it)
        if nn is None or not nn.title:
            return
        f, fm = self._now_font()
        cut = self._now_cut.get((nn.title, box.width()))
        if cut is None:
            if len(self._now_cut) > 4000:
                self._now_cut.clear()
            cut = fm.elidedText(nn.title, Qt.TextElideMode.ElideRight, box.width())
            self._now_cut[(nn.title, box.width())] = cut
        painter.setFont(f)
        painter.setPen(QColor(P["muted"]))
        painter.drawText(QRect(box.x(), box.y(), box.width(), fm.height()),
                         Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                         cut)
        frac = nn.fraction(now)
        if frac is not None:
            paint_bar(painter, QRectF(logo.x(), box.y() + fm.height() + 3, logo.width(), 3), frac,
                      direction == Qt.LayoutDirection.RightToLeft)

    def _paint_list(self, painter, option, index) -> None:
        it = index.data(Qt.ItemDataRole.UserRole) or {}
        kind = it.get("_ekind") or index.model().kind
        rect = option.rect
        logo_sz = self.logo_sz
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        playing = self._is_playing(it, kind)
        tint_fg, tint_bg = self.window.item_tint(it, kind)

        if tint_bg:
            painter.fillRect(rect, QColor(tint_bg))
        if option.state & QStyle.StateFlag.State_Selected:
            painter.fillRect(rect, QColor(P["sel"]))
        elif option.state & QStyle.StateFlag.State_MouseOver:
            # Keep a custom background on hover: veil it instead of covering it.
            painter.fillRect(rect, self._hover_overlay(tint_bg) if tint_bg
                             else QColor(P["hover"]))
        if playing:
            painter.fillRect(
                QRect(rect.left(), rect.top() + 4, 3, rect.height() - 8),
                QColor(_accent()))

        name = self.window.channel_display_name(it)
        logo_rect = QRect(
            rect.left() + 10,
            rect.top() + (rect.height() - logo_sz) // 2,
            logo_sz, logo_sz)
        radius = corner_radius(max(6, logo_sz // 4))
        # cover_url picks TMDB (title search), then a TMDB path
        # extracted from the provider's own icon URL, then the raw
        # provider URL - first that isn't blacklisted. is_dead()
        # covers both the single-URL blacklist and the per-host
        # circuit breaker.
        url = self.window.cover.cover_url(it, kind)
        pm = self.window.logos.cache.get(url) if url else None
        if pm:
            path = QPainterPath()
            path.addRoundedRect(QRectF(logo_rect), radius, radius)
            painter.setClipPath(path)
            self._draw_logo(painter, logo_rect, pm, url)
            painter.setClipping(False)
        elif self._country_row(it):
            # Radio's countries: the country's flag on the tile.
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(P["sel"]))
            painter.drawRoundedRect(logo_rect, radius, radius)
            fw = int(logo_sz * 0.7)
            fh = int(fw * 0.75)
            flag = flag_icon(self._country_row(it)).pixmap(QSize(fw, fh))
            dpr = flag.devicePixelRatio() or 1.0
            painter.drawPixmap(QPointF(
                logo_rect.x() + (logo_sz - flag.width() / dpr) / 2,
                logo_rect.y() + (logo_sz - flag.height() / dpr) / 2), flag)
        else:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(P["sel"]))
            painter.drawRoundedRect(logo_rect, radius, radius)
            painter.setPen(QColor(P["text"]))
            f = QFont()
            f.setPointSize(max(12, logo_sz // 3))
            f.setBold(True)
            painter.setFont(f)
            painter.drawText(logo_rect, Qt.AlignmentFlag.AlignCenter,
                             name.strip()[:1].upper())
            # Fetch decision lives on the window: TMDB URLs go now,
            # the raw provider URL waits until the title lookup has
            # answered so pending rows don't burn requests on art
            # that's about to be replaced.
            if self.window.cover.should_fetch(url, it, kind):
                self.window.logos.get(
                    url,
                    lambda _pm: self.window.listw.viewport().update())

        wsrc = self.window.watched_source(it, kind)
        if wsrc:
            self._paint_watched_badge(
                painter, logo_rect, max(16, logo_sz // 4), wsrc)
        if self.window.is_item_on_watchlist(it, kind):
            self._paint_watchlist_badge(
                painter, logo_rect, max(16, logo_sz // 4))
        if it.get("_new"):
            self._paint_new_badge(painter, logo_rect, max(16, logo_sz // 4))

        num_w = 0
        fav_look = self._fav_look(it, kind)
        is_fav = fav_look is not None
        ground = self._row_ground(tint_bg, option.state)
        # A live channel row shown in History counts as live for the number +
        # catch-up marker (History has no channel number, so the marker still
        # draws on its own).
        live_like = (kind in ("live", "fav")
                     or (kind == "history" and it.get("_kind") == "live"))
        # A TV row carries the number to show (the user's own with Nerd,
        # core/channel_numbers.py); a favourite is a snapshot, so it asks.
        num = (self.window._chno_shown(it) if kind == "fav" and live_like
               else it.get("num"))
        num_str = str(num) if num else ""
        has_archive = live_like and self.window._timeshift_days(it) > 0
        if live_like and (num_str or has_archive):
            num_w = 52 if has_archive else 34
            if not num_str:
                num_w = 34 if has_archive else 0
            if is_fav:
                num_w += 18
            fnum = QFont()
            fnum.setPointSize(10)
            painter.setFont(fnum)
            num_rect = QRect(
                rect.right() - 12 - num_w, rect.top(),
                num_w, rect.height())
            va_right = (Qt.AlignmentFlag.AlignVCenter
                        | Qt.AlignmentFlag.AlignRight)
            if has_archive:
                # Amber ⏪ flags a catch-up/timeshift channel; the number stays
                # muted so only the timeshift marker draws the eye.
                fm = painter.fontMetrics()
                num_str_w = fm.horizontalAdvance(num_str)
                arch_rect = QRect(num_rect.left(), num_rect.top(),
                                  num_rect.width() - num_str_w - 4,
                                  num_rect.height())
                painter.setPen(QColor(self.TIMESHIFT_COLOR))
                painter.drawText(arch_rect, va_right, "◀◀")
            painter.setPen(QColor(P["muted3"]))
            painter.drawText(num_rect, va_right, num_str)
            if is_fav:
                star_rect = QRect(
                    num_rect.left() - 16, rect.top(), 16, rect.height())
                self._paint_fav_mark(painter, star_rect, fav_look, 12, ground)
        elif is_fav:
            num_w = 22
            num_rect = QRect(
                rect.right() - 12 - num_w, rect.top(),
                num_w, rect.height())
            self._paint_fav_mark(painter, num_rect, fav_look, 12, ground)

        # A web stream that is live (YouTube Live, Twitch): a LIVE pill
        # where a channel has its number.
        if it.get("_live") and (kind == "web" or it.get("_kind") == "web"):
            num_w += self._paint_live_pill(painter, rect, num_w)

        text_x = logo_rect.right() + 12
        text_w = max(0, rect.right() - 12 - num_w - text_x)
        now = (self.window.xmltv.now_for(it)
               if kind in ("live", "fav") else None)
        # A line of its own under the name where a row brings one (a
        # station's country, genres and bitrate; how many stations).
        sub_text = "" if now else str(it.get("_sub") or "")

        resume_pct = it.get("_progress_pct")
        name_h = self.name_pt + 8
        sub_h = (self.sub_pt + 6) if (now or sub_text) else 0
        bar_h = 6 if (now or resume_pct is not None) else 0
        info_get = getattr(self.window, "channel_stream_info", None)
        info = info_get(it, kind) if info_get else ""
        info_h = self.sub_pt + 10 if info else 0
        block_h = name_h + sub_h + bar_h + info_h
        y = rect.top() + (rect.height() - block_h) // 2

        painter.setPen(
            QColor(_accent()) if playing
            else QColor(tint_fg) if tint_fg else QColor(P["text"]))
        fname = QFont()
        fname.setPointSize(self.name_pt)
        fname.setBold(True)
        painter.setFont(fname)
        fm = painter.fontMetrics()
        # Nerd's stream health: a dot in the colour of how the channel plays.
        health_dot = getattr(self.window, "health_dot", None)
        dot = health_dot(it, kind) if health_dot is not None else None
        name_x, name_w = text_x, text_w
        if dot:
            d = max(7, self.name_pt - 2)
            painter.save()
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(dot))
            painter.drawEllipse(QRectF(text_x, y + (name_h - d) / 2, d, d))
            painter.restore()
            name_x, name_w = text_x + d + 6, max(0, text_w - d - 6)
        # A box's channel that would cut off a recording or what the box
        # shows on its TV (core/tuners.py): a quiet ring, never a colour.
        tuner_mark = getattr(self.window, "tuner_mark", None)
        if tuner_mark is not None and tuner_mark(it, kind):
            d = max(7, self.name_pt - 2)
            painter.save()
            pen = QPen(QColor(P["muted"]))
            pen.setWidthF(1.4)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QRectF(name_x + 0.7, y + (name_h - d) / 2 + 0.7, d - 1.4, d - 1.4))
            painter.restore()
            name_x, name_w = name_x + d + 6, max(0, name_w - d - 6)
        painter.drawText(
            QRect(name_x, y, name_w, name_h),
            Qt.AlignmentFlag.AlignVCenter,
            fm.elidedText(
                name, Qt.TextElideMode.ElideRight, name_w))

        if now:
            title, pct = now
            painter.setPen(QColor(P["muted"]))
            fsub = QFont()
            fsub.setPointSize(self.sub_pt)
            painter.setFont(fsub)
            fm2 = painter.fontMetrics()
            painter.drawText(
                QRect(text_x, y + name_h, text_w, sub_h),
                Qt.AlignmentFlag.AlignVCenter,
                fm2.elidedText(
                    tr("epg_now_prefix", title=title),
                    Qt.TextElideMode.ElideRight, text_w))
            bar_rect = QRect(text_x, y + name_h + sub_h, text_w, 4)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(P["btn"]))
            painter.drawRoundedRect(bar_rect, 2, 2)
            fill_w = int(
                bar_rect.width() * max(0, min(100, pct)) / 100)
            if fill_w > 0:
                painter.setBrush(QColor(_accent()))
                painter.drawRoundedRect(
                    QRect(bar_rect.x(), bar_rect.y(),
                          fill_w, bar_rect.height()), 2, 2)
        elif sub_text:
            painter.setPen(QColor(P["muted"]))
            fsub = QFont()
            fsub.setPointSize(self.sub_pt)
            painter.setFont(fsub)
            fm2 = painter.fontMetrics()
            painter.drawText(
                QRect(text_x, y + name_h, text_w, sub_h),
                Qt.AlignmentFlag.AlignVCenter,
                fm2.elidedText(sub_text, Qt.TextElideMode.ElideRight, text_w))
        elif resume_pct is not None:
            # Continue-watching resume progress (movies have no EPG 'now').
            bar_rect = QRect(text_x, y + name_h, text_w, 4)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(P["btn"]))
            painter.drawRoundedRect(bar_rect, 2, 2)
            fill_w = int(bar_rect.width() * max(0, min(100, resume_pct)) / 100)
            if fill_w > 0:
                painter.setBrush(QColor(_accent()))
                painter.drawRoundedRect(
                    QRect(bar_rect.x(), bar_rect.y(),
                          fill_w, bar_rect.height()), 2, 2)
        if info:
            fsub = QFont()
            fsub.setPointSize(self.sub_pt)
            painter.setFont(fsub)
            painter.setPen(QColor(P["muted"]))
            painter.drawText(
                QRect(text_x, y + name_h + sub_h + bar_h, text_w, info_h),
                Qt.AlignmentFlag.AlignVCenter,
                painter.fontMetrics().elidedText(info, Qt.TextElideMode.ElideRight, text_w))
        painter.restore()


def grid_logo_px(level: str) -> int:
    """The logo TV's grid draws at *level* (``ChannelDelegate.GRID``)."""
    return ChannelDelegate.GRID.get(level, ChannelDelegate.GRID["medium"])[2]


def paint_logo_tile(painter: QPainter, logo_rect: QRect, pm: QPixmap | None, url: str,
                    name: str) -> None:
    """A channel's logo as TV's grid draws it - fitted in the square
    *logo_rect* with its rounded corners, at the screen's pixels -, else
    its first letter on a tile of that size. Home's favourite folders draw
    a channel so too (#75)."""
    logo_sz = logo_rect.width()
    radius = corner_radius(max(8, logo_sz // 5))
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    if pm is not None and not pm.isNull():
        path = QPainterPath()
        path.addRoundedRect(QRectF(logo_rect), radius, radius)
        painter.setClipPath(path)
        ChannelDelegate._draw_logo(painter, logo_rect, pm, url)
    else:
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(P["sel"]))
        painter.drawRoundedRect(logo_rect, radius, radius)
        painter.setPen(QColor(P["text"]))
        f = QFont()
        f.setPointSize(max(14, logo_sz // 3))
        f.setBold(True)
        painter.setFont(f)
        painter.drawText(logo_rect, Qt.AlignmentFlag.AlignCenter, name.strip()[:1].upper())
    painter.restore()
