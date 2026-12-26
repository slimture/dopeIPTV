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
from itertools import pairwise

from PyQt6 import sip
from PyQt6.QtCore import (
    QEvent, QItemSelectionModel, QModelIndex, QObject, QPoint, QRectF, Qt, QTimer,
)
from PyQt6.QtGui import QColor, QContextMenuEvent, QKeyEvent, QPainter, QPen, QWindow
from PyQt6.QtWidgets import (
    QAbstractButton, QAbstractItemView, QAbstractScrollArea, QAbstractSlider,
    QAbstractSpinBox, QApplication, QComboBox, QDialog, QGroupBox, QHeaderView, QLabel, QLineEdit,
    QListView, QMenu, QMenuBar, QPlainTextEdit, QPushButton, QScrollBar, QSplitter,
    QStackedWidget, QStyle, QTabBar, QTextEdit, QWidget,
)

from .theme import P, corner_radius, tinted

#: Kinds of control a person works with - each needs words of its own.
CONTROLS = (QAbstractButton, QLineEdit, QComboBox, QAbstractSlider, QAbstractSpinBox,
            QAbstractItemView, QTextEdit, QPlainTextEdit)

#: Qt's own pieces, which say what they are by their role: a scroll bar, a
#: menu, a tab bar and a list's headings (named by their text).
_QT_OWN = (QScrollBar, QMenu, QMenuBar, QTabBar, QHeaderView)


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


def stops_as_laid_out(root: QWidget) -> list[QWidget]:
    """The widgets under *root* that Tab stops at, in the order its layouts
    show them - whatever order they were made in, which is the one Qt goes
    by."""
    out: list[QWidget] = []
    seen: set[int] = set()

    def widget(w: QWidget | None) -> None:
        if w is None or id(w) in seen or w.isWindow() and w is not root:
            return
        seen.add(id(w))
        if w.focusPolicy() & Qt.FocusPolicy.TabFocus and w.focusProxy() is None:
            out.append(w)
        if isinstance(w, (QComboBox, QAbstractSpinBox, QLineEdit, QAbstractItemView)):
            return                      # its parts are Qt's
        items(w.layout())
        for child in w.children():      # what no layout holds: a scroll area's, a splitter's
            if isinstance(child, QWidget):
                widget(child)

    def items(lay) -> None:
        for i in range(lay.count() if lay is not None else 0):
            it = lay.itemAt(i)
            if it is not None:
                widget(it.widget())
                items(it.layout())

    widget(root)
    return out


def tab_order(*roots: QWidget) -> None:
    """Tab goes through *roots*, one after the other, as they are laid out."""
    for a, b in pairwise(w for root in roots for w in stops_as_laid_out(root)):
        QWidget.setTabOrder(a, b)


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


#: Set on a control that draws its own mark while it has the focus.
_OWN_MARK = "a11yOwnFocusMark"
#: Set on a panel that is no dialog and is served as one.
_RINGED = "a11yRinged"
#: On a dialog: whether the keyboard came last in it.
_BY_KEYS = "a11yByKeys"
#: The keys that take the focus somewhere, or move within a control.
_TAB = (Qt.Key.Key_Tab, Qt.Key.Key_Backtab)
_ARROWS = (Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Left, Qt.Key.Key_Right)
#: Written in: an arrow there moves the caret, no more.
_WRITTEN = (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox)


def ringed(w: QWidget) -> None:
    """*w* is a panel laid over a window that is worked through as a dialog
    is (the first-run guide): ``FocusRing`` serves it too."""
    w.setProperty(_RINGED, True)


def own_focus_mark(w: QWidget) -> None:
    """*w* draws its own mark while it has the focus: ``FocusRing`` leaves
    it alone."""
    w.setProperty(_OWN_MARK, True)


class _Ring(QWidget):
    """The ring itself: laid over the control's edge, never in the way of
    the pointer or the focus."""

    OUT = 3

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def paintEvent(self, _event) -> None:       # noqa: N802 - Qt hook
        bg = P.get("bg", "#000000")
        mark = tinted(P.get("accent", "#4C8DFF"), bg, 0.0, P.get("text", "#FFFFFF"), 3.3)[1]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(Qt.BrushStyle.NoBrush)
        r = QRectF(self.rect())
        # The accent, and a line of the page's colour inside it: seen on a
        # button filled with the accent too.
        for colour, width, inset in ((bg, 1.0, 2.5), (mark, 2.0, 1.0)):
            p.setPen(QPen(QColor(colour), width))
            radius = max(0.0, corner_radius(9) + self.OUT - inset)
            p.drawRoundedRect(r.adjusted(inset, inset, -inset, -inset), radius, radius)
        p.end()


