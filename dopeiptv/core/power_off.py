"""Power off the computer when the recordings are done, no Qt (the window's
side ui/mw_standby.py, the standby server's headless.py).

A one-off choice for this run, never a setting: the person turns it on for
tonight's recordings, and the next start knows nothing of it. Not offered
in the Flatpak (``available``): the sandbox has neither ``systemctl`` nor a
way to logind.

**Which recordings** (``last_end``): every one on the list when the choice
is made - scheduled or recording - and any added since that starts before
the last of them ends (``until``). The window takes that moment as the
choice is ticked, the standby server as it starts. Beside them, one due
within ``AHEAD_S`` keeps it on too.

**When** (``blocker``): only when nothing records - here or in the other
recorder -, none of those recordings is still to come, no recording is
being saved as MP4, no command after a recording runs (Nerd's: it may be
moving or converting the file - waited for ``AFTER_WAIT_S`` at most), comskip
looks through no recording for its adverts (core/comskip.py: nothing new
starts once the notice is up), and nothing plays. A download does not keep it on (core/downloads.py: its
queue is kept, and one in progress carries on from its ``.part`` at the
next start). Then a notice of ``NOTICE_S`` with Cancel (the window's),
and only then the command.

**How** (``command``): a real power off, not sleep - Windows' ``shutdown /s
/t 0`` by its full path under System32, Linux's ``systemctl poweroff``
(logind allows it to the person at the computer), else elogind's
``loginctl poweroff``, macOS through System Events' ``shut down`` - whose
consent is asked as the choice is made (``consent``), not at night with
nobody at the computer. An argument list, never a shell, nothing from
outside in it, and the system's own library paths (core/xdg.system_env).
``run`` says why it could not, and then nothing more happens."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from typing import Any, Callable, Iterable, Mapping

from .num import number

#: A recording due this soon keeps the computer on, whenever it was added.
AHEAD_S = 30 * 60.0
#: The notice before the power off, with Cancel.
NOTICE_S = 60.0
#: How often the window looks again while it is on.
LOOK_S = 30.0
#: How long the command after a recording is waited for, at most.
AFTER_WAIT_S = 30 * 60.0

RECORDING, DUE, SAVING, AFTER, PLAYING = "recording", "due", "saving", "after", "playing"
#: comskip looks through a recording for its adverts (core/comskip.py).
ANALYSING = "analysing"

#: macOS: the Apple Event the power off sends, and a harmless one that asks
#: for the person's consent to it.
_MAC_OFF = 'tell application "System Events" to shut down'
_MAC_ASK = 'tell application "System Events" to get version'


def available(env: Mapping[str, str] | None = None) -> bool:
    """Whether the power off can be offered: never inside the Flatpak nor
    the Snap (core/snap.py) - neither sandbox lets it power the computer
    off."""
    env = os.environ if env is None else env
    from . import snap
    return not env.get("FLATPAK_ID") and not snap.in_snap(env)


def last_end(jobs: Iterable[Any], now: float) -> float:
    """When the last recording on the list now ends (scheduled or recording);
    *now* when there is none. One with no end (recording until stopped)
    counts by its status alone."""
    end = now
    for j in jobs or ():
        if not isinstance(j, dict) or j.get("status") not in ("scheduled", "recording"):
            continue
        stop = number(j.get("stop"))
        if stop is not None and stop > end:
            end = stop
    return end


def blocker(jobs: Iterable[Any], now: float, saving: int = 0, playing: bool = False,
            until: float | None = None, after: int = 0, analysing: int = 0) -> str:
    """What keeps the computer on now ("" - nothing): RECORDING, DUE (one
    that starts by *until* - ``last_end`` when the choice was made - or
    within AHEAD_S), SAVING (an MP4 being made), AFTER (a command after a
    recording runs), ANALYSING (comskip looks through one for its adverts,
    or one waits its turn - each bounded by comskip's own time limit) or
    PLAYING."""
    horizon = max(now + AHEAD_S, until or 0.0)
    due = False
    for j in jobs or ():
        if not isinstance(j, dict):
            continue
        status = j.get("status")
        if status == "recording":
            return RECORDING
        if status == "scheduled":
            start, stop = number(j.get("start")), number(j.get("stop"))
            if stop is not None and stop <= now:
                continue
            if start is None or start <= horizon:
                due = True
    if due:
        return DUE
    if saving:
        return SAVING
    if after:
        return AFTER
    if analysing:
        return ANALYSING
    if playing:
        return PLAYING
    return ""


def command(platform: str | None = None,
            which: Callable[[str], str | None] = shutil.which) -> list[str]:
    """The command that powers this computer off; [] where there is none."""
    platform = platform or sys.platform
    if platform == "win32":
        from .player_exec import system_program
        return [system_program("shutdown.exe"), "/s", "/t", "0"]
    if platform == "darwin":
        return ["/usr/bin/osascript", "-e", _MAC_OFF]
    for tool in ("systemctl", "loginctl"):
        path = which(tool)
        if path:
            return [path, "poweroff"]
    return []


def _run(argv: list[str], runner: Callable[..., Any], timeout: float) -> str:
    from .player_exec import NO_WINDOW
    from .xdg import system_env
    try:
        res = runner(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.PIPE, timeout=timeout, check=False,
                     env=system_env(), creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as e:
        return f"{type(e).__name__}: {e}"
    if res.returncode:
        err = (res.stderr or b"")[:300].decode("utf-8", "replace").strip()
        return f"exit {res.returncode}" + (f": {err}" if err else "")
    return ""


def run(argv: list[str] | None = None, runner: Callable[..., Any] = subprocess.run) -> str:
    """Power off now. "" once the system took it, else why not (in English,
    for the log; the window says it in the person's words)."""
    argv = command() if argv is None else argv
    if not argv:
        return "no command to power off this computer"
    if len(argv) == 2 and argv[1] == "poweroff" and os.path.basename(argv[0]) == "systemctl":
        why = _run(argv, runner, 30)
        loginctl = shutil.which("loginctl") if why else None
        return _run([loginctl, "poweroff"], runner, 30) if loginctl else why
    return _run(argv, runner, 30)


def consent(platform: str | None = None, runner: Callable[..., Any] = subprocess.run) -> str:
    """macOS: ask now for the consent the power off needs (a harmless Apple
    Event to System Events; macOS shows its question the first time, and the
    answer is kept). "" - given, or nothing to ask elsewhere - else why not.
    Blocks while macOS asks: off the window's thread."""
    if (platform or sys.platform) != "darwin":
        return ""
    return _run(["/usr/bin/osascript", "-e", _MAC_ASK], runner, 120)


class Countdown:
    """The standby server's side (headless.py), with no one to ask: the
    computer powers off once nothing has kept it on for ``notice`` seconds
    in a row (each look's *why* from ``blocker``). A window that runs once
    the one that started the server has closed drops it for good - the
    person is back, and the window has a choice of its own (``gone``).
    Until no window has run, it waits (``away``)."""

    def __init__(self, notice: float = NOTICE_S) -> None:
        self.notice = notice
        self.since: float | None = None
        self.gone = False
        self.away = False
        #: The end of the last recording on the list as the server started
        #: (``last_end``), taken at its first look.
        self.until: float | None = None

    def tick(self, why: str, now: float, window: bool = False) -> str:
        """"" (nothing to do), "notice" (the countdown began), "kept" (it
        was stopped: *why* came back), "now" (power off), "dropped" (a
        window runs: never again this run)."""
        if self.gone:
            return ""
        if window:
            if not self.away:
                return ""           # the window that started it, still closing
            self.gone = True
            return "dropped"
        self.away = True
        if why:
            if self.since is None:
                return ""
            self.since = None
            return "kept"
        if self.since is None:
            self.since = now
            return "notice"
        if now - self.since >= self.notice:
            self.gone = True
            return "now"
        return ""
