#!/usr/bin/env python3
"""The app's own player (dopeplayer) for the packages, already built: its
library and its Python binding (dopeplayer.py) in one folder, which
DOPEPLAYER_DIR names. Never its source: the player is built in its own
repository, and only those two files come from there.

    # 1. Once per system and processor, from a built player:
    python3 packaging/own_player.py fetch PLAYER FOLDER [--lib FILE] [--glibc 2.35]
    # 2. The package (every .spec, install.sh, and the Flatpak below):
    DOPEPLAYER_DIR=FOLDER DOPE_WITHOUT_MPV=1 pyinstaller dopeiptv.spec
    # The Flatpak's manifest without mpv, beside the one it is made from:
    python3 packaging/own_player.py flatpak FOLDER OUT.yaml

DOPE_WITHOUT_MPV=1 leaves mpv, FFmpeg and python-mpv out, and the app then
starts neither, not even one the computer has (dopeiptv/core/player_exec.py
without_mpv). Without it a package is made as before, with the player beside
them where DOPEPLAYER_DIR names one.

``fetch`` refuses a Linux library that needs a newer glibc than the oldest
system the packages run on (Ubuntu 22.04: 2.35).
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import sys

BINDING = "dopeplayer.py"
LIBRARIES = {"linux": "libdopeplayer.so", "darwin": "libdopeplayer.dylib", "win32": "dopeplayer.dll"}
OLDEST_GLIBC = "2.35"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MANIFEST = os.path.join(ROOT, "packaging", "flatpak", "io.github.slimture.dopeIPTV.yaml")


def without_mpv() -> bool:
    return os.environ.get("DOPE_WITHOUT_MPV", "") not in ("", "0")


def files(platform: str = sys.platform) -> tuple[str, str] | None:
    """(library, binding) in DOPEPLAYER_DIR; None where it is not named. A
    build that names a folder without them stops, and so does one without
    mpv that names none: it would play nothing."""
    folder = os.environ.get("DOPEPLAYER_DIR")
    if not folder:
        if without_mpv():
            raise SystemExit("DOPE_WITHOUT_MPV needs DOPEPLAYER_DIR (packaging/own_player.py)")
        print("WARNING: DOPEPLAYER_DIR not set; this build has no dopeplayer and plays nothing.")
        return None
    found = tuple(os.path.join(os.path.abspath(folder), n) for n in (LIBRARIES[platform], BINDING))
    for path in found:
        if not os.path.isfile(path):
            raise SystemExit(f"DOPEPLAYER_DIR={folder}: no {os.path.basename(path)} there")
    return found[0], found[1]


def for_spec(platform: str = sys.platform) -> dict:
    """What a PyInstaller spec adds for the player: the library beside the
    app (dopeiptv/core/host_libs.own_library finds it there), the binding as
    a module, and mpv's switch as the bundle starts."""
    here = files(platform)
    out: dict = {"binaries": [], "pathex": [], "hiddenimports": [], "excludes": [], "runtime_hooks": []}
    if here is not None:
        out["binaries"] = [(here[0], ".")]
        out["pathex"] = [os.path.dirname(here[1])]
        out["hiddenimports"] = ["dopeplayer"]
        print(f"Bundling dopeplayer: {here[0]}")
    if without_mpv():
        out["excludes"] = ["mpv"]
        out["runtime_hooks"] = [os.path.join(ROOT, "packaging", "without_mpv_hook.py")]
        print("DOPE_WITHOUT_MPV: no mpv and no FFmpeg in this build")
    return out


def glibc_of(path: str) -> str:
    """The newest glibc *path* asks for, "" for none."""
    with open(path, "rb") as fh:
        found = re.findall(rb"\0GLIBC_(\d+(?:\.\d+)+)(?=\0)", fh.read().replace(b"\0", b"\0\0"))
    return max((v.decode() for v in found), key=_number, default="")


def _number(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in version.split("."))


