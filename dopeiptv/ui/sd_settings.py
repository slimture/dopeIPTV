"""Settings > Guide's Schedules Direct card: the household's account signed
in or out (providers/schedules_direct.py). The password is turned into the
hash the service's API takes as it is sent and the field emptied; only the
user name and that hash are kept (AGENTS.md rule 6). Signing in asks the
service's status, off the window's thread - the one request this card makes,
and only when Sign in is pressed."""

from __future__ import annotations

from PyQt6 import sip
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QLabel, QLineEdit, QPushButton, QWidget

from ..core.workers import run_async
from ..i18n import tr
from .settings_ui import hbox
from .theme import P

#: The service's own name, as it writes it.
BRAND = "Schedules Direct"


def signed_in_words(user: str, status=None) -> str:
    if status is None:
        return tr("sd_signed_in_as", user=user)
    if not status.lineups:
        return tr("sd_no_lineup", user=user)
    return tr("sd_signed_in", user=user, n=len(status.lineups),
              date=(status.expires or "")[:10] or "?")


def build_card(page, win) -> None:
    """The card, on *page* (Settings > Guide)."""
    from ..providers import schedules_direct as sd
    acct = sd.account_of(win.settings)
    c = page.card(BRAND)
    user = QLineEdit(acct[0] if acct else "")
    user.setPlaceholderText(tr("login_username"))
    user.setAccessibleName(tr("login_username"))
    pw = QLineEdit()
    pw.setEchoMode(QLineEdit.EchoMode.Password)
    pw.setPlaceholderText(tr("login_password"))
    pw.setAccessibleName(tr("login_password"))
    sign_in = QPushButton(tr("ms_sign_in"))
    sign_out = QPushButton(tr("sd_sign_out"), objectName="Danger")
    status = QLabel(signed_in_words(acct[0]) if acct else "")
    status.setTextFormat(Qt.TextFormat.PlainText)       # the service's own words, when it says any
    status.setWordWrap(True)
    status.setStyleSheet(f"color:{P['muted']}; font-size:12px;")
    # The fields on a line of their own under the words: beside them they
    # were too narrow to read. Signed in: Sign out alone.
    fields = QWidget()
    line = hbox(user, pw, sign_in, stretch=False)
    line.setContentsMargins(0, 0, 0, 0)
    fields.setLayout(line)
    c.row(tr("set_card_account"), sign_out,
          tr("sd_hint"), below=fields,
          search=f"{BRAND} schedulesdirect guide epg xmltv lineup north america "
                 f"{tr('login_username')} {tr('login_password')}")
    c.shown_if(c.widget(status), lambda: bool(status.text()))

    def show_signed_in(on: bool) -> None:
        fields.setVisible(not on)
        sign_out.setVisible(on)
    show_signed_in(acct is not None)

    def say(text: str, colour: str = "muted") -> None:
        if sip.isdeleted(status):           # an answer after the window went
            return
        status.setText(text)
        status.setStyleSheet(f"color:{P[colour]}; font-size:12px;")
        c.refresh()

    def do_sign_in() -> None:
        name, secret = user.text().strip(), pw.text()
        if not name or not secret:
            say(tr("sd_need_both"), "error")
            return
        hashed = sd.password_hash(secret)
        pw.clear()                          # the password itself goes no further
        sign_in.setEnabled(False)
        say(tr("tmdb_checking"))

        def check():
            return sd.SdClient(name, hashed).status()

        def ok(st) -> None:
            win.settings.setValue(sd.USER_KEY, name)
            win.settings.setValue(sd.HASH_KEY, hashed)
            if not sip.isdeleted(sign_in):
                sign_in.setEnabled(True)
                show_signed_in(True)
            say(signed_in_words(name, st), "ok")

        def fail(msg) -> None:
            if not sip.isdeleted(sign_in):
                sign_in.setEnabled(True)
            say(tr("sd_failed", msg=str(msg)[:200]), "error")
        run_async(win.pool, check, ok, fail)

    def do_sign_out() -> None:
        win.settings.remove(sd.USER_KEY)
        win.settings.remove(sd.HASH_KEY)
        user.clear()
        pw.clear()
        show_signed_in(False)
        say(tr("sd_signed_out"))

    sign_in.clicked.connect(lambda _c=False: do_sign_in())
    sign_out.clicked.connect(lambda _c=False: do_sign_out())
