"""Saved rules stay with the current source, exact list and profile."""
from __future__ import annotations

import json
from dataclasses import asdict, replace
from types import SimpleNamespace as NS

import pytest

from dopeiptv.core import smart_folders as sf

SCOPE = sf.scope("one", "vod", "01")
SHORT = sf.Rule(SCOPE, "Short comedies", genre="comedy", language="sv", first=2000,
                last=2024, rating=7.4, minutes=95, status="unseen")


def test_combined_conditions_preserve_rows_and_require_matching_details():
    film = {"genres": ["Drama", {"name": "Comedy"}], "name": "A (2021)",
                "original_language": "sv", "duration_secs": 5700, "rating_5based": 4}
    other = dict(film, name="B (2024)")
    items = [other, {}, dict(film, name="C (2025)"), dict(film, duration_secs=5900),
             dict(film, rating_5based=2), dict(film, original_language="fi"),
             dict(film, played=True), film]
    result, missing = sf.filter_rows(SHORT, items, "vod", lambda r: "seen" if r.get("played") else "unseen")
    assert result == [other, film] and result[0] is other and missing == 1
    assert sf.filter_rows(SHORT, items, "vod")[0] == []


def test_language_code_is_not_a_substring_of_another_language_or_region():
    rows = [{"language": "Svenska"}, {"languages": ["sv", "en-GB"]},
            {"_info": {"language": "ENG"}}, {"language": "English"},
            {"original_language": "pt-BR"}, {"language": "fr/en_US"}, {}]
    rule = sf.Rule(SCOPE, "English", language="en")
    assert sf.filter_rows(rule, rows, "vod") == (rows[1:4] + [rows[5]], 1)
    assert sf.filter_rows(replace(rule, language="sv"), rows, "series") == (rows[:2], 1)
    assert sf.filter_rows(replace(rule, language="br"), rows, "vod") == ([], 1)


def test_episode_length_and_total_length_are_different():
    show = {"episode_run_time": "35", "runtime": 980}
    rule = sf.Rule(SCOPE, minutes=40)
    assert sf.filter_rows(rule, [show, {"runtime": 40}], "series") == ([show], 1)


def test_media_server_details_already_in_the_movie_list():
    from dopeiptv.providers.mediaserver import MediaServerClient

    client = MediaServerClient.__new__(MediaServerClient)
    rows = [client._movie_row({"key": str(i), "title": f"Film {i}", "genre": "Drama", "secs": 3600}, i, i)
            for i in range(1, 4)]
    other = dict(rows[0], genre="Comedy", duration_secs=7200)
    for rule in (sf.Rule(SCOPE, genre="drama"), sf.Rule(SCOPE, minutes=90)):
        assert sf.filter_rows(rule, rows + [other, {"_info": []}], "vod") == (rows, 1)
    assert sf.filter_rows(sf.Rule(SCOPE, minutes=90), rows, "series") == ([], 3)


def test_scope_and_rule_validation():
    assert len({SCOPE, sf.scope("two", "vod", "01"), sf.scope("one", "series", "01"),
                sf.scope("one", "vod", "1"), sf.scope("one", "vod", None),
                sf.scope("one", "vod", "__fav__:01")}) == 6
    assert SHORT.valid()
    assert not sf.Rule(SCOPE, "No filters").valid()
    for change in ({"scope": ""}, {"name": "x\ny"}, {"status": "external"}, {"first": 2025},
                   {"last": True}, {"rating": float("nan")}, {"rating": -1}, {"minutes": 1000},
                   {"minutes": []}, {"language": {}}, {"genre": "a" * 1000}):
        assert not replace(SHORT, **change).valid()


