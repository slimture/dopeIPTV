"""Start ``dopeiptv --server`` with the computer, no Qt (Settings > Nerd >
Remote and automation's server card asks, ui/nerd_autostart.py; in the
Flatpak services/background_portal.py asks the desktop instead).

**What starts** (``command``): this very copy of the app as a plain server
- core/standby.server_argv with *standby* False: the AppImage's own file
(only when this process runs from it: an APPIMAGE inherited from an
AppImage's terminal names another program), the frozen program, the checkout's ``dopeiptv.py`` under the same Python
(``pythonw.exe`` on Windows where it is there), or an installed
``dopeiptv`` command - and ``--server``. An argument list, never a shell;
no environment and nothing secret in the entry: the server reads its
settings as it always does.

**Where** (``way``):

* Linux (``SYSTEMD``): a unit of the user's own systemd,
  ``$XDG_CONFIG_HOME/systemd/user/dopeiptv-server.service``
  (``unit_text``), enabled - ``systemctl --user enable`` - but not started
  now: the window's own server mode may hold the port. Restarted only after
  a crash (``Restart=on-failure``), never for exit 2, the server's own
  refusal - a settings file not private, its port in use
  (``RestartPreventExitStatus=2``) - and at most every 30 s. It starts
  when the user logs in, or when the computer starts where the user
  lingers (``loginctl enable-linger``: ``lingers``). On while the unit is
  enabled (``systemctl --user is-enabled``) and its program is there. A
  re-enable that fails puts the unit back as it was. systemd reads the
  program's path with ``%`` doubled and nothing else changed - it keeps
  ``$$`` there and refuses a quote mark (``"``, ``'``) and ``\\`` in it,
  however they are escaped -, so a path with one, or any character that is
  not printable (a control character, U+2028, a lone surrogate from a name
  that is not UTF-8), is refused (``BadPath``) rather than mangled. Not offered without systemd: no XDG autostart file instead - it
  would start only with a desktop session, and nothing would restart it.
* macOS (``LAUNCHD``): a LaunchAgent,
  ``~/Library/LaunchAgents/io.github.slimture.dopeIPTV.server.plist``
  written with plistlib (``plist_bytes``): RunAtLoad, restarted only after
  a crash (KeepAlive's Crashed), loaded at the next login - not now. Never
  for a copy macOS runs from where it moved it aside (App Translocation).
* Windows (``RUN_KEY``): the user's Run key
  (HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run), the value
  ``dopeIPTV server``, quoted as Windows reads a command line
  (``run_value``) - the program always in quotes; a path with ``"`` or
  ``%`` refused - and a program whose value it would not know again as
  its own (python3.exe, a renamed program, a .cmd: ``NO_PROGRAM``) not
  offered, for it could never be changed or removed. At sign-in; nothing
  restarts it.
* The Flatpak (``PORTAL``): none of these - the desktop's Background
  portal (services/background_portal.py), at login.

**Only our own entry** (``read_unit``, ``read_plist``, ``read_run_value``
- each read as from outside: bounded, never an exception): a unit with our
mark line in [Unit], a plist with our mark key, a Run value that starts
dopeIPTV with ``--server`` alone. An entry of our name that is not ours -
another's, one that cannot be read, a link - is refused and said
(``NOT_OURS``), never replaced nor removed; on Windows the value is read
first and changed or deleted only when it is ours. A unit is read line by
line as systemd reads it: one with a carriage return, a NUL, another
separator or a line joined to the next is not ours. One of ours starts
this copy - is on - only when it is word for word what ``unit_text``
writes and nothing beside it adds to it (``BESIDE``: its drop-in folders,
``dopeiptv-.service.d`` and ``service.d`` too, its ``.wants`` and
``.requires``): else systemd would run more than one program with it - a
second ExecStart, an ExecStartPre=, an Environment= - and it is said so
(``Entry.more``), still ours to remove. Drop-ins in the administrator's
folders or a runtime one are not looked at.

**What it trusts** (``untrusted``): every file the entry names neither
group- nor other-writable, nor in a folder another account may change, as
the path is written and as it resolves (core/selfupdate.shared_folder on
every folder up to the root, the check core/desktop_entry._private_folder
makes; root, who may change anything, not counted among a group's others);
a checkout's whole package beside its dopeiptv.py walked - every folder and
file in it judged, any link inside it refused, at most ``WALK_MAX`` entries
counted (``_tree_shared``). Not judged: the
Python a checkout or a console script runs under beyond its own file, and
the site-packages it imports from - a virtual environment's too. The
folder the entry goes in likewise - a link to it (stow, chezmoi) judged
where it leads. Windows' access lists are not looked at.

**Off** (``disable``) removes the entry; a server it started keeps running
until it stops or the computer restarts (``systemctl --user disable``, never
``--now``).

**An update** (``keep_up``, core/selfupdate.install): an AppImage put in
place under a new name moves our unit onto the new file - only a unit that
starts exactly the file it replaced.

**Reset all** turns it off (ui/nerd_autostart.reset_off).
"""
from __future__ import annotations

import ntpath
import os
import plistlib
import shutil
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol

from .log import log

