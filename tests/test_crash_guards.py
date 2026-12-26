from __future__ import annotations

import os
import subprocess
import sys

import pytest

from dopeiptv.providers import airplay_bridge as ab


def test_a_crashed_runs_files_go(tmp_path):
    left = tmp_path / "airplay-abc"
    left.mkdir()
    (left / "main-00001.m4s").write_bytes(b"x")
    other = tmp_path / "keep-me"
    other.mkdir()
    assert ab.sweep_leftovers(str(tmp_path)) == 1
    assert not left.exists() and other.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX processes")
def test_another_running_copy_s_airplay_cast_is_never_ended(tmp_path):
    """Two copies of the app may run: one starting AirPlay sweeps only the
    runs of a copy that is gone, never a live one's."""
    owner = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])     # the other copy
    try:
        live = tmp_path / f"airplay-{owner.pid}-x1"
        live.mkdir()
        assert ab.sweep_leftovers(str(tmp_path)) == 0
        assert live.exists(), "a live copy's cast goes on"
        owner.kill()
        owner.wait(10)
        assert ab.sweep_leftovers(str(tmp_path)) == 1 and not live.exists()
    finally:
        if owner.poll() is None:
            owner.kill()
            owner.wait(10)


def test_a_run_folder_names_its_copy():
    assert ab._owner(ab.folder_prefix() + "abc") == os.getpid()
    assert ab._alive(os.getpid())
    assert ab._owner("airplay-abc") is None, "an older version's: a leftover as before"