def test_create_edit_delete_and_profile_isolation(tmp_path):
    qt = pytest.importorskip("PyQt6.QtCore")
    from dopeiptv.core import backup, profiles, sync
    settings = profiles.ProfileSettings(str(tmp_path / "folders.ini"), qt.QSettings.Format.IniFormat)
    active = profiles.active_id()
    try:
        profiles.activate("me")
        assert sf.change(settings, None, SHORT)
        assert not sf.change(settings, None, replace(SHORT, name=SHORT.name.upper()))
        assert sf.load(settings) == [SHORT]
        updated = replace(SHORT, minutes=90)
        assert sf.change(settings, SHORT, updated)
        assert not sf.change(settings, SHORT, None)
        assert backup.covered("main", sf.KEY) and not sync.syncable(sf.KEY)
        profiles.activate("other")
        assert not sf.load(settings)
        profiles.activate("me")
        assert sf.load(settings) == [updated]
        assert sf.change(settings, updated, None)
        assert not sf.load(settings)
        for data in ("[", json.dumps([asdict(SHORT)] * (sf.MAX_RULES + 1)),
                     json.dumps([dict(asdict(SHORT), extra=True)]), "[" * 1000 + "]" * 1000):
            settings.setValue(sf.KEY, data)
            assert not sf.load(settings)
    finally:
        profiles.activate(active)


@pytest.fixture(scope="module")
def app():
    qt = pytest.importorskip("PyQt6.QtWidgets")
    return qt.QApplication.instance() or qt.QApplication([])


def test_dialog_lists_only_this_scope_and_saves_valid_conditions(app):
    from dopeiptv.ui.smart_folder_dialog import SmartFolderDialog
    foreign = replace(SHORT, scope=sf.scope("other", "vod", "01"))
    dialog = SmartFolderDialog(None, SCOPE, "Action", "vod", [SHORT, foreign], SHORT)
    assert dialog.folders.count() == 2 and dialog.original == SHORT
    dialog.first.setText("2026")
    dialog.save.click()
    assert dialog.rule is None
    dialog.first.setText("2022")
    dialog.save.click()
    assert dialog.rule == replace(SHORT, first=2022)
    assert dialog.write


def test_status_snapshot_uses_only_unambiguous_marks_and_whole_show_marks(app):
    from dopeiptv.ui.mw_smart_folders import _status_of
    watched = NS(movies={10}, local_shows={20}, episodes={30: {(1, 1)}},
                 local_movie_streams={42}, local_series_streams=set())
    w = NS(mode="vod", watched=watched, playlist_store=NS(items=[{}, {}]), tmdb=None,
           resume=NS(positions=lambda _: [("41", 100, 1000, 0)], continue_watching=lambda: []))
    status = _status_of(w)
    assert status({"stream_id": 41}) == "started"
    assert status({"_server_pos": 300, "_server_dur": 3600}) == "started"
    assert status({"_resume_pos": "300", "_resume_dur": "3600"}) == "started"
    assert status({"_server_pos": 300, "_server_dur": 3600, "_played": True}) == "seen"
    assert status({"_server_pos": "NaN", "_resume_pos": "0"}) == "unseen"
    assert status({"stream_id": 42}) == "unseen"
    assert status({"_tmdb_id": 10}) == "seen"
    w.playlist_store.items.pop()
    assert _status_of(w)({"stream_id": 42}) == "seen"
    w.mode = "series"
    assert _status_of(w)({"_tmdb_id": 20}) == "seen"
    assert _status_of(w)({"_tmdb_id": 30}) == "started"


