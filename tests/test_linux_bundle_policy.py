"""Host Mesa must not inherit the build machine's older Wayland libraries,
and the host's fontconfig not our older font stack - nor its EGL our GBM.

Execute the spec's actual policy without importing PyInstaller, which is not
installed by the normal test job. Both collection stages matter: Analysis can
bring dependencies back after the explicit libmpv collector has excluded them.
"""
from __future__ import annotations

import ast
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

_SPEC = Path(__file__).resolve().parent.parent / "dopeiptv.spec"
_WAYLAND = ("client", "cursor", "egl", "server")
_HOST_PACKAGES = (
    "libwayland-client0", "libwayland-cursor0",
    "libwayland-egl1", "libwayland-server0",
)
_FONTS_GBM = ("libfontconfig.so", "libfreetype.so", "libharfbuzz.so",
              "libexpat.so", "libgbm.so")
_FONT_GBM_PACKAGES = ("libfontconfig1", "libfreetype6", "libharfbuzz0b",
                      "libexpat1", "libgbm1")


def _tree() -> ast.Module:
    return ast.parse(_SPEC.read_text(encoding="utf-8"), filename=str(_SPEC))


def _constants() -> dict:
    """The spec's module-level names the policy reads (HOST_VA, VA_FALLBACK_DIR)."""
    names: dict = {}
    for node in _tree().body:
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id in ("HOST_VA", "VA_FALLBACK_DIR") for t in node.targets):
            exec(compile(ast.Module(body=[node], type_ignores=[]), str(_SPEC), "exec"), names)
    names.pop("__builtins__", None)
    return names


def _apply_policy(platform: str, binaries: list[tuple[str, str, str]]):
    tree = _tree()
    start = next(i for i, node in enumerate(tree.body)
                 if isinstance(node, ast.Assign)
                 and isinstance(node.value, ast.Call)
                 and isinstance(node.value.func, ast.Name)
                 and node.value.func.id == "Analysis")
    end = next(i for i, node in enumerate(tree.body)
               if isinstance(node, ast.Assign)
               and isinstance(node.value, ast.Call)
               and isinstance(node.value.func, ast.Name)
               and node.value.func.id == "PYZ")
    policy = ast.Module(body=tree.body[start + 1:end], type_ignores=[])
    analysis = SimpleNamespace(binaries=binaries)
    exec(compile(policy, str(_SPEC), "exec"), {
        "a": analysis, "os": os, "sys": SimpleNamespace(platform=platform), **_constants(),
    })
    return analysis.binaries


@pytest.mark.parametrize("family", _WAYLAND)
@pytest.mark.parametrize("suffix", ("", ".0", ".1", ".0.21.0"))
@pytest.mark.parametrize("parent", ("", "PyQt6/Qt6/lib/"))
@pytest.mark.parametrize("kind", ("BINARY", "SYMLINK"))
def test_linux_removes_every_wayland_family_and_alias(
        family, suffix, parent, kind):
    name = f"{parent}libwayland-{family}.so{suffix}"
    entry = (name, "/build/host-library", kind)
    assert _apply_policy("linux", [entry]) == []


@pytest.mark.parametrize("stem", _FONTS_GBM)
@pytest.mark.parametrize("suffix", ("", ".1", ".6", ".0.20704.0"))
@pytest.mark.parametrize("kind", ("BINARY", "SYMLINK"))
def test_linux_leaves_the_font_stack_and_gbm_to_the_host(stem, suffix, kind):
    entry = (f"{stem}{suffix}", "/build/host-library", kind)
    assert _apply_policy("linux", [entry]) == []


def test_the_filter_preserves_qt_wayland_and_media_dependencies():
    keep = [
        ("libmpv.so.2", "/build/libmpv.so.2", "BINARY"),
        ("libavcodec.so.58", "/build/libavcodec.so.58", "BINARY"),
        ("libass.so.9", "/build/libass.so.9", "BINARY"),
        ("libfribidi.so.0", "/build/libfribidi.so.0", "BINARY"),
        ("libharfbuzz-subset.so.0", "/build/hb-subset", "BINARY"),
        ("libSDL2-2.0.so.0", "/build/libSDL2-2.0.so.0", "BINARY"),
        ("libdecor-0.so.0", "/build/libdecor-0.so.0", "BINARY"),
        ("libQt6WaylandClient.so.6", "/build/qt-client", "BINARY"),
        ("libQt6WaylandCompositor.so.6", "/build/qt-server", "BINARY"),
        ("PyQt6/Qt6/plugins/platforms/libqwayland-generic.so",
         "/build/qt-platform", "BINARY"),
    ]
    host = [
        ("libstdc++.so.6", "/build/libstdc++.so.6", "BINARY"),
        ("libgcc_s.so.1", "/build/libgcc_s.so.1", "BINARY"),
        ("libwayland-client.so.0", "/build/libwayland-client.so.0", "BINARY"),
        ("libfontconfig.so.1", "/build/libfontconfig.so.1", "BINARY"),
        ("libgbm.so.1", "/build/libgbm.so.1", "BINARY"),
    ]
    assert _apply_policy("linux", keep + host) == keep


