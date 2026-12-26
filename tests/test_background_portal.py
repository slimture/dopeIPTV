"""Start with the computer in the Flatpak: the XDG Background portal
(services/background_portal.py), against a stand-in portal on a private
session bus (tests/portal_standin.py under dbus-run-session) where the
machine has one - allowed, refused, denied, cancelled, an older portal's
own handle path, turning it off, quitting while a request waits, no portal
- and its readers by themselves everywhere."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

import pytest

from dopeiptv.services import background_portal as bp

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_the_answer_read():
    assert bp.read_response([0, {"background": True, "autostart": True}], True) == bp.Answer(bp.ALLOWED, True)
    # The background allowed, the start not: refused - the switch goes back.
    assert bp.read_response([0, {"background": True, "autostart": False}], True).outcome == bp.REFUSED
    assert bp.read_response([0, {}], True).outcome == bp.REFUSED
    assert bp.read_response([1, {}], True).outcome == bp.CANCELLED
    assert bp.read_response([2, {}], True).outcome == bp.REFUSED
    # Turned off: whatever it says of the background, it no longer starts.
    assert bp.read_response([0, {"autostart": False}], False) == bp.Answer(bp.ALLOWED, False)
    assert bp.read_response([0, {}], False) == bp.Answer(bp.ALLOWED, False)
    for odd in (None, [], [0], ["0", {}], [0, []], [True, {}], [0.0, {}], 5, [0, {}, 1]):
        assert bp.read_response(odd, True).outcome == bp.FAILED, odd
    assert bp.read_response([0, {"autostart": "yes"}], True).outcome == bp.REFUSED


def test_the_handle_path_and_the_one_an_older_portal_gives():
    assert bp.handle_path(":1.42", "dopeiptv_ab") == \
        "/org/freedesktop/portal/desktop/request/1_42/dopeiptv_ab"
    assert bp._handle_of(["/org/freedesktop/portal/desktop/request/x/1"]) == \
        "/org/freedesktop/portal/desktop/request/x/1"
    for odd in ([], None, [5], ["no/slash"], ["/a//b"], ["/a/"], ["/a-b"], ["/" + "a" * 600]):
        assert bp._handle_of(odd) == "", odd


def test_the_options_carry_the_command_as_a_string_array_and_nothing_else():
    pytest.importorskip("PyQt6.QtDBus")
    from PyQt6.QtDBus import QDBusArgument
    got = bp.options(True, "dopeiptv_1", "why")
    assert set(got) == {"handle_token", "autostart", "commandline", "dbus-activatable", "reason"}
    assert got["autostart"] is True and got["dbus-activatable"] is False
    # A QDBusArgument of a QStringList: "as" on the bus, never "av" (a list).
    assert isinstance(got["commandline"], QDBusArgument)
    assert bp.options(False, "t", "")["autostart"] is False
    assert "reason" not in bp.options(False, "t", "")


def test_on_the_window_s_thread_it_asks_nothing():
    """Its answer would come on the thread that waits for it."""
    pytest.importorskip("PyQt6.QtDBus")
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    got = bp.request(True, wait_s=0.1)
    assert app is not None
    assert got.outcome in (bp.FAILED, bp.NO_PORTAL)


class _Bus:
    """A session bus that says what it was asked: its subscriptions refused
    where *refuse* says, its call answered with an error."""

    def __init__(self, refuse: int | None = None) -> None:
        self.refuse = refuse
        self.connects = 0
        self.called = False

    def isConnected(self) -> bool:   # noqa: N802 - Qt's name
        return True

    def baseService(self) -> str:   # noqa: N802
        return ":1.42"

    def connect(self, *args) -> bool:
        self.connects += 1
        return self.refuse is None or self.connects < self.refuse

    def disconnect(self, *args) -> bool:
        return True

    def call(self, msg, mode, timeout):
        self.called = True
        from PyQt6.QtDBus import QDBusMessage
        return QDBusMessage.createErrorReply(msg, "org.freedesktop.DBus.Error.ServiceUnknown", "none")


def _on_a_worker(fn):
    import threading
    out: dict = {}
    t = threading.Thread(target=lambda: out.setdefault("a", fn()))
    t.start()
    from PyQt6.QtWidgets import QApplication
    while t.is_alive():
        QApplication.processEvents()
        t.join(0.01)
    return out["a"]


def test_a_subscription_the_bus_refuses_asks_nothing():
    """An answer that could not be heard is never waited for: FAILED at
    once, the desktop never asked."""
    pytest.importorskip("PyQt6.QtDBus")
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    bus = _Bus(refuse=1)
    got = _on_a_worker(lambda: bp.request(True, wait_s=30, _bus=bus))
    assert got == bp.Answer(bp.FAILED, detail="no subscription")
    assert not bus.called and app is not None



def test_an_answer_not_heard_after_the_call_is_unknown_never_nothing_asked():
    """An older portal's own path the bus will not listen at is known only
    from the call's reply - the desktop was asked and may do it: UNKNOWN,
    at once, never FAILED's nothing asked. No answer within the wait: the
    same."""
    pytest.importorskip("PyQt6.QtDBus")
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    bus = _Bus(refuse=2)
    bus.call = lambda msg, mode, timeout: msg.createReply(
        ["/org/freedesktop/portal/desktop/request/older/1"])
    assert _on_a_worker(lambda: bp.request(True, wait_s=30, _bus=bus)) == \
        bp.Answer(bp.UNKNOWN, detail="no subscription")
    bus = _Bus()
    bus.call = lambda msg, mode, timeout: msg.createReply(
        ["/org/freedesktop/portal/desktop/request/older/1"])
    assert _on_a_worker(lambda: bp.request(True, wait_s=0.2, _bus=bus)) == \
        bp.Answer(bp.UNKNOWN, detail="no answer")
    assert app is not None


def test_the_listener_is_kept_until_its_delete_later_runs_on_the_application_s_thread():
    """The worker never holds the last reference: Python never deletes the
    listener from there; it goes on the application's thread."""
    pytest.importorskip("PyQt6.QtDBus")
    import gc
    import threading

    from PyQt6.QtCore import QCoreApplication, QEvent
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
    before = set(bp._KEPT)
    got = _on_a_worker(lambda: bp.request(True, wait_s=30, _bus=_Bus()))
    assert got.outcome == bp.NO_PORTAL
    gc.collect()
    new = set(bp._KEPT) - before
    assert len(new) == 1, "kept past the worker's end"
    from PyQt6 import sip
    listener = bp._KEPT[next(iter(new))]
    assert not sip.isdeleted(listener)
    where: list = []
    from PyQt6.QtCore import Qt
    listener.destroyed.connect(lambda *_: where.append(threading.current_thread()),
                               Qt.ConnectionType.DirectConnection)
    del listener
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
    assert not (set(bp._KEPT) & new)
    assert where == [threading.main_thread()] and app is not None


