"""Updating a running AppImage in place.

"Download the update" left two files and a dock icon still starting the
old one - the menu entry names the exact file. The app now fetches the
new AppImage itself, and nothing on disk changes until the download has
matched GitHub's checksum and the new file has passed its own start-up
check. These run the real code against fake AppImages (shell scripts that
pass or fail --self-check) and a fake download.
"""
from __future__ import annotations

import base64
import hashlib
import os
import sys
from pathlib import Path

import pytest

from dopeiptv.core import desktop_entry, ed25519, selfupdate, standby, updates
from dopeiptv.core.selfupdate import UpdateError
from dopeiptv.i18n import tr

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"),
                                reason="AppImages are Linux-only")

# A release signing key for these tests only (the app carries the real one).
TEST_SEED = bytes(range(32))
TEST_KEY = base64.b64encode(ed25519.public_key(TEST_SEED)).decode()


@pytest.fixture(autouse=True)
def running_1_2_14(monkeypatch):
    """These tests run as 1.2.14: an installer asks which version runs
    before it takes a release (selfupdate.refuse_older)."""
    monkeypatch.setattr(selfupdate, "VERSION", "1.2.14")


def signed(release: dict) -> dict:
    """*release* with a checksum list of its assets, signed with TEST_SEED."""
    sums = "".join(f"{a['digest'].split(':', 1)[1]}  {a['name']}\n"
                   for a in release["assets"] if str(a.get("digest", "")).startswith("sha256:"))
    sig = base64.b64encode(ed25519.sign(TEST_SEED, sums.encode())).decode()
    return dict(release, sums=sums, sums_sig=sig)


GOOD = b"#!/bin/sh\n[ \"$1\" = --self-check ] && exit 0\nexit 0\n"
BROKEN = b"#!/bin/sh\nexit 1\n"


class _Resp:
    def __init__(self, body: bytes) -> None:
        self.body = body
        self.headers = {"Content-Length": str(len(body))}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def raise_for_status(self) -> None:
        pass

    def iter_content(self, chunk_size: int):
        for i in range(0, len(self.body), chunk_size):
            yield self.body[i:i + chunk_size]


def _from_the_appimage(monkeypatch, mount: str = "/tmp/.mount_dopeIPTVtest") -> None:
    """This process runs from the AppImage APPIMAGE names: frozen, its
    program inside the mount APPDIR names, as AppRun starts it
    (core/standby.this_appimage)."""
    monkeypatch.setenv("APPDIR", mount)
    monkeypatch.setattr(standby, "_this_process",
                        lambda: (True, f"{mount}/usr/dopeiptv/dopeiptv"))


