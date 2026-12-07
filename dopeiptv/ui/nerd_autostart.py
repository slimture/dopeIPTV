"""Start with the computer on server mode's card (Settings > Nerd > Remote
and automation, ui/nerd_settings._server_card): the switch and the line
under it saying when the server starts - at boot where the user's systemd
lingers, at login, at a Mac's login, at Windows' sign-in, in the Flatpak
always at login, never when the computer starts - or why it cannot start
with the computer here.

core/server_autostart.py writes and removes the system's own entry; in the
Flatpak services/background_portal.py asks the desktop. Both happen off
the window's thread - the disk, the accounts, systemctl and the registry
are read there (``look``, a moment after the row is first drawn, the
switch held until it is back), the change made there (``enable`` /
``disable``), and the portal, which waits for the person's answer, on a
thread of its own that never holds the app's exit. A change that did not
happen puts the switch back and says why in plain words.

The switch is not among the card's values: what starts with the computer
is the system's entry, never a setting synced or put back from a backup.
In the Flatpak, what the portal last said is kept in
``server_autostart.KEY`` - this computer's alone - stored on the window's
thread even when Settings was closed meanwhile.
"""
from __future__ import annotations

import threading
from typing import Any

from PyQt6 import sip
from PyQt6.QtCore import QThreadPool, Qt
from PyQt6.QtWidgets import QLabel, QWidget

from ..core import server_autostart as sa
from ..core.log import log
from ..core.workers import on_gui_thread, run_async
from ..i18n import tr
from ..services import background_portal as bp
from .settings_ui import ToggleSwitch, after_shown
from .theme import P

#: Why it cannot start with the computer, in words (core/server_autostart).
WHY = {
    sa.NO_SYSTEMD: "srv_autostart_no_systemd",
    sa.NO_WAY: "srv_autostart_no_way",
    sa.NO_PROGRAM: "srv_autostart_no_program",
    sa.TRANSLOCATED: "srv_autostart_translocated",
    sa.NOT_TRUSTED: "srv_autostart_untrusted",
    sa.BAD_PATH: "srv_autostart_bad_path",
    sa.NOT_OURS: "srv_autostart_not_ours",
    sa.FAILED: "srv_autostart_failed",
}
#: What the desktop's portal said when it did not say yes.
PORTAL = {
    bp.REFUSED: "srv_autostart_portal_refused",
    bp.CANCELLED: "srv_autostart_portal_cancelled",
    bp.NO_PORTAL: "srv_autostart_no_portal",
    bp.FAILED: "srv_autostart_portal_failed",
}
SEARCH = ("start with the computer boot login startup autostart background systemd unit "
          "LaunchAgent Run key linger --server headless NAS always on")


def when_words(look: sa.Look) -> str:
    """When the server starts, the way *look* says."""
    if look.way == sa.PORTAL:
        return tr("srv_autostart_flatpak")
    if look.way == sa.LAUNCHD:
        return tr("srv_autostart_mac")
    if look.way == sa.RUN_KEY:
        return tr("srv_autostart_windows")
    return tr("srv_autostart_boot" if look.when == sa.AT_BOOT else "srv_autostart_login")


def why_words(why: str, path: str = "", detail: str = "") -> str:
    """Why it did not happen, in words; the system's own words after it."""
    key = WHY.get(why, "srv_autostart_failed")
    return tr(key, path=path or "-", detail=(detail or why or "-")[:300])


