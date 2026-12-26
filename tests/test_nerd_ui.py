"""Nerd in the interface: a page that is not there until chosen, controls
that store what they say, a source's own options stored only where they
differ, the welcome wizard's quiet offer, diagnostics without secrets."""
from __future__ import annotations

import pytest

pytest.importorskip("PyQt6.QtWidgets")

from PyQt6.QtCore import QSettings  # noqa: E402
from PyQt6.QtGui import QPixmap  # noqa: E402
from PyQt6.QtWidgets import QApplication, QDialog  # noqa: E402

from dopeiptv.core import nerd  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def settings(tmp_path):
    s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    yield s
    nerd.install(None)


def _shell():
    from dopeiptv.ui.settings_ui import SettingsPage, SettingsShell, page_icon
    shell = SettingsShell("Search", "none")
    blank = lambda k, sz, c: QPixmap(sz, sz)  # noqa: E731
    general = shell.add_page(SettingsPage("general", "General", ""), page_icon("gear", blank))
    general.card("x").row("Language")
    page = shell.add_page(SettingsPage("nerd", "Nerd", ""), page_icon("nerd", blank))
    return shell, page


def _shown(shell, key):
    return not shell._items[key].isHidden()


def test_playlist_actions_wrap_below_full_width_explanation(app, settings):
    from PyQt6.QtWidgets import QPushButton

    from dopeiptv.i18n import tr
    from dopeiptv.ui import nerd_settings

    shell, page = _shell()
    nerd_settings.build(page, settings, QDialog())
    button = next(b for b in page.findChildren(QPushButton)
                  if b.text() == tr("nerd_share_copy_m3u"))
    actions = button.parentWidget()
    row = actions.parentWidget()
    buttons = actions.findChildren(QPushButton)
    assert len(buttons) == 3 and row.below is actions
    row.setParent(None)
    try:
        row.show()
        for width in (640, 310, 750):
            row.resize(width, row.heightForWidth(width))
            app.processEvents()
            assert row.hint_label.width() == row.width()
            assert row.hint_label.geometry().bottom() < actions.y()
            assert all(actions.rect().contains(b.geometry()) for b in buttons)
            assert all(b.width() >= b.sizeHint().width() for b in buttons)
            assert all(not a.geometry().intersects(b.geometry())
                       for i, a in enumerate(buttons) for b in buttons[i + 1:])
    finally:
        row.close()
        shell.close()


def test_nerd_is_a_category_whose_switch_shows_the_rest(app, settings):
    from dopeiptv.ui import nerd_settings
    shell, page = _shell()
    nerd_settings.build(page, settings, QDialog())
    shell.arrange([("System", ["general", "nerd"])])
    shell.show_page("nerd")
    assert _shown(shell, "nerd")                      # always in the sidebar
    switch_card, network = page.cards[0], page.cards[2]
    assert not switch_card.isHidden() and network.isHidden()
    # Off: a search does not reach what the switch keeps...
    shell.search.setText("referer")
    assert not _shown(shell, "nerd")
    # ...but one for what it holds finds the switch, which says so.
    shell.search.setText("proxy")
    assert _shown(shell, "nerd") and not switch_card.isHidden() and network.isHidden()
    shell.search.setText("")
    from dopeiptv.ui.settings_ui import ToggleSwitch
    sw = switch_card.findChildren(ToggleSwitch)[0]
    sw.setChecked(True)
    assert not network.isHidden()
    shell.search.setText("proxy")
    assert _shown(shell, "nerd") and not _shown(shell, "general")


