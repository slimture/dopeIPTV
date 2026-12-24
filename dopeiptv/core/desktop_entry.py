"""Install a desktop entry for this app in the user's own data directory.

Why this exists at all: **Wayland ignores setWindowIcon.** GNOME and KDE
take a window's icon from the .desktop file whose name matches the
window's app_id (Qt sets that from ``setDesktopFileName``, so ours is
``dopeiptv.desktop``). Run from a .deb the file is there and the icon is
right; run from an AppImage nothing has ever installed one, so the
taskbar shows the generic placeholder no matter how good the icon inside
the AppImage is.

The AppImage project's own position is that integration belongs to the
user's tooling - appimaged, AppImageLauncher - not to the application,
and that is a fair position: the whole point of the format is one file
that changes nothing outside itself. So this never runs on its own. The
window asks once, remembers the answer, and the same switch in Settings
turns it back off - which removes the file rather than leaving it behind.

``Exec`` points at a link of our own (`launcher`,
``~/.local/share/dopeiptv/dopeIPTV.AppImage``), which points at
``$APPIMAGE``, the path the AppImage runtime exports - only when this very
process runs from it (core/standby.this_appimage: the runtime hands it on
to every program started under it) - never at the temporary mount, which
is gone the moment the app exits. An update points
the link at the new file and leaves the entry alone (`keep_up`): GNOME's
shell takes an open window for another app's when its entry's Exec or Icon
changes, and the dock showed a second dopeIPTV after every update. So the
entry changes only as the app closes, its window gone (`settle`) - its
Exec moved onto the link once, the links it opens added - and while it
runs only in a key no shell compares (`nudge`, a new icon).
"""
from __future__ import annotations

import os
import secrets
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from .. import APP_NAME
from . import snap, standby
from .log import log

ENTRY_NAME = "dopeiptv.desktop"
# The window's app_id (app.setDesktopFileName). A compositor looks for a
# file of exactly this name, so it is not ours to choose freely.
ICON_NAME = "dopeiptv"
#: Written by us, for us: only an entry with this line is ever changed.
MARK = "X-dopeIPTV-Generated=true"
#: Our own entry's word of the icon theme's picture (`nudge`): a key no
#: shell compares an app by.
ICON_KEY = "X-dopeIPTV-Icon"
#: The link our entry starts, in the app's own data folder (`launcher`).
LAUNCHER_NAME = "dopeIPTV.AppImage"


# The menu entry says it opens these links (Exec ... %u).
LINK_MIME = "x-scheme-handler/dopeiptv"

#: The AppImage an update's restart came from (core/selfupdate.restart_into):
#: a tool's entry still naming that file is the one the dock has pinned.
RESTARTED_FROM = "DOPEIPTV_RESTARTED_FROM"
#: A look for this file's own entry reads no more entries than this, and no
#: more of each than ENTRY_MAX bytes.
ENTRIES_MAX = 2000
ENTRY_MAX = 64 * 1024


def _exec_program(text: str) -> str | None:
    """The program an entry's Exec= line starts (past an ``env VAR=x``
    prefix, as some AppImage tools write), or None."""
    group = ""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("["):
            group = line
            continue
        if group != "[Desktop Entry]" or not line.startswith("Exec="):
            continue
        try:
            argv = shlex.split(line[len("Exec="):])
        except ValueError:
            return None
        while argv and (argv[0] == "env" or "=" in argv[0]):
            argv.pop(0)
        return argv[0] if argv else None
    return None


def launched_app_id(env: dict[str, str] | None = None) -> str | None:
    """The desktop id of the entry that started this run, when that entry
    is ours under another name - or None to keep ``dopeiptv``.

    A dock or dash pins the entry it launched from, and that is often not
    ours: Gear Lever, AppImageLauncher and the like each write their own
    copy, named their own way. Started from the icon, GNOME ties the window
    to it by the process it launched. Restarted after an update, by us, it
    has only the window's app_id to go on - "dopeiptv" matched no entry,
    and the new window came up as a stranger beside the pinned icon. GLib
    names the launching entry in GIO_LAUNCHED_DESKTOP_FILE, and the restart
    inherits it, so the window can take that entry's name both times.

    Only an entry whose Exec starts dopeIPTV: the variable is inherited by
    everything below the launch - from a terminal, it names the terminal.
    Without it (KDE, a start from the file manager, the entry it named gone
    with the file it started), the entry that starts this very AppImage -
    or the one an update's restart came from - does (``entry_for_files``)."""
    return launch_choice(env)[0]