class Row:
    """The switch and its line, and what they wait for."""

    def __init__(self, settings: Any) -> None:
        self.settings = settings
        self.flatpak = sa.in_flatpak()
        on = self.flatpak and _true(settings.value(sa.KEY, ""))
        self.switch = ToggleSwitch(on)
        self.switch.setAccessibleName(tr("srv_autostart"))
        self.switch.setEnabled(False)               # until the look is back
        self.line = QLabel(tr("srv_autostart_looking"))
        self.line.setTextFormat(Qt.TextFormat.PlainText)    # a path, the system's words
        self.line.setWordWrap(True)
        self.line.setObjectName("SettingsHint")
        self.line.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.look: sa.Look | None = None
        self.busy = False
        self.switch.toggled.connect(self._toggled)

    # -- what it shows -------------------------------------------------------

    def _alive(self) -> bool:
        return not (sip.isdeleted(self.switch) or sip.isdeleted(self.line))

    def say(self, words: str, warn: bool = False) -> None:
        if not self._alive():
            return
        self.line.setText(words)
        self.line.setStyleSheet(f"color:{P['warn']};" if warn else "")

    def put(self, on: bool, enabled: bool = True) -> None:
        """The switch as it is, its toggled signal held."""
        if not self._alive():
            return
        self.switch.blockSignals(True)
        self.switch.setChecked(on)
        self.switch.blockSignals(False)
        self.switch.setEnabled(enabled)

    # -- the look ------------------------------------------------------------

    def start(self) -> None:
        """(once the row is drawn) How it stands, read off the window's
        thread."""
        run_async(QThreadPool.globalInstance(), sa.look, self._looked, self._look_failed)

    def _looked(self, look: sa.Look) -> None:
        self.look = look
        if look.way == sa.PORTAL:
            self.put(_true(self.settings.value(sa.KEY, "")))
            self.say(when_words(look))
        elif not look.why:
            self.put(look.on)
            self.say(when_words(look))
        else:
            # Something stands in the way: our entry, while it is there,
            # can still be turned off; turned on it could not be.
            self.put(look.on, enabled=look.on)
            self.say(why_words(look.why, look.path), warn=look.why not in (sa.NO_SYSTEMD, sa.NO_WAY))

    def _look_failed(self, err: str) -> None:
        log.warning("autostart: how it stands could not be read: %s", err)
        self.put(False, enabled=False)
        self.say(why_words(sa.FAILED, detail=err), warn=True)

    # -- a change ------------------------------------------------------------

    def _toggled(self, on: bool) -> None:
        if self.busy or self.look is None:
            self.put(not on, enabled=self.switch.isEnabled())
            return
        self.busy = True
        self.switch.setEnabled(False)
        self.say(tr("srv_autostart_asking" if self.look.way == sa.PORTAL else "srv_autostart_changing"))
        if self.look.way == sa.PORTAL:
            reason = tr("srv_autostart_portal_reason")
            threading.Thread(target=self._ask_portal, args=(on, reason), daemon=True,
                             name="autostart-portal").start()
            return
        run_async(QThreadPool.globalInstance(), sa.enable if on else sa.disable,
                  lambda done: self._changed(on, done),
                  lambda err: self._changed(on, sa.Done(False, sa.FAILED, detail=err)))

    def _changed(self, on: bool, done: sa.Done) -> None:
        self.busy = False
        assert self.look is not None
        if done.ok:
            # Off, with something in the way of on: it stays off.
            self.put(on, enabled=on or not self.look.why)
            self.say(when_words(self.look) if on else tr("srv_autostart_off_running"))
            return
        log.warning("autostart: turning it %s did not happen: %s", "on" if on else "off", done.why)
        if done.why == sa.NOT_OURS:
            self.put(False, enabled=False)      # another's entry of our name: left alone
        else:
            self.put(not on)
        self.say(why_words(done.why, done.path, done.detail), warn=True)

    def _ask_portal(self, on: bool, reason: str) -> None:
        """(on a thread of its own) The desktop asked; its answer handed to
        the window's thread."""
        try:
            answer = bp.request(on, reason)
        except Exception as e:      # noqa: BLE001 - said, never a thread's traceback
            answer = bp.Answer(bp.FAILED, detail=str(e)[:300])
        if answer.outcome != bp.QUIT:
            on_gui_thread(self._portal_said, on, answer)

    def _portal_said(self, on: bool, answer: bp.Answer) -> None:
        self.busy = False
        if answer.outcome == bp.ALLOWED:
            starts = bool(answer.on)
            self._keep(starts)
            self.put(starts)
            self.say(tr("srv_autostart_flatpak") if starts else tr("srv_autostart_off_running"))
            return
        if answer.outcome == bp.REFUSED and on:
            self._keep(False)           # the desktop said no to the start at login
            self.put(False)
        else:
            self.put(not on)            # as it was: nothing known changed
        self.say(tr(PORTAL.get(answer.outcome, "srv_autostart_portal_failed")), warn=True)

    def _keep(self, starts: bool) -> None:
        """What the portal said, this computer's alone (never synced, never
        in a backup)."""
        try:
            self.settings.setValue(sa.KEY, "true" if starts else "false")
        except RuntimeError:
            pass


def _true(value: object) -> bool:
    return str(value).strip().lower() in ("true", "1")


def add(card: Any, settings: Any) -> Row:
    """The row on *card*: the switch, its words and the line under it; the
    look starts once the row is drawn."""
    row = Row(settings)
    widget: QWidget = card.row(tr("srv_autostart"), row.switch, tr("srv_autostart_hint"),
                               search=SEARCH, below=row.line)
    widget.autostart = row          # kept with its row, so its callbacks have it
    after_shown(widget, row.start)
    return row