@pytest.mark.parametrize("platform", ("darwin", "win32"))
def test_wayland_filter_does_not_change_other_platforms(platform):
    binaries = [
        (f"libwayland-{family}.so.0", "/build/library", "BINARY")
        for family in _WAYLAND
    ]
    assert _apply_policy(platform, binaries) == binaries


def test_libmpv_collection_leaves_host_libraries_on_the_host(
        tmp_path, monkeypatch):
    node = next(node for node in _tree().body
                if isinstance(node, ast.FunctionDef)
                and node.name == "_libmpv_dep_binaries")
    namespace = {"os": os, "shutil": shutil, "tempfile": tempfile, **_constants()}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(_SPEC), "exec"),
         namespace)
    names = [f"libwayland-{family}.so.0" for family in _WAYLAND]
    names += ["libharfbuzz.so.0", "libexpat.so.1", "libfontconfig.so.1",
              "libfreetype.so.6", "libgbm.so.1"]
    names += ["libavcodec.so.58", "libSDL2-2.0.so.0", "libdecor-0.so.0"]
    sources = tmp_path / "sources"
    sources.mkdir()
    for name in names:
        (sources / name).write_bytes(b"library")
    output = "\n".join(
        f"{name} => {sources / name} (0x1234)" for name in names)
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: output)
    stage = tmp_path / "stage"
    stage.mkdir()
    monkeypatch.setattr(tempfile, "mkdtemp", lambda **kw: str(stage))

    deps = namespace["_libmpv_dep_binaries"]("/build/libmpv.so.2")

    assert {Path(source).name for source, dest in deps} == {
        "libavcodec.so.58", "libSDL2-2.0.so.0", "libdecor-0.so.0",
    }
    assert all(dest == "." for source, dest in deps)
    assert not list(stage.glob("libwayland-*.so*"))


def _linux_release() -> str:
    workflow = (_SPEC.parent / ".github/workflows/release.yml").read_text(
        encoding="utf-8")
    job = workflow.split("  linux-bundle:\n", 1)[1]
    job = job.split("  macos-dmg:\n", 1)[0]
    return "\n".join(line for line in job.splitlines()
                     if not line.lstrip().startswith("#"))


def _step(job: str, name: str) -> str:
    return job.split(f"      - name: {name}\n", 1)[1].split(
        "      - name: ", 1)[0]


def test_debian_package_declares_every_host_wayland_dependency():
    step = _step(_linux_release(), "Build .deb")
    dependencies = set(re.findall(r"--depends\s+(\S+)", step))
    assert set(_HOST_PACKAGES) <= dependencies


def test_clean_distro_checks_install_the_whole_host_wayland_family():
    step = _step(_linux_release(), "Self-containment test across clean distros")
    installs = "\n".join(re.findall(
        r"apt-get install(?:[^\n]*\\\n)*[^\n]*", step))
    for package in _HOST_PACKAGES + _FONT_GBM_PACKAGES:
        assert re.search(rf"\b{re.escape(package)}\b", installs), package


def test_debian_package_declares_the_host_font_stack_and_gbm():
    step = _step(_linux_release(), "Build .deb")
    dependencies = set(re.findall(r"--depends\s+(\S+)", step))
    assert set(_FONT_GBM_PACKAGES) <= dependencies


def test_release_audits_the_bundle_for_the_font_stack_and_gbm():
    step = _step(_linux_release(), "Audit host font and GBM libraries")
    assert re.search(r"find\s+dist/dopeiptv", step)
    for stem in _FONTS_GBM:
        assert f"-name '{stem}*'" in step, stem


def test_arch_linux_start_fails_on_font_and_mesa_errors():
    step = _step(_linux_release(),
                 "Newest distro - Arch Linux starts without font or Mesa errors")
    assert "archlinux:latest" in step
    assert "Embedded playback: enabled" in step
    for error in ("Fontconfig (error|warning)", "DRI_Mesa"):
        assert error in step, error


def test_debian_13_is_checked_on_both_supported_architectures():
    job = _linux_release()
    distros = {}
    arch = None
    for line in job.splitlines():
        match = re.search(r"- arch:\s*(\S+)", line)
        if match:
            arch = match.group(1)
        match = re.search(r'test_distros:\s*"([^"]+)"', line)
        if match:
            distros[arch] = match.group(1).split()
    assert "debian:13" in distros["x86_64"]
    assert "debian:13" in distros["aarch64"]


def test_release_audits_the_bundle_and_launches_native_wayland():
    job = _linux_release()
    assert "libwayland-*.so*" in job
    assert re.search(r"find\s+dist/dopeiptv", job)
    step = _step(job, "Self-containment test across clean distros")
    assert re.search(r"python3?\s+/work/tools/linux_wayland_smoke\.py", step)


