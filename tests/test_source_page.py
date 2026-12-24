"""A source's own page in Settings (ui/source_page.py): each kind's fields on
the tab they belong to, the Nerd rows (the Network tab whole) only while
Nerd is on, each row saying whether it is the source's own or the shared
one, a change stored a moment later just as the old Edit dialog stored it
on OK - and one that cannot be stored refused with what it says. In the
real Settings window (a child process, as test_settings_window): a search
finds a source by its name, its row opens its page in place of Sources,
Back returns, and the source menu opens Settings on it."""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

pytest.importorskip("PyQt6.QtWidgets")

from PyQt6.QtCore import QSettings  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from dopeiptv.core import nerd  # noqa: E402
from dopeiptv.i18n import tr  # noqa: E402

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Store:
    """The sources as the page uses them: get, and update (which merges)."""

    def __init__(self, *sources: dict) -> None:
        self.items = [dict(s) for s in sources]
        self.updates: list[dict] = []

    def get(self, pid):
        return next((p for p in self.items if p.get("id") == pid), None)

    def update(self, pid, **fields) -> None:
        self.updates.append(fields)
        self.get(pid).update(fields)


def source_page(playlist: dict, nerd_on: bool = True, **kw):
    """*playlist*'s page, as Settings opens it (with Nerd on or off)."""
    from dopeiptv.ui.source_page import SourcePage
    pl = dict(playlist)
    pl.setdefault("id", "s1")
    store = kw.pop("store", None) or Store(pl)
    return SourcePage(pl, store=store, nerd_on=nerd_on, **kw)


def tab_of(page, widget) -> str | None:
    """The tab *widget* is on (None: on none)."""
    w = widget
    while w is not None:
        for key, body in page.bodies.items():
            if w is body:
                return key
        w = w.parentWidget()
    return None


def shown(page, widget) -> bool:
    """Whether *widget*'s row shows on its tab (that tab open or not)."""
    return widget.isVisibleTo(page.bodies[tab_of(page, widget)])


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def settings(tmp_path, app, monkeypatch):
    from dopeiptv.ui.nerd_check_line import CheckLine
    monkeypatch.setattr(CheckLine, "show_problem", lambda self: None)
    s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    s.setValue("nerd_enabled", "true")
    nerd.install(s)
    yield s
    nerd.install(None)


def test_each_kinds_fields_land_on_their_tab(settings):
    d = source_page({"name": "IPTV", "kind": "xtream", "server": "http://h:8080",
                     "username": "u", "password": "p"})
    p, net = d.nerd_panel, d.nerd_panel.net
    where = {
        "conn": [d.name, d.kind, d.server, d.user, d.pw],
        "net": [p.ua, p.referer, p.headers, p.proxy, net.dns, net.family, p.mirrors_box,
                net.cert_buttons],
        "streams": [p.udpxy, p.cu_mode, p.cu_template, p.rewrite],
        "guide": [d.epg_url, p.epg_shift],
        "adv": [d.refresh],
    }
    for tab, widgets in where.items():
        for w in widgets:
            assert tab_of(d, w) == tab, (tab, type(w).__name__, tab_of(d, w))
            assert shown(d, w), (tab, type(w).__name__)
    for w in (d.mac, p.port, p.profile, p.transcode, p.ms_quality, d.signin):
        assert not shown(d, w), type(w).__name__
    assert tab_of(d, p.port) == "streams" and tab_of(d, d.mac) == "conn"
    assert tab_of(d, p.kind_switches["enigma2"]["radio"]) == "adv"
    assert tab_of(d, p.kind_switches["enigma2"]["picons"]) == "guide"
    assert tab_of(d, p.kind_switches["enigma2"]["transcode_more"]) == "streams"
    assert tab_of(d, p.kind_switches["hdhomerun"]["cloud_guide"]) == "guide"
    # A box: its stream port and transcoding, its switches; no backup addresses.
    d.kind.setCurrentIndex(d.kind.findData("enigma2"))
    assert shown(d, p.port) and shown(d, p.e2_transcode) and not shown(d, p.mirrors_box)
    assert shown(d, p.kind_switches["enigma2"]["radio"]) and shown(d, d.finder.row)
    assert not shown(d, p.kind_switches["tvheadend"]["recordings"])
    assert not shown(d, p.cu_template)
    assert d.server_row.label.text() == tr("playlist_box_address")
    d.kind.setCurrentIndex(d.kind.findData("hdhomerun"))
    assert shown(d, p.transcode) and shown(d, p.kind_switches["hdhomerun"]["cloud_guide"])
    assert not shown(d, p.port)
    d.kind.setCurrentIndex(d.kind.findData("tvheadend"))
    assert shown(d, p.profile)
    d.kind.setCurrentIndex(d.kind.findData("jellyfin"))
    assert shown(d, p.ms_quality) and shown(d, d.signin)
    d.kind.setCurrentIndex(d.kind.findData("m3u"))
    assert not shown(d, d.user) and shown(d, p.mirrors_box) and shown(d, p.cu_template)
    assert d.server_row.label.text() == tr("playlist_m3u_url")
    if d.kind.findData("stalker") >= 0:
        d.kind.setCurrentIndex(d.kind.findData("stalker"))
        assert shown(d, d.mac) and not shown(d, d.user) and not shown(d, p.cu_template)


