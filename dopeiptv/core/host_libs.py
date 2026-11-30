"""Which of the player's libraries a frozen Linux build takes from the host.

Two choices, both for the AppImage and the .deb (PyInstaller bundles), made
before libmpv is loaded:

* **VA-API and VDPAU** (``VA_LIBS``) are the host's. libva loads the GPU's
  driver from a folder it was built to know - ``/usr/lib64/dri`` on Fedora,
  ``/usr/lib/x86_64-linux-gnu/dri`` on Debian and Ubuntu, ``/usr/lib/dri``
  on Arch - and a driver names the libva it was built for, so an older
  libva cannot start a newer driver. The build host's copy, bundled beside
  libmpv until 1.7.1, made hardware decoding fall back to the CPU on every
  distribution but the build's own (issue #56). dopeiptv.spec keeps our
  copies in ``libva-fallback/`` instead, off the loader's path; ``settle``
  loads one only where the host has none of that library, so libmpv, whose
  FFmpeg links them, still loads on a system without libva - and puts the
  folder on LD_LIBRARY_PATH for the bundle's own programs (ffmpeg) then.
* **libmpv** is the bundle's unless ``DOPEIPTV_LIBMPV`` names another:
  ``system`` for the host's (``ldconfig -p``'s, else the usual folders), or
  a path to one (``system_libmpv``). The host's libmpv is loaded only with
  its own libraries: each the host resolves for it (``ldd`` with the
  environment the host's programs get, core/xdg.py) loaded first by its
  path, deepest first, so the bundle's older copy of the same library is
  not taken in its place; one the process holds already stays. Anything
  that fails says why and the bundle's libmpv plays (``prepare_libmpv``).

Nothing here outside a frozen Linux build: a source run and pip install use
the system's libraries anyway, the Flatpak its runtime's, and Windows and
macOS bundle no libva.
"""
from __future__ import annotations

import ctypes
import os
import re
import shutil
import subprocess
import sys
from typing import Callable, MutableMapping

from .log import log

#: VA-API's and VDPAU's libraries, in the order they load (the wrappers
#: after libva itself).
VA_LIBS = ("libva.so.2", "libva-drm.so.2", "libva-x11.so.2", "libva-wayland.so.2", "libvdpau.so.1")
#: Where dopeiptv.spec puts the bundle's copies, under sys._MEIPASS.
FALLBACK_DIR = "libva-fallback"
#: The environment variable that picks another libmpv.
ENV = "DOPEIPTV_LIBMPV"
SONAME = "libmpv.so.2"
#: Where a distribution keeps its libmpv, when ldconfig has nothing to say.
LIB_DIRS = ("/usr/lib64", "/usr/lib/x86_64-linux-gnu", "/usr/lib/aarch64-linux-gnu",
            "/usr/lib", "/lib64", "/lib/x86_64-linux-gnu", "/lib/aarch64-linux-gnu",
            "/usr/local/lib64", "/usr/local/lib")

#: What settle() found, for the log and the error report: soname -> "system",
#: "bundled" or "missing".
STATE: dict = {}
_SETTLED = [False]
#: The libmpv prepare_libmpv() loaded, "" for the bundle's.
CHOSEN = [""]
#: What to say once logging is set up (report): both run before it is.
NOTES: list = []


def _note(level: str, msg: str, *args) -> None:
    NOTES.append((level, msg % args if args else msg))


def report() -> None:
    """Says what was chosen, now that the log is set up (app.py, headless.py)."""
    while NOTES:
        level, msg = NOTES.pop(0)
        getattr(log, level)(msg)


def line() -> str:
    """One line for Nerd > Diagnostics and the error report, "" where the
    host's libraries are not a question (not a frozen Linux build)."""
    if not _frozen_linux() or not (STATE or CHOSEN[0] or chosen()):
        return ""
    va = "the system's" if STATE and all(v == "system" for v in STATE.values()) else \
        ", ".join(f"{k.split('.so')[0]} {v}" for k, v in STATE.items()) or "the bundle's"
    mpv = f"the system's ({CHOSEN[0]})" if CHOSEN[0] else (
        f"the bundle's ({ENV}={chosen()} did not load)" if chosen() else "the bundle's")
    return f"Video acceleration libraries: {va}; libmpv: {mpv}"


def _frozen_linux() -> bool:
    return bool(getattr(sys, "frozen", False)) and sys.platform.startswith("linux")


def _bundle() -> str:
    return getattr(sys, "_MEIPASS", "") or os.path.dirname(sys.executable)


def _load(name: str, mode: int = ctypes.RTLD_GLOBAL) -> bool:
    try:
        ctypes.CDLL(name, mode=mode)
        return True
    except OSError:
        return False


