"""The dialogs, Settings and the first-run guide with only a keyboard
(ui/a11y.py): Tab shows where it is - a style sheet takes Qt's own mark off
every button, check box and list -, goes the way the window reads, and
Enter never answers a question with what cannot be undone."""
from __future__ import annotations

import os

import pytest

pytest.importorskip("PyQt6.QtWidgets")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QPoint, Qt, QTimer  # noqa: E402
from PyQt6.QtGui import QIcon  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402
from PyQt6.QtWidgets import (  # noqa: E402
    QApplication, QCheckBox, QDialog, QHBoxLayout, QLineEdit, QListWidget, QPushButton,
    QScrollArea, QVBoxLayout, QWidget,
)

from dopeiptv import i18n  # noqa: E402
from dopeiptv.i18n import tr  # noqa: E402
from dopeiptv.ui import a11y  # noqa: E402
from dopeiptv.ui.theme import build_style  # noqa: E402

Key = Qt.Key


@pytest.fixture(scope="module", autouse=True)
def app():
    i18n.set_language("en")
    return QApplication.instance() or QApplication([])


@pytest.fixture
def ring(app):
    made = a11y.FocusRing(app)
    yield made
    app.focusChanged.disconnect(made._moved)
    made.deleteLater()


def shown(w: QWidget) -> QWidget:
    w.show()
    w.activateWindow()
    assert QTest.qWaitForWindowActive(w)
    return w


def press(w: QWidget, key, mod=Qt.KeyboardModifier.NoModifier) -> None:
    """A key as the window system sends it: to the window, which hands it on."""
    QTest.keyClick(w.window().windowHandle(), key, mod)
    QApplication.processEvents()


def _dialog(parent=None):
    d = QDialog(parent)
    lay = QVBoxLayout(d)
    parts = [QLineEdit(), QCheckBox("Remember"), QListWidget(), QPushButton("OK")]
    parts[2].addItems(["a", "b"])
    for p in parts:
        lay.addWidget(p)
    d.setStyleSheet(build_style())
    return d, parts


def test_tab_shows_where_it_is_in_a_dialog_and_the_mouse_shows_nothing(ring):
    d, (field, check, rows, ok) = _dialog()
    shown(d)
    field.setFocus()
    assert ring.ring() is None, "nothing before the keyboard is used"
    press(d, Key.Key_Right)
    assert ring.ring() is None, "an arrow in a field moves its caret"
    for w in (check, rows, ok):
        before = d.grab().toImage()
        press(d, Key.Key_Tab)
        assert QApplication.focusWidget() is w
        r = ring.ring()
        assert r is not None and r.geometry().contains(w.geometry())
        assert d.grab().toImage() != before
    QTest.mousePress(d.windowHandle(), Qt.MouseButton.LeftButton, pos=check.geometry().center())
    assert ring.ring() is None
    QTest.mouseRelease(d.windowHandle(), Qt.MouseButton.LeftButton, pos=check.geometry().center())
    d.close()


def test_a_dialog_opened_by_the_keyboard_shows_where_it_starts(ring):
    first, parts = _dialog()
    shown(first)
    press(first, Key.Key_Tab)
    assert ring.ring() is not None
    second, (field, *_rest) = _dialog(first)
    field.setFocus()
    shown(second)
    for _ in range(200):
        if QApplication.focusWidget() is field:
            break
        QTest.qWait(10)
    assert ring.ring() is not None and ring.ring().window() is second
    second.close()
    first.close()


def test_the_window_under_a_dialog_is_not_listened_to_and_own_marks_are_left_alone(ring):
    win = QWidget()
    lay = QVBoxLayout(win)
    a, b = QPushButton("a"), QPushButton("b")
    lay.addWidget(a)
    lay.addWidget(b)
    shown(win)
    a.setFocus()
    press(win, Key.Key_Tab)
    assert QApplication.focusWidget() is b and ring.ring() is None and ring._heard is None
    a11y.ringed(win)                        # a panel worked through as a dialog
    a11y.own_focus_mark(b)
    a.setFocus()
    press(win, Key.Key_Tab)
    assert ring.ring() is None, "b draws its own"
    press(win, Key.Key_Tab)
    assert QApplication.focusWidget() is a and ring.ring() is not None
    win.close()
    d, _parts = _dialog()
    shown(d)
    assert ring._heard is d.windowHandle()
    d.close()


def test_the_app_and_the_first_run_guide_use_the_ring(ring):
    import inspect

    from dopeiptv import app as app_module
    from dopeiptv.ui.welcome import WelcomeOverlay
    assert "FocusRing(app)" in inspect.getsource(app_module.main)
    win = QWidget()
    win.resize(900, 700)
    guide = WelcomeOverlay(win, settings=None, on_connect=lambda *a: None, on_explore=lambda: None,
                           on_language_change=lambda c: None, on_demo=lambda: None)
    shown(win)
    guide.cover()
    guide._get_started()
    QApplication.processEvents()
    seen = set()
    for _ in range(8):
        press(win, Key.Key_Tab)
        w = QApplication.focusWidget()
        if ring.ring() is not None:
            seen.add(w.text())
    assert tr("onb_back") in seen
    guide.dismiss()
    win.close()