#: The ways: a systemd user unit, a LaunchAgent, the Run key, the portal.
SYSTEMD, LAUNCHD, RUN_KEY, PORTAL = "systemd", "launchd", "run-key", "portal"
#: Why it is not offered, or why a change did not happen.
NO_SYSTEMD = "no-systemd"           # Linux without systemd
NO_WAY = "no-way"                   # another system
NO_SNAP = "no-snap"                 # the Snap: its sandbox has no way (core/snap.py)
NO_PROGRAM = "no-program"           # nothing of this copy's own to start
TRANSLOCATED = "translocated"       # macOS runs it from where it moved it aside
NOT_TRUSTED = "not-trusted"         # another account could change what starts
BAD_PATH = "bad-path"               # a path the system's entry cannot hold
NOT_OURS = "not-ours"               # an entry of our name, not ours
FAILED = "failed"                   # systemctl, a write, the registry said no
#: When it starts.
AT_LOGIN, AT_BOOT = "login", "boot"

#: What the Flatpak's portal last said (services/background_portal.py) -
#: "true", "false", or "unknown" when a yes was asked for and its answer not
#: heard (ui/nerd_autostart.UNKNOWN): this computer's alone - never synced
#: (core/sync.py) or in a backup (core/backup.py).
KEY = "nerd_server_autostart"
#: What the portal starts: the Flatpak's own command (its manifest's).
PORTAL_COMMAND = ("dopeiptv", "--server")

UNIT = "dopeiptv-server.service"
#: Written by us, for us: only a unit with this line in [Unit] is ever
#: changed (systemd passes over keys that begin with X-).
UNIT_MARK = "X-dopeIPTV-Generated=true"
#: What, beside our unit in its folder, systemd would read with it and run
#: more by: its drop-ins - also those for every unit whose name begins
#: "dopeiptv-" and for every service - and the units it would pull in.
BESIDE = (f"{UNIT}.d", "dopeiptv-.service.d", "service.d",
          f"{UNIT}.wants", f"{UNIT}.requires", f"{UNIT}.upholds")
LABEL = "io.github.slimture.dopeIPTV.server"
#: The LaunchAgent's mark (launchd passes over keys it does not know).
PLIST_MARK = "X-dopeIPTV-Generated"
RUN_PATH = "Software\\Microsoft\\Windows\\CurrentVersion\\Run"
RUN_NAME = "dopeIPTV server"
#: The most of an entry read back.
ENTRY_MAX = 64 * 1024
RUN_MAX = 4096
#: How long systemctl may take.
RUN_S = 30.0
#: How long a reload may take while an update puts the new file in place.
RELOAD_S = 5.0
#: What a checkout's package may hold - every folder, file and link in it
#: counted - before it is judged too large to walk.
WALK_MAX = 20_000
#: systemd's own: the server's refusals end with this, and are not restarted.
REFUSED_EXIT = 2
RESTART_S = 30


@dataclass(frozen=True)
class Look:
    """How it stands here: the way (``way``, "" none), whether our entry
    starts the server (``on``: there, its program a file and, on Linux,
    the unit enabled), why it cannot be changed (``why``, "" when it can)
    and the path that is about (``path``), when it starts (``when``).
    ``other``: the program our entry starts, when it is not this copy -
    another copy, or one gone; ``idle``: our entry is there and starts
    nothing (turned off in the system, or its program gone); ``more``: what
    would have systemd run more than one program with it (Entry.more) -
    then it is not on either, and ``idle`` says the unit is not enabled:
    without it, it still starts with the computer, with what is beside
    it."""
    way: str
    on: bool = False
    why: str = ""
    path: str = ""
    when: str = AT_LOGIN
    other: str = ""
    idle: bool = False
    more: str = ""


@dataclass(frozen=True)
class Done:
    """A change's outcome: ``ok``, else ``why`` and the system's words
    (``detail``, English, for the person to pass on)."""
    ok: bool
    why: str = ""
    path: str = ""
    detail: str = ""


@dataclass(frozen=True)
class Entry:
    """An entry of our name as found: ``state`` ABSENT, OURS or NOT_OURS,
    the command ours starts (``argv``), where it is (``path``). ``more``: a
    unit of ours that would have systemd run more than that one program -
    the unit itself, holding anything dopeIPTV does not write, or a folder
    beside it that adds to it (BESIDE); its ``argv`` is then [], for it
    does not start this copy alone."""
    state: str
    argv: list[str] = field(default_factory=list)
    path: str = ""
    more: str = ""


ABSENT, OURS = "absent", "ours"


class BadPath(ValueError):
    """A path the system's entry cannot hold as it is."""

    def __init__(self, path: str) -> None:
        super().__init__(path)
        self.path = path


class Registry(Protocol):
    """The Run key, or a stand-in for it: a value's data (None when it is not
    there; anything but a str is no command line), set, deleted."""

    def get(self, name: str) -> object | None: ...

    def set(self, name: str, value: str) -> None: ...

    def delete(self, name: str) -> None: ...


Runner = Callable[..., Any]


# -- where -----------------------------------------------------------------------------------

def in_flatpak(env: Mapping[str, str] | None = None) -> bool:
    env = os.environ if env is None else env
    return bool(env.get("FLATPAK_ID"))


def has_systemd() -> bool:
    """systemd runs this computer (sd_booted's look) and systemctl is here."""
    return os.path.isdir("/run/systemd/system") and shutil.which("systemctl") is not None


