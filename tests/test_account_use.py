"""When the account seems to be playing somewhere else (core/account_use.py):
each row of what is enough to say it, and of what is not."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from dopeiptv.core.account_use import ELSEWHERE, OWN, AccountUse, Answer, Verdict
from dopeiptv.core.connections import NO_LIMIT


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def au():
    a = AccountUse(Clock())
    a.begin("p1")
    return a


def later(a, seconds):
    a._clock.t += seconds


ONE = Verdict(ELSEWHERE, 1)


def test_a_single_drop_that_recovers_says_nothing(au):
    au.holding()
    au.cut()
    assert au.verdict(0, True, 1) is None               # no answer yet
    au.answered(Answer(1, 1))                           # the app's own
    assert au.verdict(0, True, 1) is None


def test_the_first_drop_with_more_in_use_than_the_app_accounts_for(au):
    au.holding()
    au.cut()
    au.answered(Answer(2, 2))                           # the dropped one, still counted
    assert au.verdict(0, True, 2) is None
    au.answered(Answer(3, 3))
    assert au.verdict(0, True, 3) == Verdict(ELSEWHERE, 3)
    assert au.verdict(1, True, 3) is None               # a recording of the app's own
    au.answered(Answer(3, 4))                           # there is room: nobody is in the way
    assert au.verdict(0, True, 4) is None


def test_a_refusal_with_more_in_use_though_the_app_just_let_one_go(au):
    au.holding()
    later(au, 5)
    au.begin("p1")
    au.failed(refused=True)
    au.answered(Answer(2, 2))
    assert au.verdict(0, False, 2) == Verdict(ELSEWHERE, 2)


def test_a_first_start_refused_with_the_app_idle(au):
    au.failed(refused=True)
    au.answered(Answer(1, 1))
    assert au.verdict(0, False, 1) == ONE


def test_a_start_refused_right_after_another_channel_is_not_enough(au):
    au.holding()                                        # zapped from one
    later(au, 10)
    au.begin("p1")
    au.failed(refused=True)
    au.answered(Answer(1, 1))                           # that one, still counted
    au.failed(refused=True, final=True)
    assert au.verdict(0, False, 1) is None
    later(au, 25)
    assert au.verdict(0, False, 1) == ONE               # it no longer is


def test_a_first_start_that_fails_for_another_reason_is_not_enough(au):
    au.failed()
    au.answered(Answer(1, 1))
    assert au.verdict(0, False, 1) is None


def test_the_first_drop_when_the_account_was_full_at_login(au):
    au.login("p1", Answer(1, 1), own=0)
    au.begin("p1")
    au.holding()
    au.cut()
    assert au.verdict(0, True, 1) is None
    au.answered(Answer(1, 1))
    assert au.verdict(0, True, 1) == ONE


@pytest.mark.parametrize("spoil", ["own", "free", "steady", "held"])
def test_what_the_login_said_and_does_not_say_any_more(au, spoil):
    if spoil == "held":
        au.holding()
    au.login("p1", Answer(1, 1), own=1 if spoil == "own" else 0)
    au.begin("p1")
    au.holding()
    if spoil == "free":
        au.answered(Answer(0, 1))
    if spoil == "steady":
        au.steady(600)
    au.cut()
    au.answered(Answer(1, 1))
    assert au.verdict(0, True, 1) is None


@pytest.mark.parametrize("second", ["cut", "failed"])
def test_the_second_drop_or_failed_start_within_a_minute(au, second):
    au.holding()
    au.cut()
    au.answered(Answer(1, 1))
    later(au, 30)
    getattr(au, second)()
    assert au.verdict(0, True, 1) == ONE


def test_a_second_drop_after_the_minute_starts_over(au):
    au.holding()
    au.cut()
    later(au, 61)
    au.cut()
    au.answered(Answer(1, 1))
    assert au.verdict(0, True, 1) is None


def test_a_try_right_after_the_drop_is_the_dropped_one_still_counted(au):
    au.holding()
    au.cut()
    au.answered(Answer(1, 1))
    later(au, 1)
    au.failed(refused=True)
    assert au.verdict(0, False, 1) is None
    au.failed(refused=True, final=True)                 # the app gives it up
    assert au.verdict(0, False, 1) == ONE


@pytest.mark.parametrize("answer", [None, Answer(0, 1), Answer(None, 1)])
def test_three_drops_without_the_accounts_word_give_no_figures(au, answer):
    au.holding()
    au.answered(answer)
    for n in range(3):
        assert au.verdict(0, True, 1) is None, n
        au.cut()
        later(au, 10)
    assert au.verdict(0, True, 1) == Verdict(ELSEWHERE)


def test_three_drops_with_room_on_the_account_are_the_providers_own(au):
    """It hangs up by itself, and says there is room - believed only of a
    provider that has been seen to count: many say 0 whatever plays."""
    au.answered(Answer(1, 2))
    for _ in range(3):
        au.cut()
    assert au.verdict(0, True, 2) is None
    au.answered(Answer(0, 2))
    assert au.verdict(0, True, 2) is None
    au.answered(Answer(2, 2))                           # taken after all
    au.cut()
    assert au.verdict(0, False, 2) == Verdict(ELSEWHERE, 2)
    au.begin("p2")                                      # one that never counted
    for _ in range(3):
        au.cut()
    au.answered(Answer(0, 1))
    assert au.verdict(0, True, 1) == Verdict(ELSEWHERE)


@pytest.mark.parametrize("info", [
    {"status": "Expired", "active_cons": "1", "max_connections": "1"},
    {"status": "Active", "exp_date": "100", "active_cons": "1", "max_connections": "1"}])
def test_an_account_that_ended_has_its_own_sentence(au, info):
    au.answered(Answer.of(info, now=5000))
    for _ in range(3):
        au.cut()
    assert au.verdict(0, True, 1) is None


def test_a_stall_alone_never_does(au):
    au.holding()
    for _ in range(5):
        au.stall()
    assert au.verdict(0, True, 2) is None
    au.answered(Answer(2, 2))
    assert au.verdict(1, True, 2) is None               # all the app's own
    assert au.verdict(0, True, 2) is None               # its last, still counted
    au.answered(Answer(3, 3))
    assert au.verdict(0, True, 3) == Verdict(ELSEWHERE, 3)


def test_the_apps_own_are_named_first(au):
    au.failed(refused=True)
    au.answered(Answer(2, 1))
    assert au.verdict(1, False, 1) == Verdict(OWN, 1)
    au.begin("p1")
    for _ in range(3):
        au.cut()
    au.answered(None)
    assert au.verdict(2, True, 2) == Verdict(OWN, 2)


def test_no_limit_never_gives_a_figure(au):
    for _ in range(2):
        au.cut()
    au.answered(Answer(9, 1))
    assert au.verdict(3, True, NO_LIMIT) is None
    au.cut()
    assert au.verdict(3, True, NO_LIMIT) == Verdict(ELSEWHERE)


def test_the_account_is_asked_at_most_once_a_minute(au):
    assert au.may_ask() and not au.may_ask()
    au.begin("p1")
    later(au, 59)
    assert not au.may_ask()
    later(au, 1)
    assert au.may_ask()
    au.begin("p2")
    assert au.may_ask()                                 # another account


def test_twenty_seconds_of_steady_picture_end_it(au):
    for _ in range(3):
        au.cut()
    assert not au.steady(19) and au.verdict(0, True, 1)
    assert au.steady(20) and au.verdict(0, True, 1) is None


@pytest.mark.parametrize("info", [None, {}, "x", [], {"active_cons": "lots", "exp_date": "never",
                                                      "max_connections": None}])
def test_an_odd_answer_is_no_word(info):
    a = Answer.of(info)
    assert a is None or a == Answer()


@pytest.mark.parametrize("read, cuts, stalled", [((1, 3, 0, 0), 3, False), ((1, 0, 0, 3), 0, True)])
def test_a_buffer_whose_network_went_quiet_saw_no_drop(au, read, cuts, stalled):
    from dopeiptv.ui.mw_account_use import _AccountUseMixin

    class Win(_AccountUseMixin):
        player = SimpleNamespace(_dvr=SimpleNamespace(interruptions=read, refused=None))

        def _acct(self):
            return au

    w = Win()
    assert w._acct_read_buffer() and not w._acct_read_buffer()
    assert len(au._cuts) == cuts and (au._stalled > 0) is stalled
    assert (au.verdict(0, True, 1) is not None) is bool(cuts)
