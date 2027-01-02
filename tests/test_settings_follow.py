"""A setting that changes behind an open Settings window stays changed.

Settings sync put another computer's values in place while Settings was
open; the page's controls still said the old ones, and the next change
anywhere in the window - or closing it - wrote them back: over the values
that had just come, and by the next round on every computer. Every
everyday page's control now follows its setting while the person has not
touched it (ui/settings_follow.py)."""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

pytest.importorskip("PyQt6")

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_START = r"""
import os, sys, tempfile
tmp = tempfile.mkdtemp()
from PyQt6.QtCore import QSettings, QTimer
from PyQt6.QtWidgets import QAbstractButton, QApplication, QComboBox, QDialog, QLineEdit
app = QApplication([])
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tmp)
s = QSettings(os.path.join(tmp, "s.ini"), QSettings.Format.IniFormat)
s.setValue("check_updates", "false")
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import message_box
from dopeiptv.ui.main_window import MainWindow
from dopeiptv.ui.settings_ui import SettingsShell, SizeSpin
failed = []
sys.excepthook = lambda t, v, tb: failed.append(repr(v)) or sys.__excepthook__(t, v, tb)
message_box.MessageDialog.exec = lambda self: 0
w = MainWindow(DemoClient(), s, PlaylistStore(s))


def visit(page, step):
    # What *step* does in the open window; closed after it as a person does.
    def run(dialog):
        dialog.show()
        try:
            step(dialog, dialog.findChild(SettingsShell))
        except Exception as e:
            failed.append(repr(e))
            raise
        finally:
            dialog.hide()
        return 0
    QDialog.exec = run
    w.open_settings(at_page=page)


def page_of(shell, key):
    page = next(p for p in shell.pages if p.key == key)
    shell.ensure_built(page)
    return page


def settled(dialog):
    # The window's own change timer, run now instead of a moment later.
    app.processEvents()
    for t in dialog.findChildren(QTimer):
        if t.isSingleShot() and t.interval() == 350 and t.isActive():
            t.stop()
            t.timeout.emit()
    app.processEvents()


def end():
    sys.stdout.flush()
    os._exit(1 if failed else 0)
"""


def _child(body: str, tmp_path, timeout: int = 240) -> str:
    run = tmp_path / "run"
    run.mkdir(mode=0o700)
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", HOME=str(tmp_path),
               XDG_CONFIG_HOME=str(tmp_path / "c"), XDG_CACHE_HOME=str(tmp_path / "k"),
               XDG_DATA_HOME=str(tmp_path / "d"), XDG_RUNTIME_DIR=str(run),
               DOPEIPTV_NETWORK="0", DBUS_SESSION_BUS_ADDRESS="unix:path=/dev/null",
               PYTHONPATH=os.pathsep.join([_REPO_ROOT, os.environ.get("PYTHONPATH", "")]))
    done = subprocess.run([sys.executable, "-c", _START + body], env=env, cwd=_REPO_ROOT,
                          capture_output=True, text=True, timeout=timeout)
    assert done.returncode == 0, done.stdout + done.stderr[-4000:]
    return done.stdout


def test_values_that_come_while_settings_is_open_stay(tmp_path):
    _child(r"""
CAME = {"seek_step": "30", "autoplay_next_episode": "false",
        "live_rewind_minutes": "60", "nextup_lead_secs": "60"}


def step(dialog, shell):
    for key, value in CAME.items():          # as sync.apply puts them there
        s.setValue(key, value)


visit("playback", step)
now = {k: str(s.value(k)) for k in CAME}
if now != CAME:
    failed.append(f"written back: {now}")


def both(dialog, shell):
    # One control changed by the person, another setting come meanwhile.
    page = page_of(shell, "playback")
    box = next(b for b in page.findChildren(QComboBox) if b.findData("m3u8") >= 0)
    s.setValue("seek_step", "5")
    box.setCurrentIndex(box.findData("m3u8"))
    settled(dialog)
    seek = next(b for b in page.findChildren(QComboBox) if b.findData("15") >= 0
                and b.findData("5") >= 0 and b.findData("60") < 0 and b.count() == 4)
    if seek.currentData() != "5":
        failed.append(f"the control still says {seek.currentData()}")


visit("playback", both)
if (s.value("seek_step"), s.value("stream_format")) != ("5", "m3u8"):
    failed.append(f"{s.value('seek_step')}, {s.value('stream_format')}")
print(failed)
end()
""", tmp_path)


