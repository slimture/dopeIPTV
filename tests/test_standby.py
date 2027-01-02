"""Standby and power off when done (core/standby.py, core/power_off.py,
headless.py's --standby and --power-off-when-done, ui/mw_standby.py): the
window closes into a ``dopeiptv --server --standby`` once its presence is
seen, and the computer powers off only when nothing records, is due, is
saved or plays - after a notice with Cancel."""
from __future__ import annotations

import subprocess
import time
from types import SimpleNamespace

import pytest

pytest.importorskip("PyQt6.QtWidgets")

from PyQt6.QtCore import QObject  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from dopeiptv import headless  # noqa: E402
from dopeiptv.core import power_off, standby  # noqa: E402
from dopeiptv.services.server_recorder import WINDOW_RUNS, ServerRecorder  # noqa: E402
from dopeiptv.ui import mw_standby  # noqa: E402

H = 3600.0


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


# -- what starts ---------------------------------------------------------------------

def test_the_server_is_this_copy_of_the_app():
    assert standby.server_argv({"APPIMAGE": "/home/a/dopeIPTV.AppImage", "APPDIR": "/tmp/.mount"},
                               frozen=True, executable="/tmp/.mount/usr/bin/dopeiptv") == [
        "/home/a/dopeIPTV.AppImage", "--server", "--standby"]
    assert standby.server_argv({}, frozen=True, executable="C:\\dopeIPTV\\dopeiptv.exe") == [
        "C:\\dopeIPTV\\dopeiptv.exe", "--server", "--standby"]
    argv = standby.server_argv({}, frozen=False, executable="/usr/bin/python3", root="/src")
    assert argv[0] == "/usr/bin/python3" and argv[1].endswith("dopeiptv.py")
    assert argv[2:] == ["--server", "--standby"]
    # A relative APPIMAGE is none of the runtime's.
    assert standby.server_argv({"APPIMAGE": "x.AppImage"}, frozen=True, executable="/e")[0] == "/e"


def test_an_appimage_s_variables_inherited_name_no_server():
    """The AppImage runtime hands APPIMAGE and APPDIR to every program
    started under it: a .deb's, a checkout's or another frozen copy started
    from an AppImage's terminal starts itself, never that AppImage."""
    inherited = {"APPIMAGE": "/opt/Other.AppImage", "APPDIR": "/tmp/.mount_OtherX"}
    assert standby.server_argv(inherited, frozen=True, executable="/usr/lib/dopeiptv/dopeiptv") == [
        "/usr/lib/dopeiptv/dopeiptv", "--server", "--standby"]
    argv = standby.server_argv(inherited, frozen=False, executable="/usr/bin/python3", root="/src")
    assert argv[0] == "/usr/bin/python3" and argv[1] == "/src/dopeiptv.py"
    # Without APPDIR, or an APPDIR this program is not inside, it is no AppImage of its own.
    assert standby.server_argv({"APPIMAGE": "/opt/Other.AppImage"}, frozen=True, executable="/e")[0] == "/e"
    assert standby.server_argv({"APPIMAGE": "/opt/O.AppImage", "APPDIR": "/tmp/.mount_O"}, frozen=True,
                               executable="/tmp/.mount_Other/usr/bin/x")[0] == "/tmp/.mount_Other/usr/bin/x"
    assert standby.server_argv({"APPIMAGE": "/opt/O.AppImage", "APPDIR": "/"}, frozen=True,
                               executable="/usr/bin/x")[0] == "/usr/bin/x"
    assert standby.own_appimage({"APPIMAGE": "/a.AppImage", "APPDIR": "/m"}, False, "/m/x") == ""
    assert standby.own_appimage({"APPIMAGE": "/a.AppImage", "APPDIR": "/m"}, True, "/m/x") == "/a.AppImage"


