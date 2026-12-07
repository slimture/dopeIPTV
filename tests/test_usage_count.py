"""Copies of dopeIPTV in use, counted without an id (core/usage_count.py):
the words an update check says, the line the copy keeps, where they go and
where they never go."""
from __future__ import annotations

import json
import tempfile
from datetime import datetime, timezone

import pytest

from dopeiptv.core import usage_count
from dopeiptv.core.usage_count import Count, check_due, due, parse, since_of, valid_header


def ts(text: str) -> float:
    """Seconds for an ISO time in UTC."""
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp()


# -- the words -----------------------------------------------------------------------------------

def test_a_copy_with_no_line_of_its_own_is_new_in_every_period():
    c = due("", ts("2026-11-30T20:00"), first_run=ts("2026-06-14T09:00"))
    assert c.words == ("first", "year", "month", "week", "day")
    assert c.header == "first,year,month,week,day;since=2026-06"
    assert c.after == "2026-06 2026-11-30"
    assert c.answered is False


def test_the_same_day_again_says_nothing():
    c = due("2026-06 2026-11-30", ts("2026-11-30T23:59"))
    assert c.words == () and c.header == ""
    assert c.after == "2026-06 2026-11-30"


@pytest.mark.parametrize("last,now,words", [
    ("2026-11-24", "2026-11-25T00:00", ("day",)),                         # Tue -> Wed
    ("2026-11-29", "2026-11-30T08:00", ("week", "day")),                  # Sun -> Mon
    ("2026-10-31", "2026-11-01T08:00", ("month", "day")),                 # Sat -> Sun, one week
    ("2026-11-28", "2026-12-01T08:00", ("month", "week", "day")),
    ("2026-12-31", "2027-01-01T00:00", ("year", "month", "day")),         # Thu -> Fri, ISO week 53
    ("2025-11-30", "2026-11-30T12:00", ("year", "month", "week", "day")),  # a year on: another month
])
def test_each_period_once_on_its_first_check(last, now, words):
    c = due(f"2026-06 {last}", ts(now))
    assert c.words == words
    assert c.header == ",".join(words) + ";since=2026-06"
    assert c.after == f"2026-06 {now[:10]}"


def test_utc_decides_the_day():
    # 23:30 UTC on the 30th is the next day in Stockholm: still the 30th.
    assert due("2026-06 2026-11-30", ts("2026-11-30T23:30")).words == ()
    assert due("2026-06 2026-11-30", ts("2026-12-01T00:00")).words == ("month", "day")


def test_a_clock_that_was_ahead_counts_nothing_twice():
    little = due("2026-06 2026-12-01", ts("2026-11-30T10:00"))
    assert little.words == () and little.after == "2026-06 2026-12-01", "waits a day"
    far = due("2026-06 2027-03-01", ts("2026-11-30T10:00"))
    assert far.words == () and far.after == "2026-06 2026-11-30", "starts again from today"


def test_the_month_it_was_first_started_never_after_today():
    today = datetime(2026, 11, 30).date()
    assert since_of(ts("2026-02-03T00:00"), today) == "2026-02"
    assert since_of(0, today) == "2026-11"
    assert since_of("not a time", today) == "2026-11"
    assert since_of(ts("2099-01-01T00:00"), today) == "2026-11", "a clock far ahead"
    assert since_of(-5, today) == "2026-11"


@pytest.mark.parametrize("junk", ["", None, "2026-06", "2026-06 2026-13-01", "2026-13 2026-11-30",
                                  "2026-06 2026-11-30 extra", "1999-01 2026-11-30", "x" * 500, 42])
def test_anything_but_its_own_line_is_a_new_copy(junk):
    assert parse(junk) is None
    assert due(junk, ts("2026-11-30T10:00")).words[0] == "first"


def test_every_header_it_makes_is_one_the_site_reads():
    for marker in ("", "2026-06 2026-11-29", "2026-06 2025-01-01", "2026-06 2026-11-24"):
        c = due(marker, ts("2026-11-30T10:00"))
        assert valid_header(c.header), c.header
    assert not valid_header("first;since=2026-06"), "a check that counts says the day"
    assert not valid_header("day;since=2026-06;id=abc")
    assert not valid_header("day,day;since=2026-06")


