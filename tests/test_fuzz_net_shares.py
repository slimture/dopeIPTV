"""Fuzzing what the system says is mounted (tests/fuzz_util.py;
core/net_shares.py): Linux's mount table and gvfs' folder names, what a
Mac's /sbin/mount prints, Windows' connected shares, and a share's address
as a name. Each gives shares of its form - a name of at most ``NAME_MAX``
with no control or direction mark, a known kind - and never an exception, a
hang or time that grows faster than its input."""
from __future__ import annotations

import random

from dopeiptv.core import net_shares as ns
from tests import fuzz_util as fz
from tests.test_net_shares import GVFS, GVFS_NAMES, LINUX, MAC, WIN_CONNECTIONS

KINDS = {ns.SMB, ns.NFS, ns.AFP, ns.WEBDAV, ns.SFTP, ns.FTP, ns.OTHER}
TOKENS = ("cifs", "nfs4", "fuse.sshfs", "smbfs", "webdav", "afpfs", "macfuse", "davfs", "fuse",
          " on /", " (", ")", "\\040", "//", "\\\\", "@", ":", "[", "]", "smb-share:", "server=",
          "share=", "host=", "prefix=%2F", "@SSL@", "\\DavWWWRoot", "._smb._tcp.local", "\n")


def _shares_ok(shares: object) -> str | None:
    if not isinstance(shares, list) or len(shares) > ns.SHARES_MAX:
        return f"not a list of shares at most {ns.SHARES_MAX}: {type(shares).__name__}"
    for s in shares:
        if not isinstance(s, ns.Share) or s.kind not in KINDS or not s.path or not s.name:
            return f"an odd share: {s!r}"
        if len(s.name) > ns.NAME_MAX or ns._UNSHOWN.search(s.name):
            return f"a name not cleaned: {s.name!r}"
    return None


def _check(_data: object, out: object) -> str | None:
    return _shares_ok(out)


def test_fuzz_linux_mount_table_and_gvfs():
    def target(data: tuple[str, list[str]]) -> object:
        table, names = data
        return ns.linux_shares(table, [(GVFS, names)])

    def make(rng: random.Random) -> tuple[str, list[str]]:
        names = [fz.mutate_text(rng, rng.choice(GVFS_NAMES), tokens=TOKENS)
                 for _ in range(rng.randint(0, 6))]
        return fz.mutate_text(rng, LINUX, tokens=TOKENS), names
    fz.fuzz("net-shares-linux", target, make, check=_check,
            seeds=[(LINUX, GVFS_NAMES), ("", []), ("\x00 /\x00 cifs", ["smb-share:"]),
                   ("//a / cifs\n" * 300, [":" * 500])])


def test_fuzz_a_macs_mount_listing():
    def make(rng: random.Random) -> str:
        return fz.mutate_text(rng, MAC, tokens=TOKENS)
    fz.fuzz("net-shares-mac", ns.mac_shares, make, check=_check,
            seeds=[MAC, "", " on / ()", "x on /" + " (" * 2000 + ")", "//a on /b (smbfs)"])


def test_fuzz_windows_connections():
    def target(data: tuple[list[tuple[str, str, str]], list[str]]) -> object:
        return ns.windows_shares(*data)

    def make(rng: random.Random) -> tuple[list[tuple[str, str, str]], list[str]]:
        conns = [tuple(fz.mutate_text(rng, part, tokens=TOKENS) if rng.random() < 0.5 else part
                       for part in rng.choice(WIN_CONNECTIONS))
                 for _ in range(rng.randint(0, 6))]
        drives = [fz.mutate_text(rng, rng.choice(("Z:", "W:", "a:")), tokens=TOKENS)
                  for _ in range(rng.randint(0, 4))]
        return conns, drives  # type: ignore[return-value]
    fz.fuzz("net-shares-windows", target, make, check=_check,
            seeds=[(WIN_CONNECTIONS, ["Z:"]), ([], []), ([("", "\\\\", "")], ["::"])])


def test_fuzz_a_shares_address_as_a_name():
    def target(data: tuple[str, str]) -> object:
        name = ns.device_name(*data)
        label = ns.gvfs_label(data[1])
        assert isinstance(name, str) and len(name) <= ns.NAME_MAX
        assert not ns._UNSHOWN.search(name)
        assert isinstance(label, str)
        return name, label

    def make(rng: random.Random) -> tuple[str, str]:
        base = rng.choice(("//me@nas/video", "smb://me:pw@nas/v", "nas:/export", "[fe80::1]:/x",
                           "https://dav.example.org/f/", "smb-share:server=nas,share=v"))
        return rng.choice(sorted(KINDS)), fz.mutate_text(rng, base, tokens=TOKENS)
    fz.fuzz("net-shares-name", target, make,
            seeds=[(ns.SMB, ""), (ns.NFS, "["), (ns.SMB, "//"), (ns.WEBDAV, "http://[")])


def test_reading_them_takes_time_in_proportion():
    fz.linear(lambda t: ns.linux_shares(t), lambda n: LINUX * n, 40)
    fz.linear(ns.mac_shares, lambda n: MAC * n, 40)
    fz.linear(lambda t: ns.mac_shares(t), lambda n: "x on /" + " (" * n + ")", 2000)
    fz.linear(lambda d: ns.device_name(ns.SMB, d), lambda n: "//" + "@" * n + "/a" * n, 2000)
    fz.linear(ns.gvfs_label, lambda n: "smb-share:" + "server=a," * n, 2000)
    fz.linear(lambda c: ns.windows_shares(c), lambda n: [("", "\\\\" + "@SSL" * n + "\\x", "")],
              2000)