def test_an_appimage_not_taken_as_its_own_says_why_once(monkeypatch):
    """A frozen copy with APPIMAGE set that it does not take - a launcher
    that hands on APPIMAGE without APPDIR loses self-update - says why in
    the log, once a run; nothing without APPIMAGE, nothing for a checkout,
    nothing for the AppImage's own program."""
    import logging

    lines: list[str] = []

    class Keep(logging.Handler):
        def emit(self, record):
            lines.append(record.getMessage())
    keep = Keep(logging.DEBUG)
    logger = logging.getLogger("dopeiptv")
    logger.addHandler(keep)
    # setLevel, never the attribute: a logger remembers what an earlier
    # test's lines found enabled, and only setLevel makes it forget.
    level = logger.level
    logger.setLevel(logging.DEBUG)
    monkeypatch.setattr(standby, "_told_not_own", False)
    try:
        monkeypatch.setattr(standby, "_this_process", lambda: (True, "/opt/launcher/dopeiptv"))
        assert standby.this_appimage({}) == ""
        assert standby.this_appimage({"APPDIR": "/tmp/.mount_X"}) == "" and lines == []
        assert standby.this_appimage({"APPIMAGE": "/home/me/dopeIPTV.AppImage"}) == ""
        assert standby.this_appimage({"APPIMAGE": "/home/me/dopeIPTV.AppImage"}) == ""
        assert len(lines) == 1 and "APPDIR is not set" in lines[0]
        assert "update itself" in lines[0]
        monkeypatch.setattr(standby, "_told_not_own", False)
        lines.clear()
        assert standby.this_appimage({"APPIMAGE": "/opt/O.AppImage", "APPDIR": "/tmp/.mount_O"}) == ""
        assert len(lines) == 1 and "dopeiptv" in lines[0] and "inside APPDIR" in lines[0]
        monkeypatch.setattr(standby, "_told_not_own", False)
        lines.clear()
        monkeypatch.setattr(standby, "_this_process", lambda: (False, "/usr/bin/python3"))
        assert standby.this_appimage({"APPIMAGE": "/opt/O.AppImage"}) == "" and lines == []
        monkeypatch.setattr(standby, "_this_process", lambda: (True, "/tmp/.mount_O/usr/bin/x"))
        assert standby.this_appimage({"APPIMAGE": "/opt/O.AppImage", "APPDIR": "/tmp/.mount_O"}) == \
            "/opt/O.AppImage"
        assert lines == []
    finally:
        logger.removeHandler(keep)
        logger.setLevel(level)


def test_not_offered_in_the_flatpak():
    assert standby.available({})
    assert not standby.available({"FLATPAK_ID": "io.github.slimture.dopeIPTV"})


def test_it_starts_on_its_own_with_no_window_and_no_runtime_of_ours():
    env = standby.child_env({"APPIMAGE": "/a", "APPDIR": "/m", "ARGV0": "x", "OWD": "/",
                             "HOME": "/home/a"})
    assert env["HOME"] == "/home/a" and not {"APPIMAGE", "APPDIR", "ARGV0", "OWD"} & set(env)
    assert env["PYINSTALLER_RESET_ENVIRONMENT"] == "1"
    win = standby.popen_options("win32")
    assert win["creationflags"] & 0x08000000, "no console window"
    assert "start_new_session" not in win
    nix = standby.popen_options("linux")
    assert nix["start_new_session"] and "creationflags" not in nix
    for kw in (win, nix):
        assert kw["stdin"] == kw["stdout"] == kw["stderr"] == subprocess.DEVNULL
    seen = {}

    def popen(argv, **kw):
        seen.update(argv=argv, **kw)
        return "proc"
    assert standby.start(popen, argv=["/e", "--server", "--standby"], env={"A": "1"}) == "proc"
    assert seen["argv"] == ["/e", "--server", "--standby"] and seen["env"]["A"] == "1"
    assert "shell" not in seen


# -- when it powers off ----------------------------------------------------------------

def _sched(start_in, length=H):
    now = time.time()
    return {"id": "s", "status": "scheduled", "start": now + start_in, "stop": now + start_in + length}


def test_what_keeps_the_computer_on():
    now = time.time()
    assert power_off.blocker([], now) == ""
    assert power_off.blocker([{"status": "recording"}], now) == power_off.RECORDING
    assert power_off.blocker([{"status": "recording", "_elsewhere": {"who": "server"}}],
                             now) == power_off.RECORDING, "the other recorder's too"
    assert power_off.blocker([_sched(10 * 60)], now) == power_off.DUE
    assert power_off.blocker([_sched(-10 * 60)], now) == power_off.DUE, "due, still waiting"
    assert power_off.blocker([_sched(-2 * H)], now) == "", "its time is over"
    assert power_off.blocker([_sched(2 * H)], now) == "", "hours away"
    assert power_off.blocker([{"status": "scheduled", "start": None}], now) == power_off.DUE
    for done in ("done", "failed", "cancelled"):
        assert power_off.blocker([{"status": done}], now) == ""
    assert power_off.blocker([], now, saving=1) == power_off.SAVING
    assert power_off.blocker([], now, playing=True) == power_off.PLAYING
    assert power_off.blocker([], now, after=1) == power_off.AFTER, "the command after one"
    assert power_off.blocker([None, "x", {"status": "done"}], now) == ""