@pytest.fixture
def env(tmp_path, monkeypatch):
    apps = tmp_path / "Downloads"
    apps.mkdir()
    current = apps / "dopeIPTV-1.2.14-x86_64.AppImage"
    current.write_bytes(GOOD)
    current.chmod(0o755)
    monkeypatch.setenv("APPIMAGE", str(current))
    _from_the_appimage(monkeypatch)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(selfupdate.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(selfupdate, "UPDATE_KEYS", (TEST_KEY,))
    served: dict = {}

    class _Requests:
        @staticmethod
        def get(url, **_kw):
            return _Resp(served[url])

    monkeypatch.setattr(selfupdate, "requests", _Requests)
    return current, served


def _release(served: dict, body: bytes, version: str = "1.2.15",
             digest: str | None = None) -> dict:
    name = f"dopeIPTV-{version}-x86_64.AppImage"
    url = f"https://example.invalid/{name}"
    served[url] = body
    sha = digest or "sha256:" + hashlib.sha256(body).hexdigest()
    return signed({"tag": f"v{version}", "assets": [
        {"name": f"dopeIPTV-{version}-aarch64.AppImage", "url": url + "-arm",
         "size": 1, "digest": ""},
        {"name": name, "url": url, "size": len(body), "digest": sha}]})


def _leftovers(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir())


def test_installs_beside_the_old_one_and_moves_the_menu_entry(env):
    current, served = env
    assert selfupdate.can_self_update()
    assert desktop_entry.install()
    entry = desktop_entry.entry_path().read_text(encoding="utf-8")
    new = selfupdate.install(_release(served, GOOD), "1.2.14")
    assert new == current.with_name("dopeIPTV-1.2.15-x86_64.AppImage")
    assert new.read_bytes() == GOOD and os.access(new, os.X_OK)
    assert current.exists(), "the old file goes only once the new one ran"
    assert _leftovers(current.parent) == [current.name, new.name]
    # The entry starts the launcher, which now starts the new file; the
    # entry itself unchanged (a shell would take the open window for
    # another app's) and still opening dopeiptv:// links.
    assert desktop_entry.entry_path().read_text(encoding="utf-8") == entry
    assert f"Exec={desktop_entry.launcher()} %u\n" in entry
    assert os.readlink(desktop_entry.launcher()) == str(new.resolve())

    # The new version, started, removes the old one.
    assert selfupdate.take_pending_cleanup(str(current), new)
    assert not current.exists()


def test_an_update_moves_the_server_s_start_with_the_computer_along(env, tmp_path, monkeypatch):
    """A systemd unit of ours that starts the old file starts the new one
    (core/server_autostart.keep_up) - reloaded, not enabled again nor
    started."""
    from dopeiptv.core import server_autostart as sa
    current, served = env
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    calls = tmp_path / "systemctl.log"
    (bin_ / "systemctl").write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$FAKE_SYSTEMCTL_LOG"\n')
    (bin_ / "systemctl").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("FAKE_SYSTEMCTL_LOG", str(calls))
    monkeypatch.setattr(sa, "has_systemd", lambda: True)
    monkeypatch.delenv("FLATPAK_ID", raising=False)
    assert sa.enable("linux", argv=[str(current), "--server"]) == sa.Done(True)
    new = selfupdate.install(_release(served, GOOD), "1.2.14")
    unit = sa.unit_path()
    assert sa.read_unit(unit.read_bytes()).argv == [str(new), "--server"]
    assert calls.read_text().splitlines() == [
        "--user daemon-reload", f"--user enable {sa.UNIT}", "--user daemon-reload"]


def test_a_failing_autostart_hook_never_fails_an_update(env, monkeypatch):
    """Nothing raises out of install() after the swap: the server's start
    with the computer following the new file is a courtesy
    (selfupdate.move_autostart)."""
    from dopeiptv.core import server_autostart as sa
    current, served = env

    def boom(*_a, **_k):
        raise RuntimeError("the unit's folder went away")
    monkeypatch.setattr(sa, "keep_up", boom)
    new = selfupdate.install(_release(served, GOOD), "1.2.14")
    assert new.is_file() and new.read_bytes() == GOOD
    assert selfupdate.move_autostart(new, current) is False


def test_a_corrupt_download_changes_nothing(env):
    current, served = env
    rel = _release(served, GOOD, digest="sha256:" + "0" * 64)
    with pytest.raises(UpdateError, match="checksum"):
        selfupdate.install(rel, "1.2.14")
    assert _leftovers(current.parent) == [current.name]


def test_a_new_version_that_does_not_start_changes_nothing(env):
    current, served = env
    assert desktop_entry.install()
    before = desktop_entry.entry_path().read_text(encoding="utf-8")
    with pytest.raises(UpdateError, match="start-up check"):
        selfupdate.install(_release(served, BROKEN), "1.2.14")
    assert _leftovers(current.parent) == [current.name]
    assert desktop_entry.entry_path().read_text(encoding="utf-8") == before


def test_a_renamed_appimage_is_replaced_under_its_own_name(env, monkeypatch):
    current, served = env
    mine = current.with_name("dopeIPTV.AppImage")
    current.rename(mine)
    monkeypatch.setenv("APPIMAGE", str(mine))
    body = GOOD + b"# 1.2.15\n"
    assert selfupdate.install(_release(served, body), "1.2.14") == mine
    assert mine.read_bytes() == body
    assert _leftovers(mine.parent) == [mine.name]


def test_no_asset_for_this_machine(env, monkeypatch):
    _current, served = env
    monkeypatch.setattr(selfupdate.platform, "machine", lambda: "riscv64")
    assert not selfupdate.can_self_update()
    with pytest.raises(UpdateError):
        selfupdate.install(_release(served, GOOD), "1.2.14")


def test_an_appimage_only_inherited_is_not_this_copy_s(env, monkeypatch, tmp_path):
    """The AppImage runtime hands APPIMAGE and APPDIR on to every program
    started under it: a .deb copy (frozen, its program outside that mount)
    or a checkout started from that AppImage's terminal took that AppImage
    for itself - and would have replaced it with an update, and restarted
    into it."""
    current, _served = env
    seen = {}

    class Popen:
        def __init__(self, argv, env=None, **kw):
            seen["env"] = env

    monkeypatch.setattr(selfupdate.subprocess, "Popen", Popen)
    for process in ((True, "/opt/dopeiptv/dopeiptv"), (False, sys.executable)):
        monkeypatch.setattr(standby, "_this_process", lambda p=process: p)
        assert selfupdate.appimage_path() is None
        assert not selfupdate.can_self_update()
        selfupdate.restart_into(tmp_path / "dopeIPTV.AppImage", pid=1)
        assert "DOPEIPTV_RESTARTED_FROM" not in seen["env"]
    # The AppImage itself, as AppRun starts it: as before.
    _from_the_appimage(monkeypatch)
    assert selfupdate.appimage_path() == current


def test_not_an_appimage(monkeypatch):
    monkeypatch.delenv("APPIMAGE", raising=False)
    assert selfupdate.appimage_path() is None
    assert not selfupdate.can_self_update()


def _entry(text: str) -> None:
    p = desktop_entry.entry_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def test_menu_entry_follows_a_replaced_appimage_only(env, tmp_path):
    current, _served = env
    gone = tmp_path / "Downloads" / "dopeIPTV-1.2.11-x86_64.AppImage"
    _entry(f"[Desktop Entry]\nExec={gone}\nX-dopeIPTV-Generated=true\n")
    assert selfupdate.repoint_desktop_entry(current)
    # Onto the launcher, once; from then on an update moves only the link.
    link = desktop_entry.launcher()
    assert f"Exec={link}\n" in desktop_entry.entry_path().read_text(encoding="utf-8")
    assert os.readlink(link) == str(current.resolve())

    # Pointing at another file that still exists is the user's choice.
    other = tmp_path / "Downloads" / "dopeIPTV-old.AppImage"
    other.write_bytes(GOOD)
    _entry(f"[Desktop Entry]\nExec={other}\nX-dopeIPTV-Generated=true\n")
    assert not selfupdate.repoint_desktop_entry(current)

    # Someone else's entry is never touched.
    _entry(f"[Desktop Entry]\nExec={gone}\n")
    assert not selfupdate.repoint_desktop_entry(current)


def test_menu_entry_quotes_a_path_with_spaces(env, tmp_path, monkeypatch):
    _current, _served = env
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "my data"))
    spaced = tmp_path / "My Apps" / "dopeIPTV-1.2.15-x86_64.AppImage"
    spaced.parent.mkdir()
    spaced.write_bytes(GOOD)
    _entry("[Desktop Entry]\nExec=/gone/dopeIPTV.AppImage\n"
           "X-dopeIPTV-Generated=true\n")
    assert selfupdate.repoint_desktop_entry(spaced)
    assert f'Exec="{desktop_entry.launcher()}"\n' in desktop_entry.entry_path().read_text(
        encoding="utf-8")


