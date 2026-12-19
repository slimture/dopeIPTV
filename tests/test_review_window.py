"""Rate dopeIPTV on screen: the window's stars by mouse and keyboard, Send
only once a star is picked, what is sent is what is shown, how it went
(ui/review_dialog.py); and the card that asks, only at a good moment
(ui/mw_review.py)."""
from __future__ import annotations

import pytest

pytest.importorskip("PyQt6.QtWidgets")

from PyQt6.QtCore import QObject, Qt, QThreadPool  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402
from PyQt6.QtWidgets import QApplication, QWidget  # noqa: E402

from dopeiptv.core import build_check, donate_rhythm, offline, privacy, review, review_ask  # noqa: E402
from dopeiptv.core.build_check import MODIFIED, OFFICIAL, Verdict  # noqa: E402
from dopeiptv.i18n import tr  # noqa: E402
from dopeiptv.ui import a11y, mw_review  # noqa: E402
from dopeiptv.ui.notices import NoticeHub  # noqa: E402
from dopeiptv.ui.review_dialog import ReviewDialog, StarRow  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _official():
    build_check.set_verdict(Verdict(OFFICIAL))
    yield
    build_check.set_verdict(None)


def _dialog(app, **kw):
    sent: list[tuple] = []
    dlg = ReviewDialog(None, send=lambda *a: sent.append(a), **kw)
    return dlg, sent


def test_send_waits_for_a_star(app):
    dlg, sent = _dialog(app)
    assert not dlg.send_btn.isEnabled()
    dlg._send_pressed()
    assert sent == []
    dlg.stars.stars[3].click()
    assert dlg.stars.value == 4 and dlg.send_btn.isEnabled()
    dlg.words.setPlainText("Lovely")
    dlg.name.setText("Anna")
    dlg.send_btn.click()
    assert sent == [(4, "Lovely", "Anna", ())]
    assert dlg.sending and not dlg.send_btn.isEnabled()
    assert dlg.status.text() == tr("review_sending")
    dlg.deleteLater()


@pytest.mark.parametrize("rating", review.STARS)
def test_a_question_for_each_rating_but_stars_alone_are_enough(app, rating):
    dlg, sent = _dialog(app)
    assert dlg.question.text() == tr("review_words")
    assert dlg.personal.text() == tr("review_personal") and not dlg.personal.isHidden()
    dlg.stars.stars[rating - 1].click()
    prompt = tr(f"review_question_{rating}")
    assert dlg.question.text() == prompt
    assert dlg.question.buddy() is dlg.words
    assert prompt in dlg.words.accessibleName()
    assert tr("review_words") in dlg.words.accessibleName()
    assert dlg.words.placeholderText() == tr("review_words")
    assert not sent
    dlg.send_btn.click()
    assert sent == [(rating, "", "", ())]
    dlg.deleteLater()


def test_only_picking_a_star_changes_the_question_and_keeps_the_draft(app):
    dlg, sent = _dialog(app)
    dlg.stars.pick(2)
    dlg.words.setPlainText("The guide\nneeds larger type")
    dlg.name.setText("Anna")
    dlg.stars.hover(5)
    assert dlg.question.text() == tr("review_question_2")
    dlg.stars.hover(0)
    dlg.stars.key(Qt.Key.Key_End)
    assert dlg.question.text() == tr("review_question_5")
    assert not sent
    dlg.send_btn.click()
    assert sent == [(5, "The guide\nneeds larger type", "Anna", ())]
    dlg.deleteLater()


def test_topics_are_optional_and_independent_of_the_comment(app):
    dlg, sent = _dialog(app)
    dlg.show()
    assert tuple(dlg.topics) == review.TOPICS
    assert not any(b.isChecked() for b in dlg.topics.values())
    for key, button in dlg.topics.items():
        assert button.accessibleName() == tr(f"review_topic_{key}")
        assert tr("review_topics_private") in button.accessibleDescription()
    dlg.topics["server"].click()
    assert not dlg.send_btn.isEnabled()
    dlg.stars.pick(2)
    for code in (Qt.Key.Key_Space, Qt.Key.Key_Return):
        button = dlg.topics["design"]
        button.setFocus()
        QTest.keyClick(button, code)
        assert not sent
    assert not button.isChecked()
    dlg.topics["stability"].click()
    dlg.stars.pick(4)
    assert dlg.words.toPlainText() == ""
    dlg.send_btn.click()
    assert sent == [(4, "", "", ("stability", "server"))]
    assert all(not b.isEnabled() for b in dlg.topics.values())
    dlg.finish(review.LATER)
    assert dlg.topics["server"].isChecked()
    dlg.topics["server"].click()
    dlg.words.setPlainText("Good")
    dlg.send_btn.click()
    assert sent[-1] == (4, "Good", "", ("stability",))
    dlg.close()
    dlg.deleteLater()


