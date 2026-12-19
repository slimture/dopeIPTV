"""Rate dopeIPTV: one to five stars, words and a name to show if the person
gives them (ui/mw_review.py opens it and sends; core/review.py is what goes).

``StarRow``: five stars, each a button a screen reader names ("4 stars") -
a click, Left and Right (mirrored right to left), Home, End or 1 to 5 picks;
Tab reaches the row once, on the star picked. ``ReviewDialog``: the stars,
the words (``review.TEXT_MAX`` characters at most) and the name
(``review.NAME_MAX``), above Send one plain line that they may be shown on
dopeiptv.org. Send is off until a star is picked. What it sends is what it
shows: on Send the words and the name are scrubbed with the person's own
values (*scrub*) and, where that hides anything, shown so with a note - Send
again sends exactly that. Sending… while the window's worker sends
(*send*), then thanks or why not with Try again (``finish``). A modified
build is offered the window, which says it cannot send.
"""

from __future__ import annotations

import math
from typing import Callable

from PyQt6.QtCore import QPointF, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (
    QAbstractButton, QDialog, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton,
    QStyleOption, QVBoxLayout, QWidget,
)

from ..core import build_check, review
from ..i18n import tr
from . import a11y, fav_icons, theme
from .feedback_dialogs import _ShownIsSent, privacy_link
from .theme import P

#: A star's box, its picture a little inside it.
STAR_BOX = 40
STAR_SIZE = 30


def star_path(rect: QRectF) -> QPainterPath:
    """A five-pointed star filling *rect*'s middle, one point up."""
    cx, cy = rect.center().x(), rect.center().y()
    outer = min(rect.width(), rect.height()) / 2
    inner = outer * 0.48
    # The star's points reach higher than its feet go low: centred by height.
    cy += outer * 0.06
    path = QPainterPath()
    for i in range(10):
        r = outer if i % 2 == 0 else inner
        a = -math.pi / 2 + i * math.pi / 5
        p = QPointF(cx + r * math.cos(a), cy + r * math.sin(a))
        if i == 0:
            path.moveTo(p)
        else:
            path.lineTo(p)
    path.closeSubpath()
    return path


def star_ink() -> str:
    """A lit star's gold, moved toward the text colour on a light theme until
    it reads on the window (fav_icons.readable)."""
    return fav_icons.readable(theme.ACCENTS["gold"][1], P.get("bg", "#121216"))


class _Star(QAbstractButton):
    """One star of a ``StarRow``: lit up to the one picked, or the one under
    the pointer."""

    def __init__(self, n: int, row: "StarRow") -> None:
        super().__init__(row)
        self.n = n
        self._row = row
        words = tr(f"review_star_{n}")
        self.setAccessibleName(words)
        self.setToolTip(words)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(STAR_BOX, STAR_BOX)
        self.clicked.connect(lambda *_a: row.pick(self.n))

    def sizeHint(self) -> QSize:
        return QSize(STAR_BOX, STAR_BOX)

    def enterEvent(self, event) -> None:
        self._row.hover(self.n)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._row.hover(0)
        super().leaveEvent(event)

    def keyPressEvent(self, event) -> None:
        if not self._row.key(event.key(), event.text()):
            super().keyPressEvent(event)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        lit = self.n <= self._row.shown()
        box = QRectF(self.rect())
        pad = (STAR_BOX - STAR_SIZE) / 2
        path = star_path(box.adjusted(pad, pad, -pad, -pad))
        if lit:
            ink = QColor(star_ink())
            if not self.isEnabled():
                ink.setAlphaF(0.55)
            p.setPen(QPen(ink, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                          Qt.PenJoinStyle.RoundJoin))
            p.setBrush(ink)
        else:
            edge = QColor(P.get("muted", "#8A8A96"))
            if not self.isEnabled():
                edge.setAlphaF(0.5)
            p.setPen(QPen(edge, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                          Qt.PenJoinStyle.RoundJoin))
            p.setBrush(QColor(P.get("btn", "#26262E")))
        p.drawPath(path)
        opt = QStyleOption()
        opt.initFrom(self)
        a11y.keyboard_ring(p, opt)
        p.end()