def test_cleanup_only_removes_an_old_appimage(tmp_path):
    running = tmp_path / "dopeIPTV-1.2.15-x86_64.AppImage"
    running.write_bytes(GOOD)
    stranger = tmp_path / "notes.txt"
    stranger.write_text("keep")
    assert not selfupdate.take_pending_cleanup(str(stranger), running)
    assert not selfupdate.take_pending_cleanup(str(running), running)
    assert stranger.exists() and running.exists()


def test_release_lookup_returns_the_assets(monkeypatch):
    class _R:
        def raise_for_status(self):
            pass

        def json(self):
            return {"tag_name": "v1.2.15", "assets": [
                {"name": "dopeIPTV-1.2.15-x86_64.AppImage",
                 "browser_download_url": "https://x/a", "size": 5,
                 "digest": "sha256:" + "a" * 64}, "junk"]}

    class _Requests:
        @staticmethod
        def get(*_a, **_k):
            return _R()

    monkeypatch.setattr(updates, "requests", _Requests)
    rel = updates.fetch_latest_release()
    assert rel["tag"] == "v1.2.15"
    assert rel["assets"] == [{"name": "dopeIPTV-1.2.15-x86_64.AppImage",
                              "url": "https://x/a", "size": 5,
                              "digest": "sha256:" + "a" * 64}]


NO_PLAYER = (b"#!/bin/sh\necho '[dopeIPTV] 1.2.15 starting'\n"
             b"echo 'self-check: embedded playback DISABLED' >&2\nexit 1\n")


def test_a_machine_without_the_player_can_still_update(env):
    """Where the built-in player cannot load (no 3D graphics), every version
    fails --self-check, the running one included - that must not block
    updates for good, as long as the new one does start."""
    current, served = env
    current.write_bytes(b"#!/bin/sh\nexit 1\n")
    new = selfupdate.install(_release(served, NO_PLAYER), "1.2.14")
    assert new.read_bytes() == NO_PLAYER


def test_a_new_version_worse_than_the_running_one_is_refused(env):
    current, served = env              # the running one passes its check
    with pytest.raises(UpdateError, match="start-up check"):
        selfupdate.install(_release(served, NO_PLAYER), "1.2.14")
    assert _leftovers(current.parent) == [current.name]


def test_the_new_version_cleans_up_after_the_update(env, monkeypatch):
    """Started for the first time, the new version removes the old file the
    updater left behind, and the button offers to update in place."""
    from types import SimpleNamespace

    from dopeiptv.i18n import tr
    from dopeiptv.ui.mw_updates import _UpdatesMixin

    current, _served = env
    new = current.with_name("dopeIPTV-1.2.15-x86_64.AppImage")
    new.write_bytes(GOOD)
    monkeypatch.setenv("APPIMAGE", str(new))
    store = {"selfupdate_old_path": str(current)}
    w = SimpleNamespace(settings=SimpleNamespace(
        value=lambda k, d=None: store.get(k, d),
        setValue=store.__setitem__, remove=lambda k: store.pop(k, None)))

    assert _UpdatesMixin._update_action_label(w) == tr("update_now")
    _UpdatesMixin._finish_self_update(w)
    assert not current.exists() and new.exists()
    assert "selfupdate_old_path" not in store

    monkeypatch.delenv("APPIMAGE")
    assert _UpdatesMixin._update_action_label(w) == tr("about_download")


def test_a_failed_update_says_why(monkeypatch):
    """Closing Qt's progress dialog emitted canceled, so every failure was
    taken for the user's own cancel and nothing was shown at all. The
    update dialog says why, and a cancel stays quiet."""
    import os as _os
    _os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication, QWidget

    from dopeiptv.ui import mw_updates
    from dopeiptv.ui.dialogs import UpdateDialog
    from dopeiptv.ui.mw_updates import _UpdatesMixin

    app = QApplication.instance() or QApplication([])   # noqa: F841 - kept alive

    class _Win(_UpdatesMixin, QWidget):
        pool = None

    monkeypatch.setattr(mw_updates, "run_async",
                        lambda _pool, _work, _done, fail: fail(
                            UpdateError("checksum mismatch")))
    w = _Win()
    w._self_update()
    dlg = w.findChildren(UpdateDialog)[-1]
    assert dlg.mode() == "done" and "checksum mismatch" in dlg._body.text()
    assert dlg._title.text() == tr("update_failed_title")
    assert not w._self_updating

    def cancelled(_pool, _work, _done, fail):
        w.findChildren(UpdateDialog)[-1]._first.click()     # Cancel
        fail(UpdateError("cancelled"))

    monkeypatch.setattr(mw_updates, "run_async", cancelled)
    w._self_update()
    assert w.findChildren(UpdateDialog)[-1].mode() == "cancelled"


