"""Add a network share (core/net_shares.py, ui/net_share_dialog.py): the
shares the system has mounted - Linux's mount table and gvfs, a Mac's
/sbin/mount, Windows' mapped drives and connected shares - offered to Local
files with a click, a local disk never, a share added already never again,
and no login of a share's address in what is shown. dopeIPTV mounts
nothing itself and asks for no password."""
from __future__ import annotations

import json
import time

import pytest

from dopeiptv.core import local_listing
from dopeiptv.core import net_shares as ns
from dopeiptv.core.local_watch import parse_mount_entries, parse_mounts
from dopeiptv.i18n import tr

GVFS = "/run/user/1000/gvfs"
LINUX = r"""sysfs /sys sysfs rw,nosuid,nodev,noexec,relatime 0 0
proc /proc proc rw,nosuid,nodev,noexec,relatime 0 0
/dev/nvme0n1p2 / ext4 rw,relatime 0 0
/dev/nvme0n1p1 /boot/efi vfat rw,relatime,fmask=0077 0 0
tmpfs /run/user/1000 tmpfs rw,nosuid,nodev,relatime,mode=700 0 0
/dev/sda1 /media/me/USB vfat rw,nosuid,nodev,relatime,uid=1000 0 0
//nas.local/video /mnt/video cifs rw,relatime,vers=3.1.1,username=me,password=hunter2,uid=1000 0 0
nas:/export/films /mnt/films nfs4 rw,relatime,vers=4.2,addr=192.168.1.5 0 0
me@box.local:/srv/media /home/me/box fuse.sshfs rw,nosuid,nodev,user_id=1000 0 0
gvfsd-fuse /run/user/1000/gvfs fuse.gvfsd-fuse rw,nosuid,nodev,user_id=1000 0 0
nfsd /proc/fs/nfsd nfsd rw,relatime 0 0
nas:/x /sys/fs/odd nfs rw 0 0
//nas/My\040Films /mnt/my\040films cifs rw,relatime 0 0
https://dav.example.org/remote.php/webdav /mnt/dav davfs rw,nosuid,nodev 0 0
gpfs0 /gpfs/data gpfs rw 0 0
"""
GVFS_NAMES = ["smb-share:server=nas,share=music", "mtp:host=Phone", "smb-server:server=nas",
              "sftp:host=box.local,user=me", "afp-volume:host=mac.local,user=me,volume=Share",
              "dav:host=dav.example.org,ssl=true,prefix=%2Ffiles"]
MAC = """/dev/disk3s1s1 on / (apfs, sealed, local, read-only, journaled)
devfs on /dev (devfs, local, nobrowse)
/dev/disk3s5 on /System/Volumes/Data (apfs, local, journaled, nobrowse, protect, root data)
map auto_home on /System/Volumes/Data/home (autofs, automounted, nobrowse)
//me@NAS._smb._tcp.local/Video on /Volumes/Video (smbfs, nodev, nosuid, mounted by me)
nas.local:/export/films on /Volumes/films (nfs, nodev, nosuid, mounted by me)
afp_0TQjHg0kYDCA00eGIk2r3xgX-1.2c000006 on /Volumes/Time (afpfs, nodev, nosuid, mounted by me)
https://dav.example.org/files/ on /Volumes/files (webdav, nodev, noexec, nosuid, mounted by me)
//me@nas/My%20Music on /Volumes/My (Music) (smbfs, nodev, nosuid, mounted by me)
me@box:/srv on /Users/me/box (macfuse, nodev, nosuid, synchronous, mounted by me)
/dev/disk4s1 on /Volumes/USB (msdos, local, nodev, nosuid, noowners)
/dev/disk5 on /Volumes/Fuse disk (macfuse, local, nodev)
"""
WIN_CONNECTIONS = [
    ("Z:", r"\\nas\video", "Microsoft Windows Network"),
    ("", r"\\nas\music", "Microsoft Windows Network"),
    ("Y:", r"\\dav.example.org@SSL@8443\DavWWWRoot\files", "Web Client Network"),
    ("X:", r"\\nfsbox\export\films", "NFS Network"),
]


def _by_name(shares):
    return {s.name: s for s in shares}


# -- what is found ------------------------------------------------------------------------