def settle(base: str | None = None, load: Callable[[str], bool] = _load,
           env: MutableMapping[str, str] | None = None) -> dict:
    """The host's VA-API and VDPAU libraries where it has them, the bundle's
    copy where it has not; once per run, before libmpv loads. Returns what
    was taken (STATE). *base*, *load* and *env* are the tests' seams."""
    if _SETTLED[0] and base is None:
        return STATE
    if base is None:
        if not _frozen_linux():
            return STATE
        base = _bundle()
        _SETTLED[0] = True
    environ: MutableMapping[str, str] = os.environ if env is None else env
    fallback = os.path.join(base, FALLBACK_DIR)
    if not os.path.isdir(fallback):
        return STATE                            # a bundle from before: its libva beside libmpv
    missing = False
    for name in VA_LIBS:
        if load(name):
            STATE[name] = "system"
            continue
        missing = True
        copy = os.path.join(fallback, name)
        STATE[name] = "bundled" if os.path.isfile(copy) and load(copy) else "missing"
    if missing:
        # The bundle's own programs (its ffmpeg) link FFmpeg's libraries,
        # which need these too; behind the bundle's folder, so a library
        # the host has is still found there first by nothing else.
        paths = [p for p in str(environ.get("LD_LIBRARY_PATH", "")).split(":") if p]
        if fallback not in paths:
            environ["LD_LIBRARY_PATH"] = ":".join(paths + [fallback])
    taken = {v: [k for k in VA_LIBS if STATE.get(k) == v] for v in ("system", "bundled", "missing")}
    _note("info", "video acceleration libraries: %s", "; ".join(
        f"{v}: {', '.join(names)}" for v, names in taken.items() if names) or "none")
    return STATE


# -- another libmpv -------------------------------------------------------------------

def _ldconfig() -> str:
    for exe in ("/sbin/ldconfig", "/usr/sbin/ldconfig", shutil.which("ldconfig") or ""):
        if exe and os.access(exe, os.X_OK):
            return exe
    return ""


def _host_env() -> dict:
    from .xdg import system_env
    return system_env()


def _arch_word() -> str:
    machine = os.uname().machine
    return {"x86_64": "x86-64", "aarch64": "AArch64"}.get(machine, machine)


def system_libmpv(run: Callable[..., str] | None = None, exists: Callable[[str], bool] = os.path.isfile) -> str:
    """The host's libmpv.so.2 by its full path, "" for none: ldconfig's
    cache for this machine's architecture, else the usual folders."""
    run = run or _run
    exe = _ldconfig()
    if exe:
        out = run([exe, "-p"])
        arch = _arch_word()
        for line in out.splitlines():
            m = re.match(r"\s*(\S+)\s+\(([^)]*)\)\s+=>\s+(/\S+)\s*$", line)
            if m and m.group(1) == SONAME and (arch in m.group(2) or not arch) and exists(m.group(3)):
                return m.group(3)
    for d in LIB_DIRS:
        path = os.path.join(d, SONAME)
        if exists(path):
            return path
    return ""


def _run(cmd: list) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=15,
                              env=_host_env(), check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def host_deps(path: str, run: Callable[..., str] | None = None) -> tuple[list, list]:
    """What the host's loader takes for *path*: [(soname, full path)] in
    ldd's order, and the sonames it found nowhere."""
    run = run or _run
    found, missing = [], []
    for line in run(["ldd", path]).splitlines():
        line = line.strip()
        if "=>" not in line:
            continue
        name, _, rest = line.partition("=>")
        name, rest = name.strip(), rest.strip()
        if rest.startswith("not found"):
            missing.append(name)
            continue
        target = rest.split(" (", 1)[0].strip()
        if target.startswith("/"):
            found.append((name, target))
    return found, missing


def _loaded(soname: str) -> bool:
    try:
        ctypes.CDLL(soname, mode=os.RTLD_NOLOAD)
        return True
    except OSError:
        return False


def chosen() -> str:
    """DOPEIPTV_LIBMPV as written ("" for the bundle's)."""
    return str(os.environ.get(ENV, "") or "").strip()


def prepare_libmpv(run: Callable[..., str] | None = None, load: Callable[..., bool] | None = None,
                   loaded: Callable[[str], bool] = _loaded, exists: Callable[[str], bool] = os.path.isfile
                   ) -> str:
    """The libmpv DOPEIPTV_LIBMPV picks, loaded with the host's libraries
    and ready for python-mpv - by its full path; "" for the bundle's (none
    picked, or the one picked would not load: said why)."""
    want = chosen()
    if not want:
        return ""
    if want.lower() == "system":
        path = system_libmpv(run, exists)
        if not path:
            _note("warning", "%s=system: no libmpv on this system - the bundled one plays", ENV)
            return ""
    else:
        path = os.path.abspath(os.path.expanduser(want))
        if not (exists(path) and os.path.basename(path).startswith("libmpv")):
            _note("warning", "%s: no libmpv at %s - the bundled one plays", ENV, path)
            return ""
    deps, missing = host_deps(path, run)
    if missing:
        _note("warning", "%s: %s needs %s, which this system does not have - the bundled one plays",
              ENV, path, ", ".join(missing[:5]))
        return ""
    load = load or (lambda p, mode=0: _load(p, mode))
    kept = [name for name, _ in deps if loaded(name)]
    for name, target in reversed(deps):         # the deepest first
        if name in kept:
            continue
        if not load(target, os.RTLD_NOW):
            _note("warning", "%s: %s would not load - the bundled libmpv plays", ENV, target)
            return ""
    if not load(path, os.RTLD_NOW):
        _note("warning", "%s: %s would not load with this system's libraries - the bundled one plays", ENV, path)
        return ""
    _note("info", "libmpv: %s (%s=%s)%s", path, ENV, want,
          f"; the copies already loaded of {', '.join(kept[:6])} kept" if kept else "")
    CHOSEN[0] = path
    return path
