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

import dataclasses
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
    sa.NO_SNAP: "srv_autostart_no_snap",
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
    bp.UNKNOWN: "srv_autostart_portal_unknown",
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


def shown(text: str) -> str:
    """A path or the system's words as a label can show them: a name that
    was not UTF-8 (a lone surrogate) with its bytes written out."""
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


def why_words(why: str, path: str = "", detail: str = "") -> str:
    """Why it did not happen, in words; the system's own words after it."""
    key = WHY.get(why, "srv_autostart_failed")
    if why == sa.NO_PROGRAM and path:
        key = "srv_autostart_not_known"     # a program it would not know again
    return tr(key, path=shown(path) or "-", detail=shown(detail or why or "-")[:300])


def look_words(look: sa.Look, off_only: bool = False) -> str:
    """What the line says once the look is back: when it starts - or that
    our entry has systemd run more (still starting with the computer, or
    turned off in the system), starts another copy, or nothing. *off_only*:
    something stands in the way of turning it on, so the words offer only
    turning it off - removing our entry."""
    if look.more and not look.idle:
        # It still starts, with more: shown on, off removes ours.
        return tr("srv_autostart_more_off", path=shown(look.more))
    if look.more:
        return tr("srv_autostart_more_idle_off" if off_only else "srv_autostart_more",
                  path=shown(look.more))
    if look.on and look.other:
        return tr("srv_autostart_other_off" if off_only else "srv_autostart_other",
                  path=shown(look.other))
    if look.idle:
        return tr("srv_autostart_stale_off" if off_only else "srv_autostart_stale",
                  path=shown(look.other) or "-")
    return when_words(look)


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
            # Our unit that systemd still starts with more beside it is on
            # as far as the computer goes: shown so, turning it off removes
            # it - written again it would not count as on, the more stays.
            starts_more = bool(look.more) and not look.idle
            self.put(look.on or starts_more)
            self.say(look_words(look), warn=starts_more)
        else:
            # Something stands in the way of on: our entry, while it is
            # there - starting this copy, another, more, or nothing - shows
            # on and can still be turned off, which removes it; turned on it
            # could not be.
            ours = look.on or look.idle or bool(look.other) or bool(look.more)
            self.put(ours, enabled=ours)
            words = why_words(look.why, look.path)
            if look.other or look.idle or look.more:
                words += " " + look_words(look, off_only=True)
            self.say(words, warn=look.why not in (sa.NO_SYSTEMD, sa.NO_WAY))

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
            # Ours now starts this copy, or is gone.
            more = self.look.more
            self.look = dataclasses.replace(self.look, on=on, other="", idle=False, more="")
            # Off, with something in the way of on: it stays off.
            self.put(on, enabled=on or not self.look.why)
            self.say(when_words(self.look) if on else tr("srv_autostart_off_running"))
            if on and more:
                self.start()        # a folder beside it may still add to it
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
            if answer.outcome == bp.UNKNOWN and on:
                # Asked to start it, answer unheard: it may. Shown off as
                # before, but Reset all asks the desktop to stop it.
                self._keep(UNKNOWN)
            self.put(not on)            # as it was: nothing known changed
        self.say(tr(PORTAL.get(answer.outcome, "srv_autostart_portal_failed")), warn=True)

    def _keep(self, starts: bool | str) -> None:
        """What the portal said - yes, no, or UNKNOWN: asked to start it,
        its answer not heard -, this computer's alone (never synced, never
        in a backup)."""
        value = starts if isinstance(starts, str) else ("true" if starts else "false")
        try:
            self.settings.setValue(sa.KEY, value)
        except RuntimeError:
            pass


#: What server_autostart.KEY holds once the desktop was asked to start the
#: server and its answer was not heard: shown off, asked to stop at Reset all.
UNKNOWN = "unknown"


def _may_start(value: object) -> bool:
    """Whether what the portal last said may have it start at login: yes,
    or an answer to a yes not heard."""
    return _true(value) or str(value).strip().lower() == UNKNOWN


def _true(value: object) -> bool:
    return str(value).strip().lower() in ("true", "1")


#: How long Reset all waits for the desktop's answer in the Flatpak: a few
#: seconds, enough for a desktop that answers at once - an answer not heard
#: by then is said so (srv_autostart_reset_portal_unknown).
RESET_PORTAL_S = 10.0
#: How long Reset all's step is waited for once the app is told to quit:
#: the portal's answer could not reach a window's thread that waits.
RESET_QUIT_S = 2.0


def reset_off(portal_on: bool) -> str:
    """(off the window's thread: Reset all) Start with the computer turned
    off before the settings go - our entry removed, or in the Flatpak the
    desktop asked to start nothing (only when what it last said was yes,
    or a yes asked for was not heard: *portal_on*, read on the window's
    thread) - and "" when that is done or
    there was nothing to do; else the words to say why it still starts, or
    may. Never raises: a failure never stops the reset."""
    try:
        if sa.in_flatpak():
            if not portal_on:
                return ""
            answer = bp.request(False, tr("srv_autostart_portal_reason"), wait_s=RESET_PORTAL_S)
            if answer.outcome == bp.ALLOWED and not answer.on:
                return ""
            if answer.outcome == bp.QUIT:
                return ""
            log.warning("reset: the desktop still starts the server: %s %s",
                        answer.outcome, answer.detail)
            if answer.outcome == bp.UNKNOWN:
                return tr("srv_autostart_reset_portal_unknown")
            return tr("srv_autostart_reset_portal_failed",
                      detail=shown(answer.detail or answer.outcome)[:300])
        done = sa.disable()
        if done.ok or done.why == sa.NOT_OURS:
            # Another's entry of our name was never dopeIPTV's to turn off.
            return ""
        log.warning("reset: the server's start with the computer not removed: %s %s",
                    done.why, done.detail)
        return tr("srv_autostart_reset_failed", path=shown(done.path) or "-",
                  detail=shown(done.detail or done.why)[:300])
    except Exception as e:      # noqa: BLE001 - said, never the reset's end
        log.warning("reset: the server's start with the computer: %s", e)
        return tr("srv_autostart_reset_failed", path="-", detail=shown(str(e))[:300])


def turn_off_for_reset(parent: Any, settings: Any) -> str:
    """Reset all's step (ui/mw_settings._reset_all_settings): ``reset_off``
    on a thread of its own while the window's thread goes on - a small
    window says so only when it takes a moment, *parent* held meanwhile -;
    its words, "" for none. What the portal last said is read here, on the
    window's thread, which writes the settings; told to quit meanwhile, it
    waits RESET_QUIT_S at most and says nothing."""
    from .backup_dialogs import run_working
    portal_on = sa.in_flatpak() and _may_start(settings.value(sa.KEY, ""))
    return run_working(parent, tr("settings_reset_all"), tr("srv_autostart_reset_working"),
                       lambda: reset_off(portal_on), show_after=RESET_SHOW_MS,
                       quit_wait=RESET_QUIT_S, quit_value="")


#: How long Reset all's step runs before its small window shows (ms).
RESET_SHOW_MS = 400


def add(card: Any, settings: Any) -> Row:
    """The row on *card*: the switch, its words and the line under it; the
    look starts once the row is drawn."""
    row = Row(settings)
    widget: QWidget = card.row(tr("srv_autostart"), row.switch, tr("srv_autostart_hint"),
                               search=SEARCH, below=row.line)
    widget.autostart = row          # kept with its row, so its callbacks have it
    after_shown(widget, row.start)
    return row
