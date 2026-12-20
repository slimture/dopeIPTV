"""Desktop conflict recovery with real local Xtream list/guide caches."""
from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication, QCheckBox, QDialog, QVBoxLayout

from dopeiptv.core import (
    connections, rec_archive, rec_claims, rec_conflicts as conflicts, rec_target, series_plan, series_rules as sr,
)
from dopeiptv.core.recording import RecordingManager
from dopeiptv.providers import client, epg
from dopeiptv.services import search_sources
from dopeiptv.services.failover import Shown
from dopeiptv.ui import rec_alternatives as alts, rec_showings as manager
from tests.test_rec_conflicts import Guide, H, ONE, SHIFT, TWO, _job


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _cached(win, *, season=2, category="Series", duration=1800, offset=0, repeat=False):
    def date(at):
        return time.strftime("%Y%m%d%H%M%S +0000", time.gmtime(at + offset))
    pl = win.sources["b"]
    path = client.make_client(pl)._list_file(("get_live_streams", None))
    row = dict(ONE, epg_channel_id="other", name="Elsewhere", category_id=12)
    Path(path).parent.mkdir(exist_ok=True)
    Path(path).write_text(json.dumps([row]))
    start = win.start - win.shift * 60
    Path(epg.epg_cache_path("b")).write_text(
        f'<tv><programme channel="other" start="{date(start)}" stop="{date(start + duration)}">'
        f'<title>The Show</title><sub-title>One</sub-title><category>{category}</category>'
        f'<episode-num system="onscreen">S0{season}E05</episode-num>'
        + ("<previously-shown/>" if repeat else "") + "</programme></tv>")


