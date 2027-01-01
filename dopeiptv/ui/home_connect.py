"""Settings > Home server's windows for connecting a device to this
computer's server (ui/set_home_run.py opens them), and the small form for
pairing with a server one has already (ui/mw_home_server.py):

- ``PairDialog``, the dopeIPTV app: what the device may do, then a code and
  its QR (services/server_api ``new_pairing``, ``pair_qr`` - slow, on the
  window's pool), how long it still works, and that the device has paired.
  The code is ended as the window closes before a device took it: a code
  is a secret for its minutes, and nobody is looking at it any more.
- ``LoginDialog``, another IPTV app: the player's name, then the server,
  the user name and the password to type in it (``new_credential``) - the
  password shown once and forgotten as the window closes -, and the
  playlist's link to copy for an app that takes only a link. The Xtream
  output is turned on with the login where it was off: the window says so
  before, and the press that makes the login is the yes.
- ``MediaDialog``, Plex, Jellyfin and Emby: the addresses to type in them,
  each with Copy; the tuner's token never shown in full (``masked``).
- ``WebDialog``, a web browser: the web player turned on where it is off
  (the window says what it means first, and the press is the yes), then
  its address with Copy, Open on this computer and a QR code for a phone,
  and each browser asking to watch with Allow and Deny right there.
- ``form_dialog``: a few labelled fields and a primary button in a window
  of their own.

Every word plain text; the code, the password and the addresses read left
to right in every language."""

from __future__ import annotations

import time
from typing import Any, Callable
from urllib.parse import urlsplit

from PyQt6 import sip
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QGuiApplication
from PyQt6.QtWidgets import (
    QButtonGroup, QCheckBox, QComboBox, QDialog, QGridLayout, QHBoxLayout, QLabel,
    QLineEdit, QPushButton, QRadioButton, QSizePolicy, QVBoxLayout, QWidget,
)

from ..core.log import log
from ..core.workers import run_async
from ..i18n import tr
from .theme import P
from .widgets import mono_font

#: How often a window looks at the running server.
LOOK_MS = 1000
#: A player's name as asked for.
NAME_MAX = 40
#: What a code may let a device do, as the server names it.
SCOPES = ("watch", "record", "admin")
#: Who made a code or a login, for the server's log.
BY = "Settings in dopeIPTV's window"


def _label(text: str, size: int, colour: str, bold: bool = False) -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setStyleSheet(f"font-size:{size}px; color:{colour};"
                        + (" font-weight:700;" if bold else ""))
    return label


def _value(size: int = 15) -> QLabel:
    """A value to type elsewhere: fixed width, selectable, left to right."""
    value = QLabel("")
    value.setTextFormat(Qt.TextFormat.PlainText)
    font = mono_font()
    font.setPixelSize(size)
    value.setFont(font)
    value.setStyleSheet(f"color:{P['text']};")
    value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    value.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
    value.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
    return value


def copy_button(text_of: Callable[[], str], name: str, words: str = "") -> QPushButton:
    """Copy (or *words*): *text_of()* to the clipboard, the button saying
    so a moment. *name* what is copied, for a screen reader."""
    label = words or tr("srv_copy")
    btn = QPushButton(label)
    btn.setAccessibleName(words or tr("srv_copy_of", what=name))

    def copy() -> None:
        text = text_of()
        if not text:
            return
        QGuiApplication.clipboard().setText(text)
        btn.setText(tr("srv_copied"))
        QTimer.singleShot(1500, lambda: btn.setText(label)
                          if not sip.isdeleted(btn) else None)
    btn.clicked.connect(lambda _c=False: copy())
    return btn


def masked(address: str) -> str:
    """*address* as shown on screen: the tuner's token in its path
    (``/t/<token>``) and a ``token=`` in its query each as "…", so a picture
    of the window gives nothing away. Copy copies the whole."""
    if not address:
        return ""
    parts = urlsplit(address)
    path = parts.path
    if path.startswith("/t/"):
        rest = path[3:]
        cut = rest.find("/")
        path = "/t/…" + (rest[cut:] if cut >= 0 else "")
    query = "&".join("token=…" if q.startswith("token=") else q
                     for q in parts.query.split("&")) if parts.query else ""
    out = f"{parts.scheme}://{parts.netloc}{path}" if parts.scheme else parts.netloc + path
    return out + (f"?{query}" if query else "")


def _fit(dialog: QDialog) -> None:
    from .phone_remote import fit_height
    dialog.setMinimumHeight(0)
    fit_height(dialog)



def web_address(api: Any) -> str:
    """The web player's address on the home network (services/web_player.py),
    "" while it is off. Asked off the window's thread."""
    return web_addresses_of(api)[0]