def test_every_recording_listed_when_chosen_keeps_it_on():
    """Chosen at 21:00 with a recording at 22:00: it waits for that one, and
    for any added since that starts before the last of them ends."""
    now = time.time()
    later = _sched(2 * H)
    until = power_off.last_end([later, {"status": "done", "stop": now + 9 * H}], now)
    assert until == later["stop"], "only what is still to record counts"
    assert power_off.blocker([later], now, until=until) == power_off.DUE
    added = _sched(2.5 * H, length=H / 2)       # added since, within the night's recordings
    assert power_off.blocker([added], now, until=until) == power_off.DUE
    tomorrow = _sched(20 * H)
    assert power_off.blocker([tomorrow], now, until=until) == "", "past the last one"
    assert power_off.last_end([], now) == now
    assert power_off.last_end([{"status": "recording", "stop": None}], now) == now


def test_not_offered_in_the_flatpak_either():
    assert power_off.available({})
    assert not power_off.available({"FLATPAK_ID": "io.github.slimture.dopeIPTV"})


def test_a_real_power_off_on_each_system():
    win = power_off.command("win32")
    assert win[0].lower().endswith("system32\\shutdown.exe") and win[1:] == ["/s", "/t", "0"]
    assert power_off.command("darwin")[0] == "/usr/bin/osascript"
    assert "shut down" in power_off.command("darwin")[-1]
    assert power_off.command("linux", lambda n: "/usr/bin/" + n) == ["/usr/bin/systemctl",
                                                                     "poweroff"]
    assert power_off.command("linux", lambda n: None) == []
    assert power_off.command("linux", lambda n: "/bin/loginctl" if n == "loginctl" else None) \
        == ["/bin/loginctl", "poweroff"], "elogind without systemd"


def test_the_systems_own_libraries_and_a_fallback(monkeypatch):
    seen = []

    def runner(argv, **kw):
        seen.append((argv, kw["env"]))
        return SimpleNamespace(returncode=1 if "systemctl" in argv[0] else 0, stderr=b"")
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/_MEIxyz")
    monkeypatch.setattr("sys.frozen", True, raising=False)
    monkeypatch.setattr(power_off.shutil, "which",
                        lambda n: "/usr/bin/loginctl" if n == "loginctl" else None)
    assert power_off.run(["/usr/bin/systemctl", "poweroff"], runner) == ""
    assert [a[0] for a, _env in seen] == ["/usr/bin/systemctl", "/usr/bin/loginctl"]
    assert all(env.get("LD_LIBRARY_PATH") != "/tmp/_MEIxyz" for _a, env in seen)


def test_macos_consent_is_asked_as_it_is_chosen():
    assert power_off.consent("linux", lambda *a, **k: pytest.fail("nothing to ask")) == ""
    asked = []

    def runner(argv, **kw):
        asked.append(argv)
        return SimpleNamespace(returncode=1, stderr=b"Not authorized to send Apple events")
    assert "Not authorized" in power_off.consent("darwin", runner)
    assert asked[0][0] == "/usr/bin/osascript" and "shut down" not in asked[0][-1]


def test_running_it_says_why_it_could_not():
    assert power_off.run([]) != ""

    def ok(argv, **kw):
        assert "shell" not in kw
        return SimpleNamespace(returncode=0, stderr=b"")
    assert power_off.run(["x"], ok) == ""
    assert "exit 1: not allowed" == power_off.run(
        ["x"], lambda a, **k: SimpleNamespace(returncode=1, stderr=b"not allowed"))

    def missing(argv, **kw):
        raise FileNotFoundError("no such program")
    assert "FileNotFoundError" in power_off.run(["x"], missing)


def test_the_servers_countdown():
    c = power_off.Countdown(notice=60)
    assert c.tick("", 0, window=True) == "", "the window that started it, still closing"
    assert c.tick(power_off.RECORDING, 10) == ""
    assert c.tick("", 20) == "notice"
    assert c.tick("", 50) == ""
    assert c.tick(power_off.DUE, 60) == "kept"
    assert c.tick("", 70) == "notice"
    assert c.tick("", 131) == "now"
    assert c.tick("", 200) == "", "once"
    d = power_off.Countdown(notice=60)
    d.tick(power_off.RECORDING, 0)              # no window now
    assert d.tick("", 5, window=True) == "dropped"
    assert d.tick("", 500) == "", "a window came back: never this run"


# -- the server's side ------------------------------------------------------------------

