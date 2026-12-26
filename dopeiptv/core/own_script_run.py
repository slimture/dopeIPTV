"""dopeIPTV scripts: running them (own_script.py reads them).

The window hands the ``Engine`` what happens (``event``) and calls ``pump``;
it works for ``SLICE`` seconds at most, says when it wants to be called again,
and asks its ``Host`` for every value and every command. It has no thread,
timer or window of its own, and tests drive it with a clock of theirs.

Nothing a script does may make the app slow, or go on for ever:

- a slice is one command at most, or ``CHECK`` steps at a time until the
  slice's time is up; slices are ``REST`` apart, so scripts that calculate
  never take more than a small part of the window's thread;
- between two waits a run has ``MAX_STEPS``; more, and the script is off;
- a handler has one run: the same thing happening again starts it anew, so
  there are never more runs - or timers - than handlers;
- texts, numbers and names have limits, and so has the log;
- commands: ``MOST_COMMANDS`` in ``COMMANDS_IN`` seconds, and changes of
  channel ``MOST_CHANNELS`` a minute - an account can be closed for that;
- what a script's command makes happen is known to come from it. When that
  has gone round ``MAX_CHAIN`` times without the person, every script in the
  circle is turned off, and says why.
"""
from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any, Protocol

from .own_script import Clock, Expr, Handler, Program, Step, Term, MAX_TEXT, TERMS
from .own_words import say

SLICE = 0.001
REST = 0.012
CHECK = 40
MAX_STEPS = 20_000
MAX_RUNS = 200
MAX_REPEAT = 1000
MAX_WAIT = 86_400.0
MAX_CHAIN = 5
CAUSED_WITHIN = 15.0
MOST_COMMANDS, COMMANDS_IN = 30, 10.0
MOST_CHANNELS = 10
MOST_ERRORS = 5
LOG_LINES = 200
#: A daily time missed by more than this - the computer slept - is not made up for.
LATE = 90

#: What a command may make happen.
_CAUSES = {
    "channel": ("playing", "channel", "stopped", "failed", "weak", "back"),
    "pause": ("paused",), "play": ("resumed", "playing", "channel"), "stop": ("stopped",),
    "volume": ("volume",), "louder": ("volume",), "mute": ("volume",),
    "tv": ("tv_on", "tv_off", "playing", "channel"), "record": ("rec_started", "rec_failed", "rec_finished"),
    "record_stop": ("rec_finished",), "seek": ("playing", "weak", "back", "ended", "resumed"), "sleep": ("stopped",),
}
_CAUSES["step"] = _CAUSES["last"] = _CAUSES["channel"]
_CHANNELS = ("channel", "step", "last")


class Trouble(Exception):
    """What went wrong while a script ran, in words."""


class Host(Protocol):
    """The window, as the scripts know it."""

    def value(self, name: str) -> Any:
        """One of own_script.VALUES: a text, number, bool or Term. While
        viewing privately nothing of what is watched."""

    def do(self, command: str, given: tuple[Any, ...]) -> str | None:
        """One of own_script.COMMANDS, done; words for why it was not."""

    def said(self, script: str, level: str, text: str) -> None:
        """For the script's log: *level* "log", "error" or "off"."""

    def stopped(self, script: str, why: str) -> None:
        """The script was turned off, and why."""


@dataclass
class _Script:
    id: str
    name: str
    program: Program
    names: dict[str, Any] = field(default_factory=dict)
    commands: deque[float] = field(default_factory=lambda: deque(maxlen=MOST_COMMANDS + 1))
    errors: int = 0


@dataclass
class _Run:
    script: _Script
    handler: Handler
    work: Iterator[Any]
    due: float
    #: Whose commands led to this, in their order.
    chain: tuple[str, ...] = ()
    steps: int = 0
    checked: int = 0


@dataclass
class _Cause:
    events: set[str]
    until: float
    chain: tuple[str, ...]


# -- values ------------------------------------------------------------------------

