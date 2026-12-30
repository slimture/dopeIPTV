"""A copy of the app kept apart from the one in use (DOPEIPTV_HOME,
spela-mac.sh), what the player's log says on a Mac, and the name of its card."""
import ctypes
import os
import subprocess
import sys
from pathlib import Path

import pytest

from dopeiptv.core import app_folders, server_autostart
from dopeiptv.media import play_log

ROOT = Path(__file__).parent.parent


@pytest.mark.parametrize("platform", ["darwin", "linux", "win32"])
def test_every_folder_is_the_copy_s_own(monkeypatch, tmp_path, platform):
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setenv("DOPEIPTV_HOME", str(tmp_path))
    for answer in (app_folders.main_settings().fileName(), app_folders.cache(), app_folders.logs(), str(app_folders.data())):
        assert Path(answer).is_relative_to(tmp_path), answer
    monkeypatch.setenv("DOPEIPTV_HOME", "relative")
    assert app_folders.home() == "" and not Path(app_folders.logs()).is_relative_to(tmp_path)


def test_the_app_s_own_start_keeps_every_settings_file_there(tmp_path):
    """The steps app.main takes, in a process of its own: with no XDG folder
    named, as Qt's own places are where none moves them."""
    code = """
from dopeiptv.app import _profile_files, _settings_at_start
from dopeiptv.core import app_folders
from dopeiptv.core.backup import open_stores
app_folders.point_home()
s = _settings_at_start()
s.setValue("probe", "1")
s.sync()
for each in (s, *_profile_files(), *open_stores().values()):
    print(each.fileName())
"""
    env = {k: v for k, v in os.environ.items() if not k.startswith("XDG_")}
    env |= {"DOPEIPTV_HOME": str(tmp_path / "copy"), "HOME": str(tmp_path / "me"), "QT_QPA_PLATFORM": "offscreen"}
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    files = done.stdout.split()
    assert len(files) >= 7
    assert {str(Path(f).parent) for f in files} == {str(tmp_path / "copy/config/dopeiptv")}
    assert "probe=1" in (tmp_path / "copy/config/dopeiptv/dopeiptv.ini").read_text()


def test_the_system_never_starts_the_copy_s_server():
    assert server_autostart.way("darwin", {"DOPEIPTV_HOME": "/x"}) == ""
    assert server_autostart.way("darwin", {}) == server_autostart.LAUNCHD


def test_what_dyld_has_loaded_is_said(monkeypatch):
    names = [b"/usr/lib/libSystem.B.dylib", b"/x/target/release/libdopeplayer.dylib", None]

    class Call:
        def __init__(self, does):
            self.does = does

        def __call__(self, *args):
            return self.does(*args)

    class Lib:
        _dyld_image_count = Call(lambda: len(names))
        _dyld_get_image_name = Call(lambda n: names[n])
    lib = Lib()
    assert play_log._images(lib) == [(n or b"").decode() for n in names]
    assert lib._dyld_get_image_name.restype is ctypes.c_char_p
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(play_log, "_images", lambda: [n.decode() for n in names if n])
    assert play_log.loaded() == "libdopeplayer.dylib"


@pytest.mark.parametrize("said, name", [
    ("the picture is decoded on the GPU, VideoToolbox", "videotoolbox-copy"),
    ("the picture is decoded on the GPU, NVIDIA", "vulkan-copy"),
    ("the picture is decoded on the GPU, NVIDIA GeForce RTX 3060 (D3D11VA)", "d3d11va-copy"),
    ("the picture is decoded on the GPU, Mesa Gallium driver (VA-API)", "vaapi-copy"),
    ("the picture is decoded in software: the GPU is not chosen", "no"),
    ("the picture is decoded in software: the format is never decoded on the GPU", "no")])
def test_the_card_that_decodes_has_its_own_name(said, name):
    pytest.importorskip("dopeplayer")
    from types import SimpleNamespace

    from dopeiptv.media import dope_core
    core = dope_core.MPV.__new__(dope_core.MPV)
    object.__setattr__(core, "_diary", SimpleNamespace(say=lambda text: None))
    core._heard = 0
    core._listen(SimpleNamespace(events=lambda heard: [(1, f"0.1 s: {said}")]))
    assert core._decodes == name