def test_what_the_player_cannot_do_is_off_locked_and_kept(app, settings, monkeypatch):
    from dopeiptv.ui import nerd_settings
    from dopeiptv.ui.settings_ui import Chip
    monkeypatch.setattr(nerd_settings, "lacks", lambda option: True)
    settings.setValue("nerd_spdif", "ac3")
    _shell_, page = _shell()
    commit = nerd_settings.build(page, settings, QDialog())
    assert not any(c.isChecked() or c.isEnabled() for c in page.findChildren(Chip) if c.text() == "AC3")
    stored = {}
    commit(lambda k, v: stored.__setitem__(k, v))
    assert "nerd_spdif" not in stored and settings.value("nerd_spdif") == "ac3"


def test_the_page_stores_what_its_controls_say(app, settings, monkeypatch):
    from dopeiptv.ui import nerd_settings
    monkeypatch.setattr(nerd_settings, "lacks", lambda option: False)
    from dopeiptv.ui.settings_ui import Chip
    shell, page = _shell()
    d = QDialog()
    commit = nerd_settings.build(page, settings, d)
    from PyQt6.QtWidgets import QComboBox, QLineEdit
    combos = page.findChildren(QComboBox)
    ua = next(c for c in combos if c.findData("tivimate") >= 0)
    ua.setCurrentIndex(ua.findData("tivimate"))
    for chip in page.findChildren(Chip):
        chip.setChecked(chip.text() in ("AC3", "TrueHD"))
    proxy = next(e for e in page.findChildren(QLineEdit) if e.placeholderText().startswith("http://192.168.1.1"))
    proxy.setText("http://10.0.0.1:3128")
    stored = {}
    commit(lambda k, v: stored.__setitem__(k, v))
    assert stored["nerd_user_agent"] == "tivimate"
    assert stored["nerd_spdif"] == "ac3,truehd"
    assert stored["nerd_proxy"] == "http://10.0.0.1:3128"
    # What is replaced by the player's own settings stays stored: "Fetch my old mpv options" reads it.
    assert "nerd_mpv_options" not in stored
    # What was left as shown is not written (an untouched page writes nothing).
    assert "nerd_net_timeout" not in stored and "nerd_ip_family" not in stored


def test_a_custom_user_agent_is_kept_as_typed(app, settings):
    from dopeiptv.ui import nerd_settings
    settings.setValue("nerd_user_agent", "MyBox/2.0")
    shell, page = _shell()
    commit = nerd_settings.build(page, settings, QDialog())
    stored = {}
    commit(lambda k, v: stored.__setitem__(k, v))
    # Untouched, nothing is written over it - never "custom" or a preset.
    assert stored.get("nerd_user_agent", "MyBox/2.0") == "MyBox/2.0"
    from PyQt6.QtWidgets import QLineEdit
    assert any(e.text() == "MyBox/2.0" for e in page.findChildren(QLineEdit))


def test_an_untouched_page_writes_nothing(app, settings):
    from dopeiptv.ui import nerd_settings
    shell, page = _shell()
    commit = nerd_settings.build(page, settings, QDialog())
    stored = {}
    commit(lambda k, v: stored.__setitem__(k, v))
    assert stored == {}


def test_a_sources_own_options_only_where_they_differ(app):
    from dopeiptv.ui.source_nerd import SourceNerdPanel
    p = SourceNerdPanel("enigma2", {"stream_port": "17999", "keep_me": "x"})
    assert p.port.value() == 17999
    assert p.values() == {"stream_port": "17999", "keep_me": "x"}
    p.switches["picons"].setChecked(False)
    p.ua.setCurrentIndex(p.ua.findData("kodi"))
    p.proxy.setCurrentIndex(p.proxy.findData("direct"))
    assert p.values() == {"stream_port": "17999", "keep_me": "x", "picons": False,
                          "user_agent": "kodi", "proxy": "direct"}
    p.port.setValue(8001)
    assert "stream_port" not in p.values()
    # Another kind: its own rows, the box's left behind.
    p.set_kind("hdhomerun")
    p.transcode.setCurrentIndex(p.transcode.findData("mobile"))
    v = p.values()
    assert v["transcode"] == "mobile" and "picons" not in v and "stream_port" not in v
    p.set_kind("tvheadend")
    p.profile.setEditText("my-profile")
    assert p.values()["profile"] == "my-profile"


