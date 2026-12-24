"""A pairing the server no longer takes, or a server with a new key or a new
address, in the window (ui/mw_home_server.py, mw_home_activity.py,
mw_home_watch.py, mw_home_controls.py): said in the words that help - pair
again -, the reconnect that can never come back ended, nothing asked on with
a dead pairing, nothing of the old pairing left for the new one, control
granted there learnt within a minute, and the code typed kept where it was
never used."""
from __future__ import annotations

from tests.test_home_watch import _PRE, _child

_END = r"""
print("RESULT" + json.dumps(r), flush=True)
os._exit(0)
"""


def test_a_play_with_a_dead_pairing_says_pair_again_and_ends_its_reconnect(tmp_path_factory):
    r = _child(_PRE + r"""
from dopeiptv.ui.mw_home_server import error_words
gone, key = error_words("gone"), error_words("wrong_key")
assert w._hs_failed_words(sl.LinkError(sl.GONE, 401)) == gone
assert w._hs_failed_words("busy") == w._hs_failed_words() == tr("hs_screen_failed")
r["words"] = [gone, key, tr("hsw_play_here_cost")]
for name, code in (("gone", sl.GONE), ("key", sl.WRONG_KEY)):
    reset()
    answers["open"] = [sl.LinkError(code, 401)]
    start(2)
    run_jobs()
    r[name] = state()
    reset()
    answers["open"] = [sl.LinkError(code, 401)]
    w._reconnect_off = False
    w._playing_key = 2
    w._reconnect_key = 2
    start(2)
    run_jobs()
    r[name + "_reconnect"] = dict(state(), off=bool(w._reconnect_off),
                                  held=w._hsw_held is not None)
    # A film, told as a direct hold first.
    reset()
    w._hsw_counts = None
    sw.counts = lambda p, code=code: (_ for _ in ()).throw(sl.LinkError(code, 401))
    w._start_playback(FILM_URL, "Film", None, 9001, "vod", item=FILM)
    run_jobs()
    r[name + "_film"] = state()
    # The account looked at first, before anything opens.
    for reconnect in (False, True):
        reset()
        w._reconnect_off = False
        w._hs_accounts = None
        w._hs_account_key = lambda p, local: (p, local, "tag")
        sl.match_live_account = lambda p, tag, code=code: (_ for _ in ()).throw(
            sl.LinkError(code, 401))
        assert w._hs_check_account(paired, resume=lambda: None, reconnect=reconnect)
        run_jobs()
        r[f"{name}_account_{int(reconnect)}"] = dict(state(), off=bool(w._reconnect_off))
    del w._hs_account_key
""" + _END, tmp_path_factory)
    gone, key, cost = r["words"]
    for name, words in (("gone", gone), ("key", key)):
        for what in (name, name + "_film"):
            [q] = r[what]["choice"]
            assert q["body"] == f"{words} {cost}" and r[what]["plays"] == [], what
        said = r[name + "_account_0"]
        assert words in said["error"] + said["toast"], said
        assert r[name + "_account_1"]["off"] is (name == "gone")
        assert words in r[name + "_account_1"]["error"] + r[name + "_account_1"]["toast"]
    rc = r["gone_reconnect"]
    assert rc["off"] and not rc["held"] and rc["error"] == [gone] and gone in rc["status"]
    assert rc["plays"] == [] and rc["choice"] == []
    rc = r["key_reconnect"]
    assert rc["held"] and not rc["off"] and key in rc["status"], "held as any that does not answer"


