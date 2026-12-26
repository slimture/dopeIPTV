"""Which stream each core was given, and whose it is.

mpv expanded a playlist a channel answered with by itself, over protocols
the app's bridge never saw, so it needed a hook judging each entry. The
app's own player follows only the protocols it is told
(core/net_bridge.follow_schemes: http and https, and rtsp and rtmp through
the bridge, from a source on the internet), so nothing is left to judge
here: what is kept is what the player says it opens (``expect``, ``again``), which the second subtitle asks for.
"""
from __future__ import annotations

import threading
import weakref
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Opened:
    """What the player handed a core (``expect``): the *address* it loads,
    the *source* whose stream it is (core/nerd.source()'s form: its options
    with ``_kind`` and ``_server``; None for none), *web*: the person's own
    page through yt-dlp."""

    address: str = ""
    source: dict | None = None
    web: bool = False


# Allocating the next Opened can collect an old core on the same thread.
# Its weakref finalizer (_forget) takes this lock too.
_lock = threading.RLock()
_expected: dict[int, Opened] = {}


def expect(core: Any, address: str, source: dict | None = None, web: bool = False) -> None:
    """The player is about to load *address* on *core* (``Opened``)."""
    key = id(core)
    with _lock:
        new = key not in _expected
        _expected[key] = Opened(str(address or ""), source if isinstance(source, dict) else None,
                                bool(web))
    if new:
        try:
            weakref.finalize(core, _forget, key)
        except TypeError:
            pass


def again(core: Any, address: str) -> None:
    """The player loads *address* on *core* itself, for the stream it said
    last (``expect``) - the rewind buffer's next run on its server here:
    whose stream it is as it was."""
    was = expected(core)
    expect(core, address, was.source if was is not None else None,
           was.web if was is not None else False)


def expected(core: Any) -> Opened | None:
    with _lock:
        return _expected.get(id(core))


def _forget(key: int) -> None:
    with _lock:
        _expected.pop(key, None)


def on_preloaded(core: Any, callback: Callable[[Any], None]) -> bool:
    """No track can be chosen before the stream opens yet: False."""
    return False