def fetch(player: str, folder: str, lib: str = "", glibc: str = OLDEST_GLIBC,
          platform: str = sys.platform) -> None:
    lib = lib or os.path.join(player, "target", "release", LIBRARIES[platform])
    name = os.path.basename(lib)
    binding = os.path.join(player, "python", BINDING)
    if name not in LIBRARIES.values():
        raise SystemExit(f"{name}: not a library of the player's ({', '.join(LIBRARIES.values())})")
    for path in (lib, binding):
        if not os.path.isfile(path):
            raise SystemExit(f"{path}: not there - build the player first")
    needs = glibc_of(lib) if name.endswith(".so") else ""
    if needs and _number(needs) > _number(glibc):
        raise SystemExit(f"{name} needs glibc {needs}, newer than {glibc}: it would not load on every "
                         "system the packages run on. Build it on the oldest one, or give "
                         f"--glibc {needs} for a package of this computer's alone.")
    os.makedirs(folder, exist_ok=True)
    shutil.copyfile(lib, os.path.join(folder, name))
    shutil.copyfile(binding, os.path.join(folder, BINDING))
    print(f"{folder}: {name}{f' (glibc {needs})' if needs else ''} and {BINDING}")


#: The Flatpak's modules that are there for mpv alone.
FOR_MPV = ("libass", "libplacebo", "mpv")


def flatpak(text: str, folder: str) -> str:
    """The Flatpak's manifest *text* without mpv and FFmpeg, with the player
    in *folder* (a path as the manifest's own folder sees it)."""
    def cut(old: str, new: str = "") -> None:
        nonlocal text
        if text.count(old) != 1:
            raise SystemExit(f"the Flatpak's manifest has changed: {old.strip().splitlines()[0]!r}")
        text = text.replace(old, new)

    for name in FOR_MPV:
        # A module with the comment over it, to the next one's.
        text, n = re.subn(rf"(?:^  #.*\n)*^  - name: {name}\n(?:^(?:    .*)?\n)+?(?=^  (?:#|- ))", "", text, flags=re.M)
        if n != 1:
            raise SystemExit(f"the Flatpak's manifest has changed: no module {name}")
    text, n = re.subn(r"(?:^#.*\n)*^add-extensions:\n(?:^ .*\n)+", "", text, flags=re.M)
    if n != 1:
        raise SystemExit("the Flatpak's manifest has changed: no add-extensions")
    cut("cleanup-commands:\n  - mkdir -p /app/lib/ffmpeg\n")
    text, n = re.subn(r"^      - type: file\n(?=(?:        .*\n)*?        url: \S*python_mpv)(?:        .*\n)+",
                      "", text, flags=re.M)
    if n != 1:
        raise SystemExit("the Flatpak's manifest has changed: no python-mpv wheel")
    # The app itself asks pip for python-mpv until pyproject.toml does not.
    cut("        PyQt6 requests python-mpv .\n",
        "        PyQt6 requests .\n")
    cut("      - pip3 install --no-index", "      - sed -i '/\"python-mpv/d' pyproject.toml\n"
        "      - pip3 install --no-index")
    cut("  - --env=LC_NUMERIC=C\n", "  - --env=LC_NUMERIC=C\n  - --env=DOPE_WITHOUT_MPV=1\n")
    cut("GPU access for mpv's OpenGL render path", "GPU access for the picture")
    cut("  # --- the dopeIPTV app + its Python deps", f"""\
  # --- the app's own player, already built (packaging/own_player.py) ---
  - name: dopeplayer
    buildsystem: simple
    build-commands:
      - for f in libdopeplayer.so dopeplayer.py; do install -Dm644 "$f"
        "$(python3 -c 'import sysconfig; print(sysconfig.get_path("purelib", vars={{"base":"/app"}}))')/$f"; done
    sources:
      - type: dir
        path: {folder}

  # --- the dopeIPTV app + its Python deps""")
    head = "# Made by packaging/own_player.py flatpak: without mpv and FFmpeg.\n#\n"
    return head + text[text.index("app-id:"):]


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="what", required=True)
    get = sub.add_parser("fetch")
    get.add_argument("player")
    get.add_argument("folder")
    get.add_argument("--lib", default="")
    get.add_argument("--glibc", default=OLDEST_GLIBC)
    pak = sub.add_parser("flatpak")
    pak.add_argument("folder")
    pak.add_argument("out")
    a = p.parse_args()
    if a.what == "fetch":
        fetch(a.player, a.folder, a.lib, a.glibc)
        return 0
    if os.path.dirname(os.path.abspath(a.out)) != os.path.dirname(MANIFEST):
        raise SystemExit(f"put it beside {MANIFEST}: its paths are from there")
    with open(MANIFEST, encoding="utf-8") as fh:
        made = flatpak(fh.read(), os.path.relpath(a.folder, os.path.dirname(MANIFEST)))
    with open(a.out, "w", encoding="utf-8") as fh:
        fh.write(made)
    return 0


if __name__ == "__main__":
    sys.exit(main())
