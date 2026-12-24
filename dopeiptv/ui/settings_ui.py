"""Building blocks of the Settings window.

The window is a sidebar of pages (with a search box over it) beside the
page on show. A page is a column of sections; a section is a heading over a
surface of rows split by hairlines, each a label - with an optional line of
explanation under it - and its control on the right. One level of grouping,
drawn by colour alone: the surface has no frame, and the dropdowns and
buttons on it are filled, not outlined. Framed cards holding bordered fields
read as boxes inside boxes inside boxes; with no surface at all, the rows
ran together as floating text. Every page is built from these, so they all look the same and
line up the same, which the old row of ten tabs with ten different layouts
did not.

Nothing here knows about settings keys: mw_settings creates the controls,
reads them back on OK and only places them through these helpers.
"""

from __future__ import annotations

import html
import math
import re

import bisect
from collections.abc import Callable

from PyQt6 import sip
from PyQt6.QtCore import (
    QEvent, QLocale, QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QColor, QConicalGradient, QFont, QFontMetrics, QIcon, QKeyEvent, QKeySequence, QPainter,
    QPainterPath, QPaintEvent, QPen, QPixmap, QShortcut, QShowEvent,
)
from PyQt6.QtWidgets import (
    QAbstractButton, QAbstractSpinBox, QButtonGroup, QCheckBox, QFrame,
    QHBoxLayout, QLabel, QLayout, QLineEdit, QListWidget, QListWidgetItem,
    QPushButton, QScrollArea, QSizePolicy, QSlider, QSpacerItem, QSpinBox, QSplitter,
    QStackedWidget, QStyle, QStyleOptionViewItem,
    QStyledItemDelegate, QTabBar, QToolButton, QVBoxLayout, QWidget,
)

from ..core.log import log
from ..core.palette_match import fold as _fold
from ..core.palette_match import words as _words
from ..i18n import english_of, tr
from . import a11y, theme
from .theme import (
    P, THEMES, _luminance, _mix, corner_radius,
    resolve_accent, rounded,
)
from .widgets import as_label

#: Widest a page's content gets. A form stretched over a large window puts
#: the label and its control a screen apart.
PAGE_MAX_WIDTH = 760


class ToggleSwitch(QCheckBox):
    """An on/off switch. Still a QCheckBox - isChecked, setChecked and
    toggled work as before - drawn as a sliding knob, and without text:
    the row it sits in carries the label."""

    W, H = 40, 22

    def __init__(self, checked: bool = False, parent=None) -> None:
        super().__init__(parent)
        self.setChecked(checked)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(self.W, self.H)

    def sizeHint(self) -> QSize:
        return QSize(self.W, self.H)

    def hitButton(self, pos) -> bool:
        return self.rect().contains(pos)

    def paintEvent(self, _event) -> None:
        pr = QPainter(self)
        pr.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        on = self.isChecked()
        track = QColor(P["accent"] if on else P["scroll"])
        if not self.isEnabled():
            track.setAlphaF(0.45)
        r = QRectF(0.5, 0.5, self.W - 1.0, self.H - 1.0)
        pr.setPen(Qt.PenStyle.NoPen)
        pr.setBrush(track)
        pr.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        if self.hasFocus():
            ring = QPen(QColor(P["accent_hi"]))
            ring.setWidthF(1.5)
            pr.setPen(ring)
            pr.setBrush(Qt.BrushStyle.NoBrush)
            pr.drawRoundedRect(r, r.height() / 2, r.height() / 2)
            pr.setPen(Qt.PenStyle.NoPen)
        d = self.H - 6.0
        # The knob sits at the "on" end: right, or left when mirrored.
        right = on != self.isRightToLeft()
        x = self.W - d - 3.0 if right else 3.0
        pr.setBrush(QColor("#FFFFFF"))
        pr.drawEllipse(QRectF(x, 3.0, d, d))
        pr.end()


#: Explanations never cut: what a choice costs or gives away - another
#: connection, a login handed on, a stream others can read - is read before
#: it is made, not behind "More".
WHOLE = (
    "set_cast_keep_buffer_hint", "src_rec_more_hint", "src_tls_unchecked_hint", "srv_tuners_hint",
    "srv_web_hint", "strm_note", "nerd_share_hint", "nerd_src_home_hint", "nerd_tls_strict_hint",
    "nerd_low_latency_hint", "meta_hint_own", "meta_hint_builtin",
)
#: A shorter one is shown whole; what is behind "More" is worth the click.
HINT_LONG, HINT_FIRST, HINT_REST = 120, 25, 40
#: A sentence's end: after a word (never "e.g.", "t.ex."), a new one begins.
_SENTENCE = re.compile(r"(?<=\w\w\w[.!?])[ \n]+(?=[^\W\d_a-z]|[\"“„«])|(?<=[。！？])(?=.)|(?<=[।۔؟])[ \n]+")


def first_words(text: str) -> str:
    """A long explanation's beginning - its first sentence, or as many as
    say something -, or "" for one shown whole."""
    if len(text) <= HINT_LONG or any(tr(k) in text for k in WHOLE):
        return ""
    for m in _SENTENCE.finditer(text):
        rest = len(text) - m.end()
        if m.start() >= HINT_FIRST and rest >= HINT_REST and not text[m.end()].islower():
            return text[:m.start()]
    return ""


class Hint(QLabel):
    """A row's explanation, plain words: a long one its first sentence and
    "More" after it, which folds the rest out (``text()`` is the whole of
    it, as set - a screen reader hears it whole too)."""

    def __init__(self, text: str = "", size: int = 12) -> None:
        super().__init__()
        self._whole = ""
        self._open = self._found = False
        self.setWordWrap(True)
        self.setObjectName("SettingsHint")
        self.setStyleSheet(f"font-size:{size}px;")
        self.linkActivated.connect(lambda _to: self.unfold(not self._open))
        self.setText(text)

    def text(self) -> str:
        return self._whole

    def setText(self, text: str | None) -> None:
        self._whole = text or ""
        self._draw()

    def setTextFormat(self, _format: Qt.TextFormat) -> None:
        """Always the words as they are (a device's, a box's in them): the
        markup here is this class's own, around escaped words."""

    def folds(self) -> bool:
        return bool(first_words(self._whole))

    def unfold(self, on: bool) -> None:
        if on != self._open:
            self._open = on
            self._draw()

    def reveal(self, terms: list[str]) -> None:
        """Folded out while a search finds words behind "More"."""
        first = first_words(self._whole) if terms or self._found else ""
        found = bool(first and any(t in _fold(self._whole) and t not in _fold(first) for t in terms))
        if found != self._found:
            self._found = found
            self._draw()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        # The link's colour is the accent of the theme it was drawn in.
        if event.type() == QEvent.Type.PaletteChange and self.folds():
            self._draw()

    def _draw(self) -> None:
        first = first_words(self._whole)
        if not first:
            super().setTextFormat(Qt.TextFormat.PlainText)
            super().setText(self._whole)
            return
        out = self._open or self._found
        words = html.escape(self._whole if out else first).replace("\n", "<br>")
        link = html.escape(tr("sp_less" if out else "sp_more"))
        super().setTextFormat(Qt.TextFormat.RichText)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.LinksAccessibleByMouse
                                     | Qt.TextInteractionFlag.LinksAccessibleByKeyboard)
        self.setAccessibleName(self._whole)
        super().setText(f'{words} <a href="more" style="color:{theme.ACCENT};'
                        f' text-decoration:none">{link}</a>')


def _muted(text: str, size: int = 12) -> QLabel:
    return Hint(text, size)


#: Space above and below the content of a row.
ROW_PAD = 10


def set_shown(w: QWidget, on: bool) -> None:
    """*w* shown or hidden - touched only when that changes something. A
    row not hidden already shows with its page; setVisible(True) on it
    polishes it and lays it out there and then, which every search and
    every shown_if did again for every row of every page while the window
    was being built, most of them on pages never looked at."""
    if w.isHidden() == on:
        w.setVisible(on)


def findable(*texts: str) -> str:
    """What a row is found under: its texts and, in another language, the
    English each was translated from - folded as the command palette folds
    (case, accents and punctuation left out, words a space apart)."""
    parts = [t for t in texts if t]
    parts += [en for en in (english_of(t) for t in parts) if en]
    return _fold(" ".join(parts))


def all_found(terms: list[str], *where: str) -> bool:
    """Every one of *terms* (from palette_match.words) in one of *where*
    (each from findable)."""
    return all(any(t in w for w in where) for t in terms)


def _row_terms(page: str, label: str) -> tuple[str, ...]:
    """Local and technical words for the same control in both search views.

    Keep the translation whole so findable also includes its English source.
    Match a label on its own page, never a hint or the contents of a field.
    """
    if page == "audio":
        if label == tr("setting_hwdec"):
            return tr("set_terms_hwdec"), "GPU hwdec"
        if label == tr("setting_subtitles"):
            return tr("set_terms_subtitles"), "subs"
    elif page == "playback":
        if label == tr("setting_network_buffer"):
            return (tr("set_terms_buffer"),)
        if label == tr("setting_live_rewind"):
            return tr("set_terms_rewind"), "timeshift DVR"
    elif page == "multiview" and label == tr("mv_set_cells"):
        return (tr("set_terms_multiview"),)
    return ()


#: The room under a section on its page.
GAP = 4


class _RowLayout(QHBoxLayout):
    """Keep the field beside the label while the label still has room to read."""

    def minimumSize(self) -> QSize:
        size = super().minimumSize()
        if self.count() == 2:
            size.setWidth(max(self.itemAt(i).minimumSize().width() for i in (0, 1)))
        return size

    def setGeometry(self, rect: QRect) -> None:
        if self.count() == 2:
            label, field = self.itemAt(0), self.itemAt(1)
            words = max(label.minimumSize().width(), min(140, label.sizeHint().width()))
            stack = rect.width() < words + 16 + field.minimumSize().width()
            direction = self.Direction.TopToBottom if stack else self.Direction.LeftToRight
            if self.direction() != direction:
                self.setDirection(direction)
                self.setSpacing(6 if stack else 16)
        super().setGeometry(rect)


class SettingsCard(QFrame):
    """A section of a page: a surface a shade off the page, with a hairline
    between its rows. No frame - the colour groups it."""

    def __init__(self, page: "SettingsPage", bare: bool = False) -> None:
        super().__init__()
        # Bare: no surface of its own - what it holds has its own (tiles).
        self.setObjectName("SettingsBare" if bare else "SettingsCard")
        self._page = page
        self._bare = bare
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(0 if bare else 16, 0, 0 if bare else 16, 0)
        self._lay.setSpacing(0)
        self.rows: list[tuple[QWidget, str]] = []
        self._shown_if: dict[int, object] = {}
        self._needle, self._whole, self._context = "", False, ""
        #: The room under it on its page, none while it is hidden: a page of
        #: many sections hidden as things stand (Home server's) showed a gap
        #: of their rooms piled up.
        self.gap: QSpacerItem | None = None
        #: Whether its heading shows with it - always, unless told (Home
        #: server's own server, named only beside the server it is paired with).
        self.title_if: Callable[[], bool] | None = None
        self.section = 0
        self.caption: QWidget | None = None

    def setVisible(self, visible: bool) -> None:  # noqa: N802 - Qt's name
        super().setVisible(visible)
        gap = self.gap
        if gap is not None and gap.sizeHint().height() != (GAP if visible else 0):
            gap.changeSize(0, GAP if visible else 0, QSizePolicy.Policy.Minimum,
                           QSizePolicy.Policy.Fixed)
            lay = self._page._col
            lay.invalidate()

    def _add(self, w: QWidget, search: str) -> QWidget:
        if self.rows and not self._bare:
            line = QFrame()
            line.setObjectName("SettingsDivider")
            line.setFixedHeight(1)
            self._lay.addWidget(line)
            w.setProperty("_divider", line)
        self._lay.addWidget(w)
        self.rows.append((w, search))
        return w

    def row(self, label: str, control=None, hint: str = "",
            stretch_control: bool = False, search: str = "",
            below: QWidget | None = None, badge: QWidget | None = None) -> QWidget:
        """Label on the left (and its explanation under it), the control -
        a widget or a layout - on the right. *search* adds words the row is
        found under besides its label and hint. *below*: a line across the
        whole row under both (what a check of the setting found). *badge*:
        a small mark just before the control (a source's "Own" or
        "Shared")."""
        w = QWidget()
        w.setObjectName("SettingsRow")
        # A leading icon (e.g. the profile avatar) stays beside both lines.
        h = _RowLayout()
        h.setContentsMargins(0, 0, 0, 0)
        if below is None:
            outer = QHBoxLayout(w)
            outer.setContentsMargins(0, ROW_PAD, 0, ROW_PAD)
            outer.setSpacing(16)
            outer.addLayout(h)
        else:
            outer = QVBoxLayout(w)
            outer.setContentsMargins(0, ROW_PAD, 0, ROW_PAD)
            outer.setSpacing(6)
            outer.addLayout(h)
            outer.addWidget(below)
            a11y.name_fields(below, label)      # a field under the label (a list of addresses)
        w.below = below
        h.setSpacing(16)
        text = QVBoxLayout()
        text.setSpacing(2)
        name = QLabel(label)
        name.setTextFormat(Qt.TextFormat.PlainText)     # a cast device's, a source's name
        name.setWordWrap(True)
        name.setObjectName("SettingsLabel")
        text.addWidget(name)
        w.label = name
        w.hint_label = None
        if hint:
            w.hint_label = _muted(hint)
            text.addWidget(w.hint_label)
        if badge is not None:
            caption = QHBoxLayout()
            caption.setSpacing(16)
            caption.addLayout(text, 1)
            caption.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)
            h.addLayout(caption, 1)
        else:
            h.addLayout(text, 1)
        if isinstance(control, QLayout):
            holder = QWidget()
            control.setContentsMargins(0, 0, 0, 0)
            holder.setLayout(control)
            control = holder
        if control is not None:
            # A field is read by its row's label (a switch or a button has
            # its own words): ui/a11y.py.
            a11y.name_fields(control, label)
            # One column of controls down the card: the same width for all,
            # unless a control has a size of its own (a switch, a number, a
            # button - stretched to the column a button was a wide slab).
            fixed = control.minimumWidth() == control.maximumWidth()
            if not (stretch_control or fixed
                    or isinstance(control, (QCheckBox, QPushButton))):
                control.setMinimumWidth(max(control.minimumWidth(), 220))
                control.setMaximumWidth(max(control.minimumWidth(), 320))
                self._page.column.append(control)
            alignment = Qt.AlignmentFlag.AlignVCenter
            if not stretch_control:
                alignment |= Qt.AlignmentFlag.AlignLeading
            h.addWidget(control, 1 if stretch_control else 0, alignment)
        terms = _row_terms(getattr(self._page, "key", ""), label)
        return self._add(w, findable(label, hint, search, *terms))

    def toggle(self, label: str, checked: bool, hint: str = "",
               badge: QWidget | None = None) -> ToggleSwitch:
        sw = ToggleSwitch(checked)
        sw.setAccessibleName(label)
        self.row(label, sw, hint, badge=badge)
        return sw

    def widget(self, w: QWidget, search: str = "") -> QWidget:
        """Something that takes the card's whole width: a list, a button
        row, a status line."""
        holder = QWidget()
        v = QVBoxLayout(holder)
        v.setContentsMargins(0, 0 if self._bare else ROW_PAD, 0, 0 if self._bare else ROW_PAD)
        v.addWidget(w)
        title = self.property("_title")
        if isinstance(title, QLabel):
            a11y.name_fields(w, title.text())      # a list: the section's name
        return self._add(holder, findable(search))

    def layout_row(self, lay: QLayout, search: str = "") -> QWidget:
        """A full-width row of controls - buttons, mostly. Found by search
        under the texts on them."""
        holder = QWidget()
        lay.setContentsMargins(0, ROW_PAD, 0, ROW_PAD)
        holder.setLayout(lay)
        words = [search] + [w.text() for w in holder.findChildren(QWidget)
                            if hasattr(w, "text") and callable(w.text)
                            and isinstance(w.text(), str)]
        if getattr(self._page, "key", "") == "parental" and tr("pin_set_change") in words:
            words.append(tr("set_terms_pin"))
        return self._add(holder, findable(*words))

    def buttons(self, *buttons: QPushButton, trailing: QPushButton | None = None,
                search: str = "") -> QWidget:
        """A button row that wraps at the page edge, keeping search and tab order."""
        flow = _Flow(8, False)
        for button in buttons:
            flow.flow.addWidget(button)
        if trailing is not None:
            flow.flow.addWidget(trailing)
            flow.flow.trailing = trailing
        layout = QVBoxLayout()
        layout.addWidget(flow)
        return self.layout_row(layout, search)

    def note(self, text: str) -> QLabel:
        lbl = _muted(text)
        holder = QWidget()
        v = QVBoxLayout(holder)
        v.setContentsMargins(0, ROW_PAD, 0, ROW_PAD)
        v.addWidget(lbl)
        holder.hint_label = lbl
        self._add(holder, findable(text))
        return lbl

    def link(self, label: str, hint: str, target: str,
             on_click: Callable[[], None], badge: QWidget | None = None,
             search: str = "") -> QWidget:
        """A row that leads to settings kept on another page ("4 Nerd
        settings for stream and buffer", what they are, "Nerd › Player →"):
        one setting has one place, and the page beside it says where - or to
        a window of its own (About). *search* as for row()."""
        rtl = QLocale().textDirection() == Qt.LayoutDirection.RightToLeft
        btn = QPushButton(as_label(f"{target}  {'←' if rtl else '→'}"))
        btn.setAccessibleName(target)
        btn.setObjectName("SettingsLink")
        btn.setFlat(True)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.clicked.connect(lambda _c=False: on_click())
        w = self.row(label, btn, hint, search=f"{target} {search}", badge=badge)
        w.label.setObjectName("SettingsLinkLabel")
        w.link = btn
        return w

    def dependent_rows(self, main, rows, visible, changed) -> None:
        """Keep the controlling row reachable by its hidden settings' names.

        The card already knows the translated names, English and aliases.
        Search returns to the individual rows as soon as they are available.
        """
        words = dict(self.rows)
        collapsed = " ".join(words[row] for row in (main, *rows))
        for row in rows:
            row.search_fallback = main
            self.shown_if(row, visible)

        def update() -> None:
            self.set_search(main, words[main] if visible() else collapsed)
            self.refresh()

        changed.connect(update)
        update()

    def set_search(self, row: QWidget, text: str) -> None:
        """The words *row* is found under, from now on (a list whose
        entries change: the sources by name)."""
        self.rows = [(w, findable(text) if w is row else t) for w, t in self.rows]

    def shown_if(self, row: QWidget, predicate) -> None:
        """Show *row* only while *predicate()* holds (re-checked by
        refresh() and by every search)."""
        self._shown_if[id(row)] = predicate
        self.refresh()

    def refresh(self) -> None:
        self.apply_filter(self._needle, self._whole, self._context)

    def searching(self) -> bool:
        """Whether a search is narrowing the card's rows now: what folds
        rows away (an Advanced section) shows those it finds."""
        return bool(_words(self._needle)) and not self._whole

    def apply_filter(self, needle: str, whole: bool, context: str = "") -> bool:
        """Show the rows that match *needle* (all of them when *whole*):
        each of its words in the row's text or in *context* (its page's and
        section's names, from findable) - "subtitle size" finds Size under
        "How subtitles look". True when anything is left showing."""
        self._needle, self._whole, self._context = needle, whole, context
        terms = _words(needle)
        shown = False
        first = True
        for w, text in self.rows:
            hit = whole or not terms or all_found(terms, text, context)
            hint = getattr(w, "hint_label", None)
            if isinstance(hint, Hint):
                hint.reveal([] if whole else terms)
            cond = self._shown_if.get(id(w))
            if cond is not None and not cond():
                hit = False
            set_shown(w, hit)
            line = w.property("_divider")
            if line is not None:
                set_shown(line, hit and not first)
            if hit:
                first = False
                shown = True
        if not terms and self.section and not self._page.section_visible(self.section):
            shown = False
        set_shown(self, shown)
        title = self.property("_title")
        if title is not None:
            set_shown(title, shown and (self.title_if is None or bool(self.title_if())))
            if self.caption is not None:
                set_shown(self.caption, not title.isHidden())
        return shown


