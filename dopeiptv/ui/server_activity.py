"""The idle player's live TV card. No video or artwork is fetched to draw it."""
from __future__ import annotations

from PyQt6.QtCore import QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QLinearGradient, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSizePolicy, QToolButton, QVBoxLayout, QWidget

from ..i18n import tr
from .cast_card import ElidedLabel
from .theme import P, corner_radius, ink_on, tinted
from .widgets import plain_text


class ServerControls(QWidget):
    """A compact action below the player, in the scrollable info column."""

    def __init__(self) -> None:
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(2, 0, 0, 0)
        row.setSpacing(8)
        self.icon = QLabel()
        self.state = ElidedLabel()
        self.button = QPushButton()
        self.button.setCursor(Qt.CursorShape.PointingHandCursor)
        row.addWidget(self.icon)
        row.addWidget(self.state, 1)
        row.addWidget(self.button)

    def show_state(self, text: str, solo: bool, icon: QPixmap) -> None:
        self.icon.setPixmap(icon)
        self.state.setText(text)
        self.state.setToolTip(text)
        self.state.setStyleSheet(f"font-size:12px; font-weight:600; color:{P['text2']};")
        self.button.setStyleSheet("font-size:12px; padding:7px 10px;")
        self.button.setText(tr("hs_show" if solo else "hs_here"))
        self.button.setToolTip(tr("hs_show" if solo else "hs_here_hint"))
        self.show()


