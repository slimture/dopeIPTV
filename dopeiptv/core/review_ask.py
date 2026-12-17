"""When the app asks for a review: twice at most, ever - and never again
once one was sent, no Qt (ui/mw_review.py asks; the clock is handed in).

- The first time in a session at least ``ASK_AFTER_S`` after the window
  came up, once this copy was first started ``FIRST_AFTER_DAYS`` ago or
  more. *First started* is core/donate_rhythm's ``donate_first_seen``
  (``K_FIRST``): every start since 1.7 notes it (``rhythm.migrate``, before
  the window arms this) - the first run, or the first thing ever watched
  when that was earlier. So someone who has used the app a while is asked a
  few minutes after the first start of a version with reviews; a new
  install waits two days. With no such note (it is noted at every start, so
  only a settings file that cannot be written) nothing is asked.
- The second time only when no review was sent since - the card dismissed,
  left alone or the window it opened closed without Send -, at least
  ``AGAIN_AFTER_DAYS`` after the first, again in a session's
  ``ASK_AFTER_S``.
- Never once a review was sent, from the card or from Help.

What else keeps it quiet - the first-run guide, a kids profile, private
viewing, the demo, full screen, TV mode, the pop-out, offline mode, a
modified build, another decision waiting - is the window's to see; the day
the tip's heart is bright (``tip_bright``) is read here.

Every key is the household's (a review is of the app, not of one person -
none is in core/profiles.py's split), never synced (core/sync.py's
``review_`` prefix) nor taken from a backup (core/backup.py leaves them out):
another computer was asked on its own.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from . import donate_rhythm as rhythm
from .num import number, whole

DAY = 86400
#: How long the window is up in a session before it may ask.
ASK_AFTER_S = 5 * 60
#: The first ask: this copy first started at least this long ago.
FIRST_AFTER_DAYS = 2
#: The second ask: at least this long after the first.
AGAIN_AFTER_DAYS = 30
#: The most it ever asks.
MOST = 2

#: How many times it asked; when it asked last (epoch seconds); "true" once
#: a review was sent.
K_ASKS = "review_asks"
K_ASKED_AT = "review_asked_at"
K_SENT = "review_sent"
KEYS = (K_ASKS, K_ASKED_AT, K_SENT)

#: What ``due`` says: ask now, not yet (look again), never again.
ASK, WAIT, NEVER = "ask", "wait", "never"


class Settings(Protocol):
    def value(self, key: str, default: Any = None) -> Any: ...

    def setValue(self, key: str, value: Any) -> None: ...  # noqa: N802 - Qt's name


@dataclass(frozen=True)
class State:
    """What is stored, read once (core/num: a value that is no number is
    none)."""
    asks: int = 0
    asked_at: float = 0.0
    sent: bool = False
    first: float = 0.0

    @classmethod
    def read(cls, settings: Settings) -> State:
        return cls(asks=whole(settings.value(K_ASKS), 0, lo=0, hi=1_000_000),
                   asked_at=number(settings.value(K_ASKED_AT), 0.0, lo=0),
                   sent=str(settings.value(K_SENT, "")).strip().lower() == "true",
                   first=number(settings.value(rhythm.K_FIRST), 0.0, lo=0))


def due(state: State, now: float, up_s: float) -> str:
    """ASK, WAIT or NEVER at *now*, the window up for *up_s* seconds."""
    if state.sent or state.asks >= MOST:
        return NEVER
    if up_s < ASK_AFTER_S:
        return WAIT
    if state.asks == 0:
        if state.first <= 0 or now < state.first + FIRST_AFTER_DAYS * DAY:
            return WAIT
        return ASK
    if now < state.asked_at + AGAIN_AFTER_DAYS * DAY:
        return WAIT
    return ASK


def asked(settings: Settings, now: float) -> int:
    """It asked at *now*: one more time. Which time that was (1 or 2)."""
    n = min(MOST, State.read(settings).asks + 1)
    settings.setValue(K_ASKS, n)
    settings.setValue(K_ASKED_AT, int(now))
    return n


def mark_sent(settings: Settings) -> None:
    """A review was sent: never asked again."""
    settings.setValue(K_SENT, "true")


def tip_bright(settings: rhythm.Settings, now: float) -> bool:
    """The tip's heart is in its colour today (core/donate_rhythm's BRIGHT,
    a period's first day, while asking for tips is on): one ask a day is
    enough."""
    return rhythm.asking(settings) and rhythm.Rhythm.read(settings).phase(now) == rhythm.BRIGHT