def test_the_stars_by_keyboard(app):
    row = StarRow()
    assert row.key(Qt.Key.Key_Right) and row.value == 1
    row.key(Qt.Key.Key_Right)
    row.key(Qt.Key.Key_Up)
    assert row.value == 3
    row.key(Qt.Key.Key_Left)
    assert row.value == 2
    row.key(Qt.Key.Key_End)
    assert row.value == 5
    row.key(Qt.Key.Key_Right)
    assert row.value == 5
    row.key(Qt.Key.Key_Home)
    assert row.value == 1
    row.key(0, "4")
    assert row.value == 4
    row.key(Qt.Key.Key_Down)
    assert row.value == 3
    assert not row.key(Qt.Key.Key_Tab)
    # Right to left: the arrows go the way the stars are laid out.
    row.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    row.key(Qt.Key.Key_Left)
    assert row.value == 4
    row.key(Qt.Key.Key_Right)
    assert row.value == 3
    row.deleteLater()


def test_a_key_press_on_a_star_picks(app):
    dlg, _sent = _dialog(app)
    dlg.show()
    star = dlg.stars.stars[0]
    star.setFocus()
    QTest.keyClick(star, Qt.Key.Key_5)
    assert dlg.stars.value == 5 and dlg.send_btn.isEnabled()
    dlg.close()
    dlg.deleteLater()


def test_tab_reaches_the_row_once_and_each_star_is_named(app):
    row = StarRow()
    names = [s.accessibleName() for s in row.stars]
    assert names == [tr(f"review_star_{n}") for n in review.STARS]
    assert [s.focusPolicy() == Qt.FocusPolicy.StrongFocus for s in row.stars] == [
        True, False, False, False, False]
    row.pick(3)
    assert [s.focusPolicy() == Qt.FocusPolicy.StrongFocus for s in row.stars] == [
        False, False, True, False, False]
    assert row.stars[2].isChecked() and not row.stars[3].isChecked()
    row.deleteLater()


def test_every_control_has_words(app):
    dlg, _sent = _dialog(app)
    assert a11y.unnamed(dlg) == []
    dlg.deleteLater()


def test_what_is_sent_is_what_is_shown(app):
    dlg, sent = _dialog(app, scrub=lambda t: t.replace("anna77", "[login]"))
    dlg.stars.pick(5)
    dlg.words.setPlainText("I am anna77")
    dlg.name.setText("anna77")
    dlg.send_btn.click()
    assert sent == []
    assert dlg.words.toPlainText() == "I am [login]" and dlg.name.text() == "[login]"
    assert not dlg.hidden_note.isHidden()
    dlg.send_btn.click()
    assert sent == [(5, "I am [login]", "[login]", ())]
    dlg.deleteLater()


def test_the_words_are_capped(app):
    dlg, _sent = _dialog(app)
    dlg.words.setPlainText("x" * (review.TEXT_MAX + 50))
    assert len(dlg.words.toPlainText()) == review.TEXT_MAX
    assert dlg.name.maxLength() == review.NAME_MAX
    dlg.deleteLater()


def test_thanks_when_it_went(app):
    dlg, _sent = _dialog(app)
    dlg.stars.pick(4)
    dlg.send_btn.click()
    dlg.finish(review.SENT)
    assert dlg.status.text() == tr("review_thanks")
    assert dlg.personal.isHidden()
    assert dlg.send_btn.isHidden() and dlg.cancel_btn.text() == tr("common_close")
    assert not dlg.stars.isEnabled()
    dlg.deleteLater()