class _FakeServerRecorder:
    power_off_blocker = ServerRecorder.power_off_blocker

    def __init__(self, window=False, jobs=(), watching=0, saving=0, after=0):
        self._window_flag = window
        self.rec = SimpleNamespace(jobs=list(jobs), saving=lambda: saving,
                                   after_running=lambda: after)
        self.server = SimpleNamespace(restream=SimpleNamespace(in_use=lambda: watching))

    def _window_runs(self):
        return self._window_flag


def test_the_server_counts_a_window_and_who_watches():
    now = time.time()
    assert _FakeServerRecorder().power_off_blocker(now) == ""
    assert _FakeServerRecorder(window=True).power_off_blocker(now) == WINDOW_RUNS
    assert _FakeServerRecorder(watching=1).power_off_blocker(now) == power_off.PLAYING
    assert _FakeServerRecorder(saving=1).power_off_blocker(now) == power_off.SAVING
    assert _FakeServerRecorder(after=1).power_off_blocker(now) == power_off.AFTER
    assert _FakeServerRecorder(jobs=[{"status": "recording"}]).power_off_blocker(now) == \
        power_off.RECORDING


def test_the_server_powers_off_after_its_notice():
    rec = _FakeServerRecorder()
    c = power_off.Countdown(notice=60)
    assert headless.power_off_look(rec, c, lambda: 0) == "notice"
    assert headless.power_off_look(rec, c, lambda: 30) == ""
    rec.rec.jobs.append({"status": "recording"})
    assert headless.power_off_look(rec, c, lambda: 40) == "kept"
    rec.rec.jobs.clear()
    assert headless.power_off_look(rec, c, lambda: 50) == "notice"
    assert headless.power_off_look(rec, c, lambda: 111) == "now"
    assert headless.power_off_look(None, power_off.Countdown(), lambda: 0) == ""


def test_a_server_that_runs_takes_the_power_off_a_closing_window_asks(tmp_path, monkeypatch):
    """Power off when done, then Close and keep recording with a `dopeiptv
    --server` running already: the choice was dropped with the window, and
    the computer stayed on. The server takes it as if started with it."""
    from dopeiptv.core import rec_claims
    monkeypatch.setattr(power_off, "command", lambda *a, **k: ["/sbin/poweroff"])
    monkeypatch.delenv("FLATPAK_ID", raising=False)
    window = rec_claims.Claims(str(tmp_path / "c"), rec_claims.WINDOW)
    rec = _FakeServerRecorder(jobs=[{"status": "scheduled", "start": 2 * H, "stop": 3 * H}])
    rec.claims = rec_claims.Claims(str(tmp_path / "c"), rec_claims.SERVER)
    assert headless.power_off_asked(rec) is None
    window.ask_power_off()
    ask = tmp_path / "c" / rec_claims.POWER_OFF
    assert ask.exists()
    c = headless.power_off_asked(rec)
    assert isinstance(c, power_off.Countdown) and not ask.exists()
    assert window.power_off_answer() == rec_claims.POWER_TAKEN
    assert headless.power_off_asked(rec) is None, "once"
    # The recordings listed then, and a window back later drops it, as ever.
    assert headless.power_off_look(rec, c, lambda: 0) == "" and c.until == 3 * H
    rec._window_flag = True
    assert headless.power_off_look(rec, c, lambda: 10) == "dropped"
    # Where this computer cannot be powered off from here the ask is left:
    # the window sees it not taken, and stays open.
    monkeypatch.setattr(power_off, "command", lambda *a, **k: [])
    window.ask_power_off()
    assert headless.power_off_asked(rec) is None and ask.exists()


def test_the_server_waits_for_what_was_listed_as_it_started():
    rec = _FakeServerRecorder(jobs=[{"status": "scheduled", "start": 2 * H, "stop": 3 * H}])
    c = power_off.Countdown(notice=60)
    assert headless.power_off_look(rec, c, lambda: 0) == "" and c.until == 3 * H
    assert headless.power_off_look(rec, c, lambda: 100) == "", "two hours away: kept on"