def test_every_everyday_control_follows_its_setting(tmp_path):
    """Each control of each page: changed, it is written; then the old
    value put back behind the window, it shows that and leaves it alone.
    And whatever an everyday page stores has a control kept so."""
    out = _child(r"""
from dopeiptv.ui import settings_follow as sf


def other(control):
    if isinstance(control, dict):                    # the sidebar's entries
        first = next(iter(control.values()))
        first.setChecked(not first.isChecked())
    elif isinstance(control, QAbstractButton):
        control.setChecked(not control.isChecked())
    elif isinstance(control, QComboBox):
        control.setCurrentIndex((control.currentIndex() + 1) % control.count())
    elif isinstance(control, QLineEdit):
        control.setText("typed-in-a-test")
        control.editingFinished.emit()
    elif hasattr(control, "tiles"):
        key = next(t.key for t in control.tiles if t.key != control.value())
        control.set_value(key)
        control.picked.emit(key)
    elif hasattr(control, "reset_all"):
        control.clear("stop" if "stop" in control.keys else next(iter(control.keys)))
    else:
        v = control.value()
        control.setValue(v + 1)
        if control.value() == v:
            control.setValue(v - 1)




stored = set()
real_commit = MainWindow._settings_commit


def noting(self, shell, page_commits, *args, **kw):
    # Every key a page hands to the window's own write, page by page.
    for page, commit in list(page_commits.items()):
        if not hasattr(commit, "noted"):
            def noted(put, changed, final, page=page, commit=commit):
                def saw(key, value):
                    stored.add((page, key))
                    return put(key, value)
                commit(saw, changed, final)
            noted.noted = True
            page_commits[page] = noted
    real_commit(self, shell, page_commits, *args, **kw)


MainWindow._settings_commit = noting
# The menu entry; and Nerd's old switch, turned off with its successor.
OWN = {"desktop_entry", "nerd_failover"}


def step(dialog, shell):
    from dopeiptv.ui.mw_settings import PAGES
    for key, *_ in PAGES:
        page_of(shell, key)
    follow = w._settings_follows["controls"]
    shown = follow.__self__
    n = 0
    for row in shown._rows:
        before = {k: s.value(k) for k in row.keys}
        says = row.say(row.control)
        if isinstance(row.control, QComboBox) and row.control.count() < 2:
            continue
        other(row.control)
        changed = row.say(row.control)
        if changed == says:
            failed.append(f"{row.keys}: not changed by the test")
            continue
        settled(dialog)
        if row.read() != changed:
            failed.append(f"{row.keys}: {changed!r} not stored, {row.read()!r} is")
            continue
        for k, v in before.items():                  # back, behind the window
            s.remove(k) if v is None else s.setValue(k, v)
        follow({k for k in before})
        if row.say(row.control) != says:
            failed.append(f"{row.keys}: shows {row.say(row.control)!r}, not {says!r}")
        n += 1
    settled(dialog)
    print("controls", n)
    missed = {k for page, k in stored if page not in ("nerd", "home_server")} - shown.keys() - OWN
    if missed:
        failed.append(f"stored without a control that follows: {sorted(missed)}")


visit("playback", step)
for line in failed:
    print(line)
end()
""", tmp_path)
    n = int(out.split("controls ")[1].split()[0])
    assert n > 70, out


def test_a_size_changed_and_changed_back_is_stored(tmp_path):
    """Compared with what it was when the window opened, a limit set and
    then taken away again looked untouched: the window said "No limit", the
    limit stayed - and the oldest recordings went on being deleted."""
    _child(r"""
KEYS = {"rec_max_box": ("rec_max_value", "rec_max_unit"),
        "rec_total_box": ("rec_total_value", "rec_total_unit"),
        "downloads": ("downloads_cap_gb",), "cast_pause": ("cast_pause_gb",)}


def step(dialog, shell):
    for page in ("recording", "casting"):
        page_of(shell, page)
    shown = w._settings_follows["controls"].__self__
    for name, keys in KEYS.items():
        row = next(r for r in shown._rows if r.keys == keys)
        first = row.control.value()
        row.control.setValue(20000)
        settled(dialog)
        if row.read() != 20000:
            failed.append(f"{name}: 20 GB not stored")
        row.control.setValue(first)
        settled(dialog)
        if row.read() != first:
            failed.append(f"{name}: shows {first}, stored {row.read()}")


visit("recording", step)
print(failed)
end()
""", tmp_path)


