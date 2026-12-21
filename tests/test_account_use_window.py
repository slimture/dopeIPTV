"""The "your account seems to be playing on another device" message in the
real window (ui/mw_account_use.py): it comes in the place of the plain
sentence, once, as a card without a picture and a strip over one; it goes
with a steady picture, another channel, Stop or an answer; the account is
asked off the window's thread, never a stream, and a late answer is dropped;
the app's own connections are named instead; the home server's streams, a box
and offline mode are left alone. The player's play() is stood in for (each
call is one opening), and the clock is the test's own."""
from __future__ import annotations

import pytest

from tests.test_home_watch import _child

_CODE = r"""
import json, os, sys, tempfile
from PyQt6.QtCore import QSettings
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tempfile.mkdtemp())
from PyQt6.QtWidgets import QApplication
app = QApplication.instance() or QApplication([])
from dopeiptv.core.account_use import AccountUse
from dopeiptv.core.connections import Use
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.i18n import tr
from dopeiptv.providers.client import make_client
from dopeiptv.ui import main_window as mw
from dopeiptv.ui import mw_account_use as mau

s = QSettings(os.path.join(tempfile.mkdtemp(), "s.ini"), QSettings.Format.IniFormat)
s.setValue("check_updates", "false")
store = PlaylistStore(s)
pl = store.add({"name": "One", "server": "http://panel.invalid", "username": "u-name",
                "password": "p-word"})
box = store.add({"name": "Box", "server": "http://box.invalid", "kind": "enigma2"})
store.set_active(pl["id"]) if hasattr(store, "set_active") else None
client = make_client(pl)
asked = []
client.account_info = lambda *a, **k: asked.append(1)
w = mw.MainWindow(client, s, store)
if w.player is None:
    print("SKIP: no embedded player here")
    sys.exit(0)
w.show()
p = w.player
later = []                      # the account's questions, answered when a scene says so
why = []                        # what the diagnosis would be told
mau.run_async = lambda pool, fn, ok, err: later.append((fn, ok))
mw.run_async = lambda pool, fn, ok, err=None, *a: why.append((getattr(fn, "__qualname__", ""), ok))
opened, at, toasts = [], [0.0], []
def play(url, *a, **k):
    opened.append(url)
    p.current_url, p._frame_told = url, False
    return True
p.play = play
p.playback_position = lambda: at[0]
w._show_toast = lambda *a, **k: toasts.append(a[0])
now = [1000.0]
w._acct()
R = {}

def note():
    a = p._an
    return [a.form, a.words["title"], a.words["body"]] if a is not None else None

def start(n=1, kind="live"):
    ext = "ts" if kind == "live" else "mkv"
    where = "live" if kind == "live" else "movie"
    w._start_playback(f"http://panel.invalid/{where}/u-name/p-word/{n}.{ext}", f"Secret title {n}", None,
                      str(n), kind, item={"stream_id": n, "name": f"Secret title {n}"},
                      start_at=0.0, to_cast=False)

def fresh(login=None, idle=100):
    w._on_player_stopped()
    p.current_url = None
    p._frame_told = False
    w._au = AccountUse(lambda: now[0])
    now[0] += idle
    del later[:], why[:], toasts[:], opened[:], asked[:]
    at[0] = 0.0
    if login:
        w._acct_login(pl, {"user_info": login})

def ran(secs, moving=True):
    for _ in range(secs):
        now[0] += 1
        if moving:
            at[0] += 1
            p._frame_told = True
        mau.tell(w, "tick")

def answer(used, most, status="Active"):
    fn, ok = later.pop(0)
    fn()
    ok({"user_info": {"status": status, "active_cons": str(used), "max_connections": str(most)}})

def refused():
    # The player's error, then what the diagnosis found.
    p.current_url = None
    w._playback_error("loading failed")

FORBIDDEN = tr("diag_forbidden", code=403)

def said_no():
    refused()
    w._acct_why(FORBIDDEN)
    w._show_stream_error(FORBIDDEN)

def scene(fn):
    fresh()
    try:
        R[fn.__name__] = fn()
    except Exception as e:
        import traceback
        R[fn.__name__] = "failed: " + traceback.format_exc()[-1500:]
"""


