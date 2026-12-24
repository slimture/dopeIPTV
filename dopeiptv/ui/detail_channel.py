"""A live channel's part of the detail column under the video, pure
presentation (ui/mw_detail_channel.py fills it and acts on it).

* The channel card: its logo (the window's own, put in ``art``), its name
  and one line - its number where the lists show numbers, its category, how
  far back its archive reaches -, then what is on now: NOW with its times
  and the minutes left, its title, how far it got and its description in
  three lines with More; and the channel's actions: Record this programme,
  From the start (where the channel has an archive), Favorite and Show in
  the guide. Without a current programme the two small actions fit
  beside the channel name when there is room.
* The programmes after it under the days they air ("Later today",
  "Tomorrow", then the weekday), and earlier today's where the archive
  reaches them, each with Watch. A coming one shows Record and Remind me
  while the pointer or the keyboard is on it; one booked says so - REC or
  the bell. Enter, the menu key or a right click: its menu (record, remind,
  a series), as before.

Words from the guide are plain text; every control has words a screen
reader says.
"""

from __future__ import annotations

from typing import Any, Sequence

from PyQt6.QtCore import QPoint, QSize, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QProgressBar, QPushButton, QSizePolicy, QVBoxLayout,
    QWidget,
)

from ..i18n import tr
from .detail_media import ACTION_H, ActionButton, PlotText, glyph
from .mitt_page import FlowLayout
from .theme import P, corner_radius
from .widgets import plain_text

__all__ = ["ChannelCard", "ProgrammeList", "LOGO"]

#: The channel's logo in the card.
LOGO = 64
ROW_H = 44


def _text_button(words: str) -> QPushButton:
    b = QPushButton(words)
    b.setObjectName("DetailTextAction")
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.setFocusPolicy(Qt.FocusPolicy.TabFocus)
    b.setIconSize(QSize(12, 12))
    # As tall as Favorite and Show in the guide beside it, the film form's
    # buttons too: one row of one height.
    b.setFixedHeight(ACTION_H)
    b.setAccessibleName(words)
    return b


def _text_button_css() -> str:
    r = round(corner_radius(10))
    return (f"QPushButton#DetailTextAction {{ background:{P['btn']}; color:{P['text']};"
            f" border:none; border-radius:{r}px; padding:0 14px;"
            " font-size:13px; font-weight:600; }"
            f"QPushButton#DetailTextAction:hover {{ background:{P['btn_hover']}; }}"
            f"QPushButton#DetailTextAction:focus {{ border:2px solid {P['focus']}; }}")


