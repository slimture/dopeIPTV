"""Is the account playing somewhere else? What the window saw of a stream -
its drops, its failed starts, its stalls - put beside what the provider says
of the account, no Qt. It only judges (ui/mw_account_use.py asks and shows):
how a stream is opened, read or opened again does not depend on it.

The app's own connections come first. When they take up the account by
themselves they are named (OWN); "another device" (ELSEWHERE) is said only of
what they cannot account for - and a provider's count is late: a stream the
app just let go may still be in it (ECHO_S, IDLE_S). One drop that recovers
says nothing. An account that has ended, or is disabled, has a sentence of
its own already."""
from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from .connections import NO_LIMIT
from .num import whole

#: Drops and failed starts count together within this.
WINDOW_S = 60.0
#: The app has held nothing for this long: what the provider still counts is
#: not the app's.
IDLE_S = 30.0
#: A try right after a drop may be refused for the dropped stream itself,
#: still counted: no failed start of its own.
ECHO_S = 5.0
#: The account is asked at most this often, and an answer is good as long.
ASK_EVERY_S = 60.0
#: So many drops within the window say it without the account's word.
DROPS = 3
#: A picture this long without a new drop: over.
STEADY_S = 20.0
#: ... and this long: the login's count says nothing any more.
LOGIN_S = 600.0

ELSEWHERE, OWN = "elsewhere", "own"


@dataclass(frozen=True)
class Answer:
    """What the provider said of the account: how many are in use and how
    many it allows (None: not said), and whether it has ended."""
    active: int | None = None
    limit: int | None = None
    ended: bool = False

    @classmethod
    def of(cls, user_info: Mapping[str, Any] | None, now: float | None = None) -> Answer | None:
        """From an account_info answer's user_info; None for none."""
        if not isinstance(user_info, Mapping) or not user_info:
            return None
        status = str(user_info.get("status") or "").strip().lower()
        end = whole(user_info.get("exp_date"), lo=0, hi=1 << 40)
        ended = (status not in ("", "active")
                 or bool(end) and (end or 0) < (time.time() if now is None else now))
        limit = whole(user_info.get("max_connections"), lo=0, hi=10_000)
        return cls(whole(user_info.get("active_cons"), lo=0, hi=10_000), limit or None, ended)


@dataclass(frozen=True)
class Verdict:
    """What to say: ELSEWHERE with the account's *limit* (None: no figure to
    give), or OWN - the app's own connections take it up."""
    what: str
    limit: int | None = None


class AccountUse:
    """One play at a time: what a person starts, with the app's own tries
    to open it again."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._login: dict[str, float] = {}      # full at login, none of it ours
        self._asked: dict[str, float] = {}
        self._answers: dict[str, tuple[float, Answer | None]] = {}
        self._counts: set[str] = set()          # has said more than 0 in use
        self._held = -1e9                       # when the app last held one
        self.begin("")

    # -- what happens ------------------------------------------------------------

    def login(self, account: str, answer: Answer | None, own: int) -> None:
        """*account* logged in while the app held *own* of its connections."""
        self._note_counts(account, answer)
        full = (answer is not None and not answer.ended and answer.limit is not None
                and (answer.active or 0) >= answer.limit)
        if full and not own and self.idle():
            self._login[account] = self._clock()
        else:
            self._login.pop(account, None)

    def holding(self) -> None:
        """The app holds a connection now: the player's picture or another."""
        self._held = self._clock()

    def idle(self) -> bool:
        return self._clock() - self._held >= IDLE_S

    def begin(self, account: str) -> None:
        """A person starts something on *account*."""
        self.account = account
        self._cuts: list[float] = []
        self._fails: list[float] = []
        self._stalled = -1e9
        self._refused = False

    def cut(self) -> None:
        """The stream had played, and was cut off."""
        self._cuts = [*self._recent(self._cuts), self._clock()]

    def failed(self, refused: bool = False, final: bool = False) -> None:
        """It would not start. *refused*: the provider said no, or sent a
        page in its place. *final*: the app gives it up."""
        now = self._clock()
        self._refused = self._refused or refused
        if final or not self._cuts or now - self._cuts[-1] >= ECHO_S:
            self._fails = [*self._recent(self._fails), now]

    def stall(self) -> None:
        self._stalled = self._clock()

    def steady(self, seconds: float) -> bool:
        """The picture has run *seconds* without a new drop: whether that is
        the end of it."""
        if seconds >= LOGIN_S:
            self._login.pop(self.account, None)
        if seconds < STEADY_S:
            return False
        self._cuts, self._fails, self._stalled, self._refused = [], [], -1e9, False
        return True

    # -- the account's word ------------------------------------------------------------

    def may_ask(self) -> bool:
        """Whether the account may be asked now - noted as asked when so."""
        now = self._clock()
        if now - self._asked.get(self.account, -1e9) < ASK_EVERY_S:
            return False
        self._asked[self.account] = now
        return True

    def answered(self, answer: Answer | None) -> None:
        self._answers[self.account] = (self._clock(), answer)
        self._note_counts(self.account, answer)
        if (answer is not None and answer.limit and answer.active is not None
                and answer.active < answer.limit):
            self._login.pop(self.account, None)     # it was let go there

    def _note_counts(self, account: str, answer: Answer | None) -> None:
        """A provider that has said more than 0 keeps count: its 0 is a
        word too. Many say 0 whatever plays."""
        if answer is not None and answer.active:
            self._counts.add(account)

    # -- the judgement --------------------------------------------------------------------

    def _recent(self, times: list[float], within: float = WINDOW_S) -> list[float]:
        now = self._clock()
        return [t for t in times if now - t <= within]

    def verdict(self, others: int, playing: bool, limit: int | None) -> Verdict | None:
        """*others*: the app's own connections to the account beside this
        stream; *playing*: whether this stream holds one now; *limit*: the
        account's as the app goes by it (the person's own over the
        provider's, NO_LIMIT for none)."""
        got = self._answers.get(self.account)
        said = got[1] if got is not None and self._clock() - got[0] <= ASK_EVERY_S else None
        if said is not None and said.ended:
            return None
        cuts, fails = len(self._recent(self._cuts)), len(self._recent(self._fails))
        stalled = bool(self._recent([self._stalled]))
        if not (cuts or fails or stalled):
            return None
        cap = limit or (said.limit if said is not None else None)
        if cap is not None and cap >= NO_LIMIT:
            cap = None
        active = said.active if said is not None else None
        full = cap is not None and active is not None and active >= cap
        if cap is not None and others >= cap and (cuts or fails) and (full or cuts >= DROPS):
            return Verdict(OWN, cap)
        if full and active is not None:
            here = Verdict(ELSEWHERE, cap)
            # What the provider may still count of this stream: the one
            # dropped, or left for it, a moment ago.
            echo = 1 if self._recent(self._cuts, IDLE_S) or not self.idle() else 0
            more = active > others + int(playing) + echo
            if more and (cuts or stalled or self._refused):
                return here
            if not cuts and not self.idle():
                return None         # refused, but the app's own may be why
            if self._refused and not cuts:
                return here
            if cuts and self.account in self._login:
                return here
            if cuts + fails >= 2:
                return here
        # The provider keeps count and has room: it hangs up by itself.
        room = (cap is not None and active is not None and active < cap
                and self.account in self._counts)
        return Verdict(ELSEWHERE) if cuts >= DROPS and not full and not room else None
