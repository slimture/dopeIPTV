"""dopeIPTV as a Snap from the Snap Store (packaging/snap/snapcraft.yaml),
no Qt.

The snap is the very bundle the .deb carries, put in snapd's sandbox. What
differs is said here, once:

* Whether this run is the snap (``in_snap``): snapd sets ``SNAP`` and
  ``SNAP_NAME`` for what it starts - and a snap of another's (a code editor
  from the store) hands its own on to what its terminal starts, so only our
  name counts.
* The person's own home (``real_home``): snapd gives the snap a HOME of its
  own, ~/snap/dopeiptv/<revision>, copied at every update and kept for the
  one before it. A recording, a download or a folder the person picks
  belongs in their own home (``SNAP_REAL_HOME``), never in there.
* The desktop entry snapd installs for the app (``desktop_id``): the
  window's app_id, so the dock ties the window to its icon.

What the snap cannot do is not offered where it is decided: the store
updates the app by itself (ui/mw_updates.py), standby and power off
(core/standby.py, core/power_off.py), a wake from sleep (core/rec_wake.py),
starting the server with the computer (core/server_autostart.py) and a
desktop entry of the app's own (core/desktop_entry.py).
"""
from __future__ import annotations

import os
import re
from collections.abc import Mapping

#: The snap's name in the store, and its one app's.
NAME = "dopeiptv"
APP = "dopeiptv"

# A snap instance's name: the snap's, and a parallel install's key after "_".
_INSTANCE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,38}[a-z0-9])?(?:_[a-z0-9]{1,10})?")


def in_snap(env: Mapping[str, str] | None = None) -> bool:
    """Whether this run is our snap's."""
    env = os.environ if env is None else env
    return env.get("SNAP_NAME") == NAME and bool(env.get("SNAP"))


def desktop_id(env: Mapping[str, str] | None = None) -> str:
    """The desktop entry snapd installs for the app, without its
    ``.desktop``: <instance>_<app> - dopeiptv_dopeiptv, a parallel install's
    dopeiptv_two_dopeiptv."""
    env = os.environ if env is None else env
    instance = env.get("SNAP_INSTANCE_NAME") or NAME
    if not _INSTANCE.fullmatch(instance) or instance.split("_", 1)[0] != NAME:
        instance = NAME
    return f"{instance}_{APP}"


def real_home(env: Mapping[str, str] | None = None) -> str:
    """The person's own home: ``SNAP_REAL_HOME`` in our snap, else ~."""
    env = os.environ if env is None else env
    if in_snap(env):
        real = env.get("SNAP_REAL_HOME") or ""
        if os.path.isabs(real) and os.path.isdir(real):
            return os.path.normpath(real)
    return os.path.expanduser("~")
