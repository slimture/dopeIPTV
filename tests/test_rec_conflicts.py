"""Alternative showings from the loaded guide only, with an explicit move."""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QSettings, QTimer
from PyQt6.QtWidgets import QApplication, QDialog, QListWidget, QPushButton

from dopeiptv.core import rec_conflicts as alternatives
from dopeiptv.core import series_rules as sr
from dopeiptv.core.recording import RecordingManager
from dopeiptv.i18n import tr
from dopeiptv.ui import rec_showings

H = 3600
NOW = 1_800_000_000
SHIFT = 600
ONE = {"stream_id": 7, "name": "Seven"}
TWO = {"stream_id": 8, "name": "Eight"}


def _entry(start, **fields):
    return {"start_timestamp": start - SHIFT, "stop_timestamp": start + 1800 - SHIFT,
            "title": "The Show", "season": 2, "episode": 5, "subtitle": "One", **fields}


class Guide:
    def __init__(self, now):
        self.items = {7: [_entry(now + H)], 8: [_entry(now + 3 * H, repeat=True)]}

    def is_loaded(self):
        return True

    def programmes_in(self, ch, start, stop, keep):
        return [post for post in self.items[ch["stream_id"]] if start <= post["start_timestamp"] < stop
                and (keep is None or keep(post["title"]))]


def _job(now=NOW):
    return {"id": "j", "status": "scheduled", "stream_key": "7", "title": "The Show",
            "source": "p", "channel": "Seven", "priority": 1, "prog_start": now + H,
            "prog_stop": now + H + 1800, "start": now + H - 120, "stop": now + H + 2100}


def _find(guide, keep=lambda ch: True, job=None, **kwargs):
    return alternatives.find(job or _job(), [ONE, TWO], guide.programmes_in, keep, NOW, SHIFT, **kwargs)


def test_matching_showings_keep_both_margins_and_shift_the_guide_once():
    guide = Guide(NOW)
    guide.items[7].append(_entry(NOW + 7 * H))
    other, later = _find(guide)
    assert other.channel == TWO and other.repeat and later.channel == ONE
    assert (other.start, other.stop) == (NOW + 3 * H - 120, NOW + 3 * H + 2100)
    assert (later.prog_start, later.prog_stop) == (NOW + 7 * H, NOW + 7 * H + 1800)
    assert _find(guide, lambda ch: ch == ONE) == [later]
    assert not _find(guide, lambda ch: ch == TWO)  # original channel locked
    assert not _find(guide, job=dict(_job(), episode="2:6"))


@pytest.mark.parametrize("difference", [
    {"season": 1}, {"episode": 4}, {"episode": True}, {"title": "Another Show"},
    {"subtitle": "Two"}, {"part": 1, "parts": 2}, {"programme_id": "different"},
    {"start_timestamp": float("inf")}, {"stop_timestamp": float("nan")},
])
def test_no_lookalikes(difference):
    guide = Guide(NOW)
    guide.items[8][0].update(difference)
    assert not _find(guide)


def test_neither_a_title_nor_a_league_with_episode_numbers_is_enough():
    for extra in ({"season": None}, {"categories": ["Sports"]}, {"part": 1}):
        guide = Guide(NOW)
        for entries in guide.items.values():
            entries[0].update(extra)
        assert not _find(guide)


def test_rules_restrict_the_choice_to_their_channel_and_new_episodes():
    guide = Guide(NOW)
    rule = sr.make_rule("The Show", channel=ONE)
    job = dict(_job(), rule=rule["id"])
    assert not _find(guide, job=job, rule=rule)
    guide.items[7].append(_entry(NOW + 4 * H, repeat=True))
    assert len(_find(guide, job=job, rule=rule)) == 1
    assert not _find(guide, job=job, rule=dict(rule, new_only=True))
    assert not _find(guide, job=job, rule=rule, taken=[{"key": "7", "start": NOW + 4 * H}])