class _SectionTabs(QTabBar):
    """A page's sections. Its height is asked for again once it has its look:
    asked before, it was the plain tabs', too low for these."""

    def showEvent(self, e) -> None:                  # noqa: N802 - Qt's name
        super().showEvent(e)
        self.updateGeometry()

    def changeEvent(self, e) -> None:                # noqa: N802 - Qt's name
        super().changeEvent(e)
        if e.type() in (QEvent.Type.StyleChange, QEvent.Type.FontChange):
            self.updateGeometry()


class SettingsPage(QScrollArea):
    """One page: a title, a line saying what is on it, and its cards."""

    def __init__(self, key: str, title: str, subtitle: str = "",
                 nav_title: str = "") -> None:
        super().__init__()
        self.key = key
        self.title = title
        #: Its name in the sidebar, when the title does not fit there.
        self.nav_title = nav_title or title
        self.subtitle = subtitle
        self.tabs: QTabBar | None = None
        self._sections_on = True
        self._filter_text = ""
        #: How its sidebar icon is drawn (set by whoever adds the page).
        self.icon_kind = ""
        self.icon_base = None
        self.crumb: QPushButton | None = None
        #: The group the page is in, over its title while a search shows it
        #: among the other pages' rows (set by SettingsShell.arrange).
        self.group = ""
        self.path: QLabel | None = None
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        # Tab goes to its controls (and scrolls to the one it reaches).
        a11y.unfocused(self)
        self.setAccessibleName(title)
        body = QWidget()
        body.setObjectName("SettingsPageBody")
        outer = QHBoxLayout(body)
        outer.setContentsMargins(28, 22, 28, 22)
        col = QWidget()
        col.setMaximumWidth(PAGE_MAX_WIDTH)
        self._col = QVBoxLayout(col)
        self._col.setContentsMargins(0, 0, 0, 0)
        self._col.setSpacing(6)
        outer.addStretch(1)
        outer.addWidget(col, 100)
        outer.addStretch(1)
        head = QLabel(title)
        head.setTextFormat(Qt.TextFormat.PlainText)
        head.setObjectName("SettingsTitle")
        self.heading = head
        self._col.addWidget(head)
        self._subtitle = None
        if subtitle:
            self._subtitle = _muted(subtitle, 13)
            self._col.addWidget(self._subtitle)
        self._col.addSpacing(8)
        self._tail = QWidget()        # keeps the cards at the top
        self._col.addWidget(self._tail, 1)
        self.setWidget(body)
        #: What the page scrolls; the search view borrows it while a search
        #: shows rows from every page at once.
        self.body = body
        self.cards: list[SettingsCard] = []
        #: The controls in the column down the right of the cards.
        self.column: list[QWidget] = []
        # Indexing and search build rows without visiting their page.
        self.on_visit: Callable[[], None] | None = None
        self._builder: Callable[[], None] | None = None

    @property
    def built(self) -> bool:
        """Its cards are there: built already, or nothing to build."""
        return self._builder is None

    def set_builder(self, fn: Callable[[], None]) -> None:
        """*fn* fills the page the first time it is needed - shown, searched
        or indexed (SettingsShell.ensure_built) - not as the window opens.
        Pages given the same *fn* are filled by it together (Nerd's)."""
        self._builder = fn

    def sizeHint(self) -> QSize:                     # noqa: N802 - Qt's name
        # What QScrollArea asks for at most, 36 x 24 lines of text - what it
        # asks for any page longer than a few rows - without working out the
        # whole page first: the stack of pages asked every page for its size
        # as the window was shown, which laid out every row of every page,
        # most of them never looked at. A page is laid out when it shows.
        h = self.fontMetrics().height()
        return QSize(36 * h, 24 * h)

    def set_crumb(self, text: str, on_click: Callable[[], None]) -> QPushButton:
        """A way back above the title ("Nerd ›" on Nerd's own pages), in
        the colour of the group the page belongs to."""
        rtl = QLocale().textDirection() == Qt.LayoutDirection.RightToLeft
        btn = QPushButton(as_label(f"{text}  {'‹' if rtl else '›'}"))
        btn.setAccessibleName(text)
        btn.setObjectName("SettingsCrumb")
        btn.setFlat(True)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.clicked.connect(lambda _c=False: on_click())
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(btn)
        row.addStretch(1)
        self._col.insertLayout(0, row)
        self.crumb = btn
        return btn

    def set_path(self, group: str, colour: str | None = None) -> None:
        """The group over the title ("Watch ›"), shown while a search lists
        this page's rows with every other page's - where each was found."""
        self.group = group
        rtl = QLocale().textDirection() == Qt.LayoutDirection.RightToLeft
        if self.path is None:
            self.path = QLabel()
            self.path.setObjectName("SettingsPath")
            self.path.hide()
            self._col.insertWidget(0, self.path)
        self.path.setText(f"{group}  {'‹' if rtl else '›'}")
        self.path.setStyleSheet(f"color:{colour};" if colour else "")

    def show_path(self, on: bool) -> None:
        # A page with a crumb (Nerd's) says where it is already.
        if self.path is not None:
            self.path.setVisible(on and self.crumb is None)

    def sections(self, titles: list[str]) -> QTabBar:
        """Cards use section numbers starting at one. Zero is shared across tabs."""
        tabs = self.tabs = _SectionTabs()
        tabs.setObjectName("SettingsSections")
        tabs.setAccessibleName(self.title)
        tabs.setExpanding(False)
        tabs.setDrawBase(False)
        tabs.setUsesScrollButtons(True)
        tabs.setElideMode(Qt.TextElideMode.ElideNone)
        tabs.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        for title in titles:
            tabs.addTab(as_label(title))
        anchor = self._subtitle if self._subtitle is not None else self.heading
        self._col.insertWidget(self._col.indexOf(anchor) + 1, tabs)

        def select() -> None:
            self.apply_filter(self._filter_text)
            self.verticalScrollBar().setValue(0)

        tabs.currentChanged.connect(select)
        return tabs

    def active_section(self) -> int:
        return self.tabs.currentIndex() + 1 if self.tabs is not None and self._sections_on else 0

    def show_sections(self, on: bool) -> None:
        """Pages that depend on a role can hide their tabs until it is active."""
        if self._sections_on != on:
            self._sections_on = on
            self.apply_filter(self._filter_text)

    def select_section(self, section: int) -> None:
        if self.tabs is not None and 1 <= section <= self.tabs.count():
            self.tabs.setCurrentIndex(section - 1)

    def section_visible(self, section: int) -> bool:
        return not section or self.active_section() in (0, section)

    def section_title(self, section: int) -> str:
        if self.tabs is not None and 1 <= section <= self.tabs.count():
            return self.tabs.tabText(section - 1).replace("&&", "&")
        return ""

    def reveal_row(self, target: QWidget) -> QWidget:
        if self.tabs is not None:
            for card in self.cards:
                if card.section and (card is target or card.isAncestorOf(target)):
                    self.select_section(card.section)
                    break
        return target

    def card(self, title: str = "", bare: bool = False, *, section: int = 0,
             caption: QWidget | None = None) -> SettingsCard:
        """A section under *title*; *bare*, one without a surface of its
        own, for what has its own (Home server's tiles)."""
        at = self._col.indexOf(self._tail)
        c = SettingsCard(self, bare)
        c.section = section
        if title:
            # In the page's own type, not small capitals.
            head = QLabel(title)
            head.setTextFormat(Qt.TextFormat.PlainText)
            head.setObjectName("SettingsCardTitle")
            # A styled label indents its text by half an "x" unless told
            # not to, which set every heading off the rows under it.
            head.setIndent(0)
            if caption is None:
                self._col.insertWidget(at, head)
            else:
                c.caption = caption
                line = QHBoxLayout()
                head.setWordWrap(True)
                line.addWidget(head, 1)
                line.addWidget(caption)
                self._col.insertLayout(at, line)
            at += 1
            c.setProperty("_title", head)
        self._col.insertWidget(at, c)
        c.gap = QSpacerItem(0, GAP, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self._col.insertItem(at + 1, c.gap)
        self.cards.append(c)
        return c

    def apply_filter(self, needle: str) -> bool:
        """Show the rows *needle* finds - each of its words in a row, its
        section's heading or this page's name; every row when the page's
        name holds them all, every row of a section when its heading does
        ("trakt": its card on the Watch history page)."""
        terms = _words(needle)
        self._filter_text = needle
        own = findable(self.title, self.nav_title)
        whole = bool(terms) and all_found(terms, own)
        shown = False
        for c in self.cards:
            head = c.property("_title")
            context = own + (" " + findable(head.text()) if head is not None else "")
            if self.tabs is not None and c.section:
                context += " " + findable(self.section_title(c.section))
            all_of = whole or (bool(terms) and all_found(terms, context))
            if c.apply_filter(needle, all_of, context):
                shown = True
        if self.tabs is not None:
            set_shown(self.tabs, not needle and self._sections_on)
        if self._subtitle is not None:
            set_shown(self._subtitle, not needle
                      and (self.tabs is None or not self._sections_on))
        return shown or not needle


#: On a sidebar entry: the colour of the group it is in, for a group with a
#: colour of its own (Nerd's).
GROUP_ROLE = Qt.ItemDataRole.UserRole + 1


class _NavDelegate(QStyledItemDelegate):
    """The page picked in a group of its own colour (Nerd's) is tinted in
    that colour rather than the accent: one group to the eye, under its
    heading in the same colour. Each heading after the first has room
    above it and a hairline: the groups ran together, a heading read as
    one more row."""

    #: The hairline's distance from a heading's top.
    RULE_AT = 11

    def paint(self, painter, option, index) -> None:
        colour = index.data(GROUP_ROLE)
        if index.data(Qt.ItemDataRole.UserRole) is None:
            self._heading(painter, option, index, str(colour or P["muted"]))
            return
        if colour and option.state & QStyle.StateFlag.State_Selected:
            self._tinted(painter, option, index, str(colour))
        else:
            super().paint(painter, option, index)
        a11y.keyboard_ring(painter, option)

    def _heading(self, painter, option, index, colour: str) -> None:
        """The group's heading in its colour: the style sheet gives every
        heading (an item that cannot be picked) the muted colour, over the
        item's own."""
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        painter.save()
        if index.row() > 0:
            r = opt.rect
            painter.setPen(QColor(P["border"]))
            y = r.top() + self.RULE_AT
            painter.drawLine(r.left() + 13, y, r.right() - 13, y)
        painter.setFont(opt.font)
        painter.setPen(QColor(colour))
        align = QStyle.visualAlignment(opt.direction, Qt.AlignmentFlag.AlignLeft
                                       | Qt.AlignmentFlag.AlignBottom)
        # Where the style puts the others: its padding and its text margin.
        painter.drawText(opt.rect.adjusted(13, 0, -13, -4), int(align), opt.text)
        painter.restore()

    def _tinted(self, painter, option, index, colour: str) -> None:
        r = option.rect
        rtl = option.direction == Qt.LayoutDirection.RightToLeft

        def x(v: float) -> float:          # from the leading edge, either way round
            return r.right() + 1 - v if rtl else r.left() + v
        col = QColor(colour)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        left, right = x(0), x(r.width())
        pill = QRectF(min(left, right), r.top() + 1, abs(right - left), r.height() - 2)
        painter.setPen(Qt.PenStyle.NoPen)
        fill = QColor(col)
        fill.setAlphaF(0.2)
        painter.setBrush(fill)
        painter.drawRoundedRect(pill, 8, 8)
        icon = index.data(Qt.ItemDataRole.DecorationRole)
        size = 18
        lead = 12                          # in line with the untinted rows
        ix = x(lead + (size if rtl else 0))
        if isinstance(icon, QIcon):
            icon.paint(painter, QRect(int(ix), int(r.center().y() - size / 2 + 1), size, size))
        font = QFont(option.font)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.setPen(col)
        t0, t1 = x(lead + size + 7), x(r.width() - 8)
        text_rect = QRectF(min(t0, t1), r.top(), abs(t1 - t0), r.height())
        text = QFontMetrics(font).elidedText(str(index.data(Qt.ItemDataRole.DisplayRole) or ""),
                                             Qt.TextElideMode.ElideRight, int(text_rect.width()))
        align = Qt.AlignmentFlag.AlignVCenter | (Qt.AlignmentFlag.AlignRight if rtl
                                                 else Qt.AlignmentFlag.AlignLeft)
        painter.drawText(text_rect, int(align), text)
        painter.restore()


class SettingsNav(QListWidget):
    """The sidebar: the pages under their groups' headings, each with its
    icon. A heading cannot be picked; the arrow keys step over it."""

    page_chosen = pyqtSignal(int)

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("SettingsNav")
        self.setIconSize(QSize(18, 18))
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.setMouseTracking(True)
        self.delegate = _NavDelegate(self)
        self.setItemDelegate(self.delegate)
        self.currentRowChanged.connect(self.page_chosen.emit)


class _SideSplit(QSplitter):
    """The settings' splitter: a sidebar that gave way in a narrow window
    is as wide as it was asked to be again as soon as there is room
    (``wanted`` is the saved width, even while the side gives way)."""

    def __init__(self) -> None:
        super().__init__(Qt.Orientation.Horizontal)
        self.wanted = 0

    def fit_side(self) -> None:
        side = self.widget(0)
        if side is None or self.wanted <= 0:
            return
        width = min(self.wanted, side.maximumWidth())
        if self.sizes()[0] != width:
            self.setSizes([width, max(1, self.width() - self.handleWidth() - width)])

    def resizeEvent(self, event: object) -> None:
        side = self.widget(0)
        if side is not None:
            room = self.width() - self.handleWidth() - SettingsShell.PAGE_LEAST
            side.setMaximumWidth(max(side.minimumWidth(), min(SettingsShell.SIDE_MAX, room)))
        super().resizeEvent(event)
        self.fit_side()


class _SettingsSearch(QLineEdit):
    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            # Do not let the dialog's default button handle the same key.
            self.returnPressed.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class SettingsShell(QWidget):
    """Search + sidebar on the left, the pages on the right. The sidebar is
    dragged wider or narrower by its edge (``side_moved`` says how wide)."""

    #: The sidebar's width as it opens, and how narrow and wide it is let be.
    SIDE_W, SIDE_MIN, SIDE_MAX = 232, 180, 420
    #: The sidebar yields before the page does. On a smaller desktop,
    #: controls can move under their labels once the sidebar is at its least.
    PAGE_LEAST = 560
    side_moved = pyqtSignal(int)

    def __init__(self, search_placeholder: str, no_match: str) -> None:
        super().__init__()
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        self.split = _SideSplit()
        self.split.setObjectName("SettingsSplit")
        self.split.setChildrenCollapsible(False)
        self.split.setHandleWidth(5)
        h.addWidget(self.split)
        side = QFrame()
        side.setObjectName("SettingsSide")
        sv = QVBoxLayout(side)
        sv.setContentsMargins(12, 14, 12, 12)
        sv.setSpacing(10)
        self.search = _SettingsSearch()
        self.search.setObjectName("SettingsSearch")
        self.search.setPlaceholderText(search_placeholder)
        self.search.setAccessibleName(search_placeholder)
        self.search.setClearButtonEnabled(True)
        sv.addWidget(self.search)
        self.nav = SettingsNav()
        sv.addWidget(self.nav, 1)
        side.setMinimumWidth(self.SIDE_MIN)
        side.setMaximumWidth(self.SIDE_MAX)
        self.side = side
        self.split.addWidget(side)
        self.stack = QStackedWidget()
        self.stack.setObjectName("SettingsPages")
        self.stack.setMinimumWidth(300)
        self.split.addWidget(self.stack)
        self.split.setStretchFactor(0, 0)
        self.split.setStretchFactor(1, 1)
        self.set_side_width(self.SIDE_W)
        self.split.splitterMoved.connect(self._side_dragged)
        self._none = QLabel(no_match)
        self._none.setObjectName("SettingsHint")
        self._none.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.stack.addWidget(self._none)
        # A search shows what it finds on every page in one scrolling view,
        # each page's rows under its title, instead of one page at a time.
        self.results = QScrollArea()
        self.results.setObjectName("SettingsResults")
        a11y.unfocused(self.results)
        self.results.setWidgetResizable(True)
        self.results.setFrameShape(QFrame.Shape.NoFrame)
        rbody = QWidget()
        rbody.setObjectName("SettingsResultsBody")
        self._results_col = QVBoxLayout(rbody)
        self._results_col.setContentsMargins(0, 0, 0, 0)
        self._results_col.setSpacing(0)
        self._results_col.addStretch(1)
        self.results.setWidget(rbody)
        self.stack.addWidget(self.results)
        self._searching = False
        # Pages that are not shown at all (Nerd's, until it is turned on):
        # left out of the sidebar and of every search.
        self._off: set[str] = set()
        self.pages: list[SettingsPage] = []
        self._items: dict[str, QListWidgetItem] = {}
        self._sections: list[tuple[QListWidgetItem, list[QListWidgetItem]]] = []
        #: Pages shown only while their group is on: group -> its pages.
        self._gated: dict[str, list[str]] = {}
        #: Fold out with a short stagger (off in tests that count at once).
        self.animate = True
        #: The group just turned on, scrolled into sight as it comes out.
        self._into_view: str | None = None
        self._into_view_steps = 0
        self._into_view_timer = QTimer(self)
        self._into_view_timer.setSingleShot(True)
        self._into_view_timer.timeout.connect(self._bring_into_view)
        self._aligned = False
        # A row asked for from outside (the command palette): scrolled to
        # once the window is up, lit for a moment.
        self._found: QWidget | None = None
        self._found_scroll = QTimer(self)
        self._found_scroll.setSingleShot(True)
        self._found_scroll.timeout.connect(self._scroll_to_found)
        self._found_off = QTimer(self)
        self._found_off.setSingleShot(True)
        self._found_off.timeout.connect(self._unlight_found)
        #: A page below a page (a source's own, under Sources), shown in its
        #: place while open: see open_sub.
        self.sub: QWidget | None = None
        #: Told of each page as it is built (open_settings: the wheel guard
        #: and the change hookups for its controls).
        self.page_built: Callable[[SettingsPage], None] | None = None
        # Pages are built as they show once the window is put together
        # (ready()): until then the page it opens on may still change.
        self._live = False
        # Pages being built (a count: a build can start one more), and a
        # filter asked for meanwhile, run once they are (_settle).
        self._building = 0
        self._filtering = False
        self._align_pending = False
        self._refilter = False
        self.nav.page_chosen.connect(self._show)
        self._section_scroll = QTimer(self)
        self._section_scroll.setSingleShot(True)
        self._section_scroll.timeout.connect(self._scroll_to_section)
        self._before_search: str | None = None
        self._focus_requested = False
        self._prepare = QTimer(self)
        self._prepare.setSingleShot(True)
        self._prepare.timeout.connect(self._prepare_search)
        self._escape = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        self._escape.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._escape.setEnabled(False)
        self._escape.activated.connect(self._clear_search)
        self.search.textChanged.connect(self._query_changed)
        self.search.returnPressed.connect(self._focus_result)
        self.stack.currentChanged.connect(self._stack_changed)

    def showEvent(self, event) -> None:
        # Measured on show, not as the rows are built: a size hint is only
        # right once the style sheet has been applied.
        if not self._aligned:
            self._aligned = True
            self.align_column()
        super().showEvent(event)

    def align_column(self) -> None:
        """One width for the column of controls on every page: the widest
        control's, within the column's bounds. Each control used to take the
        width of its own text, so a long entry ("Default (provider order)")
        stuck out past the dropdowns above it. Only the minimum is set: a
        control whose text grows later widens instead of being cut off.
        A card made again (Profiles when one is removed, Nerd's lists, a
        source's page) deletes its old rows, their controls with them: those
        leave the column here, never measured."""
        for p in self.pages:
            p.column = [c for c in p.column if not sip.isdeleted(c)]
        align_controls([c for p in self.pages for c in p.column])

    def add_page(self, page: SettingsPage, icon: QIcon) -> SettingsPage:
        self.pages.append(page)
        self.stack.addWidget(page)
        item = QListWidgetItem(icon, page.nav_title)
        item.setData(Qt.ItemDataRole.UserRole, page.key)
        # 32 px, not 36: with the group headings, the pages at 36 no longer
        # fitted the sidebar of a window of the default height.
        item.setSizeHint(QSize(0, 32))
        self.nav.addItem(item)
        self._items[page.key] = item
        return page

    # -- pages built as they are needed ------------------------------------------
    # Every page built as the window opened was some 2300 widgets, each
    # polished as it showed and before the window answered the compositor:
    # on GNOME the pointer spun (its activation token waits for that) and
    # the video beside it stood still. Now the page it opens on is built,
    # every other the first time it shows, a search reaches it or the
    # command palette's index asks for it.

    def ready(self) -> None:
        """The window is put together: the page on show is built now, and
        from now on every page as it is shown."""
        self._live = True
        page = self.stack.currentWidget()
        if isinstance(page, SettingsPage):
            self._visit(page)

    def _visit(self, page: SettingsPage) -> None:
        self.ensure_built(page)
        callback, page.on_visit = page.on_visit, None
        if callback is not None:
            callback()

    def ensure_built(self, page: SettingsPage) -> None:
        """*page* filled if it is not yet - with the pages that share its
        builder - told to ``page_built`` and filtered as the search says."""
        fn = page._builder
        if fn is None:
            return
        together = [p for p in self.pages if p._builder is fn]
        for p in together:
            p._builder = None
        self._building += 1
        try:
            fn()
        except Exception:
            # A page that fails shows what it has; the rest of Settings works.
            log.exception("settings: page %s not built", page.key)
        finally:
            self._building -= 1
        needle = " ".join(self.search.text().split()).casefold()
        for p in together:
            if self.page_built is not None:
                self.page_built(p)
            if not self._filtering:
                p.apply_filter(needle)
        if self._aligned:
            if self._filtering:
                self._align_pending = True
            else:
                self.align_column()          # one width down every page built so far
        self._settle()

    def build_all(self, include_off: bool = True) -> None:
        """Every page built now: for a search (the pages it reaches), the
        command palette's index and tests. *include_off*: the pages left
        out (Nerd's while it is off) too."""
        self._building += 1
        try:
            for page in list(self.pages):
                if include_off or page.key not in self._off:
                    self.ensure_built(page)
        finally:
            self._building -= 1
        self._settle()

    def _settle(self) -> None:
        """The filter a builder asked for (Nerd's turns its pages on or
        off), run once, when every page being built is: run in the middle
        of a build, a search laid out its whole view once more, half built."""
        if self._building or self._filtering or not self._refilter:
            return
        self._refilter = False
        self._filter(self.search.text())

    def complete(self) -> bool:
        """Every page is built."""
        return all(p.built for p in self.pages)

    def set_gated(self, group: str, keys: list[str]) -> None:
        """*keys* are shown only while *group* is on (set_group_enabled):
        Nerd's pages, while Nerd is."""
        self._gated[group] = [k for k in keys if k in self._items]

    def set_group_enabled(self, group: str, on: bool) -> None:
        """Show or leave out every gated page of *group* at once. Turned on,
        they come out one after another and the sidebar scrolls them into
        sight: at the foot of a long sidebar they came out below its edge,
        and nothing showed that anything had happened."""
        keys = self._gated.get(group, [])
        was = [k for k in keys if k not in self._off]
        for k in keys:
            if on:
                self._off.discard(k)
            else:
                self._off.add(k)
        turned_on = bool(on and keys and not was)
        if not on and self._into_view == group:
            self._into_view_timer.stop()
            self._into_view = None
        self._filter(self.search.text())
        if not turned_on or self._searching:
            return
        self._into_view = group
        self._into_view_steps = 0
        if not self.animate:
            self._into_view_timer.start(0)
            return
        shown = [self._items[k] for k in keys if not self._items[k].isHidden()]
        for it in shown:
            it.setHidden(True)

        def reveal(i: int) -> None:
            if self._gone():
                return
            for it in shown[:i + 1]:
                if sip.isdeleted(it):
                    continue
                key = it.data(Qt.ItemDataRole.UserRole)
                if key not in self._off and not self._searching:
                    it.setHidden(False)
        for i in range(len(shown)):
            QTimer.singleShot(35 * (i + 1), lambda i=i: reveal(i))
        # Each page as it comes out, so the list follows it.
        self._into_view_steps = len(shown)
        self._into_view_timer.start(35)

    def _section_of(self, key: str) -> tuple[QListWidgetItem, list[QListWidgetItem]] | None:
        item = self._items.get(key)
        return next((s for s in self._sections if item in s[1]), None)

    def _bring_into_view(self) -> None:
        """Scroll the sidebar so the group being turned on is in sight: its
        last page showing at least, and its heading too when the whole group
        fits. Steps along with the pages coming out (one every 35 ms), then
        once more after the last."""
        group = self._into_view
        if self._into_view_steps > 0:
            self._into_view_steps -= 1
            self._into_view_timer.start(35)
        else:
            self._into_view = None
        keys = self._gated.get(group or "", [])
        section = self._section_of(keys[0]) if keys else None
        if group is None or section is None or self._searching:
            return
        head, items = section
        rows = [it for it in [head, *items] if not it.isHidden()]
        if len(rows) < 2:
            return
        nav = self.nav
        top = nav.visualItemRect(rows[0]).top()
        bottom = nav.visualItemRect(rows[-1]).bottom()
        height = nav.viewport().height()
        if height <= 0:
            return
        if bottom - top < height and top < 0:
            delta = top
        else:
            delta = max(0, bottom + 1 - height)
        if delta:
            bar = nav.verticalScrollBar()
            bar.setValue(bar.value() + delta)

    def _gone(self) -> bool:
        """Settings closed while its pages were still coming out: the
        staggered steps still to come find the sidebar and its rows gone."""
        return sip.isdeleted(self) or sip.isdeleted(self.nav)

    def arrange(self, sections: list[tuple]) -> None:
        """Put the sidebar in this order, under these headings: (heading,
        [page keys]) - or (heading, [page keys], colour) for a group in a
        colour of its own. The pages are built in whatever order their code
        needs; this is the order a person reads them in. A page left out
        keeps its place at the end, so a new page can never go missing."""
        self.nav.blockSignals(True)
        while self.nav.count():
            self.nav.takeItem(0)
        self._sections = []
        placed: set[str] = set()
        pages = {p.key: p for p in self.pages}
        for heading, keys, *rest in sections:
            colour = rest[0] if rest else None
            items = [self._items[k] for k in keys if k in self._items]
            if not items:
                continue
            head = QListWidgetItem(QLocale().toUpper(heading))
            head.setFlags(Qt.ItemFlag.NoItemFlags)
            # Room above every heading but the first, its hairline in it.
            head.setSizeHint(QSize(0, 40 if self._sections else 20))
            f = head.font()
            f.setPointSizeF(max(7.0, f.pointSizeF() * 0.8))
            f.setBold(True)
            head.setFont(f)
            head.setForeground(QColor(colour or P["muted"]))
            head.setData(GROUP_ROLE, colour)
            head.setTextAlignment(Qt.AlignmentFlag.AlignLeft
                                  | Qt.AlignmentFlag.AlignBottom)
            self.nav.addItem(head)
            for it in items:
                it.setData(GROUP_ROLE, colour)
                self.nav.addItem(it)
            for k in keys:
                if k in pages:
                    pages[k].set_path(heading, colour)
            self._sections.append((head, items))
            placed.update(keys)
        for p in self.pages:
            if p.key not in placed:
                self.nav.addItem(self._items[p.key])
        self.nav.blockSignals(False)
        # Items taken out and put back are shown again: a page left out
        # (Nerd's, while it is off) stays out.
        self._filter(self.search.text())

    def open_sub(self, widget: QWidget, under: str) -> None:
        """Show *widget* in place of the page *under*, which stays picked in
        the sidebar. Showing anything else - another page, a search - closes
        it: its leave() runs, then it goes."""
        self.close_sub()
        if self.search.text():
            self.search.clear()
        self.show_page(under)
        self.sub = widget
        self.stack.addWidget(widget)
        self.stack.setCurrentWidget(widget)

    def close_sub(self) -> None:
        w, self.sub = self.sub, None
        if w is None or sip.isdeleted(w):
            return
        leave = getattr(w, "leave", None)
        if leave is not None:
            leave()
        if not sip.isdeleted(self.stack):
            self.stack.removeWidget(w)
        w.deleteLater()

    def leave_sub(self) -> None:
        """Back from the page below to the page it is under."""
        if self.sub is not None:
            self.stack.setCurrentWidget(self._page_at(self.nav.currentRow()) or self._none)

    def _stack_changed(self, _index: int) -> None:
        cur = self.stack.currentWidget()
        if self._live and isinstance(cur, SettingsPage):
            self._visit(cur)       # shown some other way than _show
        if self.sub is not None and cur is not self.sub:
            self.close_sub()

    def _page_at(self, row: int) -> SettingsPage | None:
        item = self.nav.item(row)
        key = item.data(Qt.ItemDataRole.UserRole) if item else None
        return next((p for p in self.pages if p.key == key), None)

    def _show(self, row: int) -> None:
        page = self._page_at(row)
        if page is None:
            return
        if self._searching:
            # A page picked while searching: its part of the results.
            self._section_scroll.start(0)
        else:
            if self._live:
                self._visit(page)  # before it shows: no empty frame
            self.stack.setCurrentWidget(page)

    def _scroll_to_section(self) -> None:
        page = self._page_at(self.nav.currentRow())
        if self._searching and page is not None and not page.body.isHidden():
            self.results.verticalScrollBar().setValue(page.body.y())

    def _ordered_pages(self) -> list[SettingsPage]:
        pages = [self._page_at(i) for i in range(self.nav.count())]
        return [p for p in pages if p is not None]

    def _enter_search(self) -> None:
        self._searching = True
        at = 0
        for page in self._ordered_pages():
            hit = not self._items[page.key].isHidden()
            # Reparenting a whole page repolishes all its controls. Borrow
            # only pages with hits, keeping their order as the query changes.
            if page.widget() is not None:
                if not hit:
                    continue
                self._results_col.insertWidget(at, page.takeWidget())
                page.show_path(True)
            set_shown(page.body, hit)
            at += 1

    def _leave_search(self) -> None:
        if not self._searching:
            return
        self._searching = False
        for page in self.pages:
            if page.widget() is not None:
                continue
            self._results_col.removeWidget(page.body)
            page.setWidget(page.body)
            page.body.show()
            page.show_path(False)

    def side_width(self) -> int:
        sizes = self.split.sizes()
        return sizes[0] if sizes and sizes[0] > 0 else self.side.width()

    def set_side_width(self, width: int) -> None:
        """The sidebar *width* pixels wide, within SIDE_MIN..SIDE_MAX; the
        pages take the rest. In a window too narrow for it beside a page it
        gives way, and is that wide again once the window is."""
        w = max(self.SIDE_MIN, min(self.SIDE_MAX, int(width)))
        self.split.wanted = w
        self.split.fit_side()

    def _side_dragged(self, *_args: object) -> None:
        width = self.side_width()
        self.split.wanted = width
        self.side_moved.emit(width)

    def show_page(self, key: str | None) -> None:
        item = self._items.get(key or "")
        if item is not None and not item.isHidden():
            self.nav.setCurrentItem(item)
            return
        for i in range(self.nav.count()):
            if self._page_at(i) is not None and not self.nav.item(i).isHidden():
                self.nav.setCurrentRow(i)
                return

    def follow_link(self, key: str, section: int = 0) -> bool:
        """A link opens its destination. The sidebar stays within results.

        Check access before clearing a search. Restore directly to the
        destination so no unrelated page's on_visit runs on the way.
        """
        if self._gone() or key in self._off or key not in self._items:
            return False
        if self.search.text():
            self._before_search = key
            self.search.clear()
        else:
            item = self._items[key]
            if item.isHidden():  # a permitted page still unfolding in the sidebar
                item.setHidden(False)
            self.nav.setCurrentItem(item)
        current = self.stack.currentWidget()
        if not isinstance(current, SettingsPage) or current.key != key:
            return False
        if section:
            current.select_section(section)
            current.verticalScrollBar().setValue(0)
        return True

    def current_key(self) -> str | None:
        page = self._page_at(self.nav.currentRow())
        return page.key if page is not None else None

    def return_key(self) -> str | None:
        """Reopen on the last page visited, even if a search was left open."""
        return self._before_search or self.current_key()

    def _clear_search(self) -> None:
        self.search.clear()
        self.search.setFocus()

    def _query_changed(self, text: str) -> None:
        self._escape.setEnabled(bool(text))
        self._focus_requested = False
        self._prepare.stop()
        if text.strip() and self.search.isModified() and self.isVisible():
            # A burst of typing should lay out only the final set of hits.
            self._prepare.start(100)
        else:
            self._filter(text)

    def _prepare_search(self) -> None:
        if not self.isVisible():
            return
        # Build at most one lazy group per turn. Leave the current page
        # intact until we can filter all the rows in a single pass.
        for page in self.pages:
            if not page.built and page.key not in self._off:
                self._filtering = True
                try:
                    self.ensure_built(page)
                finally:
                    self._filtering = False
                self._prepare.start(1)
                return
        self._filter(self.search.text())
        if self._focus_requested and self.search.hasFocus():
            self._focus_result()

    def _focus_result(self) -> None:
        if self._prepare.isActive():
            self._focus_requested = True
            return
        hits = self.search_hits()
        if not hits:
            return
        self.nav.setCurrentItem(self._items[hits[0]])
        page = self._page_at(self.nav.currentRow())
        if page is None:
            return
        for ci, card in enumerate(page.cards):
            for ri, (row, _) in enumerate(card.rows):
                if not row.isVisibleTo(self.results):
                    continue
                for control in [row, *row.findChildren(QWidget)]:
                    if (control.isVisibleTo(row) and control.isEnabled()
                            and control.focusPolicy() & Qt.FocusPolicy.TabFocus):
                        # Enter takes a match on a tab to its normal home.
                        # Focusing a control must never activate it.
                        if card.section and page.active_section():
                            if not self.highlight(page.key, ci, ri):
                                return
                        control.setFocus(Qt.FocusReason.TabFocusReason)
                        return
        self.nav.setFocus()

    def _filter(self, text: str) -> None:
        if self._building:
            self._refilter = True        # once the pages being built are
            return
        needle = " ".join(text.split()).casefold()
        if not needle:
            self._leave_search()
        else:
            if self._before_search is None:
                self._before_search = self.current_key()
            # A search reaches every page: those not built yet are built
            # now, once a visit (the pages left out are not searched).
            self._filtering = True
            try:
                self.build_all(include_off=False)
            finally:
                self._filtering = False
        if self._align_pending:
            self._align_pending = False
            self.align_column()
        self._refilter = False           # this is the filter asked for
        first = None
        for page in self.pages:
            hit = page.key not in self._off and page.apply_filter(needle)
            self._items[page.key].setHidden(not hit)
        # A heading goes with the last of its pages.
        for head, items in self._sections:
            head.setHidden(all(it.isHidden() for it in items))
        self.nav.viewport().update()
        for i in range(self.nav.count()):
            if self._page_at(i) is not None and not self.nav.item(i).isHidden():
                first = i
                break
        row = self.nav.currentRow()
        if not needle:
            if self._before_search is not None:
                key, self._before_search = self._before_search, None
                self.show_page(key)
                if self.nav.currentRow() == row:
                    self._show(row)
            elif row < 0 or self.nav.item(row).isHidden():
                self.nav.setCurrentRow(first if first is not None else -1)
            elif self.sub is None:      # a page below stays open
                self._show(row)
            return
        if first is None:
            self._leave_search()
            self.nav.setCurrentRow(-1)
            self.stack.setCurrentWidget(self._none)
            return
        self._enter_search()
        self.stack.setCurrentWidget(self.results)
        if row < 0 or self.nav.item(row).isHidden():
            self.nav.blockSignals(True)
            self.nav.setCurrentRow(first)
            self.nav.blockSignals(False)
        self.results.verticalScrollBar().setValue(0)

    def search_hits(self) -> list[str]:
        """The keys of the pages the search view shows, in order."""
        if not self._searching or self.stack.currentWidget() is not self.results:
            return []
        return [p.key for p in self._ordered_pages() if p.widget() is None and not p.body.isHidden()]

    def index(self) -> list[dict]:
        """Every row the search reaches, for the command palette: its page,
        where it is ("Playback › Behaviour"), its name, the words it is found
        under, its explanation, whether it is Nerd's (``nerd``) and shown only
        while Nerd is on (``gated``), and its place (``card``, ``row``). A
        row that only leads to another page is left out."""
        gated = {k for keys in self._gated.values() for k in keys}
        nerd_keys = set(gated)
        for keys in self._gated.values():
            section = self._section_of(keys[0]) if keys else None
            if section is not None:
                nerd_keys.update(it.data(Qt.ItemDataRole.UserRole) for it in section[1])
        out: list[dict] = []
        seen: set[tuple[str, int, str]] = set()
        for page in self._ordered_pages() or self.pages:
            group = page.group or page.title
            for ci, card in enumerate(page.cards):
                head = card.property("_title")
                card_title = head.text() if head is not None else ""
                tab = page.section_title(card.section)
                if tab:
                    prefix = f"{group} › " if page.key in nerd_keys else ""
                    where = f"{prefix}{page.title} › {tab}"
                elif page.key in nerd_keys or not card_title:
                    where = f"{group} › {page.title}"
                else:
                    where = f"{page.title} › {card_title}"
                for ri, (w, text) in enumerate(card.rows):
                    if getattr(w, "link", None) is not None or not text.strip():
                        continue
                    label = getattr(w, "label", None)
                    name = label.text() if label is not None else (card_title or page.title)
                    hint = getattr(w, "hint_label", None)
                    if (page.key, card.section, name) in seen:
                        continue
                    seen.add((page.key, card.section, name))
                    out.append({"page": page.key, "where": where, "name": name,
                                "text": f"{name} {text} {card_title} {findable(tab)}",
                                "hint": hint.text() if hint is not None else "",
                                "nerd": page.key in nerd_keys, "gated": page.key in gated,
                                "card": ci, "row": ri})
        return out

    def highlight(self, key: str, card: int, row: int, name: str = "") -> bool:
        """Open page *key* on one of its rows - the one at (*card*, *row*),
        or else the one named *name* - scrolled into sight and lit for a
        moment. False when the page or the row is not there."""
        page = next((p for p in self.pages if p.key == key), None)
        if page is None or key in self._off:
            return False
        self.ensure_built(page)
        if not self.follow_link(key):
            return False
        target = None
        if 0 <= card < len(page.cards) and 0 <= row < len(page.cards[card].rows):
            w = page.cards[card].rows[row][0]
            label = getattr(w, "label", None)
            if not name or label is None or label.text() == name:
                target = w
        if target is None and name:
            target = next((w for c in page.cards for w, _t in c.rows
                           if getattr(w, "label", None) is not None
                           and w.label.text() == name), None)
        if target is None and name and card < 0:
            # A direct link can name a whole card, e.g. Series rules.
            # Its first visible row can be a list or the empty-state text.
            for group in page.cards:
                title = group.property("_title")
                if title is not None and title.text() == name:
                    page.reveal_row(group)
                    target = next((w for w, _ in group.rows if w.isVisibleTo(page)), None)
                    if target is not None:
                        break
        if target is None:
            return False
        target = page.reveal_row(target)
        if not target.isVisibleTo(page):
            target = getattr(target, "search_fallback", None)
            if target is None or sip.isdeleted(target) or not page.reveal_row(target).isVisibleTo(page):
                return False
        self._unlight_found()
        self._found = target
        target.setProperty("found", True)
        target.style().unpolish(target)
        target.style().polish(target)
        self._found_scroll.start(60)
        self._found_off.start(2600)
        return True

    def _scroll_to_found(self) -> None:
        w = self._found
        if w is None or sip.isdeleted(w):
            return
        page = next((p for p in self.pages if p.isAncestorOf(w)), None)
        if page is not None:
            page.ensureWidgetVisible(w, 0, 120)

    def _unlight_found(self) -> None:
        w, self._found = self._found, None
        if w is None or sip.isdeleted(w):
            return
        w.setProperty("found", False)
        w.style().unpolish(w)
        w.style().polish(w)

    def found_row(self) -> QWidget | None:
        """The row lit by ``highlight``, while it is lit."""
        return self._found


def align_controls(controls: list[QWidget]) -> None:
    """The widest control's width for all of *controls* (a column down a
    page), within their bounds; only the minimum, so one whose text grows
    later widens rather than being cut off. A control already deleted is
    left out."""
    controls = [c for c in controls if not sip.isdeleted(c)]
    if not controls:
        return
    for c in controls:
        c.ensurePolished()
    widest = max(c.sizeHint().width() for c in controls)
    for c in controls:
        c.setMinimumWidth(min(max(widest, c.minimumWidth()), c.maximumWidth()))


def settings_style() -> str:
    """The Settings window's own rules, on top of the app theme."""
    p = P
    contrast = p.get("name") == THEMES["contrast"]["name"]
    edge = p['border_in'] if contrast else "transparent"
    light = _luminance(p['bg']) > 0.4
    # Each a shade off the page, worked out from it: the palettes' own pane
    # and border colours sit so close to the background on some dark themes
    # that a section and its dividers vanished.
    if light:
        card, ctrl, ctrl_hi, line = (p['input'], p['btn'], p['btn_hover'],
                                     p['border'])
    else:
        card = _mix(p['text'], p['bg'], 0.05)
        ctrl = _mix(p['text'], p['bg'], 0.11)
        ctrl_hi = _mix(p['text'], p['bg'], 0.16)
        line = p['border'] if contrast else _mix(p['text'], p['bg'], 0.12)
    return rounded(f"""
#SettingsSide {{ background: {p['side']}; border-right: 1px solid {p['border']}; }}
QSplitter#SettingsSplit::handle {{ background: {p['bg']}; }}
QSplitter#SettingsSplit::handle:hover,
QSplitter#SettingsSplit::handle:pressed {{ background: {p['border_in']}; }}
QListWidget#SettingsNav {{ background: transparent; border: none; outline: none; }}
QListWidget#SettingsNav::item {{
    border-radius: 8px; padding: 0 10px; margin: 1px 0; color: {p['text2']};
}}
QListWidget#SettingsNav::item:hover {{ background: {p['hover']}; }}
QListWidget#SettingsNav::item:disabled,
QListWidget#SettingsNav::item:disabled:hover {{
    background: transparent; color: {p['muted']}; padding: 0 10px 2px 10px;
}}
QListWidget#SettingsNav::item:selected {{
    background: {p['accent']}; color: {p.get('on_accent', '#FFFFFF')};
}}
QLineEdit#SettingsSearch {{ padding: 7px 10px; border-radius: 9px; }}
#SettingsPageBody {{ background: {p['bg']}; }}
QLabel#SettingsTitle {{ font-size: 22px; font-weight: 700; color: {p['text']}; }}
QPushButton#SettingsCrumb {{
    background: transparent; border: none; padding: 0; margin: 0 0 2px 0;
    color: {p.get('nerd', p['accent'])}; font-size: 12px; font-weight: 700;
    text-align: left;
}}
QPushButton#SettingsCrumb:hover {{ text-decoration: underline; }}
QLabel#SettingsPath {{
    color: {p['muted']}; font-size: 12px; font-weight: 700; margin: 0 0 2px 0;
}}
QLabel#SettingsLinkLabel {{ font-size: 13px; color: {p.get('nerd', p['accent'])}; }}
#SettingsPageBody QPushButton#SettingsLink {{
    background: transparent; border: none; padding: 4px 2px;
    color: {p.get('nerd', p['accent'])}; font-weight: 600;
}}
#SettingsPageBody QPushButton#SettingsLink:hover,
#SettingsPageBody QPushButton#SettingsLink:focus {{
    background: transparent; text-decoration: underline;
}}
QFrame#NerdPart {{ background: transparent; border: none; border-radius: 10px; }}
QFrame#NerdPart:hover, QFrame#NerdPart:focus {{ background: {p['hover']}; }}
QLabel#NerdPartTitle {{ color: {p['text']}; font-weight: 600; }}
QLabel#NerdPartAbout {{ color: {p['muted']}; font-size: 12px; }}
QLabel#NerdPartSummary {{ color: {p['muted']}; font-size: 12px; }}
QLabel#NerdPartSummary[lit="true"] {{ color: {p.get('nerd', p['accent'])}; font-weight: 600; }}
QLabel#NerdPartArrow {{ color: {p['muted']}; font-size: 16px; }}
QLabel#SettingsCardTitle {{
    color: {p['text']}; font-size: 14px; font-weight: 600;
    padding: 16px 4px 6px 4px;
}}
QFrame#SettingsCard {{
    background: {card}; border: 1px solid {edge}; border-radius: 12px;
}}
QFrame#SettingsBare {{ background: transparent; border: none; }}
QFrame#HomeTile {{
    background: {card}; border: 1px solid {edge}; border-radius: 12px;
}}
QLabel#HomeTileTitle {{ color: {p['text']}; font-size: 14px; font-weight: 600; }}
QLabel#HomeTileText {{ color: {p['muted']}; font-size: 12px; }}
QLabel#HomeHeadTitle {{ color: {p['text']}; font-size: 15px; font-weight: 600; }}
QLabel#HomeHeadLine {{ color: {p['muted']}; font-size: 12px; }}
QLabel#HomeChip {{
    background: {_mix(p['ok'], card, 0.18)}; color: {p['text2']};
    border-radius: 9px; padding: 2px 8px; font-size: 12px;
}}
/* Named through the card: "QFrame#SettingsCard > QWidget" below is more
   specific than the divider alone and made every divider transparent. */
QFrame#SettingsCard > QFrame#SettingsDivider {{ background: {line}; border: none; }}
/* Between the entries of a list held in one row (Home server's paired devices). */
QFrame#SettingsCard QFrame#SettingsRowLine {{ background: {line}; border: none; }}
/* Controls are filled, not outlined: the fill says "this is a control", and
   a border on top of it was one box too many. High contrast keeps its
   borders - there the outline is the point. */
#SettingsPageBody QComboBox, #SettingsPageBody QLineEdit,
#SettingsPageBody QSpinBox, #SettingsPageBody QPlainTextEdit {{
    background: {ctrl}; border: 1px solid {edge}; border-radius: 8px;
}}
#SettingsPageBody QPlainTextEdit {{ color: {p['text']}; padding: 4px 6px; }}
#SettingsPageBody QComboBox:hover, #SettingsPageBody QLineEdit:hover,
#SettingsPageBody QSpinBox:hover,
#SettingsPageBody QPlainTextEdit:hover {{ background: {ctrl_hi}; }}
#SettingsPageBody QComboBox:focus, #SettingsPageBody QLineEdit:focus,
#SettingsPageBody QSpinBox:focus,
#SettingsPageBody QPlainTextEdit:focus {{ border: 1px solid {p['accent']}; }}
#SettingsPageBody QComboBox:disabled, #SettingsPageBody QLineEdit:disabled {{
    color: {p['muted2']}; background: {p['hover']};
}}
#SettingsPageBody QPushButton {{
    background: {ctrl}; border: 1px solid {edge};
    padding: 7px 14px;
}}
#SettingsPageBody QPushButton:hover {{ background: {ctrl_hi}; }}
#SettingsPageBody QPushButton:disabled {{ color: {p['muted2']}; }}
#SettingsPageBody QPushButton#Primary {{
    background: {p['accent']}; border-color: {p['accent']};
    color: {p.get('on_accent', '#FFFFFF')};
}}
#SettingsPageBody QPushButton#Primary:hover {{ background: {p['accent_hi']}; }}
#SettingsPageBody QPushButton#Danger {{ color: {p['error']}; }}
#SettingsPageBody QPushButton#Danger:hover {{ border-color: {p['error']}; }}
QFrame#Stepper {{
    background: {ctrl}; border: 1px solid {edge}; border-radius: 8px;
}}
QFrame#Stepper QSpinBox, QFrame#Stepper QSpinBox:hover,
QFrame#Stepper QSpinBox:focus {{
    background: transparent; border: none; padding: 0;
    min-height: 22px; font-size: 13px; color: {p['text']};
}}
/* The app's spin box rule pins 20 px arrow buttons to the right edge, and
   without buttons the text field still measured itself up to them: one
   pixel wide. Parked at the left at no size, they leave it the width. */
QFrame#Stepper QSpinBox::up-button, QFrame#Stepper QSpinBox::down-button {{
    subcontrol-origin: margin; subcontrol-position: center left;
    width: 0px; height: 0px; border: none; image: none;
}}
QFrame#Stepper QToolButton {{
    background: transparent; border: none; border-radius: 6px;
    color: {p['text2']}; font-size: 16px; font-weight: 600;
}}
QFrame#Stepper QToolButton:hover {{ background: {ctrl_hi}; color: {p['text']}; }}
QFrame#Stepper QToolButton:disabled {{ color: {p['muted3']}; }}
QLabel#SettingsGroupHead {{ color: {p['muted']}; font-size: 12px; }}
#SettingsPageBody QSlider::groove:horizontal {{
    height: 4px; border-radius: 2px; background: {ctrl_hi};
}}
#SettingsPageBody QSlider::sub-page:horizontal {{
    border-radius: 2px; background: {p['accent']};
}}
#SettingsPageBody QSlider::handle:horizontal {{
    width: 16px; height: 16px; margin: -6px 0; border-radius: 8px;
    background: #FFFFFF; border: 1px solid {line};
}}
/* Its focus comes from Tab alone (ValueSlider): the keyboard's ring. */
#SettingsPageBody QSlider#SettingsSlider::handle:horizontal:focus {{
    border: 2px solid {p['accent']};
}}
QLabel#SliderValue {{ color: {p['text2']}; font-size: 12px; }}
#SettingsResultsBody {{ background: {p['bg']}; }}
#SettingsRow, QFrame#SettingsCard > QWidget {{ background: transparent; }}
QFrame#SettingsCard > QWidget[found="true"] {{
    background: {_mix(p['accent'], card, 0.18)}; border-radius: 8px;
}}
QLabel#SettingsLabel {{ font-size: 13px; color: {p['text']}; }}
QLabel#SettingsHint {{ color: {p['muted']}; }}
#SettingsFooter QPushButton#SettingsLink {{
    background: transparent; color: {p['accent_hi']}; font-weight: 500;
}}
#SettingsFooter QPushButton#SettingsLink:hover {{ background: {p['hover']}; }}
#SettingsFooter QPushButton#SettingsLink:disabled {{ color: {p['muted']}; }}
QTabBar#SettingsSections QToolButton {{
    background: {p['bg']}; color: {p['text']}; border: none;
}}
QTabBar#SettingsSections QToolButton:hover {{ background: {ctrl_hi}; }}
QTabBar#SettingsSections QToolButton:disabled {{ color: {p['muted3']}; }}
QTabBar#SettingsSections::tab:focus {{ border-color: {p['accent_hi']}; }}
#SettingsFooter {{ background: {p['bg']}; border-top: 1px solid {p['border']}; }}
""") + _chip_style()


def _chip_style() -> str:
    """A chip is a pill: its radius half its height, whatever the corner
    style. Left to rounded(), "round" scaled it past half the height, and
    Qt then draws no rounding at all - a square chip."""
    p = P
    radius = min(13, round(corner_radius(12)))
    tint = QColor(p["accent"])
    tint.setAlphaF(0.24)
    tint_hi = QColor(p["accent"])
    tint_hi.setAlphaF(0.34)

    def rgba(c: QColor) -> str:
        return f"rgba({c.red()}, {c.green()}, {c.blue()}, {c.alphaF():.2f})"

    # On: a wash of the accent and a tick, like a filter chip. A solid
    # accent fill on eleven chips at once shouted.
    return f"""
#SettingsPageBody QPushButton#Chip {{
    border: 1px solid {p['border_in']}; border-radius: {radius}px;
    min-height: 18px; padding: 4px 12px 4px 9px; background: transparent;
    color: {p['muted']}; font-weight: 500;
}}
#SettingsPageBody QPushButton#Chip:hover {{
    border-color: {p['muted3']}; color: {p['text2']};
}}
#SettingsPageBody QPushButton#Chip:checked {{
    background: {rgba(tint)}; border-color: transparent; color: {p['text']};
}}
#SettingsPageBody QPushButton#Chip:checked:hover {{ background: {rgba(tint_hi)}; }}
#SettingsPageBody QPushButton#Chip:focus {{ border-color: {p['accent_hi']}; }}
"""


# -- playlist rows -----------------------------------------------------------

class PlaylistDelegate(QStyledItemDelegate):
    """A playlist as a two-line row: its name (and whether it is the one in
    use) over the address it comes from, with a grip to drag it by."""

    ROLE = Qt.ItemDataRole.UserRole + 1
    H = 54

    def __init__(self, active_text: str, kinds: dict[str, str],
                 parent=None) -> None:
        super().__init__(parent)
        self._active = active_text
        self._kinds = kinds

    def sizeHint(self, option, index) -> QSize:
        return QSize(option.rect.width(), self.H)

    def paint(self, pr: QPainter, option, index) -> None:
        self._paint(pr, option, index)
        a11y.keyboard_ring(pr, option)

    def _paint(self, pr: QPainter, option, index) -> None:
        info = index.data(self.ROLE) or {}
        pr.save()
        pr.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r = QRectF(option.rect).adjusted(2, 2, -2, -2)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hover = bool(option.state & QStyle.StateFlag.State_MouseOver)
        if selected or hover:
            pr.setPen(Qt.PenStyle.NoPen)
            pr.setBrush(QColor(P["sel"] if selected else P["hover"]))
            pr.drawRoundedRect(r, 8, 8)
        rtl = option.direction == Qt.LayoutDirection.RightToLeft
        # The grip on the leading edge: two columns of three dots.
        pr.setPen(Qt.PenStyle.NoPen)
        pr.setBrush(QColor(P["muted3"]))
        gx = r.right() - 19 if rtl else r.left() + 12
        cy = r.center().y()
        for dx in (0.0, 5.0):
            for dy in (-5.0, 0.0, 5.0):
                pr.drawEllipse(QPointF(gx + dx, cy + dy), 1.6, 1.6)
        lead = 32.0
        # A › at the trailing end: the row opens the source's page.
        chev = 26.0 if info.get("opens") else 0.0
        if chev:
            pr.setPen(QColor(P["muted"]))
            f = QFont(option.font)
            f.setPixelSize(18)
            pr.setFont(f)
            box = (QRectF(r.left() + 4, r.top(), chev, r.height()) if rtl
                   else QRectF(r.right() - 4 - chev, r.top(), chev, r.height()))
            pr.drawText(box, int(Qt.AlignmentFlag.AlignCenter), "‹" if rtl else "›")
        left = r.left() + (12.0 + chev if rtl else lead)
        right = r.right() - (lead if rtl else 12.0 + chev)
        align = (Qt.AlignmentFlag.AlignRight if rtl
                 else Qt.AlignmentFlag.AlignLeft) | Qt.AlignmentFlag.AlignVCenter
        base = QFont(option.font)
        small = _scaled(base, 0.85)
        bold = QFont(base)
        bold.setBold(True)
        # Badges at the trailing end: "in use" outermost, then the kind.
        badges = []
        if info.get("active"):
            badges.append((self._active, True))
        kind = self._kinds.get(info.get("kind") or "xtream", "")
        if kind:
            badges.append((kind, False))
        pr.setFont(small)
        fm = pr.fontMetrics()
        edge = left if rtl else right
        for text, active in badges:
            w = fm.horizontalAdvance(text) + 14.0
            box = (QRectF(edge, r.top() + 9, w, 18) if rtl
                   else QRectF(edge - w, r.top() + 9, w, 18))
            edge = edge + w + 6 if rtl else edge - w - 6
            pr.setPen(Qt.PenStyle.NoPen)
            pr.setBrush(QColor(P["accent"] if active else P["btn"]))
            pr.drawRoundedRect(box, 9, 9)
            pr.setPen(QColor("#FFFFFF" if active else P["text2"]))
            pr.drawText(box, Qt.AlignmentFlag.AlignCenter, text)
        name_box = (QRectF(edge, r.top() + 6, max(10.0, right - edge), 22)
                    if rtl else
                    QRectF(left, r.top() + 6, max(10.0, edge - left), 22))
        pr.setFont(bold)
        pr.setPen(QColor(P["text"]))
        pr.drawText(name_box, align, pr.fontMetrics().elidedText(
            str(info.get("name") or ""), Qt.TextElideMode.ElideRight,
            int(name_box.width())))
        pr.setFont(base)
        pr.setPen(QColor(P["muted"]))
        line = QRectF(left, r.top() + 28, right - left, 20)
        pr.drawText(line, align, pr.fontMetrics().elidedText(
            str(info.get("server") or ""), Qt.TextElideMode.ElideMiddle,
            int(line.width())))
        pr.restore()


def _scaled(font: QFont, factor: float) -> QFont:
    """*font* at *factor* of its size. The theme sets sizes in pixels, and
    then pointSizeF() is -1 - scaling that gave a one-point font."""
    out = QFont(font)
    if font.pixelSize() > 0:
        out.setPixelSize(max(1, round(font.pixelSize() * factor)))
    elif font.pointSizeF() > 0:
        out.setPointSizeF(font.pointSizeF() * factor)
    return out


# -- icons -------------------------------------------------------------------

def page_icon(kind: str, base, size: int = 18, tint: str | None = None) -> QIcon:
    """The sidebar icon for a page: muted at rest (or in *tint*, a
    group's own), in the accent's text colour when selected.
    *base* draws the kinds the main window already has (gear, home, ...);
    the rest are drawn here."""
    icon = QIcon()
    for mode, colour in ((QIcon.Mode.Normal, tint or P["text2"]),
                         (QIcon.Mode.Selected, P.get("on_accent", "#FFFFFF"))):
        pm = _own_icon(kind, size, colour)
        if pm is None:
            pm = base(kind, size, colour)
        icon.addPixmap(pm, mode)
    return icon


#: The icons drawn here, by (kind, size, colour): each Settings window drew
#: every page's anew. A theme's colours are a few more; kept to a bound.
_OWN_ICONS: dict[tuple[str, int, str], QPixmap | None] = {}
_OWN_ICONS_MAX = 256


def _own_icon(kind: str, s: int, colour: str) -> QPixmap | None:
    key = (kind, s, colour)
    if key not in _OWN_ICONS:
        if len(_OWN_ICONS) >= _OWN_ICONS_MAX:
            _OWN_ICONS.clear()
        _OWN_ICONS[key] = _draw_own_icon(kind, s, colour)
    return _OWN_ICONS[key]


def _draw_own_icon(kind: str, s: int, colour: str) -> QPixmap | None:
    if kind not in ("palette", "play", "subtitles", "picture", "lock",
                    "wrench", "image", "trakt", "nerd", "network", "box",
                    "knobs", "channels", "remote", "cast", "sync", "plug",
                    "pulse", "keyboard", "person", "shield", "screen", "link",
                    "tv", "film", "trophy"):
        return None
    scale = 3
    pm = QPixmap(s * scale, s * scale)
    pm.setDevicePixelRatio(float(scale))
    pm.fill(Qt.GlobalColor.transparent)
    pr = QPainter(pm)
    pr.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    col = QColor(colour)
    pen = QPen(col)
    pen.setWidthF(max(1.3, s * 0.085))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    pr.setPen(pen)
    pr.setBrush(Qt.BrushStyle.NoBrush)
    f = float(s)
    if kind == "trophy":
        pr.scale(f / 20, f / 20)
        pen.setWidthF(1.7)
        pr.setPen(pen)
        cup = QPainterPath(QPointF(5.5, 2.5))
        cup.lineTo(14.5, 2.5)
        cup.lineTo(14.5, 8)
        cup.cubicTo(14.5, 14.5, 5.5, 14.5, 5.5, 8)
        cup.closeSubpath()
        for x, end in ((2, 5.5), (18, 14.5)):
            cup.moveTo(end, 4)
            cup.lineTo(x, 4)
            cup.quadTo(x, 10, end, 10)
        pr.drawPath(cup)
        pr.drawLine(10, 13, 10, 17)
        pr.drawLine(6, 18, 14, 18)
    elif kind == "palette":
        path = QPainterPath()
        path.addEllipse(QRectF(f * 0.12, f * 0.12, f * 0.76, f * 0.76))
        pr.drawPath(path)
        pr.setPen(Qt.PenStyle.NoPen)
        pr.setBrush(col)
        for a in (200, 255, 310, 10):
            rad = math.radians(a)
            pr.drawEllipse(QPointF(f * 0.5 + math.cos(rad) * f * 0.22,
                                   f * 0.5 + math.sin(rad) * f * 0.22),
                           f * 0.06, f * 0.06)
    elif kind == "play":
        pr.drawEllipse(QRectF(f * 0.1, f * 0.1, f * 0.8, f * 0.8))
        pr.setPen(Qt.PenStyle.NoPen)
        pr.setBrush(col)
        tri = QPainterPath()
        tri.moveTo(f * 0.42, f * 0.33)
        tri.lineTo(f * 0.68, f * 0.5)
        tri.lineTo(f * 0.42, f * 0.67)
        tri.closeSubpath()
        pr.drawPath(tri)
    elif kind == "subtitles":
        pr.drawRoundedRect(QRectF(f * 0.1, f * 0.22, f * 0.8, f * 0.56),
                           f * 0.1, f * 0.1)
        pr.drawLine(QPointF(f * 0.24, f * 0.43), QPointF(f * 0.52, f * 0.43))
        pr.drawLine(QPointF(f * 0.6, f * 0.43), QPointF(f * 0.76, f * 0.43))
        pr.drawLine(QPointF(f * 0.24, f * 0.6), QPointF(f * 0.4, f * 0.6))
        pr.drawLine(QPointF(f * 0.48, f * 0.6), QPointF(f * 0.76, f * 0.6))
    elif kind == "picture":
        pr.drawRoundedRect(QRectF(f * 0.1, f * 0.18, f * 0.8, f * 0.54),
                           f * 0.08, f * 0.08)
        pr.drawLine(QPointF(f * 0.34, f * 0.86), QPointF(f * 0.66, f * 0.86))
        pr.drawLine(QPointF(f * 0.5, f * 0.72), QPointF(f * 0.5, f * 0.86))
    elif kind == "image":
        pr.drawRoundedRect(QRectF(f * 0.12, f * 0.16, f * 0.76, f * 0.68),
                           f * 0.08, f * 0.08)
        hill = QPainterPath()
        hill.moveTo(f * 0.16, f * 0.74)
        hill.lineTo(f * 0.4, f * 0.5)
        hill.lineTo(f * 0.56, f * 0.64)
        hill.lineTo(f * 0.66, f * 0.56)
        hill.lineTo(f * 0.84, f * 0.74)
        pr.drawPath(hill)
        pr.drawEllipse(QPointF(f * 0.66, f * 0.34), f * 0.06, f * 0.06)
    elif kind == "person":                  # a head and shoulders
        pr.drawEllipse(QRectF(f * 0.34, f * 0.12, f * 0.32, f * 0.32))
        body = QPainterPath()
        body.moveTo(f * 0.16, f * 0.88)
        body.cubicTo(f * 0.18, f * 0.58, f * 0.82, f * 0.58, f * 0.84, f * 0.88)
        pr.drawPath(body)
    elif kind == "lock":
        pr.drawRoundedRect(QRectF(f * 0.2, f * 0.44, f * 0.6, f * 0.44),
                           f * 0.08, f * 0.08)
        arc = QPainterPath()
        arc.moveTo(f * 0.32, f * 0.44)
        arc.lineTo(f * 0.32, f * 0.32)
        arc.arcTo(QRectF(f * 0.32, f * 0.12, f * 0.36, f * 0.36), 180, -180)
        arc.lineTo(f * 0.68, f * 0.44)
        pr.drawPath(arc)
    elif kind == "shield":                  # a shield with a check in it
        shield = QPainterPath()
        shield.moveTo(f * 0.5, f * 0.1)
        shield.lineTo(f * 0.82, f * 0.22)
        shield.lineTo(f * 0.82, f * 0.46)
        shield.cubicTo(f * 0.82, f * 0.68, f * 0.68, f * 0.82, f * 0.5, f * 0.9)
        shield.cubicTo(f * 0.32, f * 0.82, f * 0.18, f * 0.68, f * 0.18, f * 0.46)
        shield.lineTo(f * 0.18, f * 0.22)
        shield.closeSubpath()
        pr.drawPath(shield)
        tick = QPainterPath()
        tick.moveTo(f * 0.36, f * 0.5)
        tick.lineTo(f * 0.46, f * 0.6)
        tick.lineTo(f * 0.65, f * 0.4)
        pr.drawPath(tick)
    elif kind == "nerd":                    # a pair of glasses
        # Inside the same 0.1-0.9 box as the other icons, centred: temples
        # out to the edges made it wider and lower than its neighbours.
        for cx in (0.29, 0.71):
            pr.drawEllipse(QPointF(f * cx, f * 0.55), f * 0.17, f * 0.17)
        bridge = QPainterPath()
        bridge.moveTo(f * 0.44, f * 0.5)
        bridge.quadTo(f * 0.5, f * 0.43, f * 0.56, f * 0.5)
        pr.drawPath(bridge)
        pr.drawLine(QPointF(f * 0.13, f * 0.5), QPointF(f * 0.1, f * 0.3))
        pr.drawLine(QPointF(f * 0.87, f * 0.5), QPointF(f * 0.9, f * 0.3))
    elif kind == "network":                 # a globe
        pr.drawEllipse(QRectF(f * 0.1, f * 0.1, f * 0.8, f * 0.8))
        pr.drawEllipse(QRectF(f * 0.33, f * 0.1, f * 0.34, f * 0.8))
        pr.drawLine(QPointF(f * 0.12, f * 0.5), QPointF(f * 0.88, f * 0.5))
    elif kind == "box":                     # a set-top box with its light
        pr.drawRoundedRect(QRectF(f * 0.1, f * 0.34, f * 0.8, f * 0.34),
                           f * 0.07, f * 0.07)
        pr.drawLine(QPointF(f * 0.24, f * 0.78), QPointF(f * 0.24, f * 0.68))
        pr.drawLine(QPointF(f * 0.76, f * 0.78), QPointF(f * 0.76, f * 0.68))
        pr.setPen(Qt.PenStyle.NoPen)
        pr.setBrush(col)
        pr.drawEllipse(QPointF(f * 0.72, f * 0.51), f * 0.05, f * 0.05)
    elif kind == "knobs":                   # three sliders
        for x, knob in ((0.25, 0.62), (0.5, 0.36), (0.75, 0.56)):
            pr.drawLine(QPointF(f * x, f * 0.12), QPointF(f * x, f * 0.88))
            pr.setBrush(col)
            pr.drawEllipse(QPointF(f * x, f * knob), f * 0.08, f * 0.08)
            pr.setBrush(Qt.BrushStyle.NoBrush)
    elif kind == "remote":                  # a remote control
        pr.drawRoundedRect(QRectF(f * 0.32, f * 0.1, f * 0.36, f * 0.8), f * 0.1, f * 0.1)
        pr.drawEllipse(QPointF(f * 0.5, f * 0.3), f * 0.08, f * 0.08)
        pr.setPen(Qt.PenStyle.NoPen)
        pr.setBrush(col)
        for y in (0.52, 0.66):
            for x in (0.43, 0.57):
                pr.drawEllipse(QPointF(f * x, f * y), f * 0.035, f * 0.035)
        pr.setBrush(Qt.BrushStyle.NoBrush)
        pr.setPen(pen)
    elif kind == "channels":                # a list with logos
        for y in (0.24, 0.5, 0.76):
            pr.drawRoundedRect(QRectF(f * 0.1, f * (y - 0.08), f * 0.16, f * 0.16),
                               f * 0.03, f * 0.03)
            pr.drawLine(QPointF(f * 0.36, f * y), QPointF(f * 0.9, f * y))
    elif kind == "cast":                    # a screen with waves from its corner
        frame = QPainterPath()
        frame.moveTo(f * 0.1, f * 0.38)
        frame.lineTo(f * 0.1, f * 0.24)
        frame.quadTo(f * 0.1, f * 0.16, f * 0.18, f * 0.16)
        frame.lineTo(f * 0.82, f * 0.16)
        frame.quadTo(f * 0.9, f * 0.16, f * 0.9, f * 0.24)
        frame.lineTo(f * 0.9, f * 0.76)
        frame.quadTo(f * 0.9, f * 0.84, f * 0.82, f * 0.84)
        frame.lineTo(f * 0.6, f * 0.84)
        pr.drawPath(frame)
        for r in (0.22, 0.4):
            pr.drawArc(QRectF(f * (0.1 - r), f * (0.84 - r), f * r * 2, f * r * 2), 0, 90 * 16)
        pr.setPen(Qt.PenStyle.NoPen)
        pr.setBrush(col)
        pr.drawEllipse(QPointF(f * 0.12, f * 0.82), f * 0.05, f * 0.05)
    elif kind == "sync":                    # two arrows round a circle
        rect = QRectF(f * 0.16, f * 0.16, f * 0.68, f * 0.68)
        pr.drawArc(rect, 30 * 16, 150 * 16)
        pr.drawArc(rect, 210 * 16, 150 * 16)
        pr.setPen(Qt.PenStyle.NoPen)
        pr.setBrush(col)
        for cx, cy, d in ((0.79, 0.33, 1.0), (0.21, 0.67, -1.0)):
            head = QPainterPath()
            head.moveTo(f * (cx - 0.12 * d), f * (cy - 0.02 * d))
            head.lineTo(f * (cx + 0.1 * d), f * (cy - 0.06 * d))
            head.lineTo(f * (cx + 0.03 * d), f * (cy + 0.14 * d))
            head.closeSubpath()
            pr.drawPath(head)
    elif kind == "plug":                    # a plug and its cord
        pr.drawRoundedRect(QRectF(f * 0.28, f * 0.3, f * 0.44, f * 0.3), f * 0.08, f * 0.08)
        pr.drawLine(QPointF(f * 0.4, f * 0.3), QPointF(f * 0.4, f * 0.12))
        pr.drawLine(QPointF(f * 0.6, f * 0.3), QPointF(f * 0.6, f * 0.12))
        cord = QPainterPath()
        cord.moveTo(f * 0.5, f * 0.6)
        cord.lineTo(f * 0.5, f * 0.72)
        cord.quadTo(f * 0.5, f * 0.88, f * 0.66, f * 0.88)
        pr.drawPath(cord)
    elif kind == "keyboard":                # a keyboard: keys and a space bar
        pr.drawRoundedRect(QRectF(f * 0.08, f * 0.24, f * 0.84, f * 0.52),
                           f * 0.08, f * 0.08)
        pr.setPen(Qt.PenStyle.NoPen)
        pr.setBrush(col)
        k = f * 0.075
        for row, y in ((5, 0.36), (4, 0.5)):
            span = 0.64 / row
            for i in range(row):
                x = 0.18 + span * i + (span - 0.075) / 2 + (0.04 if row == 4 else 0)
                pr.drawRoundedRect(QRectF(f * x, f * y, k, k), k * 0.3, k * 0.3)
        pr.drawRoundedRect(QRectF(f * 0.3, f * 0.62, f * 0.4, k), k * 0.3, k * 0.3)
    elif kind == "pulse":                   # a heartbeat on a line
        beat = QPainterPath()
        beat.moveTo(f * 0.08, f * 0.54)
        beat.lineTo(f * 0.3, f * 0.54)
        beat.lineTo(f * 0.4, f * 0.26)
        beat.lineTo(f * 0.54, f * 0.78)
        beat.lineTo(f * 0.64, f * 0.46)
        beat.lineTo(f * 0.7, f * 0.54)
        beat.lineTo(f * 0.92, f * 0.54)
        pr.drawPath(beat)
    elif kind == "screen":                  # a computer's screen on its stand
        pr.drawRoundedRect(QRectF(f * 0.1, f * 0.16, f * 0.8, f * 0.52), f * 0.07, f * 0.07)
        pr.drawLine(QPointF(f * 0.5, f * 0.68), QPointF(f * 0.5, f * 0.84))
        pr.drawLine(QPointF(f * 0.32, f * 0.84), QPointF(f * 0.68, f * 0.84))
    elif kind == "link":                    # two links of a chain
        pr.save()
        pr.translate(f * 0.5, f * 0.5)
        pr.rotate(-45.0)
        for x in (-0.19, 0.19):
            pr.drawRoundedRect(QRectF(f * (x - 0.2), f * -0.12, f * 0.4, f * 0.24),
                               f * 0.12, f * 0.12)
        pr.restore()
    elif kind == "tv":                      # a television with its aerial
        pr.drawRoundedRect(QRectF(f * 0.1, f * 0.3, f * 0.8, f * 0.54), f * 0.07, f * 0.07)
        pr.drawLine(QPointF(f * 0.5, f * 0.3), QPointF(f * 0.34, f * 0.12))
        pr.drawLine(QPointF(f * 0.5, f * 0.3), QPointF(f * 0.66, f * 0.12))
    elif kind == "film":                    # a strip of film
        pr.drawRoundedRect(QRectF(f * 0.18, f * 0.1, f * 0.64, f * 0.8), f * 0.06, f * 0.06)
        pr.drawLine(QPointF(f * 0.34, f * 0.1), QPointF(f * 0.34, f * 0.9))
        pr.drawLine(QPointF(f * 0.66, f * 0.1), QPointF(f * 0.66, f * 0.9))
        pr.drawLine(QPointF(f * 0.34, f * 0.5), QPointF(f * 0.66, f * 0.5))
    elif kind == "trakt":
        pr.drawEllipse(QRectF(f * 0.1, f * 0.1, f * 0.8, f * 0.8))
        tick = QPainterPath()
        tick.moveTo(f * 0.32, f * 0.52)
        tick.lineTo(f * 0.45, f * 0.65)
        tick.lineTo(f * 0.7, f * 0.38)
        pr.drawPath(tick)
    else:                                   # "wrench": three sliders
        for y, x in ((0.28, 0.62), (0.5, 0.36), (0.72, 0.56)):
            pr.setPen(pen)
            pr.drawLine(QPointF(f * 0.14, f * y), QPointF(f * 0.86, f * y))
            pr.setPen(Qt.PenStyle.NoPen)
            pr.setBrush(col)
            pr.drawEllipse(QPointF(f * x, f * y), f * 0.11, f * 0.11)
            pr.setBrush(Qt.BrushStyle.NoBrush)
    pr.end()
    return pm


class _AfterShown(QObject):
    """Runs *fn* once, just after *window* is first drawn - from the event
    loop, so the window is up first - and never for a window that is not
    shown (Settings built only for the command palette's index)."""

    #: When no paint follows the show (a window that opens minimised).
    FALLBACK_MS = 400

    def __init__(self, window: QWidget, fn: Callable[[], None]) -> None:
        super().__init__(window)
        self._fn: Callable[[], None] | None = fn
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._run)
        if window.isVisible():                      # up already
            self._timer.start(0)
        else:
            window.installEventFilter(self)

    def eventFilter(self, obj, event) -> bool:        # noqa: N802 - Qt hook
        if isinstance(event, QShowEvent):
            if not self._timer.isActive():
                self._timer.start(self.FALLBACK_MS)
        elif isinstance(event, QPaintEvent):
            obj.removeEventFilter(self)
            self._timer.start(0)
        return False

    def _run(self) -> None:
        fn, self._fn = self._fn, None
        if fn is not None:
            fn()


