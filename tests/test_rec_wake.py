"""Waking the computer before a scheduled recording (core/rec_wake.py,
core/wake_timer.py): only the next wake kept set, a few minutes before the
next recording that is not recording already, moved as the jobs change and
taken away when none is left; Windows through a Task Scheduler task made
by an argument list, Linux only where it is allowed without a password;
nothing set while offline mode is on but for a source at home; never on
macOS or in the Flatpak; what the system says read as from outside."""
from __future__ import annotations

import subprocess
import time
from types import SimpleNamespace

import pytest

from dopeiptv.core import rec_wake, wake_timer

H = 3600.0
NOW = 1_800_000_000.0

POWERCFG = """Power Scheme GUID: 381b4222-f694-41f0-9685-ff5bb260df2e  (Balanced)
  Subgroup GUID: 238c9fa8-0aad-41ed-83f4-97be242c8f20  (Sleep)
    GUID Alias: SUB_SLEEP
    Power Setting GUID: bd3b718a-0680-4d9d-8ab2-e1d2b4ac806d  (Allow wake timers)
      GUID Alias: RTCWAKE
      Possible Setting Index: 000
      Possible Setting Friendly Name: Disable
      Possible Setting Index: 001
      Possible Setting Friendly Name: Enable
      Possible Setting Index: 002
      Possible Setting Friendly Name: Important Wake Timers Only
    Current AC Power Setting Index: 0x00000001
    Current DC Power Setting Index: 0x00000002
"""
STATUS = "Name:\tsystemd\nUmask:\t0002\nCapInh:\t0000000000000000\nCapEff:\t0000000800000000\n"


def _job(start, status="scheduled", **kw):
    return {"id": f"j{start}", "status": status, "start": start, "stop": start + H, **kw}


def test_the_next_wake_is_a_few_minutes_before_the_next_recording():
    jobs = [_job(NOW + 5 * H), _job(NOW + 2 * H), _job(NOW + 30, ), _job(NOW + H, "recording"),
            _job(NOW + H / 2, _elsewhere={"who": "server"}), _job(NOW + 3 * H, "cancelled")]
    w = rec_wake.next_wake(jobs, NOW)
    assert w == rec_wake.Wake(NOW + 2 * H - rec_wake.LEAD_S, NOW + 2 * H, f"j{NOW + 2 * H}")
    assert rec_wake.next_wake([_job(NOW + 30)], NOW) is None, "near: the computer is on"
    w = rec_wake.next_wake([_job(NOW + 4 * 60)], NOW)
    assert w.at == NOW + rec_wake.LEAST_AHEAD_S, "never sooner than it can be set"
    assert rec_wake.next_wake([_job(NOW + H)], NOW, allowed=lambda j: False) is None
    assert rec_wake.next_wake([], NOW) is None
    for odd in (float("inf"), "x", None, -5, 10 ** 30, True):
        assert rec_wake.next_wake([{"status": "scheduled", "start": odd}], NOW) is None


def test_only_a_moved_wake_is_set_again():
    assert rec_wake.moved(None, NOW) and rec_wake.moved(NOW, None)
    assert not rec_wake.moved(None, None) and not rec_wake.moved(NOW, NOW + 30)
    assert rec_wake.moved(NOW, NOW + rec_wake.SLACK_S)


def test_where_it_can_be_tried():
    assert rec_wake.available("linux", {}) == "" and rec_wake.available("win32", {}) == ""
    assert rec_wake.available("darwin", {}) == rec_wake.MACOS
    assert rec_wake.available("linux", {"FLATPAK_ID": "io.github"}) == rec_wake.FLATPAK
    assert rec_wake.available("freebsd13", {}) == rec_wake.OTHER


def test_what_the_system_says_is_read_as_from_outside():
    assert rec_wake.parse_powercfg(POWERCFG) == (1, 2)
    localized = POWERCFG.replace("Current AC Power Setting Index", "Aktueller Wechselstrom-Index")
    assert rec_wake.parse_powercfg(localized) == (1, 2), "its values, not its words"
    assert rec_wake.parse_powercfg("nothing") is None
    assert rec_wake.parse_powercfg("0x00000009 0x00000001") is None
    assert rec_wake.parse_wakealarm("1800000000\n") == 1800000000
    for odd in ("", "\n", "-1", "1e9", "٣٣٣", "9" * 40, None):
        assert rec_wake.parse_wakealarm(odd) is None, odd
    assert rec_wake.wake_alarm_capable(STATUS)
    assert not rec_wake.wake_alarm_capable(STATUS.replace("0000000800000000", "0000003000000000"))
    assert rec_wake.kept('{"how": "rtcwake", "at": 1800000000}') == ("rtcwake", 1800000000)
    for odd in ("", "[]", '{"how": "a b", "at": 1}', '{"how": "x", "at": "inf"}', "{"):
        assert rec_wake.kept(odd) is None, odd