def test_linux_finds_cifs_nfs_sshfs_webdav_and_gvfs_shares_and_no_local_disk():
    shares = ns.linux_shares(LINUX, [(GVFS, GVFS_NAMES)])
    got = {(s.name, s.path, s.kind) for s in shares}
    assert got == {
        ("nas.local/video", "/mnt/video", ns.SMB),
        ("nas/export/films", "/mnt/films", ns.NFS),
        ("box.local/srv/media", "/home/me/box", ns.SFTP),
        ("nas/My Films", "/mnt/my films", ns.SMB),
        ("dav.example.org/remote.php/webdav", "/mnt/dav", ns.WEBDAV),
        ("data", "/gpfs/data", ns.OTHER),
        ("nas/music", f"{GVFS}/smb-share:server=nas,share=music", ns.SMB),
        ("box.local", f"{GVFS}/sftp:host=box.local,user=me", ns.SFTP),
        ("mac.local/Share", f"{GVFS}/afp-volume:host=mac.local,user=me,volume=Share", ns.AFP),
        ("dav.example.org/files", f"{GVFS}/dav:host=dav.example.org,ssl=true,prefix=%2Ffiles",
         ns.WEBDAV),
    }
    paths = {s.path for s in shares}
    for local in ("/", "/boot/efi", "/media/me/USB", "/run/user/1000", GVFS, "/proc/fs/nfsd",
                  "/sys/fs/odd", f"{GVFS}/mtp:host=Phone", f"{GVFS}/smb-server:server=nas"):
        assert local not in paths, local
    assert [s.name for s in shares] == sorted((s.name for s in shares), key=str.casefold)


def test_a_shares_password_and_login_are_never_shown():
    shares = ns.linux_shares(LINUX, [(GVFS, GVFS_NAMES)]) + ns.mac_shares(MAC)
    for s in shares:
        words = f"{s.name} {s.path} {s.kind_words}"
        assert "hunter2" not in words and "password" not in words
        assert "me@" not in s.name and "user=" not in s.name
    # The mount table's options - where a password can be - are never read.
    assert all("hunter2" not in part
               for entry in parse_mount_entries(LINUX) for part in entry)
    assert ns.device_name(ns.SMB, "//me:secret@nas/video") == "nas/video"
    assert ns.device_name(ns.SMB, "smb://me:secret@nas/video") == "nas/video"
    assert ns.device_name(ns.SFTP, "me@box:/srv") == "box/srv"
    assert ns.device_name(ns.NFS, "[fe80::1]:/export") == "fe80::1/export"
    assert ns.device_name(ns.AFP, "afp_0TQjHg0kYDCA00eGIk2r3xgX-1.2c000006") == ""
    assert ns.gvfs_label("smb-share:domain=WORK,server=nas,share=video,user=me") == "nas/video"


def test_the_mount_table_reads_as_before():
    assert parse_mounts(LINUX)[6] == ("/mnt/video", "cifs")
    assert parse_mount_entries("//nas/a\\040b /mnt/a\\040b cifs rw 0 0") == [
        ("//nas/a b", "/mnt/a b", "cifs")]


def test_a_mac_finds_its_shares_wherever_mounted_and_no_disk():
    shares = ns.mac_shares(MAC)
    got = {(s.name, s.path, s.kind) for s in shares}
    assert got == {
        ("NAS/Video", "/Volumes/Video", ns.SMB),
        ("nas.local/export/films", "/Volumes/films", ns.NFS),
        ("Time", "/Volumes/Time", ns.AFP),
        ("dav.example.org/files", "/Volumes/files", ns.WEBDAV),
        ("nas/My Music", "/Volumes/My (Music)", ns.SMB),
        ("box/srv", "/Users/me/box", ns.SFTP),
    }
    assert ns.mac_shares("") == [] and ns.mac_shares("not a mount line") == []


def test_windows_finds_mapped_drives_connected_shares_and_remote_drives():
    shares = ns.windows_shares(WIN_CONNECTIONS, ["Z:", "W:", "x:"])
    got = {(s.name, s.path, s.kind) for s in shares}
    assert got == {
        ("nas/video (Z:)", "Z:\\", ns.SMB),
        ("nas/music", r"\\nas\music", ns.SMB),
        ("dav.example.org/files (Y:)", "Y:\\", ns.WEBDAV),
        ("nfsbox/export/films (X:)", "X:\\", ns.NFS),
        ("W:", "W:\\", ns.SMB),
    }
    # A letter with no share behind it is no share; a share's own path, never a disk's.
    assert ns.windows_shares([("C:", "", ""), ("D:", "C:\\x", "")], []) == []


def test_a_share_added_already_is_not_offered_again():
    shares = ns.linux_shares(LINUX, [(GVFS, GVFS_NAMES)])
    left = ns.not_added(shares, ["/mnt/video/", f"{GVFS}/smb-share:server=nas,share=music",
                                 None, 3], platform="linux")
    paths = {s.path for s in left}
    assert "/mnt/video" not in paths and f"{GVFS}/smb-share:server=nas,share=music" not in paths
    assert "/mnt/films" in paths and len(left) == len(shares) - 2
    win = ns.windows_shares(WIN_CONNECTIONS, ["W:"])
    left = ns.not_added(win, ["z:\\", r"\\NAS\Music\\"], platform="win32")
    assert {s.path for s in left} == {"Y:\\", "X:\\", "W:\\"}