class ChannelCard(QFrame):
    """The channel and what is on now (see the module's docstring)."""

    record_clicked = pyqtSignal()
    start_clicked = pyqtSignal()
    favorite_toggled = pyqtSignal(bool)
    guide_clicked = pyqtSignal()
    menu_requested = pyqtSignal(QPoint)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("ChannelCard")
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(12)
        top = QHBoxLayout()
        self._header = top
        self._inline = False
        self._meta = ""
        top.setSpacing(14)
        self.art = QWidget()
        self.art.setFixedSize(LOGO, LOGO)
        self.art_lay = QVBoxLayout(self.art)
        self.art_lay.setContentsMargins(0, 0, 0, 0)
        top.addWidget(self.art, 0, Qt.AlignmentFlag.AlignVCenter)
        words = QVBoxLayout()
        words.setSpacing(3)
        self.name = QLabel()
        self.name.setTextFormat(Qt.TextFormat.PlainText)
        self.name.setWordWrap(True)
        self.name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        words.addWidget(self.name)
        self.line = QLabel()
        self.line.setTextFormat(Qt.TextFormat.PlainText)
        self.line.setWordWrap(True)
        self.line.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        words.addWidget(self.line)
        top.addLayout(words, 1)
        lay.addLayout(top)

        self.now = QWidget()
        nl = QVBoxLayout(self.now)
        nl.setContentsMargins(0, 0, 0, 0)
        nl.setSpacing(6)
        head = QHBoxLayout()
        head.setSpacing(8)
        self.now_mark = QLabel(tr("detail_now"))
        self.now_mark.setTextFormat(Qt.TextFormat.PlainText)
        head.addWidget(self.now_mark)
        self.now_time = QLabel()
        self.now_time.setTextFormat(Qt.TextFormat.PlainText)
        head.addWidget(self.now_time, 1)
        nl.addLayout(head)
        self.now_title = QLabel()
        self.now_title.setTextFormat(Qt.TextFormat.PlainText)
        self.now_title.setWordWrap(True)
        self.now_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        nl.addWidget(self.now_title)
        # Episode titles can be long. Leave the time its full line on narrow cards.
        self.now_facts = QLabel()
        self.now_facts.setTextFormat(Qt.TextFormat.PlainText)
        self.now_facts.setWordWrap(True)
        self.now_facts.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.now_facts.hide()
        nl.addWidget(self.now_facts)
        self.bar = QProgressBar()
        self.bar.setObjectName("EpgBar")
        self.bar.setTextVisible(False)
        self.bar.setRange(0, 100)
        self.bar.setFixedHeight(4)
        nl.addWidget(self.bar)
        self.desc = PlotText(3, 13)
        nl.addWidget(self.desc)
        lay.addWidget(self.now)

        self._acts = QWidget()
        flow = FlowLayout(self._acts, spacing=8)
        self.record = _text_button(tr("rec_record_programme"))
        self.record.clicked.connect(self.record_clicked)
        flow.addWidget(self.record)
        self.start = _text_button(tr("detail_from_start"))
        self.start.clicked.connect(self.start_clicked)
        flow.addWidget(self.start)
        self.favorite = ActionButton("star", tr("sp_favorite"), toggle=True)
        self.favorite.clicked.connect(lambda: self.favorite_toggled.emit(self.favorite.isChecked()))
        flow.addWidget(self.favorite)
        self.guide = ActionButton("guide", tr("cat_show_in_guide"))
        self.guide.clicked.connect(self.guide_clicked)
        flow.addWidget(self.guide)
        lay.addWidget(self._acts)
        # Right-click what is on now: record or remind it, as ever.
        self.now.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.now.customContextMenuRequested.connect(
            lambda pos: self.menu_requested.emit(self.now.mapToGlobal(pos)))
        self.set_now(None)
        self.restyle()

    def set_channel(self, name: str, line: str = "") -> None:
        self.name.setText(name)
        self.name.setAccessibleName(name)
        self._meta = line
        self.line.setText(line)
        self.line.setVisible(bool(line))

    def set_now(self, when: str | None, title: str = "", fraction: float = 0.0,
                desc: str = "", facts: str = "", *, no_guide: bool = False) -> None:
        """What is on now: its times and minutes left, its title, how far it
        got, its description, what the guide says of it ("S2 E5 · New");
        None: nothing known."""
        note = tr("epg_no_guide_available") if no_guide else ""
        self.line.setText(" · ".join(filter(None, (self._meta, note))))
        self.line.setVisible(bool(self.line.text()))
        if when is None:
            self.now.hide()
            return
        self.now_time.setText(when)
        self.now_facts.setText(facts)
        self.now_facts.setAccessibleName(facts)
        self.now_facts.setVisible(bool(facts))
        self.now_title.setText(title)
        self.now_title.setAccessibleName(title)
        self.set_fraction(fraction)
        self.desc.set_text(desc)
        self.now.show()

    def set_fraction(self, fraction: float) -> None:
        self.bar.setValue(max(0, min(100, round(fraction * 100))))

    def set_actions(self, record: bool, start: bool, favorite: bool | None,
                    guide: bool) -> None:
        self.record.setVisible(record)
        self.start.setVisible(start)
        self.favorite.setVisible(favorite is not None)
        if favorite is not None:
            self.favorite.blockSignals(True)
            self.favorite.setChecked(favorite)
            self.favorite.blockSignals(False)
            self.favorite.redraw()
        self.guide.setVisible(guide)
        self._acts.setVisible(record or start or favorite is not None or guide)
        self._place_actions()

    def _place_actions(self) -> None:
        # Keep the same buttons, focus and signal connections at every width.
        inline = (self.now.isHidden() and self.record.isHidden() and self.start.isHidden()
                  and self.width() >= 400)
        if inline == self._inline:
            return
        self._inline = inline
        if inline:
            self.layout().removeWidget(self._acts)
            self._header.addWidget(self._acts, 0, Qt.AlignmentFlag.AlignVCenter)
        else:
            self._header.removeWidget(self._acts)
            self.layout().addWidget(self._acts)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt hook
        super().resizeEvent(event)
        self._place_actions()

    def restyle(self) -> None:
        r = round(corner_radius(12))
        self.setStyleSheet(f"QFrame#ChannelCard {{ background:{P['input']}; border:none;"
                           f" border-radius:{r}px; }}")
        self.name.setStyleSheet(f"color:{P['text']}; font-size:19px; font-weight:700;"
                                " background:transparent;")
        self.line.setStyleSheet(f"color:{P['muted']}; font-size:12px; background:transparent;")
        self.now_mark.setStyleSheet(f"color:{P['accent_ink']}; font-size:11px; font-weight:700;"
                                    " letter-spacing:1px; background:transparent;")
        self.now_time.setStyleSheet(f"color:{P['text2']}; font-size:12px; background:transparent;")
        self.now_facts.setStyleSheet(f"color:{P['accent_ink']}; font-size:12px; font-weight:600;"
                                     " background:transparent;")
        self.now_title.setStyleSheet(f"color:{P['text']}; font-size:16px; font-weight:600;"
                                     " background:transparent;")
        self.desc.restyle()
        css = _text_button_css()
        dpr = self.devicePixelRatioF() or 1.0
        self.record.setStyleSheet(css)
        self.record.setIcon(glyph("rec", 12, P["rec"], dpr))
        self.start.setStyleSheet(css)
        self.start.setIcon(glyph("start", 12, P["text2"], dpr, rtl=self.isRightToLeft()))
        for b in (self.favorite, self.guide):
            b.restyle()

    def retranslate(self) -> None:
        self.now_mark.setText(tr("detail_now"))
        for b, key in ((self.record, "rec_record_programme"), (self.start, "detail_from_start")):
            b.setText(tr(key))
            b.setAccessibleName(tr(key))
        self.favorite.set_words(tr("sp_favorite"))
        self.guide.set_words(tr("cat_show_in_guide"))