def test_the_add_dialog_leaves_a_sources_nerd_options_to_its_page(app, settings):
    """The quick Add form has no Nerd options (the source's page, which
    opens once it is added, has them); what a source came with rides
    along. The page itself: tests/test_source_page.py."""
    from dopeiptv.ui.dialogs import PlaylistDialog
    settings.setValue("nerd_enabled", "true")
    nerd.install(settings)
    d = PlaylistDialog(prefill={"name": "Vu", "kind": "enigma2", "server": "http://10.0.0.2",
                                "options": {"stream_port": "17999"}})
    assert d.nerd_panel is None and d.values()["options"] == {"stream_port": "17999"}


def _welcome(settings):
    from PyQt6.QtWidgets import QMainWindow

    from dopeiptv.ui.welcome import WelcomeOverlay
    got = {}
    win = QMainWindow()
    got["_win"] = win          # kept: Qt deletes the overlay with its window
    ov = WelcomeOverlay(win, settings=settings,
                        on_connect=lambda *a: got.update(args=a), on_explore=lambda: None,
                        on_language_change=lambda c: None, on_demo=lambda: None)
    return ov, got


def _kinds(ov):
    return [ov._conn_kind.itemData(i) for i in range(ov._conn_kind.count())]


def test_welcome_offers_nerd_quietly_and_boxes_to_everyone(app, settings):
    """A box at home is one of the guide's four answers for everyone (as
    the source dialog offers boxes); Nerd, offered quietly on the first
    page, adds its presets to that form and nothing else."""
    ov, got = _welcome(settings)
    assert ov._w_nerd.text() == "🤓 Nerd? Show advanced options"
    ov._cards["box"].click()
    assert {"enigma2", "tvheadend", "hdhomerun", "satip"} <= set(_kinds(ov))
    page = ov._stack.currentWidget()
    assert not ov._presets.isVisibleTo(page)
    ov._toggle_nerd()
    assert settings.value("nerd_enabled") == "true" and nerd.current().on
    assert ov._w_nerd.text().startswith("🤓 Nerd on")
    assert ov._presets.isVisibleTo(page) and not ov._finder.row.isHidden()
    ov._set_kind("enigma2")
    ov._server.setText("http://192.168.1.10")
    ov._do_connect()
    assert got["args"][:4] == ("http://192.168.1.10", "", "", "enigma2")
    # Off again: the presets go, the box kinds stay.
    ov._toggle_nerd()
    assert "enigma2" in _kinds(ov) and not ov._presets.isVisibleTo(page)
    assert settings.value("nerd_enabled") == "false"


def test_welcome_is_no_taller_with_nerd_on(app, settings):
    """The guide's form with Nerd on holds its presets under Find on my
    network, nothing more: a box's form one quiet link taller, every other
    form as it was (the source's own Nerd options live in the source dialog
    only)."""
    def height(kind):
        ov, got = _welcome(settings)
        got["_win"].resize(1100, 640)
        got["_win"].show()
        ov._set_kind(kind)
        ov._stack.setCurrentIndex(2)
        assert ov._conn_kind.currentData() == kind, kind
        ov._fit_card(2)
        h = ov._card.sizeHint().height()
        got["_win"].close()
        return h
    kinds = ("xtream", "m3u", "jellyfin", "enigma2", "tvheadend", "hdhomerun")
    # A first window can measure a few pixels apart from a later one (CI
    # saw 504 then 486): each measured twice, the taller kept.
    plain = {k: max(height(k), height(k)) for k in kinds}
    settings.setValue("nerd_enabled", "true")
    nerd.install(settings)
    for kind in kinds:
        more = height(kind) - plain[kind]
        assert more <= (40 if kind in ("enigma2", "tvheadend", "hdhomerun") else 0), (kind, more)