_CHILD = r"""
import json, os, shutil, subprocess, sys, threading, time
from PyQt6.QtCore import QCoreApplication, QTimer
app = QCoreApplication([])
tmp = os.environ["TMPDIR_T"]
mode_file, log_file, mon_file = (os.path.join(tmp, n) for n in ("mode", "log", "mon"))
open(mode_file, "w").write("allow")
env = dict(os.environ, STANDIN_MODE=mode_file, STANDIN_LOG=log_file)
mon = None
if shutil.which("dbus-monitor"):
    mon = subprocess.Popen(["dbus-monitor", "--session",
                            "interface='org.freedesktop.portal.Background'"],
                           stdout=open(mon_file, "w"), stderr=subprocess.DEVNULL)
standin = subprocess.Popen([sys.executable, os.path.join(os.environ["REPO"], "tests", "portal_standin.py")],
                           env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
assert standin.stdout.readline().strip() == "ready"
from dopeiptv.services import background_portal as bp

def ask(mode, on, wait=15.0):
    open(mode_file, "w").write(mode)
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("a", bp.request(on, "the reason", wait_s=wait)))
    t.start()
    end = time.monotonic() + 30
    while t.is_alive() and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)
    t.join(1)
    a = out.get("a")
    return [a.outcome, a.on] if a else None

res = {m: ask(m, True) for m in ("allow", "refuse", "deny", "cancel", "old")}
res["off"] = ask("allow", False)
# Quitting while a request waits: its wait ends with the application's.
open(mode_file, "w").write("silent")
out = {}
t = threading.Thread(target=lambda: out.setdefault("a", bp.request(True, "the reason", wait_s=120)))
t.start()
QTimer.singleShot(800, app.quit)
app.exec()
quit_at = time.monotonic()
t.join(10)
res["quit"] = [out["a"].outcome if "a" in out else None, round(time.monotonic() - quit_at, 2)]
standin.terminate()
standin.wait(5)
time.sleep(0.3)
res["none"] = ask("allow", True)
if mon is not None:
    time.sleep(0.3)
    mon.terminate()
    mon.wait(5)
    res["monitor"] = open(mon_file).read()
res["log"] = [json.loads(line) for line in open(log_file)]
print("PORTAL " + json.dumps(res), flush=True)
os._exit(0)
"""


@pytest.mark.skipif(not (shutil.which("dbus-run-session") and shutil.which("dbus-daemon")),
                    reason="no dbus-run-session: the readers above stand in")
def test_against_a_stand_in_portal_on_a_private_bus(tmp_path):
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", REPO=_REPO, TMPDIR_T=str(tmp_path),
               PYTHONPATH=_REPO + os.pathsep + os.environ.get("PYTHONPATH", ""))
    env.pop("DBUS_SESSION_BUS_ADDRESS", None)
    out = subprocess.run(["dbus-run-session", "--", sys.executable, "-c", _CHILD], cwd=_REPO,
                         env=env, capture_output=True, text=True, timeout=180)
    line = next((ln for ln in out.stdout.splitlines() if ln.startswith("PORTAL ")), None)
    assert line, out.stdout[-2000:] + out.stderr[-3000:]
    res = json.loads(line[len("PORTAL "):])
    assert res["allow"] == [bp.ALLOWED, True]
    assert res["refuse"] == [bp.REFUSED, False]
    assert res["deny"][0] == bp.REFUSED
    assert res["cancel"][0] == bp.CANCELLED
    assert res["old"] == [bp.ALLOWED, True], "the older portal's own handle path"
    assert res["off"] == [bp.ALLOWED, False]
    assert res["quit"][0] == bp.QUIT and res["quit"][1] < 3, res["quit"]
    assert res["none"][0] == bp.NO_PORTAL
    asked = res["log"]
    assert [a["mode"] for a in asked] == ["allow", "refuse", "deny", "cancel", "old", "allow", "silent"]
    for a in asked:
        o = a["options"]
        assert a["signature"] == "sa{sv}" and a["parent"] == ""
        assert o["commandline"] == ["dopeiptv", "--server"]
        assert o["dbus-activatable"] is False and o["handle_token"].startswith("dopeiptv_")
        assert o["reason"] == "the reason"
        assert set(o) == {"handle_token", "autostart", "commandline", "dbus-activatable", "reason"}
    assert [a["options"]["autostart"] for a in asked] == [True] * 5 + [False, True]
    if "monitor" in res:
        # The command a string array ("as"), not an array of variants.
        mon = res["monitor"]
        at = mon.index('string "commandline"')
        assert 'variant             array [\n               string "dopeiptv"' in mon[at:at + 200], mon[at:at + 300]