def test_nerds_rows_only_while_nerd_is_on(settings):
    pl = {"name": "Vu", "kind": "enigma2", "server": "http://10.0.0.2",
          "options": {"stream_port": "17999", "keep_me": "x"}}
    off = source_page(pl, nerd_on=False)
    assert off.nerd_panel is None and off.test_btn is None
    assert off.tabs["net"].isHidden() and not off.tabs["streams"].isHidden()
    off.show_tab("net")
    assert off.current_tab() == "conn"
    assert len(off._cards) == 4                  # one everyday card a tab, no Nerd ones
    # What the source had rides along unchanged.
    assert off.values()["options"] == {"stream_port": "17999", "keep_me": "x"}
    on = source_page(pl)
    assert on.nerd_panel is not None and on.nerd_panel.port.value() == 17999
    assert not on.tabs["net"].isHidden() and on.test_btn is not None
    on.nerd_panel.port.setValue(8001)
    assert on.values()["options"] == {"keep_me": "x"}


def test_each_row_says_own_or_shared(settings):
    d = source_page({"name": "IPTV", "kind": "xtream", "server": "http://h", "username": "u",
                     "password": "p", "options": {"dns": "cloudflare"}})
    marks = {id(row): (badge, row) for badge, row, _fn in d._origins}
    p = d.nerd_panel

    def mark(widget):
        w = widget
        while id(w) not in marks:
            w = w.parentWidget()
        badge, row = marks[id(w)]
        return badge.text(), row.hint_label.text() if row.hint_label.isVisibleTo(row) else ""
    shared = tr("src_follows", where=f"{tr('nerd_page')} › {tr('nerd_pg_net')}")
    assert mark(p.ua) == (tr("src_shared"), shared)
    assert mark(p.net.dns)[0] == tr("src_own")
    assert mark(p.net.cert_buttons)[0] == tr("src_system")
    p.ua.setCurrentIndex(p.ua.findData("kodi"))
    assert mark(p.ua) == (tr("src_own"), "")
    p.net.dns.setCurrentIndex(p.net.dns.findData(""))
    assert mark(p.net.dns) == (tr("src_shared"), shared)
    assert mark(p.mirrors_box)[0] == ""
    p.mirrors_box.setPlainText("http://b.example.com")
    assert mark(p.mirrors_box)[0] == tr("src_own")