def test_nothing_is_asked_with_a_dead_pairing_and_a_new_one_starts_afresh(tmp_path_factory):
    r = _child(_PRE + r"""
import dataclasses
from dopeiptv.ui import mw_home_server as hs
asked = []
sl.activity = lambda p: (asked.append(p.device), sl.Status(window_idle=True))[1]
w._hs_activity_sync()
wait_for(lambda: jobs)
run_jobs()
r["asked"], r["timer"] = len(asked), w._hs_activity_timer.isActive()

# Control granted there: learnt on its own clock while the activity is polled.
learnt = []
hs._learnt = lambda p: (learnt.append(p), None)[1]
del w._hs_learn_soon
w._hs_learn_at = time.monotonic() - 61
for _ in range(3):
    w._hs_activity_refresh()
    run_jobs()
wait_for(lambda: learnt, 5)
wait_for(lambda: False, 0.2)
r["learnt"] = len(learnt)
w._hs_learn_soon = lambda p: None

# Its device taken away there: no poll, no timer, no follow.
sl._note_dead(paired)
w._hs_activity_refresh()
n = len(asked)
w._hs_activity_sync()
r["dead"] = [w._hs_activity_timer.isActive(), len(jobs), len(asked) - n, w._hs_card.isHidden()]
w._hs_follow_poll()
w._hs_follow_check()
r["follow"] = [w._hs_follow_timer.isActive(), len(jobs)]

# Paired again: nothing remembered of how the old one did not answer.
w._hs_unmade_at = w._hsw_lost_at = time.monotonic()
w._hsw_gone = w._hsw_said_here = True
w._hs_account_tries = 3
w._hsw_reach_now().note(False)
# ... nor what it counted and was told: the same source id may be another server's.
w._hsw_counts = sw.Counts(time.monotonic(), (sw.SourceCount("p1", 0, 3),))
w._hsw_stale = {"p1": time.monotonic()}
w._hsw_direct = hw._Direct("s_" + "d" * 20, "p1", time.monotonic(), "9001")
# (two external players that still play, an older one beside the newest)
w._hsw_ext = hw._Direct("s_" + "e" * 20, "p1", time.monotonic(), "9002")
w._hsw_ext_others = [hw._Direct("s_" + "f" * 20, "p2", time.monotonic(), "9003")]
new = dataclasses.replace(paired, device="d_" + "1" * 16, token="dpt1_y")
w._hs_paired = lambda: new
w._hs_set(new)
r["fresh"] = [w._hs_unmade_at, w._hsw_lost_at, w._hsw_gone, w._hsw_said_here,
              w._hs_account_tries, w._hsw_reach_now().down(), w._hs_unmade_fresh()]
r["counts"] = [w._hsw_counts is None, w._hsw_stale is None, w._hsw_direct.sid]
r["external"] = [w._hsw_ext.sid, w._hsw_ext_others[0].sid, w._hsw_ext_held("p2")]
w._hsw_direct = w._hsw_ext = w._hsw_ext_others = None
""" + _END, tmp_path_factory)
    assert r["asked"] >= 1 and r["timer"]
    assert r["learnt"] == 1, "once a minute, not with every poll"
    assert r["dead"] == [False, 0, 0, True] and r["follow"] == [False, 0]
    assert r["fresh"] == [None, None, False, False, 0, False, False]
    assert r["counts"] == [True, True, ""], "the old server's counts never read as the new one's"
    assert r["external"] == ["", "", 0], "nor is a player told to the old one held at the new one"


def test_a_server_found_at_a_new_address_keeps_it(tmp_path_factory):
    r = _child(_PRE + r"""
import dataclasses
token = "dpt1_" + "A" * 43
p = dataclasses.replace(paired, host="192.168.1.20", token=token)
del w._hs_paired
relay.paired = p
sl.save(s, p)
w._hs_cache = None
def host():
    w._hs_cache = None
    got = w._hs_paired()
    return [got.host, got.port, got.token == token] if got else None
r["before"] = host()
w._hs_reached()
r["same"] = host()
sl._MOVED[(p.sid, p.host, p.port)] = ("192.168.1.77", 3677)
w._hs_reached()
r["moved"] = host() + [relay.paired.host, w._hs_paired() == p]
# What was learnt of it from before does not take the old address back.
w._hs_keep_learnt(dataclasses.replace(p, scopes=("watch",)))
r["learnt"] = host() + [list(w._hs_paired().scopes)]
# A home name is kept: it may lead there again.
q = dataclasses.replace(p, host="nas.local")
sl.save(s, q)
w._hs_cache = None
sl._MOVED[(q.sid, q.host, q.port)] = ("192.168.1.78", 3676)
w._hs_reached()
r["name"] = host()
""" + _END, tmp_path_factory)
    assert r["before"] == r["same"] == ["192.168.1.20", 3676, True]
    assert r["moved"] == ["192.168.1.77", 3677, True, "192.168.1.77", True]
    assert r["learnt"] == ["192.168.1.77", 3677, True, ["watch"]]
    assert r["name"] == ["nas.local", 3676, True]