def test_the_update_dialog_offers_the_restart_and_acts_on_it(monkeypatch, tmp_path):
    """Ready: the version without its v, Restart now (Install now where the
    installer runs) and Later; Restart now restarts into the new version,
    Later leaves the Mac's in place for when the app quits."""
    import os as _os
    import types
    _os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtCore import QSettings
    from PyQt6.QtWidgets import QApplication, QWidget

    from dopeiptv.ui import mw_updates
    from dopeiptv.ui.dialogs import UpdateDialog
    from dopeiptv.ui.mw_updates import _UpdatesMixin

    app = QApplication.instance() or QApplication([])   # noqa: F841 - kept alive
    calls: list = []

    class _Win(_UpdatesMixin, QWidget):
        pool = None
        settings = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)

        def close(self):
            calls.append("closed")

    for key, button in (("update_ready_restart", "update_restart_now"),
                        ("update_ready_install", "update_install_now")):
        fake = types.SimpleNamespace(
            DONE_KEY=key, VERIFY_KEY=None,
            restart_into=lambda new, pid=None: calls.append(("restart", new)),
            on_exit=lambda new, pid=None: calls.append(("on_exit", new)))
        monkeypatch.setattr(mw_updates, "_updater", lambda fake=fake: fake)
        monkeypatch.setattr(mw_updates, "run_async",
                            lambda _p, _w, done, _f: done(("v1.4.5.83", None, tmp_path / "new")))
        calls.clear()
        w = _Win()
        w._self_update()
        dlg = w.findChildren(UpdateDialog)[-1]
        assert dlg.mode() == "ready"
        assert dlg._title.text() == tr("update_ready_title", version="1.4.5.83")
        assert dlg._first.text() == tr(button) and dlg._second.text() == tr("update_later")
        dlg._first.click()
        assert calls == [("restart", tmp_path / "new"), "closed"]

    calls.clear()
    w = _Win()
    w._self_update()
    w.findChildren(UpdateDialog)[-1]._second.click()            # Later
    assert calls == [("on_exit", tmp_path / "new")]


def test_an_update_that_is_gone_or_changed_says_so_and_is_offered_again(monkeypatch, tmp_path):
    """An installer an antivirus took, or another copy's start cleared away,
    ended in an error report with the update's banner gone for good."""
    import types
    from PyQt6.QtCore import QSettings
    from PyQt6.QtWidgets import QApplication, QWidget

    from dopeiptv.ui import mw_updates
    from dopeiptv.ui.dialogs import UpdateDialog

    app = QApplication.instance() or QApplication([])   # noqa: F841 - kept alive
    calls: list = []

    class _Win(mw_updates._UpdatesMixin, QWidget):
        pool = None
        settings = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)

        def close(self):
            calls.append("closed")

        def _show_update_banner(self, tag):
            calls.append(("banner", tag))
    refusal = [UpdateError("upd_err_checksum")]

    def restart(new, pid=None):
        if refusal:
            raise refusal.pop()
    setup = tmp_path / "setup.exe"
    setup.write_bytes(b"x")
    fake = types.SimpleNamespace(DONE_KEY="update_ready_install", VERIFY_KEY=None,
                                 restart_into=restart, cleanup=lambda: None)
    monkeypatch.setattr(mw_updates, "_updater", lambda: fake)
    monkeypatch.setattr(mw_updates, "run_async",
                        lambda _p, _w, done, _f: done(("v1.4.5", None, setup)))
    w = _Win()
    w._self_update()
    dlg = w.findChildren(UpdateDialog)[-1]
    dlg._first.click()
    assert dlg.mode() == "done" and dlg._title.text() == tr("update_failed_title")
    assert tr("upd_err_checksum") in dlg._body.text() and tr("update_nothing_changed") in dlg._body.text()
    assert calls == [("banner", "v1.4.5")]
    assert w.settings.value("update_banner_dismissed", "") == ""
    # What waits is kept young while the window runs, update checks or not.
    os.utime(setup, (1_700_000_000, 1_700_000_000))
    w.settings.setValue("check_updates", "false")
    assert selfupdate.left_behind(setup)
    w._update_tick()
    assert not selfupdate.left_behind(setup)
    w._self_update()
    w.findChildren(UpdateDialog)[-1]._first.click()
    assert calls[1:] == ["closed"] and w.settings.value("update_banner_dismissed") == "v1.4.5"


def test_the_restart_keeps_the_entry_it_was_launched_from(monkeypatch, tmp_path):
    """The new version names its window after the entry the old one was
    started from (desktop_entry.launched_app_id), so the restart must hand
    that on - or the window comes up beside the pinned icon, not in it."""
    seen = {}

    class Popen:
        def __init__(self, argv, env=None, **kw):
            seen["env"] = env

    monkeypatch.setattr(selfupdate.subprocess, "Popen", Popen)
    monkeypatch.setenv("GIO_LAUNCHED_DESKTOP_FILE", "/x/applications/a.desktop")
    monkeypatch.setenv("APPIMAGE", "/old/dopeIPTV.AppImage")
    _from_the_appimage(monkeypatch)
    selfupdate.restart_into(tmp_path / "dopeIPTV.AppImage", pid=1)
    assert seen["env"]["GIO_LAUNCHED_DESKTOP_FILE"] == "/x/applications/a.desktop"
    assert "APPIMAGE" not in seen["env"]
    # And the file it came from: a tool's entry naming that one is the pin.
    assert seen["env"]["DOPEIPTV_RESTARTED_FROM"] == "/old/dopeIPTV.AppImage"