def test_the_check_comes_once_a_day_and_on_each_new_day():
    day = 86400.0
    assert check_due(ts("2026-11-29T20:00"), ts("2026-11-30T10:00"), day), "a new day in UTC"
    assert not check_due(ts("2026-11-30T01:00"), ts("2026-11-30T23:00"), day)
    assert check_due(ts("2026-11-30T01:00"), ts("2026-12-01T01:00"), day)
    assert check_due(0, ts("2026-11-30T10:00"), day)
    assert check_due(ts("2026-11-30T01:00"), ts("2026-11-30T08:00"), 6 * 3600), "test builds"


# -- where the words go --------------------------------------------------------------------------

class _Resp:
    def __init__(self, data) -> None:
        self.data = data

    def raise_for_status(self) -> None:
        pass

    def json(self):
        return self.data


def _site(version: str) -> dict:
    return {"version": version, "notes": "", "html_url": "",
            "assets": [{"name": f"dopeIPTV-{version}-x86_64.AppImage", "size": 1, "sha256": "ab" * 32}]}


@pytest.fixture
def asked(monkeypatch):
    from dopeiptv.core import build_check, updates
    monkeypatch.setattr(build_check, "refuse", lambda what: None)
    state: dict = {"seen": [], "site": True, "nightly": None}

    class Fake:
        @staticmethod
        def get(url, params=None, headers=None, timeout=None, allow_redirects=True):
            state["seen"].append((url, dict(headers or {})))
            if url == "https://dopeiptv.org/releases.json":
                if not state["site"]:
                    raise OSError("no answer")
                return _Resp(_site("1.7.1"))
            if url == "https://dopeiptv.org/nightly.json":
                raise OSError("404")
            if url.endswith("/releases/latest"):
                return _Resp({"tag_name": "v1.7.1", "assets": []})
            return _Resp([])

    monkeypatch.setattr(updates, "requests", Fake)
    return state


def test_the_words_go_to_dopeiptv_org_s_releases_json_alone(asked):
    from dopeiptv.core.updates import fetch_update
    c = due("", ts("2026-11-30T10:00"))
    fetch_update(channel="nightly", count=c)
    sent = {url: h.get(usage_count.HEADER) for url, h in asked["seen"]}
    assert sent["https://dopeiptv.org/releases.json"] == c.header
    assert all(v is None for url, v in sent.items() if url != "https://dopeiptv.org/releases.json")
    assert c.answered


def test_nothing_to_say_sends_no_header(asked):
    from dopeiptv.core.updates import fetch_update
    c = due("2026-06 2026-11-30", ts("2026-11-30T12:00"))
    fetch_update(count=c)
    assert all(usage_count.HEADER not in h for _url, h in asked["seen"])
    assert c.answered, "the site answered: the line moves on (it is the same)"


def test_a_site_that_did_not_answer_counts_next_time_and_github_never_hears(asked):
    from dopeiptv.core.updates import fetch_update
    asked["site"] = False
    c = due("", ts("2026-11-30T10:00"))
    assert fetch_update(count=c)["tag"] == "v1.7.1"
    assert not c.answered
    assert all(usage_count.HEADER not in h for url, h in asked["seen"] if "github" in url)


def test_the_header_is_the_app_s_own_words_to_the_site_s_guard():
    from dopeiptv.core import site_out
    assert usage_count.HEADER.lower() in site_out.OWN_HEADERS


def test_the_line_stays_on_this_computer():
    from dopeiptv.core import backup, sync
    assert usage_count.KEY.startswith(sync.SETTINGS_DENY_PREFIX)
    assert usage_count.KEY not in sync.SETTINGS_ALLOW
    assert usage_count.KEY.startswith(backup._LEFT_OUT_PREFIXES)


def test_count_is_words_alone():
    c = Count(("day",), "2026-06", "2026-06 2026-11-30")
    assert c.header == "day;since=2026-06"
    assert set(vars(c)) == {"words", "since", "after", "answered"}, "nothing that tells copies apart"