def launch_choice(env: dict[str, str] | None = None) -> tuple[str | None, str]:
    """``launched_app_id`` and how it was chosen, for the log: "launcher"
    (the entry that started this run), "file" (an entry that starts this
    AppImage) or "default"."""
    if not sys.platform.startswith("linux") or _in_flatpak():
        return None, "default"
    env = dict(os.environ) if env is None else env
    # The snap's own entry, which snapd installs (core/snap.py).
    if snap.in_snap(env):
        return snap.desktop_id(env), "snap"
    raw = env.get("GIO_LAUNCHED_DESKTOP_FILE") or ""
    path = Path(raw)
    if raw and path.suffix == ".desktop" and path.parent.name == "applications":
        if path.name == ENTRY_NAME:
            return None, "launcher"
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        program = _exec_program(text)
        if program and Path(program).name.lower().startswith("dopeiptv"):
            return path.stem, "launcher"
    # An update's restart is an AppImage's alone: neither file counts for a
    # copy that only inherited the variables from one (a .deb copy started
    # from that AppImage's terminal).
    appimage = standby.this_appimage(env)
    files = (appimage, env.get(RESTARTED_FROM)) if appimage else ()
    found = entry_for_files(files, env)
    return (found, "file") if found else (None, "default")


def _app_dirs(env: dict[str, str]) -> list[Path]:
    home = env.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    dirs = (env.get("XDG_DATA_DIRS")
            or os.pathsep.join(("/usr/local/share", "/usr/share"))).split(os.pathsep)
    return [Path(d) / "applications" for d in [home, *dirs] if d]


def _same_file(a: str, b: Path) -> bool:
    try:
        return Path(a).resolve() == b
    except (OSError, RuntimeError, ValueError):
        return False


def entry_for_files(files, env: dict[str, str] | None = None) -> str | None:
    """The desktop id of an entry, not ours, whose Exec starts one of
    *files* (absolute paths; None and empty skipped): the user's own
    applications folder first, then the system's, each in name order. Ours
    (dopeiptv.desktop) found first, or none at all: None - the window keeps
    "dopeiptv". Bounded: ENTRIES_MAX entries, ENTRY_MAX bytes of each."""
    env = dict(os.environ) if env is None else env
    wanted = []
    for f in files:
        if f and os.path.isabs(f):
            try:
                wanted.append(Path(f).resolve())
            except (OSError, RuntimeError, ValueError):
                continue
    if not wanted:
        return None
    read = 0
    for folder in _app_dirs(env):
        try:
            names = sorted(e for e in os.listdir(folder) if e.endswith(".desktop"))
        except OSError:
            continue
        for name in names:
            read += 1
            if read > ENTRIES_MAX:
                return None
            try:
                with open(folder / name, "rb") as fh:
                    text = fh.read(ENTRY_MAX).decode("utf-8", "replace")
            except OSError:
                continue
            program = _exec_program(text)
            if not program or not os.path.isabs(program):
                continue
            if any(_same_file(program, w) for w in wanted):
                return None if name == ENTRY_NAME else name[:-len(".desktop")]
    return None


def _data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME")
                or Path.home() / ".local" / "share")


def entry_path() -> Path:
    return _data_home() / "applications" / ENTRY_NAME


def _in_flatpak() -> bool:
    # A Flatpak ships its own entry and cannot see the host's applications
    # directory anyway, so offering to write one would be a lie.
    return Path("/.flatpak-info").exists()


def _sandboxed() -> bool:
    """The Flatpak or the Snap: each has its own entry, installed with it."""
    return _in_flatpak() or snap.in_snap()


def system_entry_exists() -> bool:
    """Whether a package (.deb, .rpm) already installed an entry
    system-wide. Then there is nothing missing and nothing to offer."""
    dirs = (os.environ.get("XDG_DATA_DIRS")
            or os.pathsep.join(("/usr/local/share", "/usr/share"))).split(os.pathsep)
    return any((Path(d) / "applications" / ENTRY_NAME).exists()
               for d in dirs if d)


def exec_command() -> str | None:
    """The command the entry should launch, or None if there isn't one
    worth writing down.

    $APPIMAGE is the AppImage's own path, exported by its runtime; it
    survives the file being moved or upgraded in place - taken only when
    this process runs from that AppImage (core/standby.this_appimage). Otherwise an
    installed console script (pipx, pip --user) is a real, stable path.
    A source checkout run as ``python -m`` is neither, and gets no
    offer at all rather than an entry that breaks on the next rename."""
    appimage = standby.this_appimage()
    if appimage and Path(appimage).exists():
        return appimage
    exe = shutil.which("dopeiptv")
    if exe:
        return exe
    return None