def way(platform: str | None = None, env: Mapping[str, str] | None = None,
        systemd: bool | None = None) -> str:
    """The way here: SYSTEMD, LAUNCHD, RUN_KEY or PORTAL, "" for none - in
    the Snap none: a systemd unit it wrote would be in its own folder, and
    the sandbox may not ask systemd to start it."""
    platform = platform or sys.platform
    if in_flatpak(env):
        return PORTAL
    from . import snap
    if snap.in_snap(env):
        return ""
    if platform == "darwin":
        # A copy kept apart (core/app_folders.home): the system starts the
        # server without it, on the other copy's settings and in its place.
        return "" if (os.environ if env is None else env).get("DOPEIPTV_HOME") else LAUNCHD
    if platform == "win32":
        return RUN_KEY
    if platform.startswith("linux"):
        return SYSTEMD if (has_systemd() if systemd is None else systemd) else ""
    return ""


def _none_why(platform: str, env: Mapping[str, str] | None) -> str:
    """Why there is no way here (``way`` said none)."""
    from . import snap
    if snap.in_snap(env):
        return NO_SNAP
    return NO_SYSTEMD if platform.startswith("linux") else NO_WAY


def unit_dir(env: Mapping[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    base = env.get("XDG_CONFIG_HOME") or ""
    root = Path(base) if base.startswith("/") else Path.home() / ".config"
    return root / "systemd" / "user"


def unit_path(env: Mapping[str, str] | None = None) -> Path:
    return unit_dir(env) / UNIT


def agent_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def lingers(user: str | None = None) -> bool:
    """Whether the user's systemd starts with the computer, before anyone
    logs in (``loginctl enable-linger``)."""
    try:
        if user is None:
            import pwd
            user = pwd.getpwuid(os.getuid()).pw_name
    except (ImportError, KeyError, OSError):
        return False
    if not user or "/" in user:
        return False
    return os.path.exists(f"/var/lib/systemd/linger/{user}")


# -- what starts -----------------------------------------------------------------------------

def command(env: Mapping[str, str] | None = None, frozen: bool | None = None,
            executable: str | None = None, root: str | None = None,
            platform: str | None = None,
            which: Callable[[str], str | None] = shutil.which) -> list[str] | None:
    """What starts with the computer: this copy as a plain server - None
    when there is nothing of its own to start (a copy run as ``python -m``
    from an installed package without its ``dopeiptv`` command)."""
    from .standby import server_argv
    platform = platform or sys.platform
    frozen = getattr(sys, "frozen", False) if frozen is None else frozen
    executable = executable or sys.executable
    argv = server_argv(env, frozen=frozen, executable=executable, root=root, standby=False)
    if len(argv) == 3:                  # a checkout: its Python and dopeiptv.py
        if not os.path.isfile(argv[1]):
            found = which("dopeiptv")
            return [found, "--server"] if found and _absolute(found, platform) else None
        if platform == "win32":
            exe = ntpath.basename(argv[0]).lower()
            quiet = ntpath.join(ntpath.dirname(argv[0]), "pythonw.exe")
            if exe == "python.exe" and os.path.isfile(quiet):
                argv[0] = quiet         # no console window at every sign-in
    if not argv[0] or not _absolute(argv[0], platform):
        return None
    return argv


def _absolute(path: str, platform: str) -> bool:
    return ntpath.isabs(path) if platform == "win32" else path.startswith("/")


def translocated(argv: list[str]) -> bool:
    """macOS runs this copy from where it moved it aside: gone at the next
    start."""
    return any("/AppTranslocation/" in a for a in argv)


# -- what it trusts --------------------------------------------------------------------------

def _uid() -> int:
    return os.geteuid() if hasattr(os, "geteuid") else -1


def _group_others(gid: int) -> bool:
    """Whether an account other than this one and root is in group *gid* -
    a member, or one whose own group it is. Not known: yes (fails closed).
    Root may change anything anyway: it is no other account here."""
    try:
        import grp
        import pwd
        me = pwd.getpwuid(_uid()).pw_name
        roots = {p.pw_name for p in pwd.getpwall() if p.pw_uid == 0}
        if set(grp.getgrgid(gid).gr_mem) - {me} - roots:
            return True
        return any(p.pw_gid == gid and p.pw_name != me and p.pw_uid != 0
                   for p in pwd.getpwall())
    except (ImportError, KeyError, OSError):
        return True


def _shared_folder(folder: Path) -> bool:
    """core/selfupdate.shared_folder, with root not counted among a group's
    others: /Applications is root's and admin's, and an account alone in
    admin with root is no folder another may change."""
    from .selfupdate import shared_folder
    if not shared_folder(folder):
        return False
    try:
        st = os.stat(folder)
    except OSError:
        return True
    if st.st_uid not in (_uid(), 0) or st.st_mode & 0o002 or not st.st_mode & 0o020:
        return True
    return _group_others(st.st_gid)


def _shared_file(path: Path) -> bool:
    """A file another account could change: not this user's or root's, or
    writable by others - or by its group, unless no other account is in it."""
    try:
        st = os.stat(path)
    except OSError:
        return True
    if not stat.S_ISREG(st.st_mode) or st.st_uid not in (_uid(), 0):
        return True
    if st.st_mode & 0o002:
        return True
    return bool(st.st_mode & 0o020) and _group_others(st.st_gid)


def _chain_shared(path: Path) -> Path | None:
    """The first folder above *path* another account may change, or None."""
    for folder in path.parents:
        if _shared_folder(folder):
            return folder
    return None


def untrusted(argv: list[str], platform: str | None = None) -> str:
    """The first file the entry would name, or folder above one, that
    another account on this computer could change - "" when there is none.
    Every file named (the program; a checkout's dopeiptv.py), as written and
    as it resolves, and a checkout's whole package beside it - every folder
    and file in it, no link (``_tree_shared``). Not judged: the Python a checkout or
    a console script runs under, beyond its own file, and the
    site-packages it imports from (a virtual environment's too). Not looked
    at on Windows (access lists)."""
    platform = platform or sys.platform
    if platform == "win32" or os.name != "posix":
        return ""
    named = [argv[0]] if argv else []
    if len(argv) >= 3 and Path(argv[1]).name == "dopeiptv.py":
        named.append(argv[1])
    for part in named:
        written = Path(os.path.abspath(part))
        try:
            real = written.resolve(strict=True)
        except (OSError, RuntimeError, ValueError):
            return part
        if _shared_file(real):
            return str(real)
        for p in (written, real):
            above = _chain_shared(p)
            if above is not None:
                return str(above)
        if real.name == "dopeiptv.py":
            pkg = real.parent / "dopeiptv"
            bad = _tree_shared(pkg) if pkg.is_dir() else ""
            if bad:
                return bad
    return ""


def _tree_shared(top: Path) -> str:
    """The first folder or file in a checkout's package (*top*) another
    account could change - its own, or writable by others, or by a group
    another account is in -, any link inside it (to a file or a folder), a
    folder or file that cannot be read, or *top* itself when it holds more
    than WALK_MAX entries, every one counted; "" when there is none. An
    entry gone between its folder's listing and its own look - Python's
    ``x.cpython-313.pyc.<n>`` while a module imports - is gone, not
    refused: only the folder's owner could have put it there."""
    me = _uid()
    groups: dict[int, bool] = {}

    def shared(st: os.stat_result) -> bool:
        if st.st_uid not in (me, 0) or st.st_mode & 0o002:
            return True
        if not st.st_mode & 0o020:
            return False
        if st.st_gid not in groups:
            groups[st.st_gid] = _group_others(st.st_gid)
        return groups[st.st_gid]

    unread: list[str] = []

    def unreadable(e: OSError) -> None:
        # A folder gone since it was listed is gone; *top* itself never.
        if not (isinstance(e, FileNotFoundError) and str(e.filename) != str(top)):
            unread.append(str(e.filename))

    seen = 0
    for folder, dirs, files in os.walk(top, followlinks=False, onerror=unreadable):
        if unread:
            return unread[0]
        try:
            if shared(os.lstat(folder)):
                return folder
        except FileNotFoundError:
            if folder == str(top):
                return folder
            continue
        except OSError:
            return folder
        for name in dirs + files:
            seen += 1
            if seen > WALK_MAX:
                return str(top)
            path = os.path.join(folder, name)
            try:
                st = os.lstat(path)
            except FileNotFoundError:
                continue        # gone since its folder was listed
            except OSError:
                return path
            # A folder is judged as it is walked.
            if stat.S_ISLNK(st.st_mode) or (not stat.S_ISDIR(st.st_mode) and shared(st)):
                return path
    return unread[0] if unread else ""


def trusted(argv: list[str], platform: str | None = None) -> bool:
    return not untrusted(argv, platform)


# -- the entries -----------------------------------------------------------------------------

def _clean(path: str) -> bool:
    """Printable text alone: no control character, no line or paragraph
    separator (U+2028, U+0085), no other invisible one, and no lone
    surrogate - a path that was not UTF-8 (``surrogateescape``)."""
    return path.isprintable()


def systemd_program(path: str) -> str:
    """The program's path as ExecStart takes it: ``%`` doubled, quoted when
    it has a space or a semicolon - BadPath for ``"``, ``'``, ``\\`` (systemd
    refuses an executable's name with any of them, escaped or not), a
    character that is not printable (``_clean``), or a path that is not
    absolute."""
    if not path.startswith("/") or any(c in path for c in "\"'\\") or not _clean(path):
        raise BadPath(path)
    out = path.replace("%", "%%")
    return f'"{out}"' if any(c in out for c in " ;") else out


def systemd_arg(arg: str) -> str:
    """An argument as ExecStart takes it: ``%`` and ``$`` doubled, quoted
    with C escapes when it needs to be."""
    if not _clean(arg) or not arg:
        raise BadPath(arg)
    out = arg.replace("%", "%%").replace("$", "$$")
    if not any(c in out for c in " \t;'\"\\") and out != ";":
        return out
    return '"' + out.replace("\\", "\\\\").replace('"', '\\"') + '"'


def unit_text(argv: list[str]) -> str:
    """Our unit for *argv* (BadPath for a path systemd cannot hold)."""
    line = " ".join([systemd_program(argv[0]), *(systemd_arg(a) for a in argv[1:])])
    return ("# Written by dopeIPTV: Settings > Nerd > Remote and automation, Start with the\n"
            "# computer. Turning that switch off removes this file.\n"
            "[Unit]\n"
            "Description=dopeIPTV server\n"
            f"{UNIT_MARK}\n"
            "\n"
            "[Service]\n"
            f"ExecStart={line}\n"
            "Restart=on-failure\n"
            f"RestartSec={RESTART_S}\n"
            f"RestartPreventExitStatus={REFUSED_EXIT}\n"
            "\n"
            "[Install]\n"
            "WantedBy=default.target\n")


def _unquote_systemd(line: str) -> list[str] | None:
    """ExecStart's words as unit_text writes them (and plain words): quotes
    taken off, ``\\\\`` and ``\\"`` inside them, ``%%`` and ``$$``. None for
    anything else."""
    words: list[str] = []
    i, n = 0, len(line)
    while i < n:
        if line[i] in " \t":
            i += 1
            continue
        if line[i] == '"':
            j, out = i + 1, []
            while j < n and line[j] != '"':
                if line[j] == "\\":
                    if j + 1 >= n or line[j + 1] not in '\\"':
                        return None
                    j += 1
                out.append(line[j])
                j += 1
            if j >= n or (j + 1 < n and line[j + 1] not in " \t"):
                return None
            word = "".join(out)
            i = j + 1
        else:
            j = i
            while j < n and line[j] not in " \t":
                if line[j] in '"\\':
                    return None
                j += 1
            word = line[i:j]
            i = j
        words.append(word.replace("%%", "%") if not words else
                     word.replace("%%", "%").replace("$$", "$"))
    return words or None


def read_unit(data: bytes) -> Entry:
    """A unit of our name read back: OURS with what it starts (its argv,
    [] when its ExecStart cannot be read), else NOT_OURS. Never raises.

    Ours - marked - may be taken away; it starts this copy alone only when
    it is word for word what unit_text writes for that command. Anything
    else - a second ExecStart, an ExecStartPre= or ExecStartPost=, an
    Environment=, any line dopeIPTV does not write - would have systemd run
    more: OURS with no argv and ``more`` the unit's name. (A change to
    unit_text makes the units older releases wrote read so, until the
    switch writes them again.)"""
    if not isinstance(data, (bytes, bytearray)) or len(data) > ENTRY_MAX:
        return Entry(NOT_OURS)
    try:
        text = bytes(data).decode("utf-8")
    except UnicodeDecodeError:
        return Entry(NOT_OURS)
    # Lines as systemd reads them: ours holds printable text and "\n"
    # alone, so a carriage return, a NUL or another separator - which
    # Python's splitlines and systemd would read differently - is not ours,
    # nor is a line systemd joins to the next (a backslash at its end).
    if not text.replace("\n", "").isprintable():
        return Entry(NOT_OURS)
    group, ours, start = "", False, None
    for raw in text.split("\n"):
        line = raw.strip()
        if line.endswith("\\"):
            return Entry(NOT_OURS)
        if line.startswith("[") and line.endswith("]"):
            group = line
            continue
        if group == "[Unit]" and line == UNIT_MARK:
            ours = True
        elif group == "[Service]" and line.startswith("ExecStart=") and start is None:
            start = line[len("ExecStart="):]
    if not ours:
        return Entry(NOT_OURS)
    argv = _unquote_systemd(start) if start is not None else None
    if not argv:
        return Entry(OURS, [])
    try:
        exact = unit_text(argv) == text
    except BadPath:
        exact = False
    return Entry(OURS, argv) if exact else Entry(OURS, [], more=UNIT)


def plist_bytes(argv: list[str]) -> bytes:
    """Our LaunchAgent for *argv* (BadPath for a control character)."""
    if not argv or not all(_clean(a) and a for a in argv) or not argv[0].startswith("/"):
        raise BadPath(next((a for a in argv if not _clean(a)), argv[0] if argv else ""))
    return plistlib.dumps({
        "Label": LABEL,
        "ProgramArguments": list(argv),
        "RunAtLoad": True,
        "KeepAlive": {"Crashed": True},
        "ThrottleInterval": RESTART_S,
        PLIST_MARK: True,
    }, fmt=plistlib.FMT_XML)


def read_plist(data: bytes) -> Entry:
    """A LaunchAgent of our name read back - XML alone, no DTD of its own
    (core/safe_xml.py) - as read_unit. Never raises."""
    if not isinstance(data, (bytes, bytearray)) or len(data) > ENTRY_MAX:
        return Entry(NOT_OURS)
    try:
        from .safe_xml import refuse_dtd
        refuse_dtd(bytes(data), "LaunchAgent")
        doc = plistlib.loads(bytes(data), fmt=plistlib.FMT_XML)
    except Exception:       # noqa: BLE001 - anything else is no plist of ours
        return Entry(NOT_OURS)
    if not isinstance(doc, dict) or doc.get(PLIST_MARK) is not True or doc.get("Label") != LABEL:
        return Entry(NOT_OURS)
    args = doc.get("ProgramArguments")
    if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        return Entry(OURS, [])
    return Entry(OURS, list(args)[:16])


def run_value(argv: list[str]) -> str:
    """The Run key's value for *argv*: the program in quotes, the rest as
    Windows' command line reads it (BadPath for ``"``, ``%``, a control
    character, or a program that is not a whole path)."""
    prog = argv[0] if argv else ""
    if not ntpath.isabs(prog) or '"' in prog or "%" in prog or not _clean(prog):
        raise BadPath(prog)
    for a in argv[1:]:
        if '"' in a or "%" in a or not _clean(a) or not a:
            raise BadPath(a)
    rest = subprocess.list2cmdline(argv[1:])
    return f'"{prog}"' + (f" {rest}" if rest else "")


def split_command_line(text: str) -> list[str] | None:
    """A Windows command line as a program started from it reads it: the
    program as CreateProcess takes it (a quoted path to the next quote,
    else to the first space), the rest by the C runtime's rules (2n
    backslashes and a quote: n and a quote that opens or closes; 2n+1: n
    and a quote). None for nothing, or more than RUN_MAX."""
    if not isinstance(text, str) or not text.strip() or len(text) > RUN_MAX:
        return None
    s = text.lstrip(" \t")
    if s.startswith('"'):
        end = s.find('"', 1)
        if end < 0:
            return None
        prog, i = s[1:end], end + 1
    else:
        i = 0
        while i < len(s) and s[i] not in " \t":
            i += 1
        prog = s[:i]
    if i < len(s) and s[i] not in " \t":
        return None
    out, n = [prog], len(s)
    while i < n:
        while i < n and s[i] in " \t":
            i += 1
        if i >= n:
            break
        word: list[str] = []
        quoted = False
        while i < n and (quoted or s[i] not in " \t"):
            if s[i] == "\\":
                j = i
                while j < n and s[j] == "\\":
                    j += 1
                count = j - i
                if j < n and s[j] == '"':
                    word.append("\\" * (count // 2))
                    if count % 2:
                        word.append('"')
                        i = j + 1
                    else:
                        i = j
                    continue
                word.append("\\" * count)
                i = j
                continue
            if s[i] == '"':
                if quoted and i + 1 < n and s[i + 1] == '"':
                    word.append('"')
                    i += 2
                    continue
                quoted = not quoted
                i += 1
                continue
            word.append(s[i])
            i += 1
        out.append("".join(word))
    return out


def read_run_value(value: object) -> Entry:
    """The Run key's value of our name read back: OURS when it starts
    dopeIPTV - its dopeiptv.exe, or a Python with dopeiptv.py - with
    ``--server`` alone, else NOT_OURS. Never raises."""
    if not isinstance(value, str):
        return Entry(NOT_OURS)
    argv = split_command_line(value)
    if not argv or argv[-1] != "--server" or len(argv) not in (2, 3):
        return Entry(NOT_OURS)
    prog = ntpath.basename(argv[0]).lower()
    if len(argv) == 2 and prog == "dopeiptv.exe":
        return Entry(OURS, argv)
    if len(argv) == 3 and prog in ("python.exe", "pythonw.exe") \
            and ntpath.basename(argv[1]).lower() == "dopeiptv.py":
        return Entry(OURS, argv)
    return Entry(NOT_OURS)


def render(w: str, argv: list[str]) -> str | bytes:
    """The entry *w* holds for *argv* (BadPath when it cannot)."""
    if w == SYSTEMD:
        return unit_text(argv)
    if w == LAUNCHD:
        return plist_bytes(argv)
    if w == RUN_KEY:
        return run_value(argv)
    raise BadPath("")


# -- reading and writing ---------------------------------------------------------------------

def _read_bytes(path: Path) -> tuple[str, bytes]:
    """A file of our name read without following a link: (ABSENT, b""),
    (NOT_OURS, b"") for a link, anything but a plain file, one that cannot
    be read or is too large - else (OURS, its bytes), for the reader to
    judge."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return ABSENT, b""
    except OSError:
        return NOT_OURS, b""
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > ENTRY_MAX:
            return NOT_OURS, b""
        chunks, got = [], 0
        while got <= ENTRY_MAX:
            chunk = os.read(fd, 1 << 16)
            if not chunk:
                break
            chunks.append(chunk)
            got += len(chunk)
    except OSError:
        return NOT_OURS, b""
    finally:
        os.close(fd)
    return OURS, b"".join(chunks)


def _read_file(path: Path, reader: Callable[[bytes], Entry]) -> Entry:
    """Our file read without following a link: ABSENT, OURS or NOT_OURS -
    a link, anything but a plain file, one that cannot be read or is too
    large is not ours."""
    state, data = _read_bytes(path)
    if state != OURS:
        return Entry(state, path=str(path))
    found = reader(data)
    return Entry(found.state, found.argv, str(path), found.more)


def _folder_ok(folder: Path) -> Path | None:
    """The entry's folder made (as systemd and launchd make theirs) and no
    folder another account may change on the way to it: the one that is,
    or None when all is well. A folder that is a link - a dotfiles
    manager's (stow, chezmoi) - is judged where it leads, and the folders on
    the way to the link as well."""
    folder.mkdir(mode=0o755, parents=True, exist_ok=True)
    try:
        real = folder.resolve(strict=True)
        st = os.stat(real)
    except (OSError, RuntimeError):
        return folder
    if not stat.S_ISDIR(st.st_mode) or (os.name == "posix" and st.st_uid not in (_uid(), 0)):
        return real
    if _shared_folder(real):
        return real
    for p in (folder, real):
        above = _chain_shared(p)
        if above is not None:
            return above
    return None


def _write_file(path: Path, data: bytes) -> None:
    """*data* put at *path* in one step through a file made for it alone
    (mkstemp, never a link followed); OSError when it cannot."""
    tmp: str | None = None
    try:
        fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
        with os.fdopen(fd, "wb") as fh:
            if hasattr(os, "fchmod"):
                os.fchmod(fh.fileno(), 0o644)
            fh.write(data)
        os.replace(tmp, path)
        tmp = None
    finally:
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _run(argv: list[str], runner: Runner = subprocess.run,
         timeout: float = RUN_S) -> tuple[int, str]:
    """(exit code, its words - at most 600 characters, one line) - (-1, why)
    when it could not run."""
    from .player_exec import NO_WINDOW
    from .xdg import system_env
    try:
        res = runner(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                     stderr=subprocess.PIPE, timeout=timeout, check=False,
                     env=system_env(), creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as e:
        return -1, f"{type(e).__name__}: {e}"
    out = (res.stderr or b"")[:4096] + b" " + (res.stdout or b"")[:4096]
    words = " ".join(out.decode("utf-8", "replace").split())
    return int(res.returncode), "".join(c for c in words if c.isprintable())[:600]


def _systemctl(*args: str, runner: Runner = subprocess.run,
               timeout: float = RUN_S) -> tuple[int, str]:
    ctl = shutil.which("systemctl")
    if ctl is None:
        return -1, "systemctl is not there"
    return _run([ctl, "--user", *args], runner, timeout)


def _enabled(runner: Runner = subprocess.run) -> bool:
    """Whether our unit is enabled (``systemctl --user is-enabled``) - not
    known: no."""
    rc, words = _systemctl("is-enabled", UNIT, runner=runner)
    return rc == 0 and words.split()[-1:] == ["enabled"]


def _is_file(path: str) -> bool:
    try:
        return os.path.isfile(path)
    except (OSError, ValueError):
        return False


def _winreg() -> Any:
    import importlib
    return importlib.import_module("winreg")


class WinRun:
    """The user's Run key through winreg (Windows alone)."""

    def _key(self, write: bool) -> Any:
        reg = _winreg()
        access = reg.KEY_READ | (reg.KEY_SET_VALUE if write else 0)
        return reg.CreateKeyEx(reg.HKEY_CURRENT_USER, RUN_PATH, 0, access)

    def get(self, name: str) -> object | None:
        reg = _winreg()
        with self._key(False) as key:
            try:
                value, kind = reg.QueryValueEx(key, name)
            except FileNotFoundError:
                return None
        return value if kind == reg.REG_SZ else object()

    def set(self, name: str, value: str) -> None:
        reg = _winreg()
        with self._key(True) as key:
            reg.SetValueEx(key, name, 0, reg.REG_SZ, value)

    def delete(self, name: str) -> None:
        reg = _winreg()
        with self._key(True) as key:
            try:
                reg.DeleteValue(key, name)
            except FileNotFoundError:
                pass


def _systemd_entry(path: Path) -> Entry:
    found = _read_file(path, read_unit)
    if found.state != OURS:
        return found
    more = found.more or next((n for n in BESIDE if os.path.lexists(path.parent / n)), "")
    if not more:
        return found
    return Entry(OURS, [], found.path, str(path.parent / more))


def entry(w: str, env: Mapping[str, str] | None = None,
          registry: Registry | None = None) -> Entry:
    """Our entry as it is here, the way *w*."""
    if w == SYSTEMD:
        return _systemd_entry(unit_path(env))
    if w == LAUNCHD:
        return _read_file(agent_path(), read_plist)
    if w == RUN_KEY:
        reg = registry or WinRun()
        try:
            value = reg.get(RUN_NAME)
        except OSError:
            return Entry(NOT_OURS, path=RUN_NAME)
        if value is None:
            return Entry(ABSENT, path=RUN_NAME)
        found = read_run_value(value)
        return Entry(found.state, found.argv, RUN_NAME)
    return Entry(ABSENT)


# -- the look and the changes ------------------------------------------------------------------

def _offer(w: str, argv: list[str] | None, platform: str) -> tuple[str, str]:
    """Why *argv* cannot start with the computer the way *w* - ("", "")
    when it can - and the path that is about."""
    if argv is None:
        return NO_PROGRAM, ""
    if w == LAUNCHD and translocated(argv):
        return TRANSLOCATED, argv[0]
    try:
        written = render(w, argv)
    except BadPath as e:
        return BAD_PATH, e.path
    if w == RUN_KEY and read_run_value(written).state != OURS:
        # A value it would not know again as its own - python3.exe, a
        # renamed program, a .cmd - could never be changed or turned off.
        return NO_PROGRAM, argv[0]
    bad = untrusted(argv, platform)
    if bad:
        return NOT_TRUSTED, bad
    return "", ""


def look(platform: str | None = None, env: Mapping[str, str] | None = None,
         systemd: bool | None = None, registry: Registry | None = None,
         argv: list[str] | None = None, runner: Runner = subprocess.run) -> Look:
    """(off the window's thread: it reads the disk and the accounts, and
    asks systemctl) How it stands here. On only while our entry starts the
    server: its program a file and, on Linux, the unit enabled. The
    portal's is not known here - what it last said is in the settings
    (KEY)."""
    platform = platform or sys.platform
    w = way(platform, env, systemd)
    if w == PORTAL:
        return Look(PORTAL)
    if not w:
        return Look("", why=_none_why(platform, env))
    found = entry(w, env, registry)
    when = AT_BOOT if w == SYSTEMD and lingers() else AT_LOGIN
    if found.state == NOT_OURS:
        return Look(w, False, NOT_OURS, found.path, when)
    mine = argv if argv is not None else command(env, platform=platform)
    why, path = _offer(w, mine, platform)
    if found.state != OURS:
        return Look(w, False, why, path, when)
    if found.more:
        # Never on - systemd would run more than this copy with it - but
        # whether it still starts with the computer is said (idle: not).
        return Look(w, False, why, path, when, idle=not (w == SYSTEMD and _enabled(runner)),
                    more=found.more)
    starts = bool(found.argv) and _is_file(found.argv[0]) and (w != SYSTEMD or _enabled(runner))
    other = "" if starts and found.argv == mine else (found.argv[0] if found.argv else found.path)
    return Look(w, starts, why, path, when, other=other, idle=not starts)


def enable(platform: str | None = None, env: Mapping[str, str] | None = None,
           systemd: bool | None = None, registry: Registry | None = None,
           argv: list[str] | None = None, runner: Runner = subprocess.run) -> Done:
    """(off the window's thread) Our entry written for this copy - and on
    Linux enabled, not started. Never over an entry not ours."""
    platform = platform or sys.platform
    w = way(platform, env, systemd)
    if w not in (SYSTEMD, LAUNCHD, RUN_KEY):
        return Done(False, _none_why(platform, env))
    argv = argv if argv is not None else command(env, platform=platform)
    why, path = _offer(w, argv, platform)
    if why:
        return Done(False, why, path)
    assert argv is not None
    found = entry(w, env, registry)
    if found.state == NOT_OURS:
        log.warning("autostart: %s is not dopeIPTV's - left as it is", found.path)
        return Done(False, NOT_OURS, found.path)
    if w == RUN_KEY:
        try:
            (registry or WinRun()).set(RUN_NAME, run_value(argv))
        except OSError as e:
            return Done(False, FAILED, RUN_NAME, str(e)[:600])
        log.info("autostart: the Run key starts %s", argv[0])
        return Done(True)
    path_ = unit_path(env) if w == SYSTEMD else agent_path()
    try:
        shared = _folder_ok(path_.parent)
        if shared is not None:
            return Done(False, NOT_TRUSTED, str(shared))
        state, previous = _read_bytes(path_)        # ours as it was, to put back
        reader = read_unit if w == SYSTEMD else read_plist
        if state == NOT_OURS or (state == OURS and reader(previous).state != OURS):
            return Done(False, NOT_OURS, str(path_))   # put there meanwhile
        data = render(w, argv)
        _write_file(path_, data.encode("utf-8") if isinstance(data, str) else data)
    except OSError as e:
        return Done(False, FAILED, str(path_), str(e)[:600])
    if w == SYSTEMD:
        rc, words = _systemctl("daemon-reload", runner=runner)
        if rc == 0:
            rc, words = _systemctl("enable", UNIT, runner=runner)
        if rc != 0:
            # Not left half there: a unit that was not there goes again, one
            # that was is put back as it was - so the switch says what is so.
            try:
                if state == ABSENT:
                    path_.unlink()
                else:
                    _write_file(path_, previous)
            except OSError:
                pass
            _systemctl("daemon-reload", runner=runner)
            log.warning("autostart: systemctl --user enable failed (%s): %s", rc, words)
            return Done(False, FAILED, str(path_), words or f"exit {rc}")
    log.info("autostart: %s starts %s with the computer", path_, argv[0])
    return Done(True)


def disable(platform: str | None = None, env: Mapping[str, str] | None = None,
            systemd: bool | None = None, registry: Registry | None = None,
            runner: Runner = subprocess.run) -> Done:
    """(off the window's thread) Our entry taken away - a server it started
    left running. Never an entry not ours."""
    platform = platform or sys.platform
    w = way(platform, env, systemd)
    if w not in (SYSTEMD, LAUNCHD, RUN_KEY):
        return Done(True)
    found = entry(w, env, registry)
    if found.state == ABSENT:
        return Done(True)
    if found.state == NOT_OURS:
        log.warning("autostart: %s is not dopeIPTV's - left as it is", found.path)
        return Done(False, NOT_OURS, found.path)
    if w == RUN_KEY:
        reg = registry or WinRun()
        try:
            if read_run_value(reg.get(RUN_NAME)).state != OURS:    # changed meanwhile
                return Done(False, NOT_OURS, RUN_NAME)
            reg.delete(RUN_NAME)
        except OSError as e:
            return Done(False, FAILED, RUN_NAME, str(e)[:600])
        log.info("autostart: the Run key no longer starts the server")
        return Done(True)
    path_ = Path(found.path)
    if w == SYSTEMD:
        rc, words = _systemctl("disable", UNIT, runner=runner)
        if rc != 0:
            log.warning("autostart: systemctl --user disable failed (%s): %s", rc, words)
            return Done(False, FAILED, str(path_), words or f"exit {rc}")
    try:
        path_.unlink()
    except FileNotFoundError:
        pass
    except OSError as e:
        return Done(False, FAILED, str(path_), str(e)[:600])
    if w == SYSTEMD:
        _systemctl("daemon-reload", runner=runner)
    log.info("autostart: %s removed - a server it started runs on", path_)
    return Done(True)


def keep_up(new: Path, old: Path | None = None, env: Mapping[str, str] | None = None,
            systemd: bool | None = None, runner: Runner = subprocess.run) -> bool:
    """An AppImage update put *new* where *old* was: our unit, when it
    starts exactly *old*, moved onto *new* - only a unit of ours, never one
    whose program is merely missing now (a drive not mounted), only onto a
    file it would start in the first place; the reload given RELOAD_S. True
    when it moved. Never raises."""
    try:
        if way(None, env, systemd) != SYSTEMD:
            return False
        found = entry(SYSTEMD, env)
        if found.state != OURS or not found.argv:
            return False
        was = found.argv[0]
        if str(new) == was:
            return False
        if old is None or was != str(old):
            return False        # another file - or one on a drive not there now - stays
        argv = [str(new), *found.argv[1:]]
        why, _path = _offer(SYSTEMD, argv, "linux")
        if why:
            log.warning("autostart: the unit not moved onto %s (%s)", new, why)
            return False
        path_ = unit_path(env)
        if _folder_ok(path_.parent) is not None:
            return False
        _write_file(path_, unit_text(argv).encode("utf-8"))
        _systemctl("daemon-reload", runner=runner, timeout=RELOAD_S)
        log.info("autostart: the unit now starts %s", new)
        return True
    except Exception as e:      # noqa: BLE001 - an update never fails for this
        log.warning("autostart: the unit not moved onto %s: %s", new, e)
        return False