# -- the window ----------------------------------------------------------------------------------

def test_reset_all_keeps_the_copy_s_line_and_nothing_else(tmp_path, monkeypatch):
    pytest.importorskip("PyQt6")
    from PyQt6.QtCore import QSettings
    from PyQt6.QtWidgets import QApplication
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tempfile.mkdtemp())
    QApplication.instance() or QApplication([])
    from dopeiptv.core import backup
    from dopeiptv.ui import mw_settings

    def ini(name: str) -> QSettings:
        s = QSettings(str(tmp_path / f"{name}.ini"), QSettings.Format.IniFormat)
        s.setValue(f"{name}_key", "something")
        s.sync()
        return s

    monkeypatch.setattr(backup, "pending_path", lambda folder=None: str(tmp_path / "none"))
    monkeypatch.setattr(mw_settings, "confirm", lambda *a, **k: True)
    # Never the real system's start with the computer (ui/nerd_autostart.py).
    from dopeiptv.ui import nerd_autostart
    monkeypatch.setattr(nerd_autostart, "turn_off_for_reset", lambda *a, **k: "")
    monkeypatch.setattr(mw_settings.message_box, "information", lambda *a, **k: None)

    class Window:
        rec = None

        def close(self) -> None:
            pass

    class Dialog:
        def reject(self) -> None:
            pass

    for kept, stays in (("2026-06 2026-11-30", True), ("not ours", False)):
        w = Window()
        w.settings, w._resume_settings = ini("main"), ini("resume")
        w._follow_settings, w._cache_settings = ini("follow"), ini("cache")
        w.settings.setValue(usage_count.KEY, kept)
        mw_settings._SettingsMixin._reset_all_settings(w, Dialog())
        left = QSettings(w.settings.fileName(), QSettings.Format.IniFormat)
        assert left.allKeys() == ([usage_count.KEY] if stays else []), kept
        if stays:
            assert left.value(usage_count.KEY) == kept
        for st in (w._resume_settings, w._follow_settings, w._cache_settings):
            assert QSettings(st.fileName(), QSettings.Format.IniFormat).allKeys() == []


def test_the_window_keeps_the_line_only_once_the_site_answered(monkeypatch):
    from types import SimpleNamespace

    from dopeiptv.ui import mw_updates

    class S(dict):
        def value(self, key, default=None):
            return self.get(key, default)

        def setValue(self, key, value):  # noqa: N802 - Qt's name
            self[key] = value

    for answers in (True, False):
        jobs: list = []
        hub = SimpleNamespace(start=lambda *a, **k: "job", finish=lambda job: None)
        monkeypatch.setattr(mw_updates, "hub_of", lambda w, hub=hub: hub)
        monkeypatch.setattr(mw_updates, "build_known", lambda again: True)
        monkeypatch.setattr(mw_updates.build_check, "allowed", lambda: True)
        monkeypatch.setattr(mw_updates.offline, "on", lambda: False)

        def run(pool, work, done, failed, jobs=jobs):
            jobs.append((work, done, failed))
        monkeypatch.setattr(mw_updates, "run_async", run)

        def fetch(repo, channel, count, answers=answers):
            count.answered = answers
            return {"tag": "v1.7.1"}
        monkeypatch.setattr(mw_updates, "fetch_update", fetch)
        w = SimpleNamespace(settings=S(check_updates="true"), pool=None,
                            _update_channel=lambda: "stable",
                            _remember_update=lambda rel: None,
                            _apply_update_state=lambda tag: None,
                            _maybe_check_updates=lambda: None)
        w._update_check_due = (lambda channel, w=w:
                               mw_updates._UpdatesMixin._update_check_due(w, channel))
        mw_updates._UpdatesMixin._maybe_check_updates(w)
        (work, done, _failed), = jobs
        done(work())
        assert (usage_count.KEY in w.settings) is answers
        if answers:
            assert parse(w.settings[usage_count.KEY]) is not None
            assert json.dumps(w.settings[usage_count.KEY])