def test_a_change_is_stored_as_the_old_dialog_stored_it(settings, tmp_path):
    from dopeiptv.core.stores import PlaylistStore
    store = PlaylistStore(QSettings(str(tmp_path / "pl.ini"), QSettings.Format.IniFormat))
    pl = store.add({"name": "IPTV", "kind": "xtream", "server": "http://h:8080", "username": "u",
                    "password": "p", "epg_url": "", "refresh": "never", "mac": "",
                    "options": {"keep_me": "x", "user_agent": "vlc"}})
    left = []
    d = source_page(dict(pl), store=store, left=lambda pid, ch: left.append((pid, ch)))
    assert d.commit() and store.get(pl["id"]) == pl          # untouched: nothing written
    d.name.setText("My TV")
    d.refresh.setCurrentIndex(d.refresh.findData("24h"))
    d.nerd_panel.ua.setCurrentIndex(d.nerd_panel.ua.findData("kodi"))
    d.nerd_panel.cu_template.setText("?utc={utc}")
    assert d._live.isActive()                                # stored a moment later
    d.leave()
    want = {"id": pl["id"], "name": "My TV", "kind": "xtream", "server": "http://h:8080",
            "username": "u", "password": "p", "epg_url": "", "refresh": "24h", "mac": "",
            "options": {"keep_me": "x", "user_agent": "kodi", "catchup_template": "?utc={utc}"}}
    assert store.get(pl["id"]) == want
    assert left == [(pl["id"], True)]
    assert PlaylistStore(store.settings).get(pl["id"]) == want     # on disk too
    # Every option back at its default: none kept (the store merges, so
    # leaving the key out kept the old ones).
    pl2 = store.add({"name": "Two", "kind": "m3u", "server": "http://h/x.m3u",
                     "options": {"user_agent": "kodi"}})
    d2 = source_page(dict(pl2), store=store)
    d2.nerd_panel.ua.setCurrentIndex(0)
    assert "options" not in d2.values()
    assert d2.commit() and store.get(pl2["id"])["options"] == {}


def test_what_sync_brought_meanwhile_is_not_written_back(settings, tmp_path):
    """Another computer's new login and option come while the page is open;
    the name changed on it stores the name alone - nor does a later change
    bring the old login back."""
    from dopeiptv.core.stores import PlaylistStore
    store = PlaylistStore(QSettings(str(tmp_path / "pl.ini"), QSettings.Format.IniFormat))
    pl = store.add({"name": "IPTV", "kind": "xtream", "server": "http://h:8080", "username": "u",
                    "password": "old", "epg_url": "", "refresh": "never", "mac": "",
                    "options": {"user_agent": "vlc", "keep_me": "x"}})
    d = source_page(dict(pl), store=store)
    store.update(pl["id"], password="new", options={"user_agent": "vlc", "keep_me": "y"})
    d.name.setText("My TV")
    assert d.commit()
    got = store.get(pl["id"])
    assert (got["name"], got["password"]) == ("My TV", "new")
    assert got["options"] == {"user_agent": "vlc", "keep_me": "y"}
    d.nerd_panel.ua.setCurrentIndex(d.nerd_panel.ua.findData("kodi"))
    d.leave()
    got = store.get(pl["id"])
    assert got["password"] == "new"
    assert got["options"] == {"user_agent": "kodi", "keep_me": "y"}


def test_what_cannot_be_stored_is_refused_and_said(settings, monkeypatch):
    from dopeiptv.core.nerd_check import FAIL
    from dopeiptv.core.url_rewrite import Rule, parse
    from dopeiptv.ui import message_box
    said = []
    monkeypatch.setattr(message_box, "warning", lambda *a, **k: said.append(a[2]))
    store = Store({"id": "s1", "name": "TV", "kind": "m3u", "server": "http://h/tv.m3u"})
    backs = []
    d = source_page(store.get("s1"), store=store, back=lambda: backs.append(1))
    row = d.nerd_panel.rewrite.add()
    row.find.setText("(unclosed")
    row.regex.setChecked(True)
    assert not d.commit() and not store.updates
    assert d.problem_label.isVisibleTo(d) and d.problem_label.text().startswith("✗")
    d.go_back()
    assert said and not backs and d.current_tab() == "streams"
    assert d.nerd_panel.rw_line.result.state == FAIL
    row.find.setText("(closed)")
    d.go_back()
    assert backs == [1]
    assert d.commit() and parse(store.get("s1")["options"]["rewrite"]) == [Rule("(closed)", "", True)]
    # A required field left empty: not stored, and leaving says so.
    d.server.setText("")
    said.clear()
    d.leave()
    assert store.get("s1")["server"] == "http://h/tv.m3u"
    assert said and tr("src_not_saved") in said[0]


