"""Add another computer in the window (ui/sync_pair_dialog.py, ui/mw_sync.py):
one computer shows a short code, another joins with it, the window says how
it went - through stand-ins for dopeiptv.org's /sync/ and /sync/pair/ on
127.0.0.1, no real network."""
from __future__ import annotations

import time

import pytest

from dopeiptv.core import build_check, sync, sync_pair
from dopeiptv.i18n import tr
from tests.test_sync import Site, _settle, _shown_rows, _window
from tests.test_sync_pair import PairSite


@pytest.fixture(autouse=True)
def _no_proxy(monkeypatch):
    for var in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(sync, "ENDPOINT", "http://127.0.0.1:9/never/")
    monkeypatch.setattr(sync_pair, "ENDPOINT", "http://127.0.0.1:9/never/")


_APP: list = []


@pytest.fixture
def qapp():
    from PyQt6.QtWidgets import QApplication
    if not _APP:
        _APP.append(QApplication.instance() or QApplication([]))
    return _APP[0]


@pytest.fixture
def sites():
    s, p = Site(), PairSite()
    yield s, p
    s.close()
    p.close()


def _win(tmp_path, name, sites):
    site, pair = sites
    w = _window(tmp_path, name, site)
    w._sync_pair_endpoint = lambda: pair.url
    return w


def _until(cond, secs=15.0) -> bool:
    from PyQt6.QtWidgets import QApplication

    from dopeiptv.ui.sync_pair_dialog import _pool
    end = time.monotonic() + secs
    while time.monotonic() < end:
        QApplication.processEvents()
        if cond():
            return True
        _pool().waitForDone(50)
        time.sleep(0.01)
    return False


def _dialog(w):
    from PyQt6.QtWidgets import QWidget

    from dopeiptv.ui.sync_pair_dialog import PairDialog
    parent = QWidget()
    dlg = PairDialog(parent, sync.code_of(w.settings), w._sync_pair_endpoint())
    dlg._keep = parent
    return dlg


def test_one_computer_shows_a_code_and_another_joins_with_it(tmp_path, sites, qapp):
    a = _win(tmp_path, "a", sites)
    b = _win(tmp_path, "b", sites)
    a.settings.setValue("theme", "nord")
    a._sync_start_here()
    assert _settle(a) and a._sync_status[0] == "ok"
    dlg = _dialog(a)
    assert dlg.phase() == "making" and dlg.status.text() == tr("sync_pair_making")
    assert _until(lambda: dlg.phase() == "waiting")
    code = dlg.offer().code
    assert dlg.code.text() == code and sync_pair.parse_code(code) == code
    assert not dlg.copy.isHidden() and dlg.again.isHidden()
    from dopeiptv.ui.sync_pair_dialog import clock
    assert dlg.left.text() in {tr("sync_pair_left", time=clock(n)) for n in range(590, 601)}
    said: list[str] = []
    assert b._sync_join_pair(code.lower().replace("-", " "), said.append)
    assert _until(lambda: said == [""]) and _settle(b)
    # The same sync code, the same copy at the site: the other computer's settings.
    assert b.settings.value(sync.K_CODE) == a.settings.value(sync.K_CODE)
    assert b._sync_status[0] == "ok" and b.settings.value("theme") == "nord"
    assert len(sites[0].slots) == 1
    # The first computer sees that it was taken.
    assert _until(lambda: dlg.phase() == "taken", 20)
    assert dlg.status.text() == tr("sync_pair_done") and dlg.copy.isHidden()
    dlg.accept()
    for w in (a, b):
        w._sync_forget()
        w._sync_pool.waitForDone(2000)


def test_the_window_closed_before_takes_the_code_back(tmp_path, sites, qapp):
    a = _win(tmp_path, "a", sites)
    a._sync_start_here()
    assert _settle(a)
    dlg = _dialog(a)
    assert _until(lambda: dlg.phase() == "waiting")
    assert len(sites[1].pairs) == 1
    dlg.reject()
    assert _until(lambda: not sites[1].pairs)
    b = _win(tmp_path, "b", sites)
    said: list[str] = []
    b._sync_join_pair(dlg.offer().code, said.append)
    assert _until(lambda: said == ["pair"]) and not b._sync_on()
    a._sync_forget()
    a._sync_pool.waitForDone(2000)


def test_a_code_that_ran_out_offers_a_new_one(tmp_path, sites, qapp):
    a = _win(tmp_path, "a", sites)
    a._sync_start_here()
    assert _settle(a)
    dlg = _dialog(a)
    assert _until(lambda: dlg.phase() == "waiting")
    first = dlg.offer().code
    dlg.offer().until = time.monotonic() - 1
    dlg._on_tick()
    assert dlg.phase() == "gone" and dlg.status.text() == tr("sync_pair_gone")
    assert not dlg.again.isHidden() and dlg.code.isHidden()
    dlg.again.click()
    assert _until(lambda: dlg.phase() == "waiting") and dlg.offer().code != first
    dlg.reject()
    a._sync_forget()
    a._sync_pool.waitForDone(2000)