@pytest.mark.parametrize("outcome,key", [(review.LATER, "review_err_later"),
                                         (review.REFUSED, "review_err_refused"),
                                         (review.TOMORROW, "review_err_tomorrow")])
def test_why_not_with_try_again(app, outcome, key):
    dlg, sent = _dialog(app)
    dlg.stars.pick(2)
    dlg.send_btn.click()
    dlg.finish(outcome)
    assert dlg.status.text() == tr(key)
    assert dlg.send_btn.text() == tr("review_again") and dlg.send_btn.isEnabled()
    dlg.send_btn.click()
    assert len(sent) == 2
    dlg.deleteLater()


def test_a_modified_build_is_told_it_cannot_send(app):
    dlg, sent = _dialog(app, can_send=False)
    assert dlg.not_official is not None and dlg.not_official.text() == build_check.notice("reviews")
    assert dlg.personal.isHidden()
    dlg.stars.pick(5)
    assert not dlg.send_btn.isEnabled()
    dlg._send_pressed()
    assert sent == []
    dlg.deleteLater()
    dlg, sent = _dialog(app)
    dlg.stars.pick(5)
    dlg.send_btn.click()
    dlg.finish(review.MODIFIED)
    assert dlg.personal.isHidden()
    assert dlg.status.text() == build_check.notice("reviews") and not dlg.send_btn.isEnabled()
    dlg.deleteLater()


# -- the card that asks ------------------------------------------------------------------

DAY = review_ask.DAY


class _Settings:
    def __init__(self, **values):
        self.values = dict(values)

    def value(self, key, default=None):
        return self.values.get(key, default)

    def setValue(self, key, value):  # noqa: N802 - Qt's name
        self.values[key] = value

    def remove(self, key):
        self.values.pop(key, None)


class _Win(mw_review._ReviewMixin, QObject):
    def __init__(self, settings):
        QObject.__init__(self)
        self.settings = settings
        self.notices = NoticeHub(self)
        self.kids = False
        self.held = False
        self.welcome_due = False
        self.minimised = False
        self.cards: list[tuple] = []
        self._welcome_waits = None
        self._demo_kept = None

    def _profile_kids(self):
        return self.kids

    def _notices_held(self):
        return self.held

    def isVisible(self):  # noqa: N802 - Qt's name
        return not self.minimised

    def isMinimized(self):  # noqa: N802 - Qt's name
        return self.minimised

    def _welcome_blocked(self):
        return False

    def _welcome_due(self):
        return self.welcome_due

    def _show_action_toast(self, text, ms, on_click, label=None, decide=False, key=None):
        self.cards.append((text, label, decide, key))


def _window(first_days_ago=10):
    import time
    st = _Settings(**{donate_rhythm.K_FIRST: str(time.time() - first_days_ago * DAY),
                      donate_rhythm.K_ASK: "false"})
    w = _Win(st)
    w._review_arm()
    w._review_up_at -= review_ask.ASK_AFTER_S + 1
    return w


def test_the_card_asks_once_the_moment_comes(app):
    w = _window()
    assert w._review_timer is not None
    w._review_tick()
    assert w.cards == [(tr("review_ask"), tr("review_menu") + "…", True, "review_ask")]
    assert w.settings.values[review_ask.K_ASKS] == 1
    w._review_tick()
    assert len(w.cards) == 1           # a month before the second


def test_a_new_install_is_not_asked(app):
    w = _window(first_days_ago=1)
    w._review_tick()
    assert w.cards == []


def test_never_after_a_review(app):
    w = _window()
    review_ask.mark_sent(w.settings)
    w._review_tick()
    assert w.cards == [] and w._review_timer is None
    w2 = _Win(w.settings)
    w2._review_arm()
    assert w2._review_timer is None


@pytest.mark.parametrize("why", ["kids", "held", "guide", "waits", "demo", "private",
                                 "offline", "modified", "decision", "minimised"])
