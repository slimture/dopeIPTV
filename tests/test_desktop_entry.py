"""The taskbar showed a blank placeholder for the running window.

Wayland ignores setWindowIcon: GNOME and KDE read a window's icon from the
.desktop file whose name matches its app_id, and nothing has ever
installed one for an AppImage. From the .deb the entry is there and the
icon is right.

Asked rather than done - the AppImage format's whole premise is a file
that changes nothing outside itself - so these pin the shape of what gets
written, and that it is only ever our own file that gets taken away.
"""
import os
import sys

import pytest

from dopeiptv.core import desktop_entry, standby

#: The AppImage's mount these tests run "from" (core/standby.this_appimage):
#: the program frozen and inside the folder APPDIR names, as AppRun starts it.
MOUNT = "/tmp/.mount_dopeIPTVtest"


def _from_the_appimage(monkeypatch, mount: str = MOUNT) -> None:
    monkeypatch.setenv("APPDIR", mount)
    monkeypatch.setattr(standby, "_this_process",
                        lambda: (True, f"{mount}/usr/dopeiptv/dopeiptv"))


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_DATA_DIRS", str(tmp_path / "nowhere"))
    _from_the_appimage(monkeypatch)
    return tmp_path

@pytest.mark.skipif(not sys.platform.startswith("linux"),
                    reason=".desktop entries and their Exec quoting are Linux's")
def test_the_entry_points_at_the_appimage_not_the_mount(home, monkeypatch):
    """$APPIMAGE is the .AppImage file itself. The temporary mount it runs
    from is gone the moment the app exits, so an entry written against
    that path would launch nothing the second time."""
    appimage = home / "dopeIPTV-1.2.11-x86_64.AppImage"
    appimage.write_text("")
    monkeypatch.setenv("APPIMAGE", str(appimage))

    assert desktop_entry.can_offer() == sys.platform.startswith("linux")
    assert desktop_entry.install() is True
    body = desktop_entry.entry_path().read_text(encoding="utf-8")
    # %u and the scheme: dopeiptv:// links open the app (core/commands.py).
    # It starts the launcher, a link to the AppImage, that an update points
    # at the new file without changing the entry.
    link = desktop_entry.launcher()
    assert f"Exec={link} %u\n" in body
    assert os.readlink(link) == str(appimage.resolve())
    assert "MimeType=x-scheme-handler/dopeiptv;\n" in body
    # The entry's name is the app_id (Wayland finds it by that); its icon
    # the one name, always.
    assert "Icon=dopeiptv\n" in body
    assert desktop_entry.entry_path().name == "dopeiptv.desktop"
    assert desktop_entry.is_installed()


@pytest.mark.skipif(not sys.platform.startswith("linux"),
                    reason=".desktop entries and their Exec quoting are Linux's")
def test_a_path_with_a_space_is_quoted(home, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(home / "my data"))
    appimage = home / "My Apps" / "dopeIPTV.AppImage"
    appimage.parent.mkdir()
    appimage.write_text("")
    monkeypatch.setenv("APPIMAGE", str(appimage))
    desktop_entry.install()
    body = desktop_entry.entry_path().read_text(encoding="utf-8")
    assert f'Exec="{desktop_entry.launcher()}" %u\n' in body
    # No launcher to be had (a file of the person's at its place): the
    # AppImage itself, quoted.
    desktop_entry.launcher().unlink()
    desktop_entry.launcher().write_text("mine")
    desktop_entry.install()
    body = desktop_entry.entry_path().read_text(encoding="utf-8")
    assert f'Exec="{appimage}" %u\n' in body
    assert desktop_entry.launcher().read_text() == "mine"


def test_nothing_is_offered_when_a_package_already_installed_one(
        home, monkeypatch):
    """A .deb ships its own entry. Offering to add a second would be
    noise, and the icon already works."""
    sysdir = home / "sys"
    (sysdir / "applications").mkdir(parents=True)
    (sysdir / "applications" / "dopeiptv.desktop").write_text("")
    monkeypatch.setenv("XDG_DATA_DIRS", str(sysdir))
    monkeypatch.setenv("APPIMAGE", str(home / "x.AppImage"))
    (home / "x.AppImage").write_text("")
    assert desktop_entry.system_entry_exists() is True
    assert desktop_entry.can_offer() is False