_CHILD = r"""
import os, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication, QDialog, QMenu, QPushButton
app = QApplication.instance() or QApplication([])
tmp = tempfile.mkdtemp()
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tmp)
s = QSettings(os.path.join(tmp, "s.ini"), QSettings.Format.IniFormat)
s.setValue("playlists", '[{"id": "a", "name": "Anna TV", "kind": "xtream", '
           '"server": "http://a.invalid", "username": "u", "password": "p"}, '
           '{"id": "b", "name": "Bo", "kind": "m3u", "server": "http://b.invalid/x.m3u"}]')
s.setValue("active_playlist", "a")
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.i18n import tr
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui.main_window import MainWindow
from dopeiptv.ui.settings_ui import ReorderList, SettingsShell
from dopeiptv.ui.source_page import SourcePage
store = PlaylistStore(s)
w = MainWindow(DemoClient(), s, store)

def run(self):
    shell = self.findChild(SettingsShell)
    shell.search.setText("Anna TV")
    assert shell.search_hits() == ["playlists"], shell.search_hits()
    shell.search.setText("b.invalid")
    assert "playlists" in shell.search_hits(), shell.search_hits()
    shell.search.setText("")
    shell.show_page("playlists")
    lst = self.findChild(ReorderList)
    lst.open_requested.emit(lst.item(1))
    page = shell.sub
    assert isinstance(page, SourcePage) and shell.stack.currentWidget() is page
    assert page.name.text() == "Bo" and shell.current_key() == "playlists"
    assert page.crumb.text().startswith(tr("set_page_sources"))
    page.name.setText("Bo 2")
    page.crumb.click()                          # Back: stored, and gone
    assert shell.sub is None and shell.stack.currentWidget().key == "playlists"
    assert store.get("b")["name"] == "Bo 2"
    # Another page shown closes it too.
    lst.open_requested.emit(lst.item(0))
    assert shell.sub is not None
    shell.show_page("home")
    assert shell.sub is None
    return 0
QDialog.exec = run
w.open_settings()

# The source menu's entry opens Settings on the source in use.
menu = QMenu()
w._fill_playlist_menu(menu)
entry = [a for a in menu.actions() if a.text() == tr("src_settings_menu")]
assert entry, [a.text() for a in menu.actions()]
def on_page(self):
    shell = self.findChild(SettingsShell)
    assert isinstance(shell.sub, SourcePage) and shell.sub.name.text() == "Anna TV"
    return 0
QDialog.exec = on_page
entry[0].trigger()
print("SOURCE_PAGE_OK", flush=True)
"""


def test_in_the_settings_window(tmp_path):
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", XDG_CONFIG_HOME=str(tmp_path))
    proc = subprocess.run([sys.executable, "-c", _CHILD], capture_output=True, text=True,
                          env=env, cwd=_REPO_ROOT, timeout=180)
    assert "SOURCE_PAGE_OK" in proc.stdout, f"stdout={proc.stdout!r}\nstderr={proc.stderr[-3000:]!r}"