def test_tab_goes_as_the_layout_reads_not_as_it_was_made():
    box = QWidget()
    lay = QVBoxLayout(box)
    last, first, second = QPushButton("last"), QLineEdit(), QPushButton("second")
    row = QHBoxLayout()
    row.addWidget(first)
    row.addWidget(second)
    lay.addLayout(row)
    lay.addWidget(last)
    assert a11y.stops_as_laid_out(box) == [first, second, last]
    a11y.tab_order(box)
    assert first.nextInFocusChain() is second and second.nextInFocusChain() is last


def test_settings_goes_from_the_list_to_the_page_and_then_to_close():
    from dopeiptv.ui.settings_ui import SettingsPage, SettingsShell
    d = QDialog()
    lay = QVBoxLayout(d)
    shell = SettingsShell("Search", "None")
    lay.addWidget(shell)
    close = QPushButton("Close")
    lay.addWidget(close)
    page = shell.add_page(SettingsPage("one", "One"), QIcon())
    setting = QPushButton("Setting")
    page.card("Section").row("A setting", setting)
    d.resize(900, 600)
    shell.show_page("one")
    shown(d)
    shell.nav.setFocus()
    press(d, Key.Key_Tab)
    assert QApplication.focusWidget() is setting
    press(d, Key.Key_Tab)
    assert QApplication.focusWidget() is close
    press(d, Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier)
    assert QApplication.focusWidget() is setting
    d.close()


def test_more_under_a_setting_takes_one_tab_and_enter_each_way():
    from dopeiptv.ui.settings_ui import Hint
    d = QDialog()
    lay = QVBoxLayout(d)
    before = QLineEdit()
    hint = Hint("The first sentence says what it does, in enough words to fold. "
                "The second one goes on for quite a while about why it is so. " * 4)
    lay.addWidget(before)
    lay.addWidget(hint)
    shown(d)
    assert hint.folds()
    before.setFocus()
    press(d, Key.Key_Tab)
    assert QApplication.focusWidget() is hint
    for opened in (True, False, True):
        press(d, Key.Key_Return)
        QTest.qWait(5)
        assert hint._open is opened
    d.close()


def test_enter_never_answers_yes_to_what_cannot_be_undone(monkeypatch):
    from dopeiptv.ui import message_box

    def enter(self):
        shown(self)
        press(self, Key.Key_Return)
        return self.result()
    monkeypatch.setattr(message_box.MessageDialog, "exec", enter)
    assert message_box.confirm(None, "Delete?", "It is gone for good.", danger=True) is False
    assert message_box.confirm(None, "Go on?", "Nothing is lost.") is True


def test_the_boxs_remote_is_worked_with_tab_and_space_and_its_keys_stay_the_boxs(monkeypatch):
    from dopeiptv.ui import box_tools
    sent: list = []
    monkeypatch.setattr(box_tools.BoxRemoteDialog, "press", lambda self, key: sent.append(key))
    w = box_tools.BoxRemoteDialog(None, object(), None, "Vu+")
    shown(w)
    press(w, Key.Key_Up)
    assert sent == ["up"]
    press(w, Key.Key_Tab)
    on = QApplication.focusWidget()
    key = next(k for k, b in w.buttons.items() if b is on)
    press(w, Key.Key_Space)
    press(w, Key.Key_Return)
    press(w, Key.Key_Left)
    assert sent == ["up", key, "ok", "left"]
    assert all(a11y.spoken_name(b) for b in w.buttons.values())
    assert w.buttons["mute"].accessibleName() == tr("box_key_mute")
    w.close()


def test_a_teletext_page_is_read_as_words_without_what_is_hidden():
    from dopeiptv.core import teletext as ttx
    from dopeiptv.ui.teletext_view import TeletextPage
    from tests import ttx_stream as g
    dec = ttx.Decoder()
    for p in g.page_packets(0x100, {2: "News today", 4: "Answer \x18forty-two"}) + [g.filler(1)]:
        dec.feed_packet(p)
    view = TeletextPage()
    view.set_cells(ttx.render(dec.get(0x100)))
    assert "News today" in view.accessibleName()
    assert "Answer" in view.accessibleName() and "forty-two" not in view.accessibleName()
    view.set_reveal(True)
    assert "forty-two" in view.accessibleName()


def test_links_and_fields_that_only_the_mouse_reached():
    from dopeiptv.ui.dialogs import ChannelSettingsDialog, ProblemDialog
    from dopeiptv.ui.smart_folder_dialog import SmartFolderDialog
    from dopeiptv.ui.feedback_dialogs import privacy_link
    from dopeiptv.ui.subtitle_search import SubtitleSearchDialog
    assert not privacy_link().autoDefault()
    window = QWidget()
    window._subtitle_client = lambda: None
    d = SubtitleSearchDialog(window, {"title": "Dune", "kind": "vod", "path": ""}, "en")
    assert d.status.textInteractionFlags() & Qt.TextInteractionFlag.LinksAccessibleByKeyboard
    assert a11y.unnamed(d) == []
    channel = ChannelSettingsDialog(None, "TV4 HD", {"alang": "ger"})
    assert all(a11y.spoken_name(b) for b in (channel.alang, channel.slang, channel.deint, channel.aspect))
    assert a11y.unnamed(ProblemDialog(None, "Title", "What", "The details")) == []
    folder = SmartFolderDialog(None, "live", "Channels", "all", [], None)
    assert [a for a in folder.findChildren(QScrollArea) if a.focusPolicy()] == []


