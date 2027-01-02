"""A release is signed only with every file it must have (tools/release_files.py,
run in release.yml before the signature), and tools/release.sh releases only
what GitHub has."""
from __future__ import annotations

import importlib.util
import os
import re
import subprocess

import pytest

from tests import workflows

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_SPEC = importlib.util.spec_from_file_location("release_files", os.path.join(ROOT, "tools", "release_files.py"))
assert _SPEC and _SPEC.loader
release_files = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(release_files)

#: What 2.1.1 was released with.
REAL = """dopeIPTV-2.1.1-aarch64.AppImage
dopeIPTV-2.1.1-macOS-arm64.dmg
dopeIPTV-2.1.1-macOS-x86_64.dmg
dopeiptv-2.1.1-py3-none-macosx_14_0_arm64.whl
dopeiptv-2.1.1-py3-none-macosx_14_0_x86_64.whl
dopeiptv-2.1.1-py3-none-manylinux_2_35_x86_64.whl
dopeiptv-2.1.1-py3-none-manylinux_2_39_aarch64.whl
dopeiptv-2.1.1-py3-none-win_amd64.whl
dopeiptv-2.1.1-py3-none-win_arm64.whl
dopeIPTV-2.1.1-windows-arm64-setup.exe
dopeIPTV-2.1.1-windows-arm64.zip
dopeIPTV-2.1.1-windows-x64-setup.exe
dopeIPTV-2.1.1-windows-x64.zip
dopeIPTV-2.1.1-x86_64.AppImage
dopeIPTV-2.1.1.flatpak
dopeiptv-2.1.1.tar.gz
dopeiptv_2.1.1_amd64.deb
dopeiptv_2.1.1_arm64.deb""".splitlines()


def _put(folder, names) -> str:
    for n in names:
        (folder / n).write_bytes(b"x")
    return str(folder)


def test_a_whole_release_passes(tmp_path):
    assert release_files.missing(_put(tmp_path, REAL), "2.1.1") == ([], [])
    assert release_files.main([str(tmp_path), "v2.1.1"]) == 0


@pytest.mark.parametrize("gone", REAL)
def test_each_file_is_missed(tmp_path, gone):
    intel_mac = "x86_64" in gone and "mac" in gone
    folder = _put(tmp_path, [n for n in REAL if n != gone])
    must, may = release_files.missing(folder, "2.1.1")
    assert (len(must), len(may)) == ((0, 1) if intel_mac else (1, 0))
    assert release_files.main([folder, "v2.1.1"]) == (0 if intel_mac else 1)


def test_an_empty_file_or_another_version_is_no_file(tmp_path):
    folder = _put(tmp_path, REAL)
    (tmp_path / "dopeIPTV-2.1.1.flatpak").write_bytes(b"")
    assert release_files.main([folder, "v2.1.1"]) == 1
    assert len(release_files.missing(folder, "2.1.2")[0]) == len(REAL) - 2


def test_the_workflow_looks_before_it_signs():
    with open(os.path.join(ROOT, ".github", "workflows", "release.yml"), encoding="utf-8") as fh:
        job = fh.read().split("\n  checksums:\n", 1)[1]
    assert 0 < job.index("tools/release_files.py rel") < job.index("name: Sign the release's checksums")


def _git(where, *args) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                           "-c", "commit.gpgsign=false", *args],
                          cwd=where, check=True, capture_output=True, text=True).stdout.strip()


@pytest.mark.skipif(os.name == "nt", reason="a script for the maintainer's own computer")
@pytest.mark.parametrize("mode", [(), ("--main-only",)])
def test_a_commit_that_is_here_alone_is_never_released(tmp_path, mode):
    far, here = tmp_path / "far.git", tmp_path / "here"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(far)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(here)], check=True)
    _git(here, "commit", "-q", "--allow-empty", "-m", "one")
    _git(here, "remote", "add", "origin", str(far))
    _git(here, "push", "-q", "origin", "main", "main:testing")
    _git(here, "commit", "-q", "--allow-empty", "-m", "here alone")
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_AUTHOR_NAME": "t", "GIT_COMMITTER_NAME": "t",
           "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
    ran = subprocess.run(["bash", os.path.join(ROOT, "tools", "release.sh"), "9.9.9", *mode],
                         cwd=here, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    assert ran.returncode != 0
    assert "main here has commits origin/main lacks" in ran.stdout + ran.stderr
    assert "Checking version" not in ran.stdout
    assert _git(far, "tag") == ""


def test_what_builds_a_release_is_pinned_and_its_flatpak_is_never_without_a_manifest():
    wf = workflows.read("release.yml")
    assert "gem install --no-document fpm -v " in wf
    assert re.search(r"image: \S+flatpak-github-actions:\S+@sha256:[0-9a-f]{64}\n", wf)
    flatpak = wf.split("\n  flatpak:\n", 1)[1].split("\n  docker:\n", 1)[0]
    assert "build_manifest.py tree dopeiptv ${{ startsWith(github.ref, 'refs/tags/') && '--require-key' || '' }}" in flatpak
    assert "continue-on-error: true" not in flatpak
