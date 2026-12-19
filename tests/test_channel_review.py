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