# -- the system's own tools -------------------------------------------------------------


class Ran:
    def __init__(self, answers=None):
        self.calls: list[list[str]] = []
        self.answers = answers or {}

    def __call__(self, argv, **kw):
        assert isinstance(argv, list) and "shell" not in kw, "an argument list, never a shell"
        self.calls.append(argv)
        rc, out = 0, b""
        for word, ans in self.answers.items():
            if any(word in a for a in argv):
                rc, out = ans
        return SimpleNamespace(returncode=rc, stdout=out, stderr=b"")


def test_windows_makes_a_task_of_its_own_with_nothing_but_a_number_in_it(monkeypatch):
    monkeypatch.setenv("SystemRoot", "C:\\Windows")
    argv = wake_timer.windows_set_argv(1_800_000_123.7)
    assert argv[0] == "C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe"
    assert argv[1:5] == ["-NoLogo", "-NoProfile", "-NonInteractive", "-Command"] and len(argv) == 6
    script = argv[5]
    assert "FromUnixTimeSeconds(1800000123)" in script and "-WakeToRun" in script
    assert "-TaskPath '\\dopeIPTV\\'" in script and "-RunLevel Limited" in script
    assert "-LogonType Interactive" in script and "rundll32.exe" in script
    assert "Unregister-ScheduledTask" in wake_timer.windows_clear_argv()[5]


def test_windows_reads_allow_wake_timers_and_never_changes_it(monkeypatch):
    monkeypatch.setenv("SystemRoot", "C:\\Windows")
    ran = Ran({"powercfg": (0, POWERCFG.encode())})
    c = wake_timer.check(ran, platform="win32")
    assert c == wake_timer.Check(wake_timer.WINDOWS, timers_off="dc")
    assert ran.calls == [["C:\\Windows\\System32\\powercfg.exe", "/q", "SCHEME_CURRENT",
                          "SUB_SLEEP", "RTCWAKE"]], "read only: /q, never /setacvalueindex"
    off = Ran({"powercfg": (0, POWERCFG.replace("0x00000001", "0x00000000").encode())})
    assert wake_timer.check(off, platform="win32").timers_off == "ac"
    assert wake_timer.set_wake(wake_timer.WINDOWS, NOW, Ran()) == ""
    assert wake_timer.set_wake(wake_timer.WINDOWS, NOW, Ran({"powershell": (1, b"denied")})) \
        .startswith("exit 1")


def test_not_on_macos_nor_in_the_flatpak():
    assert wake_timer.check(Ran(), platform="darwin") == wake_timer.Check(why=rec_wake.MACOS)


def test_linux_only_where_it_is_allowed_trying_nothing_that_wakes(monkeypatch):
    ran = Ran()
    monkeypatch.setattr(wake_timer, "_rtcwake", lambda: "/usr/sbin/rtcwake")
    monkeypatch.setattr(wake_timer.os, "access", lambda p, m: True)
    monkeypatch.setattr(wake_timer, "_read", lambda p, most=0: "enabled\n")
    assert wake_timer.check(ran, platform="linux") == wake_timer.Check(wake_timer.RTCWAKE)
    assert ran.calls == [["/usr/sbin/rtcwake", "-m", "show", "-d", "rtc0"]], "only reads"
    monkeypatch.setattr(wake_timer.os, "access", lambda p, m: False)
    monkeypatch.setattr(wake_timer, "_user_systemd_capable", lambda uid=None: False)
    assert wake_timer.check(Ran(), platform="linux") == wake_timer.Check(why=wake_timer.NOT_ALLOWED)
    assert wake_timer.set_wake(wake_timer.RTCWAKE, NOW, ran) == ""
    assert ran.calls[-1] == ["/usr/sbin/rtcwake", "-m", "no", "-d", "rtc0", "-t", str(int(NOW))]