def test_a_shared_account_busy_only_for_the_padding_and_unknown_capacity():
    job = _job()
    start, stop = job["start"], job["stop"]
    other = dict(job, id="b", source="q", start=start - 3600, stop=start + 30)
    assert alternatives.room([job, other], job, {}, 1, start, stop)
    aliases = {"p": "p", "q": "p"}
    assert not alternatives.room([job, other], job, aliases, 0, start, stop)
    assert alternatives.room([job, other], job, aliases, 2, start, stop)
    other["stop"] = start
    assert alternatives.room([job, other], job, aliases, 1, start, stop)


@pytest.fixture
def app():
    app = QApplication.instance() or QApplication([])
    # After many other tests in one process the dialogs here ended as they
    # opened, until the application itself had run once.
    QTimer.singleShot(0, app.quit)
    app.exec()
    return app


@pytest.mark.parametrize("action", ["move", "close", "changed", "busy", "profile", "locked", "kids", "duplicate", "off"])
def test_a_move_requires_a_click_and_rechecks_guide_capacity_and_profile(action, app, tmp_path, monkeypatch):
    now = int(time.time())
    settings = QSettings(str(tmp_path / "r.ini"), QSettings.Format.IniFormat)
    rec = RecordingManager(settings)
    rec._timer.stop()
    job = dict(_job(now), url="https://invalid.example/7", folder="Saved")
    rec.jobs.append(job)
    called = []
    guide = Guide(now)
    win = SimpleNamespace(client=SimpleNamespace(held_live=lambda: [ONE, TWO]), xmltv=guide,
                          rec=rec, settings=settings, series_rules=None, pool=None, _profile_gen=0,
                          _profile_kids=lambda: False, _profile_locked=lambda: False,
                          _catalog_filter=lambda _: lambda ch: True, _load_off=set,
                          _rec_source=lambda: {"source": "p"}, _epg_delay_minutes=lambda: 10,
                          _conn_accounts=lambda: {}, _conn_cap=lambda key: 1,
                          _series_channel_name=lambda ch: ch["name"], _flash_status=called.append,
                          _tuner_cache=lambda: SimpleNamespace(state=lambda key: None))
    monkeypatch.setattr(rec_showings, "run_async",
                        lambda pool, fn, done, failed, *args: done(fn(*args)))
    before = dict(job)
    errors = []

    def choose():
        dlg = app.activeModalWidget()
        try:
            assert dlg.findChild(QListWidget).count() == 1 and job == before
            if action == "changed":
                guide.items[8][0]["episode"] = 6
            if action == "busy":
                rec.jobs.append(dict(job, id="k", stop=now + 5 * H))
            if action == "duplicate":
                win._conn_cap = lambda key: 2
                win._rec_more = lambda key: True
                rec.jobs.append(dict(job, id="k", stream_key="8", start=now + 3 * H, stop=now + 4 * H,
                                     prog_start=now + 3 * H, prog_stop=now + 3 * H + 1800))
            if action == "off":
                settings.setValue("optional_tool_recording", "false")
            if action == "profile":
                win._profile_gen += 1
            if action == "locked":
                win._catalog_filter = lambda _: lambda ch: ch == ONE
            if action == "kids":
                win._profile_kids = lambda: True
            if action != "close":
                next(b for b in dlg.findChildren(QPushButton) if b.text() == tr("rec_showings_move")).click()
        except BaseException as e:
            errors.append(e)
        finally:
            dlg.reject()

    QTimer.singleShot(30, choose)
    rec_showings.show(win, QDialog(), job)
    assert not errors, errors
    if action != "move":
        assert job == before and not called
        return
    assert len(called) == 1 and rec.jobs == [job] and job["id"] == "j"
    assert job["channel"] == "Eight" and job["stream_key"] == "8"
    assert job["priority"] == 1 and job["folder"] == "Saved"
    assert job["url"] == "" and job[rec.LATER] == {"source": "p", "stream_id": 8}
    assert (job["start"], job["stop"]) == (now + 3 * H - 120, now + 3 * H + 2100)
    stored, = rec._stored_jobs()
    assert stored["stream_key"] == "8" and stored[rec.LATER] == job[rec.LATER]


