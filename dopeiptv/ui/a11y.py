"""What a screen reader is told about the app's controls (Orca, VoiceOver,
Narrator and NVDA all read Qt's QAccessible), and the one rule the tests
hold every window to.

PyQt6 does not wrap QAccessible itself, so nothing here asks the
accessibility tree: Qt builds it from what a widget says - its accessible
name, else its own text (a button's, a check box's), else the QLabel whose
buddy it is or the group box it sits in. ``spoken_name`` follows those
rules, and ``unnamed`` lists the controls a person could reach that would
be read as nothing but their kind ("button", "edit").

A name is never more than the screen shows: a title, a channel or a
programme in one is the one painted there, so private viewing reads out
nothing the picture does not."""
from __future__ import annotations

import re
from collections.abc import Sequence

from PyQt6.QtCore import (
    QEvent, QItemSelectionModel, QModelIndex, QObject, QPoint, QRectF, Qt, QTimer,
)
from PyQt6.QtGui import QColor, QContextMenuEvent, QKeyEvent, QPainter, QPen
from PyQt6.QtWidgets import (
    QAbstractButton, QAbstractItemView, QAbstractScrollArea, QAbstractSlider,
    QAbstractSpinBox, QApplication, QComboBox, QGroupBox, QLabel, QLineEdit, QListView, QMenu,
    QMenuBar, QPlainTextEdit, QScrollBar, QStyle, QTabBar, QTextEdit, QWidget,
)

from .theme import P

#: Kinds of control a person works with - each needs words of its own.
CONTROLS = (QAbstractButton, QLineEdit, QComboBox, QAbstractSlider, QAbstractSpinBox,
            QAbstractItemView, QTextEdit, QPlainTextEdit)

#: Qt's own pieces, which say what they are by their role: a scroll bar, a
#: menu, a tab bar (its tabs are named by their text).
_QT_OWN = (QScrollBar, QMenu, QMenuBar, QTabBar)


def _strip_amp(text: str) -> str:
    return text.replace("&&", "\0").replace("&", "").replace("\0", "&").strip()


def _words(text: str) -> str:
    """*text* if it says something: a glyph alone ("✕", "⚙", "●") is read
    out as its Unicode name, or not at all."""
    return text if any(ch.isalnum() for ch in text) else ""


def _buddy_words(w: QWidget) -> str:
    """The label Qt reads for *w*: a sibling QLabel whose buddy it is, or
    the title of the group box it sits in."""
    parent = w.parentWidget()
    if parent is None:
        return ""
    for o in parent.children():
        if isinstance(o, QLabel) and o.buddy() is w:
            return _strip_amp(o.text())
    if isinstance(parent, QGroupBox):
        return _strip_amp(parent.title())
    return ""


def spoken_name(w: QWidget) -> str:
    """The name a screen reader announces for *w*, as Qt works it out."""
    own = w.accessibleName().strip()
    if own:
        return _words(own)
    if isinstance(w, QAbstractButton):
        text = _words(_strip_amp(w.text()))
        if text:
            return text
    if w.isWindow():
        return _words(w.windowTitle().strip())
    return _words(_buddy_words(w))


def _inside_qt_own(w: QWidget) -> bool:
    """A part of a Qt control rather than a control of the app's: a line
    edit's clear button, a spin box's editor, a combo box's popup."""
    p = w.parentWidget()
    while p is not None:
        if isinstance(p, (QComboBox, QAbstractSpinBox, QLineEdit)):
            return True
        p = p.parentWidget()
    return False


def reachable(w: QWidget) -> bool:
    """A control a person can get to: one of the kinds above, or any widget
    Tab stops at. A scroll area that only holds controls is no stop of its
    own (``unfocused``)."""
    if isinstance(w, _QT_OWN) or w.objectName().startswith("qt_") or _inside_qt_own(w):
        return False
    if isinstance(w, CONTROLS):
        return True
    if w.focusProxy() is not None:
        return False        # its focus is another's (a view's viewport)
    return bool(w.focusPolicy() & Qt.FocusPolicy.TabFocus) and not isinstance(w, QLabel)


#: Controls whose middles are this near in height are on one line of a header.
LINE = 8

_LATER = "a11yWordsLater"


def words_later(w: QWidget) -> QWidget:
    """*w* gets its words as it is shown (an update's version, a decision's
    action, the device it is about) and is hidden until then: no name is
    asked of it while it is hidden - one shown without words still counts."""
    w.setProperty(_LATER, True)
    return w


