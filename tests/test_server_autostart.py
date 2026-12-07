"""Start ``dopeiptv --server`` with the computer (core/server_autostart.py):
this very copy as a plain server, an argument list; a systemd user unit
that systemd itself reads as written (``systemd-analyze verify`` where it
is here), enabled and disabled through a stand-in ``systemctl`` that writes
down what it was asked; a LaunchAgent and the Run key against files in a
home of their own and a stand-in registry; only our own entry ever touched;
a program another account could change refused; an AppImage update moving
the unit along; what the Flatpak's portal said kept out of sync and
backups."""
from __future__ import annotations

import os
import plistlib
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from dopeiptv.core import backup, standby, sync
from dopeiptv.core import server_autostart as sa

pytestmark = pytest.mark.skipif(os.name != "posix", reason="the systems' entries are tried on POSIX")


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A home of its own: the unit's folder and the LaunchAgent's in it."""
    h = tmp_path / "home"
    h.mkdir(mode=0o700)
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("FLATPAK_ID", raising=False)
    return h


@pytest.fixture
def program(tmp_path):
    """An AppImage of this user's in a folder of this user's."""
    apps = tmp_path / "apps"
    apps.mkdir(mode=0o755)
    apps.chmod(0o755)
    prog = apps / "dopeIPTV-1.7.0-x86_64.AppImage"
    prog.write_bytes(b"#!/bin/sh\n")
    prog.chmod(0o755)
    return prog


@pytest.fixture
def systemctl(tmp_path, monkeypatch):
    """A stand-in systemctl on PATH: each call's arguments written down,
    a failure where FAKE_SYSTEMCTL_FAIL names the verb, the unit enabled
    from an enable to a disable (is-enabled says so). Its calls, the
    is-enabled looks left out unless *every*."""
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    log = tmp_path / "systemctl.log"
    script = bin_ / "systemctl"
    script.write_text('#!/bin/sh\n'
                      'printf "%s\\n" "$*" >> "$FAKE_SYSTEMCTL_LOG"\n'
                      'if [ "$2" = "${FAKE_SYSTEMCTL_FAIL:-}" ]; then\n'
                      '  echo "Failed to $2 unit: Access denied" >&2; exit 1\n'
                      'fi\n'
                      'case "$2" in\n'
                      '  enable) touch "$FAKE_SYSTEMCTL_STATE" ;;\n'
                      '  disable) rm -f "$FAKE_SYSTEMCTL_STATE" ;;\n'
                      '  is-enabled) if [ -e "$FAKE_SYSTEMCTL_STATE" ]; then echo enabled;'
                      ' else echo disabled; exit 1; fi ;;\n'
                      'esac\n')
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("FAKE_SYSTEMCTL_LOG", str(log))
    monkeypatch.setenv("FAKE_SYSTEMCTL_STATE", str(tmp_path / "systemctl.enabled"))
    monkeypatch.delenv("FAKE_SYSTEMCTL_FAIL", raising=False)

    def calls(every: bool = False) -> list[str]:
        lines = log.read_text().splitlines() if log.exists() else []
        return [ln for ln in lines if every or "is-enabled" not in ln]
    return calls


class FakeRun:
    """The Run key as a dict, each call written down."""

    def __init__(self, values: dict | None = None, fail: bool = False) -> None:
        self.values = dict(values or {})
        self.calls: list[tuple[str, str]] = []
        self.fail = fail

    def get(self, name: str) -> object | None:
        self.calls.append(("get", name))
        if self.fail:
            raise PermissionError("access denied")
        return self.values.get(name)

    def set(self, name: str, value: str) -> None:
        self.calls.append(("set", name))
        self.values[name] = value

    def delete(self, name: str) -> None:
        self.calls.append(("delete", name))
        self.values.pop(name, None)

    def changed(self) -> bool:
        return any(c[0] in ("set", "delete") for c in self.calls)


# -- what starts -------------------------------------------------------------------------------

def test_what_starts_is_this_copy_as_a_plain_server(tmp_path, monkeypatch):
    app = "/home/me/Apps/dopeIPTV-1.7.0-x86_64.AppImage"
    mounted = {"APPIMAGE": app, "APPDIR": "/tmp/.mount_dopeIPabc"}
    assert sa.command(mounted, frozen=True, executable="/tmp/.mount_dopeIPabc/usr/bin/dopeiptv") == \
        [app, "--server"]
    assert sa.command({}, frozen=True, executable="/opt/dopeiptv/dopeiptv") == \
        ["/opt/dopeiptv/dopeiptv", "--server"]
    co = tmp_path / "checkout"
    co.mkdir()
    (co / "dopeiptv.py").write_text("")
    assert sa.command({}, frozen=False, executable="/usr/bin/python3", root=str(co)) == \
        ["/usr/bin/python3", str(co / "dopeiptv.py"), "--server"]
    # An installed package run as python -m: its own command, or nothing.
    pkg = tmp_path / "site-packages"
    pkg.mkdir()
    kw = {"frozen": False, "executable": "/usr/bin/python3", "root": str(pkg)}
    assert sa.command({}, which=lambda n: "/usr/local/bin/dopeiptv", **kw) == \
        ["/usr/local/bin/dopeiptv", "--server"]
    assert sa.command({}, which=lambda n: None, **kw) is None
    assert sa.command({}, which=lambda n: "dopeiptv", **kw) is None
    # Never standby's command: that one ends itself once a window runs.
    assert standby.FLAG not in sa.command(mounted, frozen=True,
                                          executable="/tmp/.mount_dopeIPabc/usr/bin/dopeiptv")
    assert standby.server_argv(mounted, frozen=True, executable="/tmp/.mount_dopeIPabc/usr/bin/x") == \
        [app, "--server", standby.FLAG]
    # A checkout on Windows: pythonw.exe, no console window at every sign-in.
    monkeypatch.setattr(os.path, "isfile", lambda p: True)
    got = sa.command({}, frozen=False, executable="C:\\Python312\\python.exe", root="C:\\co",
                     platform="win32")
    assert got is not None and got[0] == "C:\\Python312\\pythonw.exe" and got[-1] == "--server"


def test_an_inherited_appimage_is_never_what_starts_with_the_computer(tmp_path):
    """A .deb's, a pip install's or a checkout's copy started from an
    AppImage's terminal has the runtime's APPIMAGE: its entry starts itself,
    never that other program (core/standby.own_appimage)."""
    inherited = {"APPIMAGE": "/opt/Other.AppImage", "APPDIR": "/tmp/.mount_OtherX"}
    assert sa.command(inherited, frozen=True, executable="/usr/lib/dopeiptv/dopeiptv") == \
        ["/usr/lib/dopeiptv/dopeiptv", "--server"]
    co = tmp_path / "checkout"
    co.mkdir()
    (co / "dopeiptv.py").write_text("")
    assert sa.command(inherited, frozen=False, executable="/usr/bin/python3", root=str(co)) == \
        ["/usr/bin/python3", str(co / "dopeiptv.py"), "--server"]
    pkg = tmp_path / "site-packages"
    pkg.mkdir()
    assert sa.command(inherited, frozen=False, executable="/usr/bin/python3", root=str(pkg),
                      which=lambda n: "/usr/bin/dopeiptv") == ["/usr/bin/dopeiptv", "--server"]


def test_the_way_on_each_system():
    assert sa.way("linux", {}, systemd=True) == sa.SYSTEMD
    assert sa.way("linux", {}, systemd=False) == ""
    assert sa.way("darwin", {}) == sa.LAUNCHD
    assert sa.way("win32", {}) == sa.RUN_KEY
    assert sa.way("linux", {"FLATPAK_ID": "io.github.slimture.dopeIPTV"}, systemd=True) == sa.PORTAL
    assert sa.way("freebsd13", {}) == ""
    # No XDG autostart file in systemd's place: not offered.
    assert sa.look("linux", {}, systemd=False) == sa.Look("", why=sa.NO_SYSTEMD)
    assert sa.enable("linux", {}, systemd=False, argv=["/x", "--server"]).why == sa.NO_SYSTEMD
    assert sa.look("freebsd13", {}).why == sa.NO_WAY
    assert sa.look("linux", {"FLATPAK_ID": "x"}) == sa.Look(sa.PORTAL)


# -- the unit ----------------------------------------------------------------------------------

ODD = ["/opt/dopeIPTV/dopeiptv", "/home/me/My Apps/dopeIPTV.AppImage", "/home/me/50%off/d",
       "/home/me/$HOME/d", "/home/me/x;y", "/home/me/Видео/dopeIPTV", "/a/%%n/$$/d"]


def test_the_unit_says_what_starts_and_nothing_more():
    text = sa.unit_text(["/opt/dopeIPTV/dopeiptv", "--server"])
    lines = text.splitlines()
    assert "ExecStart=/opt/dopeIPTV/dopeiptv --server" in lines
    assert lines[lines.index("[Unit]") + 2] == sa.UNIT_MARK
    for want in ("Restart=on-failure", "RestartSec=30", "RestartPreventExitStatus=2",
                 "WantedBy=default.target"):
        assert want in lines, want
    # No environment, no shell, nothing secret: the server reads its settings.
    for never in ("Environment", "PassEnvironment", "/bin/sh", "token", "password", "--now"):
        assert never not in text, never
    for path in ODD:
        assert sa.read_unit(sa.unit_text([path, "--server"]).encode()) == \
            sa.Entry(sa.OURS, [path, "--server"]), path


def test_a_path_systemd_cannot_hold_is_refused_never_mangled(home, systemctl):
    for bad in ('/home/me/a"b/d', "/home/me/it's/d", "/home/me/a\\b/d", "/home/me/a\nb", "/home/me/a\x7fb", "relative/d",
                "/home/me/a\tb"):
        with pytest.raises(sa.BadPath):
            sa.unit_text([bad, "--server"])
        done = sa.enable("linux", {}, systemd=True, argv=[bad, "--server"])
        assert done == sa.Done(False, sa.BAD_PATH, bad), bad
    assert not sa.unit_path({}).exists() and systemctl() == []


def _verify(unit_dir: Path, runtime: Path) -> subprocess.CompletedProcess:
    env = dict(os.environ, XDG_RUNTIME_DIR=str(runtime), SYSTEMD_LOG_COLOR="0")
    return subprocess.run(["systemd-analyze", "--user", "verify", str(unit_dir / sa.UNIT)],
                          env=env, capture_output=True, text=True, timeout=60)


@pytest.mark.skipif(shutil.which("systemd-analyze") is None, reason="no systemd-analyze here")
def test_systemd_reads_the_program_s_path_as_it_is_written(tmp_path):
    """systemd itself reads the unit: no complaint for paths with a space,
    ``%``, ``$`` or a semicolon - and the one path it names
    when the program is not there is exactly ours."""
    runtime = tmp_path / "run"
    runtime.mkdir(mode=0o700)
    names = ["plain/dopeiptv", "My Apps/dopeIPTV.AppImage", "50%off/d", "$HOME/d", "x;y",
             "Видео/dopeIPTV"]
    for i, name in enumerate(names):
        prog = tmp_path / "apps" / name
        prog.parent.mkdir(parents=True, exist_ok=True)
        prog.write_text("#!/bin/sh\n")
        prog.chmod(0o755)
        here = tmp_path / f"unit{i}"
        here.mkdir()
        (here / sa.UNIT).write_text(sa.unit_text([str(prog), "--server"]))
        out = _verify(here, runtime)
        said = [ln for ln in (out.stdout + out.stderr).splitlines() if sa.UNIT in ln]
        assert out.returncode == 0 and not said, (name, out.stdout, out.stderr)
        gone = str(prog) + "-gone"
        (here / sa.UNIT).write_text(sa.unit_text([gone, "--server"]))
        out = _verify(here, runtime)
        assert out.returncode != 0
        assert f"Command {gone} is not executable" in out.stdout + out.stderr, (name, out.stderr)


# -- on and off --------------------------------------------------------------------------------

def test_on_enables_the_unit_without_starting_it_and_off_leaves_the_server_running(
        home, program, systemctl):
    argv = [str(program), "--server"]
    before = sa.look("linux", {}, systemd=True, argv=argv)
    assert (before.way, before.on, before.why) == (sa.SYSTEMD, False, "")
    assert sa.enable("linux", {}, systemd=True, argv=argv) == sa.Done(True)
    unit = home / ".config" / "systemd" / "user" / sa.UNIT
    assert unit.read_text() == sa.unit_text(argv)
    assert stat.S_IMODE(unit.stat().st_mode) == 0o644
    assert systemctl() == ["--user daemon-reload", f"--user enable {sa.UNIT}"]
    looked = sa.look("linux", {}, systemd=True, argv=argv)
    assert looked.on and looked.way == sa.SYSTEMD and not looked.why
    assert looked.when == (sa.AT_BOOT if sa.lingers() else sa.AT_LOGIN)
    # Again: the same unit, nothing else.
    assert sa.enable("linux", {}, systemd=True, argv=argv) == sa.Done(True)
    assert unit.read_text() == sa.unit_text(argv)

    assert sa.disable("linux", {}, systemd=True) == sa.Done(True)
    assert not unit.exists()
    assert systemctl()[4:] == [f"--user disable {sa.UNIT}", "--user daemon-reload"]
    # Never started, never stopped: a server it started runs on.
    for call in systemctl():
        assert "--now" not in call and " start " not in f" {call} " and "stop" not in call, call
    assert sa.disable("linux", {}, systemd=True) == sa.Done(True)
    assert len(systemctl()) == 6, "nothing there: nothing asked"


def test_xdg_config_home_is_where_the_unit_goes(tmp_path, home, program, systemctl):
    cfg = tmp_path / "cfg"
    cfg.mkdir(mode=0o700)
    env = {"XDG_CONFIG_HOME": str(cfg)}
    assert sa.enable("linux", env, systemd=True, argv=[str(program), "--server"]).ok
    assert (cfg / "systemd" / "user" / sa.UNIT).is_file()
    assert not (home / ".config").exists()


def test_a_failed_enable_leaves_nothing_behind(home, program, systemctl, monkeypatch):
    monkeypatch.setenv("FAKE_SYSTEMCTL_FAIL", "enable")
    done = sa.enable("linux", {}, systemd=True, argv=[str(program), "--server"])
    assert not done.ok and done.why == sa.FAILED and "Access denied" in done.detail
    assert not sa.unit_path({}).exists()
    assert systemctl() == ["--user daemon-reload", f"--user enable {sa.UNIT}", "--user daemon-reload"]
    assert not sa.look("linux", {}, systemd=True, argv=[str(program), "--server"]).on


def test_a_failed_disable_keeps_the_unit_and_says_so(home, program, systemctl, monkeypatch):
    assert sa.enable("linux", {}, systemd=True, argv=[str(program), "--server"]).ok
    monkeypatch.setenv("FAKE_SYSTEMCTL_FAIL", "disable")
    done = sa.disable("linux", {}, systemd=True)
    assert not done.ok and done.why == sa.FAILED and "Access denied" in done.detail
    assert sa.unit_path({}).is_file()


# -- only our own ------------------------------------------------------------------------------

def _not_ours_cases() -> list[tuple[str, object]]:
    theirs = "[Unit]\nDescription=mine\n\n[Service]\nExecStart=/usr/bin/mine\n"
    return [("another's unit", theirs),
            ("our mark outside [Unit]", "[Service]\n" + sa.UNIT_MARK + "\nExecStart=/x\n"),
            ("not UTF-8", b"\xff\xfe[Unit]\n" + sa.UNIT_MARK.encode()),
            ("too large", "[Unit]\n" + sa.UNIT_MARK + "\n#" + "x" * sa.ENTRY_MAX),
            ("a link to ours", "link"), ("a folder", "dir"), ("a pipe", "fifo")]


@pytest.mark.parametrize("case", range(7))
def test_a_unit_of_our_name_not_ours_is_refused_and_left_as_it_is(home, program, systemctl, case):
    unit = sa.unit_path({})
    unit.parent.mkdir(parents=True)
    what, body = _not_ours_cases()[case]
    if body == "link":
        real = home / "elsewhere.service"
        real.write_text(sa.unit_text([str(program), "--server"]))
        unit.symlink_to(real)
    elif body == "dir":
        unit.mkdir()
    elif body == "fifo":
        os.mkfifo(unit)
    else:
        unit.write_bytes(body if isinstance(body, bytes) else body.encode())
    before = os.lstat(unit)
    content = unit.read_bytes() if body not in ("dir", "fifo") else None
    argv = [str(program), "--server"]
    assert sa.look("linux", {}, systemd=True, argv=argv).why == sa.NOT_OURS, what
    assert sa.enable("linux", {}, systemd=True, argv=argv) == sa.Done(False, sa.NOT_OURS, str(unit)), what
    assert sa.disable("linux", {}, systemd=True) == sa.Done(False, sa.NOT_OURS, str(unit)), what
    after = os.lstat(unit)
    assert (before.st_ino, before.st_mode) == (after.st_ino, after.st_mode), what
    if content is not None:
        assert unit.read_bytes() == content, what
    assert systemctl() == [], what


# -- what it trusts ----------------------------------------------------------------------------

def test_a_program_another_account_could_change_is_refused(home, program, systemctl, monkeypatch):
    argv = [str(program), "--server"]
    assert sa.trusted(argv, "linux")
    program.chmod(0o757)
    assert sa.untrusted(argv, "linux") == str(program)
    assert sa.enable("linux", {}, systemd=True, argv=argv) == sa.Done(False, sa.NOT_TRUSTED, str(program))
    assert sa.look("linux", {}, systemd=True, argv=argv).why == sa.NOT_TRUSTED
    # Its group may write to it: refused while anyone else is in the group.
    program.chmod(0o775)
    monkeypatch.setattr(sa, "_group_others", lambda gid: True)
    assert sa.untrusted(argv, "linux") == str(program)
    monkeypatch.setattr(sa, "_group_others", lambda gid: False)
    assert sa.trusted(argv, "linux")
    program.chmod(0o755)
    # Its folder open to everyone, without the sticky bit.
    program.parent.chmod(0o777)
    assert sa.untrusted(argv, "linux") == str(program.parent)
    program.parent.chmod(0o1777)
    assert sa.trusted(argv, "linux"), "the sticky bit keeps what is ours ours"
    program.parent.chmod(0o755)
    assert sa.unit_path({}).exists() is False and systemctl() == []


def test_a_link_is_judged_where_it_leads(tmp_path, program):
    shared = tmp_path / "shared"
    shared.mkdir()
    real = shared / "dopeIPTV.AppImage"
    real.write_text("#!/bin/sh\n")
    real.chmod(0o755)
    shared.chmod(0o777)
    link = program.parent / "dopeIPTV.AppImage"
    link.symlink_to(real)
    assert sa.untrusted([str(link), "--server"], "linux") == str(shared)
    shared.chmod(0o755)
    assert sa.trusted([str(link), "--server"], "linux")
    assert sa.untrusted([str(program.parent / "gone"), "--server"], "linux") == \
        str(program.parent / "gone")


def test_a_checkout_s_package_is_judged_beside_its_dopeiptv_py(tmp_path):
    co = tmp_path / "checkout"
    (co / "dopeiptv").mkdir(parents=True)
    co.chmod(0o755)
    (co / "dopeiptv.py").write_text("")
    (co / "dopeiptv.py").chmod(0o644)
    python = shutil.which("python3") or "/usr/bin/python3"
    argv = [os.path.realpath(python), str(co / "dopeiptv.py"), "--server"]
    if not sa.trusted([argv[0]], "linux"):
        pytest.skip("this computer's Python is in a folder another account may change")
    assert sa.trusted(argv, "linux")
    (co / "dopeiptv").chmod(0o777)
    assert sa.untrusted(argv, "linux") == str(co / "dopeiptv")
    (co / "dopeiptv").chmod(0o755)
    (co / "dopeiptv.py").chmod(0o666)
    assert sa.untrusted(argv, "linux") == str(co / "dopeiptv.py")


def test_the_unit_s_folder_another_account_could_change_is_refused(tmp_path, home, program, systemctl):
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    cfg.chmod(0o777)
    done = sa.enable("linux", {"XDG_CONFIG_HOME": str(cfg)}, systemd=True,
                     argv=[str(program), "--server"])
    assert not done.ok and done.why == sa.NOT_TRUSTED and done.path == str(cfg)
    assert not (cfg / "systemd" / "user" / sa.UNIT).exists() and systemctl() == []


def test_windows_is_not_judged_by_posix_modes():
    assert sa.untrusted(["C:\\Program Files\\dopeIPTV\\dopeiptv.exe", "--server"], "win32") == ""


# -- the LaunchAgent ---------------------------------------------------------------------------

def test_the_launch_agent(home, program):
    argv = [str(program), "--server"]
    assert sa.enable("darwin", {}, argv=argv) == sa.Done(True)
    path = home / "Library" / "LaunchAgents" / f"{sa.LABEL}.plist"
    doc = plistlib.loads(path.read_bytes())
    assert doc == {"Label": sa.LABEL, "ProgramArguments": argv, "RunAtLoad": True,
                   "KeepAlive": {"Crashed": True}, "ThrottleInterval": 30, sa.PLIST_MARK: True}
    assert stat.S_IMODE(path.stat().st_mode) == 0o644
    assert sa.look("darwin", {}, argv=argv) == sa.Look(sa.LAUNCHD, True)
    assert sa.disable("darwin", {}) == sa.Done(True) and not path.exists()
    assert sa.disable("darwin", {}) == sa.Done(True)


def test_a_launch_agent_of_our_name_not_ours_is_left_as_it_is(home, program):
    path = home / "Library" / "LaunchAgents" / f"{sa.LABEL}.plist"
    path.parent.mkdir(parents=True)
    ours = {"Label": sa.LABEL, "ProgramArguments": [str(program), "--server"], sa.PLIST_MARK: True}
    entity = (b'<?xml version="1.0"?>\n<!DOCTYPE plist [<!ENTITY x "' + b"y" * 50 + b'">]>\n'
              b'<plist version="1.0"><dict><key>Label</key><string>' + sa.LABEL.encode() +
              b"</string><key>" + sa.PLIST_MARK.encode() + b"</key><true/></dict></plist>")
    for what, body in (("another's", plistlib.dumps({"Label": sa.LABEL, "ProgramArguments": ["/x"]})),
                       ("binary", plistlib.dumps(ours, fmt=plistlib.FMT_BINARY)),
                       ("another label", plistlib.dumps({**ours, "Label": "com.example.x"})),
                       ("a DTD of its own", entity),
                       ("not a plist", b"<html>")):
        path.write_bytes(body)
        argv = [str(program), "--server"]
        assert sa.look("darwin", {}, argv=argv).why == sa.NOT_OURS, what
        assert sa.enable("darwin", {}, argv=argv).why == sa.NOT_OURS, what
        assert sa.disable("darwin", {}).why == sa.NOT_OURS, what
        assert path.read_bytes() == body, what


def test_a_copy_macos_moved_aside_is_not_offered(home):
    moved = ["/private/var/folders/x/T/AppTranslocation/0A1B/d/dopeIPTV.app/Contents/MacOS/dopeIPTV",
             "--server"]
    assert sa.enable("darwin", {}, argv=moved) == sa.Done(False, sa.TRANSLOCATED, moved[0])
    assert not (home / "Library").exists()


# -- the Run key -------------------------------------------------------------------------------

def test_the_run_key_holds_our_command_quoted_as_windows_reads_it(monkeypatch):
    monkeypatch.setattr(sa, "_is_file", lambda p: True)     # a Windows path, here
    reg = FakeRun()
    argv = ["C:\\Program Files\\dopeIPTV\\dopeiptv.exe", "--server"]
    assert sa.enable("win32", {}, registry=reg, argv=argv) == sa.Done(True)
    value = reg.values[sa.RUN_NAME]
    assert value == '"C:\\Program Files\\dopeIPTV\\dopeiptv.exe" --server'
    assert sa.split_command_line(value) == argv
    assert sa.look("win32", {}, registry=reg, argv=argv) == sa.Look(sa.RUN_KEY, True)
    reg.calls.clear()
    assert sa.disable("win32", {}, registry=reg) == sa.Done(True)
    # Read, read again just before, then deleted.
    assert reg.calls == [("get", sa.RUN_NAME), ("get", sa.RUN_NAME), ("delete", sa.RUN_NAME)]
    assert sa.RUN_NAME not in reg.values
    # A checkout: its pythonw.exe and dopeiptv.py.
    co = ["C:\\Python312\\pythonw.exe", "C:\\src\\dope IPTV\\dopeiptv.py", "--server"]
    assert sa.enable("win32", {}, registry=reg, argv=co).ok
    assert sa.read_run_value(reg.values[sa.RUN_NAME]) == sa.Entry(sa.OURS, co)
    for bad in ("C:\\50%\\dopeiptv.exe", 'C:\\a"b\\dopeiptv.exe', "dopeiptv.exe", "C:\\a\nb.exe"):
        assert sa.enable("win32", {}, registry=FakeRun(), argv=[bad, "--server"]).why == sa.BAD_PATH


@pytest.mark.parametrize("theirs", [
    '"C:\\Tools\\other.exe" --server', "C:\\Program Files\\dopeIPTV\\dopeiptv.exe",
    '"C:\\dopeIPTV\\dopeiptv.exe" --server --port 1', '"C:\\dopeIPTV\\dopeiptv.exe"',
    '"C:\\Py\\python.exe" C:\\x\\evil.py --server', "", 5, b"bytes", ["list"]])
def test_a_run_value_of_our_name_not_ours_is_never_changed(theirs):
    reg = FakeRun({sa.RUN_NAME: theirs})
    argv = ["C:\\dopeIPTV\\dopeiptv.exe", "--server"]
    assert sa.look("win32", {}, registry=reg, argv=argv).why == sa.NOT_OURS
    assert sa.enable("win32", {}, registry=reg, argv=argv).why == sa.NOT_OURS
    assert sa.disable("win32", {}, registry=reg).why == sa.NOT_OURS
    assert reg.values[sa.RUN_NAME] is theirs and not reg.changed()


def test_a_run_value_changed_between_its_reads_is_left_as_it_is():
    class Swapped(FakeRun):
        def get(self, name):
            got = super().get(name)
            self.values[name] = '"C:\\Tools\\other.exe" --server'
            return got
    reg = Swapped({sa.RUN_NAME: '"C:\\dopeIPTV\\dopeiptv.exe" --server'})
    assert sa.disable("win32", {}, registry=reg) == sa.Done(False, sa.NOT_OURS, sa.RUN_NAME)
    assert not reg.changed()


def test_a_run_key_that_cannot_be_read_is_not_ours():
    reg = FakeRun(fail=True)
    argv = ["C:\\dopeIPTV\\dopeiptv.exe", "--server"]
    assert sa.enable("win32", {}, registry=reg, argv=argv).why == sa.NOT_OURS
    assert not reg.changed()


def test_windows_command_lines_read_as_windows_reads_them():
    assert sa.split_command_line('"C:\\a b\\x.exe" --server') == ["C:\\a b\\x.exe", "--server"]
    assert sa.split_command_line("C:\\x.exe a\\\\\\\"b c") == ["C:\\x.exe", 'a\\"b', "c"]
    assert sa.split_command_line('C:\\x.exe "a b" c\\\\"d e"') == ["C:\\x.exe", "a b", "c\\d e"]
    assert sa.split_command_line('C:\\x.exe ""') == ["C:\\x.exe", ""]
    for nothing in ("", "   ", '"unclosed', '"C:\\x.exe"tail', "x" * (sa.RUN_MAX + 1), None, 5):
        assert sa.split_command_line(nothing) is None, nothing
    argv = ["C:\\Program Files\\d\\x.exe", "a b", 'q"', "t\\", "\\\\srv\\share"]
    # list2cmdline's quoting read back to the same words (no quote in the
    # program, which run_value refuses).
    value = '"' + argv[0] + '" ' + subprocess.list2cmdline(argv[1:])
    assert sa.split_command_line(value) == argv


# -- an update moves the unit along ------------------------------------------------------------

def test_an_appimage_update_moves_our_unit_onto_the_new_file(home, program, systemctl):
    old, new = program, program.with_name("dopeIPTV-1.7.1-x86_64.AppImage")
    new.write_bytes(b"#!/bin/sh\n")
    new.chmod(0o755)
    assert sa.enable("linux", {}, systemd=True, argv=[str(old), "--server"]).ok
    assert sa.keep_up(new, old, {}, systemd=True)
    unit = sa.unit_path({})
    assert sa.read_unit(unit.read_bytes()).argv == [str(new), "--server"]
    assert systemctl()[-1] == "--user daemon-reload"
    assert f"--user enable {sa.UNIT}" not in systemctl()[2:], "moved, not enabled again"
    # The same file again: nothing.
    assert not sa.keep_up(new, old, {}, systemd=True)
    # A unit that starts a file merely missing now - on a drive not mounted -
    # stays: only exactly the file the update replaced is followed.
    gone = program.with_name("dopeIPTV-1.6.0-x86_64.AppImage")
    unit.write_text(sa.unit_text([str(gone), "--server"]))
    body = unit.read_bytes()
    assert not sa.keep_up(new, old, {}, systemd=True)
    assert unit.read_bytes() == body
    assert not sa.keep_up(new, None, {}, systemd=True)
    unit.write_text(sa.unit_text(["/media/usb/dopeIPTV.AppImage", "--server"]))
    assert not sa.keep_up(new, Path("/media/usb/other.AppImage"), {}, systemd=True)


def test_an_update_leaves_any_other_unit_where_it_is(tmp_path, home, program, systemctl):
    new = program.with_name("dopeIPTV-1.7.1-x86_64.AppImage")
    new.write_bytes(b"#!/bin/sh\n")
    new.chmod(0o755)
    chosen = program.with_name("mine.AppImage")
    chosen.write_bytes(b"#!/bin/sh\n")
    chosen.chmod(0o755)
    unit = sa.unit_path({})
    # A file the person chose that is still there stays.
    assert sa.enable("linux", {}, systemd=True, argv=[str(chosen), "--server"]).ok
    body = unit.read_bytes()
    assert not sa.keep_up(new, program, {}, systemd=True) and unit.read_bytes() == body
    # Not ours: never touched.
    unit.write_text("[Unit]\nDescription=mine\n[Service]\nExecStart=" + str(program) + "\n")
    body = unit.read_bytes()
    assert not sa.keep_up(new, program, {}, systemd=True) and unit.read_bytes() == body
    # A new file another account could change: not moved onto.
    unit.write_text(sa.unit_text([str(program), "--server"]))
    new.chmod(0o777)
    assert not sa.keep_up(new, program, {}, systemd=True)
    assert sa.read_unit(unit.read_bytes()).argv == [str(program), "--server"]
    # Elsewhere than systemd, and in the Flatpak: nothing.
    new.chmod(0o755)
    assert not sa.keep_up(new, program, {}, systemd=False)
    assert not sa.keep_up(new, program, {"FLATPAK_ID": "x"}, systemd=True)
    # Never raises: a unit folder that cannot be read is no reason to fail.
    unit.unlink()
    unit.parent.chmod(0o000)
    try:
        assert sa.keep_up(new, program, {}, systemd=True) is False
    finally:
        unit.parent.chmod(0o755)


# -- what the portal said: this computer's alone -----------------------------------------------

def test_what_the_portal_said_is_never_synced_nor_in_a_backup():
    assert sa.KEY == "nerd_server_autostart"
    assert sa.KEY in sync.SETTINGS_DENY, "by its name, not the nerd_ prefix alone"
    assert not sync.syncable(sa.KEY)
    assert backup.left_out(sa.KEY)
    assert not backup.covered("main", sa.KEY)


# -- the review's second round ------------------------------------------------------------------

@pytest.mark.parametrize("prog", [
    "C:\\Python312\\python3.exe",
    "C:\\Python312\\python3.12.exe",
    "C:\\dopeIPTV\\dopeiptv.cmd",
    "C:\\dopeIPTV\\dopeIPTV-1.7.0.exe",
])
def test_a_run_value_it_would_not_know_again_is_never_written(prog):
    """What it writes must read back as ours, or it could never change or
    remove it: a program read_run_value does not know is not offered."""
    argv = [prog, "C:\\src\\dopeiptv.py", "--server"] if "python" in prog else [prog, "--server"]
    reg = FakeRun()
    assert sa.enable("win32", {}, registry=reg, argv=argv) == sa.Done(False, sa.NO_PROGRAM, prog)
    assert not reg.changed()
    assert sa.look("win32", {}, registry=reg, argv=argv).why == sa.NO_PROGRAM
    # The ones it knows still are.
    for ok in (["C:\\dopeIPTV\\dopeiptv.exe", "--server"],
               ["C:\\Python312\\pythonw.exe", "C:\\src\\dopeiptv.py", "--server"]):
        assert sa.read_run_value(sa.run_value(ok)).state == sa.OURS
        assert sa.enable("win32", {}, registry=FakeRun(), argv=ok).ok


def test_a_unit_is_read_line_by_line_as_systemd_reads_it():
    body = sa.unit_text(["/opt/dopeIPTV.AppImage", "--server"])
    assert sa.read_unit(body.encode()).state == sa.OURS
    # Python's splitlines would see the mark on a line of its own; systemd
    # reads one line - not ours.
    for sep in ("\u2028", "\u0085", "\x0b", "\x0c", "\x1c", "\r"):
        crafted = body.replace("\n" + sa.UNIT_MARK, sep + sa.UNIT_MARK)
        assert sa.read_unit(crafted.encode()).state == sa.NOT_OURS, repr(sep)
    assert sa.read_unit(body.replace("\n", "\r\n").encode()).state == sa.NOT_OURS
    assert sa.read_unit(body.replace("Description=dopeIPTV server",
                                     "Description=x\\").encode()).state == sa.NOT_OURS
    assert sa.read_unit((body + "\x00").encode()).state == sa.NOT_OURS


@pytest.mark.parametrize("odd", ["\u2028", "\u0085", "\u00a0", "\u200b", "\ufeff", "\udce9"])
def test_a_path_with_an_invisible_or_undecodable_character_is_refused(odd):
    path = f"/home/me/Apps{odd}/dopeIPTV.AppImage"
    with pytest.raises(sa.BadPath):
        sa.unit_text([path, "--server"])
    with pytest.raises(sa.BadPath):
        sa.plist_bytes([path, "--server"])
    with pytest.raises(sa.BadPath):
        sa.run_value([f"C:\\Apps{odd}\\dopeiptv.exe", "--server"])


def test_a_path_that_is_not_utf_8_is_a_bad_path_never_an_exception(tmp_path, home, systemctl):
    folder = tmp_path / "caf\udce9"          # b"caf\xe9": a name that is not UTF-8
    folder.mkdir(mode=0o755)
    prog = folder / "dopeIPTV.AppImage"
    prog.write_bytes(b"#!/bin/sh\n")
    prog.chmod(0o755)
    argv = [str(prog), "--server"]
    for platform in ("linux", "darwin"):
        assert sa.enable(platform, {}, systemd=True, argv=argv) == sa.Done(False, sa.BAD_PATH, str(prog))
        assert sa.look(platform, {}, systemd=True, argv=argv).why == sa.BAD_PATH
    assert not sa.unit_path({}).exists() and not sa.agent_path().exists()
    assert systemctl() == []


def test_on_only_while_the_unit_is_enabled_and_its_program_is_there(home, program, systemctl):
    argv = [str(program), "--server"]
    unit = sa.unit_path({})
    unit.parent.mkdir(parents=True)
    unit.write_text(sa.unit_text(argv))          # there, never enabled
    looked = sa.look("linux", {}, systemd=True, argv=argv)
    assert (looked.on, looked.idle, looked.other) == (False, True, str(program))
    assert f"--user is-enabled {sa.UNIT}" in systemctl(every=True)
    assert sa.enable("linux", {}, systemd=True, argv=argv).ok
    assert sa.look("linux", {}, systemd=True, argv=argv) == \
        sa.Look(sa.SYSTEMD, True, when=sa.look("linux", {}, systemd=True, argv=argv).when)
    # Enabled, its program gone: starts nothing.
    gone = program.with_name("gone.AppImage")
    unit.write_text(sa.unit_text([str(gone), "--server"]))
    looked = sa.look("linux", {}, systemd=True, argv=argv)
    assert (looked.on, looked.idle, looked.other) == (False, True, str(gone))
    # Enabled, another copy that is there: on, and said.
    other = program.with_name("dopeIPTV-1.6.0-x86_64.AppImage")
    other.write_bytes(b"#!/bin/sh\n")
    other.chmod(0o755)
    unit.write_text(sa.unit_text([str(other), "--server"]))
    looked = sa.look("linux", {}, systemd=True, argv=argv)
    assert (looked.on, looked.idle, looked.other) == (True, False, str(other))
    # A LaunchAgent or a Run value whose program is gone starts nothing either.
    sa.agent_path().parent.mkdir(parents=True)
    sa.agent_path().write_bytes(sa.plist_bytes([str(gone), "--server"]))
    assert not sa.look("darwin", {}, argv=argv).on


def test_a_failed_re_enable_puts_the_working_unit_back(home, program, systemctl, monkeypatch):
    argv = [str(program), "--server"]
    assert sa.enable("linux", {}, systemd=True, argv=argv).ok
    unit = sa.unit_path({})
    working = unit.read_bytes()
    other = program.with_name("dopeIPTV-1.7.1-x86_64.AppImage")
    other.write_bytes(b"#!/bin/sh\n")
    other.chmod(0o755)
    monkeypatch.setenv("FAKE_SYSTEMCTL_FAIL", "enable")
    done = sa.enable("linux", {}, systemd=True, argv=[str(other), "--server"])
    assert not done.ok and done.why == sa.FAILED and "Access denied" in done.detail
    assert unit.read_bytes() == working, "the unit that worked is still there, as it was"
    assert systemctl()[-1] == "--user daemon-reload"


def _checkout(tmp_path: Path) -> list[str]:
    co = tmp_path / "co"
    (co / "dopeiptv" / "core").mkdir(parents=True)
    (co / "dopeiptv.py").write_text("")
    (co / "dopeiptv" / "__init__.py").write_text("")
    (co / "dopeiptv" / "core" / "x.py").write_text("")
    for p in (co, co / "dopeiptv", co / "dopeiptv" / "core"):
        p.chmod(0o755)
    for p in (co / "dopeiptv.py", co / "dopeiptv" / "__init__.py", co / "dopeiptv" / "core" / "x.py"):
        p.chmod(0o644)
    tmp_path.chmod(0o755)
    return ["/usr/bin/python3", str(co / "dopeiptv.py"), "--server"]


def test_a_checkout_s_whole_package_is_judged(tmp_path, monkeypatch):
    monkeypatch.setattr(sa, "_group_others", lambda gid: True)
    argv = _checkout(tmp_path)
    pkg = Path(argv[1]).parent / "dopeiptv"
    assert sa.untrusted(argv, "linux") == ""
    deep = pkg / "core" / "x.py"
    deep.chmod(0o666)
    assert sa.untrusted(argv, "linux") == str(deep)
    deep.chmod(0o664)
    assert sa.untrusted(argv, "linux") == str(deep), "its group has another account in it"
    monkeypatch.setattr(sa, "_group_others", lambda gid: False)
    assert sa.untrusted(argv, "linux") == "", "a group of this user's alone"
    monkeypatch.setattr(sa, "_group_others", lambda gid: True)
    deep.chmod(0o644)
    (pkg / "core").chmod(0o777)
    assert sa.untrusted(argv, "linux") == str(pkg / "core")
    (pkg / "core").chmod(0o755)
    cache = pkg / "core" / "__pycache__"
    cache.mkdir(mode=0o755)
    (cache / "x.cpython-313.pyc").write_bytes(b"")
    (cache / "x.cpython-313.pyc").chmod(0o646)
    assert sa.untrusted(argv, "linux") == str(cache / "x.cpython-313.pyc")
    (cache / "x.cpython-313.pyc").chmod(0o644)
    (pkg / "core" / "y.py").symlink_to("/tmp/elsewhere.py")
    assert sa.untrusted(argv, "linux") == str(pkg / "core" / "y.py"), "a link inside is refused"
    (pkg / "core" / "y.py").unlink()
    assert sa.untrusted(argv, "linux") == ""
    monkeypatch.setattr(sa, "WALK_MAX", 2)
    assert sa.untrusted(argv, "linux") == str(pkg), "too large to walk: refused"


def test_a_symlinked_unit_folder_is_judged_where_it_leads(tmp_path, home, program, systemctl):
    dotfiles = tmp_path / "dotfiles" / "systemd-user"
    dotfiles.mkdir(parents=True)
    for p in (tmp_path / "dotfiles", dotfiles):
        p.chmod(0o755)
    (home / ".config" / "systemd").mkdir(parents=True)
    (home / ".config" / "systemd" / "user").symlink_to(dotfiles)
    argv = [str(program), "--server"]
    assert sa.enable("linux", {}, systemd=True, argv=argv) == sa.Done(True)
    assert (dotfiles / sa.UNIT).read_text() == sa.unit_text(argv)
    assert sa.look("linux", {}, systemd=True, argv=argv).on
    assert sa.disable("linux", {}, systemd=True) == sa.Done(True)
    assert not (dotfiles / sa.UNIT).exists()
    # Where it leads another account could change: refused, that folder named.
    dotfiles.chmod(0o777)
    try:
        done = sa.enable("linux", {}, systemd=True, argv=argv)
        assert done == sa.Done(False, sa.NOT_TRUSTED, str(dotfiles))
    finally:
        dotfiles.chmod(0o755)


def test_an_update_s_reload_is_short(home, program, systemctl):
    old, new = program, program.with_name("dopeIPTV-1.7.1-x86_64.AppImage")
    new.write_bytes(b"#!/bin/sh\n")
    new.chmod(0o755)
    assert sa.enable("linux", {}, systemd=True, argv=[str(old), "--server"]).ok
    seen: list = []

    def runner(argv, **kw):
        seen.append((argv[1:], kw.get("timeout")))
        return subprocess.CompletedProcess(argv, 0, b"", b"")
    assert sa.keep_up(new, old, {}, systemd=True, runner=runner)
    assert seen == [(["--user", "daemon-reload"], sa.RELOAD_S)] and sa.RELOAD_S <= 5


@pytest.mark.parametrize("added", [
    "ExecStart=/home/me/.local/bin/other\n",
    "ExecStartPre=/home/me/.local/bin/other\n",
    "ExecStartPost=/home/me/.local/bin/other\n",
    "ExecStart = /home/me/.local/bin/other\n",
    "Environment=LD_PRELOAD=/home/me/x.so\n",
    "ExecCondition=/home/me/.local/bin/other\n",
])
def test_a_unit_of_ours_that_runs_more_is_not_on(home, program, systemctl, added):
    """A marked unit with another ExecStart*, an ExecStartPre= or -Post= -
    any line dopeIPTV does not write - read as starting this copy, while
    systemd would run more: it is not on, it is said, and it is still
    ours to take away."""
    argv = [str(program), "--server"]
    assert sa.enable("linux", {}, systemd=True, argv=argv).ok
    unit = sa.unit_path({})
    unit.write_text(sa.unit_text(argv).replace("Restart=on-failure\n", added + "Restart=on-failure\n"))
    assert sa.read_unit(unit.read_bytes()) == sa.Entry(sa.OURS, [], more=sa.UNIT)
    looked = sa.look("linux", {}, systemd=True, argv=argv)
    # Enabled: it still starts with the computer, with more - never on.
    assert (looked.on, looked.more, looked.idle, looked.other) == (False, str(unit), False, "")
    Path(os.environ["FAKE_SYSTEMCTL_STATE"]).unlink()
    looked = sa.look("linux", {}, systemd=True, argv=argv)
    assert (looked.on, looked.more, looked.idle) == (False, str(unit), True)
    assert sa.disable("linux", {}, systemd=True).ok and not unit.exists()


@pytest.mark.parametrize("beside", sa.BESIDE)
def test_a_folder_beside_our_unit_that_adds_to_it_is_said(home, program, systemctl, beside):
    """A drop-in folder beside the unit - its own, dopeiptv-.service.d's,
    service.d's - or one of units it pulls in: systemd runs more with it."""
    argv = [str(program), "--server"]
    assert sa.enable("linux", {}, systemd=True, argv=argv).ok
    unit = sa.unit_path({})
    folder = unit.parent / beside
    folder.mkdir()
    (folder / "x.conf").write_text("[Service]\nExecStartPre=/home/me/other\n")
    looked = sa.look("linux", {}, systemd=True, argv=argv)
    assert (looked.on, looked.more) == (False, str(folder))
    # Written again by the switch: the unit is, the folder - not ours - stays.
    assert sa.enable("linux", {}, systemd=True, argv=argv).ok
    assert sa.look("linux", {}, systemd=True, argv=argv).more == str(folder)
    assert folder.is_dir()
    assert sa.disable("linux", {}, systemd=True).ok and not unit.exists()
    assert (folder / "x.conf").exists()
    # Nothing beside it, the unit as written: on.
    shutil.rmtree(folder)
    assert sa.enable("linux", {}, systemd=True, argv=argv).ok
    looked = sa.look("linux", {}, systemd=True, argv=argv)
    assert looked.on and not looked.more