def can_offer() -> bool:
    """Whether installing an entry would actually fix anything here."""
    return (sys.platform.startswith("linux")
            and not _sandboxed()
            and not system_entry_exists()
            and not entry_path().exists()
            and exec_command() is not None)


def is_installed() -> bool:
    return entry_path().exists()


def describe() -> str:
    """One line saying exactly where this stands, logged at every start.

    "No icon" has four different causes that look identical from the
    outside: nothing ever offered, something already provides an entry,
    the entry exists but the session has not picked it up, or the entry is
    fine and the ICON file is missing. Guessing between them costs a round
    trip each time. This says which, in one line of the log."""
    icons = _data_home() / "icons" / "hicolor"
    sizes = sorted(p.parent.parent.name
                   for p in icons.glob("*/apps/dopeiptv.png"))
    text = _ours()
    return ("desktop entry: installed=%s ours=%s starts=%s launcher=%s can_offer=%s "
            "system_entry=%s flatpak=%s exec=%s icons=%s path=%s"
            % (is_installed(), text is not None,
               (_exec_program(text) or "-") if text else "-",
               launcher_target() or "-", can_offer(),
               system_entry_exists(), _in_flatpak(), exec_command(),
               ",".join(sizes) or "NONE", entry_path()))


def quote_exec(cmd: str) -> str:
    # Exec is not a shell command line. A path needing quotes gets them,
    # and inside quotes the spec asks for a backslash before ", `, $ and
    # \\ itself - the last three because a quoted Exec is still expanded
    # for those. The backslash must be doubled FIRST or it escapes the
    # escapes that follow.
    if not any(c in cmd for c in ' \t"\\`$'):
        return cmd
    inner = cmd.replace("\\", "\\\\")
    for ch in ('"', "`", "$"):
        inner = inner.replace(ch, "\\" + ch)
    return f'"{inner}"'


def install() -> bool:
    """Write the entry. Returns whether it is there afterwards."""
    cmd = exec_command()
    if cmd is None:
        return False
    appimage = standby.this_appimage()
    if appimage and cmd == appimage and point_launcher(Path(appimage)):
        cmd = str(launcher())
    path = entry_path()
    body = (
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"Name={APP_NAME}\n"
        "Comment=IPTV client with Xtream Codes and EPG\n"
        # %u and the scheme: a dopeiptv:// link opens here (core/commands.py),
        # as with the entry the packages ship - two entries for the same app
        # that disagree about what it accepts is how they start drifting.
        f"Exec={quote_exec(cmd)} %u\n"
        f"Icon={ICON_NAME}\n"
        "Terminal=false\n"
        "Categories=AudioVideo;Video;TV;\n"
        "Keywords=iptv;tv;xtream;epg;\n"
        "StartupWMClass=dopeiptv\n"
        f"MimeType={LINK_MIME};\n"
        # Written by us, for us: the switch in Settings reads this back so
        # it never offers to remove an entry a package manager owns.
        f"{MARK}\n"
    )
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        path.chmod(0o644)
    except OSError as e:
        log.warning("desktop entry: could not write %s: %s", path, e)
        return False
    _refresh_database()
    log.info("desktop entry: installed %s -> %s", path, cmd)
    return True


def _ours() -> str | None:
    """Our own entry's text, None when there is none or it is not ours."""
    try:
        text = entry_path().read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    return text if MARK in text else None


def is_ours() -> bool:
    return _ours() is not None


def _write(text: str) -> bool:
    """Our entry replaced by *text* in one step: a shell reading it never
    sees half of one. The new copy a file made for it alone - a name no one
    could guess, made exclusively, no link followed (mkstemp) - and moved
    over the entry, which replaces whatever is at its place and never
    writes through a link there."""
    path = entry_path()
    tmp: str | None = None
    try:
        fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp",
                                   dir=str(path.parent))
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            os.fchmod(f.fileno(), 0o644)
            f.write(text)
        os.replace(tmp, path)
    except OSError as e:
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        log.warning("desktop entry: could not write %s: %s", path, e)
        return False
    return True