def test_the_code_is_kept_where_it_was_never_used_and_the_new_pairing_first(tmp_path_factory):
    r = _child(_PRE + r"""
import dataclasses, threading
from PyQt6.QtWidgets import QDialog, QLineEdit, QPushButton
from dopeiptv.core import server_find
from dopeiptv.ui import message_box
from dopeiptv.ui.mw_home_server import error_words
from dopeiptv.ui.settings_ui import SettingsShell
server_find.search = lambda *a, **k: []
sl.status = lambda p: (_ for _ in ()).throw(sl.LinkError(sl.UNREACHABLE))
del w._hs_paired
old = dataclasses.replace(paired, host="192.168.1.20", token="dpt1_" + "A" * 43)
new = dataclasses.replace(old, device="d_" + "2" * 16, token="dpt1_" + "B" * 43)
fails = ["unreachable", "address", "not_server", "busy", "devices_full", "code",
         "refused", "expired", "wrong_server"]
order, hang = [], threading.Event()
turn = [None]

def pair(*a, **k):
    if turn[0] is None:
        return new
    raise sl.LinkError(turn[0])
sl.pair = pair

def revoke(p):
    order.append([p.device, w.settings.value(sl.K_TOKEN) == new.token])
    hang.wait(10)
sl.revoke_self = revoke

def dialog(d):
    d.show()
    if d.findChild(SettingsShell) is not None:
        shell = d.findChild(SettingsShell)
        shell.show_page("home_server")
        page = next(p for p in shell.pages if p.key == "home_server")
        next(b for b in page.findChildren(QPushButton)
             if b.text() == tr("hs_pair_again")).click()
        d.hide()
        return 0
    address, code, name = d.findChildren(QLineEdit)[:3]
    button = next(b for b in d.findChildren(QPushButton) if b.text() == tr("hs_pair"))
    address.setText("192.168.1.20")
    for f in fails + [None]:
        turn[0] = f
        code.setText("22222-33333")
        button.click()
        assert code.text() == "", "not shown while it is used"
        if f is None:
            break
        wait_for(button.isEnabled)
        words = [l.text() for l in d.findChildren(QLabel)]
        r[f] = [code.text(), error_words(f) in words]
    began = time.monotonic()
    wait_for(lambda: not d.isVisible())
    r["took"] = time.monotonic() - began
    wait_for(lambda: order)
    hang.set()
    return 1

from PyQt6.QtWidgets import QLabel
QDialog.exec = dialog
sl.save(s, old)
w._hs_cache = None
w.open_settings(at_page="home_server")
r["order"], r["kept"] = order, w._hs_paired().device
""" + _END, tmp_path_factory)
    for f in ("unreachable", "address", "not_server", "busy", "devices_full", "code"):
        assert r[f] == ["22222-33333", True], f
    for f in ("refused", "expired", "wrong_server"):
        assert r[f] == ["", True], f"{f}: the code was used"
    assert r["kept"] == "d_" + "2" * 16 and r["took"] < 5, "the old server is not waited for"
    assert r["order"] == [["d_" + "0" * 16, True]], "kept first, the old one taken away after"


def test_tv_mode_s_library_follows_the_pairing_while_it_shows(tmp_path_factory):
    """Its tab for the server came and went only as the Library was opened
    again (ui/tv_library.LibraryScreen.server_changed, called by nobody)."""
    r = _child(_PRE + r"""
import dataclasses
from dopeiptv.core import tv_library as tl
paired = dataclasses.replace(paired, host="192.168.1.20", token="dpt1_" + "A" * 43)
w.__dict__.pop("_hs_paired", None)
w._hs_set(None)
w._tvl_rows = lambda where, cat, opened, done: done([], "")
from dopeiptv.ui.tv_mode import TvPage
page = w._tv_page = TvPage(w)
scr = page.screen("library")
page.show_screen("library", focus=False)
r["none"] = [scr.libs_row.isHidden(), scr.where == tl.HERE]
w._hs_set(paired)
r["paired"] = scr.libs_row.isHidden()
scr.lib_tiles[1].click()
r["there"] = scr.where == tl.SERVER
# Made a child's device there, then this computer's own again.
w._hs_keep_learnt(dataclasses.replace(paired, scopes=("watch",), kids=True))
r["no_right"] = [scr.libs_row.isHidden(), scr.where == tl.HERE]
w._hs_keep_learnt(dataclasses.replace(paired, scopes=("watch",)))
r["right"] = scr.libs_row.isHidden()
scr.lib_tiles[1].click()
w._hs_set(None)
r["gone"] = [scr.libs_row.isHidden(), scr.where == tl.HERE, scr.cats.count() > 0]
""" + _END, tmp_path_factory)
    assert r["none"] == [True, True] and r["paired"] is False and r["there"]
    assert r["no_right"] == [True, True] and r["right"] is False
    assert r["gone"] == [True, True, True]