def test_rtcwakes_alarm_is_taken_away_only_while_it_is_ours(monkeypatch):
    monkeypatch.setattr(wake_timer, "_rtcwake", lambda: "/usr/sbin/rtcwake")
    alarm = {"text": f"{int(NOW)}\n"}
    monkeypatch.setattr(wake_timer, "_read", lambda p, most=0: alarm["text"])
    ran = Ran()
    assert wake_timer.clear(wake_timer.RTCWAKE, NOW, ran) == ""
    assert ran.calls == [["/usr/sbin/rtcwake", "-m", "disable", "-d", "rtc0"]]
    alarm["text"] = f"{int(NOW) + 600}\n"
    ran = Ran()
    assert wake_timer.clear(wake_timer.RTCWAKE, NOW, ran) == "" and ran.calls == [], "another's"


def test_systemds_timer_only_with_its_capability():
    argvs = wake_timer.systemd_set_argvs(NOW)
    made = argvs[-1]
    assert "--user" in made and "--timer-property=WakeSystem=true" in made
    assert any(a.startswith("--on-calendar=") and a.endswith(" UTC") for a in made)


def test_a_systemd_timer_that_fired_is_gone_already():
    """Its recording done and none to come: the timer went as it fired, and
    systemctl has nothing to stop (exit 5). That is taken away - else the
    wake stayed "set" and was tried again at every change of the jobs."""
    gone = Ran({"systemctl": (5, b"Failed to stop dopeiptv-wake.timer: Unit not loaded.")})
    assert wake_timer.clear(wake_timer.SYSTEMD, NOW, gone) == ""
    assert gone.calls and gone.calls[0][1:] == ["--user", "stop", "dopeiptv-wake.timer"]
    assert wake_timer.clear(wake_timer.SYSTEMD, NOW, Ran({"systemctl": (1, b"no bus")})) \
        .startswith("exit 1")


# -- the recorder keeps it --------------------------------------------------------------


@pytest.fixture(scope="module")
def app():
    pytest.importorskip("PyQt6.QtWidgets")
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture
def rec(app, tmp_path, monkeypatch):
    from PyQt6.QtCore import QSettings

    from dopeiptv.core.recording import RecordingManager
    s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    s.setValue("recordings_dir", str(tmp_path / "rec"))
    s.setValue(rec_wake.SETTING, "true")
    told: list = []
    monkeypatch.setattr(rec_wake, "available", lambda *a, **k: "")
    monkeypatch.setattr(wake_timer, "check", lambda *a, **k: wake_timer.Check(wake_timer.RTCWAKE))
    monkeypatch.setattr(wake_timer, "set_wake",
                        lambda how, at, *a: told.append(("set", how, int(at))) or "")
    monkeypatch.setattr(wake_timer, "clear",
                        lambda how, at=None, *a: told.append(("clear", how, int(at or 0))) or "")
    m = RecordingManager(s)
    m._timer.stop()
    m.told = told
    yield m
    m.shutdown()


def _settle(app_rec):
    from PyQt6.QtCore import QCoreApplication
    app_rec.wake_settle()
    end = time.monotonic() + 5
    while app_rec._wake_busy and time.monotonic() < end:
        QCoreApplication.processEvents()
        time.sleep(0.01)
    assert not app_rec._wake_busy


def test_the_recorder_sets_moves_and_takes_away_the_one_wake(rec):
    now = time.time()
    job = rec.add_job("http://a.example.com/1.ts", "News", now + 3 * H, now + 4 * H)
    _settle(rec)
    at = int(now + 3 * H - rec_wake.LEAD_S)
    assert rec.told == [("set", "rtcwake", at)] and rec.wake_kept() == ("rtcwake", at)
    _settle(rec)
    assert len(rec.told) == 1, "not moved: not set again"
    rec.update_job_times(job["id"], now + 5 * H, now + 6 * H)
    _settle(rec)
    assert rec.told[-1] == ("set", "rtcwake", int(now + 5 * H - rec_wake.LEAD_S))
    rec.cancel(job["id"])
    _settle(rec)
    assert rec.told[-1][0] == "clear" and rec.wake_kept() is None, "none left: taken away"


def test_turned_off_it_is_taken_away_and_a_server_leaves_it_to_a_window(rec):
    now = time.time()
    rec.add_job("http://a.example.com/1.ts", "News", now + 3 * H, now + 4 * H)
    _settle(rec)
    rec.settings.setValue(rec_wake.SETTING, "false")
    _settle(rec)
    assert rec.told[-1][0] == "clear"
    rec.settings.setValue(rec_wake.SETTING, "true")
    rec.defer = lambda: True            # the server, while a window runs
    n = len(rec.told)
    _settle(rec)
    assert len(rec.told) == n