def unnamed(root: QWidget, visible_only: bool = False) -> list[QWidget]:
    """Every control under *root* (and *root* itself) a screen reader would
    read without a name. *visible_only*: only those shown now."""
    out = []
    for w in [root, *root.findChildren(QWidget)]:
        if not reachable(w):
            continue
        if visible_only and not (w is root or w.isVisibleTo(root)):
            continue
        if w.property(_LATER) and w.isHidden():
            continue
        if not spoken_name(w):
            out.append(w)
    return out


def describe(w: QWidget) -> str:
    """*w* in a line for a test's message: its class, its tooltip, where it is."""
    parts, p = [], w
    while p is not None and len(parts) < 5:
        parts.append(f"{type(p).__name__}#{p.objectName()}" if p.objectName()
                     else type(p).__name__)
        p = p.parentWidget()
    tip = w.toolTip()[:40]
    return " < ".join(parts) + (f" (tooltip {tip!r})" if tip else "")


_KEY_AT_END = re.compile(r"\s*[(（][^()（）]*[)）]\s*$")


def without_key(text: str) -> str:
    """A tooltip's words without the key it ends in, "(Ctrl+B)": the name
    of the control (the key stays in the tooltip, read as its description)."""
    m = _KEY_AT_END.search(text)
    return (text[:m.start()] if m else text).strip()


def name_fields(holder: QWidget, words: str) -> None:
    """The fields under *holder* that have no name yet named *words* - the
    label a settings row shows beside them (a line edit, a number, a list
    of choices: Qt reads a field's label only from a buddy QLabel, which
    would also take the label's ``&`` as a mnemonic)."""
    if not words:
        return
    targets = [holder, *holder.findChildren(QWidget)]
    for w in targets:
        if isinstance(w, (QLineEdit, QComboBox, QAbstractSpinBox, QAbstractSlider,
                          QTextEdit, QPlainTextEdit, QAbstractItemView)) \
                and not _inside_qt_own(w) and not spoken_name(w):
            w.setAccessibleName(words)


class _CurrentShown(QObject):
    """Tab into a list makes its first row current but not chosen (Qt's
    own focus-in, "NoUpdate"): a list that paints only the chosen row then
    showed nothing where the keyboard was. The current row is chosen as the
    focus comes - what a click on it, or the arrows, would do."""

    def eventFilter(self, obj, event) -> bool:      # noqa: N802 - Qt hook
        if event.type() == QEvent.Type.FocusIn and isinstance(obj, QAbstractItemView) \
                and event.reason() in (Qt.FocusReason.TabFocusReason,
                                       Qt.FocusReason.BacktabFocusReason):
            QTimer.singleShot(0, lambda v=obj: _choose_current(v))
        return False


def _choose_current(view: QAbstractItemView) -> None:
    try:
        model, sel = view.model(), view.selectionModel()
        if model is None or sel is None or not view.hasFocus():
            return
        if view.selectionMode() not in (QAbstractItemView.SelectionMode.SingleSelection,
                                        QAbstractItemView.SelectionMode.ExtendedSelection):
            return
        idx = view.currentIndex()
        if idx.isValid() and not sel.hasSelection() \
                and model.flags(idx) & Qt.ItemFlag.ItemIsSelectable:
            sel.select(idx, QItemSelectionModel.SelectionFlag.ClearAndSelect
                       | QItemSelectionModel.SelectionFlag.Rows)
    except RuntimeError:            # the view gone meanwhile
        return


def show_current(view: QAbstractItemView) -> QAbstractItemView:
    """*view*'s current row chosen when the keyboard's focus comes into it
    with none chosen (``_CurrentShown``; the filter is the view's own child,
    gone with it)."""
    view.installEventFilter(_CurrentShown(view))
    return view


def keyboard_ring(painter, option) -> None:
    """The row the keyboard is on, ringed in the accent while its list has
    the focus - only once the keyboard moved it (Tab, an arrow: Qt's
    State_KeyboardFocusChange, which a click clears), so the look under a
    mouse stays as it was. A list styled ``outline: none`` drew no focus at
    all: a chosen row looked the same with the focus anywhere else."""
    st = option.state
    if not (st & QStyle.StateFlag.State_HasFocus and st & QStyle.StateFlag.State_KeyboardFocusChange):
        return
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor(P.get("accent", "#4C8DFF")), 2))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawRoundedRect(QRectF(option.rect).adjusted(1.5, 1.5, -1.5, -1.5), 6, 6)
    painter.restore()


def unfocused(area: QAbstractScrollArea) -> QAbstractScrollArea:
    """A scroll area whose content is all controls: Tab goes to them, not
    to an invisible stop on the area around them (it still scrolls to the
    one that has the focus)."""
    area.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    return area