def test_diagnostics_never_carry_a_secret(app, settings):
    from dopeiptv.ui.nerd_settings import diagnostics
    settings.setValue("nerd_enabled", "true")
    settings.setValue("nerd_proxy", "http://user:hunter2@10.0.0.1:3128")
    settings.setValue("nerd_headers", "X-Token: s3cr3t-token")
    settings.setValue("nerd_spdif", "ac3")
    text = diagnostics(settings)
    assert "hunter2" not in text and "s3cr3t" not in text and "10.0.0.1" not in text
    assert "nerd_proxy = (set)" in text and "nerd_spdif = ac3" in text and "Nerd: on" in text


def test_check_now_keeps_the_focus(app, settings):
    """Pressing Check now (VPN) used to disable it while it looked - and a
    focused widget that is disabled hands the focus to the next field, the
    picon folder below, which lit up as if clicked."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QPushButton

    from dopeiptv.i18n import tr
    from dopeiptv.ui import nerd_settings
    settings.setValue("nerd_enabled", "true")
    nerd.install(settings)
    shell, page = _shell()
    nerd_settings.build(page, settings, QDialog())
    shell.arrange([("System", ["general", "nerd"])])
    shell.show_page("nerd")
    shell.resize(900, 700)
    shell.show()
    QTest.qWait(400)                      # the first check, at opening
    btn = next(b for b in shell.findChildren(QPushButton) if b.text() == tr("nerd_vpn_check"))
    btn.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    btn.setFocus()
    QTest.mouseClick(btn, Qt.MouseButton.LeftButton)
    QTest.qWait(30)
    assert QApplication.focusWidget() is btn
    QTest.qWait(400)
    assert QApplication.focusWidget() is btn and btn.isEnabled()
    shell.close()


def test_a_check_that_ends_after_settings_closed_does_nothing(app):
    """Test pressed, Settings closed before the answer: the line is gone
    when the check ends. Touching it then ended the whole app (an exception
    in a Qt slot aborts); now the late answer is dropped."""
    import time

    from PyQt6 import sip
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QWidget

    from dopeiptv.core.nerd_check import OK, Check
    from dopeiptv.ui.nerd_check_line import CheckLine

    def slow() -> Check:
        time.sleep(0.4)
        return Check(OK, "nerd_ck_udpxy_ok", {"ms": 1})
    holder = QWidget()
    line = CheckLine(lambda: slow, "udpxy", test=True, parent=holder)
    line.run(explicit=True)
    holder.deleteLater()
    QTest.qWait(50)
    assert sip.isdeleted(line)
    QTest.qWait(700)                      # the answer arrives: nothing happens


def test_a_check_line_says_what_it_found(app):
    """A check's answer, in words and with its details a click away."""
    from PyQt6.QtTest import QTest

    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QWidget

    from dopeiptv.core.nerd_check import FAIL, Check
    from dopeiptv.ui.nerd_check_line import CheckLine
    # In its row: made on its own, it waits for the row to show it (shown
    # by itself it was a window of its own for a moment).
    holder = QWidget()
    line = CheckLine(lambda: (lambda: Check(FAIL, "nerd_ck_denied", {"code": 403}, "GET http://h/\\nResult: HTTP 403")),
                     "Your source", test=True, parent=holder)
    assert line.text.text() == "Not tested yet." and not line.isHidden()
    alone = CheckLine(lambda: None, "Your source", test=True)
    assert not alone.isWindow() or not alone.isVisible()
    assert not alone.testAttribute(Qt.WidgetAttribute.WA_WState_ExplicitShowHide)
    line.run()
    for _ in range(50):
        QTest.qWait(20)
        if line.result is not None:
            break
    assert line.result.state == FAIL and "HTTP 403" in line.text.text()
    assert line.glyph.text() == "✗" and not line.details.isHidden()