class FocusRing(QObject):
    """A ring around the control the keyboard is on, in every dialog.

    Qt draws no focus on a button, a check box or a list once a style sheet
    styles it, and the app's styles them all: Tab went through a dialog and
    showed nothing. One ring for the whole app follows the focus from
    dialog to dialog; a control that draws its own mark is left alone
    (``own_focus_mark``).

    Only for the keyboard: shown by Tab or an arrow, gone at a press of the
    mouse, so the look under a mouse stays as it was. What came last is
    read off the dialog's own QWindow, which sees each key and press before
    any widget does - the main window, where the video plays, is listened to
    only while the focus is in a panel laid over it (``ringed``).

    There the style sheet rings a button that has the focus, whatever gave
    it: a click on one hands the focus back to where it was (``_hand_back``),
    or Settings and the bell stayed ringed until something else was clicked."""

    def __init__(self, app: QApplication) -> None:
        super().__init__(app)
        self._keys = False
        self._on: QWidget | None = None
        self._panel: QWidget | None = None
        self._heard: QWindow | None = None
        self._ring: _Ring | None = None
        app.focusChanged.connect(self._moved)

    def ring(self) -> QWidget | None:
        """The ring while it shows, else None."""
        r = self._ring
        return r if r is not None and not sip.isdeleted(r) and not r.isHidden() else None

    def _moved(self, _old, new) -> None:
        old, self._on = self._on, None
        if old is not None and not sip.isdeleted(old):
            old.removeEventFilter(self)
        panel = self._panel = self._panel_of(new)
        if panel is None and isinstance(new, QPushButton) and QApplication.mouseButtons():
            self._when_let_go(new, _old)
        # Qt's own window(), never the dialog's: many keep the main window
        # in an attribute of that name (the cast window, the reminders').
        self._listen(QWidget.window(panel).windowHandle() if panel is not None else None)
        if panel is not None:
            # What came last in this very dialog, else in the one it was
            # opened from.
            opener = self._panel_of(panel.parentWidget())
            by = panel.property(_BY_KEYS)
            if by is None and opener is not None:
                by = opener.property(_BY_KEYS)
            self._keys = bool(by)
            panel.setProperty(_BY_KEYS, self._keys)
            if new is not panel and not new.property(_OWN_MARK):
                self._on = new
                new.installEventFilter(self)
        self._place()

    def _when_let_go(self, button: QPushButton, was: QWidget | None) -> None:
        """``_hand_back`` once the mouse has let *button* go and its click is
        done - never before: Qt drops the press of a button that loses the
        focus while it is down, and then a click does nothing at all."""
        def let_go() -> None:
            button.released.disconnect(let_go)
            waiting.clear()
            QTimer.singleShot(0, lambda: self._hand_back(button, was))

        def not_pressed() -> None:
            # The focus came to it while the mouse was busy elsewhere.
            if waiting and not sip.isdeleted(button) and not button.isDown():
                button.released.disconnect(let_go)

        waiting = [True]
        button.released.connect(let_go)
        QTimer.singleShot(0, not_pressed)

    @staticmethod
    def _hand_back(button: QPushButton, was: QWidget | None) -> None:
        """The focus a click gave *button*, back to *was* - unless the click
        has taken it somewhere by now. Asked of the button's own window: a
        dialog the click opened may have the keyboard already."""
        if sip.isdeleted(button) or button.isDown() or button.window().focusWidget() is not button:
            return
        if (was is not None and not sip.isdeleted(was) and was.isVisible() and was.isEnabled()
                and QWidget.window(was) is button.window() and not isinstance(was, QPushButton)):
            was.setFocus(Qt.FocusReason.MouseFocusReason)
        else:
            button.clearFocus()

    @staticmethod
    def _panel_of(w: QWidget | None) -> QWidget | None:
        while w is not None and not isinstance(w, QDialog) and not w.property(_RINGED):
            w = w.parentWidget() if not w.isWindow() else None
        return w

    def _listen(self, handle: QWindow | None) -> None:
        """To this one window, and to no other any more."""
        old = self._heard
        if old is handle:
            return
        if old is not None and not sip.isdeleted(old):
            old.removeEventFilter(self)
        self._heard = handle
        if handle is not None:
            handle.installEventFilter(self)

    def eventFilter(self, obj, event) -> bool:      # noqa: N802 - Qt hook
        kind = event.type()
        if isinstance(obj, QWindow):
            if kind == QEvent.Type.KeyPress and (event.key() in _TAB or (
                    event.key() in _ARROWS and not isinstance(self._on, _WRITTEN))):
                self._by_keys(True)
            elif kind == QEvent.Type.MouseButtonPress:
                self._by_keys(False)
        elif obj is self._on and kind in (QEvent.Type.Move, QEvent.Type.Resize, QEvent.Type.Show,
                                          QEvent.Type.Hide, QEvent.Type.ParentChange):
            self._place()
        return False

    def _by_keys(self, on: bool) -> None:
        if on != self._keys:
            self._keys = on
            if self._panel is not None and not sip.isdeleted(self._panel):
                self._panel.setProperty(_BY_KEYS, on)
            self._place()

    def _place(self) -> None:
        w, ring = self._on, self._ring
        if ring is not None and sip.isdeleted(ring):
            ring = self._ring = None
        if not self._keys or w is None or sip.isdeleted(w) or w.isHidden():
            if ring is not None:
                ring.hide()
            return
        # Beside the control, so it scrolls and is cut off with it. A
        # splitter or a stack takes every child for a page of its own: there
        # it lies on the control.
        parent = w.parentWidget()
        if parent is None or isinstance(parent, (QSplitter, QStackedWidget)):
            parent, around = w, w.rect()
        else:
            out = _Ring.OUT
            around = w.geometry().adjusted(-out, -out, out, out).intersected(parent.rect())
        if ring is None:
            ring = self._ring = _Ring(parent)
        elif ring.parentWidget() is not parent:
            ring.setParent(parent)
        ring.setGeometry(around)
        ring.show()
        ring.raise_()