def test_the_standby_server_ends_once_the_window_is_back():
    life = standby.Lifetime(grace=120)
    assert not life.ends(True, False, 0), "the window that started it, closing"
    assert not life.ends(False, False, 5)
    assert not life.ends(True, True, 600), "it records: until that ends"
    assert life.ends(True, False, 700)
    # The window that started it, still there - its question about the
    # recordings unanswered, say: never, however long. It carries on to
    # this server what it records once it does close.
    kept_open = standby.Lifetime(grace=120)
    assert not kept_open.ends(True, False, 0)
    assert not kept_open.ends(True, False, 130)
    assert not kept_open.ends(True, False, 100_000)
    assert not kept_open.ends(False, False, 100_010), "now it closed"
    assert not kept_open.ends(True, False, 100_020), "back within the grace: from when it went"
    assert kept_open.ends(True, False, 100_130)

    class Rec:
        def __init__(self):
            self.window, self.recording = False, False

        def window_runs(self):
            return self.window

        def records_here(self):
            return self.recording
    r, life = Rec(), standby.Lifetime()
    assert not headless.standby_look(r, life, lambda: 0)
    r.window = True
    assert headless.standby_look(r, life, lambda: 10 + standby.Lifetime.GRACE_S)
    assert headless.standby_look(None, standby.Lifetime()), "no recorder: nothing to stand by for"


def test_standby_stays_on_this_computer_unless_server_mode_is_on(tmp_path):
    from PyQt6.QtCore import QSettings
    s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    assert not headless.standby_bind(["--port", "1"], s)
    assert headless.standby_bind(["--standby"], s)
    s.setValue("nerd_enabled", "true")
    s.setValue("nerd_server", "true")
    assert not headless.standby_bind(["--standby"], s), "server mode as the person set it"


# -- the window's side -------------------------------------------------------------------

class _Proc:
    def __init__(self, ended=False):
        self.ended, self.terminated = ended, False

    def poll(self):
        return 1 if self.ended else None

    def terminate(self):
        self.terminated = True


class _Win(mw_standby._StandbyMixin, QObject):
    def __init__(self):
        super().__init__()
        self.server = False
        self.closed = 0
        self.notes: list[str] = []
        self.plays = False
        self.kids = False
        self.rec = SimpleNamespace(jobs=[], saving=lambda: 0)
        self.answers: list = []
        self.asked: list = []

    def _rec_close_server(self):
        return self.server

    #: What the closing's question about the recordings answers: False -
    #: "Keep dopeIPTV open" (closeEvent ignored, QWidget.close() False).
    closes = True

    def close(self):
        if not self.closes:
            return False
        self.closed += 1
        return True

    def _flash_status(self, text, ms=4000):
        self.notes.append(text)

    def _stoppable(self):
        return self.plays

    def _profile_kids(self):
        return self.kids

    _home = None
    restarted = 0

    def _server_stop(self):
        self._home = None

    def _server_apply(self, wanted=None):
        self.restarted += 1

    def _choice_dialog(self, title, message, options, dont_ask_setting=None,
                       until=None, stay=None):
        self.asked.append(SimpleNamespace(title=title, message=message, options=options,
                                          until=until, stay=stay))
        a = self.answers.pop(0)
        return a() if callable(a) else a


@pytest.fixture
def said(monkeypatch):
    out: list = []
    monkeypatch.setattr(mw_standby.message_box, "warning", lambda *a: out.append(a))
    return out


def test_the_menu_entries(app, monkeypatch):
    w = _Win()
    acts = w._build_standby_actions()
    assert set(acts) == {"standby", "power_off"}
    assert acts["power_off"].isCheckable() and not acts["power_off"].isChecked()
    monkeypatch.setattr(standby, "available", lambda env=None: False)
    assert set(_Win()._build_standby_actions()) == {"power_off"}
    monkeypatch.setattr(power_off, "available", lambda env=None: False)
    assert _Win()._build_standby_actions() == {}, "the Flatpak: neither"


def test_server_mode_gives_its_port_to_standby_and_takes_it_back(app, monkeypatch, said):
    w = _Win()
    w._home = object()
    monkeypatch.setattr(standby, "start", lambda **kw: _Proc(ended=True))
    w._standby_close()
    assert w._home is None and w._standby_paused_server, "stopped before standby starts"
    w._standby_look()
    assert w.restarted == 1 and said, "standby failed: server mode back"
    w2 = _Win()
    kind = {"standby": True}
    w2.rec = SimpleNamespace(jobs=[], _no_claims="",
                             claims=SimpleNamespace(standby_present=lambda: kind["standby"]))
    assert w2._standby_holds_port(), "a standby server ending: tried again"
    kind["standby"] = False
    assert not w2._standby_holds_port(), "the person's own server: asked about at once"