def test_recheck_source_profile_lock_and_favorite_folder_before_showing(app, monkeypatch, tmp_path):
    from PyQt6.QtCore import QSettings
    from PyQt6.QtWidgets import QWidget
    from dopeiptv.core import optional_tools
    from dopeiptv.ui import mw_smart_folders as ui

    class Window(ui._SmartFoldersMixin, QWidget):
        mode = "vod"
        _current_cat = "__fav__:Family"
        _items_gen = _load_gen = 1
        client = object()
        source = "one"
        kids = locked = False
        groups = ["Family"]
        parental = NS(session_unlocked=False)
        overrides = NS(excluded_ids=lambda *_a, **_kw: {"secret"})
        pool = None

        def _fav_cat_store(self):
            return NS(custom_groups=lambda: self.groups, version=1)

        def _own_source_id(self):
            return self.source

        def _profile_locked(self):
            return False

        def _profile_kids(self):
            return self.kids

        def _fav_cat_locked(self, _cat):
            return self.locked

    w = Window()
    w.settings = QSettings(str(tmp_path / "folder.ini"), QSettings.Format.IniFormat)
    w.all_items = [{"genre": "comedy", "category_id": "secret"}] * 401
    allowed = {"category_id": "01", "genre": "comedy"}
    w.all_items += [allowed, {"genre": "comedy"}]
    w._smart_origin = (ui.origin(w), id(w.all_items))
    w._smart_active = sf.Rule(sf.scope(w.source, w.mode, w._current_cat), genre="comedy")
    callbacks, shown = [], []
    w._sorted = lambda rows: rows
    w._show_filtered = lambda rows, mode: shown.append(rows)
    monkeypatch.setattr(ui, "run_async", lambda pool, job, done, error: callbacks.append((job, done)))
    w._smart_filter(w.all_items)
    job, done = callbacks.pop()
    answer = job()
    done(answer)
    assert shown == [[allowed]]
    for attr, changed in (("locked", True), ("kids", True), ("groups", []), ("source", "two"),
                          ("_items_gen", 2), ("mode", "series"), ("_current_cat", None)):
        with monkeypatch.context() as patch:
            patch.setattr(w, attr, changed)
            done(answer)
    optional_tools.set_enabled(w.settings, "folders", False)
    done(answer)
    assert shown == [[allowed]]
    w.close()


@pytest.mark.parametrize("mode", ["vod", "series"])
def test_optional_tools_refresh_menu_and_clear_only_the_filter(app, tmp_path, monkeypatch, mode):
    from PyQt6.QtCore import QSettings, QTimer
    from PyQt6.QtWidgets import QListWidget, QWidget

    from dopeiptv.core import optional_tools
    from dopeiptv.i18n import tr
    from dopeiptv.ui import local_tips, mw_smart_folders as ui
    from dopeiptv.ui.media_cards import PageHeader

    class Window(ui._SmartFoldersMixin, QWidget):
        _current_cat = "01"
        _load_gen = _items_gen = 1
        client = object()
        parental = NS(session_unlocked=False)
        overrides = NS(excluded_ids=lambda *_a, **_kw: set())
        playlist_store = NS(active_id="one")

        def _own_source_id(self):
            return self.playlist_store.active_id

        def _profile_locked(self):
            return False

        def _profile_kids(self):
            return False

    w = Window()
    w.settings = QSettings(str(tmp_path / "optional.ini"), QSettings.Format.IniFormat)
    w.mode = mode
    w.all_items = []
    w._smart_origin = (ui.origin(w), id(w.all_items))
    rule = replace(SHORT, scope=sf.scope("one", mode, "01"))
    assert sf.change(w.settings, None, rule)
    header = PageHeader("Titles", w)
    calls = []

    def refresh():
        header.set_title("Titles")
        header.set_sort([("name", "Name")])
        w._smart_header(header)

    def actions():
        return [a.text() for a in header._sort_menu.actions() if not a.isSeparator()]

    w._apply_filter = lambda: calls.append(w._smart_active)
    w._pf_header = w._place_series_head = refresh
    monkeypatch.setattr(local_tips, "show_tips", lambda _: calls.append("tips"))
    w._smart_connect(header)
    refresh()
    assert actions() == ["Name", tr("smart_menu"), tr("local_tips")]
    # All titles can have no selected category item.
    w.cat_list = QListWidget(w)
    QTimer.singleShot(0, lambda: app.activeModalWidget().reject())
    w._smart_open()
    w._smart_active = rule
    w._smart_missing = 3
    optional_tools.set_enabled(w.settings, "folders", False)
    w._smart_tools_changed()
    assert calls == [None] and w._smart_missing == 0 and not w._smart_active
    assert actions() == ["Name", tr("local_tips")]
    assert sf.load(w.settings) == [rule]
    header._sort_menu.actions()[-1].trigger()
    assert calls == [None, "tips"]
    optional_tools.set_enabled(w.settings, "tips", False)
    w._smart_tools_changed()
    assert actions() == ["Name"]
    optional_tools.set_enabled(w.settings, "folders", True)
    w._smart_tools_changed()
    assert actions() == ["Name", tr("smart_menu")]
    assert w._smart_active is None and sf.load(w.settings) == [rule]
    w.close()
