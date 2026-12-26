"""Programs started on Windows by their whole path (CORE-21): a bare
"ipconfig" or "powershell" is looked for in the app's folder and the
current one before System32, and shutil.which (Python 3.11) puts the
current folder first too - a folder the person opened a file from could
hold an ffmpeg.exe, an mpv.exe or a powershell.exe of its own. System
tools by their path under %SystemRoot%\\System32, ffmpeg and mpv only from
the PATH's own folders; the installer's PowerShell from $SYSDIR."""
from __future__ import annotations

import os
import re
import sys

import pytest

from dopeiptv.core import nerd, player_exec

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_a_system_tool_is_named_by_its_path_under_system32(monkeypatch):
    monkeypatch.setenv("SystemRoot", "D:\\Win")
    assert player_exec.system_program("ipconfig.exe") == "D:\\Win\\System32\\ipconfig.exe"
    assert player_exec.system_program("WindowsPowerShell", "v1.0", "powershell.exe") == \
        "D:\\Win\\System32\\WindowsPowerShell\\v1.0\\powershell.exe"
    monkeypatch.delenv("SystemRoot")
    monkeypatch.delenv("windir", raising=False)
    assert player_exec.system_program("ipconfig.exe") == "C:\\Windows\\System32\\ipconfig.exe"


def test_ipconfig_is_run_by_its_path(monkeypatch):
    calls = []
    monkeypatch.setenv("SystemRoot", "C:\\Windows")
    monkeypatch.setattr(nerd.sys, "platform", "win32")
    monkeypatch.setattr(nerd, "_tunnels_seen", (-1e9, []))
    monkeypatch.setattr(nerd, "_run", lambda cmd: calls.append(cmd) or "")
    nerd.active_tunnels()
    assert calls == [["C:\\Windows\\System32\\ipconfig.exe"]]


@pytest.mark.skipif(os.name != "posix", reason="the folders are made with POSIX paths")
def test_ffmpeg_and_mpv_never_come_from_the_current_folder(monkeypatch, tmp_path):
    here = tmp_path / "Downloads"
    on_path = tmp_path / "bin"
    for folder in (here, on_path):
        folder.mkdir()
    (here / "ffmpeg.exe").write_bytes(b"planted")
    (here / "mpv.exe").write_bytes(b"planted")
    (on_path / "mpv.bat").write_bytes(b"@echo a batch file")
    monkeypatch.chdir(here)
    monkeypatch.setattr(player_exec.sys, "platform", "win32")
    monkeypatch.setenv("PATH", os.pathsep.join(["", ".", "Downloads", str(on_path)]))
    assert player_exec.find_program("ffmpeg") is None
    assert player_exec.find_program("mpv") is None, "nor a batch file cmd.exe would read again"
    (on_path / "ffmpeg.exe").write_bytes(b"real")
    assert player_exec.find_program("ffmpeg") == str(on_path / "ffmpeg.exe")
    assert player_exec.find_program("ffmpeg.exe") == str(on_path / "ffmpeg.exe")
    from dopeiptv.core.recording import RecordingManager
    monkeypatch.setenv("DOPE_WITHOUT_MPV", "0")           # asked for by name
    assert RecordingManager.ffmpeg() == str(on_path / "ffmpeg.exe")
    assert player_exec.find_player_executable("mpv") is None