def _group(lines: list[str]) -> tuple[int, int]:
    """Where the [Desktop Entry] group's lines are: (its header, the line
    after its last), (-1, -1) without one."""
    start = -1
    for i, line in enumerate(lines):
        if not line.startswith("["):
            continue
        if start >= 0:
            end = i
            while end > start + 1 and not lines[end - 1].strip():
                end -= 1
            return start, end
        if line.strip() == "[Desktop Entry]":
            start = i
    return (start, len(lines)) if start >= 0 else (-1, -1)


def _key(text: str, key: str) -> str | None:
    lines = text.splitlines()
    start, end = _group(lines)
    for line in lines[start + 1:end] if start >= 0 else ():
        if line.startswith(key + "="):
            return line[len(key) + 1:].strip()
    return None


def _with_key(text: str, key: str, value: str) -> str:
    lines = text.splitlines()
    start, end = _group(lines)
    if start < 0:
        return text
    for i in range(start + 1, end):
        if lines[i].startswith(key + "="):
            lines[i] = f"{key}={value}"
            break
    else:
        lines.insert(end, f"{key}={value}")
    return "\n".join(lines) + "\n"


def _with_exec(text: str, program: str) -> str | None:
    """*text* with its Exec= starting *program*, its field codes (%u) kept."""
    lines = text.splitlines()
    start, end = _group(lines)
    for i in range(start + 1, end) if start >= 0 else ():
        if not lines[i].startswith("Exec="):
            continue
        try:
            argv = shlex.split(lines[i][len("Exec="):])
        except ValueError:
            return None
        rest = "".join(f" {a}" for a in argv[1:] if a.startswith("%"))
        lines[i] = "Exec=" + quote_exec(program) + rest
        return "\n".join(lines) + "\n"
    return None


def _with_links(text: str) -> str:
    """An entry we wrote before dopeiptv:// links existed, with them: %u on
    its Exec line and the scheme."""
    if LINK_MIME in text:
        return text
    lines = []
    for line in text.splitlines():
        if line.startswith("Exec=") and "%u" not in line.split():
            line += " %u"
        lines.append(line)
        if line.startswith("StartupWMClass="):
            lines.append(f"MimeType={LINK_MIME};")
    if not any(ln.startswith("MimeType=") for ln in lines):
        lines.append(f"MimeType={LINK_MIME};")
    return "\n".join(lines) + "\n"


def nudge(token: str) -> bool:
    """Our own entry told of the icon theme's new picture (ui/app_icon):
    *token* in a key of its own. GNOME's shell reads the changed entry,
    keeps the app as it was - its Exec, Icon and names did not change - and
    looks at its icon theme again, so the dock draws the new picture. An
    entry anyone else wrote is never touched. True when it changed."""
    if not token or not token.isalnum():
        return False
    text = _ours()
    if text is None or _key(text, ICON_KEY) == token:
        return False
    if not _write(_with_key(text, ICON_KEY, token)):
        return False
    log.info("desktop entry: told of the icon %s", token)
    return True


# -- the launcher ------------------------------------------------------------------

def launcher() -> Path:
    """The link our entry starts, pointing at the AppImage in use: an
    update points it at the new file (`keep_up`) and the entry stays."""
    return _data_home() / "dopeiptv" / LAUNCHER_NAME


def launcher_target() -> Path | None:
    """What the link points at, None without a link there."""
    link = launcher()
    try:
        return Path(os.readlink(link)) if link.is_symlink() else None
    except OSError:
        return None


def _same(a: str | Path | None, b: str | Path | None) -> bool:
    if not a or not b:
        return False
    try:
        return Path(a).resolve() == Path(b).resolve()
    except (OSError, RuntimeError, ValueError):
        return False


def _private_folder(folder: Path) -> bool:
    """Whether *folder* is this user's alone and stays so: no link, theirs,
    0700 (narrowed when it was wider), and no folder above it where another
    account could put a folder of its own in its place
    (`selfupdate.shared_folder`)."""
    from .selfupdate import shared_folder
    st = os.lstat(folder)
    uid = getattr(os, "getuid", lambda: st.st_uid)()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != uid:
        log.warning("desktop entry: %s is not a folder of this user's - no launcher", folder)
        return False
    real = folder.resolve(strict=True)
    above = next((p for p in real.parents if shared_folder(p)), None)
    if above is not None:
        log.warning("desktop entry: another account may write to %s - no launcher", above)
        return False
    if st.st_mode & 0o077:
        os.chmod(folder, 0o700)
        if os.lstat(folder).st_mode & 0o077:
            log.warning("desktop entry: %s could not be made private - no launcher", folder)
            return False
    return True