def test_a_change_made_right_before_closing_reads_the_channels_again(tmp_path):
    """A picon folder or a udpxy typed and the window closed at once: stored
    as it closes, after the list had been looked at - so the channels kept
    the old addresses until the next start."""
    _child(r"""
s.setValue("nerd_enabled", "true")
read = []
w.refresh_playlist = lambda *a, **kw: read.append(kw)


def step(dialog, shell):
    page = page_of(shell, "nerd_boxes")
    field = next(e for e in page.findChildren(QLineEdit)
                 if e.placeholderText() == "http://192.168.1.1:4022")
    field.setText("http://192.168.1.9:4022")
    field.editingFinished.emit()


def visit_closing(page, step):
    # Closed as the button closes it: finished is said before exec returns.
    def run(dialog):
        step(dialog, dialog.findChild(SettingsShell))
        dialog.accept()
        return 1
    QDialog.exec = run
    w.open_settings(at_page=page)


visit_closing("nerd_boxes", step)
if s.value("nerd_udpxy") != "http://192.168.1.9:4022" or len(read) != 1:
    failed.append(f"{s.value('nerd_udpxy')}, read {read}")
visit_closing("nerd_boxes", lambda *_: None)         # nothing changed: not again
if len(read) != 1:
    failed.append(f"read again: {read}")
print(failed)
end()
""", tmp_path)


def test_nothing_is_stored_while_a_question_stands(tmp_path):
    """A switch that asks first is on while its question stands. A field
    changed just before it had started the window's change timer, which
    stored the switch and put it in force - devices on the internet let in -
    before the person had answered. Every switch of every page is turned on
    here with such a change waiting, its own question really open."""
    _child(r"""
from dopeiptv.core import wireguard
from dopeiptv.services import home_server, server_library
REAL = QDialog.exec
wireguard.program = lambda *a, **k: "/bin/true"
applied = []
for name in ("_server_apply", "_server_remote_apply", "_remote_apply", "_events_apply", "_cast_rx_apply"):
    setattr(w, name, lambda *a, **k: applied.append(1))
SHARE = server_library.K_VIDEO_LIMIT
s.setValue("nerd_enabled", "true")
s.setValue(server_library.K_ON, "true")
asked, now = [], []


def snap():
    return {k: str(s.value(k)) for k in s.allKeys()}


def answer(dialog):
    # The question is up: the timer a change started runs out under it.
    def under():
        before, n = snap(), len(applied)
        timer = next(t for t in settings_window[0].findChildren(QTimer)
                     if t.isSingleShot() and t.interval() == 350)
        timer.timeout.emit()
        if snap() != before or len(applied) != n:
            failed.append(f"stored under {now[-1]}: {set(snap().items()) ^ set(before.items())}")
        if not timer.isActive():
            failed.append(f"{now[-1]}: the other change is no longer waited for")
        asked.append(now[-1])
        dialog.reject()
    QTimer.singleShot(0, under)
    return REAL(dialog)


message_box.MessageDialog.exec = answer
settings_window = []


def step(dialog, shell):
    settings_window[:] = [dialog]
    for p in list(shell.pages):
        page_of(shell, p.key)
    for key in ("home_server", *(p.key for p in shell.pages if p.key != "home_server")):
        for box in page_of(shell, key).findChildren(QAbstractButton):
            if not box.isCheckable() or not box.accessibleName() or type(box).__name__ != "ToggleSwitch":
                continue
            was = box.isChecked()
            now.append(f"{key}: {box.accessibleName()}")
            if was:
                box.blockSignals(True)
                box.setChecked(False)
                box.blockSignals(False)
            n = len(asked)
            stored = snap()
            if key == "home_server" and box.accessibleName() in KEYS:
                s.setValue(KEYS[box.accessibleName()], "false")
            box.setChecked(True)
            if len(asked) > n and box.isChecked():
                failed.append(f"{now[-1]}: on after No")
            box.blockSignals(True)
            box.setChecked(was)
            box.blockSignals(False)
            for k, v in stored.items():
                s.setValue(k, v)


from dopeiptv.core import remote_find
from dopeiptv.i18n import tr
from dopeiptv.services import server_dlna
KEYS = {tr("nerd_server"): home_server.K_ON, tr("srv_router"): remote_find.K_ROUTER,
        tr("srv_away"): remote_find.K_REMOTE, tr("srv_lib"): server_library.K_ON,
        tr("srv_dlna"): server_dlna.K_DLNA, tr("srv_wg"): wireguard.K_ON}
visit("home_server", step)
print("asked", sorted(asked))
missed = {f"home_server: {name}" for name in KEYS} - set(asked)
if missed:
    failed.append(f"not asked: {missed}")
print(failed)
end()
""", tmp_path)