@pytest.mark.skipif(os.name != "posix", reason="the folders are made with POSIX paths")
@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_an_ffmpeg_asked_for_is_looked_for_where_only_its_owner_puts_one(monkeypatch, tmp_path, platform):
    """providers/cast_bridge.py had a lookup of its own from before
    find_program and mac_program: the current folder's and a batch file on
    Windows, a folder others may write to on a Mac. The frames and pictures
    of the lists run the same one."""
    from dopeiptv.core.recording import RecordingManager
    here, on_path, brew = (tmp_path / n for n in ("Downloads", "bin", "brew"))
    ext = ".exe" if platform == "win32" else ""
    for folder in (here, on_path, brew):
        folder.mkdir()
    for folder in (here, brew):
        for name in ("ffmpeg", "ffprobe"):
            (folder / (name + ext)).write_bytes(b"planted")
            (folder / (name + ext)).chmod(0o755)
    (on_path / "ffmpeg.bat").write_bytes(b"@echo a batch file")
    (on_path / "ffmpeg.bat").chmod(0o755)
    brew.chmod(0o777)
    monkeypatch.chdir(here)
    monkeypatch.setattr(player_exec.sys, "platform", platform)
    monkeypatch.setattr(player_exec, "MAC_FOLDERS", (str(brew),))
    # What Windows' own lookup, and shutil.which there, would find.
    monkeypatch.setattr("shutil.which", lambda name, *a, **k: (
        str(here / (name + ext)) if platform == "win32" else None))
    monkeypatch.setenv("PATH", os.pathsep.join(["", ".", str(on_path)]))

    monkeypatch.setenv("DOPE_WITHOUT_MPV", "0")

    def found() -> tuple:
        return player_exec.bundled_or_system("ffmpeg"), player_exec.bundled_or_system("ffprobe") or ""

    assert found() == (None, "")
    good = on_path if platform == "win32" else brew
    brew.chmod(0o755)
    for name in ("ffmpeg", "ffprobe"):
        (good / (name + ext)).write_bytes(b"real")
        (good / (name + ext)).chmod(0o755)
    assert found() == (str(good / ("ffmpeg" + ext)), str(good / ("ffprobe" + ext)))
    assert found()[0] == RecordingManager.ffmpeg()
    monkeypatch.delenv("DOPE_WITHOUT_MPV")
    assert RecordingManager.ffmpeg() is None            # the app starts none unless asked for by name


def test_ffmpeg_and_ffprobe_are_looked_for_in_one_place():
    root = os.path.dirname(player_exec.__file__) + "/.."
    for folder, _dirs, names in os.walk(root):
        for name in names:
            if name.endswith(".py"):
                with open(os.path.join(folder, name), encoding="utf-8") as f:
                    assert not re.search(r"""which\(\s*["'](ffmpeg|ffprobe|mpv)""", f.read()), name


def test_the_installer_starts_powershell_by_its_path():
    with open(os.path.join(_REPO_ROOT, "packaging", "windows", "dopeiptv.nsi"),
              encoding="utf-8") as fh:
        text = fh.read()
    runs = [line for line in text.splitlines() if "nsExec::" in line and "powershell" in line.lower()]
    assert runs, "the installer still closes a running copy"
    for line in runs:
        assert '`"$SYSDIR\\WindowsPowerShell\\v1.0\\powershell.exe" ' in line, line


@pytest.mark.skipif(sys.platform == "win32", reason="the code is read, not run")
def test_the_app_names_no_windows_tool_bare():
    """ipconfig and powershell by their paths wherever the app starts them."""
    import re
    bare = re.compile(r"""\[\s*["'](?:ipconfig|powershell)(?:\.exe)?["']""", re.IGNORECASE)
    found = []
    for folder, _dirs, files in os.walk(os.path.join(_REPO_ROOT, "dopeiptv")):
        for name in files:
            if name.endswith(".py"):
                path = os.path.join(folder, name)
                with open(path, encoding="utf-8") as fh:
                    if bare.search(fh.read()):
                        found.append(os.path.relpath(path, _REPO_ROOT))
    assert found == []