def test_names_are_cut_and_cleaned_of_control_and_direction_marks():
    long = "//nas/" + "a" * 500
    s = ns.linux_shares(f"{long.replace(' ', '')} /mnt/long cifs rw 0 0\n")[0]
    assert len(s.name) <= ns.NAME_MAX and s.name.endswith("…")
    odd = ns.device_name(ns.SMB, "//nas/ev\u202eil\x1b[31m")
    assert "\u202e" not in odd and "\x1b" not in odd
    assert ns.gvfs_label("plain-usb-disk") == "plain-usb-disk"


def test_the_steps_are_this_systems_alone():
    assert ns.steps_key("linux") == "share_steps_linux"
    assert ns.steps_key("darwin") == "share_steps_mac"
    assert ns.steps_key("win32") == "share_steps_windows"
    for key in ("share_steps_linux", "share_steps_mac", "share_steps_windows"):
        assert "password" in tr(key).lower()
    assert "smb://server/share" in tr("share_steps_linux")
    assert "⌘K" in tr("share_steps_mac")
    assert "\\\\server\\share" in tr("share_steps_windows")


def test_mounted_never_raises(monkeypatch):
    monkeypatch.setattr(ns, "_read_table", lambda: LINUX)
    monkeypatch.setattr(ns, "gvfs_folders", lambda _p=None: [GVFS])
    monkeypatch.setattr(ns, "_gvfs_names", lambda _f: GVFS_NAMES)
    assert {s.path for s in ns.mounted("linux")} >= {"/mnt/video", "/mnt/films"}

    def broken():
        raise OSError("no table")
    monkeypatch.setattr(ns, "_read_table", broken)
    assert ns.mounted("linux") == []
    assert ns.mounted("plan9") == []


def test_the_mount_table_is_read_no_further_than_its_cap(tmp_path, monkeypatch):
    table = tmp_path / "mounts"
    line = "//nas/v /mnt/v cifs rw 0 0\n"
    table.write_text(line * 10 + "//nas/w /mnt/w ci")
    monkeypatch.setattr(ns, "TABLE_MAX", len(line) * 10 + 5)
    text = ns._read_table(str(table))
    assert text.splitlines() == [line.strip()] * 10     # the line it cut into left out
    assert ns._read_table(str(tmp_path / "none")) == ""


def test_an_added_gvfs_share_is_named_by_its_server_and_share():
    path = f"{GVFS}/smb-share:server=nas,share=video"
    assert local_listing.root_name(path) == "nas/video"
    assert local_listing.root_name("/m/films/") == "films"
    rows = local_listing.roots_in_order([path, "/m/films"], [])
    assert rows == [("films", "/m/films"), ("nas/video", path)]


# -- Local files ---------------------------------------------------------------------------

class _Settings:
    def __init__(self):
        self.d = {}

    def value(self, k, default=None):
        return self.d.get(k, default)

    def setValue(self, k, v):
        self.d[k] = v


def _window():
    from dopeiptv.ui.mw_local import _LocalFilesMixin

    class W(_LocalFilesMixin):
        pool = object()
        mode = "local"

        def __init__(self):
            self.settings = _Settings()
            self._last_cat = {}
            self.reloads = 0

        def _local_reload_roots(self):
            self.reloads += 1

    return W()


def test_adding_a_share_makes_it_a_local_files_folder(monkeypatch):
    import dopeiptv.ui.net_share_dialog as nsd
    w = _window()
    w._save_local_dirs(["/m/films"])
    opened = []

    class FakeDialog:
        def __init__(self, parent, added, add, pool):
            opened.append((parent, pool))
            self.added, self.add = added, add

        def exec(self):
            assert self.add("/mnt/video") is True
            assert self.add("/mnt/video") is False      # once
            assert self.added() == ["/m/films", "/mnt/video"]
            return 0

        def deleteLater(self):
            pass

    monkeypatch.setattr(nsd, "NetShareDialog", FakeDialog)
    w._local_add_share()
    assert opened == [(w, w.pool)]
    assert json.loads(w.settings.value("local_dirs")) == ["/m/films", "/mnt/video"]
    assert w._last_cat["local"] == "/mnt/video"     # the column lands on it
    assert w.reloads == 1


