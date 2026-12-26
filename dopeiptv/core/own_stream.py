"""A stream read by the app's own player and handed on as MPEG-TS, its
picture and sound as they came: an adaptive (HLS, DASH) channel for the home
server's restream (core/restream.py) and an encrypted one for the rewind
buffer (core/decrypt_here.py). No Qt.

``open_copy`` gives what the buffer reads a provider's answer as
(core/dvr_ingest.Ingest): ``iter_content``, ``close``. The one connection to
the provider is the player's, and gone once ``close`` comes back. The
player is handed an alias of the app's bridge (core/net_bridge.hand_over),
as every program the app starts was: where a connection may land, the
source's login, its proxy and its certificate are the bridge's to decide,
and nothing the player could write names the address.

The buffer decides when a stream is tried again, not the player: one that
could not be opened, or that sent nothing for ``QUIET_S``, ends here.
"""
from __future__ import annotations

import queue
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

from . import own_convert
from .log import log

#: Without a byte for this long the stream is over.
QUIET_S = 20.0
#: What waits for the reader at most: pieces, each of what the player wrote
#: at once (a second's worth or less).
WAITING = 64
_LOOK = 0.25


class NoWay(Exception):
    """The address could not be handed over privately."""


class Copied:
    """The stream as a provider's answer. ``refused`` once it has ended
    without a byte: it could not be read."""

    raw = None

    def __init__(self, begin: Callable[[Callable[..., bool]], own_convert.Conversion],
                 done: Callable[[], Any]) -> None:
        self._pieces: queue.Queue[bytes] = queue.Queue(WAITING)
        self._closed = threading.Event()
        self._done: Callable[[], Any] | None = done
        self.refused = False
        try:
            self._job = begin(self._take)
        except BaseException:
            self._let_go()
            raise

    def _take(self, _name: str | None, data: bytes | None) -> bool:
        while data and not self._closed.is_set():
            try:
                self._pieces.put(data, timeout=_LOOK)
                return True
            except queue.Full:
                continue
        return not self._closed.is_set()

    def raise_for_status(self) -> None:
        return None

    def iter_content(self, size: int) -> Iterator[bytes]:
        got, last = False, time.monotonic()
        while not self._closed.is_set():
            ended = self._job.poll() is not None
            try:
                data = self._pieces.get(timeout=0 if ended else _LOOK)
            except queue.Empty:
                # Never open yet and tried again by the player: that is the
                # buffer's to do. One that ran goes on past a piece it misses.
                if ended or (self._job.reconnects and not got) or time.monotonic() - last > QUIET_S:
                    break
                continue
            got, last = True, time.monotonic()
            for at in range(0, len(data), size):
                yield data[at:at + size]
        if not got and not self._closed.is_set():
            self.refused = True
            log.info("own stream: nothing came of it (%s)", self._job.error or "no answer")

    def close(self) -> None:
        self._closed.set()
        self._job.close()
        self._let_go()

    def _let_go(self) -> None:
        done, self._done = self._done, None
        if done is not None:
            done()


def open_copy(src: dict | None, url: str, headers: dict[str, str], agent: str, pick: Any,
              keys: tuple[tuple[str, str], ...] = ()) -> Copied:
    """The stream of source *src* at *url* as ``Copied``, with *headers* and
    user agent *agent*, one picture quality (*pick*, core/manifest_pick.py),
    decrypted with *keys*. NoWay when its address cannot be handed over;
    own_convert.Failed when the player cannot begin."""
    from . import net_bridge
    way = net_bridge.hand_over(src, url, headers, pick=pick)
    if way is None or not way.bridged:
        if way is not None:
            way.close()
        raise NoWay
    options: dict[str, Any] = {"proxy": way.bridge.address, "user-agent": agent}
    safe, _held = net_bridge.split_headers(headers)
    for name, value in safe.items():
        options[f"header:{name}"] = value
    if keys:
        options["clearkey"] = own_convert.options_text(keys)
    return Copied(lambda take: own_convert.Conversion(way.address, take, "ts", options), way.close)