def test_nothing_is_offered_without_a_stable_command(home, monkeypatch):
    """A source checkout run as `python -m` has no path worth writing
    down - better no entry than one that breaks on the next rename."""
    monkeypatch.delenv("APPIMAGE", raising=False)
    monkeypatch.setattr(desktop_entry.shutil, "which", lambda _n: None)
    assert desktop_entry.exec_command() is None
    assert desktop_entry.can_offer() is False


def test_removal_only_ever_takes_away_our_own(home, monkeypatch):
    """The switch must never delete an entry a package manager owns, or
    put one there by hand."""
    monkeypatch.setenv("APPIMAGE", str(home / "x.AppImage"))
    (home / "x.AppImage").write_text("")
    desktop_entry.install()
    assert desktop_entry.remove() is True
    assert not desktop_entry.is_installed()

    # Somebody else's file at the same path: left exactly where it is.
    p = desktop_entry.entry_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("[Desktop Entry]\nName=hand written\n")
    assert desktop_entry.remove() is False
    assert p.exists()


def test_a_flatpak_is_left_alone(home, monkeypatch):
    """It ships its own entry and cannot see the host's applications
    directory anyway."""
    monkeypatch.setattr(desktop_entry, "_in_flatpak", lambda: True)
    monkeypatch.setenv("APPIMAGE", str(home / "x.AppImage"))
    (home / "x.AppImage").write_text("")
    assert desktop_entry.can_offer() is False


def test_the_written_entry_is_a_valid_desktop_file(home, monkeypatch):
    """A malformed .desktop is not a degraded entry - GNOME ignores the
    file completely, and the symptom is an icon that never appears with
    nothing anywhere saying why."""
    import shutil
    import subprocess

    exe = shutil.which("desktop-file-validate")
    if not exe:
        pytest.skip("desktop-file-utils not installed")
    monkeypatch.setenv("APPIMAGE", str(home / "x.AppImage"))
    (home / "x.AppImage").write_text("")
    assert desktop_entry.install() is True
    r = subprocess.run([exe, str(desktop_entry.entry_path())],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.skipif(not sys.platform.startswith("linux"),
                    reason=".desktop entries and their Exec quoting are Linux's")
def test_describe_names_the_cause_whichever_it_is(home, monkeypatch):
    """"No icon" has four causes that look identical from outside. This
    line is what stops the next one being a guessing game."""
    monkeypatch.setenv("APPIMAGE", str(home / "x.AppImage"))
    (home / "x.AppImage").write_text("")

    before = desktop_entry.describe()
    assert "installed=False" in before and "can_offer=True" in before
    assert "icons=NONE" in before          # the icon half, reported too

    desktop_entry.install()
    after = desktop_entry.describe()
    assert "installed=True" in after and "can_offer=False" in after
    assert str(desktop_entry.entry_path()) in after


# ------------------------------------------------------- icon theme cache ---

#: What these tests pre-write into the theme AND what the patched
#: renderer returns, so install_icon finds the file already identical and
#: rewrites nothing. That keeps the mtimes the test set up intact - they
#: are the whole point - and keeps a QApplication out of this file, which
#: cannot be built in-process without a platform plugin.
_PNG = b"pretend-this-is-a-png"


def _install_icon(monkeypatch):
    """Run the real install_icon against the patched XDG_DATA_HOME."""
    from dopeiptv.ui import app_icon
    monkeypatch.setattr(app_icon, "_png_bytes", lambda _icon, _size: _PNG)
    app_icon.install_icon(object())


def test_a_stale_icon_cache_is_dropped_so_the_icon_can_be_seen(
        tmp_path, monkeypatch):
    """The icon files were right, the .desktop was right, and the desktop
    still showed nothing - because GTK reads icon-theme.cache instead of
    the directory, and this one was built four months before the icons.

    Keyed on the cache being OLDER than the icons, not on having just
    written one: by the time this bites, the icons are already on disk and
    there is nothing new to write."""
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    theme = tmp_path / "icons" / "hicolor"
    for size in (256, 128, 64, 48, 32):
        d = theme / f"{size}x{size}" / "apps"
        d.mkdir(parents=True)
        (d / "dopeiptv.png").write_bytes(_PNG)
    cache = theme / "icon-theme.cache"
    cache.write_bytes(b"")
    os.utime(cache, (0, 0))          # long predates the icons

    _install_icon(monkeypatch)
    assert not cache.exists(), "the stale cache hid the icons and survived"


def test_a_current_icon_cache_is_left_alone(tmp_path, monkeypatch):
    """It is somebody else's derived data. Dropping one that already knows
    about us buys nothing and costs every other icon a directory scan."""
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    theme = tmp_path / "icons" / "hicolor"
    for size in (256, 128, 64, 48, 32):
        d = theme / f"{size}x{size}" / "apps"
        d.mkdir(parents=True)
        p = d / "dopeiptv.png"
        p.write_bytes(_PNG)
        os.utime(p, (1000, 1000))
    cache = theme / "icon-theme.cache"
    cache.write_bytes(b"")
    os.utime(cache, (2000, 2000))    # newer than the icons

    _install_icon(monkeypatch)
    assert cache.exists(), "a cache that postdates the icons was removed"


# ------------------- the dock never splits: Exec and Icon stay (#348) ---
#
# GNOME's shell takes an app for a new one when its entry's Exec or Icon
# (or names) change, and an open window stays on the old one: a second
# dopeIPTV in the dock, after an update and after an icon was picked.

def _ours(home, exec_="/x/dopeIPTV.AppImage", mark=True):
    path = desktop_entry.entry_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("[Desktop Entry]\nType=Application\nName=dopeIPTV\n"
                    f"Exec={exec_} %u\nIcon=dopeiptv\n"
                    "MimeType=x-scheme-handler/dopeiptv;\n"
                    + ("X-dopeIPTV-Generated=true\n" if mark else "")
                    + "\n[Desktop Action New]\nName=New\nIcon=keep-me\n",
                    encoding="utf-8")
    return path


def _appimage(home, name):
    f = home / "Downloads" / name
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b"x")
    return f


