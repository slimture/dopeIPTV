"""Journeys on a bad network, only for tests: how fast it goes, how late it arrives
and when everything dies, second by second. The same mode and seed give exactly the same journey.

The journey is a list of parts. `Journey.text` gives it to the player (`dope_set` "simulate"),
and `Link` throttles whoever fetches in Python in the same way.
"""
import bisect
import math
import random
import threading
import time
from dataclasses import dataclass

LENGTH = 1800.0  # Then the journey starts over.
#: What happens to the connection that is open when the part starts, and to new attempts.
KEEPS, DIES, BREAKS = "k", "d", "b"
OPENS, WAITS, REFUSED, NO_NAME = "o", "v", "n", "u"
MODES = ("train", "wifi", "hotel", "server")
#: How long what may arrive at once after an interruption lasts, in seconds.
BURST = 0.25


@dataclass(frozen=True)
class Part:
    seconds: float
    rate: float         # bits per second
    delay: float        # seconds there and back
    old: str = KEEPS
    new: str = OPENS
    what: str = "net"   # net, stop, tunnel, mast or down


def _train(r):
    """4G on a train: 2-30 Mbit/s, 50-300 ms, tunnel 3-20 s once every couple of minutes."""
    place, tunnel, mast, stop = r.random(), 60 + 90 * r.random(), 20 + 40 * r.random(), 15 + 20 * r.random()
    at, first = 0.0, True
    while True:
        place = min(1.0, max(0.0, place + (r.random() - 0.5) * 0.7))
        rate = 2e6 * 15 ** place
        delay = 0.05 + 0.25 * r.random() * (1.3 - place)
        seconds = 1 + 3 * r.random()
        yield Part(seconds, rate, min(delay, 0.3))
        at += seconds
        if at >= tunnel:
            yield Part(1 + 2 * r.random(), 2e6, 0.3)  # It gets worse on the way in.
            long = 3 + 17 * r.random() ** 1.5
            old = DIES if first else r.choice((KEEPS, KEEPS, DIES, BREAKS))
            yield Part(long, 0, 0.3, old, r.choice((NO_NAME, REFUSED, WAITS)), "tunnel")
            first, tunnel = False, at + long + 80 + 80 * r.random()
        elif at >= mast:
            yield Part(0.3 + 1.2 * r.random(), 0, 0.2, r.choice((KEEPS, DIES, BREAKS)), WAITS, "mast")
            mast = at + 45 + 60 * r.random()
        elif at >= stop:
            yield Part(0.3 + 1.2 * r.random(), 0, 0.2, what="stop", new=WAITS)
            stop = at + 15 + 25 * r.random()
        at += 1


def _wifi(r):
    """Weak wifi: 3-25 Mbit/s, many short stops and rarely a longer one."""
    at, gone = 0.0, 100 + 120 * r.random()
    while True:
        seconds = 2 + 10 * r.random()
        yield Part(seconds, 3e6 * 8 ** r.random(), 0.005 + 0.12 * r.random() ** 2)
        at += seconds
        if at >= gone:
            yield Part(2 + 4 * r.random(), 0, 0.05, BREAKS, NO_NAME, "down")
            gone = at + 180 + 180 * r.random()
        else:
            yield Part(0.2 + 1.3 * r.random() ** 2, 0, 0.05, new=WAITS, what="stop")


def _hotel(r):
    """Congested hotel network: 3-12 Mbit/s, late, and sometimes silent for a few seconds."""
    at, gone = 0.0, 150 + 150 * r.random()
    while True:
        seconds = 5 + 20 * r.random()
        yield Part(seconds, 3e6 * 4 ** r.random(), 0.08 + 0.32 * r.random())
        at += seconds
        if at >= gone:
            yield Part(1 + 2 * r.random(), 0, 0.2, DIES, WAITS, "down")
            gone = at + 240 + 120 * r.random()
        elif r.random() < 0.5:
            yield Part(0.5 + 2.5 * r.random(), 0, 0.2, new=WAITS, what="stop")


def _server(r):
    """Bad server: the network is good, but the server disconnects, refuses, is silent or slow."""
    while True:
        yield Part(15 + 40 * r.random(), 40e6, 0.03)
        which = r.random()
        if which < 0.35:
            yield Part(0.1 + 6 * r.random() ** 2, 0, 0.03, BREAKS, REFUSED, "down")
        elif which < 0.55:
            yield Part(1 + 5 * r.random(), 0, 0.03, new=WAITS, what="stop")
        elif which < 0.7:
            yield Part(6 + 6 * r.random(), 0, 0.03, DIES, OPENS, "down")
        else:
            yield Part(4 + 10 * r.random(), 4e6, 0.03)


