"""Resor på ett dåligt nät, bara för prov: hur fort det går, hur sent det kommer
och när allt dör, sekund för sekund. Samma läge och frö ger exakt samma resa.

Resan är en rad delar. `Journey.text` ger den till spelaren (`dope_set` "simulate"),
och `Link` bromsar den som hämtar i Python på samma sätt.
"""
import bisect
import math
import random
import threading
import time
from dataclasses import dataclass

LENGTH = 1800.0  # Sedan börjar resan om.
#: Vad som händer med förbindelsen som är öppen när delen börjar, och med nya försök.
KEEPS, DIES, BREAKS = "k", "d", "b"
OPENS, WAITS, REFUSED, NO_NAME = "o", "v", "n", "u"
MODES = ("train", "wifi", "hotel", "server")
#: Så länge räcker det som får komma på en gång efter ett uppehåll, i sekunder.
BURST = 0.25


@dataclass(frozen=True)
class Part:
    seconds: float
    rate: float         # bitar per sekund
    delay: float        # sekunder fram och tillbaka
    old: str = KEEPS
    new: str = OPENS
    what: str = "net"   # net, stop, tunnel, mast eller down


def _train(r):
    """4G på tåg: 2-30 Mbit/s, 50-300 ms, tunnel 3-20 s någon gång per par minuter."""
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
            yield Part(1 + 2 * r.random(), 2e6, 0.3)  # Det blir sämre på vägen in.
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
    """Svagt wifi: 3-25 Mbit/s, många korta stopp och sällan ett längre."""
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
    """Trångt hotellnät: 3-12 Mbit/s, sent, och ibland tyst i några sekunder."""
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
    """Dålig server: nätet är bra, men servern bryter, nekar, är tyst eller långsam."""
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
            # Avrundat, så att spelaren och Python räknar på samma tal.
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
        """Så många sekunder är kvar av delen vid `t`."""
        _, t, n = self._where(t)
        return self.starts[n] + self.parts[n].seconds - t

    def bytes(self, t):
        """Så mycket har nätet hunnit med fram till `t`."""
        rounds, t, n = self._where(t)
        return rounds * self.total + self.sent[n] + (t - self.starts[n]) * self.parts[n].rate / 8

    def fate(self, since, now):
        """Vad som har hänt med en förbindelse från `since`: KEEPS, DIES eller BREAKS."""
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
        """Delarna som började efter `since` och fram till `now`."""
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
        """Vad som var fel med nätet vid `at` eller strax före: det värsta av det."""
        near = {self.part(at).what} | {part.what for _, part in self.changes(at - back, at)} | {self.part(max(0.0, at - back)).what}
        return next(what for what in ("tunnel", "down", "mast", "stop", "net") if what in near)

    def text(self, elapsed=0.0):
        """Resan för `dope_set` "simulate", när den har pågått i `elapsed` sekunder."""
        parts = (f"{p.seconds:.2f},{p.rate / 1000:.0f},{p.delay * 1000:.0f},{p.old}{p.new}" for p in self.parts)
        return f"{elapsed:.3f}/" + ";".join(parts)


class Link:
    """Nätet som alla förbindelser delar. `clock` ger sekunder sedan resan började."""

    def __init__(self, journey, start=None, clock=time.monotonic):
        self.journey, self._clock = journey, clock
        self.start = clock() if start is None else start
        self._lock = threading.Lock()
        self._sent = self._free = 0.0
        self._begun = False

    def now(self):
        return self._clock() - self.start

    def room(self):
        """Så många bytes får komma nu."""
        with self._lock:
            now = self.now()
            part = self.journey.part(now)
            sent = max(self._sent, self.journey.bytes(now - part.delay / 2)) if now > part.delay / 2 else self._sent
            if self._begun:
                self._free = min(self._free + sent - self._sent, max(part.rate / 8 * BURST, 64 << 10))
            self._sent, self._begun = sent, True
            # Utan nät kommer inte heller det som redan var på väg.
            return int(self._free) if part.rate else 0

    def took(self, count):
        with self._lock:
            self._free -= count

    def fate(self, since):
        return self.journey.fate(since, self.now())


def mbit(rate):
    return math.floor(rate / 1e5 + 0.5) / 10