def _same_but(before: str, after: str, key: str) -> None:
    """*after* is *before* with only *key*'s line in [Desktop Entry] new."""
    a = [ln for ln in before.splitlines() if not ln.startswith(key + "=")]
    b = [ln for ln in after.splitlines() if not ln.startswith(key + "=")]
    assert a == b


def test_a_new_icon_is_told_in_a_key_no_shell_compares(home):
    """The shell reads the changed entry and looks at its icon theme again;
    Exec, Icon and every other line stay as they were."""
    path = _ours(home)
    before = path.read_text(encoding="utf-8")
    assert desktop_entry.nudge("0123456789ab") is True
    after = path.read_text(encoding="utf-8")
    assert "\nX-dopeIPTV-Icon=0123456789ab\n" in after
    _same_but(before, after, "X-dopeIPTV-Icon")
    assert after.index("X-dopeIPTV-Icon") < after.index("[Desktop Action New]")
    assert desktop_entry.nudge("0123456789ab") is False     # already
    assert desktop_entry.nudge("fedcba987654") is True
    assert path.read_text(encoding="utf-8").count("X-dopeIPTV-Icon=") == 1
    assert desktop_entry.nudge("bad\nExec=evil") is False
    assert desktop_entry.nudge("") is False


def test_an_entry_anyone_else_wrote_is_not_told(home):
    path = _ours(home, mark=False)
    before = path.read_text(encoding="utf-8")
    assert desktop_entry.nudge("0123456789ab") is False
    assert path.read_text(encoding="utf-8") == before


def test_the_icon_goes_in_under_the_one_name_and_the_entry_is_told(home, monkeypatch):
    """Every size under `dopeiptv`, nothing under any other name; the theme
    folder touched; our entry told of the picture, its Icon= unchanged."""
    import hashlib

    from dopeiptv.ui import app_icon
    monkeypatch.setattr(app_icon, "_png_bytes", lambda _icon, size: b"png%d" % size)
    path = _ours(home)
    theme = home / "data" / "icons" / "hicolor"
    theme.mkdir(parents=True)
    os.utime(theme, (1000, 1000))
    assert app_icon.install_icon(object()) is True
    for size in (256, 128, 64, 48, 32):
        folder = theme / f"{size}x{size}" / "apps"
        assert [p.name for p in folder.iterdir()] == ["dopeiptv.png"]
        assert (folder / "dopeiptv.png").read_bytes() == b"png%d" % size
    assert theme.stat().st_mtime > 1000
    text = path.read_text(encoding="utf-8")
    token = hashlib.sha256(b"png256").hexdigest()[:12]
    assert f"\nX-dopeIPTV-Icon={token}\n" in text and "\nIcon=dopeiptv\n" in text
    # The same picture again: nothing written, nothing told.
    assert app_icon.install_icon(object()) is False
    assert path.read_text(encoding="utf-8") == text


