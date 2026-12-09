"""The guide "Watch on your phone away from home" (Settings > Home server;
services/away_guide.py decides): one question turns on what a phone needs -
server mode, WireGuard, the Xtream output -, the window then says how each
part stands in plain words, asks what the phone is called, and shows what
to do on it: install WireGuard, scan this code, turn the tunnel on, and
type this server, user name and password in an IPTV app. It says when the
phone has come in. The code and the password are shown once and forgotten
as it closes (services/server_api ``away_phone`` keeps neither)."""

from __future__ import annotations

from typing import Any, Callable

from PyQt6 import sip
from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import (
    QDialog, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSizePolicy,
    QVBoxLayout, QWidget,
)

from ..core.workers import run_async
from ..i18n import tr
from ..services import away_guide as guide
from .phone_remote import QrView
from .theme import P
from .widgets import mono_font

#: How often the guide looks at the running server.
LOOK_MS = 1000
#: Waiting longer than this for a part to start is said.
SLOW_S = 45
#: A phone's name as asked for (core/wireguard.clean_name keeps less).
NAME_MAX = 40

ASK, CHECK, NAME, PHONE = range(4)


def _label(text: str, size: int, colour: str, bold: bool = False) -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setStyleSheet(f"font-size:{size}px; color:{colour};"
                        + (" font-weight:700;" if bold else ""))
    return label


class Mark(QWidget):
    """A line's mark: a check on the theme's green, an exclamation on its
    red, or the spinner while it waits."""

    SIDE = 20

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.state = guide.WAIT
        self._t = 0
        self.setFixedSize(self.SIDE, self.SIDE)
        self._spin = QTimer(self)
        self._spin.setInterval(40)
        self._spin.timeout.connect(self._turn)

    def set_state(self, state: str) -> None:
        if state == self.state and (state != guide.WAIT or self._spin.isActive()):
            return
        self.state = state
        if state == guide.WAIT:
            self._spin.start()
        else:
            self._spin.stop()
        self.update()

    def _turn(self) -> None:
        if sip.isdeleted(self) or not self.isVisible():
            return
        self._t += 40
        self.update()

    def paintEvent(self, _event: Any) -> None:  # noqa: N802 - Qt hook
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(2, 2, self.SIDE - 4, self.SIDE - 4)
        if self.state == guide.WAIT:
            from ..media.loading_overlay import paint_spinner
            paint_spinner(p, r, 2.2, self._t)
            return
        good = self.state == guide.OK
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(P["ok"] if good else P["error"]))
        p.drawEllipse(r)
        pen = QPen(QColor("#ffffff"), 2.0)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        c = r.center()
        x, y = c.x(), c.y()
        if good:
            p.drawPolyline([QPointF(x - 4, y), QPointF(x - 1, y + 3), QPointF(x + 4.5, y - 3)])
        else:
            p.drawLine(QPointF(x, y - 4.5), QPointF(x, y + 1))
            p.drawPoint(QPointF(x, y + 4))