def test_the_home_servers_fields_on_their_tabs(settings):
    d = source_page({"name": "VDR", "kind": "vdr", "server": "http://10.0.0.9:8002"})
    p = d.nerd_panel
    assert tab_of(d, p.streamdev_port) == "streams" and shown(d, p.streamdev_port)
    assert not shown(d, p.dvb_port) and not shown(d, p.port) and shown(d, d.finder.row)
    for kind, key in (("vdr", "radio"), ("vdr", "recordings"), ("dvbviewer", "favourites"),
                      ("nextpvr", "radio"), ("mythtv", "recordings")):
        assert tab_of(d, p.kind_switches[kind][key]) == "adv", (kind, key)
    assert shown(d, p.kind_switches["vdr"]["radio"]) and not shown(d, p.kind_switches["mythtv"]["recordings"])
    assert not shown(d, p.mirrors_box) and not shown(d, p.cu_template)
    # Its own options, stored as the kind reads them.
    p.streamdev_port.setValue(3001)
    p.kind_switches["vdr"]["radio"].setChecked(False)
    assert d.values()["options"] == {"streamdev_port": "3001", "radio": False}
    d.kind.setCurrentIndex(d.kind.findData("dvbviewer"))
    assert shown(d, p.dvb_port) and not shown(d, p.streamdev_port) and p.dvb_port.value() == 7522
    assert shown(d, p.kind_switches["dvbviewer"]["favourites"]) and shown(d, d.user)
    p.dvb_port.setValue(7600)
    assert d.values()["options"] == {"stream_port": "7600"}
    d.kind.setCurrentIndex(d.kind.findData("nextpvr"))
    assert not shown(d, d.user) and shown(d, d.pw) and d.pw_row.label.text() == tr("login_pin")
    d.kind.setCurrentIndex(d.kind.findData("mythtv"))
    assert shown(d, d.user) and d.pw_row.label.text() == tr("login_password")
    assert shown(d, p.kind_switches["mythtv"]["recordings"]) and not shown(d, p.dvb_port)
    # Without Nerd: the connection alone, the PIN named so.
    off = source_page({"name": "NextPVR", "kind": "nextpvr", "server": "http://10.0.0.9:8866"}, nerd_on=False)
    assert not shown(off, off.user) and shown(off, off.pw) and off.pw_row.label.text() == tr("login_pin")


def test_a_satip_servers_fields_on_their_tabs(settings):
    d = source_page({"name": "Octopus", "kind": "satip", "server": "10.0.0.9",
                     "options": {"m3u": "http://10.0.0.9/list.m3u", "transport": "udp", "tuners": "2"}})
    assert tab_of(d, d.satip_m3u) == "conn" and shown(d, d.satip_m3u) and shown(d, d.finder.row)
    for w in (d.satip_transport, d.satip_tuners):
        assert tab_of(d, w) == "streams" and shown(d, w)
    assert not shown(d, d.satip_http_port) and not shown(d, d.user) and not shown(d, d.pw)
    assert d.satip_transport.currentData() == "udp" and d.satip_tuners.value() == 2
    # The HTTP port only for streams over HTTP.
    d.satip_transport.setCurrentIndex(d.satip_transport.findData("http"))
    assert shown(d, d.satip_http_port) and d.satip_http_port.value() == 8875
    d.satip_http_port.setValue(8080)
    d.satip_tuners.setValue(0)
    assert d.values()["options"] == {"m3u": "http://10.0.0.9/list.m3u", "transport": "http",
                                     "http_port": "8080"}
    d.kind.setCurrentIndex(d.kind.findData("vdr"))
    assert not shown(d, d.satip_m3u) and not shown(d, d.satip_transport)
    # Without Nerd too: a SAT>IP server's fields are everyone's.
    off = source_page({"name": "Fritz", "kind": "satip", "server": "fritz.box"}, nerd_on=False)
    assert shown(off, off.satip_m3u) and shown(off, off.satip_transport) and shown(off, off.satip_tuners)
    assert off.satip_tuners.specialValueText() == tr("satip_tuners_auto")
    assert "options" not in off.values()


