"""Power off the computer when the recordings are done, no Qt (the window's
side ui/mw_standby.py, the standby server's headless.py).

A one-off choice for this run, never a setting: the person turns it on for
tonight's recordings, and the next start knows nothing of it.

**When** (``blocker``): only when nothing records - here or in the other
recorder -, nothing is due within ``AHEAD_S`` (a recording due and still
waiting for a connection counts), no recording is being saved as MP4, and
nothing plays. Then a notice of ``NOTICE_S`` with Cancel (the window's), and
only then the command. The command after each recording (Nerd) is not
waited for: it is the person's own program.

**How** (``command``): a real power off, not sleep - Windows' ``shutdown /s
/t 0`` by its full path under System32, Linux's ``systemctl poweroff``
(logind allows it to the person at the computer), macOS through System
Events' ``shut down`` (asked of the person once, as macOS asks before an
app controls another). An argument list, never a shell; nothing from
outside in it. ``run`` says why it could not, and then nothing more
happens: the app goes on as before."""
from __future__ import annotations

import shutil
import subprocess
import sys
from typing import Any, Callable, Iterable

from .num import number

#: A recording due this soon keeps the computer on.
AHEAD_S = 30 * 60.0
#: The notice before the power off, with Cancel.
NOTICE_S = 60.0
#: How often the window and the standby server look again while it is on.
LOOK_S = 30.0

RECORDING, DUE, SAVING, PLAYING = "recording", "due", "saving", "playing"


def blocker(jobs: Iterable[Any], now: float, saving: int = 0, playing: bool = False) -> str:
    """What keeps the computer on now ("" - nothing): RECORDING, DUE,
    SAVING (an MP4 being made) or PLAYING."""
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
            if start is None or start <= now + AHEAD_S:
                due = True
    if due:
        return DUE
    if saving:
        return SAVING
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
        return ["/usr/bin/osascript", "-e", 'tell application "System Events" to shut down']
    path = which("systemctl")
    return [path, "poweroff"] if path else []


def run(argv: list[str] | None = None, runner: Callable[..., Any] = subprocess.run) -> str:
    """Power off now. "" once the system took it, else why not (in English,
    for the log; the window says it in the person's words)."""
    argv = command() if argv is None else argv
    if not argv:
        return "no command to power off this computer"
    from .player_exec import NO_WINDOW
    try:
        res = runner(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.PIPE, timeout=30, check=False,
                     creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as e:
        return f"{type(e).__name__}: {e}"
    if res.returncode:
        err = (res.stderr or b"")[:300].decode("utf-8", "replace").strip()
        return f"exit {res.returncode}" + (f": {err}" if err else "")
    return ""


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