def test_the_columns_add_rows_open_their_own_window(monkeypatch):
    from dopeiptv.ui import mw_local
    w = _window()
    seen = []
    monkeypatch.setattr(type(w), "_local_add_folder", lambda self: seen.append("folder"))
    monkeypatch.setattr(type(w), "_local_add_share", lambda self: seen.append("share"))
    w._local_add_row(mw_local.ADD_FOLDER)
    w._local_add_row(mw_local.ADD_SHARE)
    assert seen == ["folder", "share"]
    assert mw_local.ADD_ROWS == ("__add__", "__share__")


# -- the window ------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def app():
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _wait(app, cond, s=5.0):
    deadline = time.monotonic() + s
    while time.monotonic() < deadline and not cond():
        app.processEvents()
        time.sleep(0.01)
    return cond()


def _dialog(app, added, shares, platform="linux"):
    from PyQt6.QtCore import QThreadPool
    from dopeiptv.ui.net_share_dialog import NetShareDialog
    took = []

    def add(path):
        if path in added:
            return False
        added.append(path)
        took.append(path)
        return True
    dlg = NetShareDialog(None, lambda: list(added), add, QThreadPool.globalInstance(),
                         look=lambda: list(shares), platform=platform)
    return dlg, took


def test_the_window_offers_what_is_not_added_and_adds_it_with_a_click(app):
    from dopeiptv.ui import a11y
    shares = ns.linux_shares(LINUX, [(GVFS, GVFS_NAMES)])
    added = ["/mnt/video"]
    dlg, took = _dialog(app, added, shares)
    assert dlg.status.text() == tr("share_looking")
    assert _wait(app, lambda: bool(dlg.rows))
    assert [r.share.path for r in dlg.rows] == [s.path for s in shares if s.path != "/mnt/video"]
    dlg.show()
    app.processEvents()
    assert a11y.unnamed(dlg) == [], [a11y.describe(w) for w in a11y.unnamed(dlg)]
    assert dlg.steps.accessibleName() == tr("share_steps_linux")
    row = next(r for r in dlg.rows if r.share.path == "/mnt/films")
    assert row.add.accessibleName() == tr("share_add_a11y", name="nas/export/films")
    row.add.click()
    assert took == ["/mnt/films"] and dlg.taken == ["/mnt/films"]
    assert not row.add.isEnabled() and row.add.text() == tr("share_added")
    assert row.add.accessibleName() == tr("share_added_a11y", name="nas/export/films")
    # Look again: what was added is no longer offered.
    dlg.look_again.click()
    assert _wait(app, lambda: dlg.look_again.isEnabled())
    assert "/mnt/films" not in {r.share.path for r in dlg.rows}
    assert a11y.unnamed(dlg) == []
    dlg.close()
    dlg.deleteLater()


def test_the_window_says_when_nothing_is_mounted_or_all_is_added(app):
    from dopeiptv.ui import a11y
    dlg, _took = _dialog(app, [], [])
    assert _wait(app, lambda: dlg.look_again.isEnabled())
    assert dlg.status.text() == tr("share_none") and not dlg.rows
    assert dlg.area.isHidden()
    assert a11y.unnamed(dlg) == []
    dlg.deleteLater()
    one = ns.mac_shares(MAC)[:1]
    dlg, _took = _dialog(app, [one[0].path], one, platform="darwin")
    assert _wait(app, lambda: dlg.look_again.isEnabled())
    assert dlg.status.text() == tr("share_all_added")
    assert dlg.steps.accessibleName() == tr("share_steps_mac")
    dlg.deleteLater()


def test_a_late_answer_for_a_closed_window_is_let_go(app):
    from PyQt6 import sip
    from PyQt6.QtCore import QThreadPool
    from dopeiptv.ui.net_share_dialog import NetShareDialog

    gate = []

    def slow():
        deadline = time.monotonic() + 3
        while not gate and time.monotonic() < deadline:
            time.sleep(0.01)
        return ns.mac_shares(MAC)
    dlg = NetShareDialog(None, list, lambda _p: True, QThreadPool.globalInstance(), look=slow,
                         platform="win32")
    assert dlg.steps.accessibleName() == tr("share_steps_windows")
    dlg.deleteLater()
    app.processEvents()
    from PyQt6.QtCore import QCoreApplication, QEvent
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert sip.isdeleted(dlg)
    gate.append(True)
    QThreadPool.globalInstance().waitForDone(5000)
    app.processEvents()             # the answer comes to nothing


def test_the_window_mirrors_right_to_left(app):
    from PyQt6.QtCore import Qt
    dlg, _took = _dialog(app, [], ns.mac_shares(MAC), platform="darwin")
    dlg.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    assert _wait(app, lambda: bool(dlg.rows))
    dlg.show()
    app.processEvents()
    row = dlg.rows[0]
    # The Add button at the row's start in right-to-left: its left edge.
    assert row.add.geometry().x() < row.name.geometry().x()
    dlg.close()
    dlg.deleteLater()
