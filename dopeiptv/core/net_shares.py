"""The network shares this computer has mounted, offered to Local files -
no Qt; the window's side is ui/net_share_dialog.py.

dopeIPTV speaks no SMB, NFS, AFP or WebDAV of its own and never signs in to
a server: the operating system mounts a share - GNOME Files' Other
Locations (Smb4K on KDE, whose Dolphin mounts nothing for other programs),
Finder's Connect to Server, File Explorer's Map network drive - with the
person's own sign-in, kept by the system, and Local files
reads it as the folder it then is. This module only finds what is mounted
now, so the person can add one with a click instead of looking for the
folder it is in:

* Linux: the mount table (``linux_shares``: a kernel CIFS, NFS or SSHFS
  mount, a FUSE one over the network - never its options, where a share's
  password can be) and the mounts GNOME's Files (Nemo, Caja, Thunar
  alike) makes through gvfs, one folder each under ``$XDG_RUNTIME_DIR/gvfs``
  (``gvfs_kind``, ``gvfs_label``);
* a Mac: what ``/sbin/mount`` lists (``mac_shares``: smbfs, nfs, afpfs,
  webdav, an SSHFS over macFUSE), wherever it is mounted - /Volumes as a
  rule;
* Windows: the drives mapped to a share and the shares connected without
  a letter (``windows_shares``, from WNetEnumResource), and any drive
  Windows calls remote.

``mounted`` reads all of it - the mount table read no further than
``TABLE_MAX``, ``/sbin/mount`` run as an argument list and read no further
than ``TABLE_MAX``, at most ``SHARES_MAX`` shares - and is never on the
window's thread: a share that does not answer could hold it. ``not_added``
leaves out the shares Local files has already. What a share is called is
the server's and the share's words, so they are cut and cleaned of control
characters here (``_clean``) and shown as plain text; a login written into
a share's address (``user@`` / ``user:password@``) is never part of it.
"""

from __future__ import annotations

import ntpath
import os
import re
import subprocess
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

from .local_watch import parse_mount_entries
from .log import log

#: What kind of share it is - the protocol's own name, never translated.
SMB, NFS, AFP, WEBDAV, SFTP, FTP, OTHER = "smb", "nfs", "afp", "webdav", "sftp", "ftp", "other"
KIND_WORDS = {SMB: "SMB", NFS: "NFS", AFP: "AFP", WEBDAV: "WebDAV", SFTP: "SFTP", FTP: "FTP"}

#: The most of a mount table (or of what /sbin/mount says) read.
TABLE_MAX = 4 * 1024 * 1024
#: The most shares offered, and gvfs mounts looked at.
SHARES_MAX = 200
#: The most a share's name or its type may be, in characters.
NAME_MAX = 120
#: How long /sbin/mount may take on a Mac.
MOUNT_TIMEOUT_S = 5.0

#: Linux's file systems over the network, by the type the mount table says.
_FS_KIND = {
    "cifs": SMB, "smb": SMB, "smb2": SMB, "smb3": SMB, "smbfs": SMB, "fuse.smbnetfs": SMB,
    "nfs": NFS, "nfs4": NFS,
    "afpfs": AFP, "fuse.afpfs": AFP, "fuse.afpfs-ng": AFP,
    "davfs": WEBDAV, "webdav": WEBDAV, "fuse.davfs": WEBDAV, "fuse.davfs2": WEBDAV,
    "sshfs": SFTP, "fuse.sshfs": SFTP,
    "fuse.curlftpfs": FTP,
    "ceph": OTHER, "fuse.ceph": OTHER, "fuse.cephfs": OTHER, "glusterfs": OTHER,
    "fuse.glusterfs": OTHER, "lustre": OTHER, "gpfs": OTHER, "afs": OTHER, "coda": OTHER,
    "ncpfs": OTHER, "fuse.rclone": OTHER,
}
#: A Mac's, by the type /sbin/mount says.
_MAC_KIND = {"smbfs": SMB, "nfs": NFS, "afpfs": AFP, "webdav": WEBDAV, "ftp": FTP}
#: FUSE on a Mac: a share of SSHFS (or another) when it names a host.
_MAC_FUSE = frozenset({"macfuse", "osxfuse", "fusefs", "fuse-t", "fuse_t", "nfs-fuse-t"})
#: gvfs's mounts that are shares, by the scheme before the ":" of the
#: folder's name - "smb-server" (a server's list of shares), a phone, a
#: camera or a cloud drive is none.
_GVFS_KIND = {"smb-share": SMB, "nfs": NFS, "afp-volume": AFP, "dav": WEBDAV, "davs": WEBDAV,
              "sftp": SFTP, "ftp": FTP, "ftps": FTP}