def _window():
    w = QWidget()
    lay = QVBoxLayout(w)
    field, gear, bell = QLineEdit(), QPushButton("Settings"), QPushButton("Messages")
    gear.setObjectName("SideIcon")
    for x in (field, gear, bell):
        lay.addWidget(x)
    w.setStyleSheet(build_style())
    return w, field, gear, bell


def test_a_click_in_the_window_leaves_no_ring_on_the_button_and_tab_still_does(ring):
    w, field, gear, bell = _window()
    shown(w)
    for start in (field, None):
        for button in (gear, bell):
            if start is not None:
                start.setFocus()
            elif QApplication.focusWidget() is not None:
                QApplication.focusWidget().clearFocus()
            pressed: list = []
            button.clicked.connect(pressed.append)
            QTest.mouseClick(w.windowHandle(), Qt.MouseButton.LeftButton,
                             pos=button.geometry().center())
            QTest.qWait(20)
            assert pressed == [False] and not button.hasFocus()
            assert QApplication.focusWidget() is start
            button.clicked.disconnect()
    field.setFocus()
    press(w, Key.Key_Tab)
    QTest.qWait(20)
    assert gear.hasFocus(), "the keyboard's place stays shown"
    w.close()


def _mouse(w, button, kind, inside=True):
    getattr(QTest, kind)(w.windowHandle(), Qt.MouseButton.LeftButton,
                         pos=button.geometry().center() if inside else QPoint(1, 1))
    QTest.qWait(40)


def test_a_click_as_a_hand_makes_it_presses_the_button(ring):
    """Held down a moment: the focus is handed back only once the button is let
    go, for Qt drops the press of a button that loses the focus while it is
    down - Settings and the bell did nothing at all in a test build."""
    w, field, gear, bell = _window()
    shown(w)
    for start in (field, None):
        for button in (gear, bell, gear):
            if start is not None:
                start.setFocus()
            elif QApplication.focusWidget() is not None:
                QApplication.focusWidget().clearFocus()
            pressed: list = []
            button.clicked.connect(pressed.append)
            _mouse(w, button, "mousePress")
            assert button.isDown() and pressed == []
            _mouse(w, button, "mouseRelease")
            assert pressed == [False] and not button.hasFocus()
            assert QApplication.focusWidget() is start
            button.clicked.disconnect()
    # Let go beside it: no press, and no ring left either.
    pressed = []
    gear.clicked.connect(pressed.append)
    _mouse(w, gear, "mousePress")
    _mouse(w, gear, "mouseRelease", inside=False)
    assert pressed == [] and not gear.hasFocus()
    w.close()


def test_a_button_that_opens_a_dialog_has_no_ring_when_it_closes(ring):
    w, field, gear, _bell = _window()
    shown(w)
    field.setFocus()
    opened: list = []

    def open_it():
        d = QDialog(w)
        QVBoxLayout(d).addWidget(QLineEdit())
        QTimer.singleShot(150, d.reject)
        opened.append(d.exec())

    gear.clicked.connect(open_it)
    _mouse(w, gear, "mousePress")
    _mouse(w, gear, "mouseRelease")
    QTest.qWait(60)
    assert len(opened) == 1
    assert w.focusWidget() is not gear and not gear.hasFocus()
    w.close()


def test_a_clicked_button_in_a_dialog_looks_as_it_did(ring):
    d = QDialog()
    lay = QVBoxLayout(d)
    plain, primary, other = QPushButton("Copy"), QPushButton("Send"), QLineEdit()
    primary.setObjectName("Primary")
    for x in (other, plain, primary):
        lay.addWidget(x)
    for b in (plain, primary):
        b.setAutoDefault(False)
    d.setStyleSheet(build_style())
    shown(d)
    for b in (plain, primary):
        other.setFocus()
        before = b.grab().toImage()
        b.setFocus(Qt.FocusReason.MouseFocusReason)
        QApplication.processEvents()
        assert b.hasFocus() and ring.ring() is None
        assert b.grab().toImage() == before
    d.close()


def test_a_dialog_that_keeps_the_main_window_as_window_has_the_ring(ring):
    """The cast window's way: self.window is the main window, which hides
    Qt's window() - the keyboard coming to it was an error, and no ring."""
    d, (field, check, _rows, _ok) = _dialog()
    d.window = QWidget()
    d.show()
    d.activateWindow()
    assert QTest.qWaitForWindowActive(d)
    field.setFocus()
    QTest.keyClick(d.windowHandle(), Key.Key_Tab)
    QApplication.processEvents()
    assert check.hasFocus() and ring.ring() is not None
    d.window.deleteLater()
    d.close()
    d.deleteLater()
