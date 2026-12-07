"""Where the app keeps what it keeps, asked in one place (core/app_folders.py):
outside a demo exactly what each place asked before; while a demo runs
(core/demo_folder.ACTIVE) the demo folder's own part, on every system - the
main settings an INI file there, never the system's own (a plist on macOS,
the registry on Windows). And the code base asks nowhere else."""
from __future__ import annotations

import ast
import logging
import os
import sys
from pathlib import Path

import pytest

from dopeiptv import APP_NAME, ORG
from dopeiptv.core import app_folders, demo_folder, player_exec
from dopeiptv.core.log import log

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "dopeiptv"


class _Said(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())


@pytest.fixture
def no_demo(monkeypatch):
    monkeypatch.setattr(demo_folder, "ACTIVE", None)


@pytest.fixture
def demo(tmp_path, monkeypatch):
    f = demo_folder.make(str(tmp_path / "d"))
    demo_folder.point(f, {})            # its parts made, nothing else changed
    monkeypatch.setattr(demo_folder, "ACTIVE", f)
    monkeypatch.setattr(app_folders, "_said", set())
    return f


# -- outside a demo: as before, byte for byte -----------------------------------------------

def test_the_main_settings_and_the_cache_are_qt_s_own(no_demo):
    from PyQt6.QtCore import QSettings, QStandardPaths
    s = app_folders.main_settings()
    old = QSettings(ORG, ORG)
    assert s.format() == old.format() == QSettings.Format.NativeFormat
    assert s.fileName() == old.fileName()
    assert app_folders.cache() == QStandardPaths.writableLocation(
        QStandardPaths.StandardLocation.CacheLocation)


def _old_log_dir() -> str:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        return os.path.join(base, "dopeiptv", "logs")
    if sys.platform == "darwin":
        return os.path.expanduser("~/Library/Logs/dopeIPTV")
    state = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    return os.path.join(state, "dopeiptv", "logs")


def _old_data_dir() -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")) / "dopeiptv"
    if sys.platform == "darwin":
        return Path(os.path.expanduser("~/Library/Application Support/dopeIPTV"))
    return Path(os.environ.get("XDG_DATA_HOME")
                or os.path.expanduser("~/.local/share")) / "dopeiptv"


@pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
@pytest.mark.parametrize("env", [{}, {"XDG_STATE_HOME": "/s", "XDG_DATA_HOME": "/d/",
                                      "LOCALAPPDATA": "C:\\Users\\me\\AppData\\Local"}])
def test_the_logs_and_the_data_are_each_system_s_own(no_demo, monkeypatch, platform, env):
    from dopeiptv.core import log, ytdlp
    for k in ("XDG_STATE_HOME", "XDG_DATA_HOME", "LOCALAPPDATA"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(sys, "platform", platform)
    old_logs, old_data = _old_log_dir(), _old_data_dir()
    assert app_folders.logs() == log.log_dir() == old_logs
    assert app_folders.data() == ytdlp.data_dir() == old_data
    assert type(ytdlp.data_dir()) is type(old_data)


@pytest.mark.skipif(os.name != "posix", reason="this user's own folder")
def test_the_runtime_folder_is_linux_s_own_and_this_user_s(no_demo, tmp_path, monkeypatch):
    run = tmp_path / "run"
    run.mkdir(mode=0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(run))
    monkeypatch.setattr(sys, "platform", "linux")
    assert app_folders.runtime() == player_exec.private_folder() == str(run)
    os.chmod(run, 0o755)
    assert app_folders.runtime() is None, "another account may enter it"
    os.chmod(run, 0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", "relative/run")
    assert app_folders.runtime() is None
    afile = tmp_path / "file"
    afile.write_text("")
    os.chmod(afile, 0o600)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(afile))
    assert app_folders.runtime() is None, "a file is no folder"
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(run))
    for other in ("darwin", "win32"):
        monkeypatch.setattr(sys, "platform", other)
        assert app_folders.runtime() is None, "the temporary folder elsewhere"


def test_the_recordings_default(no_demo, monkeypatch, tmp_path):
    from dopeiptv.core.recording import FOLDER_ENV
    monkeypatch.delenv(FOLDER_ENV, raising=False)
    assert app_folders.recordings() == os.path.join(os.path.expanduser("~"), "Videos",
                                                    "dopeIPTV")
    monkeypatch.setenv(FOLDER_ENV, str(tmp_path / "rec"))
    assert app_folders.recordings() == str(tmp_path / "rec")
    monkeypatch.setenv(FOLDER_ENV, "relative")
    assert app_folders.recordings().endswith(os.path.join("Videos", "dopeIPTV"))


