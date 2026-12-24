"""A port nobody listens on, for a server a test starts later or an address
that refuses. The system's own pick (bind to port 0) will not do for either:
it comes from the range every other test's servers and connections are handed
ports from, and with the suite in parts at once one of those has it before
this test comes to use it."""
from __future__ import annotations

import random
import socket

_LOW, _HIGH = 20000, 32000      # below what Linux, macOS and Windows hand out by themselves
_pick = random.SystemRandom()   # two parts with one seed would pick the same
_given: set[int] = set()


def free_port() -> int:
    """A TCP and UDP port free now, never the same twice."""
    while True:
        port = _pick.randrange(_LOW, _HIGH)
        if port in _given:
            continue
        try:
            for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
                with socket.socket(socket.AF_INET, kind) as s:
                    s.bind(("0.0.0.0", port))
        except OSError:
            continue
        _given.add(port)
        return port