class StarRow(QWidget):
    """Five stars; ``value`` the one picked (0: none yet), ``changed`` as it
    changes."""

    changed = pyqtSignal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAccessibleName(tr("review_stars"))
        self._value = 0
        self._hover = 0
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(2)
        self.stars = [_Star(n, self) for n in review.STARS]
        for star in self.stars:
            row.addWidget(star)
        row.addStretch(1)
        self._roving()

    @property
    def value(self) -> int:
        return self._value

    def shown(self) -> int:
        """How many stars are lit: the one under the pointer, else the one
        picked."""
        return self._hover if self._hover and self.isEnabled() else self._value

    def hover(self, n: int) -> None:
        if n != self._hover:
            self._hover = n
            self._repaint()

    def pick(self, n: int, focus: bool = False) -> None:
        n = max(1, min(len(self.stars), int(n)))
        for star in self.stars:
            star.setChecked(star.n == n)
        if focus:
            # From a key: the keyboard's focus ring stays with it (a click
            # never asks for focus here - the star takes it itself).
            self.stars[n - 1].setFocus(Qt.FocusReason.ShortcutFocusReason)
        if n != self._value:
            self._value = n
            self._roving()
            self._repaint()
            self.changed.emit(n)

    def key(self, key: int, text: str = "") -> bool:
        """A key on a star: True when the row took it."""
        mirrored = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        now = self._value or 0
        if text in ("1", "2", "3", "4", "5"):
            self.pick(int(text), focus=True)
        elif key in (Qt.Key.Key_Right, Qt.Key.Key_Left):
            step = 1 if (key == Qt.Key.Key_Right) != mirrored else -1
            self.pick(max(1, now + step) if now else 1, focus=True)
        elif key == Qt.Key.Key_Up:
            self.pick(now + 1 if now else 1, focus=True)
        elif key == Qt.Key.Key_Down:
            self.pick(max(1, now - 1), focus=True)
        elif key == Qt.Key.Key_Home:
            self.pick(1, focus=True)
        elif key == Qt.Key.Key_End:
            self.pick(len(self.stars), focus=True)
        else:
            return False
        return True

    def _roving(self) -> None:
        """Tab reaches the row once: on the star picked, else the first; a
        click still focuses any."""
        stop = (self._value or 1) - 1
        for i, star in enumerate(self.stars):
            star.setFocusPolicy(Qt.FocusPolicy.StrongFocus if i == stop else Qt.FocusPolicy.ClickFocus)

    def _repaint(self) -> None:
        for star in self.stars:
            star.update()


