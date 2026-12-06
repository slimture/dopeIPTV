"""The system's own way to wake the computer at a time, no Qt
(core/rec_wake.py says when; core/recording.py runs this off the window's
thread). Every program by an argument list, never a shell, nothing from
outside in it - a time the app computed, as a number -, by its full path
on Windows (core/player_exec.system_program) and with the system's own
library paths (core/xdg.system_env), as core/power_off.py runs its command.

**Windows** (``WINDOWS``): a task of the user's own in Task Scheduler's
``\\dopeIPTV\\`` folder, made with PowerShell's ScheduledTasks cmdlets
(``schtasks`` cannot ask for WakeToRun): one trigger at the time, "Wake
the computer to run this task", run only while the user is logged on, at
the user's own rights - no administrator -, and a harmless action (a task
needs one; ``rundll32`` with nothing to do, which shows no window and
ends at once). Made again over itself to move it, unregistered to take it
away. Whether Windows lets wake timers wake it at all ("Allow wake
timers" in the power plan, plugged in and on battery) is read with
``powercfg`` - read only, never changed (``check``'s *timers_off*).

**Linux**, only where the computer allows it without a password - found
out honestly, waking and suspending nothing:

* ``RTCWAKE``: ``rtcwake -m no`` sets the clock's alarm and does nothing
  else, where this user may open the RTC (``/dev/rtc0`` readable - a udev
  rule the administrator added once; docs/FEATURES.md says how) and the
  RTC may wake the computer; tried by ``rtcwake -m show``, which only
  reads. Taken away (``-m disable``) only while the alarm is still the one
  set here (``/sys/class/rtc/rtc0/wakealarm``): another program's is left.
* ``SYSTEMD``: a timer of the user's own systemd with ``WakeSystem=true``
  (``systemd-run --user``), where the user's systemd holds CAP_WAKE_ALARM
  (its ``/proc/<pid>/status``) - without it systemd sets the timer but it
  wakes nothing, so it is not offered.

Neither: ``check`` says why (``NOT_ALLOWED``) and nothing is set. Never
sudo, pkexec or a file of the system's written.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import Any, Callable

from . import rec_wake

WINDOWS, RTCWAKE, SYSTEMD = "windows", "rtcwake", "systemd"
#: Why a Linux computer has no way here (``Check.why``).
NOT_ALLOWED, NO_TOOL = "not-allowed", "no-tool"
#: Task Scheduler's folder and task, the systemd unit.
TASK_PATH = "\\dopeIPTV\\"
TASK_NAME = "Wake for a recording"
UNIT = "dopeiptv-wake"
#: systemctl's exit code for a unit that is not loaded: a timer that
#: fired - its recording done - is there no more to stop.
SYSTEMD_NOT_LOADED = 5
#: The RTC used.
RTC = "rtc0"
#: How long one of these programs may take.
RUN_S = 60.0
#: Processes looked at for the user's systemd, at most.
PROC_MOST = 100_000


@dataclass(frozen=True)
class Check:
    """What this computer allows: the way (``how``: WINDOWS, RTCWAKE,
    SYSTEMD; "" none), why none (``why``), and on Windows whether "Allow
    wake timers" is off (``timers_off``: "ac" - plugged in, "dc" - on
    battery only, "" neither, or not known)."""
    how: str = ""
    why: str = ""
    timers_off: str = ""


Runner = Callable[..., Any]


def _run(argv: list[str], runner: Runner = subprocess.run, timeout: float = RUN_S
         ) -> tuple[int, str]:
    """(exit code, its output - at most rec_wake.TEXT_MAX of it) - (-1, why)
    when it could not run."""
    from .player_exec import NO_WINDOW
    from .xdg import system_env
    try:
        res = runner(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                     stderr=subprocess.PIPE, timeout=timeout, check=False,
                     env=system_env(), creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as e:
        return -1, f"{type(e).__name__}: {e}"
    out = (res.stdout or b"")[:rec_wake.TEXT_MAX] + (res.stderr or b"")[:4096]
    return int(res.returncode), out.decode("utf-8", "replace")


def _read(path: str, most: int = rec_wake.TEXT_MAX) -> str | None:
    try:
        with open(path, "rb") as fh:
            return fh.read(most).decode("utf-8", "replace")
    except OSError:
        return None


# -- Windows -----------------------------------------------------------------------------

def powershell() -> str:
    from .player_exec import system_program
    return system_program("WindowsPowerShell", "v1.0", "powershell.exe")


def _ps(script: str) -> list[str]:
    return [powershell(), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script]


def windows_set_argv(at: float) -> list[str]:
    """PowerShell's argument list that makes (or moves) the wake task for
    *at* - a whole number of seconds the app computed, nothing else from
    anywhere in it."""
    secs = int(at)
    script = (
        "$ErrorActionPreference = 'Stop'; "
        f"$at = [DateTimeOffset]::FromUnixTimeSeconds({secs}).LocalDateTime; "
        "$t = New-ScheduledTaskTrigger -Once -At $at; "
        "$a = New-ScheduledTaskAction -Execute (Join-Path $env:SystemRoot 'System32\\rundll32.exe'); "
        "$s = New-ScheduledTaskSettingsSet -WakeToRun -AllowStartIfOnBatteries "
        "-DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 1); "
        "$p = New-ScheduledTaskPrincipal -UserId "
        "([System.Security.Principal.WindowsIdentity]::GetCurrent().Name) "
        "-LogonType Interactive -RunLevel Limited; "
        f"Register-ScheduledTask -TaskPath '{TASK_PATH}' -TaskName '{TASK_NAME}' "
        "-Trigger $t -Action $a -Settings $s -Principal $p -Force | Out-Null")
    return _ps(script)


def windows_clear_argv() -> list[str]:
    return _ps(f"Unregister-ScheduledTask -TaskPath '{TASK_PATH}' -TaskName '{TASK_NAME}' "
               "-Confirm:$false -ErrorAction SilentlyContinue")


def windows_timers(runner: Runner = subprocess.run) -> str:
    """Whether "Allow wake timers" is off: "ac", "dc" or "" (read only)."""
    from .player_exec import system_program
    rc, out = _run([system_program("powercfg.exe"), "/q", "SCHEME_CURRENT", "SUB_SLEEP",
                    "RTCWAKE"], runner, 20)
    got = rec_wake.parse_powercfg(out) if rc == 0 else None
    if got is None:
        return ""
    ac, dc = got
    return "ac" if ac != 1 else "dc" if dc != 1 else ""


# -- Linux --------------------------------------------------------------------------------

def _rtcwake() -> str | None:
    found = shutil.which("rtcwake")
    if found:
        return found
    for folder in ("/usr/sbin", "/sbin", "/usr/bin"):
        path = os.path.join(folder, "rtcwake")
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


def _rtc_wakes() -> bool:
    """Whether the RTC may wake the computer (its device says so, or says
    nothing)."""
    text = _read(f"/sys/class/rtc/{RTC}/device/power/wakeup", 64)
    return text is None or text.strip() == "enabled"


def rtcwake_allowed(runner: Runner = subprocess.run) -> bool:
    """rtcwake there, this user allowed to open the RTC, the RTC able to
    wake the computer, and ``rtcwake -m show`` - which only reads - working."""
    exe = _rtcwake()
    if not exe or not os.access(f"/dev/{RTC}", os.R_OK) or not _rtc_wakes():
        return False
    rc, _out = _run([exe, "-m", "show", "-d", RTC], runner, 20)
    return rc == 0


def _user_systemd_capable(uid: int | None = None) -> bool:
    """Whether this user's own systemd holds CAP_WAKE_ALARM."""
    uid = os.getuid() if uid is None and hasattr(os, "getuid") else uid
    try:
        pids = [p for p in os.listdir("/proc") if p.isdigit()][:PROC_MOST]
    except OSError:
        return False
    for pid in pids:
        try:
            if os.stat(f"/proc/{pid}").st_uid != uid:
                continue
        except OSError:
            continue
        if (_read(f"/proc/{pid}/comm", 64) or "").strip() != "systemd":
            continue
        if b"--user" not in (_read(f"/proc/{pid}/cmdline", 4096) or "").encode():
            continue
        return rec_wake.wake_alarm_capable(_read(f"/proc/{pid}/status", 16384))
    return False


