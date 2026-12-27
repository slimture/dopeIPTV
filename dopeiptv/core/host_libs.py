"""The app's own player's library: ``own_library`` names the package's own copy.
What it takes from the computer - Vulkan, OpenSSL, PulseAudio or ALSA,
D-Bus - it looks for itself, each when it is first needed, and says so where
there is none (its own repository, src/library.rs)."""
from __future__ import annotations

import importlib.util
import os
import sys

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
        folder = getattr(sys, "_MEIPASS", "") or os.path.dirname(sys.executable)
    else:
        source = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "player")
        binding = os.path.join(source, "python")
        checkout = os.path.isfile(os.path.join(binding, "dopeplayer.py"))
        # The binding first: a program the app starts inherits the library's
        # name (a window of its own), but not where the binding is.
        if checkout and binding not in sys.path:
            sys.path.insert(0, binding)
        if os.environ.get("DOPEPLAYER_LIB"):
            return ""
        if checkout:
            folder = os.path.join(source, "target", "release")
        else:
            found = importlib.util.find_spec("dopeplayer")
            folder = os.path.dirname(found.origin or "") if found is not None else ""
    path = os.path.join(folder, name)
    if not folder or not os.path.isfile(path):
        return ""
    os.environ["DOPEPLAYER_LIB"] = path
    return path
