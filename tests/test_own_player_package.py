"""The app's own player in every package, and mpv and FFmpeg in none
(packaging/own_player.py)."""
from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from tests import workflows
from dopeiptv.core import host_libs

ROOT = Path(__file__).resolve().parent.parent
SPECS = ("dopeiptv.spec", "dopeiptv-mac.spec", "dopeiptv-win.spec")


def _tool():
    spec = importlib.util.spec_from_file_location("own_player_tool", ROOT / "packaging" / "own_player.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv("DOPEPLAYER_DIR", raising=False)


@pytest.fixture
def folder(tmp_path, monkeypatch):
    for name in ("libdopeplayer.so", "libdopeplayer.dylib", "dopeplayer.dll", "dopeplayer.py"):
        (tmp_path / name).write_bytes(b"built")
    monkeypatch.setenv("DOPEPLAYER_DIR", str(tmp_path))
    return tmp_path


@pytest.mark.parametrize("platform,name", [("linux", "libdopeplayer.so"), ("darwin", "libdopeplayer.dylib"),
                                           ("win32", "dopeplayer.dll")])
def test_the_built_player_goes_in(folder, platform, name):
    assert _tool().for_spec(platform) == {"binaries": [(str(folder / name), ".")], "pathex": [str(folder)],
                                          "hiddenimports": ["dopeplayer"]}


def test_a_build_that_would_play_nothing_stops(folder, monkeypatch):
    (folder / "dopeplayer.py").unlink()
    with pytest.raises(SystemExit, match="no dopeplayer.py"):
        _tool().for_spec("linux")
    monkeypatch.delenv("DOPEPLAYER_DIR")
    with pytest.raises(SystemExit, match="DOPEPLAYER_DIR"):
        _tool().for_spec("linux")


def test_nothing_that_makes_a_package_takes_mpv_or_ffmpeg():
    made_by = [ROOT / n for n in (*SPECS, "install.sh", "requirements.txt", "setup.py",
                                  "packaging/build-inputs.json", "packaging/requirements-release.txt",
                                  "packaging/snap/snapcraft.yaml", "packaging/docker/Dockerfile")]
    made_by += (ROOT / "packaging" / "flatpak").glob("*.yaml")
    for path in made_by:
        found = re.search(r"mpv|ffmpeg|libav(codec|util|format)", path.read_text(encoding="utf-8"), re.I)
        assert not found, (path.name, found)
    release = workflows.read("release.yml")
    lines = [ln for ln in release.splitlines() if re.search(r"mpv|ffmpeg", ln, re.I)]
    # Named only where the build looks that neither is in the package.
    assert lines and all(re.search(r"\bfind .*-i?name|is in the bundle", ln) for ln in lines), lines


def test_a_library_too_new_for_the_packages_oldest_system_is_refused(tmp_path):
    tool, out = _tool(), tmp_path / "out"
    lib = tmp_path / "libdopeplayer.so"
    lib.write_bytes(b"\x7fELF\0GLIBC_2.9\0GLIBC_2.44\0GLIBC_2.35\0")
    with pytest.raises(SystemExit, match="glibc 2.44"):
        tool.put(str(lib), str(out), "2.35")
    assert not out.exists()
    lib.write_bytes(b"\x7fELF\0GLIBC_2.9\0GLIBC_2.35\0")
    tool.put(str(lib), str(out), "2.35")
    assert sorted(p.name for p in out.iterdir()) == ["dopeplayer.py", "libdopeplayer.so"]


def test_a_shipped_library_names_no_builders_folder_and_needs_no_runtime():
    tool = _tool()
    for name, (target, system, _tag, _glibc) in tool.TARGETS.items():
        env = tool.cargo_env(name, {"RUSTFLAGS": "-Cother"})
        flags = env["CARGO_ENCODED_RUSTFLAGS"].split("\x1f")
        assert f"--remap-path-prefix={tool.ROOT}=." in flags and "RUSTFLAGS" not in env
        assert ("-Ctarget-feature=+crt-static" in flags) is (system == "win32"), target


def _job(release: str, name: str) -> str:
    return re.split(r"\n  [a-z-]+:\n", release.split(f"\n  {name}:\n", 1)[1], maxsplit=1)[0]


def test_every_package_job_takes_the_player_its_system_runs():
    release = workflows.read("release.yml")
    assert set(_tool().TARGETS) <= set(_job(release, "player").split())
    for job, name in (("linux-bundle", "name: dopeplayer-linux-${{ matrix.arch }}"),
                      ("macos-dmg", "name: dopeplayer-macos"), ("windows-zip", "name: dopeplayer-windows"),
                      ("python-dist", "pattern: dopeplayer-*")):
        part = _job(release, job)
        assert re.search(r"^    needs: \[.*\bplayer\b.*\]$", part, re.M) and f" {name}\n" in part, job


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


@pytest.mark.skipif(not (ROOT / "player" / "python" / "dopeplayer.py").is_file(), reason="only in a checkout")
def test_a_program_the_app_starts_finds_the_player_too():
    """It inherits the library's name from the app, and a window of its own
    from a checkout found no player for it."""
    code = ("from dopeiptv.core.host_libs import own_library; own_library();"
            "import importlib.util as u; print(u.find_spec('dopeplayer').origin)")
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"} | {"DOPEPLAYER_LIB": "/named/by/the/app"}
    got = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    assert got.stdout.strip() == str(ROOT / "player" / "python" / "dopeplayer.py"), got.stderr[-500:]


def test_the_macs_player_waits_for_no_apple_silicon_runner():
    """GitHub often has none free within its 15 minutes, and then neither
    Mac got a package: both need this one job."""
    part = _job(workflows.read("release.yml"), "player")
    assert re.search(r"- system: macos\n\s+runs_on: macos-15-intel\n", part)