def web_addresses_of(api: Any) -> tuple[str, str, str]:
    """The web player's address on the home network, on this computer
    (loopback) and through WireGuard's tunnel - the server's own address
    there, the one address a device away reaches, "" while WireGuard does
    not run -; ("", "", "") while it is off. Asked off the window's
    thread."""
    home = getattr(api, "home", None)
    if home is None or not getattr(getattr(home, "config", None), "web", False):
        return "", "", ""
    from ..services.web_player import ROOT, web_addresses
    every = web_addresses(home)
    away = ""
    keeper = getattr(api, "wg", None)
    try:
        if keeper is not None and keeper.running():
            ip, port = str(keeper.server_ip or ""), int(keeper.home_port or 0)
            if ip and port:
                away = f"http://{ip}:{port}{ROOT}/"
    except Exception:  # noqa: BLE001 - a tunnel stopping meanwhile: none
        away = ""
    return every[0], every[-1], away


class _Window(QDialog):
    """The look the three windows share: a heading, the body, the buttons
    at the end."""

    WIDTH = 520

    def __init__(self, parent: Any, title: str) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(self.WIDTH)
        col = QVBoxLayout(self)
        col.setContentsMargins(24, 22, 24, 20)
        col.setSpacing(12)
        self.heading = _label(title, 17, P["text"], bold=True)
        col.addWidget(self.heading)
        self.body = QVBoxLayout()
        self.body.setSpacing(10)
        col.addLayout(self.body, 1)
        self.buttons = QHBoxLayout()
        self.buttons.addStretch(1)
        col.addSpacing(8)
        col.addLayout(self.buttons)

    def showEvent(self, event: Any) -> None:  # noqa: N802 - Qt hook
        super().showEvent(event)
        _fit(self)

    def fit(self) -> None:
        if self.isVisible():
            _fit(self)


class _KidsChoice:
    """"A child's device" and which kids profile it belongs to: the box,
    the profiles, or why there are none."""

    def __init__(self, col: QVBoxLayout, profiles: list[Any]) -> None:
        self.box = QCheckBox(tr("srv_pair_kids"))
        self.profile = QComboBox()
        self.profile.setAccessibleName(tr("srv_pair_profile"))
        for p in profiles:
            self.profile.addItem(str(getattr(p, "name", "") or ""), str(getattr(p, "id", "")))
        col.addWidget(self.box)
        self.row = QWidget()
        r = QHBoxLayout(self.row)
        r.setContentsMargins(26, 0, 0, 0)
        r.addWidget(_label(tr("srv_pair_profile"), 13, P["text2"]))
        r.addWidget(self.profile, 1)
        col.addWidget(self.row)
        self.none = _label(tr("srv_pair_no_kids"), 12, P["muted"])
        self.none.setContentsMargins(26, 0, 0, 0)
        col.addWidget(self.none)
        self.none.setVisible(False)
        self.box.toggled.connect(self._ticked)
        self.sync()

    def _ticked(self, on: bool) -> None:
        """Ticked with no kids profile to belong to: why not, and unticked."""
        if on and not self.profile.count():
            self.none.setVisible(True)
            self.box.setChecked(False)
        self.sync()

    def sync(self) -> None:
        self.row.setVisible(self.box.isChecked() and self.profile.count() > 0)

    def chosen(self) -> tuple[bool, str]:
        kids = self.box.isChecked() and self.profile.count() > 0
        return kids, (str(self.profile.currentData() or "") if kids else "")