def _asset(name="dopeIPTV-1.4.6-x86_64.AppImage", digest="sha256:" + "ab" * 32):
    return {"name": name, "url": f"https://dopeiptv.org/dl.php?f={name}", "size": 3, "digest": digest}


class _Got:
    def __init__(self, body: bytes):
        self.content = body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def raise_for_status(self):
        pass

    def iter_content(self, chunk_size: int):
        for i in range(0, len(self.content), chunk_size):
            yield self.content[i:i + chunk_size]


def _github_has(monkeypatch, rel: dict | None) -> list:
    """GitHub's copy of the release's signed list - *rel*'s, or none."""
    asked: list = []

    def get(url, **_kw):
        asked.append(url)
        if rel is None:
            raise OSError("no network")
        return _Got(rel["sums"].encode() if url.endswith("/SHA256SUMS") else rel["sums_sig"].encode())

    monkeypatch.setattr(selfupdate.requests, "get", get)
    return asked


def test_only_a_checksum_list_signed_with_the_apps_key_is_trusted(monkeypatch):
    monkeypatch.setattr(selfupdate, "UPDATE_KEYS", (TEST_KEY,))
    _github_has(monkeypatch, None)
    real = "cd" * 32
    rel = signed({"tag": "v1.4.6", "assets": [_asset(digest="sha256:" + real)]})
    # What the site's own JSON says is replaced by the signed list's.
    got = selfupdate.signed_asset(rel, _asset(digest="sha256:" + "00" * 32))
    assert got["digest"] == "sha256:" + real
    # A list changed after signing - a site taken over - is refused.
    forged = dict(rel, sums=rel["sums"].replace(real, "ee" * 32))
    with pytest.raises(UpdateError, match="not signed"):
        selfupdate.signed_asset(forged, _asset())
    # Signed with another key: refused.
    other = base64.b64encode(ed25519.sign(bytes(32), rel["sums"].encode())).decode()
    with pytest.raises(UpdateError, match="not signed"):
        selfupdate.signed_asset(dict(rel, sums_sig=other), _asset())
    # A file the signed list does not name: refused.
    with pytest.raises(UpdateError, match="not signed"):
        selfupdate.signed_asset(rel, _asset(name="dopeIPTV-1.4.6-evil.AppImage"))


def test_without_the_list_on_the_site_it_comes_from_github(monkeypatch):
    monkeypatch.setattr(selfupdate, "UPDATE_KEYS", (TEST_KEY,))
    rel = signed({"tag": "v1.4.5.90", "assets": [_asset(name="dopeIPTV-1.4.5.90-x86_64.AppImage")]})
    asked = _github_has(monkeypatch, rel)
    got = selfupdate.signed_asset({"tag": "v1.4.5.90"}, _asset(name="dopeIPTV-1.4.5.90-x86_64.AppImage"))
    assert got["digest"].startswith("sha256:")
    assert asked == ["https://github.com/slimture/dopeIPTV/releases/download/nightly-1.4.5.90/SHA256SUMS",
                     "https://github.com/slimture/dopeIPTV/releases/download/nightly-1.4.5.90/SHA256SUMS.sig"]

    _github_has(monkeypatch, None)
    with pytest.raises(UpdateError, match="not signed"):
        selfupdate.signed_asset({"tag": "v1.4.6"}, _asset())


def test_a_stale_list_on_the_site_falls_back_to_githubs(monkeypatch):
    # The site still has the list from before a file was rebuilt (or a
    # garbled one): GitHub's signed list decides, and the site's is not
    # fetched again.
    monkeypatch.setattr(selfupdate, "UPDATE_KEYS", (TEST_KEY,))
    name = "dopeIPTV-1.4.6-x86_64.AppImage"
    old = signed({"tag": "v1.4.6", "assets": [_asset(name="dopeIPTV-1.4.5-x86_64.AppImage")]})
    new = signed({"tag": "v1.4.6", "assets": [_asset(name=name, digest="sha256:" + "cd" * 32)]})
    asked = _github_has(monkeypatch, new)
    assert selfupdate.signed_asset(old, _asset(name=name))["digest"] == "sha256:" + "cd" * 32
    assert len(asked) == 2
    garbled = dict(new, sums_sig="not base64!")
    assert selfupdate.signed_asset(garbled, _asset(name=name))["digest"] == "sha256:" + "cd" * 32
    # A good list on the site needs nothing from GitHub.
    asked.clear()
    selfupdate.signed_asset(new, _asset(name=name))
    assert asked == []


def test_nothing_is_fetched_without_https_or_a_checksum(monkeypatch, tmp_path):
    def get(*_a, **_k):
        raise AssertionError("nothing may be fetched")

    monkeypatch.setattr(selfupdate.requests, "get", get)
    with pytest.raises(UpdateError, match="https"):
        selfupdate.download(dict(_asset(), url="http://dopeiptv.org/x"), tmp_path / "x")
    with pytest.raises(UpdateError, match="checksum"):
        selfupdate.download(_asset(digest=""), tmp_path / "x")


