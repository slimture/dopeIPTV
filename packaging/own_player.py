#!/usr/bin/env python3
"""dopeplayer, the app's own player (``player/``), built and put in the
packages: its library and its Python binding (dopeplayer.py) in one folder,
which DOPEPLAYER_DIR names.

    # A folder per system, OUT/linux-x86_64 and so on (release.yml's player
    # job), with the Rust packaging/build-inputs.json names by SHA-256:
    python3 packaging/own_player.py build OUT linux-x86_64 windows-x64
    # The same with the cargo this computer has:
    python3 packaging/own_player.py build OUT --cargo
    # Then the package - every .spec, install.sh and setup.py read it:
    DOPEPLAYER_DIR=OUT/linux-x86_64 pyinstaller dopeiptv.spec

The Windows libraries are built on Linux: Rust brings all they link with.
The Macs' are built on a Mac, for its own CPU and the other one's.

A Linux library that needs a newer glibc than the oldest system its packages
run on is refused (Ubuntu 22.04's 2.35; 2.39 on aarch64, where PyQt6 asks for
Ubuntu 24.04).
"""
from __future__ import annotations

import argparse
import os
import platform as host
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

BINDING = "dopeplayer.py"
LIBRARIES = {"linux": "libdopeplayer.so", "darwin": "libdopeplayer.dylib", "win32": "dopeplayer.dll"}
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE = os.path.join(ROOT, "player")
RUST = "1.98.0"
#: The oldest macOS the packages run on (release.yml's macos_min).
MACOS_MIN = "14.0"

#: What a package is called here: (Rust's target, sys.platform, the wheel's
#: platform tag, the newest glibc it may ask for).
TARGETS = {
    "linux-x86_64": ("x86_64-unknown-linux-gnu", "linux", "manylinux_2_35_x86_64", "2.35"),
    "linux-aarch64": ("aarch64-unknown-linux-gnu", "linux", "manylinux_2_39_aarch64", "2.39"),
    "macos-arm64": ("aarch64-apple-darwin", "darwin", "macosx_14_0_arm64", ""),
    "macos-x86_64": ("x86_64-apple-darwin", "darwin", "macosx_14_0_x86_64", ""),
    "windows-x64": ("x86_64-pc-windows-gnullvm", "win32", "win_amd64", ""),
    "windows-arm64": ("aarch64-pc-windows-gnullvm", "win32", "win_arm64", ""),
}


def this_target() -> str:
    """This computer's own name in TARGETS."""
    cpu = host.machine().lower()
    arm = cpu in ("arm64", "aarch64")
    if sys.platform == "win32":
        return "windows-arm64" if arm else "windows-x64"
    if sys.platform == "darwin":
        return "macos-arm64" if arm else "macos-x86_64"
    return "linux-aarch64" if arm else "linux-x86_64"


def files(platform: str = sys.platform) -> tuple[str, str] | None:
    """(library, binding) in DOPEPLAYER_DIR; None where it is not named. A
    build that names a folder without them stops."""
    folder = os.environ.get("DOPEPLAYER_DIR")
    if not folder:
        return None
    found = tuple(os.path.join(os.path.abspath(folder), n) for n in (LIBRARIES[platform], BINDING))
    for path in found:
        if not os.path.isfile(path):
            raise SystemExit(f"DOPEPLAYER_DIR={folder}: no {os.path.basename(path)} there")
    return found[0], found[1]


def for_spec(platform: str = sys.platform) -> dict:
    """What a PyInstaller spec adds for the player: the library beside the
    app (dopeiptv/core/host_libs.own_library finds it there) and the binding
    as a module. A package without it would play nothing: the build stops."""
    here = files(platform)
    if here is None:
        raise SystemExit("DOPEPLAYER_DIR is not set: build the player first (packaging/own_player.py)")
    print(f"Bundling dopeplayer: {here[0]}")
    return {"binaries": [(here[0], ".")], "pathex": [os.path.dirname(here[1])], "hiddenimports": ["dopeplayer"]}


def glibc_of(path: str) -> str:
    """The newest glibc *path* asks for, "" for none."""
    with open(path, "rb") as fh:
        found = re.findall(rb"\0GLIBC_(\d+(?:\.\d+)+)(?=\0)", fh.read().replace(b"\0", b"\0\0"))
    return max((v.decode() for v in found), key=_number, default="")


def _number(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in version.split("."))


def put(lib: str, folder: str, glibc: str = "") -> None:
    """The built *lib* and the binding into *folder*; refused where it needs
    a glibc newer than *glibc*."""
    if not os.path.isfile(lib):
        raise SystemExit(f"{lib}: not there")
    needs = glibc_of(lib) if lib.endswith(".so") else ""
    if needs and glibc and _number(needs) > _number(glibc):
        raise SystemExit(f"{os.path.basename(lib)} needs glibc {needs}, newer than {glibc}: it would not load "
                         "on every system the packages run on. Build it on the oldest one.")
    os.makedirs(folder, exist_ok=True)
    shutil.copyfile(lib, os.path.join(folder, os.path.basename(lib)))
    shutil.copyfile(os.path.join(SOURCE, "python", BINDING), os.path.join(folder, BINDING))
    print(f"{folder}: {os.path.basename(lib)}{f' (glibc {needs})' if needs else ''} and {BINDING}", flush=True)