def systemd_set_argvs(at: float) -> list[list[str]]:
    """The user's systemd told to wake at *at*: the last timer stopped,
    then one made for it."""
    run, ctl = shutil.which("systemd-run") or "systemd-run", shutil.which("systemctl") or "systemctl"
    when = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(int(at)))
    true = shutil.which("true") or "/bin/true"
    return [[ctl, "--user", "stop", f"{UNIT}.timer"],
            [ctl, "--user", "reset-failed", f"{UNIT}.timer", f"{UNIT}.service"],
            [run, "--user", f"--unit={UNIT}", "--description=dopeIPTV: wake for a recording",
             f"--on-calendar={when}", "--timer-property=WakeSystem=true",
             "--timer-property=AccuracySec=1s", true]]


# -- the way here ----------------------------------------------------------------------------

def check(runner: Runner = subprocess.run, platform: str | None = None) -> Check:
    """(off the window's thread: it runs programs) What this computer
    allows - waking and suspending nothing."""
    platform = platform or sys.platform
    if rec_wake.available(platform) != "":
        return Check(why=rec_wake.available(platform))
    if platform == "win32":
        return Check(WINDOWS, timers_off=windows_timers(runner))
    if rtcwake_allowed(runner):
        return Check(RTCWAKE)
    if shutil.which("systemd-run") and _user_systemd_capable():
        return Check(SYSTEMD)
    return Check(why=NOT_ALLOWED)


