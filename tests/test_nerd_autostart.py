"""Start with the computer on server mode's card (ui/nerd_autostart.py):
nothing read while Settings is built, the look and every change made off
the window's thread, the switch held until the look is back and put back
- with the reason in words - when a change did not happen; in the Flatpak
the desktop's portal asked on a thread of its own and what it said kept
(server_autostart.KEY) even once Settings has closed; the switch never
among the card's stored values."""
from __future__ import annotations

import threading
import time

import pytest
from PyQt6 import sip
from PyQt6.QtCore import QSettings, QThread
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import QApplication, QDialog

from dopeiptv.core import nerd
from dopeiptv.core import server_autostart as sa
from dopeiptv.i18n import tr
from dopeiptv.services import background_portal as bp
from dopeiptv.ui import nerd_autostart as na
from dopeiptv.ui.settings_ui import ToggleSwitch


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.delenv("FLATPAK_ID", raising=False)
    s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    s.setValue("nerd_enabled", "true")
    nerd.install(s)
    yield s
    nerd.install(None)


class Calls:
    """What was asked, and on which thread."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, tuple, bool]] = []

    def stand_in(self, name: str, answer):
        def call(*args, **kwargs):
            gui = QThread.currentThread() is QApplication.instance().thread()
            self.asked.append((name, args, gui))
            return answer(*args) if callable(answer) else answer
        return call

    def names(self) -> list[str]:
        return [a[0] for a in self.asked]


def _build(settings):
    from dopeiptv.ui import nerd_settings
    from dopeiptv.ui.settings_ui import SettingsPage
    blank = lambda k, sz, c: QPixmap(sz, sz)  # noqa: E731
    page = SettingsPage("nerd", "Nerd", "")
    pages = {}
    for key in nerd_settings.PARTS:
        sp = SettingsPage(f"nerd_{key}", key.title(), "")
        sp.icon_kind, sp.icon_base = "nerd", blank
        pages[key] = sp
    dialog = QDialog()
    commit = nerd_settings.build(page, settings, dialog, pages=pages, open_page=lambda k: None)
    switch = next(w for w in pages["serve"].findChildren(ToggleSwitch)
                  if w.accessibleName() == tr("srv_autostart"))
    holder = switch.parentWidget()
    while not hasattr(holder, "autostart"):
        holder = holder.parentWidget()
    return commit, holder.autostart, (page, pages, dialog)


def _until(test, seconds: float = 5.0) -> None:
    end = time.monotonic() + seconds
    while not test():
        assert time.monotonic() < end, "waited too long"
        QApplication.processEvents()
        time.sleep(0.01)


def test_nothing_is_read_while_settings_is_built_and_the_look_is_off_the_window_s_thread(
        app, settings, monkeypatch):
    calls = Calls()
    monkeypatch.setattr(sa, "look", calls.stand_in("look", sa.Look(sa.SYSTEMD, False, when=sa.AT_LOGIN)))
    _commit, row, _keep = _build(settings)
    QApplication.processEvents()
    assert calls.asked == [], "read only once the row is drawn"
    assert not row.switch.isEnabled() and row.line.text() == tr("srv_autostart_looking")
    row.start()
    _until(lambda: row.look is not None)
    assert calls.asked == [("look", (), False)]
    assert row.switch.isEnabled() and not row.switch.isChecked()
    assert row.line.text() == tr("srv_autostart_login")


def test_on_and_off_off_the_window_s_thread(app, settings, monkeypatch):
    calls = Calls()
    monkeypatch.setattr(sa, "look", lambda: sa.Look(sa.SYSTEMD, False, when=sa.AT_BOOT))
    monkeypatch.setattr(sa, "enable", calls.stand_in("enable", sa.Done(True)))
    monkeypatch.setattr(sa, "disable", calls.stand_in("disable", sa.Done(True)))
    commit, row, _keep = _build(settings)
    row.start()
    _until(lambda: row.look is not None)
    assert row.line.text() == tr("srv_autostart_boot")
    row.switch.setChecked(True)
    assert not row.switch.isEnabled() and row.line.text() == tr("srv_autostart_changing")
    _until(lambda: not row.busy)
    assert row.switch.isChecked() and row.switch.isEnabled()
    assert row.line.text() == tr("srv_autostart_boot")
    row.switch.setChecked(False)
    _until(lambda: not row.busy)
    assert not row.switch.isChecked() and row.line.text() == tr("srv_autostart_off_running")
    assert calls.asked == [("enable", (), False), ("disable", (), False)]
    # Not a setting: nothing of it among the card's values.
    stored: dict = {}
    commit(lambda k, v: stored.__setitem__(k, v))
    assert not [k for k in stored if "autostart" in k], stored
    assert settings.value(sa.KEY) is None


def test_a_change_that_did_not_happen_puts_the_switch_back_and_says_why(app, settings, monkeypatch):
    monkeypatch.setattr(sa, "look", lambda: sa.Look(sa.SYSTEMD, False, when=sa.AT_LOGIN))
    monkeypatch.setattr(sa, "enable", lambda: sa.Done(False, sa.NOT_TRUSTED, "/home/shared/apps"))
    _commit, row, _keep = _build(settings)
    row.start()
    _until(lambda: row.look is not None)
    row.switch.setChecked(True)
    _until(lambda: not row.busy)
    assert not row.switch.isChecked()
    assert row.line.text() == tr("srv_autostart_untrusted", path="/home/shared/apps")
    # systemctl's own words after the app's.
    monkeypatch.setattr(sa, "enable", lambda: sa.Done(False, sa.FAILED, "/u", "Access denied"))
    row.switch.setChecked(True)
    _until(lambda: not row.busy)
    assert not row.switch.isChecked() and row.line.text() == tr("srv_autostart_failed", detail="Access denied")
    # An entry of our name that is not ours: left alone, and the switch with it.
    monkeypatch.setattr(sa, "enable", lambda: sa.Done(False, sa.NOT_OURS, "/u/dopeiptv-server.service"))
    row.switch.setChecked(True)
    _until(lambda: not row.busy)
    assert not row.switch.isChecked() and not row.switch.isEnabled()
    assert "/u/dopeiptv-server.service" in row.line.text()


@pytest.mark.parametrize("why", [sa.NO_SYSTEMD, sa.NO_PROGRAM, sa.NOT_OURS, sa.NOT_TRUSTED, sa.BAD_PATH])
def test_what_stands_in_the_way_is_said_and_the_switch_held(app, settings, monkeypatch, why):
    monkeypatch.setattr(sa, "look", lambda: sa.Look(sa.SYSTEMD if why != sa.NO_SYSTEMD else "", False,
                                                    why, "/p"))
    _commit, row, _keep = _build(settings)
    row.start()
    _until(lambda: row.look is not None)
    assert not row.switch.isEnabled() and not row.switch.isChecked()
    assert row.line.text() == na.why_words(why, "/p")
    assert not row.line.text().startswith("?")


def test_our_entry_with_something_in_the_way_can_still_be_turned_off(app, settings, monkeypatch):
    monkeypatch.setattr(sa, "look", lambda: sa.Look(sa.SYSTEMD, True, sa.NOT_TRUSTED, "/p"))
    monkeypatch.setattr(sa, "disable", lambda: sa.Done(True))
    _commit, row, _keep = _build(settings)
    row.start()
    _until(lambda: row.look is not None)
    assert row.switch.isEnabled() and row.switch.isChecked()
    row.switch.setChecked(False)
    _until(lambda: not row.busy)
    assert not row.switch.isChecked() and not row.switch.isEnabled()


def test_the_words_for_every_way_and_reason():
    assert na.when_words(sa.Look(sa.PORTAL)) == tr("srv_autostart_flatpak")
    assert na.when_words(sa.Look(sa.LAUNCHD)) == tr("srv_autostart_mac")
    assert na.when_words(sa.Look(sa.RUN_KEY)) == tr("srv_autostart_windows")
    assert "loginctl enable-linger" in na.when_words(sa.Look(sa.SYSTEMD, when=sa.AT_LOGIN))
    for why in (sa.NO_SYSTEMD, sa.NO_WAY, sa.NO_PROGRAM, sa.TRANSLOCATED, sa.NOT_TRUSTED, sa.BAD_PATH,
                sa.NOT_OURS, sa.FAILED):
        assert na.WHY[why] and not na.why_words(why, "/p", "d").startswith("?"), why
    for outcome in (bp.REFUSED, bp.CANCELLED, bp.NO_PORTAL, bp.FAILED):
        assert not tr(na.PORTAL[outcome]).startswith("?"), outcome
    assert "flatpak run" in tr("srv_autostart_no_portal")


# -- the Flatpak: the desktop's portal --------------------------------------------------------

@pytest.fixture
def flatpak(monkeypatch):
    monkeypatch.setenv("FLATPAK_ID", "io.github.slimture.dopeIPTV")
    monkeypatch.setattr(sa, "look", lambda: sa.Look(sa.PORTAL))

    def never(*_a, **_k):
        raise AssertionError("no systemd unit in the Flatpak")
    monkeypatch.setattr(sa, "enable", never)
    monkeypatch.setattr(sa, "disable", never)


def test_the_portal_asked_on_a_thread_of_its_own_and_its_answer_kept(app, settings, flatpak, monkeypatch):
    calls = Calls()
    answers = iter([bp.Answer(bp.ALLOWED, True), bp.Answer(bp.ALLOWED, False)])
    monkeypatch.setattr(bp, "request", calls.stand_in("request", lambda *a: next(answers)))
    _commit, row, _keep = _build(settings)
    row.start()
    _until(lambda: row.look is not None)
    assert not row.switch.isChecked() and row.line.text() == tr("srv_autostart_flatpak")
    row.switch.setChecked(True)
    assert row.line.text() == tr("srv_autostart_asking")
    _until(lambda: not row.busy)
    assert row.switch.isChecked() and settings.value(sa.KEY) == "true"
    assert row.line.text() == tr("srv_autostart_flatpak")
    row.switch.setChecked(False)
    _until(lambda: not row.busy)
    assert not row.switch.isChecked() and settings.value(sa.KEY) == "false"
    assert row.line.text() == tr("srv_autostart_off_running")
    assert [(a[1][0], a[1][1], a[2]) for a in calls.asked] == [
        (True, tr("srv_autostart_portal_reason"), False), (False, tr("srv_autostart_portal_reason"), False)]
    # What it said last is shown at the next look.
    settings.setValue(sa.KEY, "true")
    _c, again, _k = _build(settings)
    again.start()
    _until(lambda: again.look is not None)
    assert again.switch.isChecked()


@pytest.mark.parametrize("outcome,kept", [(bp.REFUSED, "false"), (bp.CANCELLED, None),
                                          (bp.NO_PORTAL, None), (bp.FAILED, None)])
def test_a_portal_that_did_not_say_yes_puts_the_switch_back(app, settings, flatpak, monkeypatch,
                                                            outcome, kept):
    monkeypatch.setattr(bp, "request", lambda on, reason: bp.Answer(outcome, False))
    _commit, row, _keep = _build(settings)
    row.start()
    _until(lambda: row.look is not None)
    row.switch.setChecked(True)
    _until(lambda: not row.busy)
    assert not row.switch.isChecked() and row.switch.isEnabled()
    assert row.line.text() == tr(na.PORTAL[outcome])
    assert settings.value(sa.KEY) == kept


def test_the_portal_s_answer_is_kept_though_settings_closed_meanwhile(app, settings, flatpak, monkeypatch):
    go = threading.Event()

    def slow(on, reason):
        go.wait(10)
        return bp.Answer(bp.ALLOWED, True)
    monkeypatch.setattr(bp, "request", slow)
    _commit, row, keep = _build(settings)
    row.start()
    _until(lambda: row.look is not None)
    row.switch.setChecked(True)
    page, pages, dialog = keep
    for w in (page, *pages.values(), dialog):
        sip.delete(w)               # Settings closed while the desktop asks
    assert not row._alive()
    go.set()
    _until(lambda: settings.value(sa.KEY) == "true")
    assert not row.busy


def test_quitting_while_the_portal_waits_says_nothing(app, settings, flatpak, monkeypatch):
    """The portal's own wait ends with the application's (tested against a
    stand-in portal); its QUIT is no answer to show or keep."""
    monkeypatch.setattr(bp, "request", lambda on, reason: bp.Answer(bp.QUIT))
    _commit, row, _keep = _build(settings)
    row.start()
    _until(lambda: row.look is not None)
    row.switch.setChecked(True)
    time.sleep(0.2)
    for _ in range(20):
        QApplication.processEvents()
    assert row.busy and settings.value(sa.KEY) is None


# -- another copy, a stale entry, odd paths ---------------------------------------------------

def test_an_entry_that_starts_another_copy_or_nothing_is_said(app, settings, monkeypatch):
    monkeypatch.setattr(sa, "look", lambda: sa.Look(sa.SYSTEMD, True, other="/opt/Old.AppImage"))
    monkeypatch.setattr(sa, "enable", lambda: sa.Done(True))
    _commit, row, _keep = _build(settings)
    row.start()
    _until(lambda: row.look is not None)
    assert row.switch.isChecked() and row.switch.isEnabled()
    assert row.line.text() == tr("srv_autostart_other", path="/opt/Old.AppImage")
    assert "/opt/Old.AppImage" in row.line.text()
    # Off and on again: this copy now.
    row.switch.setChecked(False)
    monkeypatch.setattr(sa, "disable", lambda: sa.Done(True))
    _until(lambda: not row.busy)
    row.switch.setChecked(True)
    _until(lambda: not row.busy)
    assert row.line.text() == tr("srv_autostart_login") and not row.look.other
    # There, starting nothing: off, and why.
    monkeypatch.setattr(sa, "look", lambda: sa.Look(sa.SYSTEMD, False, other="/gone", idle=True))
    _c, stale, _k = _build(settings)
    stale.start()
    _until(lambda: stale.look is not None)
    assert not stale.switch.isChecked() and stale.switch.isEnabled()
    assert stale.line.text() == tr("srv_autostart_stale", path="/gone")


def test_a_windows_program_it_would_not_know_again_and_a_path_not_utf_8_in_words():
    words = na.why_words(sa.NO_PROGRAM, "C:\\Python312\\python3.exe")
    assert words == tr("srv_autostart_not_known", path="C:\\Python312\\python3.exe")
    assert na.why_words(sa.NO_PROGRAM) == tr("srv_autostart_no_program")
    # A name that was not UTF-8 shown with its byte written out - a label
    # cannot hold a lone surrogate.
    shown = na.why_words(sa.BAD_PATH, "/home/me/caf\udce9/x")
    shown.encode("utf-8")
    assert "caf\\udce9" in shown
    for key in ("srv_autostart_not_known", "srv_autostart_other", "srv_autostart_stale",
                "srv_autostart_reset_working", "srv_autostart_reset_failed",
                "srv_autostart_reset_portal_failed"):
        assert not tr(key).startswith("?"), key


# -- Reset all turns it off -------------------------------------------------------------------

def test_reset_all_removes_our_entry_and_says_what_did_not_go(app, settings, monkeypatch):
    calls = Calls()
    monkeypatch.setattr(sa, "disable", calls.stand_in("disable", sa.Done(True)))
    assert na.reset_off(settings) == ""
    assert calls.names() == ["disable"]
    monkeypatch.setattr(sa, "disable", lambda: sa.Done(False, sa.FAILED, "/u/x.service", "Access denied"))
    words = na.reset_off(settings)
    assert words == tr("srv_autostart_reset_failed", path="/u/x.service", detail="Access denied")
    # Another's entry of our name was never ours to turn off.
    monkeypatch.setattr(sa, "disable", lambda: sa.Done(False, sa.NOT_OURS, "/u/x.service"))
    assert na.reset_off(settings) == ""

    def boom():
        raise OSError("gone")
    monkeypatch.setattr(sa, "disable", boom)
    assert "gone" in na.reset_off(settings), "said, never the reset's end"


def test_reset_all_in_the_flatpak_asks_the_desktop_while_the_key_is_there(app, settings, flatpak,
                                                                          monkeypatch):
    calls = Calls()
    monkeypatch.setattr(bp, "request", calls.stand_in("request", bp.Answer(bp.ALLOWED, False)))
    # Never turned on here: nothing to ask.
    assert na.reset_off(settings) == "" and calls.asked == []
    settings.setValue(sa.KEY, "false")
    assert na.reset_off(settings) == "" and calls.asked == []
    settings.setValue(sa.KEY, "true")
    assert na.reset_off(settings) == ""
    assert [a[1][0] for a in calls.asked] == [False]
    for outcome in (bp.REFUSED, bp.CANCELLED, bp.NO_PORTAL, bp.FAILED):
        monkeypatch.setattr(bp, "request", lambda on, reason, wait_s=0, o=outcome: bp.Answer(o, detail="x"))
        assert na.reset_off(settings) == tr("srv_autostart_reset_portal_failed", detail="x"), outcome
    monkeypatch.setattr(bp, "request", lambda on, reason, wait_s=0: bp.Answer(bp.QUIT))
    assert na.reset_off(settings) == ""


def test_reset_all_runs_it_off_the_window_s_thread_before_the_settings_go(app, settings, monkeypatch,
                                                                          tmp_path):
    """ui/mw_settings._reset_all_settings: Start with the computer turned
    off first - on a thread of its own, while the key the Flatpak's answer
    is kept in is still there -, what did not go said in the last words,
    and the reset goes on."""
    from dopeiptv.core import backup
    from dopeiptv.ui import mw_settings
    seen: dict = {}

    def off(s):
        seen["key"] = s.value(sa.KEY)
        seen["gui"] = QThread.currentThread() is QApplication.instance().thread()
        return "It still starts."
    monkeypatch.setattr(na, "reset_off", off)
    monkeypatch.setattr(backup, "pending_path", lambda folder=None: str(tmp_path / "none"))
    monkeypatch.setattr(mw_settings, "confirm", lambda *a, **k: True)
    said: list = []
    monkeypatch.setattr(mw_settings.message_box, "information", lambda *a: said.append(("info", a[2])))
    monkeypatch.setattr(mw_settings.message_box, "warning", lambda *a: said.append(("warn", a[2])))

    class Window:
        rec = None

        def close(self) -> None:
            pass
    w = Window()
    w.settings = settings
    settings.setValue(sa.KEY, "true")
    dialog = QDialog()
    mw_settings._SettingsMixin._reset_all_settings(w, dialog)
    assert seen == {"key": "true", "gui": False}
    assert settings.allKeys() == []
    assert said == [("warn", tr("settings_reset_done") + "\n\nIt still starts.")]
    assert dialog.isEnabled()
    monkeypatch.setattr(na, "reset_off", lambda s: "")
    said.clear()
    mw_settings._SettingsMixin._reset_all_settings(w, QDialog())
    assert said == [("info", tr("settings_reset_done"))]
    assert "computer" in tr("settings_reset_confirm_1")


def test_reset_all_s_step_shows_its_window_only_when_it_takes_a_moment(app, settings, monkeypatch):
    from dopeiptv.ui import backup_dialogs
    shown: list = []
    monkeypatch.setattr(backup_dialogs._Working, "show", lambda self: shown.append(self))
    monkeypatch.setattr(na, "reset_off", lambda s: "")
    parent = QDialog()
    assert na.turn_off_for_reset(parent, settings) == ""
    assert shown == [] and parent.isEnabled()

    def slow(s):
        time.sleep(na.RESET_SHOW_MS / 1000 + 0.4)
        return "late"
    monkeypatch.setattr(na, "reset_off", slow)
    assert na.turn_off_for_reset(parent, settings) == "late"
    assert len(shown) == 1 and parent.isEnabled()