def test_what_a_source_loads_as_chips(settings, tmp_path):
    """Connection's Load: TV, Movies and Series as chips for a provider's
    whole lists alone, stored as the kinds turned off, the last one on
    staying on - and a source from before loading all three."""
    from dopeiptv.core.stores import PlaylistStore
    store = PlaylistStore(QSettings(str(tmp_path / "pl.ini"), QSettings.Format.IniFormat))
    pl = store.add({"name": "IPTV", "kind": "xtream", "server": "http://h:8080", "username": "u",
                    "password": "p", "options": {"keep_me": "x"}})
    for nerd_on in (True, False):
        d = source_page(dict(pl), store=store, nerd_on=nerd_on)
        chips = d.load_chips
        assert [c.text() for c in chips.values()] == [tr("nav_tv"), tr("nav_movies"),
                                                      tr("nav_series")]
        assert all(c.isChecked() for c in chips.values())          # all loaded
        assert tab_of(d, chips["vod"]) == "conn" and shown(d, chips["vod"])
        assert "load_off" not in (d.values().get("options") or {})
    chips["vod"].setChecked(False)
    chips["series"].setChecked(False)
    assert d._live.isActive()                                      # stored a moment later
    # The last one on stays on.
    chips["live"].setChecked(False)
    assert chips["live"].isChecked()
    d.leave()
    assert store.get(pl["id"])["options"] == {"keep_me": "x", "load_off": ["vod", "series"]}
    # Opened again: as stored; one turned back on.
    d = source_page(dict(store.get(pl["id"])), store=store, nerd_on=False)
    assert not d.load_chips["vod"].isChecked() and d.load_chips["live"].isChecked()
    d.load_chips["vod"].setChecked(True)
    d.leave()
    assert store.get(pl["id"])["options"] == {"keep_me": "x", "load_off": ["series"]}
    # Another kind: no chips, nothing stored of them.
    d.kind.setCurrentIndex(d.kind.findData("m3u"))
    assert not shown(d, d.load_chips["vod"])
    assert "load_off" not in (d.values().get("options") or {})
    if d.kind.findData("stalker") >= 0:
        d.kind.setCurrentIndex(d.kind.findData("stalker"))
        assert shown(d, d.load_chips["vod"])


def test_the_quick_form_keeps_what_a_source_loads(settings):
    """The Add / Edit quick form has no Load chips: what the source's page
    stored stays as it is."""
    from dopeiptv.ui.dialogs import PlaylistDialog
    pl = {"id": "s1", "name": "IPTV", "kind": "xtream", "server": "http://h:8080",
          "username": "u", "password": "p", "options": {"load_off": ["vod"]}}
    d = PlaylistDialog(None, playlist=pl)
    assert d.values()["options"]["load_off"] == ["vod"]
    d.kind.setCurrentIndex(d.kind.findData("m3u"))
    assert "load_off" not in (d.values().get("options") or {})

@pytest.mark.parametrize("nerd_on", [True, False])
def test_connections_at_once_set_on_the_source(settings, nerd_on):
    from dopeiptv.core import connections as cn
    d = source_page({"name": "IPTV", "kind": "xtream", "server": "http://h:8080",
                     "username": "u", "password": "p", "options": {"keep_me": "x"}},
                    nerd_on=nerd_on)
    box = d.conn_limit
    assert tab_of(d, box) == "conn" and shown(d, box)       # for everyone, Nerd or not
    assert box.currentData() == 0 and cn.OWN_KEY not in d.values()["options"]   # Automatic
    box.setCurrentIndex(box.findData(2))
    assert d.values()["options"] == {"keep_me": "x", cn.OWN_KEY: "2"}
    box.setCurrentIndex(box.findData(cn.NO_LIMIT))
    assert d.values()["options"][cn.OWN_KEY] == cn.OWN_NONE
    row = box.parentWidget()
    while not hasattr(row, "hint_label"):
        row = row.parentWidget()
    assert row.hint_label.text() == tr("src_conn_none_hint")    # what no limit risks, said
    box.setCurrentIndex(box.findData(0))
    assert d.values()["options"] == {"keep_me": "x"}
    assert row.hint_label.text() == tr("src_conn_limit_hint")
    # A provider's account alone: a box's tuners are counted otherwise, and
    # what was set is not kept for it.
    box.setCurrentIndex(box.findData(3))
    d.kind.setCurrentIndex(d.kind.findData("m3u"))
    assert shown(d, box) and d.values()["options"][cn.OWN_KEY] == "3"
    d.kind.setCurrentIndex(d.kind.findData("enigma2"))
    assert not shown(d, box) and cn.OWN_KEY not in d.values().get("options", {})