def point_launcher(target: Path) -> bool:
    """The link pointed at *target*, an AppImage file. Never over anything
    at its place but a link, and only in a folder of this user's own that
    is no link, 0700, under folders no other account may write to
    (`_private_folder`). True when it points there afterwards."""
    try:
        real = Path(target).resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return False
    if not real.is_file() or real.suffix.lower() != ".appimage":
        return False
    link = launcher()
    folder = link.parent
    tmp = folder / f".{link.name}.{secrets.token_hex(8)}.tmp"
    try:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not _private_folder(folder):
            return False
        if os.path.lexists(link):
            if not link.is_symlink():
                log.info("desktop entry: %s is not a link of ours - left alone", link)
                return False
            if Path(os.readlink(link)) == real:
                return True
        if os.path.lexists(tmp):
            tmp.unlink()
        os.symlink(str(real), tmp)
        os.replace(tmp, link)
    except OSError as e:
        try:
            if os.path.lexists(tmp):
                tmp.unlink()
        except OSError:
            pass
        log.warning("desktop entry: the launcher not pointed at %s: %s", real, e)
        return False
    log.info("desktop entry: the launcher starts %s", real)
    return True


def _starts_launcher(text: str) -> bool:
    return _exec_program(text) == str(launcher())


def keep_up(new: Path, old: Path | None = None) -> bool:
    """An update put *new* where *old* was while the app is open: the
    launcher pointed at it and our entry left as it is. An entry from
    before the launcher, naming *old* or a file that is gone, is moved onto
    it now - the one time, as every update did before. One naming another
    file that still exists is the person's choice and stays, and an entry
    anyone else wrote is never touched. True when what it starts changed."""
    text = _ours()
    program = _exec_program(text) if text else None
    if not text or not program:
        return False
    if _starts_launcher(text):
        now = launcher_target()
        if now is None or not now.exists() or _same(now, old) or _same(now, new):
            return point_launcher(new) and not _same(now, new)
        return False
    if not (_same(program, old) or not Path(program).exists()):
        return False
    start = str(launcher()) if point_launcher(new) else str(new)
    moved = _with_exec(text, start)
    if moved is None or not _write(moved):
        return False
    log.info("desktop entry: now launches %s", start)
    return True


def at_start(running: Path | None) -> bool:
    """At start, a window about to open: only the launcher may change - one
    left naming a file that is gone (an AppImage deleted or replaced by
    hand) pointed at *running*. The entry itself waits for the close
    (`settle`). True when the link changed."""
    text = _ours()
    if running is None or text is None or not _starts_launcher(text):
        return False
    now = launcher_target()
    if now is not None and now.exists():
        return False
    return point_launcher(running)


def settle(running: Path | None) -> bool:
    """As the app closes, its window gone - the one time our entry's Exec
    may change, for no window of it is open for a shell to take for another
    app's: the links it opens added, and an entry naming the AppImage in
    use (*running*) or a file that is gone moved onto the launcher, so no
    update changes the entry again. One naming another file that still
    exists is the person's choice and stays. True when it changed."""
    text = _ours()
    if text is None:
        return False
    new = _with_links(text)
    program = _exec_program(new)
    if running is not None and program:
        if _starts_launcher(new):
            now = launcher_target()
            if now is None or not now.exists():
                point_launcher(running)
        elif (_same(program, running) or not Path(program).exists()) \
                and point_launcher(running):
            new = _with_exec(new, str(launcher())) or new
    if new == text or not _write(new):
        return False
    if LINK_MIME not in text:
        _refresh_database()
    log.info("desktop entry: brought up to date as the app closed (starts %s)",
             _exec_program(new))
    return True


def remove() -> bool:
    """Take the entry away again. Only ever removes our own."""
    path = entry_path()
    try:
        if not path.exists():
            return True
        if MARK not in path.read_text(
                encoding="utf-8", errors="replace"):
            log.info("desktop entry: %s was not written by us - left alone",
                     path)
            return False
        path.unlink()
    except OSError as e:
        log.warning("desktop entry: could not remove %s: %s", path, e)
        return False
    try:
        if launcher().is_symlink():
            launcher().unlink()
    except OSError:
        pass
    _refresh_database()
    log.info("desktop entry: removed %s", path)
    return True


def _refresh_database() -> None:
    """Nudge the menu to notice. Absent on many systems and not required -
    the file itself is what the compositor reads for the icon."""
    exe = shutil.which("update-desktop-database")
    if not exe:
        return
    try:
        subprocess.run([exe, str(entry_path().parent)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        pass