def rust_parts(names: list[str]) -> list[str]:
    """The Rust archives that build *names* here, as build-inputs.json lists
    them: this computer's compiler and cargo, and each target's libraries."""
    own = TARGETS[this_target()][0]
    parts = [f"rustc-{own}", f"cargo-{own}", f"rust-std-{own}"]
    for name in names:
        target = TARGETS[name][0]
        parts.append(f"rust-std-{target}")
        if TARGETS[name][1] == "win32":
            parts.append(f"rust-mingw-{target}")
    return list(dict.fromkeys(parts))


def toolchain(names: list[str], folder: str) -> str:
    """The pinned Rust for *names*, put together in *folder*; its bin."""
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    import build_inputs
    pins = build_inputs.load()
    for part in rust_parts(names):
        got = os.path.join(folder, "got.tar.xz")
        build_inputs.fetch(part, got, pins)
        # An archive holds one folder, and in it one per component; what is
        # in those is the toolchain's own tree.
        with tempfile.TemporaryDirectory(dir=folder) as work:
            with tarfile.open(got) as tar:
                tar.extractall(work, filter="data")
            os.unlink(got)
            top = os.path.join(work, os.listdir(work)[0])
            with open(os.path.join(top, "components"), encoding="utf-8") as fh:
                for component in fh.read().split():
                    shutil.copytree(os.path.join(top, component), os.path.join(folder, "rust"), dirs_exist_ok=True)
    return os.path.join(folder, "rust", "bin")


def cargo_env(name: str, env: dict, own_cargo: bool = False) -> dict:
    """*env* with what building *name* asks for; with *own_cargo* its own
    linker as well."""
    target, system = TARGETS[name][:2]
    flags = [f"--remap-path-prefix={ROOT}=."]        # no builder's folder in what is shipped
    if system == "win32" and own_cargo:
        flags += ["-Ctarget-feature=+crt-static"]
    elif system == "win32":
        # Linked by Rust's own linker with the C runtime inside: the library
        # needs nothing a PC lacks.
        env[f"CARGO_TARGET_{target.upper().replace('-', '_')}_LINKER"] = "rust-lld"
        flags += ["-Clink-self-contained=yes", "-Ctarget-feature=+crt-static"]
    if system == "darwin":
        env["MACOSX_DEPLOYMENT_TARGET"] = MACOS_MIN
        flags += [f"-Clink-arg=-Wl,-install_name,@rpath/{LIBRARIES[system]}"]
    env["CARGO_ENCODED_RUSTFLAGS"] = "\x1f".join(flags)
    env.pop("RUSTFLAGS", None)
    return env


def build(out: str, names: list[str], own_cargo: bool = False, glibc: bool = True) -> None:
    """The player for each of *names* into *out*/<name>; with *own_cargo* the
    cargo on PATH does it, for this computer."""
    if own_cargo and names not in ([], [this_target()]):
        raise SystemExit("the cargo on PATH builds for this computer alone")
    names = names or [this_target()]
    with tempfile.TemporaryDirectory(prefix="dopeplayer-") as work:
        env = dict(os.environ)
        if own_cargo:
            if not shutil.which("cargo"):
                raise SystemExit(f"cargo is not here: the player is built with Rust {RUST} (https://rustup.rs)")
        else:
            env["PATH"] = toolchain(names, work) + os.pathsep + env.get("PATH", "")
            env["CARGO_HOME"] = os.path.join(work, "cargo")
        # Whole paths: Windows looks for a program on its own PATH, not env's.
        cargo = shutil.which("cargo", path=env["PATH"])
        assert cargo
        if not own_cargo:
            env["RUSTC"] = os.path.join(os.path.dirname(cargo), "rustc" + (".exe" if os.name == "nt" else ""))
        for name in names:
            target, system, _tag, newest = TARGETS[name]
            to = os.path.join(SOURCE, "target", "packages")
            subprocess.run([cargo, "build", "--release", "--locked", "--offline", "--lib", "--no-default-features",
                            "--target-dir", to, *([] if own_cargo else ["--target", target])],
                           cwd=SOURCE, env=cargo_env(name, dict(env), own_cargo), check=True)
            put(os.path.join(to, "" if own_cargo else target, "release", LIBRARIES[system]),
                os.path.join(out, name), newest if glibc else "")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="what", required=True)
    b = sub.add_parser("build")
    b.add_argument("out")
    b.add_argument("target", nargs="*", metavar="TARGET", help=", ".join(TARGETS))
    b.add_argument("--cargo", action="store_true", help="the cargo on PATH, not the pinned Rust")
    b.add_argument("--any-glibc", action="store_true", help="a library for this computer alone")
    a = p.parse_args()
    unknown = [t for t in a.target if t not in TARGETS]
    if unknown:
        p.error(f"no such target: {', '.join(unknown)} (one of {', '.join(TARGETS)})")
    build(os.path.abspath(a.out), a.target, a.cargo, not a.any_glibc)
    return 0


if __name__ == "__main__":
    sys.exit(main())