def test_the_window_waits_for_the_port_on_a_timer(app, monkeypatch, said):
    """Server mode's server lets go of its port on a thread of its own: the
    window looks every STANDBY_PORT_LOOK_MS, never joins it."""
    import threading
    started = []
    monkeypatch.setattr(standby, "start", lambda **kw: started.append(1) or _Proc())
    go = threading.Event()
    w = _Win()
    w._home = object()
    w._home_stopping = threading.Thread(target=go.wait, daemon=True)
    w._home_stopping.start()
    t0 = time.monotonic()
    w._standby_close()
    assert time.monotonic() - t0 < 0.5 and started == [], "nothing waited for here"
    w._standby_port_look()
    assert started == [], "still letting go"
    go.set()
    w._home_stopping.join(2)
    w._standby_port_look()
    assert started == [1] and w._standby_timer is not None, "standby starts once it is free"
    w._standby_stop_timer()


def test_standby_calls_off_a_server_mode_that_is_still_to_start(app, monkeypatch, said):
    """Server mode turned off and on a moment ago: its start waits for the
    old one's port. Standby stops that start too, and waits for the port."""
    import threading
    started = []
    monkeypatch.setattr(standby, "start", lambda **kw: started.append(1) or _Proc())
    go = threading.Event()
    w = _Win()
    w._home_start_since = time.monotonic()
    w._home_stopping = threading.Thread(target=go.wait, daemon=True)
    w._home_stopping.start()
    w._standby_close()
    assert w._standby_paused_server and started == [], "called off, its port waited for"
    go.set()
    w._home_stopping.join(2)
    w._standby_port_look()
    assert started == [1]
    w._standby_stop_timer()


def test_a_server_that_runs_takes_it_at_once(app, monkeypatch):
    w = _Win()
    w.server = True
    monkeypatch.setattr(standby, "start", lambda **kw: pytest.fail("nothing started"))
    w._standby_close()
    assert w.closed == 1


def test_keep_open_after_a_standby_close_ends_the_standby_server(app, monkeypatch, said):
    """The standby server stays for as long as the window that started it
    is there: a window kept open after all - its question answered Keep
    dopeIPTV open - had a server beside it for good, and its own server
    mode stayed stopped."""
    w = _Win()
    w.closes = False
    w._home = object()                  # server mode on: stopped for standby
    proc = _Proc()
    monkeypatch.setattr(standby, "start", lambda argv=None, **_kw: proc)
    w._power_off_set(True)
    w._standby_close()
    w.server = True
    w._standby_look()                   # the server is there: the window closes - but is kept
    assert w.closed == 0 and proc.terminated and w._standby_proc is None
    assert w.restarted == 1, "server mode's own server again"
    assert w._power_off_on, "and its power off choice is its own again"
    assert not said and w._standby_kept_timer is None
    w._power_off_set(False)
    # One that records already is left to finish, said, and ended after.
    w = _Win()
    w.closes = False
    proc = _Proc()
    monkeypatch.setattr(standby, "start", lambda argv=None, **_kw: proc)
    recording = [SimpleNamespace(who="server", state="recording", job="j1")]
    w.rec.claims = SimpleNamespace(others=lambda: list(recording))
    w._standby_close()
    w.server = True
    w._standby_look()
    assert not proc.terminated and w.notes[-1] == mw_standby.tr("standby_still_records")
    assert w._standby_kept_timer is not None
    recording.clear()
    w._standby_kept_look()
    assert proc.terminated and w._standby_kept_timer is None
    # A server the person runs themselves is never ended.
    w = _Win()
    w.closes = False
    w.server = True
    w._standby_close()
    assert w.closed == 0 and w._standby_proc is None


class _Asks:
    """The claims as the window's hand-over uses them: *answer* what the
    server says of the ask ("" - nothing)."""

    def __init__(self, answer: str):
        self.answer, self.asked, self.dropped = answer, 0, 0

    def ask_power_off(self):
        self.asked += 1

    def power_off_answer(self):
        return self.answer if self.asked else ""

    def drop_power_off(self):
        self.dropped += 1