def test_an_update_points_the_launcher_and_leaves_the_entry(home):
    """The entry starts the launcher: an update moves the link and the
    entry stays byte for byte, so the open window stays the dock's."""
    old = _appimage(home, "dopeIPTV-1.7.2-x86_64.AppImage")
    new = _appimage(home, "dopeIPTV-1.7.3-x86_64.AppImage")
    assert desktop_entry.point_launcher(old)
    path = _ours(home, exec_=str(desktop_entry.launcher()))
    before = path.read_text(encoding="utf-8")
    assert desktop_entry.keep_up(new, old) is True
    assert os.readlink(desktop_entry.launcher()) == str(new.resolve())
    assert path.read_text(encoding="utf-8") == before
    assert desktop_entry.keep_up(new, old) is False           # already there

    # A link to another copy that still exists is the person's choice.
    other = _appimage(home, "dopeIPTV-nightly.AppImage")
    assert desktop_entry.point_launcher(other)
    assert desktop_entry.keep_up(new, old) is False
    assert os.readlink(desktop_entry.launcher()) == str(other.resolve())
    assert path.read_text(encoding="utf-8") == before


def test_an_entry_from_before_the_launcher_moves_onto_it_once(home):
    """An entry naming the old file is moved onto the launcher at the
    update - the one time, as every update did before - and naming another
    file that still exists it stays."""
    old = _appimage(home, "dopeIPTV-1.7.2-x86_64.AppImage")
    new = _appimage(home, "dopeIPTV-1.7.3-x86_64.AppImage")
    path = _ours(home, exec_=str(old))
    assert desktop_entry.keep_up(new, old) is True
    text = path.read_text(encoding="utf-8")
    assert f"\nExec={desktop_entry.launcher()} %u\n" in text
    assert os.readlink(desktop_entry.launcher()) == str(new.resolve())

    other = _appimage(home, "dopeIPTV-mine.AppImage")
    path = _ours(home, exec_=str(other))
    before = path.read_text(encoding="utf-8")
    assert desktop_entry.keep_up(new, old) is False
    assert path.read_text(encoding="utf-8") == before

    path = _ours(home, exec_=str(old), mark=False)
    before = path.read_text(encoding="utf-8")
    assert desktop_entry.keep_up(new, old) is False
    assert path.read_text(encoding="utf-8") == before


def test_at_start_only_the_launcher_may_change(home):
    """A window is about to open: a dangling link is pointed at the copy
    running, and an entry naming a file that is gone waits for the close."""
    running = _appimage(home, "dopeIPTV-1.7.3-x86_64.AppImage")
    gone = _appimage(home, "dopeIPTV-1.7.2-x86_64.AppImage")
    assert desktop_entry.point_launcher(gone)
    gone.unlink()
    path = _ours(home, exec_=str(desktop_entry.launcher()))
    before = path.read_text(encoding="utf-8")
    assert desktop_entry.at_start(running) is True
    assert os.readlink(desktop_entry.launcher()) == str(running.resolve())
    assert path.read_text(encoding="utf-8") == before
    assert desktop_entry.at_start(running) is False

    path = _ours(home, exec_=str(gone))
    before = path.read_text(encoding="utf-8")
    assert desktop_entry.at_start(running) is False
    assert path.read_text(encoding="utf-8") == before


def test_the_close_moves_the_entry_onto_the_launcher(home):
    """As the app closes, no window open: an entry naming the copy running
    or a file that is gone moves onto the launcher; one naming another
    file that still exists keeps it."""
    running = _appimage(home, "dopeIPTV-1.7.3-x86_64.AppImage")
    path = _ours(home, exec_=str(running))
    assert desktop_entry.settle(running) is True
    assert f"\nExec={desktop_entry.launcher()} %u\n" in path.read_text(encoding="utf-8")
    assert os.readlink(desktop_entry.launcher()) == str(running.resolve())
    assert desktop_entry.settle(running) is False

    path = _ours(home, exec_=str(home / "Downloads" / "dopeIPTV-gone.AppImage"))
    assert desktop_entry.settle(running) is True
    assert f"\nExec={desktop_entry.launcher()} %u\n" in path.read_text(encoding="utf-8")

    other = _appimage(home, "dopeIPTV-mine.AppImage")
    path = _ours(home, exec_=str(other))
    before = path.read_text(encoding="utf-8")
    assert desktop_entry.settle(running) is False
    assert path.read_text(encoding="utf-8") == before


