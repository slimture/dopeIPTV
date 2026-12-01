"""A cast member's titles at the source, a page of the middle pane, pure
presentation on ``media_cards.PlacePage`` (ui/mw_person.py fills it).

Back at the start of the header's line (the mouse's back button, Esc and
Backspace too); the person - their photo, or their initials on a disc -,
their name and how many of their titles the source has; All / Movies /
Series; their titles as posters. A click picks one - the detail column
shows it -, a double click or Enter plays a film or opens a series; nothing
starts by itself. While their films are looked up a calm word says so.
"""

from __future__ import annotations

from typing import Any, Sequence

from PyQt6.QtCore import QPoint, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import QButtonGroup, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from ..i18n import tr
from .detail_media import circle_picture, initials, tint_of
from .media_cards import Card, CardView, PageHeader, PlacePage
from .series_page import drawn_icon
from .theme import P
from .widgets import plain_text

__all__ = ["PersonPage", "FILTERS", "poster_card"]

#: The chips' keys, in their order.
FILTERS = ("all", "vod", "series")
AVATAR = 88


class PersonPage(PlacePage):
    """(See the module's docstring.) Its cards' ``data`` is the window's
    own (title row, kind)."""

    back_requested = pyqtSignal()
    picked = pyqtSignal(object)
    activated = pyqtSignal(object)
    menu_requested = pyqtSignal(object, QPoint)
    filter_changed = pyqtSignal(str)

    def __init__(self, loader: Any = None, parent=None) -> None:
        super().__init__("", scroll_whole=True, parent=parent)
        self.setObjectName("PersonPage")
        h = self.header
        self.back = QPushButton(tr("btn_back"))
        self.back.setObjectName("PersonBack")
        self.back.setFlat(True)
        self.back.setCursor(Qt.CursorShape.PointingHandCursor)
        self.back.setIconSize(QSize(16, 16))
        self.back.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.back.setFixedHeight(PageHeader.CONTROL_H)
        self.back.clicked.connect(self.back_requested)
        h.add_lead(self.back)

        who = QWidget()
        who.setObjectName("PersonWho")
        row = QHBoxLayout(who)
        row.setContentsMargins(0, 4, 0, 0)
        row.setSpacing(18)
        self.avatar = QLabel()
        self.avatar.setFixedSize(AVATAR, AVATAR)
        self.avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        row.addWidget(self.avatar, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(6)
        self.name = QLabel()
        self.name.setTextFormat(Qt.TextFormat.PlainText)
        self.name.setWordWrap(True)
        col.addWidget(self.name)
        self.line = QLabel()
        self.line.setTextFormat(Qt.TextFormat.PlainText)
        self.line.setWordWrap(True)
        col.addWidget(self.line)
        chips = QHBoxLayout()
        chips.setSpacing(8)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self.chips: dict[str, QPushButton] = {}
        for i, key in enumerate(FILTERS):
            b = QPushButton()
            b.setObjectName("FilterChip")
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            self._group.addButton(b, i)
            chips.addWidget(b)
            self.chips[key] = b
        self.chips["all"].setChecked(True)
        self._group.idClicked.connect(lambda i: self.filter_changed.emit(FILTERS[i]))
        chips.addStretch(1)
        col.addLayout(chips)
        row.addLayout(col, 1)
        self.add_fixed_row(who)

        self.note = QLabel()
        self.note.setTextFormat(Qt.TextFormat.PlainText)
        self.note.setWordWrap(True)
        self.note.hide()
        self.add_row(self.note)
        view = CardView(loader, "poster")
        view.click_plays = lambda: False
        view.current_item_changed.connect(
            lambda card: card is not None and self.picked.emit(card.data))
        view.activated.connect(lambda card: self.activated.emit(card.data))
        view.menu.connect(lambda card, at: self.menu_requested.emit(card.data, at))
        view.back.connect(self.back_requested)
        self.set_content(view)
        self.view = view
        self._picture: QPixmap | None = None
        self._who = ""
        self.set_counts(0, 0)
        self.restyle()

    # -- what it shows -------------------------------------------------------------

    def set_person(self, name: str, back: str = "") -> None:
        """A new person: their name, the way back's words ("Back to Lantern
        Bay"), no titles yet."""
        self._who = name
        self._picture = None
        self.name.setText(name)
        self.name.setAccessibleName(name)
        self.header.set_title(name)
        words = back or tr("btn_back")
        self.back.setText(words)
        self.back.setToolTip(plain_text(words))
        self.back.setAccessibleName(words)
        self.chips["all"].setChecked(True)
        self.view.set_items([])
        self.set_counts(0, 0)
        self.line.setText("")
        self._draw_avatar()

    def set_photo(self, pm: QPixmap | None) -> None:
        if pm is not None and not pm.isNull():
            self._picture = pm
            self._draw_avatar()

    def set_note(self, text: str) -> None:
        self.note.setText(text)
        self.note.setVisible(bool(text))

    def set_counts(self, films: int, series: int) -> None:
        """How many titles of theirs the source has: the line under their
        name and the chips' counts; a kind with none has no chip."""
        total = films + series
        self.chips["all"].setText(f"{tr('cat_all')} · {total}")
        self.chips["vod"].setText(f"{tr('nav_movies')} · {films}")
        self.chips["series"].setText(f"{tr('misc_series')} · {series}")
        for key, n in (("vod", films), ("series", series)):
            self.chips[key].setVisible(n > 0 and total > n)
        self.chips["all"].setVisible(total > 0 and films > 0 and series > 0)
        for b in self.chips.values():
            b.setAccessibleName(b.text())
        if total:
            self.line.setText(tr("person_titles_one") if total == 1
                              else tr("person_titles", n=total))
        self.line.setVisible(bool(total))

    def set_cards(self, cards: Sequence[Card]) -> None:
        self.view.set_items(list(cards))

    def current_filter(self) -> str:
        i = self._group.checkedId()
        return FILTERS[i] if 0 <= i < len(FILTERS) else "all"

    # -- look ----------------------------------------------------------------------

    def _draw_avatar(self) -> None:
        dpr = self.devicePixelRatioF() or 1.0
        if self._picture is not None:
            self.avatar.setText("")
            self.avatar.setStyleSheet("background:transparent;")
            self.avatar.setPixmap(circle_picture(self._picture, AVATAR, dpr))
            return
        self.avatar.setPixmap(QPixmap())
        self.avatar.setText(initials(self._who))
        self.avatar.setStyleSheet(
            f"background:{tint_of(self._who)}; color:{P['on_accent']}; border-radius:{AVATAR // 2}px;"
            " font-size:28px; font-weight:700;")

    def restyle(self) -> None:
        super().restyle()
        if not hasattr(self, "back"):
            return
        self.back.setStyleSheet(
            f"QPushButton#PersonBack {{ color:{P['text2']}; background:transparent;"
            " border:none; border-radius:8px; padding:0 10px 0 6px; font-size:13px;"
            " font-weight:600; }"
            f"QPushButton#PersonBack:hover {{ background:{P['hover']}; color:{P['text']}; }}"
            f"QPushButton#PersonBack:focus {{ border:2px solid {P['accent']}; }}")
        dpr = self.devicePixelRatioF() or 1.0
        self.back.setIcon(drawn_icon("back", 16, P["text2"], self.isRightToLeft(), dpr))
        self.name.setStyleSheet(f"color:{P['text']}; font-size:26px; font-weight:700;"
                                " background:transparent;")
        self.line.setStyleSheet(f"color:{P['text2']}; font-size:13px; background:transparent;")
        self.note.setStyleSheet(f"color:{P['muted']}; font-size:13px; background:transparent;"
                                " padding:8px 0;")
        self._draw_avatar()

    def retranslate(self) -> None:
        if not self._who:
            self.back.setText(tr("btn_back"))

    def keyPressEvent(self, e) -> None:
        if e.key() in (Qt.Key.Key_Escape, Qt.Key.Key_Backspace) and not e.modifiers():
            self.back_requested.emit()
            return
        super().keyPressEvent(e)

    def changeEvent(self, e) -> None:
        super().changeEvent(e)
        if e.type() == e.Type.LayoutDirectionChange:
            self.restyle()

    def sizeHint(self) -> QSize:
        return QSize(480, 600)

    def minimumSizeHint(self) -> QSize:
        return QSize(0, 0)


def poster_card(title: str, line: str, image: str, key: str, data: Any) -> Card:
    """A title of theirs as a poster card."""
    return Card(key=key, title=title, line=line, image=image,
                initials=initials(title), data=data)