#: Where no share is mounted however the table reads.
_NEVER_UNDER = ("/proc", "/sys", "/dev")
#: The marks that turn text right to left or hide it, and control characters.
_UNSHOWN = re.compile("[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
_SPACES = re.compile(r"\s+")


@dataclass(frozen=True)
class Share:
    """A mounted share: *path* the folder it is on this computer (what Local
    files adds), *name* the server's and the share's ("nas/video"), *kind*
    one of ``SMB``, ``NFS``, ``AFP``, ``WEBDAV``, ``SFTP``, ``FTP``,
    ``OTHER`` - then *fs* says which."""
    path: str
    name: str
    kind: str
    fs: str = ""

    @property
    def kind_words(self) -> str:
        """"SMB", "NFS"... - or the file system's own name."""
        return KIND_WORDS.get(self.kind) or self.fs or self.kind.upper()


def _clean(text: str, most: int = NAME_MAX) -> str:
    """Words from a mount table or a server, one plain line: no control
    character nor a mark that turns text around, spaces as one, cut."""
    text = _SPACES.sub(" ", _UNSHOWN.sub("", str(text or ""))).strip()
    return text if len(text) <= most else text[:most - 1].rstrip() + "…"


def _host(host: str) -> str:
    """A host as shown: no login before it ("me@", "me:secret@"), a Mac's
    Bonjour name without "._smb._tcp.local" and the like."""
    host = host.rpartition("@")[2]
    for tail in ("._smb._tcp.local", "._afpovertcp._tcp.local", "._webdav._tcp.local"):
        if host.lower().endswith(tail):
            host = host[:-len(tail)]
    return host


def _joined(host: str, rest: str) -> str:
    rest = rest.strip("/\\").replace("\\", "/")
    return f"{host}/{rest}" if host and rest else (host or rest)


def device_name(kind: str, device: str) -> str:
    """What a share is called from what the system says is mounted: "nas/video"
    for "//nas/video" (SMB) or "nas:/video" (NFS, SSHFS) or a WebDAV or AFP
    address - the host without a login, the share's path; '' for none, or
    for a device that names no host."""
    dev = str(device or "").strip()
    if not dev:
        return ""
    if "://" in dev:
        try:
            parts = urlsplit(dev)
            return _clean(_joined(_host(unquote(parts.hostname or "")), unquote(parts.path)))
        except ValueError:
            return ""
    if dev.startswith(("//", "\\\\")):
        body = dev.lstrip("/\\").replace("\\", "/")
        host, _, rest = body.partition("/")
        return _clean(_joined(_host(unquote(host)), unquote(rest)))
    if kind in (NFS, SFTP) or ":" in dev:
        if dev.startswith("["):                     # [fe80::1]:/export
            host, _, rest = dev[1:].partition("]")
            rest = rest.removeprefix(":")
        else:
            host, _, rest = dev.partition(":")
        return _clean(_joined(_host(host), rest))
    return ""           # "afp_0TQj…", "gpfs0": no host - its folder names it


# -- gvfs --------------------------------------------------------------------------------

def _gvfs_fields(name: str) -> tuple[str, dict[str, str]]:
    scheme, _, rest = str(name or "").partition(":")
    fields: dict[str, str] = {}
    for part in rest.split(","):
        key, eq, value = part.partition("=")
        if eq:
            fields[key] = unquote(value)
    return scheme, fields


def gvfs_kind(name: str) -> str | None:
    """The kind of share a gvfs mount's folder is ("smb-share:server=nas,
    share=video" an SMB one), None for one that is no share."""
    scheme, _fields = _gvfs_fields(name)
    return _GVFS_KIND.get(scheme) if ":" in str(name or "") else None


def gvfs_label(name: str) -> str:
    """A gvfs mount's folder, named "smb-share:server=nas,share=video", as
    "nas/video" - "box" for "sftp:host=box", "nas/export" for an NFS one's
    prefix; one it cannot read keeps its own name - cleaned and cut as
    every name here."""
    own = _clean(str(name or ""))
    if ":" not in own:
        return own
    _scheme, f = _gvfs_fields(str(name))
    host = f.get("server") or f.get("host") or ""
    if not host:
        return own
    rest = f.get("share") or f.get("volume") or f.get("prefix") or ""
    return _clean(_joined(_host(host), rest)) or own


def gvfs_folders(platform: str | None = None) -> list[str]:
    """Where gvfs puts its mounts for this user: $XDG_RUNTIME_DIR/gvfs and
    /run/user/<uid>/gvfs (one folder each, as a rule)."""
    if not (platform or sys.platform).startswith("linux"):
        return []
    out: list[str] = []
    run = os.environ.get("XDG_RUNTIME_DIR") or ""
    if run and os.path.isabs(run):
        out.append(os.path.join(run, "gvfs"))
    getuid = getattr(os, "getuid", None)
    if getuid is not None:
        mine = f"/run/user/{getuid()}/gvfs"
        if os.path.normpath(mine) not in {os.path.normpath(p) for p in out}:
            out.append(mine)
    return out


# -- each system's ------------------------------------------------------------------------

def _under_system(point: str) -> bool:
    return any(point == top or point.startswith(top + "/") for top in _NEVER_UNDER)


def linux_shares(table: str, gvfs: Iterable[tuple[str, Iterable[str]]] = ()) -> list[Share]:
    """The shares in Linux's mount table *table* (/proc/self/mounts) and in
    each (gvfs folder, the names of the mounts in it) of *gvfs*: a network
    file system's mount point, and each gvfs mount that is a share - a USB
    disk, the gvfs folder itself or a phone none."""
    out: list[Share] = []
    for device, point, fs in parse_mount_entries(table):
        kind = _FS_KIND.get(fs)
        if kind is None and fs in ("fuse", "fuseblk") \
                and device.lower().startswith(("http://", "https://")):
            kind = WEBDAV                       # davfs2, an older one
        if kind is None or _under_system(point):
            continue
        name = (device_name(kind, device) or _clean(os.path.basename(point.rstrip("/")))
                or _clean(point))
        if name:
            out.append(Share(point, name, kind, _clean(fs, 40)))
    for folder, names in gvfs:
        for n in names:
            kind, label = gvfs_kind(n), gvfs_label(n)
            if kind is not None and label:
                out.append(Share(os.path.join(folder, n), label, kind))
    return _settled(out)


def _mac_line(line: str) -> tuple[str, str, str] | None:
    """(what is mounted, where, its type) of one line /sbin/mount wrote, or
    None - read from its ends, so a folder called "My (Share)" stays whole."""
    line = line.rstrip()
    if not line.endswith(")"):
        return None
    head, sep, tail = line.rpartition(" (")
    what, on, point = head.partition(" on /")
    if not sep or not on:
        return None
    return what, "/" + point, tail[:-1].partition(",")[0].strip().lower()


def mac_shares(listing: str) -> list[Share]:
    """The shares in what a Mac's /sbin/mount says, one line each -
    "//me@nas._smb._tcp.local/video on /Volumes/video (smbfs, nodev,
    nosuid, mounted by me)"; a disk of its own none."""
    out: list[Share] = []
    for line in (listing or "").splitlines():
        got = _mac_line(line[:4096])
        if got is None:
            continue
        device, point, fs = got
        kind = _MAC_KIND.get(fs)
        if kind is None and fs in _MAC_FUSE and not device.startswith("/dev/"):
            if "://" in device:
                scheme = device.partition("://")[0].lower()
                kind = {"smb": SMB, "nfs": NFS, "afp": AFP, "http": WEBDAV, "https": WEBDAV,
                        "ftp": FTP, "sftp": SFTP, "ssh": SFTP}.get(scheme, OTHER)
            elif ":" in device:
                kind = SFTP
        if kind is None:
            continue
        name = (device_name(kind, device) or _clean(os.path.basename(point.rstrip("/")))
                or _clean(point))
        if name:
            out.append(Share(point, name, kind, _clean(fs, 40)))
    return _settled(out)


def windows_shares(connections: Iterable[tuple[str, str, str]],
                   remote_drives: Iterable[str] = ()) -> list[Share]:
    """Windows' connected shares - (its drive "Z:" or "", the share
    "\\\\nas\\video", the network that serves it) each - and *remote_drives*
    ("Z:") no connection named: a mapped drive added as its drive ("Z:\\"),
    a share without one by its network path."""
    out: list[Share] = []
    lettered: set[str] = set()
    for local, remote, provider in connections:
        remote = str(remote or "")
        if not remote.startswith(("\\\\", "//")):
            continue
        local = str(local or "").strip().rstrip("\\/").upper()
        prov = str(provider or "").lower()
        dav = "web client" in prov or "davwwwroot" in remote.lower()
        kind = NFS if "nfs" in prov else WEBDAV if dav else SMB
        # WebDAV's "\\host@SSL@8443\DavWWWRoot\path": the host and the path.
        bare = re.sub(r"(?i)\\davwwwroot(?=\\|$)", "", re.sub(r"(?i)@(?:ssl|\d{1,5})", "", remote))
        name = device_name(kind, bare)
        if re.fullmatch(r"[A-Z]:", local):
            lettered.add(local)
            out.append(Share(local + "\\", _clean(f"{name} ({local})" if name else local), kind))
        elif remote.startswith("\\\\") and name:
            out.append(Share(remote.rstrip("\\"), name, kind))
    for drive in remote_drives:
        d = str(drive or "").strip().rstrip("\\/").upper()
        if re.fullmatch(r"[A-Z]:", d) and d not in lettered:
            lettered.add(d)
            out.append(Share(d + "\\", d, SMB))
    return _settled(out, windows=True)


def _key(path: str, windows: bool) -> str:
    if windows:
        return ntpath.normcase(ntpath.normpath(path)).rstrip("\\") or path
    return os.path.normpath(path)


def _settled(shares: Sequence[Share], windows: bool = False) -> list[Share]:
    """Each path once, by name A-Z, at most ``SHARES_MAX``."""
    seen: set[str] = set()
    out: list[Share] = []
    for s in shares:
        k = _key(s.path, windows)
        if not s.path or k in seen:
            continue
        seen.add(k)
        out.append(s)
    out.sort(key=lambda s: (s.name.casefold(), s.path))
    return out[:SHARES_MAX]


def not_added(shares: Iterable[Share], added: Iterable[str],
              platform: str | None = None) -> list[Share]:
    """*shares* but those Local files has as a folder already (*added*,
    its ``local_dirs``) - the same folder however it is written."""
    windows = (platform or sys.platform).startswith("win")
    have = {_key(p, windows) for p in added if isinstance(p, str) and p}
    return [s for s in shares if _key(s.path, windows) not in have]


# -- reading them -------------------------------------------------------------------------

def _read_table(path: str = "/proc/self/mounts") -> str:
    try:
        with open(path, "rb") as fh:
            data = fh.read(TABLE_MAX + 1)
    except OSError:
        return ""
    if len(data) > TABLE_MAX:
        data = data[:TABLE_MAX].rpartition(b"\n")[0]     # a cut line left out
    return data.decode("utf-8", "replace")


def _gvfs_names(folder: str) -> list[str]:
    """The mounts' names in a gvfs folder - names alone: nothing on a share
    is looked at."""
    names: list[str] = []
    try:
        with os.scandir(folder) as it:
            for entry in it:
                names.append(entry.name)
                if len(names) >= SHARES_MAX:
                    break
    except OSError:
        return []
    return names


def remote_drives() -> list[str]:
    """Windows: the drive letters mapped to network shares."""
    if not sys.platform.startswith("win"):
        return []
    try:
        import ctypes
        import string
        get = ctypes.windll.kernel32.GetDriveTypeW      # type: ignore[attr-defined]
        mask = ctypes.windll.kernel32.GetLogicalDrives()  # type: ignore[attr-defined]
        return [f"{c}:" for i, c in enumerate(string.ascii_uppercase)
                if mask >> i & 1 and get(f"{c}:\\") == 4]   # DRIVE_REMOTE
    except Exception:
        return []


def windows_connections() -> list[tuple[str, str, str]]:
    """Windows: the disk shares connected now - (drive or "", the share's
    network path, the network that serves it) each - from
    WNetEnumResource; [] elsewhere or when it cannot be asked."""
    if not sys.platform.startswith("win"):
        return []
    try:
        import ctypes
        from ctypes import wintypes

        class NETRESOURCEW(ctypes.Structure):
            _fields_ = [("dwScope", wintypes.DWORD), ("dwType", wintypes.DWORD),
                        ("dwDisplayType", wintypes.DWORD), ("dwUsage", wintypes.DWORD),
                        ("lpLocalName", wintypes.LPWSTR), ("lpRemoteName", wintypes.LPWSTR),
                        ("lpComment", wintypes.LPWSTR), ("lpProvider", wintypes.LPWSTR)]

        mpr = ctypes.WinDLL("mpr")                       # type: ignore[attr-defined]
        mpr.WNetOpenEnumW.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                                      ctypes.c_void_p, ctypes.POINTER(wintypes.HANDLE)]
        mpr.WNetOpenEnumW.restype = wintypes.DWORD
        mpr.WNetEnumResourceW.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD),
                                          ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)]
        mpr.WNetEnumResourceW.restype = wintypes.DWORD
        mpr.WNetCloseEnum.argtypes = [wintypes.HANDLE]
        mpr.WNetCloseEnum.restype = wintypes.DWORD
        handle = wintypes.HANDLE()
        # RESOURCE_CONNECTED, RESOURCETYPE_DISK
        if mpr.WNetOpenEnumW(1, 1, 0, None, ctypes.byref(handle)) != 0:
            return []
        out: list[tuple[str, str, str]] = []
        try:
            size = 64 * 1024
            buf = ctypes.create_string_buffer(size)
            while len(out) < SHARES_MAX:
                count = wintypes.DWORD(0xFFFFFFFF)
                room = wintypes.DWORD(size)
                if mpr.WNetEnumResourceW(handle, ctypes.byref(count), buf,
                                         ctypes.byref(room)) != 0:
                    break                       # ERROR_NO_MORE_ITEMS, or any error
                items = ctypes.cast(buf, ctypes.POINTER(NETRESOURCEW))
                for i in range(min(count.value, SHARES_MAX)):
                    r = items[i]
                    out.append((r.lpLocalName or "", r.lpRemoteName or "", r.lpProvider or ""))
        finally:
            mpr.WNetCloseEnum(handle)
        return out
    except Exception as e:  # noqa: BLE001 - a share's list is never worth a crash
        log.debug("network shares: Windows' connections not read: %s", type(e).__name__)
        return []