def test_a_wrong_code_says_why_and_leaves_sync_off(tmp_path, sites, qapp):
    from dopeiptv.ui.mw_sync import pair_why
    b = _win(tmp_path, "b", sites)
    said: list[str] = []
    assert not b._sync_join_pair("not a code", said.append)
    assert b._sync_join_pair(sync_pair.new_code(), said.append)
    assert _until(lambda: said == ["pair"])
    assert not b._sync_on() and pair_why("pair") == tr("sync_err_pair")
    assert pair_why("net") == tr("sync_pair_net")
    assert pair_why("modified") == build_check.notice("sync")


def test_a_code_given_up_on_is_not_used(tmp_path, sites, qapp):
    a = _win(tmp_path, "a", sites)
    a._sync_start_here()
    assert _settle(a)
    made = sync_pair.offer(sync.code_of(a.settings), sites[1].url)
    b = _win(tmp_path, "b", sites)
    said: list[str] = []
    b._sync_join_pair(made.code, said.append)
    b._sync_pair_drop()                 # the guide's Back while it fetched
    b._sync_pool.waitForDone(20_000)
    _until(lambda: False, 0.3)
    assert said == [] and not b._sync_on()
    a._sync_forget()
    a._sync_pool.waitForDone(2000)


def test_another_way_into_sync_meanwhile_wins_over_a_code_on_its_way(tmp_path, sites, qapp):
    """Start on this computer - or New code, the long code, Stop - while a
    short code's package is still being fetched: its answer, when it comes,
    is not used, and the sync begun here stays as it is."""
    a = _win(tmp_path, "a", sites)
    a._sync_start_here()
    assert _settle(a)
    for way in ("start", "forget"):
        made = sync_pair.offer(sync.code_of(a.settings), sites[1].url)
        b = _win(tmp_path, f"b-{way}", sites)
        said: list[str] = []
        assert b._sync_join_pair(made.code, said.append)
        if way == "start":
            b._sync_start_here()
            own = b.settings.value(sync.K_CODE)
            assert own and own != a.settings.value(sync.K_CODE)
        else:
            b._sync_forget()
        b._sync_pool.waitForDone(20_000)
        _until(lambda: False, 0.3)
        assert said == []
        if way == "start":
            assert _settle(b) and b.settings.value(sync.K_CODE) == own
        else:
            assert not b._sync_on()
        b._sync_forget()
        b._sync_pool.waitForDone(2000)
    a._sync_forget()
    a._sync_pool.waitForDone(2000)


def test_a_modified_build_shows_why_and_makes_nothing(tmp_path, sites, qapp, monkeypatch):
    a = _win(tmp_path, "a", sites)
    a.settings.setValue(sync.K_CODE, sync.new_code())
    monkeypatch.setattr(build_check, "allowed", lambda: False)
    dlg = _dialog(a)
    assert _until(lambda: dlg.phase() == "failed")
    assert dlg.error.text() == build_check.notice("sync") and not dlg.again.isHidden()
    assert sites[1].seen == []
    dlg.reject()


def test_the_settings_card_offers_it_while_on_and_its_join_takes_a_short_code(
        tmp_path, sites, qapp, monkeypatch):
    from PyQt6.QtWidgets import QDialog

    from dopeiptv.ui import message_box
    from dopeiptv.ui.mw_sync import _SyncCard
    from dopeiptv.ui.settings_ui import SettingsPage

    a = _win(tmp_path, "a", sites)
    dlg = QDialog()
    card = SettingsPage("sync", "Sync").card("Sync")
    ui = _SyncCard(a, card, dlg)
    assert tr("sync_pair_row") not in _shown_rows(card)          # off: nothing to add
    ui.start()
    assert _settle(a)
    assert tr("sync_pair_row") in _shown_rows(card)
    made = sync_pair.offer(sync.code_of(a.settings), sites[1].url)

    b = _win(tmp_path, "b", sites)
    card_b = SettingsPage("sync", "Sync").card("Sync")
    dlg_b = QDialog()
    ui_b = _SyncCard(b, card_b, dlg_b)
    monkeypatch.setattr(message_box, "get_text", lambda *a, **k: (made.code, True))
    warned: list[str] = []
    monkeypatch.setattr(message_box, "warning", lambda _p, _t, text: warned.append(text))
    ui_b.join()
    assert _until(lambda: b._sync_on()) and _settle(b)
    assert warned == [] and b.settings.value(sync.K_CODE) == a.settings.value(sync.K_CODE)
    for w in (a, b):
        w._sync_forget()
        w._sync_pool.waitForDone(2000)
    dlg.deleteLater()
    dlg_b.deleteLater()


