"""The app's own player in the packages, and mpv and FFmpeg out of them where
DOPE_WITHOUT_MPV says so (packaging/own_player.py)."""
from __future__ import annotations

import ast
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

from dopeiptv.core import host_libs, player_exec
from dopeiptv.core.recording import RecordingManager

ROOT = Path(__file__).resolve().parent.parent
SPECS = ("dopeiptv.spec", "dopeiptv-mac.spec", "dopeiptv-win.spec")


def _tool():
    spec = importlib.util.spec_from_file_location("own_player_tool", ROOT / "packaging" / "own_player.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for name in ("DOPEPLAYER_DIR", "DOPE_WITHOUT_MPV"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def folder(tmp_path, monkeypatch):
    for name in ("libdopeplayer.so", "libdopeplayer.dylib", "dopeplayer.dll", "dopeplayer.py"):
        (tmp_path / name).write_bytes(b"built")
    monkeypatch.setenv("DOPEPLAYER_DIR", str(tmp_path))
    return tmp_path


def test_a_build_without_the_variables_is_as_before():
    assert not any(_tool().for_spec("linux").values())


@pytest.mark.parametrize("platform,name", [("linux", "libdopeplayer.so"), ("darwin", "libdopeplayer.dylib"),
                                           ("win32", "dopeplayer.dll")])
def test_the_built_player_goes_in_and_mpv_stays_out(folder, monkeypatch, platform, name):
    got = _tool().for_spec(platform)
    assert got["binaries"] == [(str(folder / name), ".")] and got["hiddenimports"] == ["dopeplayer"]
    assert not got["excludes"] and not got["runtime_hooks"]
    monkeypatch.setenv("DOPE_WITHOUT_MPV", "1")
    got = _tool().for_spec(platform)
    assert got["excludes"] == ["mpv"]
    assert [os.path.isfile(h) for h in got["runtime_hooks"]] == [True]


def test_a_build_that_would_play_nothing_stops(folder, monkeypatch):
    (folder / "dopeplayer.py").unlink()
    with pytest.raises(SystemExit, match="no dopeplayer.py"):
        _tool().for_spec("linux")
    monkeypatch.delenv("DOPEPLAYER_DIR")
    monkeypatch.setenv("DOPE_WITHOUT_MPV", "1")
    with pytest.raises(SystemExit, match="DOPEPLAYER_DIR"):
        _tool().for_spec("linux")


@pytest.mark.parametrize("name", SPECS)
def test_every_spec_collects_mpv_and_ffmpeg_only_behind_the_switch(name):
    tree = ast.parse((ROOT / name).read_text(encoding="utf-8"))
    collectors = {"_find_libmpv", "_find_ffmpeg", "_find_libmpv_win", "_find_ffmpeg_win"}
    seen = set()
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            continue
        called = {n.func.id for n in ast.walk(node) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
        if called & collectors:
            assert isinstance(node, ast.If) and ast.unparse(node.test) == "not own_player.without_mpv()"
            seen |= called & collectors
    assert len(seen) == 2


def test_a_library_too_new_for_the_packages_oldest_system_is_refused(tmp_path):
    tool = _tool()
    player, out = tmp_path / "player", tmp_path / "out"
    (player / "target" / "release").mkdir(parents=True)
    (player / "python").mkdir()
    (player / "python" / "dopeplayer.py").write_text("")
    lib = player / "target" / "release" / "libdopeplayer.so"
    lib.write_bytes(b"\x7fELF\0GLIBC_2.9\0GLIBC_2.44\0GLIBC_2.35\0")
    with pytest.raises(SystemExit, match="glibc 2.44"):
        tool.fetch(str(player), str(out), platform="linux")
    assert not out.exists()
    lib.write_bytes(b"\x7fELF\0GLIBC_2.9\0GLIBC_2.35\0")
    tool.fetch(str(player), str(out), platform="linux")
    assert sorted(p.name for p in out.iterdir()) == ["dopeplayer.py", "libdopeplayer.so"]


def test_the_flatpaks_manifest_without_mpv():
    tool = _tool()
    text = Path(tool.MANIFEST).read_text(encoding="utf-8")
    made = tool.flatpak(text, "../../player")
    body = "\n".join(line for line in made.splitlines() if not line.lstrip().startswith("#"))
    for gone in ("name: mpv", "libass", "libplacebo", "ffmpeg", "python_mpv"):
        assert gone in text and gone not in body, gone
    assert "PyQt6 requests ." in body
    assert "--env=DOPE_WITHOUT_MPV=1" in body and "path: ../../player" in body
    modules = [line.split(": ")[1] for line in body.splitlines() if line.startswith("  - name: ")]
    assert modules == ["whisper-cpp", "krb5", "dopeiptv-wg", "dopeplayer", "dopeiptv"]


def test_without_mpv_neither_program_is_found(monkeypatch, tmp_path):
    for name in ("ffmpeg", "mpv"):
        (tmp_path / name).write_text("#!/bin/sh\n")
        (tmp_path / name).chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.delenv("DOPE_WITHOUT_MPV", raising=False)       # a checkout does without them too
    assert RecordingManager.ffmpeg() is None
    assert RecordingManager.other_recorder() == (None, None)
    monkeypatch.setenv("DOPE_WITHOUT_MPV", "0")
    if sys.platform.startswith("linux"):
        assert RecordingManager.ffmpeg() and player_exec.find_player_executable("mpv")
    monkeypatch.setenv("DOPE_WITHOUT_MPV", "1")
    assert RecordingManager.ffmpeg() is None
    assert RecordingManager.other_recorder() == (None, None)


def test_a_bundle_loads_its_own_player_whatever_else_is_named(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    monkeypatch.setenv("DOPEPLAYER_LIB", "/elsewhere/libdopeplayer.so")
    assert host_libs.own_library() == ""
    (tmp_path / "libdopeplayer.so").write_bytes(b"")
    assert host_libs.own_library() == os.environ["DOPEPLAYER_LIB"] == str(tmp_path / "libdopeplayer.so")


def test_an_installed_copy_finds_the_library_beside_the_binding(monkeypatch, tmp_path):
    (tmp_path / "dopeplayer.py").write_text("")
    (tmp_path / "libdopeplayer.so").write_bytes(b"")
    code = "import sys; from dopeiptv.core import host_libs as h; sys.platform = 'linux'; h.__file__ = '/none/dopeiptv/core/host_libs.py'; print(h.own_library())"
    env = {k: v for k, v in os.environ.items() if k != "DOPEPLAYER_LIB"}
    env["PYTHONPATH"] = f"{tmp_path}{os.pathsep}{ROOT}"
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == str(tmp_path / "libdopeplayer.so"), out.stderr