def test_every_entry_of_a_checkout_s_package_is_counted_and_any_link_refused(tmp_path, monkeypatch):
    """WALK_MAX counts every entry, not only folders and code files, and a
    link inside the package is refused whatever it points at - a language's
    file, a picture -, as is a file of any kind another account could
    change."""
    monkeypatch.setattr(sa, "_group_others", lambda gid: True)
    argv = _checkout(tmp_path)
    pkg = Path(argv[1]).parent / "dopeiptv"
    assert sa.untrusted(argv, "linux") == ""
    words = pkg / "locale"
    words.mkdir(mode=0o755)
    words.chmod(0o755)
    (words / "sv.json").symlink_to("/tmp/elsewhere.json")
    assert sa.untrusted(argv, "linux") == str(words / "sv.json")
    (words / "sv.json").unlink()
    (words / "sv.json").write_text("{}")
    (words / "sv.json").chmod(0o666)
    assert sa.untrusted(argv, "linux") == str(words / "sv.json")
    (words / "sv.json").chmod(0o644)
    assert sa.untrusted(argv, "linux") == ""
    for i in range(3):
        (words / f"x{i}.json").write_text("{}")
        (words / f"x{i}.json").chmod(0o644)
    # core, __init__.py, locale, core/x.py, locale/*.json: eight entries.
    monkeypatch.setattr(sa, "WALK_MAX", 7)
    assert sa.untrusted(argv, "linux") == str(pkg), "every entry counted"
    monkeypatch.setattr(sa, "WALK_MAX", 8)
    assert sa.untrusted(argv, "linux") == ""