def test_the_window_s_caches_follow_it(no_demo, monkeypatch, tmp_path):
    """Every place that keeps something in the cache asks app_folders - so a
    demo's never lands in this computer's own."""
    cache = str(tmp_path / "c")
    monkeypatch.setattr(app_folders, "cache", lambda: cache)
    from dopeiptv import headless
    from dopeiptv.core import workers
    from dopeiptv.core.recording import RecordingManager
    from dopeiptv.media import dvr_player
    from dopeiptv.providers import epg
    assert str(epg._epg_cache_dir()) == cache
    assert str(workers.default_image_cache_dir()) == os.path.join(cache, "images")
    assert str(headless.dvr_base()) == os.path.join(cache, "dvr")
    assert str(dvr_player.dvr_base()).startswith(cache)
    assert RecordingManager.comskip_folder().startswith(cache)
    monkeypatch.setattr(app_folders, "cache", lambda: "")
    assert str(epg._epg_cache_dir()) == str(Path.home() / ".cache" / "dopeiptv"), \
        "each place keeps its own fallback"


# -- in a demo: the demo's own parts, on every system -----------------------------------------

@pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
def test_in_a_demo_every_answer_is_the_demo_s_own(demo, monkeypatch, platform):
    from PyQt6.QtCore import QSettings
    monkeypatch.setattr(sys, "platform", platform)
    s = app_folders.main_settings()
    assert s.format() == QSettings.Format.IniFormat, "never a plist or the registry"
    assert (s.organizationName(), s.applicationName()) == (ORG, ORG)
    assert s.fileName().endswith(os.path.join(ORG, "dopeiptv.ini"))
    assert app_folders.cache() == os.path.join(demo.path, "cache", ORG, APP_NAME)
    assert app_folders.logs() == os.path.join(demo.path, "state", "dopeiptv", "logs")
    assert app_folders.data() == Path(demo.path) / "data" / "dopeiptv"
    assert app_folders.recordings() == demo.recordings
    if os.name == "posix":
        assert app_folders.runtime() == os.path.join(demo.path, "runtime")
    from dopeiptv.core import log, ytdlp
    assert log.log_dir().startswith(demo.path) and str(ytdlp.data_dir()).startswith(demo.path)


@pytest.mark.skipif(os.name != "posix", reason="modes and links")
@pytest.mark.parametrize("spoil", ["open", "link"])
def test_a_demo_s_runtime_folder_not_its_own_hands_nothing_anywhere(demo, monkeypatch,
                                                                    tmp_path, spoil):
    """The review's finding: no quiet fall back to the system's temporary
    folder - the handoff refused, said once, nothing made outside the demo."""
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(tmp))
    run = Path(demo.path) / "runtime"
    if spoil == "open":
        os.chmod(run, 0o755)
    else:
        run.rmdir()
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir(mode=0o700)
        run.symlink_to(elsewhere)
    said = _Said()
    log.addHandler(said)
    try:
        with pytest.raises(app_folders.Refused):
            app_folders.runtime()
        assert player_exec.private_file("#EXTM3U\nhttp://x/y\n", "t-", ".m3u") == ""
        assert player_exec.private_file("#EXTM3U\nhttp://x/y\n", "t-", ".m3u") == ""
    finally:
        log.removeHandler(said)
    assert not list(tmp.iterdir()), "nothing in the temporary folder"
    if spoil == "link":
        assert not list((tmp_path / "elsewhere").iterdir())
    assert len([m for m in said.lines if "runtime folder" in m]) == 1, said.lines


def test_a_demo_s_runtime_folder_of_its_own_holds_the_handoff(demo, monkeypatch, tmp_path):
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(tmp))
    path = player_exec.private_file("#EXTM3U\nhttp://x/y\n", "t-", ".m3u", keep=0.5)
    assert path and os.path.dirname(path) == os.path.join(demo.path, "runtime")
    assert not list(tmp.iterdir())
    player_exec.drop_file(path)


def test_nothing_is_kept_between_answers(demo, monkeypatch):
    """It caches nothing: the demo gone, the next answer is this computer's."""
    inside = app_folders.cache()
    monkeypatch.setattr(demo_folder, "ACTIVE", None)
    assert app_folders.cache() != inside


