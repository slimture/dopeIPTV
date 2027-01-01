"""The Home server page's parts of 2.0 (ui/home_tiles.py, ui/home_connect.py,
ui/set_home_run.py's choice and head): tiles in even columns that wrap and
mirror, the windows to connect a device - a pairing code ended as its
window closes, a web browser let in from one window, a login that turns the
Xtream output on first and is not kept once shown, Plex and Jellyfin's
addresses with the token never on screen - and which way in the page offers
as things stand."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QRect, Qt
from PyQt6.QtWidgets import QApplication, QLabel, QPushButton

from dopeiptv import i18n


@pytest.fixture(scope="module")
def app():
    a = QApplication.instance() or QApplication([])
    i18n.set_language("en")
    return a


@pytest.fixture(autouse=True)
def _at_once(monkeypatch):
    """The work a window hands to the pool done at once."""
    from dopeiptv.ui import home_connect

    def run(_pool, fn, done, failed=None, *args):
        try:
            got = fn(*args)
        except Exception as e:  # noqa: BLE001 - as the pool says it
            if failed is not None:
                failed(str(e))
            return
        done(got)
    monkeypatch.setattr(home_connect, "run_async", run)


# -- the tiles -----------------------------------------------------------------------------

def _row(n=3):
    from dopeiptv.ui.home_tiles import Tile, TileRow
    tiles = [Tile("play", f"Title {i}", "Some words under it.", "Go") for i in range(n)]
    return TileRow(tiles), tiles


def test_tiles_take_even_columns_as_many_as_fit_and_wrap(app):
    from dopeiptv.ui.home_tiles import GAP, TILE_MIN
    row, tiles = _row()
    lay = row.layout()
    assert lay.columns(3 * TILE_MIN + 2 * GAP) == 3
    assert lay.columns(2 * TILE_MIN + GAP) == 2
    assert lay.columns(TILE_MIN) == 1 and lay.columns(10) == 1
    assert lay.columns(5000) == 3, "never more columns than tiles"
    row.setGeometry(QRect(0, 0, 900, 400))
    lay.setGeometry(QRect(0, 0, 900, lay.heightForWidth(900)))
    widths = {t.geometry().width() for t in tiles}
    tops = {t.geometry().top() for t in tiles}
    assert len(widths) == 1 and len(tops) == 1, "one row, even columns"
    assert lay.heightForWidth(TILE_MIN) > lay.heightForWidth(900), "narrow: one under another"
    row.show_tile(tiles[1], False)
    assert lay.columns(900) == 2, "a hidden tile takes no column"
    row.show_tile(tiles[1], True)
    assert lay.columns(900) == 3


def test_four_tiles_go_two_by_two_never_three_and_one(app):
    from dopeiptv.ui.home_tiles import GAP, TILE_MIN
    row, tiles = _row(4)
    lay = row.layout()
    assert lay.columns(3 * TILE_MIN + 2 * GAP) == 2, "two by two, not three and one alone"
    assert lay.columns(4 * TILE_MIN + 3 * GAP) == 4
    assert lay.columns(2 * TILE_MIN + GAP) == 2
    row.show_tile(tiles[3], False)
    assert lay.columns(3 * TILE_MIN + 2 * GAP) == 3, "three shown: one row"


def test_tiles_mirror_right_to_left(app):
    row, tiles = _row(2)
    row.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    lay = row.layout()
    lay.setGeometry(QRect(0, 0, 600, lay.heightForWidth(600)))
    assert tiles[0].geometry().left() > tiles[1].geometry().left()


def test_a_tile_is_named_for_a_screen_reader(app):
    from dopeiptv.ui.home_tiles import Tile
    t = Tile("tv", "Other IPTV apps", "TiviMate, Smarters, VLC.", "Make a login", primary=True)
    assert t.button.accessibleName() == "Make a login"
    assert "Other IPTV apps" in t.button.accessibleDescription()
    assert t.button.objectName() == "Primary"


# -- addresses on screen -------------------------------------------------------------------

@pytest.mark.parametrize("given, shown", [
    ("http://192.168.1.5:5004/t/s3cr3t", "http://192.168.1.5:5004/t/…"),
    ("http://192.168.1.5:5004/t/s3cr3t/lineup.json", "http://192.168.1.5:5004/t/…/lineup.json"),
    ("http://h:5004/xmltv.xml?token=s3cr3t", "http://h:5004/xmltv.xml?token=…"),
    ("http://h:5004/playlist.m3u?a=1&token=s3cr3t", "http://h:5004/playlist.m3u?a=1&token=…"),
    ("http://h:5004", "http://h:5004"),
    ("", ""),
])
def test_a_token_is_never_on_screen(given, shown):
    from dopeiptv.ui.home_connect import masked
    assert masked(given) == shown
    assert "s3cr3t" not in masked(given)


def test_plex_and_jellyfin_s_window_shows_no_token_and_copies_the_whole(app):
    from dopeiptv.ui.home_connect import MediaDialog
    addresses = {"plex": "192.168.1.5:5004", "tuner": "http://192.168.1.5:5004/t/s3cr3t",
                 "guide": "http://192.168.1.5:5004/xmltv.xml?token=s3cr3t"}
    d = MediaDialog(None, addresses)
    words = " ".join(lbl.text() for lbl in d.findChildren(QLabel))
    assert "s3cr3t" not in words and "192.168.1.5:5004/t/…" in words
    copies = [b for b in d.findChildren(QPushButton) if b.text() == i18n.tr("srv_copy")]
    assert len(copies) == 3
    copies[1].click()
    assert QApplication.clipboard().text() == addresses["tuner"]
    assert copies[1].text() == i18n.tr("srv_copied")
    d.close()


# -- the dopeIPTV app: a pairing code ------------------------------------------------------

class _Offer:
    def __init__(self, code, scopes=("record",), kids=False, away=False, until=10 ** 12):
        self.code, self.scopes, self.kids, self.away, self._until = code, scopes, kids, away, until

    def left(self, now):
        return max(0, int(self._until - now))


class _Pairing:
    def __init__(self):
        self.now, self.ended = None, 0

    def live(self):
        return self.now

    def end(self):
        self.ended += 1
        self.now = None


class _Api:
    def __init__(self, away=False):
        self.pairing = _Pairing()
        self.asked: list = []
        self.away, self.remote = away, False
        self.creds: list = []

    def kids_profiles(self):
        return [SimpleNamespace(id="k1", name="Kid")]

    def away_offered(self):
        return self.away

    def new_pairing(self, scopes, kids, by, profile=None, away=False):
        self.asked.append((scopes, kids, profile, away))
        offer = _Offer("K7PQM-2XDH9", scopes, kids, away)
        self.pairing.now = offer
        return offer

    def pair_qr(self, offer):
        return "dopeiptv://pair?c=" + offer.code

    def new_credential(self, kind, name, kids, profile, by):
        self.creds.append((kind, name, kids, profile))
        return {"device": "d1", "username": "living", "password": "pa55word", "port": 3675,
                "on": True}


def test_a_pairing_code_is_made_shown_and_ended_as_its_window_closes(app):
    from dopeiptv.ui.home_connect import PairDialog
    api = _Api()
    d = PairDialog(None, lambda: api, None)
    d.go_btn.click()
    assert api.asked == [(("watch",), False, "", False)], "watch alone by default"
    assert d.code.text() == "K7PQM-2XDH9" and d.qr.isVisibleTo(d)
    d.reject()
    assert api.pairing.ended == 1 and d.code.text() == "", "a code nobody took: ended"


def test_a_code_taken_is_said_and_never_ended_afterwards(app):
    from dopeiptv.ui.home_connect import PairDialog
    api = _Api()
    d = PairDialog(None, lambda: api, None)
    d.go_btn.click()
    api.pairing.now = None                  # a device took it
    d._tick()
    assert d.done_line.text() == i18n.tr("srv_pair_done") and d.code.text() == ""
    d.reject()
    assert api.pairing.ended == 0


def test_a_code_is_read_out_with_close_and_enter_does_not_end_it(app):
    from PyQt6.QtTest import QTest

    from dopeiptv.ui.home_connect import PairDialog
    api = _Api()
    d = PairDialog(None, lambda: api, None)
    d.show()
    d.activateWindow()
    assert QTest.qWaitForWindowActive(d)
    d.go_btn.click()
    assert d.focusWidget() is d.cancel_btn and not d.end_btn.autoDefault()
    assert d.cancel_btn.accessibleDescription() == d.code.text() != ""
    api.pairing.now = None                  # a device took it
    d._tick()
    assert d.cancel_btn.accessibleDescription() == i18n.tr("srv_pair_done")
    d.reject()


def test_change_channel_is_separate_for_record_and_included_for_admin(app):
    from dopeiptv.ui.home_connect import PairDialog
    api = _Api()
    d = PairDialog(None, lambda: api, None)
    assert d.control.isVisibleTo(d) and not d.control.isChecked()
    d.control.setChecked(True)
    d.scopes.button(2).click()
    assert d.control.isChecked() and not d.control.isEnabled(), "an admin's anyway"
    d.scopes.button(1).click()
    assert d.control.isEnabled() and d.control.isChecked()
    d.go_btn.click()
    assert api.asked == [(("record", "control"), False, "", False)]
    d.reject()


def test_seeing_recordings_is_ticked_by_the_person_and_held_by_recording(app):
    from dopeiptv.ui.home_connect import PairDialog
    api = _Api()
    d = PairDialog(None, lambda: api, None)
    assert d.recordings.isEnabled() and not d.recordings.isChecked(), "off for a new device"
    for i in (1, 2):
        d.scopes.button(i).click()
        assert d.recordings.isChecked() and not d.recordings.isEnabled()
    d.scopes.button(0).click()
    assert d.recordings.isEnabled() and not d.recordings.isChecked(), "nobody ticked it"
    d.recordings.click()
    d.kids.box.setChecked(True)
    assert not d.recordings.isChecked() and not d.recordings.isEnabled()
    d.kids.box.setChecked(False)
    assert d.recordings.isChecked(), "what was ticked comes back"
    d.go_btn.click()
    assert api.asked == [(("watch", "recordings"), False, "", False)]
    d.reject()


def test_a_child_s_box_says_why_not_only_once_it_is_clicked(app):
    from dopeiptv.ui.home_connect import PairDialog
    api = _Api()
    api.kids_profiles = lambda: []
    d = PairDialog(None, lambda: api, None)
    assert d.kids.box.isEnabled() and not d.kids.none.isVisibleTo(d)
    d.kids.box.click()
    assert not d.kids.box.isChecked() and d.kids.none.isVisibleTo(d)
    d.reject()


def test_a_child_s_device_watches_alone_and_controls_nothing(app):
    from dopeiptv.ui.home_connect import PairDialog
    api = _Api()
    d = PairDialog(None, lambda: api, None)
    d.control.setChecked(True)
    d.kids.box.setChecked(True)
    d.go_btn.click()
    assert api.asked[-1][:3] == (("watch",), True, "k1")
    d.reject()


def test_the_server_still_starting_asks_nothing(app):
    from dopeiptv.ui.home_connect import PairDialog
    api: list = [None]
    d = PairDialog(None, lambda: api[0], None)
    assert d.waiting.isVisibleTo(d) and not d.go_btn.isEnabled()
    d.go_btn.click()
    d.reject()


# -- another IPTV app: a login ---------------------------------------------------------------

def test_a_login_turns_the_xtream_output_on_first_and_is_not_kept(app):
    from dopeiptv.ui.home_connect import LoginDialog
    api = _Api()
    on: list = [False]
    order: list = []

    def turn_on():
        order.append("on")
        on[0] = True
    real = api.new_credential
    api.new_credential = lambda *a: order.append("login") or real(*a)
    d = LoginDialog(None, lambda: api, None, lambda: on[0], turn_on,
                    lambda: "http://192.168.1.5:3675", lambda: "http://x/get.php")
    assert d.turns_on.isVisibleTo(d) and not d.go_btn.isEnabled(), "a name first"
    d.name.setText("  Living   room ")
    d.go_btn.click()
    assert order == ["on", "login"] and api.creds == [("xtream", "Living room", False, "")]
    assert d.values["login_password"].text() == "pa55word"
    assert d.values["login_server"].text() == "http://192.168.1.5:3675"
    d.accept()
    assert all(v.text() == "" for v in d.values.values()), "shown once, not kept"


def test_a_login_that_could_not_be_made_says_so(app):
    from dopeiptv.ui.home_connect import LoginDialog
    api = _Api()
    api.new_credential = lambda *a: (_ for _ in ()).throw(OSError("no"))
    d = LoginDialog(None, lambda: api, None, lambda: True, lambda: None,
                    lambda: "", lambda: "")
    d.name.setText("TV")
    d.go_btn.click()
    assert d.failed.text() == i18n.tr("srv_login_failed") and not d.made
    d.reject()


# -- the page: which way in -----------------------------------------------------------------

def _page(kids=False):
    from PyQt6.QtGui import QPixmap

    from dopeiptv.ui import set_home_run
    from dopeiptv.ui.settings_ui import SettingsPage, SettingsShell, page_icon
    shell = SettingsShell("Search", "none")
    page = shell.add_page(SettingsPage("home_server", "Home server", ""),
                          page_icon("box", lambda k, sz, c: QPixmap(sz, sz)))
    ctx = SimpleNamespace(win=SimpleNamespace(_profile_kids=lambda: kids),
                          pages={"home_server": page})
    hooks = set_home_run.Hooks(page)
    state = {"paired": False, "on": False}
    hooks.paired = lambda: state["paired"]
    hooks.server_on = lambda: state["on"]
    asked: list = []
    hooks.serve = lambda: asked.append("serve")
    hooks.connect = lambda: asked.append("connect")
    set_home_run.choice_card(ctx, hooks)
    set_home_run.other_cards(ctx, hooks)
    hooks.refresh()
    return shell, page, hooks, state, asked


def _shown(page, words):
    return [b for b in page.findChildren(QPushButton) if b.text() == words and b.isVisibleTo(page)]


def test_the_page_offers_the_way_in_that_fits(app):
    shell, page, hooks, state, asked = _page()
    shell.show()
    app.processEvents()
    serve, use = i18n.tr("srv_start_serve_btn"), i18n.tr("srv_start_use_btn")
    assert len(_shown(page, serve)) == 1 and len(_shown(page, use)) == 1, "both, nothing set up"
    _shown(page, serve)[0].click()
    _shown(page, use)[0].click()
    assert asked == ["serve", "connect"]
    state["on"] = True
    hooks.refresh()
    assert not _shown(page, serve) and len(_shown(page, use)) == 1, "a server: pair another too"
    state["paired"] = True
    hooks.refresh()
    assert not _shown(page, serve) and not _shown(page, use), "both: nothing more to offer"
    state["on"] = False
    hooks.refresh()
    assert len(_shown(page, serve)) == 1 and not _shown(page, use), "paired: serve too"
    shell.close()


def test_a_kids_profile_is_offered_only_a_server_to_use(app):
    shell, page, _hooks, state, _asked = _page(kids=True)
    shell.show()
    app.processEvents()
    assert not _shown(page, i18n.tr("srv_start_serve_btn"))
    assert len(_shown(page, i18n.tr("srv_start_use_btn"))) == 1
    state["paired"] = True
    _hooks.refresh()
    assert not _shown(page, i18n.tr("srv_start_serve_btn"))
    shell.close()


# -- the head: how this computer's server stands ---------------------------------------------

def test_the_head_says_how_the_server_stands(app):
    from dopeiptv.ui import set_home_run
    from dopeiptv.ui.home_tiles import BAD, OFF, OK, WAIT
    st: dict = {}
    win = SimpleNamespace(_server_state=lambda: st,
                          _conn_count_text=lambda _s: "dopeIPTV uses 1 of 2 connections",
                          _conn_source=lambda: "p1")
    assert set_home_run.head_state(win, False)[0] == OFF
    assert set_home_run.head_state(win, True)[0] == WAIT
    st.update(taken=5004)
    assert set_home_run.head_state(win, True)[:2] == (BAD, i18n.tr("srv_head_failed"))
    st.clear()
    st.update(running=True, status={"channels": [
        {"viewers": [{"client": "192.168.1.7", "device": "Phone"},
                     {"client": "192.168.1.8", "device": "Phone"}]},
        {"viewers": [{"client": "192.168.1.9"}]}]})
    state, title, line = set_home_run.head_state(win, True)
    assert (state, title) == (OK, i18n.tr("srv_head_on"))
    assert line == " · ".join([i18n.tr("srv_head_watch", n=2),
                               "dopeIPTV uses 1 of 2 connections"])
    st["status"] = {}
    assert set_home_run.head_state(win, True)[2].startswith(i18n.tr("srv_head_watch_none"))


# -- a web browser: turned on and let in from one window --------------------------------------

class _Asks:
    def __init__(self):
        self.waiting: list = []
        self.decided: list = []

    def pending(self):
        return list(self.waiting)

    def decide(self, code, allow, profile=""):
        self.decided.append((code, allow, profile))
        self.waiting = [a for a in self.waiting if a.code != code]
        return True


HOME_WEB = "http://192.168.1.5:3675/web/"
HERE_WEB = "http://127.0.0.1:3675/web/"


def _web(monkeypatch, kids=(), running=True, wg=None):
    from dopeiptv.services import web_player
    from dopeiptv.ui import home_connect
    monkeypatch.setattr(web_player, "web_addresses", lambda _home: [HOME_WEB, HERE_WEB])
    home = SimpleNamespace(config=SimpleNamespace(web=False))
    api = SimpleNamespace(home=home, kids_profiles=lambda: list(kids), wg=wg)
    asks = _Asks()
    state: dict = {"turned": 0, "opened": [], "decided": 0}

    def turn_on():
        state["turned"] += 1
        home.config.web = True

    def decided():
        state["decided"] += 1
    d = home_connect.WebDialog(None, lambda: api if running else None, None,
                               lambda: home.config.web, turn_on,
                               lambda: asks if home.config.web else None, decided,
                               state["opened"].append)
    return d, asks, state


def _rows(d):
    return [d.rows.itemAt(i).widget() for i in range(d.rows.count())]


def _button(widget, words):
    return next(b for b in widget.findChildren(QPushButton) if b.text() == words)


def test_a_web_browser_is_turned_on_and_let_in_from_one_window(app, monkeypatch):
    d, asks, state = _web(monkeypatch)
    assert d.off.isVisibleTo(d) and d.go_btn.isVisibleTo(d) and not d.on.isVisibleTo(d)
    assert d.go_btn.isDefault(), "off: turning it on is what Enter does"
    assert state["turned"] == 0, "nothing turned on by the window opening"
    d.go_btn.click()
    assert state["turned"] == 1
    assert d.on.isVisibleTo(d) and not d.off.isVisibleTo(d) and not d.go_btn.isVisibleTo(d)
    assert d.address.text() == HOME_WEB, "the address the other device opens"
    assert d.close_btn.text() == i18n.tr("common_close")
    d.copy_btn.click()
    assert QApplication.clipboard().text() == HOME_WEB
    d.open_btn.click()
    assert state["opened"] == [HERE_WEB], "this computer opens its own loopback"
    step = i18n.tr("srv_web_step_ask", button=i18n.tr("webp_ask_go"), allow=i18n.tr("srv_allow"))
    assert step in [lbl.text() for lbl in d.findChildren(QLabel)]
    assert d.none.isVisibleTo(d) and not _rows(d)
    assert not d.away.isVisibleTo(d), "no WireGuard: no address for away"
    asks.waiting.append(SimpleNamespace(code="482915", who="192.168.1.20",
                                        browser="Firefox on Linux"))
    d._sync()
    assert not d.none.isVisibleTo(d)
    (row,) = _rows(d)
    words = [lbl.text() for lbl in row.findChildren(QLabel)]
    assert "482915" in words
    assert i18n.tr("srv_web_from_says", where="192.168.1.20", browser="Firefox on Linux") in words
    assert not any(b.text() == i18n.tr("webp_ask_allow_kid") for b in row.findChildren(QPushButton)), \
        "no kids profile: no Allow for a child"
    assert not any(b.isDefault() or b.autoDefault() for b in row.findChildren(QPushButton)), \
        "Enter never allows a browser"
    _button(row, i18n.tr("srv_allow")).click()
    assert asks.decided == [("482915", True, "")] and state["decided"] == 1
    assert d.done_line.isVisibleTo(d)
    assert d.done_line.text() == i18n.tr("srv_web_allowed", where="192.168.1.20")
    asks.waiting.append(SimpleNamespace(code="113355", who="192.168.1.21", browser=""))
    d._sync()
    (row,) = [r for r in _rows(d) if "113355" in [lbl.text() for lbl in r.findChildren(QLabel)]]
    assert i18n.tr("srv_web_from", where="192.168.1.21") in [
        lbl.text() for lbl in row.findChildren(QLabel)]
    _button(row, i18n.tr("srv_deny")).click()
    assert asks.decided[-1] == ("113355", False, "")
    d.close()


def test_a_web_browser_let_in_for_a_child_watches_as_the_profile_picked(app, monkeypatch):
    from dopeiptv.ui import web_asks_ui
    d, asks, state = _web(monkeypatch, kids=[SimpleNamespace(id="k1", name="Kid")])
    d.go_btn.click()
    asks.waiting.append(SimpleNamespace(code="246810", who="192.168.1.30", browser=""))
    d._sync()
    (row,) = _rows(d)
    picked = [""]
    monkeypatch.setattr(web_asks_ui, "pick_child", lambda _p, profiles: picked[0])
    _button(row, i18n.tr("webp_ask_allow_kid")).click()
    assert asks.decided == [], "no profile picked: nothing answered, it still waits"
    picked[0] = "k1"
    _button(row, i18n.tr("webp_ask_allow_kid")).click()
    assert asks.decided == [("246810", True, "k1")]
    d.close()


def test_a_web_browser_s_window_waits_for_a_server_still_starting(app, monkeypatch):
    d, _asks, state = _web(monkeypatch, running=False)
    assert d.waiting.isVisibleTo(d) and not d.go_btn.isEnabled()
    d.go_btn.click()
    assert state["turned"] == 0
    d.close()


def test_a_web_browser_away_is_given_the_tunnel_s_own_address(app, monkeypatch):
    """Through WireGuard a device reaches the server's address in the tunnel
    alone: that address, while WireGuard runs - never the home one."""
    keeper = SimpleNamespace(running=lambda: True, server_ip="10.44.7.1", home_port=3675)
    d, _asks, _state = _web(monkeypatch, wg=keeper)
    d.go_btn.click()
    assert d.away.isVisibleTo(d)
    assert d.away_address.text() == "http://10.44.7.1:3675/web/"
    d.away_copy.click()
    assert QApplication.clipboard().text() == "http://10.44.7.1:3675/web/"
    note = i18n.tr("srv_web_away_note", away=i18n.tr("srv_away_card"))
    assert note in [lbl.text() for lbl in d.findChildren(QLabel)]
    d.close()
    stopped = SimpleNamespace(running=lambda: False, server_ip="10.44.7.1", home_port=3675)
    d, _asks, _state = _web(monkeypatch, wg=stopped)
    d.go_btn.click()
    assert not d.away.isVisibleTo(d) and d.away_address.text() == ""
    d.close()