def set_wake(how: str, at: float, runner: Runner = subprocess.run) -> str:
    """Wake the computer at *at* the way *how*; "" once set, else why not
    (English, for the log)."""
    if how == WINDOWS:
        rc, out = _run(windows_set_argv(at), runner)
    elif how == RTCWAKE:
        exe = _rtcwake()
        if not exe:
            return "rtcwake is not there"
        rc, out = _run([exe, "-m", "no", "-d", RTC, "-t", str(int(at))], runner)
    elif how == SYSTEMD:
        rc, out = 0, ""
        for argv in systemd_set_argvs(at):
            rc, out = _run(argv, runner)     # the stop and reset may find nothing
    else:
        return "no way to wake this computer"
    return "" if rc == 0 else f"exit {rc}: {out.strip()[:300]}"


def clear(how: str, at: float | None = None, runner: Runner = subprocess.run) -> str:
    """The wake set the way *how* (at *at*) taken away; "" once gone."""
    if how == WINDOWS:
        rc, out = _run(windows_clear_argv(), runner)
    elif how == RTCWAKE:
        alarm = rec_wake.parse_wakealarm(_read(f"/sys/class/rtc/{RTC}/wakealarm", 64))
        if alarm is None or at is None or abs(alarm - at) > 2:
            return ""                   # none, or another's: left as it is
        exe = _rtcwake()
        if not exe:
            return "rtcwake is not there"
        rc, out = _run([exe, "-m", "disable", "-d", RTC], runner)
    elif how == SYSTEMD:
        ctl = shutil.which("systemctl") or "systemctl"
        rc, out = _run([ctl, "--user", "stop", f"{UNIT}.timer"], runner)
        if rc == SYSTEMD_NOT_LOADED:
            return ""                   # it fired, or was never there: gone already
    else:
        return ""
    return "" if rc == 0 else f"exit {rc}: {out.strip()[:300]}"


def kept_value(how: str, at: float) -> str:
    """What the settings keep of a wake set (rec_wake.KEPT_KEY)."""
    return json.dumps({"how": how, "at": int(at)})
