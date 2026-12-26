"""The demo server's parts on a Mac that a test can try anywhere: the
ffmpeg it starts (the app's own in Contents/Frameworks, else the PATH's,
else Homebrew's or MacPorts' only where no other account could have put or
changed it - core/player_exec.mac_program), what its first lines say
(headless.demo_notes: the Local Network and firewall prompts, the same
Wi-Fi; what is missing), and its own folder removed where macOS's
temporary folder lies behind a link (/var is /private/var)."""
from __future__ import annotations

import logging
import os
import stat
import sys
import tempfile

import pytest

from dopeiptv import headless
from dopeiptv.core import demo_folder, player_exec
from dopeiptv.core.recording import RecordingManager


def _program(folder, name="ffmpeg", folder_mode=0o755, mode=0o755):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text("#!/bin/sh\nexit 0\n")
    path.chmod(mode)
    folder.chmod(folder_mode)
    return str(path)


def test_homebrew_s_ffmpeg_where_no_other_account_could_have_put_it(tmp_path, monkeypatch):
    good = _program(tmp_path / "brew" / "bin")
    group = os.stat(good).st_gid            # the group what is made here is in
    # Another group than the files' stands for admin: theirs is any other.
    monkeypatch.setattr(player_exec, "MAC_ADMIN_GID", group + 1)
    assert player_exec.mac_program("ffmpeg", (str(tmp_path / "brew" / "bin"),),
                                   platform="darwin") == good
    assert player_exec.mac_program("ffmpeg", (str(tmp_path / "brew" / "bin"),),
                                   platform="linux") is None, "on macOS alone"
    # A folder or a file a group other than admin may write to, or anyone:
    # never started.
    _program(tmp_path / "group" / "bin", folder_mode=0o775)
    _program(tmp_path / "anyone" / "bin", folder_mode=0o757)
    _program(tmp_path / "file" / "bin", mode=0o775)
    _program(tmp_path / "all" / "bin", folder_mode=0o777, mode=0o777)
    for name in ("group", "anyone", "file", "all"):
        folder = str(tmp_path / name / "bin")
        assert player_exec.mac_program("ffmpeg", (folder,), platform="darwin") is None, name
    # The admin group's (Homebrew's prefix is ug=rwx, group admin; its
    # members may sudo): its write is no other account's.
    monkeypatch.setattr(player_exec, "MAC_ADMIN_GID", group)
    for name in ("group", "file"):
        folder = str(tmp_path / name / "bin")
        assert player_exec.mac_program("ffmpeg", (folder,), platform="darwin") \
            == os.path.join(folder, "ffmpeg"), name
    for name in ("anyone", "all"):
        folder = str(tmp_path / name / "bin")
        assert player_exec.mac_program("ffmpeg", (folder,), platform="darwin") is None, \
            f"{name}: others may write it, admin's group or not"
    monkeypatch.setattr(player_exec, "MAC_ADMIN_GID", group + 1)
    # The first safe one, in the order given; one not executable, a folder
    # named ffmpeg, none at all: passed over.
    (tmp_path / "plain").mkdir()
    (tmp_path / "plain" / "ffmpeg").write_text("")
    (tmp_path / "plain" / "ffmpeg").chmod(0o644)
    (tmp_path / "dir" / "ffmpeg").mkdir(parents=True)
    folders = tuple(str(tmp_path / n / "bin") for n in ("group", "file")) + (
        str(tmp_path / "plain"), str(tmp_path / "dir"), str(tmp_path / "none"),
        str(tmp_path / "brew" / "bin"))
    assert player_exec.mac_program("ffmpeg", folders, platform="darwin") == good


def test_homebrew_s_link_into_its_cellar_is_judged_by_the_file_it_leads_to(tmp_path):
    cellar = _program(tmp_path / "Cellar" / "ffmpeg" / "7.1" / "bin")
    bin_ = tmp_path / "bin"
    bin_.mkdir(mode=0o755)
    (bin_ / "ffmpeg").symlink_to(cellar)
    assert player_exec.mac_program("ffmpeg", (str(bin_),), platform="darwin") \
        == str(bin_ / "ffmpeg")
    os.chmod(cellar, 0o777)
    assert player_exec.mac_program("ffmpeg", (str(bin_),), platform="darwin") is None


@pytest.mark.skipif(not hasattr(os, "chown") or os.getuid() != 0,
                    reason="giving a file to the admin group needs root")
def test_homebrew_s_bin_as_its_installer_leaves_it(tmp_path):
    """drwxrwxr-x user:admin (gid 80), and the same for the file: found -
    775 with another group, or 777, never."""
    folder = tmp_path / "bin"
    path = _program(folder, folder_mode=0o775, mode=0o775)
    for p in (folder, path):
        os.chown(p, os.getuid(), 80)
    assert player_exec.MAC_ADMIN_GID == 80
    assert player_exec.mac_program("ffmpeg", (str(folder),), platform="darwin") == path
    os.chown(folder, os.getuid(), 81)
    assert player_exec.mac_program("ffmpeg", (str(folder),), platform="darwin") is None
    os.chown(folder, os.getuid(), 80)
    os.chown(path, os.getuid(), 81)
    assert player_exec.mac_program("ffmpeg", (str(folder),), platform="darwin") is None
    os.chown(path, os.getuid(), 80)
    os.chmod(path, 0o777)
    assert player_exec.mac_program("ffmpeg", (str(folder),), platform="darwin") is None
    os.chmod(path, 0o775)
    os.chmod(folder, 0o777)
    assert player_exec.mac_program("ffmpeg", (str(folder),), platform="darwin") is None


@pytest.mark.skipif(not hasattr(os, "chown") or os.getuid() != 0,
                    reason="giving a file to another account needs root")