@pytest.fixture
def win(app, tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("matching must never request the provider or an address")

    monkeypatch.setattr(epg, "_epg_cache_dir", lambda: tmp_path)
    monkeypatch.setattr(epg.XmltvGuide, "ensure_loaded", forbidden)
    monkeypatch.setattr(client.XtreamClient, "live_url", forbidden)
    monkeypatch.setattr(client.XtreamClient, "_api", forbidden)
    settings = QSettings(str(tmp_path / "r.ini"), QSettings.Format.IniFormat)
    rec = RecordingManager(settings)
    rec._timer.stop()
    rec.recorder = lambda: ("ffmpeg", "unopened")
    rec.total_cap_exceeded = lambda: False
    now = int(time.time())
    job = dict(_job(now), source="a", source_kind="xtream", priority=-1,
               url="https://example.invalid/first", folder="Saved")
    blocker = dict(job, id="first", priority=1, title="News", stream_key="33")
    rec.jobs.extend([blocker, job])
    playlists = {k: {"id": k, "kind": "xtream", "name": k.upper(), "server": f"https://{k}.invalid",
                         "username": "someone", "password": "secret"} for k in ("a", "b")}
    store = SimpleNamespace(playlists=lambda: list(playlists.values()), get=playlists.get)
    called = []
    channels = [dict(ONE, tv_archive=1, tv_archive_duration=3), TWO]
    w = SimpleNamespace(
        job=job, blocker=blocker, start=job["prog_start"], sources=playlists,
        client=SimpleNamespace(held_live=lambda: channels), xmltv=Guide(now), rec=rec, pool=None,
        playlist_store=store, series_rules=sr.SeriesRuleStore(settings, "a"), settings=settings,
        _profile_gen=1, _profile_kids=lambda: False, _profile_locked=lambda: False,
        _catalog_filter=lambda _: lambda ch: True, _load_off=set, _effective_ts_minutes=lambda _: 3600,
        _rec_source=lambda: {"source": "a", "source_kind": "xtream"},
        _epg_delay_minutes=lambda: SHIFT // 60, _conn_accounts=lambda: connections.accounts(store.playlists()),
        _conn_cap=lambda key: None, _series_channel_name=lambda ch: ch["name"],
        _flash_status=called.append, called=called, shown=Shown(titles={"7": "Seven abroad"}), shift=-20,
        _tuner_cache=lambda: SimpleNamespace(state=lambda key: None))
    w._xs_plans = lambda: [
        search_sources.Plan(search_sources.source_of(p), p, shown={"live": w.shown}, delay_minutes=w.shift)
        for p in store.playlists()]
    w._sa_result_key = lambda: (w.shown, w.shift, json.dumps(w.sources))
    _cached(w)
    monkeypatch.setattr(manager, "run_async", lambda pool, fn, done, failed, *args: done(fn(*args)))
    monkeypatch.setattr(manager, "QTimer", SimpleNamespace(singleShot=lambda ms, cb: cb()))
    return w


def _resolve(win, *options):
    for key in options:
        win.settings.setValue(key, "true")
    manager.request(win)


def test_separate_consents_and_no_automatic_action_without_them(win, monkeypatch):
    from PyQt6.QtCore import QTimer
    monkeypatch.setattr(manager, "QTimer", QTimer)
    dlg = QDialog()
    manager.controls(win, dlg, QVBoxLayout(dlg))
    checks = dlg.findChildren(QCheckBox)
    assert len(checks) == 3 and all(not c.isChecked() and c.accessibleDescription() for c in checks)
    monkeypatch.setattr(manager, "run_async", lambda *args: pytest.fail("off"))
    manager.request(win)
    checks[1].click()
    assert alts.choices(win) == (alts.SOURCE,)
    checks[1].click()
    assert not alts.choices(win)
    dlg.reject()
    dlg.deleteLater()


def test_same_number_other_source_uses_its_login_and_offset_and_keeps_margins(win):
    before = dict(win.job)
    _resolve(win, alts.SOURCE)
    job = win.job
    assert win.rec.jobs == [win.blocker, job] and job["source"] == "b" and job["url"] == ""
    assert job["channel"] == "Seven abroad" and job["url_later"] == {"source": "b", "stream_id": 7}
    for key in ("id", "priority", "stream_key", "folder", "start", "stop", "prog_start", "prog_stop"):
        assert job[key] == before[key]
    assert rec_target.matches(job, win.sources["b"]) and not rec_target.matches(job, win.sources["a"])
    assert "secret" not in win.settings.value("recording_jobs")
    saved = next(j for j in win.rec._stored_jobs() if j["id"] == job["id"])
    assert rec_target.matches(saved, win.sources["b"]) and len(win.called) == 1


@pytest.mark.parametrize("difference", ["season", "genre", "duration", "locked", "disabled",
                                        "no live", "alias", "kind", "busy", "unknown", "scope",
                                        "priority", "no conflict", "claimed", "private", "kids", "off",
                                        "paired", "credentials"])
def test_keep_original_when_no_safe_move(win, difference):
    if difference == "paired":
        win._hs_paired = lambda: object()
    if difference == "credentials":
        win.sources["b"]["password"] = ""
    if difference == "season":
        _cached(win, season=3)
    if difference == "genre":
        _cached(win, category="News")
    if difference == "duration":
        _cached(win, duration=1700)
    if difference == "locked":
        win.shown = Shown(excluded=frozenset({"12"}))
    if difference == "disabled":
        win.sources["b"]["disabled"] = True
    if difference == "no live":
        win.sources["b"]["options"] = {"load_off": ["live"]}
    if difference == "alias":
        win.sources["b"]["server"] = "http://a.invalid:8080"
    if difference == "kind":
        win.sources["b"]["kind"] = "m3u"
    if difference in ("busy", "unknown"):
        win.rec.jobs.append(dict(win.blocker, id="third", source="b" if difference == "busy" else "",
                                 stop=win.job["start"] + 1))
    if difference == "scope":
        win.job["rule"] = win.series_rules.add(sr.make_rule("The Show", channel=ONE))["id"]
    if difference == "priority":
        win.blocker["priority"] = -1
        win.job["priority"] = 1
    if difference == "no conflict":
        win.blocker["stop"] = win.job["start"]
    if difference == "claimed":
        win.job["_claim_state"] = "held"
    if difference == "private":
        win.job["_private"] = True
    if difference == "kids":
        win._profile_kids = lambda: True
    if difference == "off":
        win.settings.setValue("optional_tool_recording", "false")
    before = dict(win.job)
    _resolve(win, alts.SOURCE)
    assert win.job == before and not win.called


@pytest.mark.parametrize("change", ["consent", "priority", "cancel", "edited", "busy", "profile",
                                    "source", "hidden", "revision", "offset", "solved", "paired"])
def test_worker_results_cannot_override_newer_choices(win, monkeypatch, change):
    def intervene(pool, fn, done, failed):
        results = fn()
        if change == "paired":
            win._hs_paired = lambda: object()
        if change == "consent":
            win.settings.setValue(alts.SOURCE, "false")
        if change == "priority":
            win.job["priority"] = 1
        if change == "cancel":
            win.rec.jobs.remove(win.job)
        if change == "edited":
            win.job["start"] += 1
        if change == "busy":
            win.rec.jobs.append(dict(win.blocker, id="late", source="b"))
        if change == "profile":
            win._profile_gen += 1
        if change == "source":
            win.sources["b"]["username"] = "new"
        if change == "hidden":
            win.shown = Shown(hidden=frozenset({"7"}))
        if change == "revision":
            win.xmltv.revision = object()
        if change == "offset":
            win.shift = 90
        if change == "solved":
            win.rec.jobs.remove(win.blocker)
        done(results)

    monkeypatch.setattr(manager, "run_async", intervene)
    _resolve(win, alts.SOURCE)
    assert win.job["source"] == "a" and not win.called and not win._rec_scan_busy


def test_local_showing_first_and_no_automatic_chains(win):
    _resolve(win, *alts.OPTIONS)
    assert win.job["source"] == "a" and win.job["stream_key"] == "8"
    assert win.job["url_later"] == {"source": "a", "stream_id": 8}
    assert win.job["start"] == win.start + 2 * H - 120
    before = dict(win.job)
    win.blocker["stop"] = win.job["stop"]
    manager.request(win)
    assert win.job == before and len(win.called) == 1


def test_no_free_source_chooses_catchup_and_keeps_learned_depth(win):
    win.rec.jobs.append(dict(win.blocker, id="other", source="b"))
    _resolve(win, alts.SOURCE, alts.ARCHIVE)
    assert rec_archive.is_archive(win.job)
    assert win.job["url_later"]["archive"]["depth"] == 3600
    assert win.job["prog_start"] == win.start < win.job["start"]
    assert rec_target.matches(win.job, win.sources["a"])


@pytest.mark.parametrize("option", [alts.SOURCE, alts.ARCHIVE])
def test_series_skipped_for_capacity_is_booked_at_most_once(win, option):
    win.rec.jobs.remove(win.job)
    rule = win.series_rules.add(sr.make_rule("The Show", new_only=True))
    a = sr.Airing(rule["id"], ONE, "7", "The Show", win.start, win.start + 1800,
                  url="live", source="a", episode="2:5")

    def plan():
        return series_plan.schedule([a], win.rec, win.series_rules, win.settings,
                                    later=False, max_connections=None, alternative_limit=1,
                                    enforce_capacity=True, name_of=lambda c: c["name"],
                                    extra_of=lambda c: win._rec_source())
    missed = plan().left_out
    assert missed == [(a, sr.CONNECTIONS)] and len(win.rec.jobs) == 1
    win.settings.setValue(option, "true")
    manager.request(win, missed)
    manager.request(win, missed)
    assert not plan().added and not plan().left_out
    _, job = win.rec.jobs
    assert job["episode"] == "2:5" and job["rule"] == rule["id"]
    assert job["source"] == ("b" if option == alts.SOURCE else "a")
    assert rec_archive.is_archive(job) == (option == alts.ARCHIVE)
    assert not sr.retimed([a], [job], time.time())
    win.rec.cancel(job["id"])
    assert not plan().added and not plan().left_out


def test_priority_and_first_choice_break_ties():
    a, b = _job(), dict(_job(), id="b")
    assert not conflicts.displaced([a, b], a, {}, 1)
    assert conflicts.displaced([a, b], b, {}, 1)
    b["priority"] = -1
    assert conflicts.displaced([b, a], b, {}, 1)
    assert not conflicts.displaced([a, b], b, {}, 2)


def test_second_recorder_sees_new_account_and_channel_together(win, tmp_path):
    rec = win.rec
    rec.claims = rec_claims.Claims(str(tmp_path / rec_claims.FOLDER), rec_claims.WINDOW)
    rec._save()
    other = RecordingManager(win.settings, claims=rec_claims.Claims(
        str(tmp_path / rec_claims.FOLDER), rec_claims.SERVER))
    other._timer.stop()
    assert other.jobs[1]["source"] == "a"
    _resolve(win, alts.SOURCE)
    other.refresh_shared()
    assert len(other.jobs) == 2
    assert rec_target.matches(other.jobs[1], win.sources["b"])
    assert other.jobs[1]["url"] == ""


def test_archive_blocks_the_later_slot_and_not_the_original_source_time(win):
    _resolve(win, alts.ARCHIVE)
    job = win.job
    assert rec_archive.is_archive(job)
    first, later = [sr.Airing("r", TWO, "8", "Another programme", t, t + 60, source="a")
                    for t in (win.start, job["start"])]
    plans = sr.plan([first, later], [job], [], time.time(), connections=1, priorities={"r": -1})
    assert [p.airing for p in plans] == [first]


def test_scheduled_controls_fit_and_actions_need_a_booking(win, app, monkeypatch):
    from PyQt6.QtCore import QTimer
    from PyQt6.QtWidgets import QCheckBox, QDialog, QPushButton, QWidget

    from dopeiptv.ui import mw_recording

    monkeypatch.setattr(manager, "QTimer", QTimer)
    host = QWidget()
    host.__dict__.update(vars(win))
    host._job_item = lambda j: {"name": j["title"]}
    normal = mw_recording.tr
    keys = ("rec_edit_times", "rec_cancel_scheduled")
    monkeypatch.setattr(mw_recording, "tr", lambda k, **kw: (
        "Long translated action " * 2 if k in keys else normal(k, **kw)))

    def check(d):
        d.resize(480, 610)
        d.show()
        app.processEvents()
        edits = [b for b in d.findChildren(QPushButton) if b.text().startswith("Long translated")]
        assert len(edits) == 2
        assert all(b.isVisible() and b.width() >= b.sizeHint().width() for b in edits)
        assert not edits[0].geometry().intersects(edits[1].geometry())
        win.rec.jobs.clear()
        win.rec.jobs_changed.emit()
        app.processEvents()
        assert all(b.isHidden() or not b.isVisible() for b in edits)
        assert len([b for b in d.findChildren(QCheckBox) if b.isVisible() and not b.isChecked()]) == 3
        d.reject()
        return 0

    monkeypatch.setattr(QDialog, "exec", check)
    mw_recording._RecordingMixin._show_scheduled_manager(host)
