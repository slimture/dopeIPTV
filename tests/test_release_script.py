"""tools/release.sh against a GitHub of its own on this computer: what is
released, with testing and without it (--main-only)."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.skipif(sys.platform == "win32" or not shutil.which("bash"), reason="needs bash")


@pytest.fixture
def world(tmp_path):
    env = {**os.environ, "HOME": str(tmp_path), "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.org",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.org"}
    here, there = tmp_path / "clone", tmp_path / "origin.git"

    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=here, env=env, check=True, text=True,
                              capture_output=True).stdout.strip()

    def version(ver: str) -> None:
        for name, text in (("dopeiptv/__init__.py", f'__version__ = "{ver}"\n'),
                           ("pyproject.toml", f'version = "{ver}"\n'),
                           ("RELEASE_NOTES.md", f"## dopeIPTV {ver}\n"),
                           ("CHANGELOG.md", f"## [{ver}]\n"),
                           ("packaging/io.github.slimture.dopeIPTV.metainfo.xml",
                            f'<release version="{ver}" date="2026-01-01"/>\n')):
            (here / name).parent.mkdir(parents=True, exist_ok=True)
            (here / name).write_text(text)
        git("add", "-A")
        git("commit", "-qm", ver)

    def release(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["bash", "tools/release.sh", *args], cwd=here, env=env, text=True,
                              capture_output=True, timeout=60)

    here.mkdir()
    subprocess.run(["git", "init", "-q", "--bare", str(there)], check=True, env=env)
    git("init", "-q", "-b", "main")
    git("remote", "add", "origin", str(there))
    (here / "tools").mkdir()
    shutil.copy(ROOT / "tools" / "release.sh", here / "tools")
    version("1.0.0")
    git("push", "-q", "origin", "main")
    git("checkout", "-qb", "testing")
    version("2.0.0")
    git("push", "-q", "origin", "testing")
    git.version, git.release = version, release
    return git


def test_a_release_is_testing_merged_into_main(world):
    got = world.release("2.0.0")
    assert got.returncode == 0, got.stderr
    assert world("ls-remote", "origin", "refs/heads/main").split()[0] == world("rev-parse", "testing")
    assert world("rev-parse", "v2.0.0^{}") == world("rev-parse", "testing")


def test_a_fix_on_main_is_released_without_testing(world):
    world("checkout", "-q", "main")
    world.version("1.0.1")
    before = world("ls-remote", "origin", "refs/heads/main")
    got = world.release("1.0.1", "--main-only")
    assert got.returncode and "push them" in got.stderr     # not on GitHub, so not tested there
    assert world("ls-remote", "origin", "refs/heads/main") == before and not world("tag")
    world("push", "-q", "origin", "main")
    got = world.release("1.0.1", "--main-only")
    assert got.returncode == 0, got.stderr
    assert world("rev-parse", "v1.0.1^{}") == world("rev-parse", "origin/main")
    assert subprocess.run(["git", "merge-base", "--is-ancestor", "testing", "v1.0.1"],
                          cwd=world("rev-parse", "--show-toplevel")).returncode == 1


@pytest.mark.parametrize("args", [(), ("2.0.0", "--main"), ("2.0.0", "--main-only", "x")])
def test_a_wrong_word_releases_nothing(world, args):
    got = world.release(*args)
    assert got.returncode == 1 and "usage" in got.stderr and not world("tag")
