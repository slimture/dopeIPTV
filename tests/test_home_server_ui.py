"""The desktop as the home server's remote, in the window (ui/mw_home_server.py)
against the real API: Settings > Home server pairs by the code (the code not
kept), asks the status only while the page shows, Forget takes the pairing
away there too; the server's recordings in Recordings as a library beside
this computer's (LIBRARY, the server's pill in the header), played through
the relay (held while the player has it loaded, closed as that ends); a
programme recorded on the server, then given new times and cancelled from
Recordings; none of it for a kids profile."""
from __future__ import annotations

import os
import subprocess
import sys
import time

import pytest

from tests import test_server_api as base
from tests import test_server_link as link
from tests.test_server_api_rec import _old

served = base.served
server = link.server
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_CHILD = r"""
import json, os, sys, tempfile, time, urllib.request
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings, Qt, QTimer
from PyQt6.QtWidgets import QApplication, QDialog, QLabel, QLineEdit, QMenu, QPushButton

port, code, data_len = int(sys.argv[1]), sys.argv[2], int(sys.argv[3])
_tmp = tempfile.mkdtemp()
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, _tmp)
from dopeiptv.core._lazy_requests import requests as rq
def offline(*_a, **_k):
    raise OSError("offline in the test")
rq.get = offline
from dopeiptv.core import server_link as sl
_pair = sl.pair
sl.pair = lambda a, c, n, kind="desktop": _pair(a, c, n, kind, rounds=1000)
from dopeiptv.i18n import tr
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import message_box
from dopeiptv.ui import main_window as mw_mod
from dopeiptv.ui.main_window import MainWindow
from dopeiptv.ui.settings_ui import SettingsShell

app = QApplication.instance() or QApplication([])
settings = QSettings(os.path.join(_tmp, "s.ini"), QSettings.Format.IniFormat)
settings.setValue("home_enabled", "false")
mw_mod.launch_player = lambda *a, **k: None
w = MainWindow(DemoClient(), settings)
w.cover.resolver = None
w.resize(1300, 860)
w.show()

def settle(cond, secs=20, what=""):
    end = time.time() + secs
    while not cond() and time.time() < end:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()
    assert cond(), "timed out: " + what

# -- nothing of it before pairing but its page -----------------------------------------
assert w._hs_paired() is None and not w._rec_srv_offered()
assert not w._hs_takes("p1")

# -- Settings > Home server: pairing by the code ---------------------------------------
def pair_form(win):
    # "Use a server you already have": the form in a window of its own.
    win.show()
    find = next(b for b in win.findChildren(QPushButton) if b.text() == tr("hs_find"))
    settle(find.isEnabled, what="the search the form starts as it opens")
    address, code_edit, name = win.findChildren(QLineEdit)[:3]
    address.setText(f"127.0.0.1:{port}")
    code_edit.setText(code)
    next(b for b in win.findChildren(QPushButton) if b.text() == tr("hs_pair")).click()
    assert code_edit.text() == "", "the code is not kept in the field"
    settle(lambda: w._hs_paired() is not None, what="paired")
    assert not win.isVisible(), "the window closes once paired"
    return 1

def pair_page(dlg):
    dlg.show()
    shell = dlg.findChild(SettingsShell)
    page = next(p for p in shell.pages if p.key == "home_server")
    shell.show_page("home_server")
    settle(lambda: page.isVisible(), what="the page")
    buttons = {b.text(): b for b in page.findChildren(QPushButton)}
    assert not buttons[tr("hs_forget")].isVisibleTo(page), "no Forget before pairing"
    uses = [b for b in page.findChildren(QPushButton) if b.text() == tr("srv_start_use_btn")
            and b.isVisibleTo(page)]
    assert len(uses) == 1, "the choice: use a server you already have, once"
    use = uses[0]
    use.click()
    labels = [l for l in page.findChildren(QLabel) if l.textFormat() == Qt.TextFormat.PlainText]
    settle(lambda: any(tr("hs_status_tuners", used=0, total=2).split(":")[0] in l.text()
                       for l in labels), what="the status")
    assert not use.isVisibleTo(page) and buttons[tr("hs_forget")].isVisibleTo(page)
    timer = page.findChild(QTimer, "hs_status_timer")
    assert timer.isActive(), "asked on after pairing while the page shows"
    # A standard record pairing and an admin both see device names.
    def watching():
        return [l.text() for l in page.findChildren(QLabel) if l.isVisibleTo(page)]
    settle(lambda: tr("hsw_h_channel", device="Kitchen", channel="News") in watching(),
           what="the active channel")
    assert tr("hs_status_private") in watching()
    assert not any("Secret" in text or "Idle" in text for text in watching())
    if w.player is not None:
        joined = []
        w._hsw_shown = lambda source, then: then({"7": {"stream_id": 7, "name": "News"}})
        w.play_live_channel = joined.append
        join = next(b for b in page.findChildren(QPushButton)
                    if b.accessibleName() == tr("hsw_join", channel="News"))
        join.click()
        assert joined == [{"stream_id": 7, "name": "News",
                           "_hs_join": (w._hs_paired().sid, "p1", "7")}]
        del w.play_live_channel, w._hsw_shown
    dlg.hide()
    assert not timer.isActive(), "not while the page is not on screen"
    return 0

def pairing(dlg):
    return pair_page(dlg) if dlg.findChild(SettingsShell) is not None else pair_form(dlg)

QDialog.exec = pairing
w._conn_source = lambda: "p1"
w.open_settings(at_page="home_server")
p = w._hs_paired()
assert p is not None and p.may("record") and p.host == "127.0.0.1"
assert p.may("admin") == (sys.argv[4] == "admin")
assert w._playlist_btn.server and p.name in w._playlist_btn.toolTip()
card = w._hs_card
settle(lambda: card.isVisible() and card.channel.text() == "News", what="idle video area")
assert w._det.layout().indexOf(card) == 1 and card.devices.text() == "Kitchen"
assert len(w._hs_activity_rows) == 1 and card.next.isHidden()
assert w._hs_activity_timer.isActive()
menu = QMenu(w)
w._fill_playlist_menu(menu)
entry = next(a for a in menu.actions() if p.name in a.text())
assert entry.menu() and tr("hs_title") in entry.text()
assert not any("Kitchen" in a.text() or tr("srv_watching") in a.text() for a in menu.actions())
sub = entry.menu()
sub.popup(w.pos())
settle(lambda: any("Kitchen" in a.text() and "News" in a.text() for a in sub.actions()),
       what="the Me server submenu shows live channels")
assert not any("Secret" in a.text() or "Idle" in a.text() for a in sub.actions())
if w.player is not None:
    joined = []
    w._hsw_shown = lambda source, then: then({"7": {"stream_id": 7, "name": "News"}})
    w.play_live_channel = joined.append
    next(a for a in sub.actions() if "Kitchen" in a.text()).trigger()
    assert joined[0]["_hs_join"] == (p.sid, "p1", "7")
    assert card.join.isVisible()
    w._conn_source = lambda: "separately-added"
    w._hs_activity_draw()
    assert card.join.isVisible()
    card.join.click()
    assert joined[1] == joined[0]
    w._conn_source = lambda: "p1"
    del w.play_live_channel, w._hsw_shown
sub.close()
# A fresh status can arrive in a different order or after the lock
# closed. It must neither steal the current selection nor revive a title.
settle(lambda: not w._hs_activity_busy)
replies = []
w._hsw_job = lambda work, done, failed: replies.append(done)
def activity(*rows):
    w._hs_activity_refresh()
    replies.pop()(sl.Status(channels=rows))

news = w._hs_activity_rows[0]
host = sl.Watching("Sports", source="p1", stream="8", shared=True, follow="host",
                   joinable=False, programme="<b>Final</b>")
activity(news, host)
assert card.next.isVisible() and card.channel.text() == "News"
card.next.click()
assert card.channel.text() == "Sports" and card.join.isHidden() and not card.here.isVisible()
assert card.note.isVisible() and card.note.text() == tr("hs_unshared")
assert card.programme.text() == "<b>Final</b>" and card.programme.textFormat() == Qt.TextFormat.PlainText
activity(host, news)
assert card.channel.text() == "Sports" and card.dots.place() == (0, 2)
if w.player is not None:
    from dataclasses import replace
    activity(replace(host, joinable=True))
    assert card.join.isVisible() and card.here.isVisible() == p.may("control")
    w.player.show()
    assert card.isHidden() and not w._hs_activity_timer.isActive()
    w._hs_activity_sync()
    activity(host)
    assert card.isVisible() and w.player.isHidden()
    activity()
    assert card.isVisible() and w.player.isHidden() and w._hs_activity_timer.isActive()
    assert card.join.isHidden() and not card.here.isVisible() and card.channel.isHidden()
    assert card.programme.text() == tr("toast_nothing_playing") and p.name == card.pill.name()
    w._hs_activity_refresh()
    replies.pop()(None)
    assert card.isHidden() and not w.player.isHidden() and w._hs_activity_timer.isActive()
    activity(news)
    assert card.isVisible() and w.player.isHidden() and card.note.isHidden() and card.channel.isVisible()
w._hs_activity_refresh()
w._profile_kids = lambda: True
w._update_playlist_btn()
replies.pop()(sl.Status(channels=(host,)))
assert card.isHidden() and not w._hs_activity_timer.isActive() and not w._hs_activity_rows
assert not card.channel.text() and not card.programme.toolTip()
del w._hsw_job
del w._profile_kids
w._update_playlist_btn()
settle(card.isVisible, what="adult profile again")
del w._conn_source
assert str(settings.value("home_server_token")).startswith("dpt1_")
assert p.token not in str(settings.value("home_server"))

# -- Recordings: the server's, a library beside this computer's (as Music's) ---------------
from dopeiptv.ui import mw_rec_server as rs
from dopeiptv.ui.mw_music_server import COUNT_ROLE
assert w._show_place("rec") is True
libs = w._rec_side_libs
settle(libs.isVisible, what="LIBRARY in Recordings")
assert [libs.item(i).text() for i in range(libs.count())] == [
    tr("set_card_this_computer"), tr("hs_title") + " · " + p.name]
assert libs.item(1).data(COUNT_ROLE) == 1 and libs.currentRow() == 0
cats = [w.cat_list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(w.cat_list.count())]
assert "__server__" not in cats and cats[:3] == [None, "__jobs__", "__upcoming__"]
w._rec_side_lib_pick(libs.item(1))
assert w._rec_server_shown() and libs.currentRow() == 1
assert settings.value(rs.LIB_KEY) == rs.SERVER
settle(lambda: any(r.get("_srv") for r in w.all_items), what="the server's recordings")
it = next(r for r in w.all_items if r.get("_srv"))
assert it["_srv"].startswith("r_") and it["name"] == "News"
from dopeiptv.ui.media_cards import is_heading
settle(lambda: w._rp_page is not None and any(not is_heading(c) for c in w._rp_page.view.items()),
       what="its card")
card = next(c for c in w._rp_page.view.items() if not is_heading(c))
w._rp_dress(card)
assert tr("hs_rec_where") not in card.line, "its library's header says it"
page = w._rp_page
assert page.header.badge_shown() and page.origin.name() == p.name
assert tr("music_srv_via") in page.header._count_full, page.header._count_full
played = []
w._start_playback = lambda url, title, icon, key, kind, **k: played.append((url, key, kind))
w.play_item(it)
assert played and played[0][2] == "recording" and played[0][1].startswith("srv:" + p.sid)
url = played[0][0]
assert url.startswith("http://127.0.0.1:") and p.token not in url
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
with opener.open(urllib.request.Request(url, headers={"Range": "bytes=0-9"}), timeout=10) as r:
    assert r.status == 206 and len(r.read()) == 10
# held while the player has it loaded (a long pause), closed as it ends
from types import SimpleNamespace
relay = w._hs_relay
assert relay.held and w._hs_hold_timer.isActive()
settle(relay.idle, what="the relay's request ended")
real_player = w.player
w.player = SimpleNamespace(current_url=url)
w._hs_hold_look()
assert relay.held and relay.running and w._hs_relay is relay
w.player = SimpleNamespace(current_url=None)
w._hs_hold_look()
w.player = real_player
assert not relay.held and not relay.running and w._hs_relay is None
assert not w._hs_hold_timer.isActive()

# -- a programme recorded on the server ---------------------------------------------------
w._rec_source = lambda: {"source": "p1", "source_kind": "xtream"}
settle(lambda: "p1" in w._hs_served(), what="the served sources")
assert w._hs_takes("p1")
here = []
start = int(time.time()) + 7200
asked = []
w._choice_dialog = lambda title, *a, **k: asked.append(title) or 0
assert w._hs_record_programme({"stream_id": 1, "name": "One"}, "News at Nine", start,
                              start + 1800, lambda: here.append(1))
assert asked == [tr("hs_one_conn_title")], "no limit known here: asked first"
settle(lambda: any(j.get("title") == "News at Nine"
                   for j in sl.request(p, "GET", "/api/v1/jobs").get("items", [])),
       what="the job on the server")
assert not here
# ... and in the server's library: what it is to record, cancelled there
w._rec_srv_look(force=True)
settle(lambda: any(j.title == "News at Nine" and j.state == "scheduled"
                   for j in w._rec_srv[2]), what="its job in Recordings")
w._rp_now_refresh()
now = [c for c in page.now.cards() if c.title == "News at Nine"]
assert now and isinstance(now[0].data.get("_srvjob"), dict)
w._ask_job_times = lambda title, a, b: (start + 60, start + 1860)
w._rec_srv_times(now[0].data)
settle(lambda: any(j.title == "News at Nine" and j.start == start + 60 for j in w._rec_srv[2]),
       what="new times there")
w._rec_srv_cancel(now[0].data)
settle(lambda: all(j.state == "cancelled" for j in w._rec_srv[2] if j.title == "News at Nine"),
       what="cancelled there")
settings.setValue(sl.K_RECORD, "false")
assert not w._hs_takes("p1"), "Record on the server turned off"
settings.setValue(sl.K_RECORD, "true")

# -- a kids profile sees none of it ---------------------------------------------------------
w._profile_kids = lambda: True
assert not w._rec_srv_offered()
w._rec_srv_look()
assert not w._rec_side_libs.isVisible() and not w._rec_server_shown()
del w._profile_kids

# -- Forget: taken away on the server too ---------------------------------------------------
message_box.confirm = lambda *a, **k: True

def forget_page(dlg):
    dlg.show()
    shell = dlg.findChild(SettingsShell)
    page = next(p for p in shell.pages if p.key == "home_server")
    shell.show_page("home_server")
    timer = page.findChild(QTimer, "hs_status_timer")
    settle(lambda: page.isVisible() and timer.isActive(), what="asked while shown")
    buttons = {b.text(): b for b in page.findChildren(QPushButton)}
    buttons[tr("hs_forget")].click()
    assert not timer.isActive(), "Forget stops the asking"
    settle(lambda: w._hs_paired() is None, what="forgotten")
    dlg.hide()
    return 0

QDialog.exec = forget_page
w.open_settings(at_page="home_server")
assert settings.value("home_server_token") in (None, "")
assert not w._playlist_btn.server and w._hs_card.isHidden() and not w._hs_activity_timer.isActive()
gone = None
for _ in range(200):
    try:
        sl.status(p)
    except sl.LinkError as e:
        gone = e.code
        break
    app.processEvents()
    time.sleep(0.02)
assert gone == sl.GONE, gone
print("HOME_SERVER_UI_OK", flush=True)
os._exit(0)
"""


@pytest.mark.parametrize("scope", ["record", "admin"])
def test_the_window_pairs_lists_plays_records_and_forgets(server, monkeypatch, scope):
    api, _fake, root = server
    monkeypatch.setattr(api.home.restream, "status", lambda: {
        "tuners": 2, "in_use": 1,
        "channels": [{"source": "p1", "stream": "7", "name": "News",
                      "viewers": [{"device": "Kitchen"}]},
                     {"name": "Secret", "private": True},
                     {"name": "Idle", "viewers": []}]})
    data = bytes(range(256)) * 40
    _old(root / "news.mp4", data, info={"title": "News", "channel": "One",
                                        "start": int(time.time()) - 7200})
    offer = api.new_pairing((scope,), False, by="a test")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    out = subprocess.run([sys.executable, "-c", _CHILD, str(api.port), offer.code,
                          str(len(data)), scope], cwd=_REPO_ROOT, env=env, capture_output=True,
                         text=True, timeout=240)
    assert "HOME_SERVER_UI_OK" in out.stdout, out.stdout[-2000:] + out.stderr[-4000:]
    assert offer.code not in out.stdout + out.stderr