def test_a_limit_set_higher_elsewhere_is_kept(settings):
    from dopeiptv.core import connections as cn
    d = source_page({"name": "IPTV", "kind": "m3u", "server": "http://h/x.m3u",
                     "options": {cn.OWN_KEY: "25"}})
    assert d.conn_limit.currentData() == 25
    assert d.values()["options"][cn.OWN_KEY] == "25"
    odd = source_page({"name": "IPTV", "kind": "m3u", "server": "http://h/x.m3u",
                       "options": {cn.OWN_KEY: "lots"}})
    assert odd.conn_limit.currentData() == 0          # not understood: Automatic


def test_recordings_may_use_another_connection_only_above_one(settings):
    """Its switch (core/connections.rec_more): off by default, shown only
    while the account allows more than one - the number set here, or what
    the provider said under Automatic - and stored as its option."""
    from dopeiptv.core import connections as cn
    said = {"n": None}
    d = source_page({"name": "IPTV", "kind": "xtream", "server": "http://h:8080",
                     "username": "u", "password": "p", "options": {}},
                    provider_limit=lambda: said["n"])
    more, box = d.rec_more_box, d.conn_limit
    assert not more.isChecked() and tab_of(d, more) == "conn"
    assert not shown(d, more)                       # Automatic, nothing known
    said["n"] = 2
    box.setCurrentIndex(box.findData(1))
    assert not shown(d, more)                       # one: nothing to choose
    box.setCurrentIndex(box.findData(0))
    assert shown(d, more)                           # Automatic, the provider's two
    box.setCurrentIndex(box.findData(cn.NO_LIMIT))
    assert shown(d, more)
    assert cn.REC_MORE_KEY not in d.values()["options"]
    more.setChecked(True)
    assert d.values()["options"][cn.REC_MORE_KEY] == "true"
    more.setChecked(False)
    assert cn.REC_MORE_KEY not in d.values()["options"]

def test_local_guide_choice_is_device_only_and_clear_restores_url(settings, tmp_path, monkeypatch):
    from dopeiptv.core import guide_files
    from dopeiptv.ui import file_pick
    pl = {"id": "p", "kind": "m3u", "name": "TV", "server": "https://example.test/tv",
          "epg_url": "https://example.test/tv.xml"}
    store = Store(pl)
    page = source_page(pl, nerd_on=False, store=store, settings=settings)
    picker = page.guide_file
    assert tab_of(page, picker) == "guide"
    local = str(tmp_path / "guide with spaces.xml.gz")
    # Selection is lexical. The file is actually read off the UI thread.
    monkeypatch.setattr(file_pick, "open_file", lambda *a, **kw: local)
    picker.pick.click()
    assert page.guide_dirty() and not page.epg_url.isEnabled()
    assert not guide_files.chosen(settings, pl)
    assert page.commit() and not page.guide_dirty()
    assert guide_files.chosen(settings, pl) == local
    assert not store.updates and local not in str(page.values())
    page.leave()
    page = source_page(pl, nerd_on=True, store=store, settings=settings)
    assert page.guide_file.path == local and not page.epg_url.isEnabled()
    monkeypatch.setattr(file_pick, "open_file", lambda *a, **kw: "")
    page.guide_file.pick.click()
    assert not page.guide_dirty() and page.guide_file.path == local
    page.guide_file.clear.click()
    assert page.guide_dirty() and page.epg_url.isEnabled()
    assert page.commit() and not guide_files.chosen(settings, pl)
    assert page.values()["epg_url"] == pl["epg_url"]


@pytest.mark.parametrize("path", [r"J:\TV Links\masq.xml", "C:/Downloads/test.xml", "file:///test.xml",
                                  "/mnt/shows/guide.xml"])
def test_typed_file_is_not_a_guide_url_and_requires_explicit_picker(settings, monkeypatch, path):
    from dopeiptv.core import guide_files
    from dopeiptv.ui import dialogs, file_pick
    dlg = dialogs.PlaylistDialog(prefill={"kind": "m3u", "server": "https://example.test/tv"})
    dlg.epg_url.setText(path)
    assert dlg.problem() == (tr("guide_file_label"), tr("guide_file_need_picker"), "guide")
    assert not dlg.guide_file.path and not settings.contains(guide_files.KEY)
    selected = "J:/TV Links/masq.xml"
    monkeypatch.setattr(file_pick, "open_file", lambda *a, **kw: selected)
    dlg.guide_file.pick.click()
    assert dlg.problem() is None and not dlg.epg_url.text()
    assert not settings.contains(guide_files.KEY)
    added = dict(dlg.values(), id="new")
    dialogs.save_guide_choice(dlg, settings, added)
    assert guide_files.chosen(settings, added) == selected and selected not in str(added)