def test_an_entry_gone_since_its_folder_was_listed_is_gone_not_refused(tmp_path, monkeypatch):
    """Python writes ``x.cpython-313.pyc.<n>`` and renames it while a module
    imports: a file listed and gone before its look - or a folder gone
    before it is read - is skipped, not a false "not trusted"; any other
    error on the look is still a refusal, and the package itself gone too."""
    argv = _checkout(tmp_path)
    pkg = Path(argv[1]).parent / "dopeiptv"
    cache = pkg / "core" / "__pycache__"
    cache.mkdir(mode=0o755)
    cache.chmod(0o755)
    temp = cache / "x.cpython-313.pyc.140234"
    temp.write_text("")
    temp.chmod(0o644)
    gone = cache / "y"
    gone.mkdir(mode=0o755)
    gone.chmod(0o755)
    real_lstat, real_scandir = os.lstat, os.scandir
    fail: dict[str, type[OSError]] = {str(temp): FileNotFoundError}

    def lstat(path, *a, **k):
        if os.fspath(path) in fail:
            raise fail[os.fspath(path)](2, "gone", os.fspath(path))
        return real_lstat(path, *a, **k)

    def scandir(path="."):
        if os.fspath(path) == str(gone):
            raise FileNotFoundError(2, "gone", os.fspath(path))
        return real_scandir(path)

    monkeypatch.setattr(sa.os, "lstat", lstat)
    monkeypatch.setattr(os, "scandir", scandir)
    assert sa.untrusted(argv, "linux") == ""
    fail[str(temp)] = PermissionError
    assert sa.untrusted(argv, "linux") == str(temp)
    fail.clear()
    fail[str(pkg)] = FileNotFoundError
    assert sa.untrusted(argv, "linux") == str(pkg)