def tab_stops(window: QWidget) -> list[QWidget]:
    """What Tab may stop at in *window*, shown now or not, in its focus
    chain's order - a group's choices not picked now among them: Qt takes
    Tab from those until they are."""
    out: list[QWidget] = []
    w = window.nextInFocusChain()
    for _ in range(20000):
        if w is None or w is window:
            break
        if (w.focusPolicy() != Qt.FocusPolicy.NoFocus and w.focusProxy() is None
                and QWidget.window(w) is window):
            out.append(w)
        w = w.nextInFocusChain()
    return out


def order_tabs(window: QWidget, panes: Sequence[QWidget | None], header: type[QWidget]) -> bool:
    """*window*'s focus chain put the way its columns read: *panes* one
    after another, and in each what a *header* holds first, line by line
    from where a line begins (the right one, right to left), then the rest
    in the order it has. A widget made later joins Qt's chain at its end
    wherever it is, so a page opened once came after the column beside it.
    What is in no pane stays after what it followed; what is hidden now has
    its place too, for when it shows. True when it moved."""
    stops = tab_stops(window)
    rtl = window.isRightToLeft()
    pane = -1
    keys: dict[QWidget, tuple[int, int, int, int]] = {}
    for w in stops:
        at, p, head = None, w.parentWidget(), None
        while p is not None and p is not window:
            if head is None and isinstance(p, header):
                head = p
            at = next((i for i, q in enumerate(panes) if p is q), None)
            if at is not None:
                break
            p = p.parentWidget()
        if at is not None:
            pane = at
        if head is None:
            keys[w] = (pane, 1, 0, 0)
        else:
            c = w.mapTo(head, w.rect().center())
            keys[w] = (pane, 0, c.y(), -c.x() if rtl else c.x())
    # Controls of one line, each of a height of its own: their middles near.
    lines: dict[int, int] = {}
    first = last = None
    for y in sorted({k[2] for k in keys.values() if not k[1]}):
        if last is None or y - last > LINE:
            first = y
        lines[y] = first
        last = y
    keys = {w: (p, rest, 0 if rest else lines[y], x) for w, (p, rest, y, x) in keys.items()}
    shown = [keys[w] for w in stops
             if w.isVisible() and w.focusPolicy() & Qt.FocusPolicy.TabFocus]
    if shown == sorted(shown):
        return False
    order = sorted(stops, key=keys.__getitem__)
    for a, b in zip(order, order[1:], strict=False):
        QWidget.setTabOrder(a, b)
    return True


def open_menu(window: QWidget) -> None:
    """Shift+F10: what the Menu key does, which many keyboards do not have."""
    w = QApplication.focusWidget()
    if w is None or QWidget.window(w) is not window:
        return
    press = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Menu, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(w, press)
    if press.isAccepted() or QApplication.activePopupWidget() is not None:
        return
    rect = w.inputMethodQuery(Qt.InputMethodQuery.ImCursorRectangle)
    at = (rect.toRect() if hasattr(rect, "toRect") else rect or w.rect()).center()
    where = w.viewport() if isinstance(w, QAbstractScrollArea) else w
    QApplication.sendEvent(where, QContextMenuEvent(
        QContextMenuEvent.Reason.Keyboard, at, where.mapToGlobal(at)))


def list_move(view: QListView, action, modifiers) -> QModelIndex | None:
    """Where a key goes in a list, where Qt's own answer is not what the
    person sees: Left and Right in a grid or a row laid out right to left -
    Qt takes them for the one before and the one after whatever the layout -,
    and Page Up and Page Down in a list a page shows a part of, made as tall
    as all it holds: Qt's page there is all of it. None: Qt's answer."""
    moves = QAbstractItemView.CursorAction
    if (action in (moves.MoveLeft, moves.MoveRight) and view.isRightToLeft()
            and view.flow() == QListView.Flow.LeftToRight):
        other = moves.MoveRight if action == moves.MoveLeft else moves.MoveLeft
        return QListView.moveCursor(view, other, modifiers)
    if action not in (moves.MovePageUp, moves.MovePageDown):
        return None
    model, cur = view.model(), view.currentIndex()
    page = view.viewport().visibleRegion().boundingRect().height()
    if model is None or not cur.isValid() or not 0 < page < view.viewport().height():
        return None
    n = model.rowCount()
    at = view.visualRect(cur)
    down = action == moves.MovePageDown
    first, last = model.index(0, cur.column()), model.index(n - 1, cur.column())
    step = max(at.height(), page - at.height()) * (1 if down else -1)
    y = max(view.visualRect(first).center().y(),
            min(view.visualRect(last).center().y(), at.center().y() + step))
    idx = view.indexAt(QPoint(at.center().x(), y))
    return idx if idx.isValid() else (last if down else first)
