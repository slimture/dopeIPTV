"""What a program a test started was handed, as every account on the computer
reads it (/proc/<pid>/cmdline) - once it runs. Until its exec the new process
has the words of the one that started it, pytest's own ("-p
no:cacheprovider"), and on a busy computer that is what a test read."""
from __future__ import annotations

import os
import time


def _read(pid: int | str, name: str) -> bytes:
    try:
        with open(f"/proc/{pid}/{name}", "rb") as fh:
            return fh.read()
    except OSError:
        return b""


def started(proc, secs: float = 10.0) -> tuple[bytes, bytes]:
    """The arguments and the environment of *proc* (a Popen), read once it is
    the program asked for. With no /proc, or the program done already (its
    cmdline reads empty), the words Popen handed it and no environment."""
    own = _read(os.getpid(), "cmdline")
    until = time.monotonic() + secs
    while own and (argv := _read(proc.pid, "cmdline")):
        if argv != own:
            env = _read(proc.pid, "environ")
            return argv, env
        if time.monotonic() > until:
            break
        time.sleep(0.005)
    words = proc.args if isinstance(proc.args, (list, tuple)) else [proc.args]
    return b"\0".join(os.fsencode(w) for w in words), b""
