"""What a copy of the app built from source lacks on a Linux computer.

A distribution's package (the AUR's, for one) leaves it to the person to
install what the app is only better with, and a build from source has no key
for TMDB and downloads no yt-dlp (core/ytdlp_pin.py). The project's own
packages bring it all, so nothing is looked for there (`applies`).

No window here: ui/missing_here.py tells, lists and offers the command. The
app installs nothing itself - that takes the computer's password. The
packages are those of docs/PACKAGING.md.
"""
from __future__ import annotations

import ctypes
import glob
import os
import sys
from collections.abc import Callable, Iterable, Mapping
from functools import lru_cache
from importlib.util import find_spec

from . import snap, ytdlp

#: What can be missing, in the order it is shown.
YTDLP, GPU, SVG, WEBP, CRYPTO, TMDB = "ytdlp", "gpu", "svg", "webp", "cryptography", "tmdb"
ORDER = (YTDLP, GPU, SVG, WEBP, CRYPTO, TMDB)

#: The setting that remembers what was told of (this computer's alone).
SETTING_TOLD = "missing_told"

_PACKAGES: dict[str, dict[str, tuple[str, ...]]] = {
    "arch": {YTDLP: ("yt-dlp",), GPU: ("libva", "vulkan-icd-loader"), SVG: ("qt6-svg",),
             WEBP: ("qt6-imageformats",), CRYPTO: ("python-cryptography",)},
    "debian": {YTDLP: ("yt-dlp",), GPU: ("libva2", "libva-drm2", "libvulkan1"),
               SVG: ("qt6-svg-plugins",), WEBP: ("qt6-image-formats-plugins",),
               CRYPTO: ("python3-cryptography",)},
    "fedora": {YTDLP: ("yt-dlp",), GPU: ("libva", "vulkan-loader"), SVG: ("qt6-qtsvg",),
               WEBP: ("qt6-qtimageformats",), CRYPTO: ("python3-cryptography",)},
    # Names a person can search for; no command is given.
    "": {YTDLP: ("yt-dlp",), GPU: ("libva", "vulkan-loader"), SVG: ("qt6-svg",),
         WEBP: ("qt6-imageformats",), CRYPTO: ("python-cryptography",)},
}
_COMMAND = {
    "arch": "sudo pacman -S --needed --asdeps",
    "debian": "sudo apt install",
    "fedora": "sudo dnf install",
}


def applies(env: Mapping[str, str] | None = None, system: str | None = None,
            frozen: bool | None = None) -> bool:
    """A copy built from source, on Linux: none of the project's packages."""
    env = os.environ if env is None else env
    if not (system or sys.platform).startswith("linux"):
        return False
    if getattr(sys, "frozen", False) if frozen is None else frozen:
        return False
    return not env.get("FLATPAK_ID") and not snap.in_snap(env)


@lru_cache(maxsize=8)
def family(os_release: str | None = None, ostree: bool | None = None) -> str:
    """"arch", "debian" or "fedora", whose package command is known - "" for
    any other, and for one whose system is read only (SteamOS, Silverblue)."""
    if os_release is None:
        os_release = ""
        for path in ("/etc/os-release", "/usr/lib/os-release"):
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    os_release = f.read(64 * 1024)
                break
            except OSError:
                continue
    if os.path.exists("/run/ostree-booted") if ostree is None else ostree:
        return ""
    said = {}
    for line in os_release.splitlines():
        key, eq, value = line.partition("=")
        if eq:
            said[key.strip()] = value.strip().strip("\"'").lower()
    if said.get("ID") == "steamos":
        return ""
    for name in [said.get("ID", ""), *said.get("ID_LIKE", "").split()]:
        if name in ("arch", "debian", "fedora"):
            return name
        if name == "ubuntu":
            return "debian"
    return ""


def _opens(library: str) -> bool:
    try:
        ctypes.CDLL(library)
    except OSError:
        return False
    return True


def _decodes(opens: Callable[[str], bool] = _opens) -> bool:
    """A way to the graphics card's decoder - or no card to decode with."""
    if not glob.glob("/dev/dri/renderD*"):
        return True
    return (opens("libva.so.2") and opens("libva-drm.so.2")) or opens("libvulkan.so.1")


def look(*, ytdlp_managed: bool, formats: Iterable[str], tmdb_key: bool) -> list[str]:
    """What is missing, in ORDER. *formats*: the picture formats Qt reads;
    *tmdb_key*: whether TMDB has a key or is not wanted."""
    reads = {str(f).lower() for f in formats}
    gone = set()
    if ytdlp.find(ytdlp_managed) is None and not (
            ytdlp_managed and ytdlp.pinned() is not None and ytdlp.asset_name() is not None):
        gone.add(YTDLP)
    if not _decodes():
        gone.add(GPU)
    if "svg" not in reads:
        gone.add(SVG)
    if "webp" not in reads:
        gone.add(WEBP)
    # In a venv the system's package is not seen: pip's own list brings it.
    if sys.prefix == sys.base_prefix and find_spec("cryptography") is None:
        gone.add(CRYPTO)
    if not tmdb_key:
        gone.add(TMDB)
    return [key for key in ORDER if key in gone]


def packages(keys: Iterable[str], distro: str | None = None) -> list[str]:
    """The packages that bring *keys*, by the distribution's own names."""
    names = _PACKAGES.get(family() if distro is None else distro, _PACKAGES[""])
    return [p for key in keys for p in names.get(key, ())]


def command(keys: Iterable[str], distro: str | None = None) -> str:
    """The line that installs them all, or "" where none is known."""
    distro = family() if distro is None else distro
    wanted = packages(keys, distro)
    start = _COMMAND.get(distro, "")
    return f"{start} {' '.join(wanted)}" if start and wanted else ""


def news(keys: Iterable[str], told: str) -> bool:
    """Whether *keys* has one *told* (the setting) does not."""
    return bool(set(keys) - set(told.split(",")))
