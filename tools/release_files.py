#!/usr/bin/env python3
"""Whether a release holds every file it must, before its checksums are signed.

The jobs that build are checked by the workflow; this looks at what was
attached in the end - a download between two jobs that failed leaves a file
out although every build is green. Usage: release_files.py <folder> <version>.
The Intel Mac's two files alone may be missing (said, not refused).
"""
from __future__ import annotations

import os
import sys

MUST = (
    "dopeIPTV-{v}-x86_64.AppImage", "dopeIPTV-{v}-aarch64.AppImage",
    "dopeiptv_{v}_amd64.deb", "dopeiptv_{v}_arm64.deb",
    "dopeIPTV-{v}.flatpak",
    "dopeIPTV-{v}-macOS-arm64.dmg",
    "dopeIPTV-{v}-windows-x64-setup.exe", "dopeIPTV-{v}-windows-x64.zip",
    "dopeIPTV-{v}-windows-arm64-setup.exe", "dopeIPTV-{v}-windows-arm64.zip",
    "dopeiptv-{v}.tar.gz",
)
#: A wheel's name has the oldest system it runs on in it, which moves: its
#: start and its end alone.
WHEELS = (("manylinux_", "_x86_64.whl"), ("manylinux_", "_aarch64.whl"),
          ("macosx_", "_arm64.whl"), ("win_amd64", ".whl"), ("win_arm64", ".whl"))
MAY = "dopeIPTV-{v}-macOS-x86_64.dmg"
MAY_WHEEL = ("macosx_", "_x86_64.whl")


def _wheel(names: set[str], version: str, kind: tuple[str, str]) -> bool:
    start = f"dopeiptv-{version}-py3-none-{kind[0]}"
    return any(n.startswith(start) and n.endswith(kind[1]) for n in names)


def missing(folder: str, version: str) -> tuple[list[str], list[str]]:
    """(what must be there and is not, what may be missing and is)."""
    names = {e.name for e in os.scandir(folder) if e.is_file() and e.stat().st_size > 0}

    def said(kind: tuple[str, str]) -> str:
        return f"dopeiptv-{version}-py3-none-{kind[0]}*{kind[1]}"
    must = [n for n in (m.format(v=version) for m in MUST) if n not in names]
    must += [said(w) for w in WHEELS if not _wheel(names, version, w)]
    may = [n for n in (MAY.format(v=version),) if n not in names]
    may += [said(MAY_WHEEL)] if not _wheel(names, version, MAY_WHEEL) else []
    return must, may


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    must, may = missing(argv[0], argv[1].removeprefix("v"))
    for name in may:
        print(f"::warning::the release has no {name}")
    for name in must:
        print(f"::error::the release has no {name}")
    return 1 if must else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