def shown(value: Any) -> str:
    """A value as text."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return say("på", "on") if value else say("av", "off")
    if isinstance(value, (int, float)):
        return str(int(value)) if value % 1 == 0 else f"{value:.3f}".rstrip("0").rstrip(".")
    return str(value)[:MAX_TEXT]


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def number(value: Any) -> float:
    if not _is_number(value):
        raise Trouble(say(f'"{shown(value)[:40]}" är inget tal.', f'"{shown(value)[:40]}" is not a number.'))
    return float(value)


def _true(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    raise Trouble(say(f'"{shown(value)[:40]}" är varken på eller av. Jämför det med något, till exempel: är "…"',
                      f'"{shown(value)[:40]}" is neither on nor off. Compare it with something, such as: is "…"'))


def _same(a: Any, b: Any) -> bool:
    for one, other in ((a, b), (b, a)):
        if isinstance(one, Term) and not isinstance(other, Term):
            return shown(other).casefold().strip() in TERMS[one.id]
    if type(a) is type(b) or (_is_number(a) and _is_number(b)):
        return a.casefold().strip() == b.casefold().strip() if isinstance(a, str) else bool(a == b)
    return shown(a).casefold() == shown(b).casefold()


def _order(a: Any, b: Any) -> tuple[float, float]:
    if isinstance(a, Clock) and isinstance(b, Clock):
        return a.minutes, b.minutes
    return number(a), number(b)


class Engine:
    def __init__(self, host: Host, clock: Callable[[], float] = time.monotonic,
                 now: Callable[[], datetime] = datetime.now) -> None:
        self._host, self._clock, self._now = host, clock, now
        self._scripts: dict[str, _Script] = {}
        self._runs: dict[int, _Run] = {}            # by the handler's id: one each
        self._timers: dict[int, float] = {}         # "every": the next one
        self._daily: dict[int, datetime] = {}       # "every day at": the next one
        self._causes: list[_Cause] = []
        self._channels: deque[float] = deque(maxlen=MOST_CHANNELS)
        self._running: _Run | None = None
        self._busy = False
        #: The longest a slice without a command has taken, in seconds.
        self.longest = 0.0

    # -- which scripts ------------------------------------------------------------

    def put(self, id: str, name: str, program: Program) -> None:
        """*id* runs *program* from now on, its values as from the start."""
        self.drop(id)
        script = self._scripts[id] = _Script(id, name, program)
        now = self._clock()
        for handler in program.handlers:
            if handler.event == "every":
                self._timers[id_(handler)] = now + handler.of[0]
            elif handler.event == "daily":
                self._daily[id_(handler)] = self._next_day(handler)
        first = Handler("", (), None, program.start, 1)
        run = _Run(script, first, iter(()), 0)
        run.work = self._steps(run, program.start)
        try:
            for each in run.work:
                if each is not None:
                    break                           # only values are set here
        except Trouble as e:
            self._trouble(run, e)

    def drop(self, id: str) -> None:
        script = self._scripts.pop(id, None)
        if script is not None:
            for handler in script.program.handlers:
                for each in (self._runs, self._timers, self._daily):
                    each.pop(id_(handler), None)    # type: ignore[attr-defined]

    def __contains__(self, id: str) -> bool:
        return id in self._scripts

    @property
    def asks_stream(self) -> bool:
        return any(s.program.asks_stream for s in self._scripts.values())

    def handlers(self, event: str) -> list[tuple[str, Any]]:
        """Each key or menu item asked for: (script's id, which)."""
        return [(s.id, h.of[0]) for s in self._scripts.values() for h in s.program.handlers if h.event == event]

    # -- what happens ----------------------------------------------------------------

    def event(self, name: str, which: str | None = None, only: str | None = None) -> bool:
        """*name* (own_script.EVENTS) happened; for a key or menu item
        *which*, and *only* that script's. Whether anything was started."""
        chain = self._cause_of(name)
        if chain and max(map(chain.count, chain)) >= MAX_CHAIN:
            self._circle(chain)
            return False
        any_ = False
        for script in list(self._scripts.values()):
            if only is not None and script.id != only:
                continue
            for handler in script.program.handlers:
                if handler.event == name and (which is None or handler.of[0] == which) and script.id in self._scripts:
                    any_ |= self._begin(script, handler, chain)
        return any_

    def test(self, id: str, name: str, program: Program, at: int) -> None:
        """*program*'s handler number *at* once, now, whatever its event and
        condition - and nothing else of it, however long *id* stays here."""
        handler = replace(program.handlers[at], event="", only_if=None)
        self.put(id, name, replace(program, handlers=[handler]))
        self._begin(self._scripts[id], handler, ())

    def _begin(self, script: _Script, handler: Handler, chain: tuple[str, ...]) -> bool:
        if len(self._runs) >= MAX_RUNS and id_(handler) not in self._runs:
            self._host.said(script.id, "error", say("För mycket pågår. Det här hoppades över.", "Too much is going on. This was skipped."))
            return False
        run = _Run(script, handler, iter(()), self._clock(), chain)
        run.work = self._steps(run, handler.steps, handler.only_if)
        self._runs[id_(handler)] = run
        return True

    def _circle(self, chain: tuple[str, ...]) -> None:
        # Those that came round again: one that only set it going is no part of it.
        again = [i for i in dict.fromkeys(chain) if chain.count(i) > 1 and i in self._scripts]
        names = ", ".join(f'"{self._scripts[i].name}"' for i in again)
        for each in again:
            self._off(each, say(f"Det gick runt i en cirkel ({names}): det som görs får samma sak att hända igen. Lägg till ett villkor med om.",
                                f"It went round in a circle ({names}): what is done makes the same thing happen again. Add a condition with if."))

    def _cause_of(self, name: str) -> tuple[str, ...]:
        now = self._clock()
        self._causes = [c for c in self._causes if c.events and c.until > now]
        for cause in reversed(self._causes):
            if name in cause.events:
                cause.events.discard(name)
                return cause.chain
        return ()

    # -- the work --------------------------------------------------------------------

    def pump(self) -> float | None:
        """A slice of work. The seconds until the next is wanted, None when
        nothing waits."""
        if self._busy:                      # a command opened a question: its loop called back
            return REST
        self._busy = True
        try:
            self._times()
            begun = time.perf_counter()
            commands = False
            for key, run in sorted(self._runs.items(), key=lambda kv: kv[1].due):
                if run.due > self._clock() or time.perf_counter() - begun > SLICE:
                    break
                if self._runs.get(key) is run and self._go(key, run, begun):
                    commands = True
                    break
            if not commands:
                self.longest = max(self.longest, time.perf_counter() - begun)
        finally:
            self._busy = False
            self._running = None
        return self.wanted()

    def wanted(self) -> float | None:
        now = self._clock()
        waits = [max(REST, run.due - now) for run in self._runs.values()]
        waits += [max(REST, due - now) for due in self._timers.values()]
        if self._daily:
            # Looked at often enough that a changed clock or a sleep is seen.
            left = (min(self._daily.values()) - self._now()).total_seconds()
            waits.append(max(REST, min(30.0, left)))
        return min(waits) if waits else None

    def _times(self) -> None:
        now = self._clock()
        for script in list(self._scripts.values()):
            for handler in script.program.handlers:
                key = id_(handler)
                if self._timers.get(key, now + 1) <= now:
                    self._timers[key] = now + handler.of[0]
                    self._begin(script, handler, ())
                due = self._daily.get(key)
                if due is not None and due <= self._now():
                    self._daily[key] = self._next_day(handler)
                    if (self._now() - due).total_seconds() <= LATE:
                        self._begin(script, handler, ())
                elif due is not None and (due - self._now()).days > 7:      # the clock was set back
                    self._daily[key] = self._next_day(handler)

    def _next_day(self, handler: Handler) -> datetime:
        days, minutes = handler.of
        now = self._now()
        at = now.replace(hour=minutes // 60, minute=minutes % 60, second=0, microsecond=0)
        for ahead in range(9):
            due = at + timedelta(days=ahead)
            if due > now and _weekday(due) in days:
                return due
        return at + timedelta(days=9)

    def _go(self, key: int, run: _Run, begun: float) -> bool:
        """Work on one run until the slice is over, it waits, or it has done
        a command. Whether it did one."""
        self._running = run
        try:
            while time.perf_counter() - begun < SLICE:
                asked: Any = next(run.work, "over")
                if asked == "over":
                    self._forget(key, run)
                    run.script.errors = 0
                    return False
                if asked is None:
                    continue
                if asked[0] == "wait":
                    run.due = self._clock() + asked[1]
                    run.steps = 0
                    return False
                self._command(run, *asked)
                return True
        except Trouble as e:
            self._forget(key, run)
            self._trouble(run, e)
        except RecursionError:
            self._forget(key, run)
            self._off(run.script.id, say("Skriptet är för djupt.", "The script is too deep."))
        return False

    def _forget(self, key: int, run: _Run) -> None:
        if self._runs.get(key) is run:
            del self._runs[key]

    def _command(self, run: _Run, name: str, given: tuple[Any, ...]) -> None:
        script, now = run.script, self._clock()
        if name == "log":
            self._host.said(script.id, "log", shown(given[0]))
            return
        script.commands.append(now)
        if len(script.commands) > MOST_COMMANDS and now - script.commands[0] < COMMANDS_IN:
            self._off(script.id, say(f"Det gjorde mer än {MOST_COMMANDS} saker på {COMMANDS_IN:.0f} sekunder. Lägg in vänta.",
                                     f"It did more than {MOST_COMMANDS} things in {COMMANDS_IN:.0f} seconds. Put in a wait."))
            return
        if name in _CHANNELS:
            if len(self._channels) == MOST_CHANNELS and now - self._channels[0] < 60:
                self._off(script.id, say(f"Skripten bytte kanal mer än {MOST_CHANNELS} gånger på en minut. Tjänsten kan stänga av den som gör det.",
                                         f"Scripts changed channel more than {MOST_CHANNELS} times in a minute. A provider may shut out who does that."))
                return
            self._channels.append(now)
        caused = _CAUSES.get(name)
        if caused:
            self._causes.append(_Cause(set(caused), now + CAUSED_WITHIN, (*run.chain, run.script.id)))
            del self._causes[:-50]
        why = self._host.do(name, given)
        if why:
            self._host.said(script.id, "error", say(f"Rad {run.handler.line} och framåt: ", f"Line {run.handler.line} on: ") + why)

    def _trouble(self, run: _Run, e: Trouble) -> None:
        run.script.errors += 1
        self._host.said(run.script.id, "error", str(e))
        if run.script.errors >= MOST_ERRORS:
            self._off(run.script.id, say(f"Det blev fel {MOST_ERRORS} gånger i rad. Det senaste: {e}", f"It went wrong {MOST_ERRORS} times in a row. The last: {e}"))

    def _off(self, id: str, why: str) -> None:
        if id in self._scripts:
            self.drop(id)
            self._host.said(id, "off", why)
            self._host.stopped(id, why)

    # -- the steps ----------------------------------------------------------------------

    def _count(self, run: _Run) -> None:
        run.steps += 1
        if run.steps > MAX_STEPS:
            self._off(run.script.id, say("Det räknade för länge utan att vänta och stoppades.", "It worked for too long without a wait and was stopped."))
            raise _Over

    def _steps(self, run: _Run, steps: list[Step], only_if: Expr | None = None) -> Iterator[Any]:
        """The work of a run: None now and then, ("wait", seconds), or
        (command, what it is given)."""
        try:
            if only_if is not None:
                try:
                    if not _true(self._worth(run, only_if)):
                        return
                except Trouble as e:
                    raise _placed(only_if.line, e) from None
            yield from self._block(run, steps)
        except _Over:
            return

    def _block(self, run: _Run, steps: list[Step]) -> Iterator[Any]:
        names = run.script.names
        for step in steps:
            self._count(run)
            if not 0 <= run.steps - run.checked < CHECK:
                run.checked = run.steps
                yield None
            try:
                if step.op == "if":
                    cases, other = step.of
                    for condition, then in cases:
                        if _true(self._worth(run, condition)):
                            yield from self._block(run, then)
                            break
                    else:
                        yield from self._block(run, other)
                elif step.op == "repeat":
                    times = number(self._worth(run, step.of[0]))
                    if times > MAX_REPEAT:
                        raise Trouble(say(f"Högst {MAX_REPEAT} gånger.", f"{MAX_REPEAT} times at most."))
                    for _ in range(int(times)):
                        self._count(run)
                        yield None
                        yield from self._block(run, step.of[1])
                elif step.op == "let":
                    names[step.of[0]] = self._worth(run, step.of[1])
                elif step.op == "done":
                    raise _Over
                else:
                    given = tuple(self._worth(run, x) if isinstance(x, Expr) else x for x in step.of)
                    if step.op == "wait":
                        seconds = given[0] * number(given[1])
                        if not 0 <= seconds <= MAX_WAIT:
                            raise Trouble(say("Det går att vänta högst ett dygn.", "A wait is a day at most."))
                        yield "wait", seconds
                    else:
                        yield step.op, given
            except Trouble as e:
                if getattr(e, "placed", False):
                    raise
                raise _placed(step.line, e) from None

    def _worth(self, run: _Run, e: Expr) -> Any:
        self._count(run)
        op, of = e.op, e.of
        if op == "fixed":
            return of
        if op == "value":
            now = self._now()
            own = {"clock": lambda: Clock(now.hour * 60 + now.minute), "hour": lambda: float(now.hour),
                   "minute": lambda: float(now.minute), "weekday": lambda: Term(_weekday(now))}.get(of)
            return own() if own is not None else _kept(self._host.value(of))
        if op == "name":
            if of not in run.script.names:
                raise Trouble(say(f'"{of}" har inget värde än. Skriv överst: låt {of} vara 0', f'"{of}" has no value yet. Write at the top: let {of} be 0'))
            return run.script.names[of]
        if op == "any":
            return any(_true(self._worth(run, x)) for _s, x in of)
        if op == "all":
            return all(_true(self._worth(run, x)) for _s, x in of)
        if op == "not":
            return not _true(self._worth(run, of))
        if op == "minus":
            return -number(self._worth(run, of))
        if op in ("sum", "product"):
            total = self._worth(run, of[0][1])
            for sign, x in of[1:]:
                total = _reckon(sign, total, self._worth(run, x))
            return total
        a, *rest = [self._worth(run, x) for x in of]
        b = rest[0]
        if op in ("=", "!="):
            return _same(a, b) == (op == "=")
        if op == "contains":
            return shown(b).casefold() in shown(a).casefold()
        if op == "begins":
            return shown(a).casefold().startswith(shown(b).casefold())
        if op == "between":
            (value, low), (_, high) = _order(a, b), _order(a, rest[1])
            if low > high and isinstance(a, Clock):         # over midnight
                return value >= low or value < high
            return low <= value <= high
        x, y = _order(a, b)
        return {"<": x < y, ">": x > y, "<=": x <= y, ">=": x >= y}[op]


def _placed(line: int, e: Trouble) -> Trouble:
    """*e* with the line it happened on."""
    out = Trouble(say(f"Rad {line}: {e}", f"Line {line}: {e}"))
    out.placed = True                       # type: ignore[attr-defined]
    return out


class _Over(Exception):
    """The run is over: it said so itself, or was stopped."""


def id_(handler: Handler) -> int:
    return id(handler)


def _weekday(at: datetime) -> str:
    return ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")[at.weekday()]


def _kept(value: Any) -> Any:
    return value[:MAX_TEXT] if isinstance(value, str) else value


def _reckon(sign: str, a: Any, b: Any) -> Any:
    if sign == "+" and (isinstance(a, (str, Term)) or isinstance(b, (str, Term))):
        text = shown(a) + shown(b)
        if len(text) > MAX_TEXT:
            raise Trouble(say("Texten blev för lång.", "The text grew too long."))
        return text
    x, y = number(a), number(b)
    if sign == "/" and y == 0:
        raise Trouble(say("Det går inte att dela med noll.", "Nothing can be divided by zero."))
    out = x + y if sign == "+" else x - y if sign == "-" else x * y if sign == "*" else x / y
    if not abs(out) <= 1e12:
        raise Trouble(say("Talet blev för stort.", "The number grew too big."))
    return out
