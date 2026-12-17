"""When the app asks for a review (core/review_ask.py): at most twice, ever;
the first time once the copy was first started two days before and the
window has been up five minutes, the second a month after the first; never
once a review was sent. The clock is handed in."""

from __future__ import annotations

from dopeiptv.core import backup, donate_rhythm, profiles, review_ask, sync
from dopeiptv.core.review_ask import ASK, NEVER, WAIT, State, due

DAY = review_ask.DAY
UP = review_ask.ASK_AFTER_S
T0 = 1_800_000_000.0


class Store:
    def __init__(self, **values) -> None:
        self.values = dict(values)

    def value(self, key, default=None):
        return self.values.get(key, default)

    def setValue(self, key, value) -> None:  # noqa: N802 - Qt's name
        self.values[key] = value


def test_a_new_install_waits_two_days():
    s = State(first=T0)
    assert due(s, T0 + DAY, UP) == WAIT
    assert due(s, T0 + 2 * DAY - 1, UP) == WAIT
    assert due(s, T0 + 2 * DAY, UP) == ASK


def test_never_in_a_sessions_first_minutes():
    s = State(first=T0)
    assert due(s, T0 + 10 * DAY, UP - 1) == WAIT
    assert due(s, T0 + 10 * DAY, 0) == WAIT
    assert due(s, T0 + 10 * DAY, UP) == ASK


def test_no_first_start_noted_asks_nothing():
    assert due(State(), T0, 10 * UP) == WAIT
    assert due(State(first=0), T0, 10 * UP) == WAIT


def test_the_second_ask_a_month_after_the_first():
    s = State(asks=1, asked_at=T0, first=T0 - 100 * DAY)
    assert due(s, T0 + 29 * DAY, UP) == WAIT
    assert due(s, T0 + 30 * DAY, UP) == ASK


def test_twice_at_most_and_never_after_a_review():
    assert due(State(asks=2, asked_at=T0, first=1), T0 + 400 * DAY, UP) == NEVER
    assert due(State(asks=7, first=1), T0, UP) == NEVER
    assert due(State(sent=True, first=1), T0 + 400 * DAY, UP) == NEVER
    assert due(State(asks=1, asked_at=T0, sent=True, first=1), T0 + 400 * DAY, UP) == NEVER


def test_asked_counts_and_remembers_when():
    st = Store(**{donate_rhythm.K_FIRST: str(T0)})
    assert review_ask.asked(st, T0 + 3 * DAY) == 1
    s = State.read(st)
    assert s.asks == 1 and s.asked_at == int(T0 + 3 * DAY) and s.first == T0
    assert due(s, T0 + 4 * DAY, UP) == WAIT
    assert review_ask.asked(st, T0 + 40 * DAY) == 2
    assert due(State.read(st), T0 + 400 * DAY, UP) == NEVER
    assert review_ask.asked(st, T0 + 500 * DAY) == 2


def test_sent_is_never_again():
    st = Store(**{donate_rhythm.K_FIRST: str(T0)})
    review_ask.mark_sent(st)
    assert st.values[review_ask.K_SENT] == "true"
    assert due(State.read(st), T0 + 100 * DAY, UP) == NEVER


def test_what_is_stored_is_read_as_from_outside():
    for bad in ("x", "1e999", "-5", "Infinity", "NaN", None, [], "²"):
        s = State.read(Store(**{review_ask.K_ASKS: bad, review_ask.K_ASKED_AT: bad,
                                donate_rhythm.K_FIRST: bad, review_ask.K_SENT: bad}))
        assert s.asks >= 0 and s.asked_at >= 0 and s.first >= 0 and s.sent is False
    s = State.read(Store(**{review_ask.K_ASKS: "1", review_ask.K_ASKED_AT: "123.5",
                            review_ask.K_SENT: "True"}))
    assert s.asks == 1 and s.asked_at == 123.5 and s.sent is True


def test_the_tips_bright_day_is_seen():
    st = Store()
    now = T0
    st.values[donate_rhythm.K_FIRST] = str(now - 60 * DAY)
    r = donate_rhythm.Rhythm.read(st)
    bright = donate_rhythm.asking(st) and r.phase(now) == donate_rhythm.BRIGHT
    assert review_ask.tip_bright(st, now) is bright


def test_the_keys_are_the_households_never_synced_nor_restored():
    for key in review_ask.KEYS:
        assert key.startswith("review_")
        assert not profiles.is_own(key)
        assert any(key.startswith(p) for p in sync.SETTINGS_DENY_PREFIX)
        assert any(key.startswith(p) for p in backup._LEFT_OUT_PREFIXES)
