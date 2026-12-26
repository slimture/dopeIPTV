"""This program on a slower computer, for a test: few cores, and part of each
one's time eaten up.

Linux only, and with no rights needed: the program's threads are kept on two
cores (``os.sched_setaffinity``), and a small program of ours on each of them
takes its share of the time (``_burn``), and more threads when the player's own
crowd it out. Nothing else on the computer is touched: it only loses what those
two cores had to spare. Off again, every thread has the cores it had.

This file is also the program that eats the time, so it imports nothing of ours.
"""
from __future__ import annotations

import atexit
import hashlib
import os
import subprocess
import sys
import threading
import time

#: name: (cores, how much of each one is left for the program).
KINDS = {"laptop": (2, 0.35), "box": (2, 0.20)}
_lock = threading.RLock()
_now: "_Slow | None" = None


def available() -> bool:
    return hasattr(os, "sched_setaffinity") and os.path.isdir("/proc/self/task")


def _threads() -> list[int]:
    return [int(t) for t in os.listdir("/proc/self/task")]


def _cores(count: int) -> list[int]:
    """The last *count* real cores this program may use, one thread of each."""
    found: dict[str, int] = {}
    for cpu in sorted(os.sched_getaffinity(0)):
        try:
            with open(f"/sys/devices/system/cpu/cpu{cpu}/topology/thread_siblings_list", encoding="ascii") as f:
                core = f.read().strip()
        except OSError:
            core = str(cpu)
        found.setdefault(core, cpu)
    return list(found.values())[-count:]


def _children() -> set[int]:
    """Every program started by this one, and theirs."""
    parents = {}
    for name in os.listdir("/proc"):
        if name.isdigit():
            try:
                with open(f"/proc/{name}/stat", encoding="utf-8", errors="replace") as f:
                    parents[int(name)] = int(f.read().rsplit(")", 1)[1].split()[1])
            except (OSError, ValueError, IndexError):
                pass
    ours, found = os.getpid(), set()
    for pid in parents:
        up = pid
        for _ in range(50):
            up = parents.get(up, 0)
            if up == ours:
                found.add(pid)
                break
    return found


class _Slow:
    def __init__(self, kind: str) -> None:
        count, left = KINDS[kind]
        self.kind = kind
        self.cores = _cores(count)
        self.before: dict[int, set[int]] = {}       # each thread's own cores
        self.usual = os.sched_getaffinity(os.getpid())
        self.eaters = [subprocess.Popen([sys.executable, "-I", os.path.abspath(__file__), str(core), f"{1 - left:.2f}"],
                                        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                       for core in self.cores]
        self.hold()

    def hold(self) -> None:
        """Every thread onto the few cores, also one begun since."""
        want = set(self.cores)
        for tid in _threads():
            try:
                has = os.sched_getaffinity(tid)
                if has != want:
                    self.before[tid] = has
                    os.sched_setaffinity(tid, want)
            except OSError:
                pass            # it has just ended

    def end(self) -> None:
        for eater in self.eaters:
            eater.kill()
            eater.wait()
            if eater.stdin is not None:
                eater.stdin.close()
        want = set(self.cores)
        # Twice: a thread begun while the first round went has them too.
        for _ in range(2):
            for tid in _threads():
                self._back(tid, self.before.get(tid, self.usual), want)
        for pid in _children():     # a program begun meanwhile
            try:
                tids = [int(t) for t in os.listdir(f"/proc/{pid}/task")]
            except OSError:
                continue
            for tid in tids:
                self._back(tid, self.usual, want)

    @staticmethod
    def _back(tid: int, cores: set[int], only: set[int]) -> None:
        try:
            if os.sched_getaffinity(tid) == only:
                os.sched_setaffinity(tid, cores)
        except OSError:
            pass


def use(kind: str) -> None:
    """*kind* of KINDS from now, "" for the computer as it is."""
    global _now
    with _lock:
        if _now is not None:
            slow, _now = _now, None
            slow.end()
        if kind and available():
            _now = _Slow(kind)


def kind() -> str:
    slow = _now
    return slow.kind if slow is not None else ""


def hold() -> None:
    with _lock:
        if _now is not None:
            _now.hold()


atexit.register(use, "")


def _burn(core: int, share: float) -> None:
    """Takes *share* of *core*'s time, till whoever began us is gone."""
    os.sched_setaffinity(0, {core})
    owed, active, stop = [0.0], [1], threading.Event()
    rounds = 400
    for _ in range(3):
        began = time.thread_time()
        hashlib.pbkdf2_hmac("sha256", b"a", b"b", rounds)
        rounds = max(100, int(rounds * 0.004 / max(1e-5, time.thread_time() - began)))      # four milliseconds each: Python's lock is seldom needed

    def eat(number: int) -> None:
        while not stop.is_set():
            if owed[0] > 0 and number < active[0]:
                hashlib.pbkdf2_hmac("sha256", b"a", b"b", rounds)       # leaves Python's lock free
            else:
                time.sleep(0.002)

    for number in range(24):
        threading.Thread(target=eat, args=(number,), daemon=True).start()
    clock, used = time.monotonic(), time.process_time()
    while not stop.is_set():
        time.sleep(0.004)
        now, cpu = time.monotonic(), time.process_time()
        # What it could not take is not taken later: a quarter of a second at most.
        owed[0] = min(0.25, owed[0] + (now - clock) * share - (cpu - used))
        clock, used = now, cpu
        active[0] = max(1, min(24, active[0] + (1 if owed[0] > 0.012 else -1 if owed[0] < 0.004 else 0)))


if __name__ == "__main__":
    threading.Thread(target=_burn, args=(int(sys.argv[1]), float(sys.argv[2])), daemon=True).start()
    sys.stdin.buffer.read()         # its end is ours
    os._exit(0)