@pytest.fixture(scope="module")
def got(tmp_path_factory):
    return _child(_CODE + r"""
@scene
def refused_start():
    start()
    said_no()
    before = note()
    plain = not w.stream_error.isHidden()
    answer(1, 1)
    card = note()
    up = [not w.stream_error.isHidden(), p._ld is not None and p._ld.isVisible() if hasattr(p, "_ld") else False,
          p.center_btn.isVisible()]
    # Said again by the next try, which must neither wipe nor double it.
    was = p._an
    w._reconnect_key = "1"; start(); during = p._an is was
    said_no()
    return dict(before=before, plain=plain, card=card, up=up, during=during, after=p._an is was,
                sentence=not w.stream_error.isHidden(), asked=len(asked), left=len(later))

@scene
def strip_then_card_then_steady():
    w._acct_login(pl, {"user_info": {"status": "Active", "active_cons": "1", "max_connections": "1"}})
    start(); ran(8)
    n = len(opened)
    w._acct_ended()
    answer(1, 1)
    gone = note()
    ran(4); running = note()
    ran(10); still = note()
    ran(12); steady = note()
    return dict(gone=gone, running=running, still=still, steady=steady, opened=len(opened) - n)

@scene
def one_drop_only():
    start(); ran(8)
    w._acct_ended(); answer(1, 1)
    return note()

@scene
def another_channel():
    start(); said_no(); answer(1, 1); first = note()
    start(2)
    return [first, note()]

@scene
def stop():
    start(); said_no(); answer(1, 1); first = note()
    w._on_player_stopped()
    return [first, note()]

@scene
def go_on():
    start(); said_no(); answer(1, 1)
    first = note(); n = len(opened)
    p.account_answered.emit(True)
    away = note()
    for _ in range(3):
        now[0] += 5
        refused(); w._acct_why(FORBIDDEN)
    kept = note(); played = len(opened) - n
    start(2); start(1); now[0] += 100; said_no()
    if later: answer(1, 1)
    return dict(first=first, away=away, kept=kept, played=played, again=note())

@scene
def stop_here():
    start(); said_no(); answer(1, 1); first = note()
    hit = []; p.stop_btn.clicked.connect(lambda: hit.append(1))
    p.account_answered.emit(False)
    return [first, note(), len(hit)]

@scene
def late_answer():
    start(); said_no(); start(2)
    answer(5, 1)
    return note()

@scene
def own_named():
    real = w._conn_uses
    w._conn_uses = lambda **k: [Use("recording", pl["id"])]
    try:
        start(); said_no(); answer(1, 1)
        return note()
    finally:
        w._conn_uses = real

@scene
def several():
    start(); said_no(); answer(3, 3)
    return note()

@scene
def no_figures():
    start()
    for _ in range(3):
        ran(8); w._acct_ended()
        if later:
            fn, ok = later.pop(0); fn(); ok({})
    return note()

@scene
def expired():
    start(); refused(); answer(0, 1, "Expired")
    text = "This account has expired"
    w._show_stream_error(text)
    return [note(), not w.stream_error.isHidden()]

@scene
def film():
    w._acct_login(pl, {"user_info": {"status": "Active", "active_cons": "1", "max_connections": "1"}})
    start(7, "movie"); ran(8)
    at[0] = 400.0
    mau.tell(w, "dropped"); answer(1, 1)
    return note()

@scene
def contested():
    start(); w._tell_contested()
    covered = list(toasts), len(why)
    w._au_via_server = True
    n = len(why); w._tell_contested()
    return dict(covered=covered[0], uncovered=len(why) - n)

@scene
def not_ours():
    out = {}
    start(); w._au_via_server = True; refused(); out["server"] = [note(), len(later)]
    fresh(); start(); w._offline = lambda: True; refused(); out["offline"] = [note(), len(later)]
    del w._offline
    fresh(); start(); real = w._conn_player_source; w._conn_player_source = lambda: box["id"]
    refused(); out["box"] = [note(), len(later)]; w._conn_player_source = real
    return out

@scene
def asked_at_most_once_a_minute():
    start()
    for _ in range(12):
        ran(1, False); refused(); w._acct_why(FORBIDDEN)
        while later:
            answer(0, 1)
    return len(asked)

@scene
def tv_keys():
    start(); said_no(); answer(1, 1)
    p.show(); w._tv_on = True; w._acct_refresh()
    an = p._an; an.show()
    first = an.chosen(); took = []
    for action in ("right", "left", "digit_1"):
        took.append(p.account_notice_key(action) if an.isVisible() else None)
    said = []; p.account_answered.connect(said.append)
    ok = p.account_notice_key("ok") if an.isVisible() else None
    w._tv_on = False
    return dict(first=bool(first), took=took, ok=ok, said=said, note=note())

@scene
def above_the_tv_bar():
    start(); said_no(); answer(1, 1)
    w._au_running = True
    p.show(); w._acct_refresh()
    from dopeiptv.ui.tv_widgets import TvInfoBar
    low = p._an.geometry().bottom()
    bar = w._tv_info = TvInfoBar(p)
    bar.place(p.rect()); bar.show(); w._acct_refresh()
    top = p._an.geometry().bottom(), bar.geometry().top()
    seen = bar.isVisible()
    bar.hide(); w._acct_refresh()
    return dict(seen=seen, over=top[0] <= top[1], moved=top[0] < low, back=p._an.geometry().bottom() == low)

@scene
def words():
    return dict(title=tr("acct_title"), one=tr("acct_body_one"), three=tr("acct_body_many", n=3),
                unknown=tr("acct_body_unknown"), own=tr("conn_count_own", own=1, max=1))
print("RESULT" + json.dumps(R, default=str), flush=True)
os._exit(0)
""", tmp_path_factory)