def test_the_change_before_a_question_is_stored_once_it_is_answered(tmp_path):
    """The number typed just before is stored after a No - the switch is
    not; and the window closed under the question never stores it either."""
    _child(r"""
from dopeiptv.services import home_server, server_dlna, server_library
REAL = QDialog.exec
for name in ("_server_apply", "_server_remote_apply"):
    setattr(w, name, lambda *a, **k: None)
s.setValue(home_server.K_ON, "true")
s.setValue(home_server.K_OPEN, home_server.OPEN_OFF)
s.setValue(server_library.K_ON, "true")
closing = [False]


def typed():
    return "6000" if closing[0] else "5000"


def answer(dialog):
    def under():
        timer.timeout.emit()
        if server_dlna.is_on(s) or s.value(server_library.K_VIDEO_LIMIT) == typed():
            failed.append("stored under the question")
        if closing[0]:
            window[0].reject()              # Settings closed from elsewhere
            if server_dlna.is_on(s):
                failed.append("stored as Settings closed")
        dialog.reject()
    QTimer.singleShot(0, under)
    return REAL(dialog)


message_box.MessageDialog.exec = answer
window = []


def step(dialog):
    global timer
    window[:] = [dialog]
    page = page_of(dialog.findChild(SettingsShell), "home_server")
    timer = next(t for t in dialog.findChildren(QTimer) if t.isSingleShot() and t.interval() == 350)
    from dopeiptv.i18n import tr
    limit = next(b for b in page.findChildren(QSpinBox) if b.accessibleName() == tr("srv_video_limit"))
    dlna = next(b for b in page.findChildren(QAbstractButton) if b.accessibleName() == tr("srv_dlna"))
    limit.setValue(int(typed()))
    if not timer.isActive():
        failed.append("no change waits")
    dlna.setChecked(True)
    if dlna.isChecked():
        failed.append("on after No")
    if not closing[0]:
        settled(dialog)
        if s.value(server_library.K_VIDEO_LIMIT) != "5000" or server_dlna.is_on(s):
            failed.append(f"after No: {s.value(server_library.K_VIDEO_LIMIT)}, {s.value(server_dlna.K_DLNA)}")
        dialog.reject()


from PyQt6.QtWidgets import QSpinBox


def really(dialog):
    QTimer.singleShot(0, lambda: step(dialog))
    return REAL(dialog)


QDialog.exec = really
for closing[0] in (False, True):
    w.open_settings(at_page="home_server")
if s.value(server_library.K_VIDEO_LIMIT) != "6000" or server_dlna.is_on(s):
    failed.append(f"closed: {s.value(server_library.K_VIDEO_LIMIT)}, {s.value(server_dlna.K_DLNA)}")
print(failed)
end()
""", tmp_path)


def test_pages_only_looked_at_store_nothing(tmp_path):
    """Opening a page and closing it stored its defaults - and, where it did
    not know the value it found, the first in its list: a copy built from
    source, which has no key for TMDB, made the built-in choice "my own
    key", and sync took that, without a key, to every other computer."""
    _child(r"""
from dopeiptv.core.sync import syncable
from dopeiptv.i18n import tr
from dopeiptv.ui import set_content
set_content.bundled_tmdb_key = lambda: ""       # a copy built from source


def every(dialog, shell):
    from dopeiptv.ui.mw_settings import PAGES
    for key, *_ in PAGES:
        page_of(shell, key)
    settled(dialog)


def snap():
    return {k: str(s.value(k)) for k in s.allKeys() if syncable(k)}


def looked_at(what):
    before = snap()
    visit("playback", every)
    if snap() != before:
        failed.append(f"{what}: {sorted(set(snap().items()) ^ set(before.items()))}")


looked_at("nothing stored")
for key, value in {"metadata_source": "tmdb", "seek_step": "77", "view_density": "huge",
                   "sub_color": "pink", "ui_scale": "77", "mv_cells": "77", "aspect_mode": "9:16",
                   "nextup_lead_secs": "77", "sub_mode": "new", "mv_autohide_secs": "99"}.items():
    s.setValue(key, value)
looked_at("values of another version")


def own_key(dialog, shell):
    page = page_of(shell, "metadata")
    box = next(b for b in page.findChildren(QComboBox) if b.findData("custom") >= 0)
    if box.currentText() != tr("meta_src_builtin"):
        failed.append(f"shown as {box.currentText()}")
    box.setCurrentIndex(box.findData("custom"))
    settled(dialog)


visit("metadata", own_key)
if s.value("metadata_source") != "custom":
    failed.append("a choice made is not stored")
for line in failed:
    print(line)
end()
""", tmp_path)