class PairDialog(_Window):
    """The dopeIPTV app: a pairing code. *api_of* the running server's API
    or None (it is starting), *pool* the window's."""

    def __init__(self, parent: Any, api_of: Callable[[], Any], pool: Any) -> None:
        super().__init__(parent, tr("srv_pair_title"))
        self.heading.setText(tr("srv_pair_what"))
        self._api_of, self._pool = api_of, pool
        self._offer: Any = None
        self._busy = False
        self._paired = False
        api = api_of()
        profiles = list(api.kids_profiles()) if api is not None else []
        # -- what it may do
        self.choose = QWidget()
        # Native macOS radio buttons can stay white on a dark app palette.
        # Keep the platform's keyboard behaviour and draw the dots in theme.
        self.choose.setStyleSheet(f"""
            QRadioButton {{ spacing: 8px; }}
            QRadioButton::indicator {{
                width: 14px; height: 14px; border-radius: 9px;
                border: 2px solid {P['muted']}; background: {P['input']};
            }}
            QRadioButton::indicator:hover, QRadioButton::indicator:focus {{
                border-color: {P['accent']};
            }}
            QRadioButton::indicator:checked {{
                border-color: {P['accent']};
                background: qradialgradient(cx:0.5, cy:0.5, radius:0.5, fx:0.5, fy:0.5,
                    stop:0.53 {P['accent']}, stop:0.67 {P['input']});
            }}
            QRadioButton::indicator:disabled {{
                border-color: {P['border_in']}; background: {P['pane']};
            }}
        """)
        col = QVBoxLayout(self.choose)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(8)
        self.scopes = QButtonGroup(self)
        for i, (scope, key) in enumerate(zip(SCOPES, ("srv_pair_watch", "srv_pair_record",
                                                      "srv_pair_admin"), strict=True)):
            radio = QRadioButton(tr(key))
            radio.setProperty("scope", scope)
            self.scopes.addButton(radio, i)
            col.addWidget(radio)
            if scope == "watch":
                radio.setChecked(True)
        col.addSpacing(6)
        self.recordings = QCheckBox(tr("hs_dev_recordings"))
        self.recordings.setToolTip(tr("hs_dev_recordings_hint"))
        self.recordings.setAccessibleDescription(tr("hs_dev_recordings_hint"))
        col.addWidget(self.recordings)
        #: What was ticked while it was the person's to tick.
        self._rec_own = False
        self.recordings.toggled.connect(lambda on: setattr(self, "_rec_own", bool(on)))
        self.control = QCheckBox(tr("srv_pair_control"))
        self.control.setToolTip(tr("srv_pair_control_hint"))
        self.control.setAccessibleDescription(tr("srv_pair_control_hint"))
        col.addWidget(self.control)
        self._control_own = False
        self.control.toggled.connect(lambda on: setattr(self, "_control_own", bool(on)))
        self.kids = _KidsChoice(col, profiles)
        self.away = QCheckBox(tr("srv_pair_away"))
        self.away_hint = _label(tr("srv_pair_away_hint"), 12, P["muted"])
        self.away_hint.setContentsMargins(26, 0, 0, 0)
        col.addWidget(self.away)
        col.addWidget(self.away_hint)
        self.away.toggled.connect(lambda _v: self._sync())
        col.addSpacing(6)
        col.addWidget(_label(tr("srv_pair_sees"), 12, P["muted"]))
        self.waiting = _label(tr("srv_starting_wait"), 12, P["muted"])
        col.addWidget(self.waiting)
        self.failed = _label(tr("srv_pair_failed"), 12, P["error"])
        self.failed.setVisible(False)
        col.addWidget(self.failed)
        self.body.addWidget(self.choose)
        # -- the code
        self.shown = QWidget()
        code_col = QVBoxLayout(self.shown)
        code_col.setContentsMargins(0, 0, 0, 0)
        code_col.setSpacing(10)
        code_col.addWidget(_label(tr("srv_pair_type"), 13, P["text2"]))
        self.code = _value(30)
        self.code.setAccessibleName(tr("hs_code"))
        code_col.addWidget(self.code)
        self.left = _label("", 12, P["muted"])
        code_col.addWidget(self.left)
        self.gives = _label("", 12, P["muted"])
        code_col.addWidget(self.gives)
        from .phone_remote import QrView
        qr_row = QHBoxLayout()
        qr_row.setSpacing(16)
        self.qr = QrView(self.shown, side=176)
        self.qr_words = _label(tr("srv_pair_qr"), 12, P["muted"])
        qr_row.addWidget(self.qr, 0, Qt.AlignmentFlag.AlignTop)
        qr_row.addWidget(self.qr_words, 1, Qt.AlignmentFlag.AlignVCenter)
        code_col.addLayout(qr_row)
        # A web browser pairs with the same code where the web player is on.
        self.web_line = _label("", 12, P["muted"])
        self.web_line.setVisible(False)
        code_col.addWidget(self.web_line)
        self.done_line = _label("", 14, P["ok"], bold=True)
        self.done_line.setVisible(False)
        code_col.addWidget(self.done_line)
        self.shown.setVisible(False)
        self.body.addWidget(self.shown)
        # -- buttons
        self.end_btn = QPushButton(tr("srv_pair_end"))
        self.end_btn.setAutoDefault(False)      # Enter never ends a code just made
        self.end_btn.clicked.connect(self._end)
        self.cancel_btn = QPushButton(tr("common_cancel"))
        self.cancel_btn.clicked.connect(self.reject)
        self.go_btn = QPushButton(tr("srv_pair_new"), objectName="Primary")
        self.go_btn.setDefault(True)
        self.go_btn.clicked.connect(self._go)
        for btn in (self.end_btn, self.cancel_btn, self.go_btn):
            self.buttons.addWidget(btn)
        self.kids.box.toggled.connect(lambda _v: self._sync())
        self.scopes.buttonClicked.connect(lambda _btn: self._sync())
        self._look = QTimer(self)
        self._look.setInterval(LOOK_MS)
        self._look.timeout.connect(self._tick)
        self._look.start()
        self._sync()

    def _scope(self) -> str:
        btn = self.scopes.checkedButton()
        return str(btn.property("scope")) if btn is not None else "watch"

    def _sync(self) -> None:
        api = self._api_of()
        choosing = self._offer is None
        kids = self.kids.box.isChecked()
        for btn in self.scopes.buttons():
            btn.setEnabled(not kids)
        # What the choice above holds anyway stands ticked and held; a
        # child's device has neither. What was ticked comes back.
        for box, held, own in ((self.recordings, self._scope() != "watch", self._rec_own),
                               (self.control, self._scope() == "admin", self._control_own)):
            box.blockSignals(True)
            box.setChecked(not kids and (held or own))
            box.blockSignals(False)
            box.setEnabled(not kids and not held)
        offered = api is not None and bool(api.away_offered())
        remote = api is not None and bool(getattr(api, "remote", False))
        self.away.setVisible(offered and not remote)
        self.away_hint.setVisible(offered and not remote and self.away.isChecked())
        self.waiting.setVisible(api is None)
        # The window's title says what it is for; the heading asks.
        self.heading.setVisible(choosing)
        self.choose.setVisible(choosing)
        self.shown.setVisible(not choosing)
        self.go_btn.setVisible(choosing or not self._live())
        self.go_btn.setText(tr("srv_pair_new") if choosing else tr("srv_pair_another"))
        self.go_btn.setEnabled(api is not None and not self._busy)
        self.end_btn.setVisible(not choosing and self._live())
        self.cancel_btn.setText(tr("common_cancel") if choosing else tr("common_close"))
        # Read out with the button the focus is on: the code, then how it went.
        said = "" if choosing else self.code.text() or self.done_line.text()
        if said != self.cancel_btn.accessibleDescription():
            self.cancel_btn.setAccessibleDescription(said)
        self.fit()

    def _live(self) -> bool:
        return self._offer is not None and not self._paired and \
            self._offer.left(time.time()) > 0 and self.code.text() != ""

    def _go(self) -> None:
        if self._offer is not None:
            self._offer = None
            self._paired = False
            self._clear()
            self._sync()
            return
        api = self._api_of()
        if api is None or self._busy:
            return
        kids, profile = self.kids.chosen()
        scope = "watch" if kids else self._scope()
        scopes: tuple[str, ...] = (scope,)
        if not kids and scope != "admin" and self.control.isChecked():
            scopes += ("control",)
        if not kids and scope == "watch" and self.recordings.isChecked():
            scopes += ("recordings",)
        away = self.away.isVisible() and self.away.isChecked()
        self._busy = True
        self.failed.setVisible(False)
        self._sync()

        def work() -> tuple[Any, str | None, str]:
            offer = api.new_pairing(scopes, kids, BY, profile=profile, away=away)
            return offer, api.pair_qr(offer), web_address(api)
        run_async(self._pool, work, self._made, lambda _m: self._fail())

    def _made(self, got: Any) -> None:
        if sip.isdeleted(self):
            return
        self._busy = False
        offer, qr, web = got
        self._offer = offer
        self.web_line.setText(tr("srv_pair_web", address=web) if web else "")
        self.web_line.setVisible(bool(web))
        self.code.setText(str(offer.code))
        self.qr.set_text(qr or "", name=tr("srv_pair_title"))
        self.qr.setVisible(bool(qr))
        self.qr_words.setVisible(bool(qr))
        self.gives.setText(self._gives(offer))
        self.done_line.setVisible(False)
        self._tick()
        self._sync()
        # The button that made it is gone: on Close, not on End it.
        self.cancel_btn.setFocus()

    def _fail(self) -> None:
        if sip.isdeleted(self):
            return
        self._busy = False
        self.failed.setVisible(True)
        self._sync()

    @staticmethod
    def _gives(offer: Any) -> str:
        scopes = tuple(getattr(offer, "scopes", ()) or ())
        scope = scopes[0] if scopes else "watch"
        what = tr({"watch": "srv_pair_watch", "record": "srv_pair_record"}.get(scope,
                                                                             "srv_pair_admin"))
        words = [tr("srv_pair_gives_kids" if offer.kids else "srv_pair_gives", scope=what)
                 + ("" if offer.kids else ".")]
        if "recordings" in scopes and scope == "watch":
            words.append(tr("hs_dev_recordings") + ".")
        if getattr(offer, "away", False):
            words.append(tr("srv_pair_away_gives"))
        if "control" in scopes or "admin" in scopes:
            words.append(tr("srv_pair_control_gives"))
        return " ".join(words)

    def _tick(self) -> None:
        if sip.isdeleted(self):
            return
        offer = self._offer
        api = self._api_of()
        if offer is None or self._paired:
            if offer is None:
                self._sync()
            return
        left = offer.left(time.time())
        live = getattr(api, "pairing", None)
        now = live.live() if live is not None else None
        if now is not None and now.code == offer.code:
            self.left.setText(tr("srv_pair_left", time=f"{left // 60}:{left % 60:02d}"))
            return
        # No longer the server's code: a device took it while there was
        # time left; else it ran out or another code took its place.
        self._paired = left > 0 and now is None
        self._clear()
        self.done_line.setText(tr("srv_pair_done") if self._paired else tr("srv_pair_expired"))
        self.done_line.setStyleSheet(f"font-size:14px; font-weight:700; color:"
                                     f"{P['ok'] if self._paired else P['muted']};")
        self.done_line.setVisible(True)
        self._sync()

    def _clear(self) -> None:
        self.code.setText("")
        self.left.setText("")
        self.qr.set_text("", name="")
        self.qr.setVisible(False)
        self.qr_words.setVisible(False)
        self.web_line.setVisible(False)

    def _end(self) -> None:
        self._end_code()
        self._offer = None
        self._clear()
        self._sync()

    def _end_code(self) -> None:
        """The server's code ended, where it is still the one shown here."""
        offer, api = self._offer, self._api_of()
        if offer is None or self._paired or api is None:
            return
        try:
            now = api.pairing.live()
            if now is not None and now.code == offer.code:
                api.pairing.end()
        except Exception:  # noqa: BLE001 - it runs out by itself
            pass

    def done(self, result: int) -> None:
        self._look.stop()
        self._end_code()
        self._offer = None
        self._clear()
        super().done(result)


