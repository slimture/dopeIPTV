"""A bad network and a slow computer, simulated while watching: for the test
version only (``available``), chosen in the menu bar (ui/mw_simulate.py).

The network is a journey (python/resa.py beside dopeplayer): how fast it goes,
how late it comes and when all of it dies, the same each time for the same
seed. It sits where the stream is fetched, once: the rewind buffer's own
connection is held back here (``through``), and the player holds back the ones
it makes itself (``for_player``) - never both, and never a connection more.
"""
from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

from .log import log

try:
    import resa
except ImportError:         # not beside our own player
    resa = None

NETWORKS = ("train", "wifi", "hotel", "server")
COMPUTERS = ("laptop", "box")     # slow_computer.KINDS; that file is read when one is chosen
_NAMES = {"train": "4G on a train", "wifi": "weak Wi-Fi", "hotel": "crowded hotel network", "server": "bad server",
          "laptop": "old laptop", "box": "cheap TV box"}
#: What the log calls a part of the journey in which nothing comes.
_WHAT = {"tunnel": "tunnel", "down": "no connection", "mast": "change of mast"}

_lock = threading.Lock()
_link: Any = None
_network = ""
_seed = 1
_number = 0             # one more for each change of the network
_told = 0.0             # how far the log has come along the journey
_open_tunnel: tuple[float, str] | None = None
_no_card = False
_slowed = False         # a slower computer has been chosen
_lines: list[str] = []


def available() -> bool:
    """Only the test version, which spela.sh starts with its own log."""
    return resa is not None and ("DOPE_SPELLOGG" in os.environ or "DOPE_SIMULATE" in os.environ)


def _say(text: str) -> None:
    with _lock:
        _lines.append(text)
    log.info("simulate: %s", text)


def words() -> str:
    """What is on, for the log."""
    with _lock:
        parts = [f"network {_NAMES[_network]}, journey {_seed}"] if _network else []
    if computer():
        parts.append(f"computer {_NAMES[computer()]}")
    if _no_card:
        parts.append("no graphics card")
    return ", ".join(parts)


def use_network(name: str, seed: int = 1) -> None:
    """The journey *name* from its beginning, "" for the network as it is."""
    global _link, _network, _seed, _number, _told, _open_tunnel
    link = resa.Link(resa.Journey.of(name, seed)) if name and resa is not None else None
    with _lock:
        _link, _network, _seed, _told, _open_tunnel = link, name if link else "", seed, 0.0, None
        _number += 1
    _say(f"on: {words() or 'nothing'}")


def use_computer(name: str) -> None:
    global _slowed
    from . import slow_computer
    _slowed = True
    slow_computer.use(name)
    _say(f"on: {words() or 'nothing'}")


def use_no_card(on: bool) -> None:
    """The processor decodes, whatever is chosen: from the next channel."""
    global _no_card
    _no_card = on
    _say(f"on: {words() or 'nothing'}")


def network() -> tuple[str, int]:
    return _network, _seed


def computer() -> str:
    if not _slowed:
        return ""
    from . import slow_computer
    return slow_computer.kind()


def no_card() -> bool:
    return _no_card


def for_player() -> tuple[int, str]:
    """The journey as dopeplayer takes it (dope_set "simulate"), and its number."""
    with _lock:
        return _number, _link.journey.text(_link.now()) if _link is not None else ""


def number() -> int:
    return _number


def status() -> tuple[str, str, float, float, float]:
    """(network, what the part is, seconds left of it, bits a second, seconds of
    delay) just now - all empty when no journey is on."""
    with _lock:
        link, name = _link, _network
    if link is None:
        return "", "", 0.0, 0.0, 0.0
    now = link.now()
    part = link.journey.part(now)
    return name, part.what, link.journey.left(now), part.rate, part.delay


def news() -> list[str]:
    """What has happened since anyone asked last, for the play log: each line
    once, however many players there are."""
    global _told, _open_tunnel
    with _lock:
        out, _lines[:] = list(_lines), []
        if _link is None:
            return out
        now = _link.now()
        for at, part in _link.journey.changes(_told, now):
            if _open_tunnel is not None:
                out.append(f"{_open_tunnel[1]} ends after {at - _open_tunnel[0]:.1f} s")
                _open_tunnel = None
            if part.what in _WHAT:
                _open_tunnel = (at, _WHAT[part.what])
                how = {"k": "the connection survives", "d": "the connection dies silently", "b": "the connection is cut"}[part.old]
                out.append(f"{_WHAT[part.what]} begins, {part.seconds:.1f} s, {how}")
        _told = now
    return out


def _wait(link: Any, stop: threading.Event | None, seconds: float) -> None:
    if stop is None:
        time.sleep(seconds)
    elif stop.wait(seconds):
        raise OSError("given up")


def through(open_it: Callable[..., Any], stop: threading.Event | None = None, **kw: Any) -> Any:
    """*open_it*'s answer over the journey's network - while none is chosen
    just the same, but one chosen later reaches this connection as well."""
    if not available():
        return open_it(**kw)
    import requests
    timeout = kw.get("timeout") or (10.0, 20.0)
    connect, silence = timeout if isinstance(timeout, tuple) else (timeout, timeout)
    began = time.monotonic()
    while (link := _link) is not None:
        part = link.journey.part(link.now())
        if part.new == resa.WAITS:
            if time.monotonic() - began > connect:
                raise requests.exceptions.ConnectTimeout("timed out (simulated)")
            _wait(link, stop, 0.05)
            continue
        trips = 4 if str(kw.get("url", "")).startswith("https") else 2      # TCP, TLS and the question
        _wait(link, stop, part.delay * (trips if part.new == resa.OPENS else 1))
        if part.new == resa.NO_NAME:
            raise requests.exceptions.ConnectionError("Temporary failure in name resolution (simulated)")
        if part.new == resa.REFUSED:
            raise requests.exceptions.ConnectionError("Connection refused (simulated)")
        break
    return _Answer(open_it(**kw), stop, silence)


class _Answer:
    """A provider's answer whose bytes come over the journey's network."""

    PIECE = 16 * 1024

    def __init__(self, inner: Any, stop: threading.Event | None, silence: float) -> None:
        self._inner, self._stop, self._silence, self._closed = inner, stop, silence, False

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    @property
    def inner(self) -> Any:
        return self._inner

    def set_silence(self, seconds: float) -> None:
        self._silence = seconds

    def close(self) -> None:
        self._closed = True
        self._inner.close()

    def iter_content(self, size: int = 1, *more: Any) -> Iterator[bytes]:
        since: tuple[int, float] | None = None
        for piece in self._inner.iter_content(min(size, self.PIECE), *more):
            quiet = time.monotonic()
            while (link := _link) is not None and not self._closed:
                if since is None or since[0] != _number:
                    since = (_number, link.now())
                fate = link.fate(since[1])
                if fate == resa.BREAKS:
                    self._broken("Connection reset by peer (simulated)")
                if fate == resa.KEEPS and link.room() >= len(piece):
                    link.took(len(piece))
                    break
                if time.monotonic() - quiet > self._silence:
                    self._broken("Read timed out. (simulated)", silent=True)
                if self._stop is not None and self._stop.wait(0.05 if fate == resa.DIES else 0.004):
                    return
                if self._stop is None:
                    time.sleep(0.004)
            if self._closed:
                return
            yield piece

    @staticmethod
    def _broken(text: str, silent: bool = False) -> None:
        import requests
        raise (requests.exceptions.ReadTimeout if silent else requests.exceptions.ConnectionError)(text)