def test_try_another_requires_new_episodes_and_can_be_switched_off_in_edit(app, tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QCheckBox
    from dopeiptv.ui.mw_series import _SeriesMixin

    class Window(QDialog, _SeriesMixin):
        client = None
        rec = SimpleNamespace(jobs=[])

        def _show_toast(self, *args):
            pass

    w = Window()
    settings = QSettings(str(tmp_path / "rule.ini"), QSettings.Format.IniFormat)
    w.settings = settings
    w.series_rules = sr.SeriesRuleStore(settings, "p")

    def create(dialog):
        choices = {b.text(): b for b in dialog.findChildren(QCheckBox)}
        retry = choices[tr("series_try_another")]
        assert not retry.isChecked() and retry.isHidden() and retry.accessibleDescription()
        choices[tr("series_new_only")].setChecked(True)
        assert not retry.isHidden()
        retry.setChecked(True)
        return 1

    monkeypatch.setattr(QDialog, "exec", create)
    rule = w._record_series(None, "The Show")
    assert sr.try_another(rule)
    assert tr("series_try_another") in w._series_rule_label(rule)

    def edit(dialog):
        choice, = dialog.findChildren(QCheckBox)
        assert choice.isChecked()
        choice.setChecked(False)
        return 1

    settings.setValue("optional_tool_recording", "false")
    def hidden(dialog):
        choices = {b.text(): b for b in dialog.findChildren(QCheckBox)}
        assert tr("series_try_another") not in choices
        if tr("series_new_only") in choices:
            choices[tr("series_new_only")].setChecked(True)
            assert all(b.text() != tr("series_try_another") for b in dialog.findChildren(QCheckBox))
        return 1

    monkeypatch.setattr(QDialog, "exec", hidden)
    # Disabled tools can neither add a new opt-in nor erase an earlier one.
    second = w._record_series(None, "Another Show")
    assert sr.new_only(second) and not sr.try_another(second)
    assert w._edit_series_rule(second["id"])
    again = w._record_series(None, "  THE   show ")
    assert again["id"] == rule["id"] and sr.try_another(again)
    assert sr.try_another(sr.SeriesRuleStore(settings, "p").get(rule["id"]))
    monkeypatch.setattr(QDialog, "exec", edit)
    assert w._edit_series_rule(rule["id"])
    saved = sr.SeriesRuleStore(settings, "p").get(rule["id"])
    assert sr.new_only(saved) and not sr.try_another(saved)
    monkeypatch.setattr(QDialog, "exec", hidden)
    assert w._edit_series_rule(rule["id"])
    sent = []
    w._hs_paired = lambda: SimpleNamespace(name="Home")
    w._hs_takes = lambda pid: True
    w._rec_source = lambda: {"source": "p"}
    w._hs_rule = lambda *args, **kwargs: sent.append(kwargs["try_another"])
    assert w._record_series(None, "The Show")["server"]
    assert sent == [None]  # Omit an unavailable choice on the paired server.
    w.deleteLater()


def test_manager_marks_only_the_current_source_including_shared_accounts():
    sources = ["p", "q", "r", "p", "p", ""]
    jobs = [dict(_job(), id=str(i), source=src, start=NOW + i * 10, stop=NOW + i * 10 + 30)
            for i, src in enumerate(sources * 4)]
    aliases = {"p": "p", "q": "p"}
    jobs.append(dict(_job(), id="live", status="recording", start=NOW + 100, stop=None))
    for limit in range(5):
        expected = {j["id"] for j in jobs if j["source"] == "p" and j["stop"]
                    and not alternatives.room(jobs, j, aliases, limit, j["start"], j["stop"])}
        assert alternatives.clashes(jobs, "p", aliases, limit) == expected