def after_shown(window: QWidget, fn: Callable[[], None]) -> None:
    """*fn()* once *window* is up and drawn: what a window needs only once
    it shows - a check of a setting, a size counted on disk - kept out of
    the time it takes to build and show it."""
    _AfterShown(window, fn)


def hbox(*widgets, stretch: bool = True, spacing: int = 8) -> QHBoxLayout:
    """A row of buttons (or anything), packed to the start. A None among
    them is a gap that pushes what follows to the far end."""
    h = QHBoxLayout()
    h.setSpacing(spacing)
    for w in widgets:
        if w is None:
            h.addStretch(1)
            stretch = False
        else:
            h.addWidget(w)
    if stretch:
        h.addStretch(1)
    return h


class ReorderList(QListWidget):
    """A list whose rows are dragged into a new order; says so once the
    drop has landed. With *open_zone* set, a click within that many pixels
    of a row's trailing end (where its delegate draws a ›) opens it."""

    reordered = pyqtSignal()
    open_requested = pyqtSignal(QListWidgetItem)

    def __init__(self) -> None:
        super().__init__()
        self.setDragDropMode(QListWidget.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.open_zone = 0
        self._pressed: QPoint | None = None

    def dropEvent(self, event) -> None:
        super().dropEvent(event)
        self.reordered.emit()

    def mousePressEvent(self, event) -> None:
        self._pressed = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        super().mouseReleaseEvent(event)
        at, self._pressed = event.position().toPoint(), self._pressed
        item = self.itemAt(at) if self.open_zone else None
        if item is None or at is None or self._moved(at):
            return
        r = self.visualItemRect(item)
        edge = r.left() + self.open_zone if self.isRightToLeft() else r.right() - self.open_zone
        if (at.x() <= edge) if self.isRightToLeft() else (at.x() >= edge):
            self.open_requested.emit(item)

    def _moved(self, at: QPoint) -> bool:
        return self._pressed is None or (at - self._pressed).manhattanLength() > 6


def fit_to_rows(lst: QListWidget, most: int = 6) -> None:
    """As tall as its rows, up to *most* (then it scrolls). A list left at
    Qt's default height showed one folder above an empty well."""
    def fit() -> None:
        lst.ensurePolished()
        row = lst.sizeHintForRow(0) if lst.count() else -1
        if row <= 0:
            row = lst.fontMetrics().height() + 18
        rows = max(1, min(lst.count(), most))
        lst.setFixedHeight(rows * (row + 2 * lst.spacing())
                           + 2 * lst.frameWidth() + 4)

    lst.model().rowsInserted.connect(lambda *_a: fit())
    lst.model().rowsRemoved.connect(lambda *_a: fit())
    fit()


def expanding(w: QWidget) -> QWidget:
    w.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    return w


class FlowLayout(QLayout):
    """Lays its items out in rows, wrapping to the next row when one is
    full - so a set of tiles fits a narrow window as well as a wide one."""

    def __init__(self, parent=None, spacing: int = 8,
                 fill: bool = False) -> None:
        super().__init__(parent)
        self._items: list = []
        self._gap = spacing
        self.trailing: QWidget | None = None
        # Equal tiles in columns that share out the whole width: a grid
        # packed to the left left an empty band down the right.
        self._fill = fill
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, i):
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i):
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._place(QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect) -> None:
        super().setGeometry(rect)
        self._place(rect, apply=True)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        return size

    def _place(self, rect, apply: bool) -> int:
        if self._fill and self._items:
            return self._place_grid(rect, apply)
        x, y, line = rect.x(), rect.y(), 0
        rtl = self.parentWidget() is not None and \
            self.parentWidget().isRightToLeft()
        for item in self._items:
            hint = item.sizeHint()
            if x + hint.width() > rect.right() + 1 and line > 0:
                x, y, line = rect.x(), y + line + self._gap, 0
            if apply:
                if self.trailing is not None and item.widget() is self.trailing:
                    x = max(x, rect.right() + 1 - hint.width())
                left = (rect.right() + 1 - (x - rect.x()) - hint.width()
                        if rtl else x)
                item.setGeometry(QRect(QPoint(left, y), hint))
            x += hint.width() + self._gap
            line = max(line, hint.height())
        return y + line - rect.y()

    def _place_grid(self, rect, apply: bool) -> int:
        """As many columns as tiles of their own width fit, then the columns
        widened to share the row out - so the grid ends flush with the page
        edge on both sides, and two grids of the same tiles line up."""
        w = max(item.sizeHint().width() for item in self._items)
        h = max(item.sizeHint().height() for item in self._items)
        cols = max(1, (rect.width() + self._gap) // (w + self._gap))
        cell = max(w, (rect.width() - (cols - 1) * self._gap) // cols)
        rtl = self.parentWidget() is not None and \
            self.parentWidget().isRightToLeft()
        rows = 0
        for i, item in enumerate(self._items):
            r, c = divmod(i, cols)
            if rtl:
                c = cols - 1 - c
            rows = r + 1
            if apply:
                item.setGeometry(QRect(rect.x() + c * (cell + self._gap),
                                       rect.y() + r * (h + self._gap),
                                       cell, h))
        return rows * h + (rows - 1) * self._gap


class _Choice(QAbstractButton):
    """A checkable tile of a ChoicePicker, drawn by the subclass."""

    def __init__(self, key: str, name: str) -> None:
        super().__init__()
        self.key = key
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(name)
        self.setAccessibleName(name)
        self.setText(name)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def sizeHint(self) -> QSize:
        return self.minimumSizeHint()

    def enterEvent(self, event) -> None:
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.update()
        super().leaveEvent(event)


class ThemeTile(_Choice):
    """A small picture of the app in one theme - sidebar, a list with its
    selected row, the accent - with the theme's name under it."""

    W, H, PREVIEW_H = 118, 92, 64

    def __init__(self, key: str, name: str) -> None:
        super().__init__(key, name)
        self.accent = ("blue", "")
        self.setToolTip(name)

    def minimumSizeHint(self) -> QSize:
        return QSize(self.W, self.H)

    def _draw_name(self, pr: QPainter, label: QRectF) -> None:
        """The name centred under the picture."""
        fm = pr.fontMetrics()
        flags = Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop
        text = fm.elidedText(self.text(), Qt.TextElideMode.ElideRight,
                             self.width() - 4)
        pr.drawText(label, flags, text)

    def paintEvent(self, _event) -> None:
        t = THEMES[self.key]
        acc = QColor(resolve_accent(self.key, *self.accent)[0])
        pr = QPainter(self)
        pr.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r = QRectF(3, 3, self.width() - 6, self.PREVIEW_H - 6)
        rad = corner_radius(8)
        clip = QPainterPath()
        clip.addRoundedRect(r, rad, rad)
        pr.save()
        pr.setClipPath(clip)
        pr.fillRect(r, QColor(t["bg"]))
        side = QRectF(r.x(), r.y(), r.width() * 0.27, r.height())
        pr.fillRect(side, QColor(t["side"]))
        pr.setPen(Qt.PenStyle.NoPen)
        for i in range(4):
            bar = QRectF(side.x() + 5, side.y() + 7 + i * 10,
                         side.width() - 12 if i else side.width() - 9, 4)
            pr.setBrush(acc if i == 1 else QColor(t["muted3"]))
            pr.drawRoundedRect(bar, 2, 2)
        x0 = side.right() + 7
        w = r.right() - x0 - 7
        pr.setBrush(QColor(t["text"]))
        pr.drawRoundedRect(QRectF(x0, r.y() + 7, w * 0.55, 5), 2, 2)
        for i in range(3):
            row = QRectF(x0 - 3, r.y() + 17 + i * 12, w + 6, 10)
            if i == 1:
                pr.setBrush(QColor(t["sel"]))
                pr.drawRoundedRect(row, 2, 2)
                pr.setBrush(acc)
                pr.drawRoundedRect(QRectF(row.x(), row.y(), 3, row.height()),
                                   1, 1)
            pr.setBrush(QColor(t["text2"] if i == 1 else t["muted"]))
            pr.drawRoundedRect(QRectF(x0 + 2, row.y() + 3,
                                      w * (0.7 - 0.12 * i), 4), 2, 2)
        pr.restore()
        on = self.isChecked()
        ring = QColor(P["accent"] if on else
                      (P["muted3"] if self.underMouse() else t["border_in"]))
        pen = QPen(ring)
        pen.setWidthF(2.0 if on or self.underMouse() else 1.0)
        pr.setPen(pen)
        pr.setBrush(Qt.BrushStyle.NoBrush)
        pr.drawRoundedRect(r, rad, rad)
        if self.hasFocus():
            focus = QPen(QColor(P["accent_hi"]))
            focus.setWidthF(1.0)
            focus.setStyle(Qt.PenStyle.DashLine)
            pr.setPen(focus)
            pr.drawRoundedRect(r.adjusted(-2.5, -2.5, 2.5, 2.5),
                               rad + 2, rad + 2)
        if on:
            badge = QRectF(r.right() - 16, r.y() + 4, 13, 13)
            pr.setPen(Qt.PenStyle.NoPen)
            pr.setBrush(QColor(P["accent"]))
            pr.drawEllipse(badge)
            tick = QPen(QColor(P.get("on_accent", "#FFFFFF")))
            tick.setWidthF(1.6)
            pr.setPen(tick)
            pr.drawPolyline([QPointF(badge.x() + 3.4, badge.y() + 6.8),
                             QPointF(badge.x() + 5.6, badge.y() + 9.0),
                             QPointF(badge.x() + 9.8, badge.y() + 4.2)])
        f = QFont(self.font())
        f.setPixelSize(11)
        f.setWeight(QFont.Weight.DemiBold if on else QFont.Weight.Normal)
        pr.setFont(f)
        pr.setPen(QColor(P["text"] if on else P["text2"]))
        label = QRectF(0, self.PREVIEW_H, self.width(),
                       self.H - self.PREVIEW_H)
        self._draw_name(pr, label)
        pr.end()


class IconTile(_Choice):
    """One of the app's icons (ui/app_icon.LOOKS) as it is drawn, with its
    name under it on two lines at most (a name such as "Ihre Akzentfarbe"
    is wider than the tile); the one chosen ringed in the accent."""

    W, ICON = 88, 56

    def minimumSizeHint(self) -> QSize:
        return QSize(self.W, self.ICON + 12 + 2 * self.fontMetrics().height())

    def paintEvent(self, _event) -> None:
        from . import app_icon
        from .theme import ACCENT
        pr = QPainter(self)
        pr.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        box = QRectF((self.width() - self.ICON) / 2, 4, self.ICON, self.ICON)
        pr.setPen(Qt.PenStyle.NoPen)
        app_icon.draw_look(pr, app_icon.LOOKS[self.key], box.adjusted(4, 4, -4, -4),
                           self.ICON, ACCENT)
        on, hover = self.isChecked(), self.underMouse()
        if on or hover:
            ring = QPen(QColor(P["accent"] if on else P["muted3"]))
            ring.setWidthF(2.0)
            pr.setPen(ring)
            pr.setBrush(Qt.BrushStyle.NoBrush)
            pr.drawRoundedRect(box.adjusted(1, 1, -1, -1), 14, 14)
        if self.hasFocus():
            focus = QPen(QColor(P["accent_hi"]))
            focus.setWidthF(1.0)
            focus.setStyle(Qt.PenStyle.DashLine)
            pr.setPen(focus)
            pr.setBrush(Qt.BrushStyle.NoBrush)
            pr.drawRoundedRect(box.adjusted(-2, -2, 2, 2), 16, 16)
        pr.setPen(QColor(P["text"] if on else P["muted"]))
        fm = pr.fontMetrics()
        label = QRectF(1, box.bottom() + 4, self.width() - 2, 2 * fm.height() + 2)
        flags = (Qt.AlignmentFlag.AlignHCenter.value | Qt.AlignmentFlag.AlignTop.value
                 | Qt.TextFlag.TextWordWrap.value)
        need = fm.boundingRect(label.toRect(), flags, self.text())
        text = self.text()
        if need.height() > label.height() or need.width() > label.width():
            text = fm.elidedText(text, Qt.TextElideMode.ElideRight, int(label.width()))
        pr.drawText(label, flags, text)


class ColorDot(_Choice):
    """A round swatch: one accent colour, the theme's own (half the theme's
    background, half its accent) or a colour of the user's own (a colour
    wheel, around the chosen colour once there is one)."""

    D = 30

    def __init__(self, key: str, name: str, color: str = "") -> None:
        super().__init__(key, name)
        self.color = color
        self.theme = "graphite"

    def minimumSizeHint(self) -> QSize:
        return QSize(self.D, self.D)

    def paintEvent(self, _event) -> None:
        from .theme import ACCENT_CUSTOM, ACCENT_THEME
        pr = QPainter(self)
        pr.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        outer = QRectF(1.5, 1.5, self.D - 3, self.D - 3)
        inner = outer.adjusted(4, 4, -4, -4)
        pr.setPen(Qt.PenStyle.NoPen)
        if self.key == ACCENT_THEME:
            t = THEMES.get(self.theme, THEMES["graphite"])
            pr.setBrush(QColor(t["bg"]))
            pr.drawEllipse(inner)
            pr.setBrush(QColor(resolve_accent(self.theme, ACCENT_THEME)[0]))
            pr.drawPie(inner, 90 * 16, -180 * 16)
            pen = QPen(QColor(t["border_in"]))
            pen.setWidthF(1.0)
            pr.setPen(pen)
            pr.setBrush(Qt.BrushStyle.NoBrush)
            pr.drawEllipse(inner)
        elif self.key == ACCENT_CUSTOM:
            wheel = QConicalGradient(inner.center(), 90)
            for i, hue in enumerate((0, 60, 120, 180, 240, 300, 360)):
                wheel.setColorAt(i / 6, QColor.fromHsv(hue % 360, 200, 255))
            pr.setBrush(wheel)
            pr.drawEllipse(inner)
            if self.color:
                pr.setBrush(QColor(self.color))
                pr.drawEllipse(inner.adjusted(4, 4, -4, -4))
        else:
            pr.setBrush(QColor(self.color))
            pr.drawEllipse(inner)
        if self.isChecked() or self.underMouse() or self.hasFocus():
            pen = QPen(QColor(P["text"] if self.isChecked() else P["muted3"]))
            pen.setWidthF(2.0 if self.isChecked() else 1.2)
            if self.hasFocus() and not self.isChecked():
                pen.setColor(QColor(P["accent_hi"]))
            pr.setPen(pen)
            pr.setBrush(Qt.BrushStyle.NoBrush)
            pr.drawEllipse(outer)
        pr.end()


class _Flow(QWidget):
    """A FlowLayout's widget: as tall as its rows at the width it gets."""

    def __init__(self, spacing: int, fill: bool) -> None:
        super().__init__()
        self.flow = FlowLayout(self, spacing, fill)
        sp = QSizePolicy(QSizePolicy.Policy.Preferred,
                         QSizePolicy.Policy.Preferred)
        sp.setHeightForWidth(True)
        self.setSizePolicy(sp)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self.flow.heightForWidth(width)


def _group_head(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setObjectName("SettingsGroupHead")
    return lbl


class ChoicePicker(QWidget):
    """Tiles of which one is chosen, wrapping over as many rows as the
    width needs. ``picked`` says which, by key. With *groups* - (heading,
    [keys]) - the tiles stand under small headings, still one choice among
    all of them; *fill* makes equal tiles share out the whole width."""

    picked = pyqtSignal(str)

    def __init__(self, tiles: list, current: str, spacing: int = 10,
                 groups: list[tuple[str, list[str]]] | None = None,
                 fill: bool = False, one_row: bool = False) -> None:
        super().__init__()
        self.tiles = tiles
        # *one_row*: asks for room for every tile on one line, so a row
        # beside its label keeps them on one where there is room, and wraps
        # them only where there is not (the accent's dots).
        self._one_row = one_row and not groups
        self._spacing = spacing
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        if groups:
            by_key = {t.key: t for t in tiles}
            v = QVBoxLayout(self)
            v.setContentsMargins(0, 0, 0, 0)
            v.setSpacing(6)
            placed: set[str] = set()
            sets = [(head, [by_key[k] for k in keys if k in by_key])
                    for head, keys in groups]
            sets.append(("", [t for t in tiles if t.key not in
                              {k for _h, keys in groups for k in keys}]))
            for head, members in sets:
                if not members:
                    continue
                if placed:
                    v.addSpacing(8)
                if head:
                    v.addWidget(_group_head(head))
                box = _Flow(spacing, fill)
                for tile in members:
                    box.flow.addWidget(tile)
                    placed.add(tile.key)
                v.addWidget(box)
        else:
            lay = FlowLayout(self, spacing, fill)
            for tile in tiles:
                lay.addWidget(tile)
        for tile in tiles:
            self._group.addButton(tile)
            tile.clicked.connect(lambda _c=False, k=tile.key: self.picked.emit(k))
        self.set_value(current)
        sp = QSizePolicy(QSizePolicy.Policy.Preferred,
                         QSizePolicy.Policy.Preferred)
        sp.setHeightForWidth(True)
        self.setSizePolicy(sp)

    def value(self) -> str:
        tile = self._group.checkedButton()
        return tile.key if tile is not None else ""

    def set_value(self, key: str) -> None:
        for tile in self.tiles:
            if tile.key == key:
                tile.setChecked(True)
                return
        if self.tiles:
            self.tiles[0].setChecked(True)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self.layout().heightForWidth(width)

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        if not self._one_row or not self.tiles:
            return hint
        sizes = [t.sizeHint() for t in self.tiles]
        width = sum(z.width() for z in sizes) + self._spacing * (len(sizes) - 1)
        return QSize(max(hint.width(), width), max(z.height() for z in sizes))

    def refresh(self) -> None:
        for tile in self.tiles:
            tile.update()


class OneRowWhileRoom(QObject):
    """A *picker* (a ChoicePicker with *one_row*) on one line while its
    settings *row* leaves its label `LABEL_LEAST` pixels beside it and what
    stands between them (*beside*: "This profile's"), else no narrower
    than *least*, its tiles wrapping - so a narrow page (a smaller window,
    the sidebar dragged wide) never scrolls sideways, and a wide one never
    wraps them only to keep a label on one line."""

    LABEL_LEAST = 140
    GAP = 16                    # the row's spacing (SettingsCard.row)

    def __init__(self, row: QWidget, picker: ChoicePicker, least: int,
                 beside: tuple = ()) -> None:
        super().__init__(row)
        self._row, self._picker, self._least = row, picker, least
        self._beside = tuple(w for w in beside if w is not None)
        picker.setMinimumWidth(least)
        picker.setMaximumWidth(least)
        row.installEventFilter(self)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Qt's name
        if event.type() == QEvent.Type.Resize:
            self.settle()
        return False

    def settle(self) -> None:
        picker = self._picker
        if sip.isdeleted(picker) or sip.isdeleted(self._row):
            return
        one = picker.sizeHint().width()
        beside = sum(w.sizeHint().width() + self.GAP for w in self._beside
                     if not sip.isdeleted(w) and not w.isHidden())
        room = self._row.width() - self.LABEL_LEAST - beside - self.GAP
        # Wrapped, as wide as *least* alone: rows of even length (6 and 6,
        # not 7 and 5).
        want, most = (one, 16777215) if room >= one else (self._least, self._least)
        if picker.minimumWidth() != want or picker.maximumWidth() != most:
            picker.setMinimumWidth(want)
            picker.setMaximumWidth(most)


class FoldButton(QAbstractButton):
    """Words in the accent with a chevron after them - down while what it
    folds is folded, up while it is out. Drawn here, so it reads the same
    on every theme and mirrors right to left."""

    PAD, CHEVRON = 8, 12

    def __init__(self, text: str = "") -> None:
        super().__init__()
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setText(text)

    def setText(self, text: str | None) -> None:
        super().setText(text)
        self.setAccessibleName(text or "")
        self.updateGeometry()
        self.update()

    def _font(self) -> QFont:
        f = QFont(self.font())
        f.setWeight(QFont.Weight.DemiBold)
        return f

    def sizeHint(self) -> QSize:
        fm = QFontMetrics(self._font())
        return QSize(fm.horizontalAdvance(self.text()) + 2 * self.PAD + self.CHEVRON + 8,
                     max(30, fm.height() + 12))

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def enterEvent(self, event) -> None:
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:
        pr = QPainter(self)
        pr.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        if self.underMouse() or self.isDown():
            pr.setPen(Qt.PenStyle.NoPen)
            pr.setBrush(QColor(P["hover"]))
            pr.drawRoundedRect(r, corner_radius(7), corner_radius(7))
        if self.hasFocus() and self.focusPolicy() != Qt.FocusPolicy.NoFocus:
            pr.setBrush(Qt.BrushStyle.NoBrush)
            pr.setPen(QPen(QColor(P["accent"]), 1.5))
            pr.drawRoundedRect(r.adjusted(1, 1, -1, -1), corner_radius(6), corner_radius(6))
        colour = QColor(P["accent_hi"] if self.underMouse() else P["accent"])
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        text_w = self.width() - 2 * self.PAD - self.CHEVRON - 6
        text_x = self.PAD + (self.CHEVRON + 6 if rtl else 0)
        f = self._font()
        pr.setFont(f)
        pr.setPen(colour)
        flags = Qt.AlignmentFlag.AlignVCenter | (
            Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft)
        pr.drawText(QRectF(text_x, 0, text_w, self.height()), int(flags),
                    QFontMetrics(f).elidedText(self.text(), Qt.TextElideMode.ElideRight,
                                               max(0, text_w)))
        cx = self.PAD + self.CHEVRON / 2 if rtl else self.width() - self.PAD - self.CHEVRON / 2
        cy, d = self.height() / 2, 3.6
        pen = QPen(colour, 1.7)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        pr.setPen(pen)
        up = -1 if self.isChecked() else 1
        pr.drawPolyline([QPointF(cx - d, cy - up * d / 2), QPointF(cx, cy + up * d / 2),
                         QPointF(cx + d, cy - up * d / 2)])


class FoldedPicker(QWidget):
    """A ChoicePicker of many tiles kept folded (the themes): folded, a few
    of them in a row - the one chosen first, then those *showcase* names -
    to pick from as they are, with a button under them that folds every one
    out; out, they are the picker itself - one choice among all of them -
    with the button under it that folds them in again. A search for one of
    the tiles' names folds them out (``searched``) and in again once it is
    gone."""

    def __init__(self, picker: ChoicePicker, make_tile: Callable[[str], _Choice],
                 more: str, less: str, count: int = 5,
                 showcase: tuple[str, ...] = ()) -> None:
        super().__init__()
        self.picker = picker
        self._more, self._less = more, less
        self._by_search = False
        keys = [t.key for t in picker.tiles]
        self._showcase = [k for k in showcase if k in keys] + \
            [k for k in keys if k not in showcase]
        self._count = max(1, min(count, len(keys)))
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(10)
        self.row = _Flow(10, False)
        self.quick: list[_Choice] = []
        self._quick_group = QButtonGroup(self)
        self._quick_group.setExclusive(True)
        for key in self._row_keys(picker.value()):
            tile = make_tile(key)
            tile.setCheckable(True)
            self._quick_group.addButton(tile)
            tile.clicked.connect(lambda _c=False, t=tile: self._quick_clicked(t))
            self.row.flow.addWidget(tile)
            self.quick.append(tile)
        v.addWidget(self.row)
        v.addWidget(picker)
        self.button = FoldButton()
        self.button.toggled.connect(lambda on: self.set_open(on))
        v.addWidget(self.button, 0, Qt.AlignmentFlag.AlignLeading)
        picker.picked.connect(self._picked)
        self._show_row(picker.value())
        self.set_open(False)
        sp = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        sp.setHeightForWidth(True)
        self.setSizePolicy(sp)

    def _row_keys(self, current: str) -> list[str]:
        """The tiles shown folded: the one chosen, then the showcase's."""
        keys = [current] if current else []
        keys += [k for k in self._showcase if k != current]
        return keys[:self._count]

    def is_open(self) -> bool:
        return self.button.isChecked()

    def set_open(self, on: bool, by_search: bool = False) -> None:
        self._by_search = bool(on and by_search)
        if self.button.isChecked() != on:
            self.button.blockSignals(True)
            self.button.setChecked(on)
            self.button.blockSignals(False)
        self.button.setText(self._less if on else self._more)
        set_shown(self.picker, on)
        set_shown(self.row, not on)
        self.updateGeometry()

    def searched(self, needle: str) -> None:
        """Out while a search names one of the tiles; in again after, if
        the search was what folded them out."""
        terms = _words(needle or "")
        named = bool(terms) and any(all_found(terms, findable(t.text()))
                                    for t in self.picker.tiles)
        if named and not self.is_open():
            self.set_open(True, by_search=True)
        elif not named and self._by_search:
            self.set_open(False)

    def refresh(self) -> None:
        """The row's tiles drawn as their twins in the picker are (the
        accent)."""
        twins = {t.key: t for t in self.picker.tiles}
        for tile in self.quick:
            twin = twins.get(tile.key)
            if twin is not None and hasattr(twin, "accent"):
                tile.accent = twin.accent         # type: ignore[attr-defined]
            tile.update()

    def _quick_clicked(self, tile: _Choice) -> None:
        """A tile of the row picked: picked in the picker, as a click there
        would have."""
        if self.picker.value() != tile.key:
            self.picker.set_value(tile.key)
            self.picker.picked.emit(tile.key)
        tile.setChecked(True)

    def _picked(self, key: str) -> None:
        self._show_row(key)
        self._by_search = False         # a pick keeps them out as they are

    def _show_row(self, key: str) -> None:
        """*key* checked in the row - put in its first place when it is not
        there, the others moving along (a pick from the row moves nothing)."""
        twins = {t.key: t for t in self.picker.tiles}
        if key in twins and key not in [t.key for t in self.quick]:
            keys = [key] + [t.key for t in self.quick][:len(self.quick) - 1]
            for tile, k in zip(self.quick, keys, strict=False):
                tile.key = k
                name = twins[k].text()
                tile.setText(name)
                tile.setToolTip(name)
                tile.setAccessibleName(name)
        for tile in self.quick:
            tile.setChecked(tile.key == key)
        self.refresh()

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        h = self.layout().heightForWidth(width)
        return h if h > 0 else self.sizeHint().height()


# -- chips -------------------------------------------------------------------

class Chip(QPushButton):
    """An on/off choice as a small pill: filled in the accent with a tick
    when on, an outline with an empty ring when off. Still a checkable
    button - isChecked and toggled work as on a switch - so a dozen of them
    sit in two lines where as many switches made a column of rows."""

    def __init__(self, text: str, checked: bool) -> None:
        super().__init__(text)
        self.setObjectName("Chip")
        self.setCheckable(True)
        self.setChecked(checked)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(text)
        self.toggled.connect(self._mark)
        self._mark(checked)

    def _mark(self, on: bool) -> None:
        s, scale = 14, 3
        pm = QPixmap(s * scale, s * scale)
        pm.setDevicePixelRatio(float(scale))
        pm.fill(Qt.GlobalColor.transparent)
        pr = QPainter(pm)
        pr.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pen = QPen(QColor(P["text"] if on else P["muted"]))
        pen.setWidthF(1.8 if on else 1.3)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        pr.setPen(pen)
        if on:
            tick = QPainterPath()
            tick.moveTo(s * 0.2, s * 0.52)
            tick.lineTo(s * 0.42, s * 0.74)
            tick.lineTo(s * 0.82, s * 0.28)
            pr.drawPath(tick)
        else:
            pr.drawEllipse(QRectF(s * 0.18, s * 0.18, s * 0.64, s * 0.64))
        pr.end()
        self.setIcon(QIcon(pm))
        self.setIconSize(QSize(s, s))

    def refresh(self) -> None:
        """Redraw the mark in the palette now in use (after a theme change)."""
        self._mark(self.isChecked())


class ChipGroups(QWidget):
    """Chips under small headings, each group wrapping to the width."""

    def __init__(self, groups: list[tuple[str, list[Chip]]]) -> None:
        super().__init__()
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)
        self.chips: list[Chip] = []
        for i, (heading, chips) in enumerate(groups):
            if i:
                v.addSpacing(6)
            if heading:
                v.addWidget(_group_head(heading))
            box = _Flow(8, False)
            for chip in chips:
                box.flow.addWidget(chip)
                self.chips.append(chip)
            v.addWidget(box)
        sp = QSizePolicy(QSizePolicy.Policy.Preferred,
                         QSizePolicy.Policy.Preferred)
        sp.setHeightForWidth(True)
        self.setSizePolicy(sp)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self.layout().heightForWidth(width)


# -- steppers ----------------------------------------------------------------

class Stepper(QFrame):
    """A number between a minus and a plus, in one filled pill. The spin
    box's own arrows were two 8-pixel targets in a column at its edge, and
    a box beside a box when two numbers went together.

    The value is the spin box's (``value``/``setValue``/``valueChanged``);
    holding a button repeats, and the arrow keys and the wheel still step."""

    def __init__(self, spin: QSpinBox | None = None, lo: int = 0,
                 hi: int = 99, value: int = 0, width: int = 120) -> None:
        super().__init__()
        self.setObjectName("Stepper")
        self.spin = spin if spin is not None else QSpinBox()
        if spin is None:
            self.spin.setRange(lo, hi)
            self.spin.setValue(value)
        self.spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.spin.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.spin.setFrame(False)
        self.valueChanged = self.spin.valueChanged
        h = QHBoxLayout(self)
        h.setContentsMargins(2, 2, 2, 2)
        h.setSpacing(0)
        self.minus = self._button("\u2212", -1)
        self.plus = self._button("+", 1)
        h.addWidget(self.minus)
        h.addWidget(self.spin, 1)
        h.addWidget(self.plus)
        self.setFixedWidth(width)
        self.spin.valueChanged.connect(self._ends)
        self._ends()

    def _button(self, text: str, step: int) -> QToolButton:
        b = QToolButton()
        b.setText(text)
        b.setFixedSize(28, 26)
        b.setAutoRepeat(True)
        b.setAutoRepeatDelay(400)
        b.setAutoRepeatInterval(70)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        b.clicked.connect(lambda _c=False: self.spin.stepBy(step))
        return b

    def _ends(self, *_a) -> None:
        v = self.spin.value()
        self.minus.setEnabled(v > self.spin.minimum())
        self.plus.setEnabled(v < self.spin.maximum())

    def value(self) -> int:
        return self.spin.value()

    def setValue(self, value: int) -> None:
        self.spin.setValue(value)

    def setAccessibleName(self, name: str) -> None:
        super().setAccessibleName(name)
        self.spin.setAccessibleName(name)


def _offset_grid(most: int) -> list[int]:
    # Five minutes at a time up to an hour, then quarters of an hour.
    up = list(range(5, 60, 5)) + list(range(60, most + 1, 15))
    return [-v for v in reversed(up)] + [0] + up


class GridSpin(QSpinBox):
    """A spin box that steps along a list of sensible values and shows each
    in words. A stored value off the list (an older setting took anything)
    is kept until it is stepped, and the first step lands on the list. Not
    typed into: the buttons, the arrow keys and the wheel step it."""

    def __init__(self, grid: list[int], text: Callable[[int], str],
                 lo: int | None = None, hi: int | None = None) -> None:
        super().__init__()
        self._grid = sorted(grid)
        self._text = text
        self.setRange(self._grid[0] if lo is None else lo,
                      self._grid[-1] if hi is None else hi)
        self.lineEdit().setReadOnly(True)

    def textFromValue(self, value: int) -> str:
        return self._text(value)

    def valueFromText(self, text: str) -> int:
        return self.value()

    def validate(self, text: str, pos: int):
        from PyQt6.QtGui import QValidator
        return QValidator.State.Acceptable, text, pos

    def stepBy(self, steps: int) -> None:
        v = self.value()
        grid = self._grid
        for _ in range(abs(steps)):
            if steps > 0:
                i = bisect.bisect_right(grid, v)
                v = grid[i] if i < len(grid) else v
            else:
                i = bisect.bisect_left(grid, v) - 1
                v = grid[i] if i >= 0 else v
        self.setValue(v)

    def stepEnabled(self):
        flags = QAbstractSpinBox.StepEnabledFlag.StepNone
        if self.value() > self._grid[0]:
            flags |= QAbstractSpinBox.StepEnabledFlag.StepDownEnabled
        if self.value() < self._grid[-1]:
            flags |= QAbstractSpinBox.StepEnabledFlag.StepUpEnabled
        return flags

    def widest(self, values: list[int] | None = None) -> int:
        """The width of its longest text, so stepping never resizes it."""
        fm = self.fontMetrics()
        pool = self._grid if values is None else values
        return max(fm.horizontalAdvance(self._text(v))
                   for v in pool + [self.minimum(), self.maximum()])


class DurationSpin(GridSpin):
    """Minutes, signed, shown in words: "1 h 30 min later", "45 min
    earlier", or the word for none at 0. One control where a sign dropdown,
    an hours box and a minutes box made three. Steps go five minutes at a
    time under an hour and fifteen above it."""

    def __init__(self, later: str, earlier: str, none: str, hours: str,
                 minutes: str, most: int = 24 * 60 - 1) -> None:
        self._later, self._earlier, self._none = later, earlier, none
        self._hours, self._minutes = hours, minutes
        super().__init__(_offset_grid(most - most % 15), self._words,
                         -most, most)

    def _words(self, value: int) -> str:
        if value == 0:
            return self._none
        h, m = divmod(abs(value), 60)
        parts = []
        if h:
            parts.append(self._hours.format(n=h))
        if m:
            parts.append(self._minutes.format(n=m))
        return (self._later if value > 0 else self._earlier).format(
            time=" ".join(parts))


def size_text(mb: int, none: str) -> str:
    """Megabytes as people say them: 500 MB, 4.5 GB, 2 TB (decimal units,
    as the recorder counts them)."""
    if mb <= 0:
        return none
    for unit, div in (("TB", 1_000_000), ("GB", 1000)):
        if mb >= div:
            n = mb / div
            digits = 0 if abs(n - round(n)) < 0.05 else 1
            return f"{QLocale().toString(n, 'f', digits)} {unit}"
    return f"{mb} MB"


class SizeSpin(GridSpin):
    """A size in megabytes along *grid*, 0 meaning *none* ("No limit").
    *current* widens the range when a stored size is past the grid's end."""

    def __init__(self, grid: list[int], none: str, current: int = 0) -> None:
        super().__init__(grid, lambda v: size_text(v, none), 0,
                         max(max(grid), current))


class ValueSlider(QWidget):
    """A slider with its value written beside it. ``value()`` is the
    slider's position divided by *scale*."""

    def __init__(self, lo: float, hi: float, value: float, scale: int = 10,
                 text: Callable[[float], str] = str,
                 width: int = 260) -> None:
        super().__init__()
        self._scale = scale
        self._text = text
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(10)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setObjectName("SettingsSlider")
        # Tab reaches it, a click does not keep the focus: its handle lit
        # (settings_style) is the keyboard's alone.
        self.slider.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.slider.setRange(round(lo * scale), round(hi * scale))
        self.slider.setValue(round(value * scale))
        self.slider.setCursor(Qt.CursorShape.PointingHandCursor)
        self.label = QLabel()
        self.label.setObjectName("SliderValue")
        fm = self.label.fontMetrics()
        self.label.setMinimumWidth(max(
            fm.horizontalAdvance(text(v / scale))
            for v in range(self.slider.minimum(), self.slider.maximum() + 1)))
        h.addWidget(self.slider, 1)
        h.addWidget(self.label)
        self.valueChanged = self.slider.valueChanged
        self.slider.valueChanged.connect(self._show)
        self._show()
        self.setFixedWidth(width)

    def _show(self, *_a) -> None:
        self.label.setText(self._text(self.value()))

    def value(self) -> float:
        return self.slider.value() / self._scale

    def setValue(self, value: float) -> None:
        self.slider.setValue(round(value * self._scale))

    def setAccessibleName(self, name: str) -> None:
        super().setAccessibleName(name)
        self.slider.setAccessibleName(name)