class ReviewDialog(_ShownIsSent, QDialog):
    """Rate dopeIPTV (the module's docstring). *send* is called with the
    stars, words, name and selected topics once Send is pressed and they
    are as they go; the window answers with ``finish``. *scrub* is the
    person's own scrub (core/review.scrub with their values). With
    *can_send* False (a modified build) it says it cannot send."""

    def __init__(self, parent: QWidget | None = None, *,
                 send: Callable[[int, str, str, tuple[str, ...]], None] | None = None,
                 scrub: Callable[[str], str] | None = None, can_send: bool = True) -> None:
        super().__init__(parent)
        self._send = send
        self._scrub = scrub
        self.can_send = bool(can_send)
        self.sending = False
        self.done_ok = False
        self.setWindowTitle(tr("review_menu"))
        self.setMinimumWidth(520)
        col = QVBoxLayout(self)
        col.setContentsMargins(24, 20, 24, 18)
        col.setSpacing(8)

        def label(text: str, size: int = 12, colour: str = "", bold: bool = True) -> QLabel:
            lbl = QLabel(text)
            lbl.setTextFormat(Qt.TextFormat.PlainText)
            lbl.setWordWrap(True)
            lbl.setStyleSheet(f"font-size:{size}px; font-weight:{700 if bold else 400};"
                              f" color:{colour or P['muted']};")
            return lbl

        self.heading = label(tr("review_heading"), 17, P["text"])
        col.addWidget(self.heading)
        self.stars = StarRow()
        col.addWidget(self.stars)
        self.not_official: QLabel | None = None
        if not self.can_send:
            self.not_official = label(build_check.notice("reviews"), 13, P["warn"], bold=False)
            col.addWidget(self.not_official)
        col.addSpacing(4)
        self.question = label(tr("review_words"), 14, P["text"])
        col.addWidget(self.question)
        self.personal = label(tr("review_personal"), 13, P["text2"], bold=False)
        col.addWidget(self.personal)
        self.personal.setVisible(self.can_send)
        box_style = (f"background: {P['input']}; color: {P['text']};"
                     f" border: none; border-radius: 10px; padding: 8px 10px;"
                     f" selection-background-color: {P['sel']};")
        self.words = QPlainTextEdit()
        self.words.setPlaceholderText(tr("review_words_ph"))
        self.words.setAccessibleName(tr("review_words"))
        self.words.setTabChangesFocus(True)          # Tab leaves the box, never a tab in it
        self.words.setStyleSheet(f"QPlainTextEdit {{ {box_style} }}")
        self.words.setFixedHeight(80)
        self.question.setBuddy(self.words)
        col.addWidget(self.words)
        from .settings_ui import Chip
        topics_label = label(tr("review_topics") + " " + tr("review_topics_private"), 12,
                             P["text2"], bold=False)
        col.addWidget(topics_label)
        choices = QGridLayout()
        choices.setSpacing(6)
        self.topics: dict[str, QPushButton] = {}
        for i, key in enumerate(review.TOPICS):
            button = Chip(tr(f"review_topic_{key}"), False)
            button.setObjectName("FilterChip")
            button.setAutoDefault(True)
            button.setAccessibleDescription(topics_label.text())
            button.setStyleSheet("QPushButton#FilterChip { padding: 0 9px; font-weight: 500; }"
                                 f"QPushButton#FilterChip:focus {{ border-color: {P['accent']}; }}")
            self.topics[key] = button
            choices.addWidget(button, i // 3, i % 3)
        col.addLayout(choices)
        for button in self.topics.values():
            button.setMinimumWidth(button.sizeHint().width())
        col.addSpacing(4)
        name_label = label(tr("review_name"))
        col.addWidget(name_label)
        self.name = QLineEdit()
        self.name.setMaxLength(review.NAME_MAX)
        self.name.setAccessibleName(tr("review_name"))
        self.name.setStyleSheet(f"QLineEdit {{ {box_style} }}")
        name_label.setBuddy(self.name)
        col.addWidget(self.name)
        col.addSpacing(6)
        self.shown_line = label(tr("review_shown"), 12, P["text2"], bold=False)
        col.addWidget(self.shown_line)
        link = privacy_link()
        link.setAutoDefault(False)          # Enter in a field sends, never opens the policy
        col.addWidget(link, 0, Qt.AlignmentFlag.AlignLeft)
        col.addWidget(self._hidden_note())
        self.status = label("", 13, P["text"], bold=False)
        self.status.hide()
        col.addWidget(self.status)
        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 10, 0, 0)
        buttons.addStretch(1)
        self.cancel_btn = QPushButton(tr("common_cancel"))
        self.send_btn = QPushButton(tr("report_send"), objectName="Primary")
        self.send_btn.setDefault(True)      # Enter sends, once a star is picked
        self.cancel_btn.clicked.connect(self.reject)
        self.send_btn.clicked.connect(self._send_pressed)
        buttons.addWidget(self.cancel_btn)
        buttons.addWidget(self.send_btn)
        col.addLayout(buttons)
        self.stars.changed.connect(self._picked)
        self.words.textChanged.connect(self._cap_words)
        self._ready()
        self.stars.stars[0].setFocus()

    # -- what is picked and typed ------------------------------------------

    def _picked(self, stars: int) -> None:
        question = tr(f"review_question_{stars}")
        self.question.setText(question)
        self.words.setPlaceholderText(tr("review_words"))
        self.words.setAccessibleName(question + " " + tr("review_words"))
        self._ready()

    def _cap_words(self) -> None:
        text = self.words.toPlainText()
        if len(text) <= review.TEXT_MAX:
            return
        cur = self.words.textCursor()
        at = min(cur.position(), review.TEXT_MAX)
        self.words.blockSignals(True)
        self.words.setPlainText(text[:review.TEXT_MAX])
        self.words.blockSignals(False)
        cur = self.words.textCursor()
        cur.setPosition(at)
        self.words.setTextCursor(cur)

    def _ready(self) -> None:
        self.send_btn.setEnabled(self.can_send and not self.sending and not self.done_ok
                                 and self.stars.value in review.STARS)

    # -- what is sent is what is shown -----------------------------------

    def _outgoing(self) -> list:
        return [self.words]

    def shown_is_sent(self) -> bool:
        ok = super().shown_is_sent()
        if self._scrub is not None:
            name = self.name.text()
            clean = self._scrub(name)
            if clean != name:
                self.name.setText(clean[:review.NAME_MAX])
                if self.hidden_note is not None:
                    self.hidden_note.setVisible(True)
                ok = False
        return ok

    def _send_pressed(self) -> None:
        if not self.send_btn.isEnabled():
            return
        if not self.shown_is_sent():
            return
        if self.hidden_note is not None:
            self.hidden_note.hide()
        self.sending = True
        self._inputs(False)
        self._say(tr("review_sending"), P["text2"])
        self._ready()
        if self._send is not None:
            selected = tuple(k for k, button in self.topics.items() if button.isChecked())
            self._send(self.stars.value, self.words.toPlainText(), self.name.text(), selected)

    def _inputs(self, on: bool) -> None:
        self.stars.setEnabled(on)
        for button in self.topics.values():
            button.setEnabled(on)
        self.words.setReadOnly(not on)
        self.name.setReadOnly(not on)

    def _say(self, text: str, colour: str) -> None:
        self.status.setText(text)
        self.status.setStyleSheet(f"font-size:13px; color:{colour};")
        self.status.setVisible(bool(text))

    # -- how it went -------------------------------------------------------

    @staticmethod
    def why_text(outcome: str) -> str:
        """Why a review did not go, in the person's words."""
        if outcome == review.REFUSED:
            return tr("review_err_refused")
        if outcome == review.TOMORROW:
            return tr("review_err_tomorrow")
        if outcome == review.MODIFIED:
            return build_check.notice("reviews")
        return tr("review_err_later")

    def finish(self, outcome: str) -> None:
        """The answer to a Send: thanks, or why not with Try again."""
        self.sending = False
        if outcome == review.SENT:
            self.done_ok = True
            self.personal.hide()
            self._inputs(False)
            self.words.setEnabled(False)
            self.name.setEnabled(False)
            self._say(tr("review_thanks"), P["ok"])
            self.send_btn.setDefault(False)
            self.send_btn.hide()
            self.cancel_btn.setText(tr("common_close"))
            self.cancel_btn.setDefault(True)
            self.cancel_btn.setFocus()
            return
        if outcome == review.MODIFIED:
            self.can_send = False
            self.personal.hide()
            self._inputs(True)
            self._say(self.why_text(outcome), P["warn"])
            self._ready()
            return
        self._inputs(True)
        self._say(self.why_text(outcome), P["error"])
        self.send_btn.setText(tr("review_again"))
        self._ready()
        self.send_btn.setFocus()