class ProgrammeRow(QFrame):
    """One programme: its time and title; for one to come Record and Remind
    me while the pointer or the keyboard is on it, or what is booked; for
    one past that the archive reaches, Watch."""

    record = pyqtSignal(object)
    remind = pyqtSignal(object)
    watch = pyqtSignal(object)
    menu = pyqtSignal(object, QPoint)

    def __init__(self, when: str, title: str, kind: str, booked: str | None,
                 data: Any, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("ProgrammeRow")
        self.kind, self.booked, self.data = kind, booked, data
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setMinimumHeight(ROW_H)
        self.setAccessibleName(f"{when} {title}".strip())
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(
            lambda pos: self.menu.emit(self.data, self.mapToGlobal(pos)))
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 4, 8, 4)
        lay.setSpacing(12)
        self.when = QLabel(when)
        self.when.setTextFormat(Qt.TextFormat.PlainText)
        self.when.setMinimumWidth(44)
        lay.addWidget(self.when)
        self.title = QLabel(title)
        self.title.setTextFormat(Qt.TextFormat.PlainText)       # the guide's words
        self.title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._full_title = title
        lay.addWidget(self.title, 1)
        self.rec_btn = self._small(tr("rec_record"), "rec", lambda: self.record.emit(self.data))
        self.remind_btn = self._small(tr("series_do_remind"), "bell",
                                      lambda: self.remind.emit(self.data))
        self.watch_btn = self._small(tr("common_watch"), "play",
                                     lambda: self.watch.emit(self.data))
        for b in (self.rec_btn, self.remind_btn, self.watch_btn):
            lay.addWidget(b)
        self.mark = QLabel()
        self.mark.setTextFormat(Qt.TextFormat.PlainText)
        lay.addWidget(self.mark)
        self._hover = False
        self.restyle()
        self._sync()

    def _small(self, words: str, icon: str, fn) -> QPushButton:
        b = QPushButton(words)
        b.setObjectName("ProgrammeAction")
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        b.setIconSize(QSize(11, 11))
        b.setAccessibleName(words)
        b.clicked.connect(fn)
        b.setProperty("glyph", icon)
        b.installEventFilter(self)
        return b

    def _sync(self) -> None:
        """Which of its parts show, from its kind, what is booked and
        whether the pointer or the keyboard is on it."""
        on = self._hover or self.hasFocus() or any(
            b.hasFocus() for b in (self.rec_btn, self.remind_btn, self.watch_btn))
        later = self.kind == "later"
        self.rec_btn.setVisible(later and on and self.booked != "rec")
        self.remind_btn.setVisible(later and on and self.booked != "remind")
        self.watch_btn.setVisible(self.kind == "past")
        words = {"rec": tr("rec_status_recording"), "remind": tr("detail_reminder_set")}.get(
            self.booked or "", "")
        self.mark.setText(words)
        self.mark.setVisible(bool(words) and not on)
        dpr = self.devicePixelRatioF() or 1.0
        if words:
            self.mark.setAccessibleName(words)
            colour = P["rec"] if self.booked == "rec" else P["warn"]
            self.mark.setStyleSheet(f"color:{colour}; font-size:12px; font-weight:600;"
                                    " background:transparent;")
        self.setProperty("on", on)
        self.style().unpolish(self)
        self.style().polish(self)
        for b in (self.rec_btn, self.remind_btn, self.watch_btn):
            kind = b.property("glyph")
            colour = P["rec"] if kind == "rec" else P["text"]
            b.setIcon(glyph(kind, 11, colour, dpr, rtl=self.isRightToLeft()))
        self._fit_title()

    def _fit_title(self) -> None:
        fm = self.title.fontMetrics()
        w = max(30, self.title.width())
        self.title.setText(fm.elidedText(self._full_title, Qt.TextElideMode.ElideRight, w))

    def restyle(self) -> None:
        r = round(corner_radius(10))
        self.setStyleSheet(
            f"QFrame#ProgrammeRow {{ background:transparent; border:none; border-radius:{r}px; }}"
            f"QFrame#ProgrammeRow[on=\"true\"] {{ background:{P['hover']}; }}"
            f"QFrame#ProgrammeRow:focus {{ border:2px solid {P['focus']}; }}"
            f"QPushButton#ProgrammeAction {{ background:{P['btn']}; color:{P['text']}; border:none;"
            " border-radius:8px; padding:0 10px; min-height:28px; font-size:12px; }"
            f"QPushButton#ProgrammeAction:hover {{ background:{P['btn_hover']}; }}"
            f"QPushButton#ProgrammeAction:focus {{ border:2px solid {P['focus']}; }}")
        past = self.kind == "past"
        self.when.setStyleSheet(f"color:{P['muted'] if past else P['accent_ink']}; font-size:13px;"
                                " font-weight:600; background:transparent;")
        self.title.setStyleSheet(f"color:{P['text2'] if past else P['text']}; font-size:13px;"
                                 " background:transparent;")

    def enterEvent(self, e) -> None:
        self._hover = True
        self._sync()
        super().enterEvent(e)

    def leaveEvent(self, e) -> None:
        self._hover = False
        self._sync()
        super().leaveEvent(e)

    def focusInEvent(self, e) -> None:
        super().focusInEvent(e)
        self._sync()

    def focusOutEvent(self, e) -> None:
        super().focusOutEvent(e)
        self._sync()

    def eventFilter(self, obj, e) -> bool:
        if e.type() in (e.Type.FocusIn, e.Type.FocusOut):
            self._sync()
        return super().eventFilter(obj, e)

    def keyPressEvent(self, e) -> None:
        k = e.key()
        if k in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space, Qt.Key.Key_Menu) or (
                k == Qt.Key.Key_F10 and e.modifiers() & Qt.KeyboardModifier.ShiftModifier):
            self.menu.emit(self.data, self.mapToGlobal(QPoint(12, self.height())))
            return
        super().keyPressEvent(e)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._fit_title()


