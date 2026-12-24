"""No part of a window is a window of its own while it is made: a widget shown
before it has a parent is one for a moment, and on GNOME the pointer then
spins for seconds. Feedback did so for anyone with a log file; the profile's
window with a PIN and Match channels to the guide the same way."""
from __future__ import annotations

import os

import pytest


@pytest.fixture(scope="module")
def app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    a = QApplication.instance() or QApplication([])
    from dopeiptv.ui import theme as th
    th.apply_theme(theme="graphite")
    return a


@pytest.fixture
def strays(app):
    """The windows shown meanwhile, by their kind."""
    from PyQt6.QtCore import QEvent, QObject
    from PyQt6.QtWidgets import QWidget
    seen: list[str] = []

    class Watch(QObject):
        def eventFilter(self, o, e):  # noqa: N802 - Qt hook
            if e.type() == QEvent.Type.Show and isinstance(o, QWidget) and o.isWindow():
                seen.append(type(o).__name__)
            return False
    watch = Watch()
    app.installEventFilter(watch)
    yield seen
    app.removeEventFilter(watch)


def test_the_watch_sees_one(app, strays):
    from PyQt6.QtWidgets import QCheckBox
    box = QCheckBox("x")
    box.setVisible(True)
    box.close()
    assert strays == ["QCheckBox"]


@pytest.mark.parametrize("log", [True, False])
def test_feedback(app, strays, log):
    from dopeiptv.ui.feedback_dialogs import FeedbackDialog
    d = FeedbackDialog(None, lambda _o: "details", has_log_file=log,
                       all_answers=lambda *_a: None)
    assert strays == []
    assert d.attach["file"].isVisibleTo(d) is log
    d.deleteLater()


def test_a_profile_with_a_pin(app, strays):
    from dopeiptv.core import profiles
    from dopeiptv.ui.profiles_ui import ProfileDialog
    p = profiles.Profile(id="a", name="A", kids=True, pin_hash="x", pin_salt="y")
    d = ProfileDialog(None, None, profile=p, window=object())
    assert strays == []
    assert d.clear_pin.isVisibleTo(d) and d.choose.isVisibleTo(d)
    d.deleteLater()


def test_match_channels_to_the_guide(app, strays):
    from dopeiptv.core.guide_match import Suggestion
    from dopeiptv.ui.guide_match_dialog import GuideMatchDialog
    d = GuideMatchDialog([Suggestion("1", "SVT1 HD", "svt1.se", "SVT1", "name", 90)])
    assert strays == []
    assert d.tree.isVisibleTo(d) and d.all_btn.isVisibleTo(d)
    d.deleteLater()


def test_a_source_with_a_dns_server_of_its_own(app, strays):
    from PyQt6.QtWidgets import QVBoxLayout, QWidget

    from dopeiptv.ui.source_net import SourceNetOptions
    page = QWidget()
    net = SourceNetOptions({"dns": "custom", "dns_url": "https://dns.example/dns-query"}, dict, page)
    lay = QVBoxLayout(page)
    lay.addWidget(net.dns)
    lay.addWidget(net.dns_url)          # as the source's page places it
    assert strays == []
    assert net.dns_url.isVisibleTo(page) and net.dns_url.text() == "https://dns.example/dns-query"
    net.dns.setCurrentIndex(0)
    assert not net.dns_url.isVisibleTo(page)
    page.deleteLater()