def test_the_launcher_is_a_link_of_ours_and_nothing_else(home):
    """Never over a file of the person's, never to anything but an
    AppImage; removing the entry takes the link with it."""
    app = _appimage(home, "dopeIPTV-1.7.3-x86_64.AppImage")
    notes = home / "notes.txt"
    notes.write_text("x")
    assert desktop_entry.point_launcher(notes) is False
    assert desktop_entry.point_launcher(home / "missing.AppImage") is False
    assert not os.path.lexists(desktop_entry.launcher())
    assert desktop_entry.point_launcher(app) is True
    assert stat_mode(desktop_entry.launcher().parent) == 0o700
    _ours(home, exec_=str(desktop_entry.launcher()))
    assert desktop_entry.remove() is True
    assert not os.path.lexists(desktop_entry.launcher())
    desktop_entry.launcher().write_text("mine")
    assert desktop_entry.point_launcher(app) is False
    assert desktop_entry.launcher().read_text() == "mine"


def test_the_launcher_folder_is_made_private_and_never_under_a_shared_one(home):
    """An outside review of 1.7.2: a folder there already kept the mode it
    had, and one another account may write to above it would let that
    account put a link of its own in the launcher's place."""
    app = _appimage(home, "dopeIPTV-1.7.3-x86_64.AppImage")
    folder = desktop_entry.launcher().parent
    folder.mkdir(parents=True)
    folder.chmod(0o777)
    assert desktop_entry.point_launcher(app) is True
    assert stat_mode(folder) == 0o700
    desktop_entry.launcher().unlink()
    (home / "data").chmod(0o777)
    try:
        assert desktop_entry.point_launcher(app) is False
        assert not os.path.lexists(desktop_entry.launcher())
        (home / "data").chmod(0o1777)
        assert desktop_entry.point_launcher(app) is True
    finally:
        (home / "data").chmod(0o755)


def test_the_entry_is_written_through_a_file_no_one_could_plant(home):
    """The copy written first is made for it alone: a link put where a
    name could be guessed is never written through, and none is left."""
    apps = desktop_entry.entry_path().parent
    apps.mkdir(parents=True)
    victim = home / "victim"
    victim.write_text("theirs")
    os.symlink(victim, apps / f".{desktop_entry.ENTRY_NAME}.{os.getpid()}.tmp")
    os.symlink(victim, desktop_entry.entry_path())
    assert desktop_entry._write("[Desktop Entry]\nName=x\n") is True
    assert victim.read_text() == "theirs"
    assert not desktop_entry.entry_path().is_symlink()
    assert desktop_entry.entry_path().read_text() == "[Desktop Entry]\nName=x\n"
    assert stat_mode(desktop_entry.entry_path()) == 0o644
    left = [p.name for p in apps.iterdir() if p.name.endswith(".tmp") and not p.is_symlink()]
    assert left == []


def stat_mode(path) -> int:
    return os.stat(path).st_mode & 0o777


def test_the_entry_is_brought_up_to_date_only_by_a_close_that_is_no_restart():
    """The close settles the entry - not after Reset all, nor as an update
    restarts the app: the new window opens a moment later, before a shell
    would have read the changed entry."""
    import inspect

    from dopeiptv.ui import main_window, mw_updates
    close = inspect.getsource(main_window.MainWindow.closeEvent)
    assert ('if not resetting and not getattr(self, "_restarting_for_update", False):\n'
            '            self._desktop_entry_settle()') in close
    finish = inspect.getsource(mw_updates)
    assert finish.index("self._restarting_for_update = True") < finish.index(
        "self.close()", finish.index("self._restarting_for_update = True"))