class ServerStream(QWidget):
    """Source and independent stop actions in the docked player."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        box = QVBoxLayout(self)
        box.setContentsMargins(6, 4, 6, 4)
        box.setSpacing(6)
        head = QHBoxLayout()
        self.icon = QLabel()
        self.origin = ElidedLabel()
        head.addWidget(self.icon)
        head.addWidget(self.origin, 1)
        box.addLayout(head)
        buttons = QHBoxLayout()
        self.here = QPushButton(tr("hs_stop_here"))
        self.host = QPushButton(tr("hs_stop_server"))
        for button in (self.here, self.host):
            button.setStyleSheet("font-size:12px; padding:6px 10px;")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            buttons.addWidget(button)
        buttons.addStretch(1)
        box.addLayout(buttons)

    def show_stream(self, name: str, title: str, may_stop: bool, icon: QPixmap,
                    *, waiting: bool = False) -> None:
        self.icon.setPixmap(icon)
        self.origin.setText(tr("hs_wait_for_host", name=name) if waiting
                            else tr("hs_stream_from", name=name) + " · " + title)
        self.origin.setToolTip(plain_text(self.origin.text()))
        self.origin.setStyleSheet(f"font-size:13px;font-weight:600;color:{P['text']};")
        self.here.setVisible(waiting or may_stop)
        self.host.setVisible(may_stop)
        self.show()

    def clear(self) -> None:
        self.hide()
        self.origin.clear()
        self.origin.setToolTip("")


class ServerActivity(QWidget):
    """One broadcast at a time, keeping the chosen one across status updates."""

    step = pyqtSignal(int)

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.hide()
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        body = QVBoxLayout(self)
        body.setContentsMargins(19, 17, 19, 17)
        body.setSpacing(3)
        head = QHBoxLayout()
        head.setSpacing(8)
        self.live = QLabel()
        self.server = ElidedLabel()
        self.number = QLabel()
        head.addWidget(self.live)
        head.addWidget(self.server, 1)
        self.stop = QPushButton(tr("hs_stop_server"))
        self.stop.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stop.setStyleSheet("font-size:12px; padding:6px 10px;")
        head.addWidget(self.stop)
        self.prev = self._arrow(-1)
        self.next = self._arrow(1)
        for part in (self.prev, self.number, self.next):
            head.addWidget(part)
        body.addLayout(head)
        body.addSpacing(10)
        self.channel = ElidedLabel()
        self.programme = ElidedLabel()
        body.addWidget(self.channel)
        body.addWidget(self.programme)
        foot = QHBoxLayout()
        foot.setContentsMargins(0, 12, 0, 0)
        foot.setSpacing(8)
        self.screen = QLabel()
        self.devices = ElidedLabel()
        self.here = QPushButton()
        self.here.setCursor(Qt.CursorShape.PointingHandCursor)
        self.join = QPushButton()
        self.join.setCursor(Qt.CursorShape.PointingHandCursor)
        foot.addWidget(self.screen)
        foot.addWidget(self.devices, 1)
        foot.addWidget(self.here)
        foot.addWidget(self.join)
        body.addLayout(foot)
        self.note = QLabel()
        self.note.setTextFormat(Qt.TextFormat.PlainText)
        self.note.setWordWrap(True)
        body.addWidget(self.note)
        self._look = None

    def _arrow(self, by: int) -> QToolButton:
        btn = QToolButton()
        btn.setFixedSize(26, 26)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.clicked.connect(lambda: self.step.emit(by))
        return btn

    def _style(self) -> None:
        look = (P["accent"], P["text"], P["text2"], P["bg"], P["ok"], corner_radius(14))
        if self._look == look:
            return
        self._look = look
        accent, text, secondary, bg, ok, _ = look
        surface, ink = tinted(accent, bg, 0.095, text)
        self._surface = surface
        _, sub = tinted(secondary, surface, 0, text)
        badge, live = tinted(ok, surface, 0.17, text)
        base = "background:transparent; border:none; padding:0;"
        self.live.setStyleSheet(f"background:{badge};color:{live};border-radius:5px;"
                                "font-size:11px;font-weight:700;padding:4px 8px;")
        self.server.setStyleSheet(base + f"color:{sub};font-size:12px;font-weight:600;")
        self.number.setStyleSheet(base + f"color:{sub};font-size:12px;")
        self.screen.setStyleSheet(base)
        self.channel.setStyleSheet(base + f"color:{text};font-size:23px;font-weight:700;")
        self.programme.setStyleSheet(base + f"color:{sub};font-size:14px;")
        self.devices.setStyleSheet(base + f"color:{sub};font-size:13px;")
        self.note.setStyleSheet(base + f"color:{sub};font-size:12px;padding-top:5px;")
        self.here.setStyleSheet(
            f"QPushButton{{background:{P['btn']};color:{text};border-radius:8px;"
            "font-size:13px;font-weight:600;padding:8px 11px;border:2px solid transparent;}"
            f"QPushButton:hover, QPushButton:focus{{border-color:{accent};}}")
        self.join.setStyleSheet(
            f"QPushButton{{background:{accent};color:{ink_on(accent)};border-radius:8px;"
            "font-size:13px;font-weight:600;padding:8px 15px;border:2px solid transparent;}"
            f"QPushButton:hover, QPushButton:focus{{border-color:{text};}}"
            f"QPushButton:pressed{{background:{ink};color:{ink_on(ink)};}}")
        for btn in (self.prev, self.next):
            btn.setStyleSheet(
                f"QToolButton{{background:{surface};color:{ink};border-radius:6px;border:0;}}"
                f"QToolButton:hover,QToolButton:focus{{background:{accent};color:{ink_on(accent)};}}")
        self.update()

    def clear(self) -> None:
        self.hide()
        for label in (self.server, self.channel, self.programme, self.devices):
            label.clear()
            label.setToolTip("")
        self.join.setAccessibleName("")

    def show_idle(self, server: str) -> None:
        """A successful status read with no visible broadcast."""
        self._style()
        self.live.setText("●")
        self.server.setText(tr("hs_head_paired", name=server))
        self.server.setToolTip(plain_text(self.server.text()))
        self.channel.clear()
        self.programme.setText(tr("toast_nothing_playing"))
        self.programme.setToolTip(plain_text(self.programme.text()))
        self.programme.show()
        self.devices.clear()
        for part in (self.prev, self.number, self.next, self.channel, self.screen,
                     self.devices, self.join, self.here, self.stop, self.note):
            part.hide()
        self.show()

    def show_channel(self, server: str, channel: str, programme: str, who: str,
                     index: int, total: int, can_join: bool, icon, *, unshared: bool = False,
                     can_move: bool = False, on_server: bool = False, media: str = "",
                     can_stop: bool = False) -> None:
        self._style()
        for part in (self.channel, self.screen, self.devices):
            part.show()
        badge = {"film": "nav_movies", "episode": "nav_series"}.get(media, "mv_live")
        self.live.setText("●  " + tr(badge))
        title = tr("phone_tv_now_playing") + " · " + tr("hs_rec_where") if on_server else tr("hs_title")
        self.server.setText(f"{title} · {server}")
        self.channel.setText(channel)
        self.programme.setText(programme)
        self.programme.setVisible(bool(programme))
        self.screen.setPixmap(icon)
        self.devices.setText(who)
        self.join.setText(tr("together_join"))
        self.join.setAccessibleName(tr("hsw_join", channel=channel))
        self.join.setVisible(can_join)
        self.here.setText(tr("hs_here"))
        self.here.setToolTip(tr("hs_here_hint"))
        self.here.setVisible(can_move)
        self.stop.setVisible(can_stop)
        self.note.setText(tr("hs_unshared") if unshared else "")
        self.note.setVisible(unshared)
        self.number.setText(f"{index + 1} / {total}")
        self.number.setVisible(total > 1)
        for btn, previous in ((self.prev, True), (self.next, False)):
            left = previous != self.isRightToLeft()
            btn.setArrowType(Qt.ArrowType.LeftArrow if left else Qt.ArrowType.RightArrow)
            btn.setAccessibleName(tr("tooltip_previous_channel" if previous else "tooltip_next_channel"))
            btn.setVisible(total > 1)
        for label in (self.server, self.channel, self.programme, self.devices):
            label.setToolTip(plain_text(label.text()))
        self.show()

    def paintEvent(self, _event) -> None:
        if self._look is None:
            return
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            wash = QLinearGradient(r.topLeft(), r.bottomRight())
            wash.setColorAt(0, QColor(self._surface))
            wash.setColorAt(1, QColor(P["pane"]))
            edge = QColor(P["accent"])
            edge.setAlpha(70)
            p.setPen(QPen(edge, 1))
            p.setBrush(wash)
            radius = corner_radius(14)
            p.drawRoundedRect(r, radius, radius)
        finally:
            p.end()