class ProgrammeList(QWidget):
    """The programmes under their days' headings, or a calm word (the guide
    loading, none to be had)."""

    record = pyqtSignal(object)
    remind = pyqtSignal(object)
    watch = pyqtSignal(object)
    menu = pyqtSignal(object, QPoint)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("ProgrammeList")
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(0, 0, 0, 0)
        self._lay.setSpacing(2)
        self.rows: list[ProgrammeRow] = []
        self._parts: list[QWidget] = []
        self._note: QLabel | None = None
        self._heads: list[tuple[QLabel, int]] = []

    def clear(self) -> None:
        for w in self._parts:
            self._lay.removeWidget(w)
            w.hide()
            w.deleteLater()
        self._parts = []
        self.rows = []
        self._note = None
        self._heads = []

    def set_note(self, text: str) -> None:
        self.clear()
        lbl = QLabel(text)
        lbl.setTextFormat(Qt.TextFormat.PlainText)
        lbl.setWordWrap(True)
        self._lay.addWidget(lbl)
        self._parts.append(lbl)
        self._note = lbl
        self._style_words()

    def set_groups(self, groups: Sequence[tuple[str, Sequence[dict]]], note: str = "") -> None:
        """*groups*: (heading, rows) each - a row's "when", "title", "kind"
        ("later", "past", or "old": neither's buttons), "booked" (None,
        "rec", "remind") and "data" (handed back with its signals); an empty
        heading none. *note*: a calm word over them."""
        if note:
            self.set_note(note)
        else:
            self.clear()
        first = not note
        for heading, rows in groups:
            if not rows:
                continue
            if heading:
                h = QLabel(heading.upper())
                h.setTextFormat(Qt.TextFormat.PlainText)
                h.setAccessibleName(heading)
                self._lay.addWidget(h)
                self._parts.append(h)
                self._heads.append((h, 0 if first else 12))
            first = False
            for r in rows:
                row = ProgrammeRow(r.get("when", ""), r.get("title", ""), r.get("kind", "later"),
                                   r.get("booked"), r.get("data"))
                row.record.connect(self.record)
                row.remind.connect(self.remind)
                row.watch.connect(self.watch)
                row.menu.connect(self.menu)
                self._lay.addWidget(row)
                self._parts.append(row)
                self.rows.append(row)
        self._style_words()

    def _style_words(self) -> None:
        """The note and the days' headings in the theme's colours now."""
        if self._note is not None:
            self._note.setStyleSheet(
                f"color:{P['muted2']}; font-size:12px; background:transparent;")
        for h, over in self._heads:
            h.setStyleSheet(f"color:{P['muted']}; font-size:12px; font-weight:600;"
                            f" letter-spacing:1px; background:transparent;"
                            f" padding:{over}px 0 4px 0;")

    def restyle(self) -> None:
        self._style_words()
        for row in self.rows:
            row.restyle()
            row._sync()

    def tip(self, words: str) -> None:
        self.setToolTip(plain_text(words))