class Line(QWidget):
    """A mark and its words."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 2, 0, 2)
        row.setSpacing(10)
        self.mark = Mark(self)
        self.words = _label("", 13, P["text"])
        row.addWidget(self.mark, 0, Qt.AlignmentFlag.AlignTop)
        row.addWidget(self.words, 1)

    def show_check(self, state: str, words: str) -> None:
        self.mark.set_state(state)
        if self.words.text() != words:
            self.words.setText(words)
        self.words.setAccessibleName(words)


class Pages(QWidget):
    """The guide's pages, one shown, as tall as that one: a QStackedWidget
    counts every page, the phone's tall one too, and the short pages stood
    in empty room. Hidden pages take no room in a layout."""

    def __init__(self) -> None:
        super().__init__()
        self._col = QVBoxLayout(self)
        self._col.setContentsMargins(0, 0, 0, 0)
        self._pages: list[QWidget] = []
        self._now = -1

    def addWidget(self, page: QWidget) -> None:  # noqa: N802 - QStackedWidget's name
        page.setVisible(False)
        self._col.addWidget(page)
        self._pages.append(page)

    def count(self) -> int:
        return len(self._pages)

    def widget(self, i: int) -> QWidget:
        return self._pages[i]

    def currentIndex(self) -> int:  # noqa: N802 - QStackedWidget's name
        return self._now

    def currentWidget(self) -> QWidget | None:  # noqa: N802 - QStackedWidget's name
        return self._pages[self._now] if 0 <= self._now < len(self._pages) else None

    def setCurrentIndex(self, i: int) -> None:  # noqa: N802 - QStackedWidget's name
        self._now = i
        for n, page in enumerate(self._pages):
            page.setVisible(n == i)


class AwayGuide(QDialog):
    """The guide. *settings* the window's; *turn_on* writes what
    services/away_guide.turn_on says and starts it (the window's server put
    in step); *state_of* () -> (server running, could not start, wg_state
    or None, its API there); *api_of* the running server's API or None;
    *pool* the window's, for the work."""

    WIDTH = 520
    WIDE = 780

    def __init__(self, parent: Any, settings: Any, turn_on: Callable[[], set[str]],
                 state_of: Callable[[], tuple[bool, bool, dict[str, Any] | None, bool]],
                 api_of: Callable[[], Any], pool: Any) -> None:
        super().__init__(parent)
        self._settings, self._turn_on = settings, turn_on
        self._state_of, self._api_of, self._pool = state_of, api_of, pool
        self._public = ""
        self._busy = False
        self._waited = 0
        self._lines_now: list[guide.Check] = []
        self.wrote: set[str] = set()
        self.setWindowTitle(tr("guide_away_title"))
        self.setMinimumWidth(self.WIDTH)
        col = QVBoxLayout(self)
        col.setContentsMargins(24, 22, 24, 20)
        col.setSpacing(12)
        self.title = _label(tr("guide_away_title"), 17, P["text"], bold=True)
        col.addWidget(self.title)
        self.pages = Pages()
        col.addWidget(self.pages, 1)
        self.pages.addWidget(self._ask_page())
        self.pages.addWidget(self._check_page())
        self.pages.addWidget(self._name_page())
        self.pages.addWidget(self._phone_page())
        buttons = QHBoxLayout()
        self.back_btn = QPushButton(tr("btn_back"))
        self.back_btn.clicked.connect(self._back)
        self.cancel_btn = QPushButton(tr("common_cancel"))
        self.cancel_btn.clicked.connect(self.reject)
        self.next_btn = QPushButton("", objectName="Primary")
        self.next_btn.setDefault(True)
        self.next_btn.clicked.connect(self._next)
        buttons.addWidget(self.back_btn)
        buttons.addStretch(1)
        buttons.addWidget(self.cancel_btn)
        buttons.addWidget(self.next_btn)
        col.addSpacing(10)
        col.addLayout(buttons)
        self._look = QTimer(self)
        self._look.setInterval(LOOK_MS)
        self._look.timeout.connect(self._tick)
        self.resize(self.WIDTH, self.height())
        self._go(ASK if guide.missing(settings) else CHECK)

    # -- the pages ---------------------------------------------------------------------------
    def _ask_page(self) -> QWidget:
        page = QWidget()
        col = QVBoxLayout(page)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(10)
        col.addWidget(_label(tr("guide_away_intro"), 13, P["text2"]))
        self.items_head = _label(tr("guide_away_turns_on"), 13, P["text"], bold=True)
        col.addWidget(self.items_head)
        self.items: dict[str, QLabel] = {}
        for part, key in ((guide.SERVER, "guide_away_item_server"),
                          (guide.WG, "guide_away_item_wg"),
                          (guide.XTREAM, "guide_away_item_xtream")):
            item = _label("• " + tr(key), 13, P["text2"])
            item.setContentsMargins(6, 0, 0, 0)
            self.items[part] = item
            col.addWidget(item)
        col.addStretch(1)
        return page

    def _check_page(self) -> QWidget:
        page = QWidget()
        col = QVBoxLayout(page)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(6)
        self.lines = [Line(page) for _ in range(3)]
        for line in self.lines:
            col.addWidget(line)
        self.slow = _label(tr("guide_away_slow"), 12, P["muted"])
        self.slow.setVisible(False)
        col.addWidget(self.slow)
        self.anyway = _label(tr("guide_away_anyway"), 12, P["muted"])
        self.anyway.setVisible(False)
        col.addWidget(self.anyway)
        col.addStretch(1)
        return page

    def _name_page(self) -> QWidget:
        page = QWidget()
        col = QVBoxLayout(page)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(8)
        ask = _label(tr("guide_away_name"), 13, P["text"])
        col.addWidget(ask)
        self.name = QLineEdit()
        self.name.setMaxLength(NAME_MAX)
        self.name.setPlaceholderText(tr("guide_away_name_example"))
        self.name.setAccessibleName(tr("guide_away_name"))
        self.name.textChanged.connect(lambda _t: self._sync())
        self.name.returnPressed.connect(self._next)
        ask.setBuddy(self.name)
        col.addWidget(self.name)
        self.add_failed = _label("", 12, P["error"])
        self.add_failed.setVisible(False)
        col.addWidget(self.add_failed)
        col.addStretch(1)
        return page

    def _phone_page(self) -> QWidget:
        page = QWidget()
        row = QHBoxLayout(page)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(28)
        left = QVBoxLayout()
        left.setSpacing(10)
        right = QVBoxLayout()
        right.setSpacing(10)

        def step(col: QVBoxLayout, n: int, key: str) -> None:
            col.addWidget(_label(f"{n}.  {tr(key)}", 13, P["text"]))
        step(left, 1, "guide_away_step_install")
        step(left, 2, "guide_away_step_scan")
        self.code = QrView(page, side=240)
        left.addWidget(self.code, 0, Qt.AlignmentFlag.AlignHCenter)
        left.addStretch(1)
        step(right, 3, "guide_away_step_on")
        # From the home's own Wi-Fi the phone goes out to the home's address
        # and must be let back in (NAT loopback), which many routers do not.
        away = _label(tr("guide_away_try_away"), 12, P["muted"])
        away.setContentsMargins(22, 0, 0, 0)
        right.addWidget(away)
        step(right, 4, "guide_away_step_app")
        grid = QGridLayout()
        grid.setContentsMargins(22, 2, 0, 2)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(8)
        self.values: dict[str, QLabel] = {}
        for i, key in enumerate(("login_server", "login_username", "login_password")):
            name = _label(tr(key), 13, P["text2"])
            name.setWordWrap(False)
            value = QLabel("")
            value.setTextFormat(Qt.TextFormat.PlainText)
            font = mono_font()
            font.setPixelSize(15)
            value.setFont(font)
            value.setStyleSheet(f"color:{P['text']};")
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            value.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            grid.addWidget(name, i, 0)
            grid.addWidget(value, i, 1)
            self.values[key] = value
        right.addLayout(grid)
        right.addWidget(_label(tr("guide_away_once"), 12, P["muted"]))
        right.addSpacing(6)
        self.phone_line = Line(page)
        right.addWidget(self.phone_line)
        right.addStretch(1)
        row.addLayout(left, 1)
        row.addLayout(right, 1)
        return page

    # -- moving between them -------------------------------------------------------------------
    def _go(self, page: int) -> None:
        self.pages.setCurrentIndex(page)
        # As tall as the page shown (Pages), the phone's two columns wider.
        self.setMinimumWidth(self.WIDE if page == PHONE else self.WIDTH)
        todo = guide.missing(self._settings)
        if page == ASK:
            self.items_head.setVisible(bool(todo))
            for part, item in self.items.items():
                item.setVisible(part in todo)
            self.next_btn.setText(tr("guide_away_on"))
        elif page == CHECK:
            self._waited = 0
            self.next_btn.setText(tr("guide_away_add"))
        elif page == NAME:
            self.next_btn.setText(tr("onb_next"))
            self.name.setFocus()
        else:
            self.next_btn.setText(tr("common_close"))
        self._fit()
        if page in (CHECK, PHONE):
            self._look.start()
            self._tick()
        else:
            self._look.stop()
        self._sync()

    def _fit(self) -> None:
        """As tall as what it shows now (wrapped words counted)."""
        from .phone_remote import fit_height
        self.setMinimumHeight(0)
        fit_height(self)

    def showEvent(self, event: Any) -> None:  # noqa: N802 - Qt hook
        super().showEvent(event)
        self._fit()

    def _sync(self) -> None:
        page = self.pages.currentIndex()
        self.back_btn.setVisible(page == NAME)
        self.cancel_btn.setVisible(page != PHONE)
        if page == CHECK:
            self.next_btn.setEnabled(guide.ready(self._lines_now))
        elif page == NAME:
            self.next_btn.setEnabled(bool(self.name.text().strip()) and not self._busy)
            self.name.setEnabled(not self._busy)
        else:
            self.next_btn.setEnabled(True)

    def _back(self) -> None:
        if self.pages.currentIndex() == NAME and not self._busy:
            self._go(CHECK)

    def _next(self) -> None:
        page = self.pages.currentIndex()
        if page == ASK:
            self.wrote |= self._turn_on()
            self._go(CHECK)
        elif page == CHECK:
            if self.next_btn.isEnabled():
                self._go(NAME)
        elif page == NAME:
            self._add()
        else:
            self.accept()

    # -- how it stands ------------------------------------------------------------------------
    def _tick(self) -> None:
        if sip.isdeleted(self):
            return
        try:
            running, error, st, api_ready = self._state_of()
        except Exception:  # noqa: BLE001 - said as still starting
            running, error, st, api_ready = False, False, None, False
        page = self.pages.currentIndex()
        if page == CHECK:
            lines = guide.checks(running, error, st, api_ready)
            self._lines_now = lines
            for i, line in enumerate(self.lines):
                if i < len(lines):
                    c = lines[i]
                    line.show_check(c.state, tr(c.key, **c.values))
                line.setVisible(i < len(lines))
            waiting = any(c.state == guide.WAIT for c in lines)
            self._waited = self._waited + 1 if waiting else 0
            self.slow.setVisible(self._waited * LOOK_MS >= SLOW_S * 1000)
            reach_bad = any(c.part == guide.REACH and c.state == guide.BAD for c in lines)
            self.anyway.setVisible(reach_bad)
            self._sync()
            if self.isVisible():
                self._fit()
        elif page == PHONE and self._public:
            if guide.connected(st, self._public):
                self.phone_line.show_check(guide.OK, tr("guide_away_connected"))
                self._look.stop()
            else:
                self.phone_line.show_check(guide.WAIT, tr("guide_away_waiting"))

    # -- the phone ------------------------------------------------------------------------------
    def _add(self) -> None:
        name = " ".join(self.name.text().split())
        api = self._api_of()
        if not name or api is None or self._busy:
            return
        self._busy = True
        self.add_failed.setVisible(False)
        self._sync()
        run_async(self._pool, api.away_phone, self._added, lambda _m: self._failed(), name)

    def _added(self, got: Any) -> None:
        if sip.isdeleted(self):
            return
        self._busy = False
        if not isinstance(got, dict) or not got.get("config"):
            self._failed()
            return
        name = " ".join(self.name.text().split())
        self._public = str(got.get("public") or "")
        self.code.set_text(str(got["config"]), name=tr("srv_wg_code_name", name=name))
        self.values["login_server"].setText(str(got.get("server") or ""))
        self.values["login_username"].setText(str(got.get("username") or ""))
        self.values["login_password"].setText(str(got.get("password") or ""))
        del got
        self.phone_line.show_check(guide.WAIT, tr("guide_away_waiting"))
        self._go(PHONE)

    def _failed(self) -> None:
        if sip.isdeleted(self):
            return
        self._busy = False
        self.add_failed.setText(tr("srv_wg_add_failed"))
        self.add_failed.setVisible(True)
        self._sync()

    def done(self, result: int) -> None:
        self._look.stop()
        self.code.set_text("", name="")
        for value in self.values.values():
            value.setText("")
        super().done(result)