class LoginDialog(_Window):
    """Another IPTV app: an Xtream login. *api_of* the running server's API
    or None; *xtream_on* () whether the Xtream output is on; *turn_on* ()
    turns it on; *base_of* () the address another device types for this
    server ("" while it does not run); *playlist_of* () the playlist's
    address, for Copy."""

    def __init__(self, parent: Any, api_of: Callable[[], Any], pool: Any,
                 xtream_on: Callable[[], bool], turn_on: Callable[[], None],
                 base_of: Callable[[], str], playlist_of: Callable[[], str]) -> None:
        super().__init__(parent, tr("srv_iptv"))
        self._api_of, self._pool = api_of, pool
        self._xtream_on, self._turn_on = xtream_on, turn_on
        self._base_of, self._playlist_of = base_of, playlist_of
        self._busy = False
        self.made = False
        api = api_of()
        profiles = list(api.kids_profiles()) if api is not None else []
        # -- the player's name
        self.ask = QWidget()
        col = QVBoxLayout(self.ask)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(8)
        col.addWidget(_label(tr("srv_iptv_hint"), 13, P["text2"]))
        name_q = _label(tr("srv_login_name"), 13, P["text"], bold=True)
        col.addWidget(name_q)
        self.name = QLineEdit()
        self.name.setMaxLength(NAME_MAX)
        self.name.setPlaceholderText(tr("srv_login_name_example"))
        self.name.setAccessibleName(tr("srv_login_name"))
        name_q.setBuddy(self.name)
        self.name.textChanged.connect(lambda _t: self._sync())
        self.name.returnPressed.connect(self._make)
        col.addWidget(self.name)
        self.kids = _KidsChoice(col, profiles)
        self.turns_on = _label(tr("srv_login_turns_on"), 12, P["muted"])
        col.addWidget(self.turns_on)
        self.waiting = _label(tr("srv_starting_wait"), 12, P["muted"])
        col.addWidget(self.waiting)
        self.failed = _label("", 12, P["error"])
        self.failed.setVisible(False)
        col.addWidget(self.failed)
        self.body.addWidget(self.ask)
        # -- what to type in the app
        self.shown = QWidget()
        made_col = QVBoxLayout(self.shown)
        made_col.setContentsMargins(0, 0, 0, 0)
        made_col.setSpacing(10)
        made_col.addWidget(_label(tr("guide_away_step_app"), 13, P["text"]))
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(8)
        self.values: dict[str, QLabel] = {}
        for i, key in enumerate(("login_server", "login_username", "login_password")):
            name = _label(tr(key), 13, P["text2"])
            name.setWordWrap(False)
            value = _value()
            value.setAccessibleName(tr(key))
            grid.addWidget(name, i, 0)
            grid.addWidget(value, i, 1)
            grid.addWidget(copy_button(value.text, tr(key)), i, 2)
            self.values[key] = value
        made_col.addLayout(grid)
        made_col.addWidget(_label(tr("srv_login_shown_once"), 12, P["muted"]))
        made_col.addSpacing(4)
        made_col.addWidget(_label(tr("srv_iptv_link"), 12, P["muted"]))
        link_row = QHBoxLayout()
        link_row.addWidget(copy_button(self._playlist_of, "", tr("srv_copy_link")))
        link_row.addStretch(1)
        made_col.addLayout(link_row)
        self.shown.setVisible(False)
        self.body.addWidget(self.shown)
        # -- buttons
        self.cancel_btn = QPushButton(tr("common_cancel"))
        self.cancel_btn.clicked.connect(self.reject)
        self.go_btn = QPushButton(tr("srv_xtream_make"), objectName="Primary")
        self.go_btn.setDefault(True)
        self.go_btn.clicked.connect(self._make)
        self.buttons.addWidget(self.cancel_btn)
        self.buttons.addWidget(self.go_btn)
        self._look = QTimer(self)
        self._look.setInterval(LOOK_MS)
        self._look.timeout.connect(self._sync)
        self._look.start()
        self._sync()
        self.name.setFocus()

    def _sync(self) -> None:
        if sip.isdeleted(self):
            return
        api = self._api_of()
        asking = not self.made
        self.waiting.setVisible(asking and api is None)
        self.turns_on.setVisible(asking and not self._xtream_on())
        self.go_btn.setVisible(asking)
        self.go_btn.setEnabled(api is not None and not self._busy
                               and bool(self.name.text().strip()))
        self.name.setEnabled(not self._busy)
        self.cancel_btn.setText(tr("common_cancel") if asking else tr("common_close"))
        self.fit()

    def _make(self) -> None:
        name = " ".join(self.name.text().split())
        api = self._api_of()
        if not name or api is None or self._busy or self.made:
            return
        if not self._xtream_on():
            self._turn_on()
        kids, profile = self.kids.chosen()
        self._busy = True
        self.failed.setVisible(False)
        self._sync()
        run_async(self._pool, api.new_credential, self._made, lambda _m: self._fail(),
                  "xtream", name, kids, profile, BY)

    def _made(self, got: Any) -> None:
        if sip.isdeleted(self):
            return
        self._busy = False
        if not isinstance(got, dict) or not got.get("password"):
            self._fail()
            return
        self.made = True
        self.values["login_server"].setText(self._base_of())
        self.values["login_username"].setText(str(got.get("username") or ""))
        self.values["login_password"].setText(str(got.get("password") or ""))
        del got
        self.ask.setVisible(False)
        self.shown.setVisible(True)
        self._look.stop()
        self._sync()

    def _fail(self) -> None:
        if sip.isdeleted(self):
            return
        self._busy = False
        self.failed.setText(tr("srv_login_failed"))
        self.failed.setVisible(True)
        self._sync()

    def done(self, result: int) -> None:
        self._look.stop()
        for value in self.values.values():
            value.setText("")
        super().done(result)


