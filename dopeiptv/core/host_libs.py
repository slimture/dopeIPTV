"""Which libraries a package's own programs load.

``settle``: VA-API's libraries from the host in a frozen Linux build, before
the bundle's ffmpeg loads its own copies (issue #56). Nothing anywhere else,
nor in a package without mpv and FFmpeg: the app's own player asks for none
of them. ``own_library``: that player's library, the package's own copy.
What it takes from the computer - Vulkan, OpenSSL, PulseAudio or ALSA,
D-Bus - it looks for itself, each when it is first needed, and says so where
there is none (its own repository, src/library.rs)."""
from __future__ import annotations

import ctypes
import importlib.util
import os
import sys
from typing import Callable, MutableMapping

from .log import log

#: VA-API's and VDPAU's libraries, in the order they load (the wrappers
#: after libva itself).
VA_LIBS = ("libva.so.2", "libva-drm.so.2", "libva-x11.so.2", "libva-wayland.so.2", "libvdpau.so.1")
#: Where dopeiptv.spec puts the bundle's copies, under sys._MEIPASS.
FALLBACK_DIR = "libva-fallback"

#: What settle() found, for the log and the error report: soname -> "system",
#: "bundled" or "missing".
STATE: dict = {}
_SETTLED = [False]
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
    if not _frozen_linux() or not STATE:
        return ""
    va = "the system's" if STATE and all(v == "system" for v in STATE.values()) else \
        ", ".join(f"{k.split('.so')[0]} {v}" for k, v in STATE.items()) or "the bundle's"
    return f"Video acceleration libraries: {va}"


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


#: The app's own player, as each system names its library.
OWN_LIBRARY = {"win32": "dopeplayer.dll", "darwin": "libdopeplayer.dylib"}


def own_library() -> str:
    """The package's own dopeplayer named for its binding (DOPEPLAYER_LIB)
    before anything imports it, so that no other copy on the computer is
    found first: a frozen build's beside the app, an installed one's beside
    dopeplayer.py, a checkout's the one built in its ``player`` folder -
    there only where nobody named another. "" where there is none."""
    name = OWN_LIBRARY.get(sys.platform, "libdopeplayer.so")
    if getattr(sys, "frozen", False):
        folder = _bundle()
    elif os.environ.get("DOPEPLAYER_LIB"):
        return ""
    else:
        source = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "player")
        binding = os.path.join(source, "python")
        if os.path.isfile(os.path.join(binding, "dopeplayer.py")):
            if binding not in sys.path:
                sys.path.insert(0, binding)
            folder = os.path.join(source, "target", "release")
        else:
            found = importlib.util.find_spec("dopeplayer")
            folder = os.path.dirname(found.origin or "") if found is not None else ""
    path = os.path.join(folder, name)
    if not folder or not os.path.isfile(path):
        return ""
    os.environ["DOPEPLAYER_LIB"] = path
    return path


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