def test_the_installer_finds_a_running_copy_and_never_skips_a_file():
    """A dopeIPTV left open stopped the installer on dopeiptv.exe: its look
    for one read Get-Process's Path, which the installer's 32-bit PowerShell
    never has for the 64-bit app - nothing was found, nothing closed - and
    Ignore then left an old dopeiptv.exe beside new files."""
    import re
    folder = os.path.join(_REPO_ROOT, "packaging", "windows")
    with open(os.path.join(folder, "dopeiptv.nsi"), encoding="utf-8") as fh:
        nsi = fh.read()
    with open(os.path.join(folder, "running.ps1"), "rb") as fh:
        ps = fh.read()
    with open(os.path.join(folder, "close_first.nsh"), "rb") as fh:
        words = fh.read().decode("utf-8")
    assert "AllowSkipFiles off" in nsi
    assert ".Path -like" not in nsi and "Get-Process dopeiptv" not in nsi
    assert '!include /CHARSET=UTF8 "close_first.nsh"' in nsi
    # By hand, update, silent install and uninstall all go through it.
    assert "MUI_PAGE_CUSTOMFUNCTION_LEAVE CloseBeforeInstalling" in nsi
    assert nsi.count("Call DopeRunning") >= 3 and "Call un.DopeRunning" in nsi
    # Read as Windows PowerShell reads a file with no BOM: plain ASCII.
    ps.decode("ascii")
    text = ps.decode("ascii")
    assert "Win32_Process" in text and "ExecutablePath" in text
    assert ".Path" not in text.replace("ExecutablePath", "")
    for mode in ("'gentle'", "'now'"):
        assert mode in text
    # Every language the installer speaks says both, in its own words.
    langs = ["ENGLISH"] + [m.upper() for m in re.findall(r'!insertmacro LANG "(\w+)"', nsi)]
    assert len(langs) > 20
    for lang in langs:
        for key in ("DopeCloseFirst", "DopeStillOpen", "DopeStillHeld"):
            line = re.search(rf'LangString {key} \$\{{LANG_{lang}\}} "([^"]+)"', words)
            assert line, f"{key} in {lang}"
            assert "dopeIPTV" in line.group(1)
            if lang != "ENGLISH":
                assert line.group(1) != re.search(
                    rf'LangString {key} \$\{{LANG_ENGLISH\}} "([^"]+)"', words).group(1), lang


def test_nothing_is_removed_while_dopeiptv_exe_is_held():
    """An update stopped on "Error opening file for writing" dopeiptv.exe
    after the old version's folder had been emptied: a copy left running -
    one the installer's PowerShell could not see or end - held the file.
    Before anything is removed the installer asks Windows itself whether
    dopeiptv.exe can be written (never truncating it), waits for one that is
    ending, and on Cancel leaves the version there whole; the uninstaller
    too. An app whose own close is stuck is ended by the handle to that very
    process after its two minutes - never a tree kill, the installer being
    its child."""
    import re
    with open(os.path.join(_REPO_ROOT, "packaging", "windows", "dopeiptv.nsi"),
              encoding="utf-8") as fh:
        nsi = fh.read()
    install = nsi[nsi.index('Section "dopeIPTV"'):nsi.index("SectionEnd")]
    uninstall = nsi[nsi.index('Section "Uninstall"'):]
    # Free first, then removed - in both.
    assert install.index("Call DopeFree") < install.index('RMDir /r "$INSTDIR\\_internal"')
    assert install.index("Call DopeRunning") < install.index("Call DopeFree")
    assert uninstall.index("Call un.DopeFree") < uninstall.index('RMDir /r "$INSTDIR\\_internal"')
    assert uninstall.index("Call un.DopeFree") < uninstall.index('Delete "$INSTDIR\\${EXE}"')
    # Held: nothing further, the install or removal stops.
    for part, call, first_removal in ((install, "Call DopeFree", "RMDir /r"),
                                      (uninstall, "Call un.DopeFree", 'Delete "$SMPROGRAMS')):
        after = part[part.index(call):]
        assert re.match(r'Call (un\.)?DopeFree\s+\$\{If\} \$R9 == "held"', after)
        assert after.index("Abort") < after.index(first_removal)
    free = nsi[nsi.index("!macro DOPE_FREE"):nsi.index("!macroend", nsi.index("!macro DOPE_FREE"))]
    assert 'FileOpen $R6 "$INSTDIR\\${EXE}" a' in free           # read and write, nothing truncated
    assert not re.search(r'FileOpen \$\w+ "\$INSTDIR\\\$\{EXE\}" w', nsi)
    assert "IfFileExists" in free and "$(DopeStillHeld)" in free and "/SD IDCANCEL" in free
    assert "!insertmacro DOPE_FREE \"\"" in nsi and "!insertmacro DOPE_FREE \"un.\"" in nsi
    # A stuck app: ended by its handle (WAIT_TIMEOUT 258), no taskkill /T.
    assert "TerminateProcess(p r2" in install and "$3 = 258" in install
    assert "0x00100001" in install
    assert "/T" not in nsi.replace("/T=", "")
    # Cancelled during the app's update: the version there opened again.
    held = install[install.index('${If} $R9 == "held"'):install.index("Abort", install.index('${If} $R9 == "held"'))]
    assert "/relaunch" in held and "Exec '\"$INSTDIR\\${EXE}\"'" in held