class WebDialog(_Window):
    """A web browser, for someone who has never done it: the web player
    turned on here where it is off - what it means said first, the press
    the yes -, then what to do on the other device in two steps (its
    address with Copy, Open on this computer and a QR code for a phone -
    and, while WireGuard runs, the tunnel's address a device away opens;
    "Ask to watch" pressed there), and each browser asking with its code,
    Allow and Deny right here (ui/web_asks_ui.py's answers: never allowed
    by itself, Allow for a child… while the household has kids profiles).
    *api_of* the running server's API or None; *web_on* () whether the web
    player is on; *turn_on* () turns it on; *asks_of* () the browsers'
    asks, None while there is none to answer (off, a kids profile);
    *decided* () after an answer; *open_url* the browser opener."""

    def __init__(self, parent: Any, api_of: Callable[[], Any], pool: Any,
                 web_on: Callable[[], bool], turn_on: Callable[[], None],
                 asks_of: Callable[[], Any], decided: Callable[[], None],
                 open_url: Callable[[str], Any]) -> None:
        super().__init__(parent, tr("srv_web_tile"))
        self._api_of, self._pool = api_of, pool
        self._web_on, self._turn_on = web_on, turn_on
        self._asks_of, self._decided, self._open_url = asks_of, decided, open_url
        self._addresses = ("", "", "")
        self._asking = False
        self._codes: tuple[str, ...] = ()
        # -- off: what it is, and what turning it on means
        self.off = QWidget()
        off_col = QVBoxLayout(self.off)
        off_col.setContentsMargins(0, 0, 0, 0)
        off_col.setSpacing(8)
        off_col.addWidget(_label(tr("srv_web_intro"), 13, P["text2"]))
        off_col.addWidget(_label(tr("srv_web_off_note"), 12, P["muted"]))
        self.body.addWidget(self.off)
        self.waiting = _label(tr("srv_starting_wait"), 12, P["muted"])
        self.body.addWidget(self.waiting)
        # -- on: the two steps
        self.on = QWidget()
        on_col = QVBoxLayout(self.on)
        on_col.setContentsMargins(0, 0, 0, 0)
        on_col.setSpacing(10)
        on_col.addWidget(_label(tr("srv_web_step_open"), 13, P["text"], bold=True))
        self.address = _value(17)
        self.address.setAccessibleName(tr("srv_web_step_open"))
        on_col.addWidget(self.address)
        tools = QHBoxLayout()
        tools.setSpacing(8)
        self.copy_btn = copy_button(lambda: self._addresses[0], tr("srv_web_tile"))
        self.open_btn = QPushButton(tr("srv_web_open_here"))
        self.open_btn.setAccessibleName(tr("srv_web_open_here"))
        self.open_btn.clicked.connect(self._open_here)
        tools.addWidget(self.copy_btn)
        tools.addWidget(self.open_btn)
        tools.addStretch(1)
        on_col.addLayout(tools)
        from .phone_remote import QrView
        qr_row = QHBoxLayout()
        qr_row.setSpacing(16)
        self.qr = QrView(self.on, side=148)
        self.qr_words = _label(tr("srv_web_qr"), 12, P["muted"])
        qr_row.addWidget(self.qr, 0, Qt.AlignmentFlag.AlignTop)
        qr_row.addWidget(self.qr_words, 1, Qt.AlignmentFlag.AlignVCenter)
        on_col.addLayout(qr_row)
        # -- away: the tunnel's own address, while WireGuard runs
        self.away = QWidget()
        away_col = QVBoxLayout(self.away)
        away_col.setContentsMargins(0, 4, 0, 0)
        away_col.setSpacing(6)
        away_col.addWidget(_label(tr("srv_web_away"), 13, P["text2"], bold=True))
        self.away_address = _value(17)
        self.away_address.setAccessibleName(tr("srv_web_away"))
        away_col.addWidget(self.away_address)
        away_tools = QHBoxLayout()
        self.away_copy = copy_button(lambda: self._addresses[2], tr("srv_web_away"))
        away_tools.addWidget(self.away_copy)
        away_tools.addStretch(1)
        away_col.addLayout(away_tools)
        away_col.addWidget(_label(tr("srv_web_away_note", away=tr("srv_away_card")), 12,
                                  P["muted"]))
        self.away.setVisible(False)
        on_col.addWidget(self.away)
        on_col.addSpacing(6)
        on_col.addWidget(_label(tr("srv_web_step_ask", button=tr("webp_ask_go"),
                                   allow=tr("srv_allow")), 13, P["text"], bold=True))
        self.rows = QVBoxLayout()
        self.rows.setSpacing(8)
        on_col.addLayout(self.rows)
        self.none = _label(tr("srv_web_none"), 12, P["muted"])
        on_col.addWidget(self.none)
        self.done_line = _label("", 13, P["ok"], bold=True)
        self.done_line.setVisible(False)
        on_col.addWidget(self.done_line)
        self.body.addWidget(self.on)
        # -- buttons
        self.close_btn = QPushButton(tr("common_cancel"))
        self.close_btn.clicked.connect(self.reject)
        self.go_btn = QPushButton(tr("srv_web_turn_on"), objectName="Primary")
        self.go_btn.clicked.connect(self._go)
        self.buttons.addWidget(self.close_btn)
        self.buttons.addWidget(self.go_btn)
        self._look = QTimer(self)
        self._look.setInterval(LOOK_MS)
        self._look.timeout.connect(self._sync)
        self._look.start()
        self._sync()

    # -- how it stands
    def _sync(self) -> None:
        if sip.isdeleted(self):
            return
        api = self._api_of()
        on = bool(self._web_on())
        self.off.setVisible(not on)
        self.waiting.setVisible(api is None or (on and not self._addresses[0]))
        self.go_btn.setVisible(not on)
        self.go_btn.setEnabled(api is not None)
        self.go_btn.setDefault(not on)
        self.close_btn.setText(tr("common_close") if on else tr("common_cancel"))
        self.close_btn.setDefault(on)
        self.on.setVisible(on and bool(self._addresses[0]))
        if on and api is not None and not self._addresses[0] and not self._asking:
            self._asking = True
            run_async(self._pool, web_addresses_of, self._got, lambda _m: self._got(("", "", "")),
                      api)
        if on:
            self._show_asks()
        self.fit()

    def _got(self, got: tuple[str, str, str]) -> None:
        if sip.isdeleted(self):
            return
        self._asking = False
        self._addresses = got
        self.address.setText(got[0])
        self.qr.set_text(got[0])
        self.open_btn.setEnabled(bool(got[1]))
        self.away_address.setText(got[2])
        self.away.setVisible(bool(got[2]))
        self._sync()

    def _go(self) -> None:
        if self._api_of() is None or self._web_on():
            return
        self._turn_on()
        self._sync()

    def _open_here(self) -> None:
        if self._addresses[1]:
            self._open_url(self._addresses[1])

    # -- the browsers asking
    def _pending(self) -> list[Any]:
        asks = self._asks_of()
        try:
            return list(asks.pending()) if asks is not None else []
        except Exception:  # noqa: BLE001 - a server stopping meanwhile
            return []

    def _show_asks(self) -> None:
        waiting = self._pending()
        codes = tuple(a.code for a in waiting)
        self.none.setVisible(not waiting)
        if codes == self._codes:
            return
        self._codes = codes
        while self.rows.count():
            item = self.rows.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.deleteLater()
        for ask in waiting:
            self.rows.addWidget(self._row(ask))
        # The new rows' wrapped words are measured once they are laid out.
        QTimer.singleShot(0, self.fit)

    def _row(self, ask: Any) -> QWidget:
        from .web_asks_ui import where
        row = QWidget()
        row.setObjectName("WebAsk")
        row.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        row.setStyleSheet(f"QWidget#WebAsk {{ background:{P['sel']}; border-radius:10px; }}")
        col = QVBoxLayout(row)
        col.setContentsMargins(14, 10, 12, 12)
        col.setSpacing(2)
        code = _value(22)
        code.setText(str(ask.code))
        code.setAccessibleName(tr("hs_code"))
        col.addWidget(code)
        line = (tr("srv_web_from_says", where=where(str(ask.who)), browser=str(ask.browser))
                if ask.browser else tr("srv_web_from", where=where(str(ask.who))))
        col.addWidget(_label(line, 12, P["muted"]))
        col.addSpacing(8)
        lay = QHBoxLayout()
        lay.setSpacing(8)
        lay.addStretch(1)
        col.addLayout(lay)
        deny = QPushButton(tr("srv_deny"))
        deny.setAutoDefault(False)
        deny.clicked.connect(lambda _c=False, c=str(ask.code): self._answer(c, False))
        lay.addWidget(deny, 0, Qt.AlignmentFlag.AlignVCenter)
        api = self._api_of()
        profiles = list(api.kids_profiles()) if api is not None else []
        if profiles:
            kid = QPushButton(tr("webp_ask_allow_kid"))
            kid.setAutoDefault(False)
            kid.clicked.connect(lambda _c=False, c=str(ask.code), w=str(ask.who):
                                self._answer(c, True, w, kids=True))
            lay.addWidget(kid, 0, Qt.AlignmentFlag.AlignVCenter)
        allow = QPushButton(tr("srv_allow"), objectName="Primary")
        allow.setAutoDefault(False)
        allow.clicked.connect(lambda _c=False, c=str(ask.code), w=str(ask.who):
                              self._answer(c, True, w))
        lay.addWidget(allow, 0, Qt.AlignmentFlag.AlignVCenter)
        row.setAccessibleName(f"{tr('hs_code')} {ask.code}. {line}")
        return row

    def _answer(self, code: str, allow: bool, who: str = "", kids: bool = False) -> None:
        from .web_asks_ui import pick_child, where
        asks = self._asks_of()
        if asks is None:
            return
        profile = ""
        if allow and kids:
            api = self._api_of()
            profiles = list(api.kids_profiles()) if api is not None else []
            profile = pick_child(self, profiles)
            if not profile or sip.isdeleted(self):
                return                      # nothing answered: it still waits
        ok = asks.decide(code, allow, profile)
        if allow:
            self.done_line.setText(tr("srv_web_allowed", where=where(who)) if ok
                                   else tr("webp_ask_ran_out"))
            self.done_line.setStyleSheet(f"font-size:13px; font-weight:700; color:"
                                         f"{P['ok'] if ok else P['muted']};")
            self.done_line.setVisible(True)
        log.info("web player: a browser at %s %s in Settings", who or "?",
                 ("allowed" + (" (for a kids profile)" if profile else "")) if allow and ok
                 else "denied" if not allow else "not allowed (gone)")
        self._codes = ()
        self._decided()
        self._sync()

    def done(self, result: int) -> None:
        self._look.stop()
        super().done(result)