def test_the_release_keys_are_ed25519_public_keys():
    # A release cannot go out without one: tools/sign_sums.py refuses a
    # secret whose public half is not here.
    from dopeiptv.core.update_keys import UPDATE_KEYS
    for k in UPDATE_KEYS:
        assert len(base64.b64decode(k, validate=True)) == 32


def test_a_build_without_a_key_takes_no_update(monkeypatch):
    """No release key, no signature to check: the update stops rather than
    trust a checksum from the same site that offers the file."""
    monkeypatch.setattr(selfupdate, "UPDATE_KEYS", ())
    with pytest.raises(selfupdate.UpdateError) as e:
        selfupdate.signed_asset({"tag": "v1.4.6"}, _asset())
    assert e.value.key == "upd_err_unsigned"


class _Hop:
    """A redirect to *where*."""
    is_redirect = True

    def __init__(self, where: str):
        self.headers = {"Location": where}

    def close(self):
        pass


def test_a_download_follows_redirects_only_over_https(monkeypatch, tmp_path):
    body = b"new version"
    asset = _asset(digest="sha256:" + hashlib.sha256(body).hexdigest())
    asset["size"] = len(body)
    asked: list = []
    hops = {asset["url"]: _Hop("https://github.com/x/releases/download/v1/f"),
            "https://github.com/x/releases/download/v1/f": _Hop("/storage/f")}

    def get(url, **kw):
        asked.append((url, kw.get("allow_redirects"), kw["headers"].get("X-dopeIPTV-Build")))
        return hops.get(url) or _Resp(body)

    monkeypatch.setattr(selfupdate.requests, "get", get)
    selfupdate.download(asset, tmp_path / "f")
    assert (tmp_path / "f").read_bytes() == body
    assert [u for u, _r, _b in asked] == [asset["url"], "https://github.com/x/releases/download/v1/f",
                                          "https://github.com/storage/f"]
    assert all(r is False for _u, r, _b in asked), "requests follows no redirect by itself"
    assert asked[0][2] and not asked[1][2], "the build's kind goes to dopeiptv.org alone"

    # A redirect to plain http is not followed, and nothing is left behind.
    hops["https://github.com/x/releases/download/v1/f"] = _Hop("http://github.com/storage/f")
    asked.clear()
    with pytest.raises(UpdateError, match="https"):
        selfupdate.download(asset, tmp_path / "g")
    assert len(asked) == 2 and not (tmp_path / "g").exists()

    # Nor round and round.
    hops[asset["url"]] = _Hop(asset["url"])
    with pytest.raises(UpdateError, match="redirects"):
        selfupdate.download(asset, tmp_path / "h")


def test_a_download_stops_once_it_is_larger_than_the_file(monkeypatch, tmp_path):
    body = b"x" * (3 << 16)
    asset = _asset(digest="sha256:" + hashlib.sha256(body[:10]).hexdigest())
    asset["size"] = 10
    read: list = []

    class _Endless(_Resp):
        def iter_content(self, chunk_size):
            for chunk in super().iter_content(chunk_size):
                read.append(len(chunk))
                yield chunk

    monkeypatch.setattr(selfupdate.requests, "get", lambda url, **kw: _Endless(body))
    with pytest.raises(UpdateError, match="damaged"):
        selfupdate.download(asset, tmp_path / "f")
    assert len(read) == 1, "it stopped at the first chunk past the size"
    assert not (tmp_path / "f").exists()
    # With no size given, the cap is DOWNLOAD_MAX.
    monkeypatch.setattr(selfupdate, "DOWNLOAD_MAX", 1 << 16)
    read.clear()
    with pytest.raises(UpdateError, match="damaged"):
        selfupdate.download(dict(asset, size=0), tmp_path / "f")
    assert len(read) == 2


def test_githubs_checksum_list_is_read_no_further_than_a_megabyte(monkeypatch):
    monkeypatch.setattr(selfupdate.requests, "get", lambda url, **kw: _Got(b"0" * (2 << 20)))
    with pytest.raises(ValueError, match="too large"):
        selfupdate._github_file("v1.6.8", "SHA256SUMS")

# -- hardening: no step back, a file of our own, a download that ends -----------------

@pytest.mark.parametrize("version", ["1.2.14", "1.2.13", "1.0.0", "1.2.14.7"])
def test_a_release_that_is_not_newer_is_never_installed(env, version):
    """Whatever offered it: a release signed long ago stays signed, so the
    installer itself asks which version runs. 1.2.14.7 is a test build of
    the running release's number - newer, so taken; the rest are not."""
    current, served = env
    rel = _release(served, GOOD, version=version)
    if version == "1.2.14.7":
        assert selfupdate.install(rel, "1.2.14").read_bytes() == GOOD
        return
    with pytest.raises(UpdateError) as e:
        selfupdate.install(rel, "1.2.14")
    assert e.value.key == "upd_err_mac_check" and e.value.kwargs == {"step": "version"}
    assert tr(e.value.key, **e.value.kwargs) != e.value.key        # said in words, in every language
    assert _leftovers(current.parent) == [current.name], "nothing was fetched"