def test_the_offer_is_a_link_not_a_dialog_over_the_window(monkeypatch):
    """At startup the question sat in a dialog on top of the window - and was
    all AppImageHub's screenshot of the app showed. It is now a link in the
    status row; the dialog comes only when the link is clicked."""
    from types import SimpleNamespace
    from unittest import mock

    from dopeiptv.ui import mw_settings
    from dopeiptv.ui.mw_settings import _SettingsMixin

    store: dict = {}
    w = SimpleNamespace(
        settings=SimpleNamespace(
            value=lambda k, d=None: store.get(k, d),
            setValue=store.__setitem__),
        desktop_entry_btn=mock.Mock())
    monkeypatch.setattr(desktop_entry, "can_offer", lambda: True)
    monkeypatch.setattr(desktop_entry, "describe", lambda: "")
    asked = mock.Mock(return_value=False)
    monkeypatch.setattr(mw_settings, "confirm", asked)

    _SettingsMixin._maybe_offer_desktop_entry(w)
    w.desktop_entry_btn.show.assert_called_once()
    asked.assert_not_called()
    assert "desktop_entry_asked" not in store     # still on offer

    _SettingsMixin._ask_desktop_entry(w)
    asked.assert_called_once()
    w.desktop_entry_btn.hide.assert_called()
    assert store["desktop_entry_asked"] == "true"
    assert store["desktop_entry"] == "false"

    w.desktop_entry_btn.reset_mock()
    _SettingsMixin._maybe_offer_desktop_entry(w)   # answered: no link again
    w.desktop_entry_btn.show.assert_not_called()


# -- the window takes the name of the entry it was started from -------------

def _launcher(home, name: str, exec_line: str):
    apps = home / "launchers" / "applications"
    apps.mkdir(parents=True, exist_ok=True)
    p = apps / name
    p.write_text(f"[Desktop Entry]\nType=Application\nName=dopeIPTV\n"
                 f"{exec_line}\nIcon=x\n[Desktop Action Other]\n"
                 f"Exec=/usr/bin/other\n")
    return p


@pytest.mark.parametrize("name, exec_line", [
    # AppImageLauncher
    ("appimagekit_0a1b-dopeIPTV.desktop",
     "Exec=/home/u/Applications/dopeIPTV-1.4.2-x86_64.AppImage"),
    # Gear Lever: its own folder and name, quoted
    ("dopeiptv-gearlever.desktop",
     'Exec="/home/u/AppImages/dopeiptv.appimage"'),
    # an env prefix in front of the program
    ("dopeIPTV.desktop",
     "Exec=env DESKTOPINTEGRATION=1 /opt/dopeIPTV-1.4.2-x86_64.AppImage"),
])
def test_a_copy_of_our_entry_names_the_window(home, monkeypatch, name, exec_line):
    """Restarted after an update, GNOME has only the window's app_id to
    tie it to the pinned icon - and the pinned entry is often a tool's
    copy under its own name. The restart inherits the variable, so the
    window takes that name both times."""
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(desktop_entry, "_in_flatpak", lambda: False)
    p = _launcher(home, name, exec_line)
    assert desktop_entry.launched_app_id(
        {"GIO_LAUNCHED_DESKTOP_FILE": str(p)}) == p.stem


def test_only_an_entry_that_starts_dopeiptv_names_the_window(home, monkeypatch):
    """The variable is inherited by everything under the launch: started
    from a terminal, it names the terminal - and the window is not that."""
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(desktop_entry, "_in_flatpak", lambda: False)
    term = _launcher(home, "org.gnome.Terminal.desktop",
                     "Exec=gnome-terminal --window")
    ours = _launcher(home, "dopeiptv.desktop", "Exec=/opt/dopeIPTV.AppImage")
    stray = home / "dopeIPTV.desktop"
    stray.write_text("[Desktop Entry]\nExec=/opt/dopeIPTV.AppImage\n")
    for env in ({}, {"GIO_LAUNCHED_DESKTOP_FILE": str(term)},
                {"GIO_LAUNCHED_DESKTOP_FILE": str(ours)},
                {"GIO_LAUNCHED_DESKTOP_FILE": str(stray)},
                {"GIO_LAUNCHED_DESKTOP_FILE": str(home / "gone.desktop")}):
        assert desktop_entry.launched_app_id(env) is None, env