def test_offline_only_a_recording_at_home_wakes_it(rec, monkeypatch):
    from dopeiptv.core import offline
    now = time.time()
    rec.add_job("http://provider.example.com/1.ts", "Far", now + 2 * H, now + 3 * H)
    home = rec.add_job("http://192.168.1.20:8001/1:0:1", "Box", now + 4 * H, now + 5 * H)
    rec.add_job("", "Portal", now + H, now + 2 * H,
                extra={rec.LATER: {"source": "s", "stream_id": 7}})
    monkeypatch.setattr(offline, "on", lambda: True)
    monkeypatch.setattr(offline, "stream_refusal",
                        lambda url: "" if "192.168." in url else "offline")
    w = rec.wake_next()
    assert w is not None and w.job == home["id"]


def test_as_the_window_closes_the_wake_is_taken_away(rec):
    """Nothing would record what it wakes for: a computer that powered on
    from off for it would stay on with nothing running."""
    now = time.time()
    rec.add_job("http://a.example.com/1.ts", "News", now + 3 * H, now + 4 * H)
    _settle(rec)
    assert rec.wake_kept() is not None
    rec.shutdown()
    assert rec.told[-1][0] == "clear" and rec.wake_kept() is None


def _with_claims(tmp_path, monkeypatch, who, other_runs):
    from PyQt6.QtCore import QSettings

    from dopeiptv.core import rec_claims
    from dopeiptv.core.recording import RecordingManager
    s = QSettings(str(tmp_path / "c.ini"), QSettings.Format.IniFormat)
    s.setValue("recordings_dir", str(tmp_path / "rec"))
    s.setValue(rec_wake.SETTING, "true")
    s.setValue(rec_wake.KEPT_KEY, wake_timer.kept_value("rtcwake", time.time() + H))
    told: list = []
    monkeypatch.setattr(rec_wake, "available", lambda *a, **k: "")
    monkeypatch.setattr(wake_timer, "clear", lambda how, at=None, *a: told.append(how) or "")
    folder = str(tmp_path / "claims")
    other = rec_claims.Claims(folder, rec_claims.SERVER if who == rec_claims.WINDOW
                              else rec_claims.WINDOW)
    if other_runs:
        assert other.hold_presence()
    m = RecordingManager(s, claims=rec_claims.Claims(folder, who))
    m._timer.stop()
    return m, told, other


@pytest.mark.parametrize("who", ["window", "server"])
def test_at_the_close_the_wake_stays_only_while_the_other_recorder_runs_on(
        app, tmp_path, monkeypatch, who):
    """The window closing with `dopeiptv --server` there (standby too) -
    and the server stopping with a window there - leaves the wake to it."""
    m, told, other = _with_claims(tmp_path, monkeypatch, who, True)
    m.shutdown()
    assert told == [] and m.wake_kept() is not None
    other.let_go_all()
    m, told, other = _with_claims(tmp_path, monkeypatch, who, False)
    m.shutdown()
    assert told == ["rtcwake"] and m.wake_kept() is None


def test_a_tool_that_fails_at_the_close_keeps_what_is_set_for_the_next_start(rec, monkeypatch):
    rec.settings.setValue(rec_wake.KEPT_KEY, wake_timer.kept_value("rtcwake", time.time() + H))
    monkeypatch.setattr(wake_timer, "clear", lambda *a: "exit 1: no")
    rec.shutdown()
    assert rec.wake_kept() is not None


def test_what_it_runs_takes_no_more_than_its_time(monkeypatch):
    def slow(argv, **kw):
        raise subprocess.TimeoutExpired(argv, kw.get("timeout"))
    rc, why = wake_timer._run(["x"], slow, 1)
    assert rc == -1 and "Timeout" in why


def test_the_start_looks_at_what_the_last_run_set(rec, app):
    """A wake an earlier run set for a recording cancelled since is taken
    away at the start, without waiting for a change."""
    from PyQt6.QtCore import QSettings

    from dopeiptv.core.recording import RecordingManager
    rec.settings.setValue(rec_wake.KEPT_KEY, wake_timer.kept_value("rtcwake", time.time() + H))
    rec.settings.sync()
    again = RecordingManager(QSettings(rec.settings.fileName(), QSettings.Format.IniFormat))
    again._timer.stop()
    assert again._wake_timer is not None and again._wake_timer.isActive()
    again._wake_timer.stop()
    _settle(again)
    assert rec.told[-1][0] == "clear" and again.wake_kept() is None
    again.shutdown()