def test_the_power_off_goes_to_a_server_that_runs_already(app, monkeypatch, said):
    monkeypatch.setattr(standby, "start", lambda **kw: pytest.fail("nothing started"))
    w = _Win()
    w.server = True
    w.rec.claims = _Asks("taken")
    w._power_off_set(True)
    w._standby_close()
    assert w.closed == 0 and w.rec.claims.asked == 1, "not before the server took it"
    w._power_off_hand_look()
    assert w.closed == 1 and not said and w._standby_timer is None
    # A server that does not take it: the window stays, its choice with it.
    w = _Win()
    w.server = True
    w.rec.claims = _Asks("")
    w._power_off_set(True)
    w._standby_close()
    w._power_off_hand_look()
    assert w.closed == 0 and not said, "still its time"
    w._standby_until = 0.0
    w._power_off_hand_look()
    assert w.closed == 0 and len(said) == 1 and w._power_off_on
    assert said[0][-1] == mw_standby.tr("power_off_not_taken"), "in words of its own"
    assert "server" in mw_standby.tr("power_off_not_taken").lower()
    assert w.rec.claims.dropped == 1 and w._standby_timer is None
    w._power_off_set(False)
    # One the server took out but refused - stale, not a window's: the ask
    # is gone, and that is no "taken". The window stays, at once.
    w = _Win()
    w.server = True
    w.rec.claims = _Asks("refused")
    w._power_off_set(True)
    w._standby_close()
    w._power_off_hand_look()
    assert w.closed == 0 and len(said) == 2 and w._power_off_on
    assert said[1][-1] == mw_standby.tr("power_off_not_taken")
    w._power_off_set(False)


def test_the_window_closes_once_the_server_is_there(app, monkeypatch):
    w = _Win()
    started = {}
    proc = _Proc()

    def start(argv=None, **_kw):
        started["argv"] = argv
        return proc
    monkeypatch.setattr(standby, "start", start)
    w._power_off_set(True)
    w._standby_close()
    assert started["argv"][-1] == "--power-off-when-done", "the choice goes with it"
    assert "--standby" in started["argv"] and w.closed == 0
    w._standby_look()
    assert w.closed == 0, "not yet there"
    w.server = True
    w._standby_look()
    assert w.closed == 1 and w._standby_timer is None
    assert not w._power_off_on, "the server's now"


def test_a_server_that_does_not_come_stays_open_and_is_ended(app, monkeypatch, said):
    w = _Win()
    proc = _Proc()
    monkeypatch.setattr(standby, "start", lambda **kw: proc)
    w._standby_close()
    w._standby_until = time.monotonic() - 1
    w._standby_look()
    assert w.closed == 0 and proc.terminated and said
    w2 = _Win()
    monkeypatch.setattr(standby, "start", lambda **kw: _Proc(ended=True))
    w2._standby_close()
    w2._standby_look()
    assert w2.closed == 0 and len(said) == 2

    def fails(**kw):
        raise OSError("no")
    monkeypatch.setattr(standby, "start", fails)
    w3 = _Win()
    w3._standby_close()
    assert w3.closed == 0 and len(said) == 3 and w3._standby_timer is None


def test_never_while_offline_mode_is_on(app, monkeypatch):
    told = []
    monkeypatch.setattr(mw_standby.message_box, "information", lambda *a: told.append(a))
    monkeypatch.setattr(mw_standby.offline, "on", lambda: True)
    monkeypatch.setattr(standby, "start", lambda **kw: pytest.fail("the server would go online"))
    w = _Win()
    w._standby_close()
    assert told and w.closed == 0 and w._standby_timer is None


def test_power_off_waits_for_what_records_and_plays(app, monkeypatch):
    monkeypatch.setattr(power_off, "run", lambda: pytest.fail("not yet"))
    w = _Win()
    w._power_off_set(True)
    w.rec.jobs = [{"status": "recording"}]
    w._power_off_look()
    w.rec.jobs = [_sched(10 * 60)]
    w._power_off_look()
    w.rec.jobs = []
    w.plays = True
    w._power_off_look()
    assert not w.asked and w._power_off_on


def test_power_off_waits_while_a_device_watches_through_server_mode(app, monkeypatch):
    """A TV in another room watching through the window's server mode was
    not counted as playing: the computer powered off under it."""
    monkeypatch.setattr(power_off, "run", lambda: pytest.fail("not yet"))
    w = _Win()
    watching = [1]
    w._home = SimpleNamespace(restream=SimpleNamespace(in_use=lambda: watching[0]))
    w._power_off_set(True)
    w._power_off_look()
    assert not w.asked and w._power_off_on
    assert w._power_off_blocker() == power_off.PLAYING
    watching[0] = 0
    assert w._power_off_blocker() == ""


def test_no_answer_by_the_deadline_powers_off(app, monkeypatch):
    ran = []
    monkeypatch.setattr(power_off, "run", lambda: ran.append(1) or "")
    w = _Win()
    w._power_off_set(True)
    w.answers = [lambda: (monkeypatch.setattr(mw_standby.time, "time", lambda: 1e12), None)[1]]
    w._power_off_look()
    q = w.asked[0]
    assert q.options[1][1] == "primary", "Enter cancels"
    assert ran and w.closed == 1 and w._close_forced
    assert not w._power_off_on