def test_without_the_launcher_the_entry_that_starts_this_file_names_the_window(
        home, monkeypatch):
    """No GIO_LAUNCHED_DESKTOP_FILE (KDE, a start from the file manager, the
    entry it named gone with the file): the entry whose Exec starts this
    very AppImage - or the one an update's restart came from - names the
    window, so the dock ties it to its pinned icon."""
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(desktop_entry, "_in_flatpak", lambda: False)
    apps = home / "data" / "applications"
    apps.mkdir(parents=True)
    old = home / "dopeIPTV-1.6.11.20-x86_64.AppImage"
    new = home / "dopeIPTV-1.6.11.21-x86_64.AppImage"
    for f in (old, new):
        f.write_text("")
    (apps / "org.gnome.Terminal.desktop").write_text(
        "[Desktop Entry]\nExec=gnome-terminal\n")
    (apps / "gearlever_dopeiptv_ab12.desktop").write_text(
        f'[Desktop Entry]\nExec="{old}" %u\n')
    env = {"XDG_DATA_HOME": str(home / "data"), "XDG_DATA_DIRS": str(home / "nowhere"),
           "APPDIR": MOUNT}
    # Restarted after an update: the new file, the old one's pinned entry.
    assert desktop_entry.launch_choice(
        dict(env, APPIMAGE=str(new), DOPEIPTV_RESTARTED_FROM=str(old))) == (
        "gearlever_dopeiptv_ab12", "file")
    # A launcher that names a terminal is not the window's; the file decides.
    term = str(apps / "org.gnome.Terminal.desktop")
    assert desktop_entry.launched_app_id(
        dict(env, APPIMAGE=str(old), GIO_LAUNCHED_DESKTOP_FILE=term)) == "gearlever_dopeiptv_ab12"
    # The launcher wins over the file when it starts dopeIPTV.
    (apps / "appimagekit_9-dopeIPTV.desktop").write_text(f"[Desktop Entry]\nExec={new}\n")
    launcher = str(apps / "appimagekit_9-dopeIPTV.desktop")
    assert desktop_entry.launch_choice(
        dict(env, APPIMAGE=str(old), GIO_LAUNCHED_DESKTOP_FILE=launcher)) == (
        "appimagekit_9-dopeIPTV", "launcher")
    # Ours starting the file first: the window keeps "dopeiptv".
    (apps / "dopeiptv.desktop").write_text(f"[Desktop Entry]\nExec={new} %u\n")
    (apps / "appimagekit_9-dopeIPTV.desktop").unlink()
    assert desktop_entry.launch_choice(dict(env, APPIMAGE=str(new))) == (None, "default")
    # Nothing starts it, no AppImage, a relative path: the default.
    assert desktop_entry.launch_choice(dict(env, APPIMAGE=str(home / "x.AppImage")))[0] is None
    assert desktop_entry.launch_choice(env) == (None, "default")
    assert desktop_entry.launch_choice(dict(env, APPIMAGE="dopeIPTV.AppImage"))[0] is None


def test_an_appimage_only_inherited_is_not_this_copy_s(home, monkeypatch):
    """The AppImage runtime hands APPIMAGE and APPDIR on to every program
    started under it: a .deb copy (frozen, its program outside that mount)
    or a checkout started from that AppImage's terminal took that AppImage
    for itself - its menu entry started the other file, the launcher was
    pointed at it, and the window took that file's entry's name."""
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(desktop_entry, "_in_flatpak", lambda: False)
    monkeypatch.setattr(desktop_entry.shutil, "which", lambda _n: "/usr/bin/dopeiptv")
    other = home / "dopeIPTV-1.6.11-x86_64.AppImage"
    other.write_text("")
    monkeypatch.setenv("APPIMAGE", str(other))
    apps = home / "data" / "applications"
    apps.mkdir(parents=True)
    (apps / "gearlever_dopeiptv_ab12.desktop").write_text(
        f'[Desktop Entry]\nExec="{other}" %u\n')
    env = {"XDG_DATA_HOME": str(home / "data"), "XDG_DATA_DIRS": str(home / "nowhere"),
           "APPDIR": MOUNT, "APPIMAGE": str(other), "DOPEIPTV_RESTARTED_FROM": str(other)}
    for process in ((True, "/opt/dopeiptv/dopeiptv"), (False, sys.executable)):
        monkeypatch.setattr(standby, "_this_process", lambda p=process: p)
        assert desktop_entry.exec_command() == "/usr/bin/dopeiptv"
        assert desktop_entry.launch_choice(env) == (None, "default")
        assert desktop_entry.install()
        body = desktop_entry.entry_path().read_text(encoding="utf-8")
        assert "Exec=/usr/bin/dopeiptv %u\n" in body
        assert not os.path.lexists(desktop_entry.launcher())
        assert desktop_entry.remove()
    # The AppImage itself, as AppRun starts it: as before.
    _from_the_appimage(monkeypatch)
    assert desktop_entry.exec_command() == str(other)
    assert desktop_entry.launch_choice(env) == ("gearlever_dopeiptv_ab12", "file")