def test_the_problem_window_can_be_selected_and_copied(app):
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QGuiApplication

    from dopeiptv.ui.dialogs import ProblemDialog
    d = ProblemDialog(None, "The proxy does not work", "The proxy does not answer.",
                      "GET http://h/\\nError: ProxyError: Cannot connect to proxy")
    flags = d.details.textInteractionFlags()
    assert flags & Qt.TextInteractionFlag.TextSelectableByMouse
    assert d.details.isReadOnly() and "ProxyError" in d.details.toPlainText()
    d.copy_btn.click()
    copied = QGuiApplication.clipboard().text()
    assert "The proxy does not work" in copied and "ProxyError" in copied
    assert d.copied.text().endswith("Copied")


def test_the_nerd_page_lists_its_parts_and_what_is_changed(app, settings):
    """Under the switch, Nerd's pages as a list: each opens its page, says
    what is changed on it, and has the way back above its title."""
    from PyQt6.QtCore import QPointF, Qt
    from PyQt6.QtGui import QMouseEvent
    from PyQt6.QtWidgets import QLineEdit

    from dopeiptv.i18n import tr
    from dopeiptv.ui import nerd_settings
    from dopeiptv.ui.settings_ui import SettingsPage, ToggleSwitch
    settings.setValue("nerd_enabled", "true")
    settings.setValue("nerd_rec_template", "{channel}/{title}")
    nerd.install(settings)
    page = SettingsPage("nerd", "Nerd", "")
    blank = lambda k, sz, c: QPixmap(sz, sz)  # noqa: E731
    pages = {}
    for key, kind in (("net", "network"), ("boxes", "box"), ("player", "knobs"),
                      ("serve", "remote"), ("diag", "pulse")):
        sp = SettingsPage(f"nerd_{key}", key.title(), f"About {key}")
        sp.icon_kind, sp.icon_base = kind, blank
        pages[key] = sp
    opened = []
    nerd_settings.build(page, settings, QDialog(), boxes=[{"id": "b", "name": "Vu+", "kind": "enigma2"}],
                        pages=pages, open_page=opened.append)
    rows = page.findChildren(nerd_settings._PartRow)
    assert [r.accessibleName() for r in rows] == ["Net", "Boxes", "Player", "Serve", "Diag"]
    summary = {r.accessibleName(): r.summary.text() for r in rows}
    assert summary["Serve"] == tr("nerd_part_changed", n=1)         # the template, stored
    assert summary["Net"] == tr("nerd_part_untouched")
    assert summary["Boxes"] == tr("nerd_part_boxes", n=1)
    # Parts that share a page are on it: the channel lists with the boxes,
    # what follows a recording with the automation, stream health with the
    # diagnostics.
    from PyQt6.QtWidgets import QLabel
    def titles(key):
        return [lb.text() for lb in pages[key].findChildren(QLabel) if lb.objectName() == "SettingsCardTitle"]
    assert tr("nerd_card_picons") in titles("boxes") and tr("nerd_card_chno") in titles("boxes")
    assert tr("nerd_card_rec_after") in titles("serve")
    assert tr("nerd_card_health") in titles("diag") and tr("nerd_card_view") in titles("diag")
    assert not [c for c in page.cards if c.property("_title") is not None
                and c.property("_title").text() in (tr("nerd_card_view"), tr("nerd_card_diag"))]
    # A change on a page shows the next time the list is looked at.
    proxy = next(e for e in pages["net"].findChildren(QLineEdit)
                 if e.placeholderText().startswith("http://192.168.1.1"))
    proxy.setText("http://10.0.0.1:3128")
    page.show()
    app.processEvents()
    assert next(r for r in rows if r.accessibleName() == "Net").summary.text() == tr("nerd_part_changed", n=1)
    remote = next(sw for sw in pages["serve"].findChildren(ToggleSwitch) if sw.accessibleName() == tr("nerd_remote"))
    remote.setChecked(True)
    page.hide()
    page.show()
    app.processEvents()
    assert next(r for r in rows if r.accessibleName() == "Serve").summary.text() == tr("nerd_part_on", port=3673)
    # A click, or Enter, opens the page; its crumb leads back.
    row = rows[2]
    pos = QPointF(row.rect().center())
    for kind in (QMouseEvent.Type.MouseButtonPress, QMouseEvent.Type.MouseButtonRelease):
        row.event(QMouseEvent(kind, pos, pos, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                              Qt.KeyboardModifier.NoModifier))
    assert opened == ["nerd_player"]
    from PyQt6.QtTest import QTest
    QTest.keyClick(rows[4], Qt.Key.Key_Return)
    assert opened == ["nerd_player", "nerd_diag"]
    pages["player"].crumb.click()
    assert opened[-1] == "nerd"
    # Off: the list goes with the rest of what Nerd holds.
    switch = next(sw for sw in page.findChildren(ToggleSwitch) if sw.accessibleName() == tr("nerd_switch"))
    switch.setChecked(False)
    assert all(not r.isVisibleTo(page) for r in rows)
    page.hide()