def test_no_qt_at_import():
    import subprocess
    code = ("import sys; import dopeiptv.core.app_folders as a;"
            "print(sorted(m for m in sys.modules if m.startswith('PyQt6')))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         timeout=60, cwd=str(ROOT))
    assert out.stdout.strip() == "[]", out.stdout + out.stderr


# -- the rule: nowhere else -------------------------------------------------------------------

#: Where Qt's own folders and the main settings may still be asked for, and why.
ALLOWED = {
    "dopeiptv/core/app_folders.py": "the one place",
}
#: A main settings call outside core/app_folders.py: (file, the call as
#: written) - and why. Only these calls: another in the same file is caught.
ALLOWED_SETTINGS = {
    ("dopeiptv/app.py", "profiles.ProfileSettings(ORG, ORG)"):
        "the window's start (_settings_at_start): no demo has a window",
    ("dopeiptv/app.py", "QSettings(ORG, ORG)"):
        "the window's choices read before QApplication (X11, EGL, the size of text): no demo "
        "has a window",
}
#: A writableLocation call outside core/app_folders.py that is not a folder
#: of the app's: (file, the location it names) - and why.
ALLOWED_LOCATIONS = {
    ("dopeiptv/ui/mw_player_tools.py", "PicturesLocation"):
        "the person's own Pictures folder, where a frame they save goes - nothing of the "
        "app's, and the window's alone (no demo has a window)",
}
_LOCATION_CALLS = ("writableLocation", "standardLocations")


def _is_org(node: ast.AST) -> bool:
    if isinstance(node, ast.Name) and node.id == "ORG":
        return True
    if isinstance(node, ast.Attribute) and node.attr == "ORG":
        return True
    return isinstance(node, ast.Constant) and isinstance(node.value, str) \
        and node.value.lower() == "dopeiptv"


def _name(func: ast.AST) -> str:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def offences(source: str, rel: str) -> list[str]:
    """Each call in *source* that asks for the main settings (a QSettings or
    *Settings call whose organization and application are ORG or
    "dopeiptv", positional or keyword) or for Qt's standard folders
    (writableLocation, standardLocations) - outside ALLOWED, ALLOWED_SETTINGS
    and ALLOWED_LOCATIONS."""
    if rel in ALLOWED:
        return []
    out: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        name = _name(node.func)
        if name.endswith("Settings"):
            orgs = sum(_is_org(a) for a in node.args)
            orgs += sum(_is_org(k.value) for k in node.keywords
                        if k.arg in ("organization", "application"))
            if orgs >= 2 and (rel, ast.unparse(node)) not in ALLOWED_SETTINGS:
                out.append(f"{rel}:{node.lineno}: {name}(ORG, ORG) - ask "
                           "core/app_folders.main_settings()")
        elif name in _LOCATION_CALLS:
            where = ast.unparse(node.args[0]) if node.args else ""
            loc = where.rsplit(".", 1)[-1]
            if (rel, loc) not in ALLOWED_LOCATIONS:
                out.append(f"{rel}:{node.lineno}: {name}({where}) - ask core/app_folders")
    return out


def test_the_rule_finds_what_it_is_for():
    bad = """
from PyQt6.QtCore import QSettings, QStandardPaths
a = QSettings(ORG, ORG)
b = QSettings(QSettings.Format.IniFormat, QSettings.Scope.UserScope, ORG, "dopeiptv")
c = ProfileSettings(organization="dopeiptv", application=ORG)
d = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.CacheLocation)
e = QStandardPaths.standardLocations(QStandardPaths.StandardLocation.AppDataLocation)
f = QSettings(QSettings.Format.IniFormat, QSettings.Scope.UserScope, ORG, "resume")
"""
    found = offences(bad, "dopeiptv/core/x.py")
    assert [line.split(":")[1] for line in found] == ["3", "4", "5", "6", "7"], found
    assert offences(bad, "dopeiptv/core/app_folders.py") == []
    pictures = "w = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.PicturesLocation)"
    assert offences(pictures, "dopeiptv/ui/mw_player_tools.py") == []
    assert offences(pictures, "dopeiptv/ui/other.py")


def test_app_py_may_ask_its_own_calls_alone():
    """The window's start reads the main settings before any demo could be
    - only those calls: a cache asked of Qt there, or the main settings
    asked another way, is caught."""
    start = ("settings = profiles.ProfileSettings(ORG, ORG)\n"
             "x = QSettings(ORG, ORG).value('force_x11', 'false')\n")
    assert offences(start, "dopeiptv/app.py") == []
    assert offences(start, "dopeiptv/ui/other.py"), "in app.py alone"
    later = ("c = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.CacheLocation)\n"
             "s = QSettings(QSettings.Format.IniFormat, QSettings.Scope.UserScope, ORG, ORG)\n"
             "p = ProfileSettings(ORG, ORG)\n")
    assert [line.split(":")[1] for line in offences(later, "dopeiptv/app.py")] == \
        ["1", "2", "3"]


def test_the_main_settings_and_qt_s_folders_are_asked_of_app_folders_alone():
    found: list[str] = []
    for py in sorted(PKG.rglob("*.py")):
        rel = py.relative_to(ROOT).as_posix()
        found += offences(py.read_text(encoding="utf-8"), rel)
    assert not found, "\n".join(found)
    for (rel, _what), _why in list(ALLOWED_LOCATIONS.items()) + list(ALLOWED_SETTINGS.items()):
        assert (ROOT / rel).exists(), f"{rel}: an exception for a file no longer there"
    for (rel, call), _why in ALLOWED_SETTINGS.items():
        assert call in (ROOT / rel).read_text(encoding="utf-8"), \
            f"{rel}: {call} is no longer there - its exception goes"