class Journey:
    def __init__(self, parts):
        self.parts = [p for p in parts if p.seconds > 0]
        self.starts, self.sent, at, sent = [], [], 0.0, 0.0
        for p in self.parts:
            self.starts.append(at)
            self.sent.append(sent)
            at += p.seconds
            sent += p.seconds * p.rate / 8
        self.length, self.total = at, sent

    @classmethod
    def of(cls, mode, seed=1, length=LENGTH):
        parts, at = [], 0.0
        r = random.Random(f"{mode} {seed}")
        for part in {"train": _train, "wifi": _wifi, "hotel": _hotel, "server": _server}[mode](r):
            # Rounded, so that the player and Python compute with the same numbers.
            part = Part(round(part.seconds, 2), round(part.rate / 1000) * 1000.0, round(part.delay, 3), part.old, part.new, part.what)
            parts.append(part)
            at += part.seconds
            if at >= length:
                return cls(parts)

    def _where(self, t):
        rounds, t = divmod(max(0.0, t), self.length)
        return int(rounds), t, max(0, bisect.bisect_right(self.starts, t) - 1)

    def part(self, t):
        return self.parts[self._where(t)[2]]

    def left(self, t):
        """How many seconds are left of the part at `t`."""
        _, t, n = self._where(t)
        return self.starts[n] + self.parts[n].seconds - t

    def bytes(self, t):
        """How much the network has managed up to `t`."""
        rounds, t, n = self._where(t)
        return rounds * self.total + self.sent[n] + (t - self.starts[n]) * self.parts[n].rate / 8

    def fate(self, since, now):
        """What has happened to a connection from `since`: KEEPS, DIES or BREAKS."""
        rounds, _, n = self._where(since)
        while True:
            n += 1
            if n == len(self.parts):
                rounds, n = rounds + 1, 0
            if rounds * self.length + self.starts[n] > now:
                return KEEPS
            if self.parts[n].old != KEEPS:
                return self.parts[n].old

    def changes(self, since, now):
        """The parts that started after `since` and up to `now`."""
        rounds, _, n = self._where(since)
        while True:
            n += 1
            if n == len(self.parts):
                rounds, n = rounds + 1, 0
            at = rounds * self.length + self.starts[n]
            if at > now:
                return
            yield at, self.parts[n]

    def blame(self, at, back=4.0):
        """What was wrong with the network at `at` or just before: the worst of it."""
        near = {self.part(at).what} | {part.what for _, part in self.changes(at - back, at)} | {self.part(max(0.0, at - back)).what}
        return next(what for what in ("tunnel", "down", "mast", "stop", "net") if what in near)

    def text(self, elapsed=0.0):
        """The journey for `dope_set` "simulate", when it has been going on for `elapsed` seconds."""
        parts = (f"{p.seconds:.2f},{p.rate / 1000:.0f},{p.delay * 1000:.0f},{p.old}{p.new}" for p in self.parts)
        return f"{elapsed:.3f}/" + ";".join(parts)


class Link:
    """The network that all connections share. `clock` gives seconds since the journey started."""

    def __init__(self, journey, start=None, clock=time.monotonic):
        self.journey, self._clock = journey, clock
        self.start = clock() if start is None else start
        self._lock = threading.Lock()
        self._sent = self._free = 0.0
        self._begun = False

    def now(self):
        return self._clock() - self.start

    def room(self):
        """How many bytes may arrive now."""
        with self._lock:
            now = self.now()
            part = self.journey.part(now)
            sent = max(self._sent, self.journey.bytes(now - part.delay / 2)) if now > part.delay / 2 else self._sent
            if self._begun:
                self._free = min(self._free + sent - self._sent, max(part.rate / 8 * BURST, 64 << 10))
            self._sent, self._begun = sent, True
            # Without network, what was already on its way does not arrive either.
            return int(self._free) if part.rate else 0

    def took(self, count):
        with self._lock:
            self._free -= count

    def fate(self, since):
        return self.journey.fate(since, self.now())


def mbit(rate):
    return math.floor(rate / 1e5 + 0.5) / 10