def test_another_account_s_ffmpeg_is_never_started(tmp_path):
    folder = tmp_path / "bin"
    path = _program(folder)
    os.chown(path, 4321, 4321)
    assert player_exec.mac_program("ffmpeg", (str(folder),), platform="darwin") is None
    os.chown(path, 0, 0)
    os.chown(folder, 4321, 4321)
    assert player_exec.mac_program("ffmpeg", (str(folder),), platform="darwin") is None
    os.chown(folder, os.getuid(), os.getgid())
    assert player_exec.mac_program("ffmpeg", (str(folder),), platform="darwin") == path


def test_the_mac_folders_are_homebrew_s_and_macports():
    assert player_exec.MAC_FOLDERS == ("/opt/homebrew/bin", "/usr/local/bin", "/opt/local/bin")


def test_the_app_s_own_ffmpeg_first_then_the_path_then_homebrew_s(tmp_path, monkeypatch):
    app = tmp_path / "dopeIPTV.app" / "Contents"
    bundled = _program(app / "Frameworks")
    on_path = _program(tmp_path / "path")
    brew = _program(tmp_path / "brew")
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(player_exec, "MAC_FOLDERS", (str(tmp_path / "brew"),))
    monkeypatch.setenv("PATH", str(tmp_path / "path"))
    monkeypatch.delenv("DOPE_WITHOUT_MPV", raising=False)
    assert RecordingManager.ffmpeg() is None, "nothing looks for it unless asked to"
    monkeypatch.setenv("DOPE_WITHOUT_MPV", "0")
    # The Mac app: PyInstaller's sys._MEIPASS is Contents/Frameworks.
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(app / "Frameworks"), raising=False)
    monkeypatch.setattr(sys, "executable", str(app / "MacOS" / "dopeiptv"))
    assert RecordingManager.ffmpeg() == bundled
    monkeypatch.delattr(sys, "frozen")
    assert RecordingManager.ffmpeg() == on_path, "a checkout: the PATH's"
    monkeypatch.setenv("PATH", str(tmp_path / "nothing"))
    assert RecordingManager.ffmpeg() == brew, "Terminal's PATH without Homebrew's bin"
    os.chmod(tmp_path / "brew", 0o775)
    assert RecordingManager.ffmpeg() is None, "a folder its group may write to: none"
    monkeypatch.setattr(sys, "platform", "linux")
    os.chmod(tmp_path / "brew", 0o755)
    assert RecordingManager.ffmpeg() is None, "never looked for there on Linux"
    assert player_exec.bundled_program("ffmpeg") is None


def test_the_demo_s_first_lines_say_what_a_mac_asks_and_what_is_missing():
    mac = headless.demo_notes(["--server", "--demo"], platform="darwin",
                              player=lambda: False, has_module=lambda _n: False)
    assert [level for level, _ in mac] == [logging.INFO, logging.WARNING, logging.WARNING]
    asks, no_player, no_crypto = (line for _, line in mac)
    for words in ("Local Network", "Privacy & Security", "firewall", "same Wi-Fi"):
        assert words in asks, words
    assert "HLS channels will not play" in no_player and "ffmpeg" not in no_player
    assert "API for paired devices is off" in no_crypto and "Intel Mac" in no_crypto
    linux = headless.demo_notes(["--server", "--demo"], platform="linux",
                                player=lambda: False, has_module=lambda _n: False)
    assert [line for _, line in linux] == [
        no_player,
        no_crypto.replace(" (an Intel Mac has no wheel of it)", "")]
    assert headless.demo_notes(["--server", "--demo"], platform="linux",
                               player=lambda: True,
                               has_module=lambda _n: True) == []
    assert headless.demo_notes(["--server", "--demo", "--no-api"], platform="linux",
                               player=lambda: True,
                               has_module=lambda _n: False) == [], \
        "no API asked for: the package is not missed"
    only_mac = headless.demo_notes(["--server", "--demo"], platform="darwin",
                                   player=lambda: True,
                                   has_module=lambda _n: True)
    assert len(only_mac) == 1 and only_mac[0][0] == logging.INFO


@pytest.mark.parametrize("given", ["link", "real"])
def test_its_own_folder_goes_where_the_temporary_folder_is_behind_a_link(
        tmp_path, monkeypatch, given):
    """macOS's TMPDIR is /var/folders/.../T/, and /var a link to
    /private/var: the folder's own path and the temporary folder compared as
    real paths, whichever spelling each comes in."""
    real = tmp_path / "private" / "var" / "folders" / "xy" / "T"
    real.mkdir(parents=True)
    (tmp_path / "var").symlink_to(tmp_path / "private" / "var")
    linked = tmp_path / "var" / "folders" / "xy" / "T"
    monkeypatch.setattr(tempfile, "tempdir", str(linked if given == "link" else real))
    folder = demo_folder.make()
    other = linked if given == "real" else real
    folder = demo_folder.DemoFolder(str(other / os.path.basename(folder.path)), own=True)
    (tmp_path / "private" / "var" / "folders" / "xy" / "T" / os.path.basename(folder.path)
     / "keep.txt").write_text("x")
    assert demo_folder.remove(folder)
    assert os.listdir(real) == []
    # Never a folder elsewhere, whatever its name.
    away = tmp_path / "away"
    away.mkdir()
    lookalike = away / (demo_folder.PREFIX + "x")
    lookalike.mkdir(mode=0o700)
    (lookalike / demo_folder.MARK).write_text("")
    assert not demo_folder.remove(demo_folder.DemoFolder(str(lookalike), own=True))
    assert lookalike.is_dir() and stat.S_ISDIR(os.lstat(lookalike).st_mode)