def test_the_picture_on_its_own_thread_is_nerd_players_and_holds_without_nerd(app, settings, monkeypatch):
    """Draw the picture on its own thread: on Nerd > Player (Picture & sound
    held it up to 1.7.1), stored only once switched, and a choice made holds
    with Nerd off - core/video_mode reads it whatever Nerd says, so a way
    out once taken stays taken."""
    from dopeiptv.core import video_mode
    from dopeiptv.i18n import tr
    from dopeiptv.ui import nerd_settings
    from dopeiptv.ui.settings_ui import SettingsPage, ToggleSwitch
    monkeypatch.delenv(video_mode.ENV, raising=False)
    page = SettingsPage("nerd", "Nerd", "")
    blank = lambda k, sz, c: QPixmap(sz, sz)  # noqa: E731
    pages = {}
    for key in ("net", "boxes", "player", "serve", "diag"):
        sp = SettingsPage(f"nerd_{key}", key.title(), "")
        sp.icon_kind, sp.icon_base = "knobs", blank
        pages[key] = sp
    commit = nerd_settings.build(page, settings, QDialog(), pages=pages, open_page=lambda k: None)
    sw = [s for p in pages.values() for s in p.findChildren(ToggleSwitch)
          if s.accessibleName() == tr("setting_video_thread")]
    assert len(sw) == 1 and sw[0] in pages["player"].findChildren(ToggleSwitch)
    assert sw[0].isChecked() == video_mode.default_on_here()
    stored: dict = {}
    commit(lambda k, v: stored.__setitem__(k, v))
    assert video_mode.SETTING not in stored            # untouched: the default stays this copy's
    sw[0].setChecked(False)
    commit(lambda k, v: stored.__setitem__(k, v))
    assert stored[video_mode.SETTING] == "false"
    settings.setValue(video_mode.SETTING, "false")
    settings.setValue("nerd_enabled", "false")
    assert video_mode.wanted(settings) == (False, "switched off in Settings")


def test_picture_and_sound_leaves_the_own_thread_to_nerd():
    import inspect

    from dopeiptv.ui import set_watch
    src = inspect.getsource(set_watch.build_audio)
    assert "video_mode.SETTING" not in src and "c.toggle(\n        tr(\"setting_video_thread\")" not in src
    assert 'tr("setting_video_thread")' in src           # named in the link row to Nerd > Player


def test_diagnostics_say_where_the_memory_goes(app, settings):
    from dopeiptv.ui import nerd_settings
    text = nerd_settings.diagnostics(settings)
    assert "\nMemory:\n" in text
    tail = text[text.index("Memory:"):]
    if __import__("sys").platform.startswith("linux"):
        assert "resident:" in tail and "largest:" in tail
    assert "/home/" not in tail and "/usr/" not in tail     # names, never paths