def _distro_run(tmp_path: Path, distros: str) -> tuple[subprocess.CompletedProcess, float]:
    """The clean-distro step as the runner runs it, with a docker that only
    says which distro it was given, takes two seconds and fails "bad:2"."""
    step = _step(_linux_release(), "Self-containment test across clean distros")
    body = step.split("        run: |\n", 1)[1]
    script = "\n".join(line[10:] for line in body.splitlines())
    script = script.replace("${{ matrix.test_distros }}", distros)
    stub = tmp_path / "bin"
    stub.mkdir(exist_ok=True)
    docker = stub / "docker"
    # docker run --rm -v X IMAGE bash -c SCRIPT: the image is the fifth word.
    docker.write_text('#!/bin/sh\necho "checked in $5"\nsleep 2\n'
                      '[ "$5" != bad:2 ]\n', encoding="utf-8")
    docker.chmod(0o755)
    env = dict(os.environ, PATH=f"{stub}{os.pathsep}{os.environ['PATH']}")
    start = time.monotonic()
    done = subprocess.run(["bash", "-c", script], env=env, cwd=tmp_path,
                          capture_output=True, text=True, timeout=60)
    return done, time.monotonic() - start


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_the_clean_distros_are_checked_at_once_and_any_one_failing_fails(tmp_path):
    done, took = _distro_run(tmp_path, "ok:1 bad:2 late:3")
    assert done.returncode == 1, done
    out = done.stdout
    # Side by side: three runs of two seconds each take about two, not six.
    assert took < 5, took
    for image, result in (("ok:1", "passed"), ("bad:2", "FAILED"), ("late:3", "passed")):
        group = out.split(f"::group::self-containment on {image}: {result}\n", 1)[1]
        assert group.split("::endgroup::", 1)[0].strip() == f"checked in {image}"
    assert "::error::self-containment failed on bad:2" in out
    assert out.count("::error::") == 1
    # Each distro's output in the order the matrix names them.
    assert out.index("on ok:1") < out.index("on bad:2") < out.index("on late:3")
    passed, _ = _distro_run(tmp_path, "ok:1 late:3")
    assert passed.returncode == 0 and "::error::" not in passed.stdout, passed


def test_a_distro_beside_the_others_is_given_time_to_say_it_plays_video():
    step = _step(_linux_release(), "Self-containment test across clean distros")
    launch = step.split("--- launch under Xvfb", 1)[1].split("echo \"alive after 15 s", 1)[0]
    # Still the same bar: alive after 15 s, then up to 30 s more for the line
    # while it keeps running - never less.
    assert "sleep 15" in launch
    assert launch.index("sleep 15") < launch.index("kill -0") < launch.index("seq 30")
    assert 'kill -0 "$pid" 2>/dev/null || break' in launch


def test_libva_stays_only_in_its_fallback_folder():
    # VA-API comes from the host (#56): Analysis' own copy beside libmpv
    # goes, the fallback folder's stays (dopeiptv/core/host_libs.py).
    fallback = [(f"libva-fallback/{n}", f"/stage/{n}", "BINARY")
                for n in ("libva.so.2", "libva-drm.so.2", "libva-x11.so.2", "libvdpau.so.1")]
    beside = [(n, f"/usr/lib/{n}", "BINARY")
              for n in ("libva.so.2", "libva-wayland.so.2", "libvdpau.so.1", "libva-glx.so.2")]
    keep = [("libavutil.so.56", "/build/libavutil.so.56", "BINARY")]
    assert _apply_policy("linux", keep + beside + fallback) == keep + fallback
    assert _apply_policy("darwin", beside) == beside


def test_libmpv_collection_puts_libva_in_its_fallback_folder(tmp_path, monkeypatch):
    node = next(node for node in _tree().body
                if isinstance(node, ast.FunctionDef)
                and node.name == "_libmpv_dep_binaries")
    namespace = {"os": os, "shutil": shutil, "tempfile": tempfile, **_constants()}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(_SPEC), "exec"), namespace)
    names = ["libva.so.2", "libva-drm.so.2", "libva-x11.so.2", "libva-wayland.so.2",
             "libvdpau.so.1", "libavutil.so.56"]
    sources = tmp_path / "sources"
    sources.mkdir()
    for name in names:
        (sources / name).write_bytes(b"library")
    output = "\n".join(f"{name} => {sources / name} (0x1234)" for name in names)
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: output)
    stage = tmp_path / "stage"
    stage.mkdir()
    monkeypatch.setattr(tempfile, "mkdtemp", lambda **kw: str(stage))
    deps = {Path(source).name: dest for source, dest in namespace["_libmpv_dep_binaries"]("/build/libmpv.so.2")}
    fallback = _constants()["VA_FALLBACK_DIR"]
    assert deps == {**dict.fromkeys(names[:5], fallback), "libavutil.so.56": "."}