def test_quiet_when_it_would_be_in_the_way(app, why):
    w = _window()
    if why == "kids":
        w.kids = True
    elif why == "held":
        w.held = True
    elif why == "guide":
        w.welcome_due = True
    elif why == "waits":
        w._welcome_waits = True
    elif why == "demo":
        w._demo_kept = object()
    elif why == "private":
        privacy.set_private(True)
    elif why == "offline":
        offline.set_mode(offline.HAND, "test")
    elif why == "modified":
        build_check.set_verdict(Verdict(MODIFIED, reason="files", extra=("dopeiptv/x.py",), count=1))
    elif why == "decision":
        w.notices.post("Something else", action=lambda: None, action_label="Do", decide=True)
    elif why == "minimised":
        w.minimised = True
    try:
        w._review_tick()
        assert w.cards == []
        assert review_ask.K_ASKS not in w.settings.values
    finally:
        privacy.set_private(False)
        offline.set_mode(offline.OFF)


class _Window(mw_review._ReviewMixin, QWidget):
    """A window that opens the review and sends it on a pool of its own."""

    def __init__(self, settings, kids=False):
        QWidget.__init__(self)
        self.settings = settings
        self.notices = NoticeHub(self)
        self.kids = kids
        self.pool = QThreadPool()

    def _profile_kids(self):
        return self.kids


def test_sent_from_the_window_and_never_asked_again(app, monkeypatch):
    got = []

    def fake_send(stars, text, name, *, personal, topics, lang=None, **_kw):
        got.append((stars, text, name, topics, list(personal), lang))
        return review.SENT
    monkeypatch.setattr(review, "send", fake_send)
    w = _Window(_Settings())
    w.open_review()
    dlg = w._review_dlg
    assert isinstance(dlg, ReviewDialog) and dlg.can_send
    dlg.stars.pick(5)
    dlg.words.setPlainText("Great")
    dlg.topics["picture"].click()
    dlg.send_btn.click()
    w.pool.waitForDone(5000)
    for _ in range(20):
        app.processEvents()
    assert got and got[0][:4] == (5, "Great", "", ("picture",))
    assert w.settings.values[review_ask.K_SENT] == "true"
    assert dlg.done_ok and dlg.status.text() == tr("review_thanks")
    dlg.close()
    w.deleteLater()


def test_a_kids_profile_has_no_review(app):
    w = _Window(_Settings(), kids=True)
    w.open_review()
    assert w._review_dlg is None
    w.deleteLater()


def test_a_known_modified_build_opens_a_window_that_cannot_send(app):
    build_check.set_verdict(Verdict(MODIFIED, reason="files", extra=("dopeiptv/x.py",), count=1))
    w = _Window(_Settings())
    w.open_review()
    assert w._review_dlg is not None and not w._review_dlg.can_send
    w._review_dlg.close()
    w.deleteLater()


def test_enter_in_the_name_sends_once_a_star_is_picked(app):
    dlg, sent = _dialog(app)
    dlg.show()
    dlg.name.setFocus()
    QTest.keyClick(dlg.name, Qt.Key.Key_Return)
    assert sent == [] and dlg.isVisible()
    dlg.stars.pick(3)
    dlg.name.setText("Kim")
    dlg.name.setFocus()
    QTest.keyClick(dlg.name, Qt.Key.Key_Return)
    assert sent == [(3, "", "Kim", ())]
    dlg.close()
    dlg.deleteLater()


def test_the_card_asks_in_words_two_lines_hold_in_every_language(app):
    """The card at the sidebar's foot shows two lines at most (the rest cut
    with "…"): its question fits them whole in every language, with room to
    spare for another system's font."""
    import json
    from pathlib import Path

    from PyQt6.QtGui import QFont

    from dopeiptv import i18n
    from dopeiptv.ui import notice_widgets as nw

    font = nw._font(13, QFont.Weight.Medium)
    room = int(140 * 0.88)      # the card's room on the sidebar as it opens, less a margin
    texts = {"en": i18n._STRINGS["review_ask"]["en"]}
    for f in sorted((Path(i18n.__file__).parent / "locale").glob("*.json")):
        texts[f.stem] = json.loads(f.read_text(encoding="utf-8"))["review_ask"]
    assert len(texts) == 27
    for lang, text in texts.items():
        shown = nw.two_lines(text, font, room)
        assert " ".join(shown.split()) == " ".join(text.split()), (lang, shown)