def test_back_on_releases_a_test_build_takes_the_release_it_carries_the_number_of(env, monkeypatch):
    # The one step "down" there is (updates.offered): 1.2.15 over the test
    # build 1.2.15.40 - only once the person left Test builds on this build -
    # and any later release; never an earlier one.
    from dopeiptv.core import updates
    monkeypatch.setattr(selfupdate, "VERSION", "1.2.15.40")
    try:
        with pytest.raises(UpdateError):
            selfupdate.refuse_older("v1.2.15")                 # not switched: newer only
        updates.leave_nightly("1.2.15.40")
        selfupdate.refuse_older("v1.2.15")
        selfupdate.refuse_older("v1.2.16")
        selfupdate.refuse_older("v1.2.15.41")
        for old in ("v1.2.14", "v1.2.15.39", "v1.2.15.40", "", "v"):
            with pytest.raises(UpdateError):
                selfupdate.refuse_older(old)
    finally:
        updates.leave_nightly("")


def test_the_check_is_against_the_version_running_not_the_one_passed_in(env, monkeypatch):
    current, served = env
    monkeypatch.setattr(selfupdate, "VERSION", "1.2.15")
    with pytest.raises(UpdateError):
        selfupdate.install(_release(served, GOOD), "1.0.0")          # a caller that says it is older


def test_the_download_is_a_file_of_our_own_never_one_lying_there(env, tmp_path):
    """In a folder others may write to, a file - or a link - put under the
    download's name beforehand would be theirs to change after the checksum."""
    current, served = env
    rel = _release(served, GOOD)
    asset = selfupdate.signed_asset(rel, rel["assets"][1])
    victim = tmp_path / "victim.txt"
    victim.write_text("mine", encoding="utf-8")
    part = current.with_name(".dopeIPTV-1.2.15-x86_64.AppImage.part")
    part.symlink_to(victim)
    selfupdate.download(asset, part)
    assert not part.is_symlink() and part.read_bytes() == GOOD
    assert victim.read_text(encoding="utf-8") == "mine", "written through the link"
    # And a plain leftover of an earlier try is replaced, not appended to.
    part.write_bytes(b"old" * 100)
    selfupdate.download(asset, part)
    assert part.read_bytes() == GOOD


def test_a_download_that_runs_past_its_size_is_cut_off(env, monkeypatch):
    current, served = env
    rel = _release(served, GOOD)
    asset = dict(selfupdate.signed_asset(rel, rel["assets"][1]))
    part = current.with_name(".x.part")
    served[asset["url"]] = GOOD + b"\0" * (1 << 20)                # the server sends more than it said
    with pytest.raises(UpdateError) as e:
        selfupdate.download(asset, part)
    assert e.value.key == "upd_err_checksum" and not part.exists()
    # No size named (GitHub and the site both name one): a ceiling still holds.
    monkeypatch.setattr(selfupdate, "DOWNLOAD_MAX", 1 << 16)
    asset["size"] = 0
    with pytest.raises(UpdateError) as e:
        selfupdate.download(asset, part)
    assert e.value.key == "upd_err_checksum" and not part.exists()


def test_an_older_signed_file_offered_under_a_newer_tag_is_not_installed(monkeypatch):
    # A site taken over has old releases' files and their signed lists:
    # offered as "v9.9.9" (newer than the copy running, so refuse_older
    # lets it by), the old file is on its own signed list - but its signed
    # name says 1.4.5, and that is not 9.9.9.
    monkeypatch.setattr(selfupdate, "UPDATE_KEYS", (TEST_KEY,))
    _github_has(monkeypatch, None)
    old_name = "dopeIPTV-1.4.5-x86_64.AppImage"
    old = signed({"tag": "v1.4.5", "assets": [_asset(name=old_name)]})
    assert selfupdate.signed_asset(old, _asset(name=old_name))["digest"].startswith("sha256:")
    with pytest.raises(UpdateError, match="not signed"):
        selfupdate.signed_asset(dict(old, tag="v9.9.9"), _asset(name=old_name))


def test_a_file_names_its_release_whole():
    ok = [("dopeIPTV-1.6.9-x86_64.AppImage", "v1.6.9"), ("dopeiptv_1.6.9_amd64.deb", "v1.6.9"),
          ("dopeIPTV-1.6.9.flatpak", "v1.6.9"), ("dopeIPTV-1.6.9-macOS-arm64.dmg", "v1.6.9"),
          ("dopeIPTV-1.6.9-windows-x64-setup.exe", "v1.6.9"),
          ("dopeIPTV-1.6.9.282-x86_64.AppImage", "nightly-1.6.9.282"),
          ("dopeIPTV-1.4.5.90-x86_64.AppImage", "v1.4.5.90")]
    for name, tag in ok:
        assert selfupdate.names_version(name, tag), (name, tag)
    bad = [("dopeIPTV-1.6.9.5-x86_64.AppImage", "v1.6.9"), ("dopeIPTV-11.6.9-x86_64.AppImage", "v1.6.9"),
           ("dopeIPTV-1.6.8-x86_64.AppImage", "v1.6.9"), ("dopeIPTV-1.6.9-x86_64.AppImage", ""),
           ("dopeIPTV-1.6.9-x86_64.AppImage", "v1.6.9.282"), ("dopeIPTV-x86_64.AppImage", "v1.6.9"),
           ("dopeIPTV-1.6.9-x86_64.AppImage", "v1.6.9; rm")]
    for name, tag in bad:
        assert not selfupdate.names_version(name, tag), (name, tag)