def _shown(note, form, title, body):
    assert note == [form, title, body]


def test_a_refused_start_puts_the_card_in_the_sentences_place(got):
    r, t = got["refused_start"], got["words"]
    assert r["before"] is None                      # not before the account answered
    assert r["plain"]                               # until then the plain sentence
    _shown(r["card"], "card", t["title"], t["one"])
    assert r["up"] == [False, False, False]         # nothing beside it or behind it


def test_a_retry_neither_wipes_nor_doubles_the_card(got):
    r = got["refused_start"]
    assert (r["during"], r["after"], r["sentence"]) == (True, True, False)
    assert (r["asked"], r["left"]) == (1, 0)


def test_the_strip_over_a_running_picture_goes_after_twenty_steady_seconds(got):
    r, t = got["strip_then_card_then_steady"], got["words"]
    _shown(r["gone"], "card", t["title"], t["one"])
    assert r["running"][0] == r["still"][0] == "strip"
    assert r["steady"] is None
    assert r["opened"] == 0                         # it opens nothing itself


def test_one_drop_on_an_account_only_the_app_uses_says_nothing(got):
    assert got["one_drop_only"] is None


@pytest.mark.parametrize("scene", ["another_channel", "stop"])
def test_another_channel_and_stop_take_it_down(got, scene):
    first, after = got[scene]
    assert first and after is None


def test_continue_here_keeps_it_away_for_that_channel(got):
    r = got["go_on"]
    assert r["first"] and r["away"] is None and r["kept"] is None
    assert r["played"] <= 1                         # Play once more, where the app had given up
    assert r["again"]                               # a new start is a new start


def test_stop_here_is_the_stop_button(got):
    first, after, pressed = got["stop_here"]
    assert first and after is None and pressed == 1


def test_a_late_answer_is_dropped(got):
    assert got["late_answer"] is None


def test_the_apps_own_connections_are_named_instead(got):
    note, t = got["own_named"], got["words"]
    assert note[:2] == ["card", t["own"]] and t["title"] not in note


def test_the_words_follow_the_account(got):
    t = got["words"]
    _shown(got["several"], "card", t["title"], t["three"])
    _shown(got["no_figures"], "card", t["title"], t["unknown"])


def test_an_account_that_ended_keeps_its_own_sentence(got):
    assert got["expired"] == [None, True]


def test_a_film_that_breaks_off_is_covered(got):
    assert got["film"] and got["film"][0] == "card"


def test_the_old_note_is_only_for_what_this_does_not_cover(got):
    assert got["contested"] == {"covered": [], "uncovered": 1}


def test_the_home_server_a_box_and_offline_mode_are_left_alone(got):
    assert got["not_ours"] == dict.fromkeys(("server", "offline", "box"), [None, 0])


def test_the_account_is_asked_at_most_once_a_minute(got):
    assert got["asked_at_most_once_a_minute"] == 1


def test_the_remotes_keys_move_and_answer(got):
    r = got["tv_keys"]
    assert r["first"] and r["took"] == [True, True, False]
    assert r["ok"] is True and r["said"] == [True] and r["note"] is None


def test_the_strip_stays_above_tv_modes_info_bar(got):
    assert got["above_the_tv_bar"] == dict.fromkeys(("seen", "over", "moved", "back"), True)