def test_power_off_now_and_cancel(app, monkeypatch, said):
    ran = []
    monkeypatch.setattr(power_off, "run", lambda: ran.append(1) or "")
    w = _Win()
    w._power_off_set(True)
    w.answers = [1]
    w._power_off_look()
    assert not ran and not w._power_off_on
    w._power_off_set(True)
    w.answers = [0]
    w._power_off_look()
    assert ran == [1] and w.closed == 1


def test_something_due_meanwhile_keeps_the_choice(app, monkeypatch):
    monkeypatch.setattr(power_off, "run", lambda: pytest.fail("kept on"))
    w = _Win()
    w._power_off_set(True)

    def meanwhile():
        assert w.asked[0].stay()
        w.rec.jobs = [_sched(5 * 60)]
        assert not w.asked[0].stay(), "the question closes"
        return None
    w.answers = [meanwhile]
    w._power_off_look()
    assert w._power_off_on and w.closed == 0


def test_a_failed_power_off_is_said_and_taken_back(app, monkeypatch, said):
    monkeypatch.setattr(power_off, "run", lambda: "exit 1")
    w = _Win()
    w._power_off_set(True)
    w.answers = [0]
    w._power_off_look()
    assert said and w.closed == 0 and not w._power_off_on


def test_the_power_off_takes_the_moment_it_is_chosen(app, monkeypatch):
    monkeypatch.setattr(power_off, "run", lambda: pytest.fail("kept on"))
    w = _Win()
    w._build_standby_actions()
    w.rec.jobs = [_sched(2 * H)]
    w._power_off_action.setChecked(True)
    assert w._power_off_until == w.rec.jobs[0]["stop"]
    w._power_off_look()
    assert not w.asked and w._power_off_on


def test_waits_for_the_command_after_a_recording(app, monkeypatch):
    monkeypatch.setattr(power_off, "run", lambda: pytest.fail("kept on"))
    w = _Win()
    w.rec.after_running = lambda most_s: 1
    w._power_off_set(True)
    w._power_off_look()
    assert not w.asked


def test_not_for_a_kids_profile(app):
    w = _Win()
    w._build_standby_actions()
    w._standby_menu_state()
    assert w._power_off_action.isVisible()
    w.kids = True
    w._standby_menu_state()
    assert not w._power_off_action.isVisible()
    w._power_off_action.setChecked(True)
    assert not w._power_off_on and not w._power_off_action.isChecked()


def test_a_download_does_not_keep_the_computer_on_and_the_features_say_so():
    """The maintainer's choice: Power off when recordings are done is about
    recordings. A download in progress carries on at the next start
    (tests/test_downloads.py: the queue survives a restart) - and the
    person is told, where the power off is described."""
    from pathlib import Path
    import inspect
    assert "download" not in ", ".join(inspect.signature(power_off.blocker).parameters)
    text = (Path(__file__).resolve().parent.parent / "docs" / "FEATURES.md").read_text("utf-8")
    item = next(ln for ln in text.splitlines() if ln.startswith("- **Power off when recordings"))
    assert "A download does not keep the computer on" in item
    assert "carries on where it left off at the next start" in item


def test_the_server_waits_for_comskip_and_holds_it_once_the_notice_is_up():
    """core/comskip.py: what it looks through keeps the computer on, and
    nothing new starts once the power off's notice is up."""
    rec = _FakeServerRecorder()
    held: list = []
    rec.rec.analysing = lambda: 1
    rec.rec.hold_analysis = held.append
    assert rec.power_off_blocker(0.0) == power_off.ANALYSING
    rec.rec.analysing = lambda: 0
    c = power_off.Countdown()
    assert headless.power_off_look(rec, c, lambda: 0) == "notice" and held == [True]
    rec.rec.analysing = lambda: 1
    assert headless.power_off_look(rec, c, lambda: 1) == "kept" and held == [True, False]


def test_the_window_waits_for_comskip_and_holds_it_while_it_asks(app, monkeypatch):
    monkeypatch.setattr(power_off, "run", lambda: "no")
    w = _Win()
    w.rec.analysing = lambda: 1
    held: list = []
    w.rec.hold_analysis = held.append
    w._power_off_set(True)
    w._power_off_look()
    assert not w.asked and not held
    w.rec.analysing = lambda: 0
    w.answers = [1]                         # Cancel
    w._power_off_look()
    assert w.asked and held == [True, False]