def test_the_look_for_this_files_entry_is_bounded(home, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(desktop_entry, "_in_flatpak", lambda: False)
    monkeypatch.setattr(desktop_entry, "ENTRIES_MAX", 3)
    apps = home / "data" / "applications"
    apps.mkdir(parents=True)
    me = home / "dopeIPTV.AppImage"
    me.write_text("")
    for i in range(5):
        (apps / f"a{i}.desktop").write_text("[Desktop Entry]\nExec=/usr/bin/other\n")
    (apps / "z.desktop").write_text(f"[Desktop Entry]\nExec={me}\n")
    env = {"XDG_DATA_HOME": str(home / "data"), "XDG_DATA_DIRS": "", "APPIMAGE": str(me)}
    assert desktop_entry.entry_for_files([str(me)], env) is None          # past the bound
    monkeypatch.setattr(desktop_entry, "ENTRIES_MAX", 10)
    assert desktop_entry.entry_for_files([str(me)], env) == "z"


def test_flatpak_and_other_systems_keep_their_own_id(home, monkeypatch):
    p = _launcher(home, "appimagekit_1-dopeIPTV.desktop",
                  "Exec=/opt/dopeIPTV.AppImage")
    env = {"GIO_LAUNCHED_DESKTOP_FILE": str(p)}
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(desktop_entry, "_in_flatpak", lambda: True)
    assert desktop_entry.launched_app_id(env) is None
    monkeypatch.setattr(desktop_entry, "_in_flatpak", lambda: False)
    monkeypatch.setattr(sys, "platform", "darwin")
    assert desktop_entry.launched_app_id(env) is None


def test_our_entries_name_the_window_class(home, monkeypatch):
    """A tool that copies the AppImage's entry under its own name keeps
    StartupWMClass, which ties a window called dopeiptv to that copy."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, "dopeiptv.desktop"), encoding="utf-8") as f:
        assert "\nStartupWMClass=dopeiptv\n" in f.read()
    appimage = home / "dopeIPTV-1.4.2-x86_64.AppImage"
    appimage.write_text("")
    monkeypatch.setenv("APPIMAGE", str(appimage))
    assert desktop_entry.install()
    assert "\nStartupWMClass=dopeiptv\n" in desktop_entry.entry_path().read_text(encoding="utf-8")


def test_an_entry_from_before_links_takes_them_once(home, monkeypatch):
    """An entry written by an older version opens dopeiptv:// links after
    one close of this one - its Exec changes, so never while a window is
    open (`settle`); anyone else's entry is never touched."""
    path = desktop_entry.entry_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    old = ("[Desktop Entry]\nType=Application\nExec=/opt/dopeIPTV.AppImage\n"
           "StartupWMClass=dopeiptv\nX-dopeIPTV-Generated=true\n")
    path.write_text(old, encoding="utf-8")
    assert desktop_entry.settle(None) is True
    body = path.read_text(encoding="utf-8")
    assert "Exec=/opt/dopeIPTV.AppImage %u\n" in body
    assert body.count("MimeType=x-scheme-handler/dopeiptv;") == 1
    assert desktop_entry.settle(None) is False          # once
    assert path.read_text(encoding="utf-8") == body

    theirs = old.replace("X-dopeIPTV-Generated=true\n", "")
    path.write_text(theirs, encoding="utf-8")
    assert desktop_entry.settle(None) is False
    assert path.read_text(encoding="utf-8") == theirs


def test_the_packaged_entries_open_links():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for rel in ("dopeiptv.desktop",
                "packaging/io.github.slimture.dopeIPTV.desktop"):
        with open(os.path.join(root, rel), encoding="utf-8") as f:
            body = f.read()
        assert "Exec=dopeiptv %u\n" in body, rel
        assert "MimeType=x-scheme-handler/dopeiptv;\n" in body, rel