def test_a_size_beyond_any_release_file_is_not_fetched(monkeypatch, tmp_path):
    def get(*_a, **_k):
        raise AssertionError("nothing may be fetched")
    monkeypatch.setattr(selfupdate, "_get_https", get)
    asset = dict(_asset(), size=selfupdate.DOWNLOAD_MAX + 1)
    with pytest.raises(UpdateError) as e:
        selfupdate.download(asset, tmp_path / "x.part")
    assert e.value.key == "upd_err_checksum"


def test_a_folder_others_may_change_gets_no_update(tmp_path):
    """Another account that may write to the AppImage's folder could swap
    the checked file for its own before it runs: no update put there."""
    import os
    import stat as st
    if os.name != "posix":
        pytest.skip("POSIX folders")
    mine = tmp_path / "mine"
    mine.mkdir(mode=0o755)
    os.chmod(mine, 0o755)
    assert not selfupdate.shared_folder(mine)
    open_to_all = tmp_path / "all"
    open_to_all.mkdir()
    os.chmod(open_to_all, 0o777)
    assert selfupdate.shared_folder(open_to_all)
    sticky = tmp_path / "sticky"
    sticky.mkdir()
    os.chmod(sticky, 0o777 | st.S_ISVTX)
    assert not selfupdate.shared_folder(sticky), "the sticky bit keeps ours ours"


def test_a_folder_its_group_may_change_is_shared_unless_the_group_is_ours_alone(monkeypatch, tmp_path):
    """Group-writable with this user's own group is fine only while no
    other account is in that group - a member, or one whose group it is."""
    import os
    from types import SimpleNamespace as NS
    if os.name != "posix":
        pytest.skip("POSIX folders")
    import grp
    import pwd
    folder = tmp_path / "group"
    folder.mkdir()
    os.chmod(folder, 0o775)
    real = os.stat(folder)
    ours = os.stat_result((real.st_mode, real.st_ino, real.st_dev, real.st_nlink,
                           os.geteuid(), os.getegid(), real.st_size,
                           int(real.st_atime), int(real.st_mtime), int(real.st_ctime)))
    orig = os.stat
    monkeypatch.setattr(os, "stat", lambda p, *a, **k: ours if str(p) == str(folder)
                        else orig(p, *a, **k))
    me = NS(pw_name="me", pw_gid=os.getegid())
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: me)

    monkeypatch.setattr(grp, "getgrgid", lambda gid: NS(gr_mem=[]))
    monkeypatch.setattr(pwd, "getpwall", lambda: [me, NS(pw_name="other", pw_gid=os.getegid() + 1)])
    assert not selfupdate.shared_folder(folder), "a user's own group is theirs alone"

    monkeypatch.setattr(grp, "getgrgid", lambda gid: NS(gr_mem=["me", "other"]))
    assert selfupdate.shared_folder(folder), "another member of the group may change it"

    monkeypatch.setattr(grp, "getgrgid", lambda gid: NS(gr_mem=[]))
    monkeypatch.setattr(pwd, "getpwall", lambda: [me, NS(pw_name="other", pw_gid=os.getegid())])
    assert selfupdate.shared_folder(folder), "another account whose own group it is"

    def gone(gid):
        raise KeyError(gid)
    monkeypatch.setattr(grp, "getgrgid", gone)
    assert selfupdate.shared_folder(folder), "a group not looked up counts as shared"


def test_the_appimage_is_checked_again_before_it_runs_and_before_it_is_put_in_place(monkeypatch, tmp_path):
    import hashlib
    order = []
    current = tmp_path / "dopeIPTV-1.6.11-x86_64.AppImage"
    current.write_bytes(b"old")
    monkeypatch.setattr(selfupdate, "appimage_path", lambda: current)
    monkeypatch.setattr(selfupdate, "arch", lambda: "x86_64")
    monkeypatch.setattr(selfupdate, "refuse_older", lambda tag: None)
    monkeypatch.setattr(selfupdate, "pick_asset", lambda assets, tag, cpu: {"name": "n"})
    monkeypatch.setattr(selfupdate, "signed_asset", lambda rel, asset: asset)
    monkeypatch.setattr(selfupdate.build_check, "refuse", lambda what: None)
    monkeypatch.setattr(selfupdate, "repoint_desktop_entry", lambda new, old=None: False)

    def fake_download(asset, dest, progress, cancel):
        dest.write_bytes(b"new version")
        selfupdate._VERIFIED[str(dest)] = hashlib.sha256(b"new version").hexdigest()
    monkeypatch.setattr(selfupdate, "download", fake_download)
    real_verify = selfupdate.verify_again
    monkeypatch.setattr(selfupdate, "verify_again", lambda p: (order.append("verify"), real_verify(p)))

    def tampered_check(path, tag, cur):
        order.append("self_check")
        path.write_bytes(b"swapped in")        # changed after it ran
    monkeypatch.setattr(selfupdate, "self_check", tampered_check)
    with pytest.raises(selfupdate.UpdateError):
        selfupdate.install({"tag": "v1.6.12"}, "1.6.11")
    assert order == ["verify", "self_check", "verify"]
    assert not list(tmp_path.glob("*1.6.12*")), "nothing put in place"