def _card(w):
    from PyQt6.QtWidgets import QDialog

    from dopeiptv.ui.mw_sync import _SyncCard
    from dopeiptv.ui.settings_ui import SettingsPage
    dlg = QDialog()
    dlg._card = SettingsPage("sync", "Sync").card("Sync")
    return dlg, _SyncCard(w, dlg._card, dlg)


def _asked(monkeypatch, answer):
    """The question answered *answer*; the texts asked, and a PairDialog that
    does not block, kept in the second list."""
    from dopeiptv.ui import message_box, sync_pair_dialog
    asked: list[str] = []
    shown: list = []
    monkeypatch.setattr(message_box, "choose",
                        lambda _p, _t, text, *_a, **_k: asked.append(text) or answer)
    monkeypatch.setattr(sync_pair_dialog.PairDialog, "exec", lambda self: shown.append(self))
    return asked, shown


SOURCE = {"id": "a1b2c3d4", "name": "Example", "kind": "xtream",
          "server": "http://example.invalid", "username": "user", "password": "secret"}


def test_the_playlists_go_along_when_asked_for_and_are_there_before_the_code(
        tmp_path, sites, qapp, monkeypatch):
    a = _win(tmp_path, "a", sites)
    a.playlist_store.add(dict(SOURCE))
    a._sync_start_here()
    assert _settle(a)
    dlg, ui = _card(a)
    asked, shown = _asked(monkeypatch, 1)
    ui.add_computer()
    assert asked == [tr("sync_pair_ask")] and "sources" in sync.chosen(a.settings)
    pair = shown[0]
    assert pair.phase() == "making" and pair.status.text() == tr("sync_pair_first")
    assert not sites[1].pairs                       # no code before they are there
    assert _until(lambda: pair.phase() == "waiting")
    raw = sync.code_of(a.settings)
    slot, key = sync.derive(raw)
    _version, blob = sync.Remote.of(raw, sites[0].url).get()
    assert [v["name"] for v in sync.live(sync.unseal(key, blob), "sources").values()
            if isinstance(v, dict)] == ["Example"]
    assert pair.without.isHidden()
    pair.reject()
    # They sync already: nothing to ask the next time.
    ui.add_computer()
    assert len(asked) == 1 and len(shown) == 2
    shown[1].reject()
    a._sync_forget()
    a._sync_pool.waitForDone(2000)
    dlg.deleteLater()


def test_the_playlists_left_out_stay_here_and_the_window_says_so(
        tmp_path, sites, qapp, monkeypatch):
    a = _win(tmp_path, "a", sites)
    a._sync_start_here()
    assert _settle(a)
    dlg, ui = _card(a)
    asked, shown = _asked(monkeypatch, 0)
    ui.add_computer()                               # no playlist here: nothing to ask
    assert asked == [] and shown[0].without.isHidden()
    shown[0].reject()
    a.playlist_store.add(dict(SOURCE))
    ui.add_computer()
    assert len(asked) == 1 and "sources" not in sync.chosen(a.settings)
    assert not shown[1].without.isHidden()
    assert shown[1].without.text() == tr("sync_pair_without")
    assert _until(lambda: shown[1].phase() == "waiting")
    shown[1].reject()
    _asked(monkeypatch, None)                       # Escape: no code, nothing turned on
    ui.add_computer()
    assert len(shown) == 2 and "sources" not in sync.chosen(a.settings)
    a._sync_forget()
    a._sync_pool.waitForDone(2000)
    dlg.deleteLater()


def test_no_code_while_the_playlists_could_not_be_sent(tmp_path, sites, qapp, monkeypatch):
    a = _win(tmp_path, "a", sites)
    a.playlist_store.add(dict(SOURCE))
    a._sync_start_here()
    assert _settle(a)
    dlg, ui = _card(a)
    _asked_, shown = _asked(monkeypatch, 1)
    there, a._sync_endpoint = a._sync_endpoint, "http://127.0.0.1:9/gone/"
    a._sync_pair_endpoint = lambda: sites[1].url
    ui.add_computer()
    pair = shown[0]
    assert _until(lambda: pair.phase() == "failed") and not sites[1].pairs
    assert pair.error.text() == tr("sync_pair_net") and not pair.again.isHidden()
    a._sync_endpoint = there
    pair.again.click()
    assert _until(lambda: pair.phase() == "waiting")
    pair.reject()
    a._sync_forget()
    a._sync_pool.waitForDone(2000)
    dlg.deleteLater()