class MediaDialog(_Window):
    """Plex, Jellyfin and Emby: what to type in each. *addresses* the
    server's (home_server.addresses with ``plex``, its host and port)."""

    def __init__(self, parent: Any, addresses: dict[str, str]) -> None:
        super().__init__(parent, "Plex · Jellyfin · Emby")
        self._addresses = dict(addresses)
        self.body.addWidget(_label("Plex", 14, P["text"], bold=True))
        self.body.addWidget(_label(tr("srv_plex_steps"), 13, P["text2"]))
        self.body.addLayout(self._line("plex", "Plex"))
        self.body.addWidget(_label(tr("srv_plex_then_app"), 12, P["muted"]))
        self.body.addSpacing(6)
        self.body.addWidget(_label("Jellyfin · Emby", 14, P["text"], bold=True))
        self.body.addWidget(_label(tr("srv_jellyfin_hint"), 13, P["text2"]))
        self.body.addLayout(self._line("tuner", "HDHomeRun"))
        self.body.addLayout(self._line("guide", "XMLTV"))
        close = QPushButton(tr("common_close"), objectName="Primary")
        close.setDefault(True)
        close.clicked.connect(self.accept)
        self.buttons.addWidget(close)

    def _line(self, key: str, name: str) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(10)
        value = _value(13)
        value.setText(masked(self._addresses.get(key, "")))
        value.setAccessibleName(name)
        row.addWidget(value, 1)
        row.addWidget(copy_button(lambda: self._addresses.get(key, ""), name))
        return row


def form_dialog(parent: Any, title: str, intro: str,
                rows: list[tuple[str, str, Any]], primary: QPushButton,
                says: QLabel) -> QDialog:
    """A window of a few fields: *intro*, then each (label, hint, field - a
    widget or a layout), then *says* and *primary* beside Cancel."""
    win = _Window(parent, title)
    if intro:
        win.body.addWidget(_label(intro, 13, P["text2"]))
    for label, hint, field in rows:
        name = _label(label, 13, P["text"], bold=True)
        win.body.addWidget(name)
        if isinstance(field, QWidget):
            win.body.addWidget(field)
            name.setBuddy(field)
        else:
            win.body.addLayout(field)
        if hint:
            win.body.addWidget(_label(hint, 12, P["muted"]))
    says.setWordWrap(True)
    win.body.addWidget(says)
    cancel = QPushButton(tr("common_cancel"))
    cancel.clicked.connect(win.reject)
    primary.setDefault(True)
    win.buttons.addWidget(cancel)
    win.buttons.addWidget(primary)
    return win
