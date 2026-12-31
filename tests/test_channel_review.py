"""Desktop channel review: only a tick groups channels, and only Save commits it."""
from __future__ import annotations

import os

import pytest

pytest.importorskip("PyQt6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402
from PyQt6.QtWidgets import QApplication, QDialog, QLabel, QWidget  # noqa: E402

from dopeiptv.core.channel_variants import MAX_CHOICES, candidates  # noqa: E402
from dopeiptv.i18n import tr  # noqa: E402
from dopeiptv.ui import a11y  # noqa: E402
from dopeiptv.ui.channel_review import ChannelReview  # noqa: E402

app = QApplication.instance() or QApplication([])


def _rows():
    return [
        {"name": "Café HD", "stream_id": 41, "epg_channel_id": "c"},
        {"name": "Café FHD", "stream_id": 42, "epg_channel_id": "c"},
        {"name": "Sport HD", "stream_id": 71},
        {"name": "Sport UHD", "stream_id": "stream-opaque"},
    ]


def _dialog(choices=None, missing=None):
    rows = _rows()
    dialog = ChannelReview(None, rows, candidates(rows), choices or {}, missing, "Station")
    dialog.show()
    app.processEvents()
    return dialog


def test_preference_and_filter_are_not_consent_and_cancel_discards_every_change():
    saved = {"outside": "11"}
    d = _dialog(saved)
    assert not a11y.unnamed(d)
    assert d.members.currentIndex().data() == "Café HD · #41"
    assert not d.warning.isVisible()
    QTest.keyClick(d.members, Qt.Key.Key_Down)
    assert not d.save.isEnabled()
    QTest.keyClick(d.groups, Qt.Key.Key_Space)
    assert d.save.isEnabled()
    d.field.setFocus()
    QTest.keyClick(d.field, Qt.Key.Key_Return)
    assert d.isVisible() and d.groups.hasFocus()
    d.field.setText("UHD")
    assert d.groups.model().rowCount() == 1 and d.warning.isVisible()
    assert d.members.model().index(1).data() == "Sport UHD"
    d.field.setText("cafe 42")
    assert d.members.currentIndex().row() == 1
    assert d.groups.currentIndex().data(Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Checked
    d.field.setText("not present")
    assert d.empty.isVisible() and not d.members.isVisible()
    d.cancel.click()
    assert d.result() == QDialog.DialogCode.Rejected
    assert d.choices == saved == {"outside": "11"}


def test_group_and_ungroup_with_keyboard_keep_choices_outside_this_list():
    cafe, sport = candidates(_rows())
    saved = {"other": "15", cafe.key: "42"}
    d = _dialog(saved)
    assert d.members.currentIndex().row() == 1
    QTest.keyClick(d.field, Qt.Key.Key_Return)
    assert d.groups.hasFocus() and d.isVisible()
    QTest.keyClick(d.groups, Qt.Key.Key_Space)
    QTest.keyClick(d.groups, Qt.Key.Key_Down)
    QTest.keyClick(d.groups, Qt.Key.Key_Space)
    QTest.keyClick(d.members, Qt.Key.Key_Down)
    d.tabs.setCurrentIndex(1)
    d.save.setFocus()
    QTest.keyClick(d.save, Qt.Key.Key_Return)
    assert d.result() == QDialog.DialogCode.Accepted
    assert d.choices == {"other": "15", sport.key: "stream-opaque"}
    assert saved == {"other": "15", cafe.key: "42"}


def test_no_guide_loaded_is_different_from_complete_coverage():
    for missing, text in ((None, "variants_no_guide"), ([], "variants_none_missing")):
        d = _dialog(missing=missing)
        d.tabs.setCurrentIndex(1)
        assert not d.channels.isVisible()
        assert d.guide_empty.isVisible() and d.guide_empty.text() == tr(text)
        QTest.keyClick(d.field, Qt.Key.Key_Escape)
        assert not d.isVisible()


def test_no_external_markup_addresses_or_non_numeric_stream_ids_in_the_ui():
    secret = "https://user:pass@provider.invalid/watch/123"
    rows = [
        {"name": "<img src=bad>", "stream_id": secret},
        {"name": secret, "stream_id": 12},
        {"name": "Radio", "stream_id": "123&password=hidden", "url": secret},
    ]
    d = ChannelReview(None, rows, [], {}, rows, secret)
    d.show()
    d.tabs.setCurrentIndex(1)
    model = d.channels.model()
    for i in range(len(rows)):
        row = model.index(i)
        assert row.data() == row.data(Qt.ItemDataRole.AccessibleTextRole)
        for text in (row.data(), row.data(Qt.ItemDataRole.ToolTipRole)):
            assert "provider" not in text and "hidden" not in text
    assert "<img" not in model.index(0).data(Qt.ItemDataRole.ToolTipRole)
    assert all("provider" not in label.text() for label in d.findChildren(QLabel))
    d.close()


def test_checking_another_group_cannot_evict_out_of_scope_choices():
    saved = {str(i): str(i) for i in range(MAX_CHOICES)}
    d = _dialog(saved)
    assert d.help.text() == tr("variants_limit", count=MAX_CHOICES)
    QTest.keyClick(d.groups, Qt.Key.Key_Space)
    assert not d.save.isEnabled()
    d.close()


def test_large_guide_list_is_virtual_and_a_new_filter_supersedes_work_in_progress():
    missing = [{"name": "News", "stream_id": i} for i in range(20_000)]
    d = _dialog(missing=missing)
    d.tabs.setCurrentIndex(1)
    model = d.channels.model()
    assert model.rowCount() == len(missing)
    assert len(d.findChildren(QWidget)) < 100
    d.field.setText("absent")
    d.field.setText("19999")
    for _ in range(300):
        if model.rowCount() == 1:
            break
        QTest.qWait(10)
    assert model.rowCount() == 1 and model.index(0).data() == "News · #19999"
    d.field.clear()
    assert model.rowCount() == len(missing)
    d.close()


def test_one_channel_and_stale_choice_are_reported_without_rewriting():
    rows = _rows()[:1]
    d = ChannelReview(None, rows, [], {}, [], "Station")
    d.show()
    title = tr("variants_scope_one", source="Station", count=1)
    assert any(label.text() == title for label in d.findChildren(QLabel))
    assert d.empty.isVisible() and not d.columns.isVisible()
    d.close()
    cafe, sport = candidates(_rows())
    d = _dialog({cafe.key: "removed"})
    assert not d.save.isEnabled()
    QTest.keyClick(d.groups, Qt.Key.Key_Down)
    QTest.keyClick(d.groups, Qt.Key.Key_Space)
    d.save.click()
    assert d.choices == {cafe.key: "removed", sport.key: "71"}


def test_automatic_preview_can_be_overridden_reset_and_kept_separate():
    from dopeiptv.core import channel_variants as variants

    d = _dialog()
    group, other = d._groups
    d.priority.setCurrentIndex(d.priority.findData(variants.PICTURE))
    checked = Qt.ItemDataRole.CheckStateRole
    assert d.members.currentIndex().row() == 1
    assert d._matches.index(0).data(checked) == Qt.CheckState.Checked
    assert d._matches.index(1).data(checked) == Qt.CheckState.Unchecked
    assert not d._draft and d.save.isEnabled()
    QTest.keyClick(d.members, Qt.Key.Key_Up)
    assert d._draft == {group.key: "41"} and d.restore.isVisible()
    d.restore.click()
    assert d.members.currentIndex().row() == 1 and not d._draft
    QTest.keyClick(d.groups, Qt.Key.Key_Space)
    d.save.click()
    assert d.mode == variants.PICTURE
    assert d.choices == {group.key: variants.SEPARATE} and other.key not in d.choices


def test_checks_filter_and_report_only_numeric_observations():
    from dopeiptv.core import channel_variants as variants

    rows = _rows()
    seen = variants.Evidence({"42": variants.Observation(1280, 720, starts=3, fails=2)})
    d = ChannelReview(None, rows, candidates(rows), {}, [], "TV", evidence=seen)
    d.show()
    d.tabs.setCurrentIndex(2)
    assert not a11y.unnamed(d)
    d.issue.setCurrentIndex(d.issue.findData("playback"))
    assert d._issues.rowCount() == 1
    assert d._issues.index(0).data().startswith("Café FHD")
    d.field.setText("Sport")
    assert d._issues.rowCount() == 0 and d.issue_empty.isVisible()
    d.field.clear()
    d.issue.setCurrentIndex(d.issue.findData("size"))
    assert d._issues.items == [rows[1]]
    assert not d.save.isEnabled()
    d.close()


def test_household_diagnostics_are_ignored_for_other_profiles_private_and_deleted_history(monkeypatch):
    from types import SimpleNamespace
    from dopeiptv.core import health, privacy, profiles, stream_info
    from dopeiptv.ui import mw_variants

    monkeypatch.setattr(health, "enabled", lambda: False)
    monkeypatch.setattr(stream_info, "enabled", lambda _: True)
    monkeypatch.setattr(profiles, "active_id", lambda: profiles.MAIN_ID)
    monkeypatch.setattr(privacy, "playing_private", lambda: False)
    entries = [{"_kind": "live", "_key": 41}]
    household = [SimpleNamespace(id=profiles.MAIN_ID)]
    removed = []
    calls = []

    def store():
        calls.append(True)
        return SimpleNamespace(data={"a:41": {"width": 1280, "height": 720},
                                     "b:41": {"width": 1920, "height": 1080}})

    w = SimpleNamespace(history=SimpleNamespace(key="history_a", entries=entries),
                        profiles=SimpleNamespace(profiles=lambda: household, removed=lambda: removed),
                        settings={}, _profile_kids=lambda: False, _stream_info_store=store)
    assert mw_variants._observations(w, "a").observations["41"].height == 720
    assert not mw_variants._observations(w, "b").observations
    household.append(SimpleNamespace(id="other"))
    assert not mw_variants._observations(w, "a").observations
    household.pop()
    removed.append("other")
    assert not mw_variants._observations(w, "a").observations
    removed.clear()
    monkeypatch.setattr(privacy, "playing_private", lambda: True)
    assert not mw_variants._observations(w, "a").observations
    monkeypatch.setattr(privacy, "playing_private", lambda: False)
    entries.clear()
    assert not mw_variants._observations(w, "a").observations
    assert calls == [True]


def test_every_source_compares_only_loaded_rows_and_rechecks_before_play(monkeypatch, tmp_path):
    from PyQt6.QtCore import QSettings
    from dopeiptv.core import channel_variants as variants
    from dopeiptv.core import every_source as es
    from dopeiptv.core import optional_tools
    from dopeiptv.core import search_all as sa
    from dopeiptv.services.search_sources import Plan
    from dopeiptv.ui import mw_variants
    from dopeiptv.ui.channel_list import ChannelListModel

    w = QWidget()
    w.list_model = ChannelListModel(w)
    w._xs_names = {"a": "South", "b": "North"}
    w._xs_sections = {}
    rows = []
    plans = []
    for pid, row in zip(w._xs_names, _rows()[:2], strict=True):
        source = sa.Source(pid, w._xs_names[pid])
        plans.append(Plan(source, {}, delay_minutes=0))
        catalogue = sa.Catalogue(source, channels=[dict(row, category_id="1")],
                                 categories={"live": {"1": "News"}})
        section = es.section_of(catalogue, pid == "a")
        w._xs_sections[pid] = (catalogue, pid == "a", section)
        rows.extend(section.rows)
    w.list_model.set_items(rows, "live")
    w._profile_gen = 0
    w._profile_kids = lambda: False
    w._xs_showing = lambda: True
    w._xs_active_id = w._own_source_id = lambda: "a"
    w._sa_who = lambda: ("me", False, False)
    w._sa_plans = lambda: plans
    w._sa_made_key = lambda plans=None: ("rules",)
    w._xs_made_for = w._sa_made_key()
    played, opened = [], []
    w.play_item = played.append

    def edit(d):
        opened.append(True)
        assert not played and not a11y.unnamed(d)
        assert "South" in d.members.currentIndex().data()
        d.priority.setCurrentIndex(d.priority.findData(variants.PICTURE))
        assert "North" in d.members.currentIndex().data()
        if len(opened) == 1:
            return 0
        if len(opened) == 2:
            w._profile_gen += 1
        if len(opened) == 3:
            plans[0].delay_minutes = 60
        if len(opened) == 4:
            plans.reverse()
        d.accept()
        return 1

    monkeypatch.setattr(ChannelReview, "exec", edit)
    w.settings = QSettings(str(tmp_path / "source.ini"), QSettings.Format.IniFormat)
    optional_tools.set_enabled(w.settings, "channels", False)
    assert not mw_variants.can_compare(w)
    mw_variants.compare(w)
    assert not opened
    optional_tools.set_enabled(w.settings, "channels", True)
    for _ in range(3):
        mw_variants.compare(w)
    assert not played
    plans[0].delay_minutes = 0
    mw_variants.compare(w)
    assert not played
    plans.reverse()
    mw_variants.compare(w)
    assert len(played) == 1 and played[0] is rows[1]
    w._profile_kids = lambda: True
    mw_variants.compare(w)
    assert len(opened) == 5
    w.close()


def test_comparison_ignores_category_aliases_and_discards_late_results(monkeypatch):
    from dopeiptv.core import every_source as es
    from dopeiptv.core import search_all as sa
    from dopeiptv.services.failover import Shown
    from dopeiptv.services.search_sources import Plan, build_catalogue
    from dopeiptv.ui import mw_variants
    from dopeiptv.ui.channel_list import ChannelListModel

    w = QWidget()
    w.list_model = ChannelListModel(w)
    w._xs_names = {"a": "First", "b": "Second"}
    w._xs_sections = {}
    plans, rows = [], []
    for pid, region in (("a", "North"), ("b", "South")):
        source = sa.Source(pid, w._xs_names[pid])
        plan = Plan(source, {}, shown={"live": Shown(names={"1": "News"})})
        plans.append(plan)
        # Both regions are called News in the UI. Only the second station
        # still has a confirmed, common provider category on the rows.
        original = [
            {"stream_id": 1, "category_id": "1", "name": "TV HD", "epg_channel_id": "tv"},
            {"stream_id": 2, "category_id": "2", "name": "Sports HD", "epg_channel_id": "sp"},
        ]
        if pid == "b":
            original[1]["category_name"] = "Sport"
        categories = [{"category_id": "1", "category_name": region},
                      {"category_id": "2", "category_name": "Sport"}]
        catalogue = build_catalogue(plan, None, lambda *_, r=original, c=categories: (r, c, ""),
                                    groups=("channels",))
        section = es.section_of(catalogue, pid == "a")
        w._xs_sections[pid] = (catalogue, pid == "a", section)
        rows.extend(section.rows)
    w.list_model.set_items(rows[::-1], "live")
    w._profile_gen = 0
    w._profile_kids = lambda: False
    w._xs_showing = lambda: True
    w._xs_active_id = w._own_source_id = lambda: "a"
    w._sa_who = lambda: ("me", False, False)
    w._sa_plans = lambda: plans
    w._sa_made_key = lambda plans: ("rules",)
    w._xs_made_for = ("rules",)
    w.pool = None
    pending, opened = [], []

    def inspect(dialog):
        opened.append([g.name for g in dialog._groups])
        if dialog._groups:
            assert "First" in dialog.members.currentIndex().data()
        return 0

    monkeypatch.setattr(ChannelReview, "exec", inspect)
    monkeypatch.setattr(mw_variants, "_INLINE", 1)
    monkeypatch.setattr(mw_variants, "run_async",
                        lambda pool, work, done: pending.append((work, done)))
    mw_variants.compare(w)
    work, done = pending.pop()
    plans[1].delay_minutes = 60
    done(work())
    assert not opened
    for offset in (60, 0):
        plans[1].delay_minutes = offset
        mw_variants.compare(w)
        work, done = pending.pop()
        done(work())
    assert opened == [[], ["Sports"]]
    w.close()


def test_a_proposal_says_what_to_check_and_where_each_channel_is():
    from dopeiptv.core.channel_variants import proposals

    rows = [{"name": "Uno HD", "stream_id": 1, "category_id": "1"},
            {"name": "FHD Uno", "stream_id": 2, "category_id": "2"}]
    groups = proposals(rows, [])
    d = ChannelReview(None, rows, groups, {}, None, "Station", mode="picture",
                      categories={"1": "Sweden", "2": "<b>Kids</b>"})
    d.show()
    app.processEvents()
    assert d.warning.isVisible() and d.warning.text() == tr("variants_loose")
    assert [d.members.model().index(i).data() for i in range(2)] == [
        "Uno HD · #1 · Sweden", "FHD Uno · #2 · <b>Kids</b>"]
    check = Qt.ItemDataRole.CheckStateRole
    assert d.groups.currentIndex().data(check) == Qt.CheckState.Unchecked
    QTest.keyClick(d.groups, Qt.Key.Key_Space)
    d.accept()
    assert d.choices == {groups[0].key: "1"}