def test_changing_only_the_guide_keeps_the_connected_client(settings, tmp_path, monkeypatch):
    from functools import partial
    from types import SimpleNamespace
    from dopeiptv.ui import file_pick, main_window
    from dopeiptv.ui.mw_settings import _SettingsSources

    pl = {"id": "p", "kind": "m3u", "name": "TV", "server": "https://example.test/tv",
          "epg_url": "https://example.test/tv.xml"}
    store = Store(pl)
    store.active_id = pl["id"]
    store.active = lambda: store.get(store.active_id)
    local = str(tmp_path / "guide.xml")
    monkeypatch.setattr(file_pick, "open_file", lambda *a, **kw: local)
    monkeypatch.setattr(main_window, "epg_cache_path", lambda _: str(tmp_path / "cache.xml"))
    requests = []
    client = object()
    win = SimpleNamespace(playlist_store=store, settings=settings, client=client,
                          _guide_progress=lambda _: None, _guide_extra=lambda _: None,
                          _search_rules_check=lambda: None, _xs_sources_changed=lambda: None,
                          _info_cache={}, _epg_delay_minutes=lambda: 60,
                          _guide_grid=None, _load_guide=lambda force: requests.append(force))
    win._replace_guide = partial(main_window.MainWindow._replace_guide, win)
    handlers = _SettingsSources(win, None, None, {}, lambda: False)
    # No switch_playlist, no authentication, not even if autosave ran first.
    page = source_page(pl, nerd_on=False, store=store, settings=settings,
                       left=partial(handlers.left, old_guide=""))
    page.guide_file.pick.click()
    assert page.commit()
    page.leave()
    assert win.xmltv.client is client and win.xmltv.local_file == local
    assert win.xmltv.delay_minutes == 60 and requests == [True]
    page = source_page(pl, nerd_on=False, store=store, settings=settings,
                       left=partial(handlers.left, old_guide=local))
    page.guide_file.clear.click()
    page.leave()
    assert win.xmltv.client is client and not win.xmltv.local_file
    assert win.xmltv.custom_url == pl["epg_url"] and requests == [True, False]
    assert not store.updates


def test_stored_source_guide_change_does_not_replace_demo_or_explore(settings, tmp_path, monkeypatch):
    from functools import partial
    from types import SimpleNamespace
    from dopeiptv.core import guide_files
    from dopeiptv.ui import file_pick
    from dopeiptv.ui.mw_settings import _SettingsSources

    pl = {"id": "p", "kind": "m3u", "name": "TV", "server": "https://example.test/tv"}
    store = Store(pl)
    store.active_id = pl["id"]
    local = str(tmp_path / "guide.xml")
    monkeypatch.setattr(file_pick, "open_file", lambda *a, **kw: local)
    changes = []
    win = SimpleNamespace(playlist_store=store, settings=settings, _no_own_source=lambda: True,
                          _replace_guide=lambda: changes.append("replace"),
                          _load_guide=lambda force: changes.append(force), _guide_grid=None)
    handlers = _SettingsSources(win, None, None, {}, lambda: False)
    page = source_page(pl, nerd_on=False, store=store, settings=settings,
                       left=partial(handlers.left, old_guide=""))
    page.guide_file.pick.click()
    page.leave()
    assert guide_files.chosen(settings, pl) == local
    assert changes == []

    # Changing the file of an inactive source updates both cross-source
    # views, but never replaces the current source's own guide.
    win._no_own_source = lambda: False
    store.active_id = "other"
    win._search_rules_check = lambda: changes.append("search")
    win._xs_sources_changed = lambda: changes.append("all")
    handlers.left("p", False, old_guide="")
    assert changes == ["search", "all"]