def _mac_listing() -> str:
    from .ytdlp import capped_run
    try:
        done = capped_run(["/sbin/mount"], timeout=MOUNT_TIMEOUT_S, cap=TABLE_MAX, text=True,
                          stdin=subprocess.DEVNULL)
    except Exception as e:  # noqa: BLE001 - too long, gone, no answer
        log.debug("network shares: /sbin/mount not read: %s", type(e).__name__)
        return ""
    return done.stdout if isinstance(done.stdout, str) else ""


def mounted(platform: str | None = None) -> list[Share]:
    """The network shares this computer has mounted now, by name A-Z -
    never on the window's thread (see the module's words). Never raises:
    what cannot be read is no share."""
    platform = platform or sys.platform
    try:
        if platform.startswith("linux"):
            found = linux_shares(_read_table(),
                                 [(f, _gvfs_names(f)) for f in gvfs_folders(platform)])
        elif platform == "darwin":
            found = mac_shares(_mac_listing())
        elif platform.startswith("win"):
            found = windows_shares(windows_connections(), remote_drives())
        else:
            found = []
    except Exception as e:  # noqa: BLE001
        log.debug("network shares: not read: %s", type(e).__name__)
        return []
    log.debug("network shares: %d mounted", len(found))
    return found


def steps_key(platform: str | None = None) -> str:
    """The words that say how to mount a share on this system."""
    platform = platform or sys.platform
    if platform == "darwin":
        return "share_steps_mac"
    if platform.startswith("win"):
        return "share_steps_windows"
    return "share_steps_linux"
