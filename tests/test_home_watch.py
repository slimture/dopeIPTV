"""Watching through the home server in the window (ui/mw_home_watch.py;
docs/design/server-api.md 9, step 4), in a real window with the server's
calls stood in for (core/server_watch's open_session, end, hold_direct,
renew, counts) and the player's play() taking its live hook as the real one
does: a channel through the server, a refused channel change that leaves
the old one playing, a full account's question - Join only for a channel
the lists show - and none on a reconnect, a server that does not answer,
Stop while the server is asked, a channel the server let go of asked for
again once, a session the player could not take never opened another way,
a film told as a direct hold and asked about over a full account, the
account's connections counted with the server's, the relay kept while a
channel is read through it, and the window's close not waiting on the
server. And the player (media/embedded.py): the hook's one way played, or
refused - never the provider's address, its rewind buffer nor another
player in its place."""
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_WINDOW = r"""
import json, os, sys, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tempfile.mkdtemp())
from PyQt6.QtWidgets import QApplication
app = QApplication.instance() or QApplication([])

from dopeiptv.core import privacy
from dopeiptv.core import server_link as sl
from dopeiptv.core import server_watch as sw
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.i18n import tr
from dopeiptv.media.dvr_player import LiveHookRefused
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import main_window as mw
from dopeiptv.ui import mw_home_watch as hw

s = QSettings(os.path.join(tempfile.mkdtemp(), "s.ini"), QSettings.Format.IniFormat)
w = mw.MainWindow(DemoClient(), s, PlaylistStore(s))
if w.player is None:
    print("SKIP: no embedded player here")
    sys.exit(0)
w.show()
for _ in range(20):
    app.processEvents()

paired = sl.Paired("0" * 32, "Home", "192.0.2.50", 3676, b"\0" * 32, "d_" + "0" * 16,
                   ("admin",), False, token="dpt1_x")
w._hs_paired = lambda: paired
w._hs_served = lambda: {"p1"}
w._hs_sources_soon = lambda force=False: None
w._conn_source = lambda: "p1"
w._conn_cap = lambda account: None


class Relay:
    running = True

    def __init__(self):
        self.aliases, self.pointed, self.forgot, self.closed = {}, [], [], False
        self.busy = False

    def watch(self, sid):
        a = "w_" + format(len(self.aliases) + len(self.forgot), "020x")
        self.aliases[a] = sid
        return a

    def watch_url(self, a):
        return "http://127.0.0.1:9/" + a + "/x.ts"

    def point(self, a, sid):
        self.pointed.append([a, sid])
        self.aliases[a] = sid
        return True

    def forget(self, a):
        self.forgot.append(a)
        self.aliases.pop(a, None)

    def watching(self):
        return bool(self.aliases)

    def owns(self, url):
        return isinstance(url, str) and url.startswith("http://127.0.0.1:9/")

    def hold(self, on):
        pass

    def idle(self):
        return not self.busy

    def close(self, wait=True):
        self.closed = True


relay = Relay()
w._hs_relay = relay
w._hs_relay_for = lambda p: relay

calls, answers = [], {"open": [], "counts": None, "renew": {}}


def _open(p, source, stream, private=False, replaces=""):
    calls.append(["open", source, str(stream), bool(private), replaces])
    r = answers["open"].pop(0)
    if isinstance(r, BaseException):
        raise r
    return r


def _renew(p, sid):
    calls.append(["renew", sid])
    r = answers["renew"].get(sid, True)
    if isinstance(r, BaseException):
        raise r
    return r


def _counts(p):
    calls.append(["counts"])
    r = answers["counts"]
    if r is None:
        raise sl.LinkError(sl.UNREACHABLE)
    return r


sw.open_session = _open
sw.renew = _renew
sw.counts = _counts
sw.end = lambda p, sid: (calls.append(["end", sid]), True)[1]
sw.hold_direct = lambda p, source, private=False, title="": (
    calls.append(["hold", source, bool(private), title]), "s_" + "d" * 20)[1]

jobs = []
w._hsw_job = lambda work, done, failed: jobs.append((work, done, failed))


def run_jobs():
    while jobs:
        work, done, failed = jobs.pop(0)
        try:
            got = work()
        except Exception as e:
            failed(e)
        else:
            done(got)


said = {"choice": [], "status": [], "toast": [], "error": []}
answer = [None]


def choice(title, body, options, *a, **k):
    said["choice"].append({"title": title, "body": body, "options": [o[0] for o in options]})
    return answer[0]


w._choice_dialog = choice
real_status = w._set_status
w._set_status = lambda text, *a, **k: (said["status"].append(text), real_status(text, *a, **k))
w._show_toast = lambda text, *a, **k: said["toast"].append(text)
w._show_stream_error = lambda text, *a, **k: said["error"].append(text)
launched = []
mw.launch_player = lambda *a, **k: launched.append(a[1])
w.wake.acquire = lambda *a, **k: None
w.wake.release = lambda *a, **k: None
joined = []
w.play_live_channel = lambda it: joined.append(it.get("stream_id"))

player = w.player
plays, stopped, dvr_started = [], [], []
player.stopped.connect(lambda: stopped.append(1))
player._live_rewind_minutes = lambda: 0
player._dvr_start = lambda url, key=None: dvr_started.append(url)


def play(url, title, *a, **k):
    player.refusal = ""
    hook = player.live_hook
    src = None
    if hook is not None and not k.get("web"):
        try:
            src = hook(url, k.get("buffer_key") if k.get("local_buffer") else None)
        except LiveHookRefused:
            player.refusal = tr("hsw_not_played")
            plays.append({"url": url, "refused": True})
            return False
    player.current_url = url
    plays.append({"url": url, "source": src, "key": k.get("buffer_key")})
    return True


player.play = play

URL = {n: f"http://192.0.2.1/live/u/p/{n}.ts" for n in range(1, 7)}
ROW = {n: {"name": f"C{n}", "stream_id": n, "category_id": "demo-x"} for n in range(1, 7)}
FILM_URL = "http://192.0.2.1/movie/u/p/9001.mp4"
FILM = {"name": "Film", "stream_id": 9001, "container_extension": "mp4"}


def start(n, **k):
    w._start_playback(URL[n], f"C{n}", None, n, "live", item=ROW[n], **k)


def reset():
    jobs.clear()
    calls.clear()
    plays.clear()
    stopped.clear()
    joined.clear()
    launched.clear()
    dvr_started.clear()
    for v in said.values():
        v.clear()
    answer[0] = None


def opened(n, replaced=""):
    return sw.Opened("s_" + str(n) * 20, "K" * 22, replaced=replaced)


def full(stream, sessions=("s_" + "9" * 20,)):
    return sl.LinkError(sl.FULL, 409, error={"holders": [
        {"device": "the server", "recording": "News"},
        {"device": "Living room TV", "channel": f"C{stream}", "source": "p1",
         "stream": str(stream), "sessions": list(sessions)}]})


def wait_for(test, secs=10.0):
    end = time.monotonic() + secs
    while not test() and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)


def state():
    cur = w._hsw_cur
    return {"calls": list(calls), "plays": list(plays), "stopped": len(stopped),
            "cur": cur.sid if cur is not None else None,
            "playing": None if w._playing_key is None else str(w._playing_key),
            "current": player.current_url, "choice": list(said["choice"]),
            "status": list(said["status"]), "toast": list(said["toast"]),
            "error": list(said["error"]), "launched": list(launched), "joined": list(joined),
            "dvr_started": list(dvr_started), "jobs": len(jobs)}


r = {}

# A channel through the server: asked first, then played from the relay.
reset()
answers["open"] = [opened(1)]
start(1)
r["through_wait"] = state()
run_jobs()
r["through"] = state()
r["through_hook_after"] = player.live_hook is not None

# Another channel the server refuses (a full account): what plays plays on,
# who holds the account said; Join only for a channel the lists show.
reset()
answers["open"] = [full(3)]
start(2)
run_jobs()
wait_for(lambda: said["choice"])
r["refused"] = state()

reset()
answers["open"] = [full(3)]
real_rows = w._chno_rows
w._chno_rows = lambda rows, kids=True: [x for x in real_rows(rows, kids) if x["stream_id"] != 3]
start(2)
run_jobs()
wait_for(lambda: said["choice"])
r["refused_hidden"] = state()
w._chno_rows = real_rows

reset()
answers["open"] = [full(3)]
answer[0] = 0
start(2)
run_jobs()
wait_for(lambda: joined)
r["join"] = state()

# The same on the app's reconnect: no question, the status line says it.
reset()
answers["open"] = [full(3)]
w._reconnect_key = 2
start(2)
run_jobs()
r["reconnect_full"] = state()

# A private channel the server has no memory for: played here, asked first.
reset()
answers["open"] = [sl.LinkError(sl.PRIVATE, 409)]
start(2)
run_jobs()
r["private"] = state()
reset()
answers["open"] = [sl.LinkError(sl.PRIVATE, 409)]
w._reconnect_key = 2
start(2)
run_jobs()
r["private_reconnect"] = state()

# A server that does not answer: asked when the room is not known, never on
# a reconnect, played at once where there is room.
reset()
w._hsw_reach_now().note(False)
start(2)
r["unanswered"] = state()
reset()
w._reconnect_key = 2
start(2)
r["unanswered_reconnect"] = state()
reset()
w._hsw_counts = sw.Counts(time.monotonic(), (sw.SourceCount("p1", 1, 4, 0),))
start(2)
run_jobs()
r["unanswered_room"] = state()

# Stop while the server is asked: nothing plays when its answer comes.
reset()
w._hsw_reach = None
answers["open"] = [opened(4)]
start(3)
waited = state()
player.stop_btn.click()
run_jobs()
r["stop_wait"] = {"before": waited, "after": state()}

# Another profile or another source meanwhile: the answer is not this play's.
stamp = w._hsw_stamp()
w._profile_gen = getattr(w, "_profile_gen", 0) + 1
r["profile_bumps"] = not w._hsw_same(stamp)
stamp = w._hsw_stamp()
keep_client = w.client
w.client = DemoClient()
r["source_bumps"] = not w._hsw_same(stamp)
w.client = keep_client

# A guard that says no on the second time round: the session made ready for
# the play let go there, nothing played. One that presses Stop on its way and
# goes on: the channel still plays through the server.
reset()
answers["open"] = [opened("b")]
real_guard = w._guard_stream_switch
w._guard_stream_switch = lambda *a, **k: False
start(5)
run_jobs()
r["guard_no"] = dict(state(), pending=w._hsw_pending is not None)


def guard_stop(*a, **k):
    player.stop_btn.click()
    return True


reset()
answers["open"] = [opened("c")]
w._guard_stream_switch = guard_stop
start(5)
run_jobs()
r["guard_stop"] = state()
w._guard_stream_switch = real_guard

# A channel made ready whose session another play took meanwhile: refused,
# never the provider's address.
w._hsw_inflight = {"live:6": 1}
w._hsw_pending = None
try:
    w._live_hook_any(URL[6], "live:6")
    r["promised"] = "played"
except LiveHookRefused:
    r["promised"] = "refused"
w._hsw_inflight = None

# The list's auto-preview goes the same way.
reset()
player.stop_btn.click()
run_jobs()
reset()
answers["open"] = [opened("e")]
w.list_model.item_at = lambda row: ROW[6]
w._content_kind = lambda: "live"
w._stream_for = lambda it: (URL[it["stream_id"]], it["name"])
w.series_ctx = None
w.playback_mode = lambda: "embedded"
w._play_preview()
r["preview_wait"] = state()
run_jobs()
r["preview"] = state()

# A channel the server let go of (a renewal's 404) asked for again once:
# room, it plays on; it does not answer, it plays on and is asked again at
# the next renewal; a full account stops it as Stop does and says why.
reset()
answers["open"] = [opened(5)]
start(1)
run_jobs()
alias = w._hsw_cur.alias
answers["counts"] = sw.Counts(time.monotonic(), (sw.SourceCount("p1", 1, 2, 0),))


def tick():
    w._hsw_tick()
    wait_for(lambda: not w._hsw_ticking)


calls.clear()
answers["renew"]["s_" + "5" * 20] = False
answers["open"] = [opened(6)]
tick()
r["lost_room"] = dict(state(), pointed=list(relay.pointed), alias=alias)
calls.clear()
answers["renew"]["s_" + "6" * 20] = False
answers["open"] = [sl.LinkError(sl.UNREACHABLE)]
tick()
r["lost_unreachable"] = state()
calls.clear()
answers["open"] = [opened(7)]
tick()
r["lost_unreachable_next"] = dict(state(), pointed=list(relay.pointed))
calls.clear()
answers["renew"]["s_" + "7" * 20] = False
answers["open"] = [full(3)]
tick()
r["lost_full"] = state()

# A session the player could not take: never another way to the channel.
reset()
answers["open"] = [opened(8)]
real_relay_for = w._hs_relay_for


def no_relay(p):
    raise OSError("no relay")


w._hs_relay_for = no_relay
start(2)
run_jobs()
run_jobs()
r["no_relay"] = state()
w._hs_relay_for = real_relay_for

reset()
answers["open"] = [opened(2)]
pool_open = []


class Pool:
    def configure(self, *a):
        pass

    def open(self, url, key, source="", private=False, ingest_factory=None):
        pool_open.append([url, key, source, private, ingest_factory is hw._relay_ingest])
        return object()


player._live_rewind_minutes = lambda: 5
player._dvr_wanted = lambda a: True
player.dvr_pool_for_server = lambda grace: Pool()
real_adopt = player._dvr_adopt
player._dvr_adopt = lambda session: None
start(3)
run_jobs()
run_jobs()
r["no_adopt"] = dict(state(), pool_open=pool_open)
player._dvr_adopt = real_adopt
player._live_rewind_minutes = lambda: 0

# A film of a served source: told as a direct hold - asked first over a full
# account, never on a reconnect.
reset()
player.stop_btn.click()
reset()
w._hsw_counts = sw.Counts(time.monotonic(), (sw.SourceCount("p1", 2, 2, 0),))
w._start_playback(FILM_URL, "Film", None, 9001, "movie", item=FILM)
r["film_full"] = state()
reset()
answer[0] = 1
w._start_playback(FILM_URL, "Film", None, 9001, "movie", item=FILM)
run_jobs()
r["film_anyway"] = state()
reset()
player.stop_btn.click()
reset()
w._hsw_counts = sw.Counts(time.monotonic(), (sw.SourceCount("p1", 0, 2, 0),))
w._start_playback(FILM_URL, "Film", None, 9001, "movie", item=FILM)
r["film_room_wait"] = state()
run_jobs()
r["film_room"] = dict(state(), direct=w._hsw_direct.sid if w._hsw_direct else None)

reset()
player.stop_btn.click()
run_jobs()
r["film_stopped"] = dict(state(), direct=w._hsw_direct is not None)

# A film in place of a channel read through the server, on an account of
# one: the channel counted out, ended there only once the film is to play -
# a Cancel leaves it playing.
reset()
answers["open"] = [opened("f")]
start(1)
run_jobs()
reset()
w._hsw_counts = sw.Counts(time.monotonic(), (sw.SourceCount("p1", 1, 1, 0),))
w._start_playback(FILM_URL, "Film", None, 9001, "movie", item=FILM)
r["film_for_channel_wait"] = state()
run_jobs()
r["film_for_channel"] = state()
reset()
player.stop_btn.click()
run_jobs()
reset()
answers["open"] = [opened("a")]
start(1)
run_jobs()
reset()
w._hsw_counts = sw.Counts(time.monotonic(), (sw.SourceCount("p1", 2, 1, 0),))
w._start_playback(FILM_URL, "Film", None, 9001, "movie", item=FILM)
r["film_for_channel_cancel"] = state()
reset()
player.stop_btn.click()
run_jobs()
reset()
w._hsw_counts = sw.Counts(time.monotonic(), (sw.SourceCount("p1", 2, 2, 0),))
r["external_no"] = w._hsw_external(FILM_URL, "Film", "movie", 9001, FILM)
answer[0] = 1
r["external_yes"] = w._hsw_external(FILM_URL, "Film", "movie", 9001, FILM)
run_jobs()
r["external"] = dict(state(), until=w._hsw_direct is not None and w._hsw_direct.until is not None)
w._hsw_direct = None

# Private viewing: the session asked for private, the direct hold names nothing.
reset()
privacy.set_private(True)
answers["open"] = [opened(3)]
start(4)
run_jobs()
r["private_on"] = state()
reset()
player.stop_btn.click()
run_jobs()
reset()
w._hsw_counts = sw.Counts(time.monotonic(), (sw.SourceCount("p1", 0, 2, 0),))
w._start_playback(FILM_URL, "Film", None, 9001, "movie", item=FILM)
run_jobs()
r["private_film"] = state()
reset()
player.stop_btn.click()
run_jobs()
privacy.set_private(False)

# The account's connections: this computer's channel through the server, the
# server's other devices, its idle channels and this computer's own direct
# hold left out of them.
now = time.monotonic()
w._hsw_counts = sw.Counts(now, (sw.SourceCount("p1", 3, 4, 1),))
w._hsw_cur = hw._Live("s_" + "a" * 20, "", "p1", "1", "live:1", URL[1], False, now - 10)
r["uses_live"] = [[u.kind, u.source] for u in w._hsw_home_uses()]
w._hsw_direct = hw._Direct("s_" + "b" * 20, "p1", now - 5)
r["uses_direct"] = [[u.kind, u.source] for u in w._hsw_home_uses()]
w._hsw_counts = sw.Counts(now - sw.COUNTS_FRESH_S - 5, (sw.SourceCount("p1", 3, 4, 1),))
r["uses_stale"] = [[u.kind, u.source] for u in w._hsw_home_uses()]
w._hsw_cur = w._hsw_direct = None

# The relay is kept while a channel is read through it.
relay.aliases = {"w_x": "s_" + "c" * 20}
w._hs_relay_external = False
player.current_url = None
w._hs_hold_look()
r["relay_kept"] = w._hs_relay is relay and not relay.closed
relay.aliases = {}
w._hs_hold_look()
r["relay_let_go"] = relay.closed

# The window's close ends this computer's sessions on a thread of its own.
slow = []


def end_all(p, sids):
    time.sleep(3)
    slow.append(list(sids))


hw._end_all = end_all
w._hs_relay = relay
w._hsw_cur = hw._Live("s_" + "e" * 20, "", "p1", "1", "live:1", URL[1], False, time.monotonic())
w._hsw_direct = hw._Direct("s_" + "f" * 20, "p1", time.monotonic())
closes = []
real_close = w._hsw_close


def close_wrap():
    t0 = time.monotonic()
    real_close()
    closes.append(time.monotonic() - t0)


w._hsw_close = close_wrap
w._rec_close_go_on = lambda *a, **k: True
w.close()
for _ in range(10):
    app.processEvents()
import threading
r["close"] = {"took": closes, "thread": any(t.name == "home-server-close" and t.is_alive()
                                            for t in threading.enumerate())}
print("RESULT" + json.dumps(r), flush=True)
os._exit(0)
"""


def _child(code: str, tmp_path_factory) -> dict:
    pytest.importorskip("PyQt6.QtWidgets")
    home = tmp_path_factory.mktemp("home-watch")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    for var in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
        env[var] = str(home / var.lower())
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True,
                         text=True, timeout=300)
    if out.stdout.startswith("SKIP"):
        pytest.skip(out.stdout.strip())
    line = next((ln for ln in out.stdout.splitlines() if ln.startswith("RESULT")), None)
    assert line, out.stdout[-2000:] + out.stderr[-4000:]
    return json.loads(line[6:])


@pytest.fixture(scope="module")
def seen(tmp_path_factory):
    return _child(_WINDOW, tmp_path_factory)


S = {n: "s_" + str(n) * 20 for n in range(1, 10)}


def _tr(key, **kw):
    from dopeiptv.i18n import tr
    return tr(key, **kw)


def test_a_channel_through_the_server_is_asked_for_first_then_played_from_the_relay(seen):
    wait = seen["through_wait"]
    assert wait["plays"] == [] and wait["jobs"] == 1, "nothing plays before the server answers"
    got = seen["through"]
    assert got["calls"] == [["open", "p1", "1", False, ""]]
    [p] = got["plays"]
    assert p["url"] == "http://192.0.2.1/live/u/p/1.ts" and p["key"] == "live:1"
    assert p["source"].startswith("http://127.0.0.1:9/w_"), "the relay's alias, never the provider"
    assert got["cur"] == S[1] and got["playing"] == "1"
    assert seen["through_hook_after"], "the hook stays while a channel is read through the server"


def test_a_refused_channel_change_never_stops_the_old_channel(seen):
    got = seen["refused"]
    assert got["calls"] == [["open", "p1", "2", False, S[1]]], "it names the session it leaves"
    assert got["plays"] == [] and got["stopped"] == 0, "the old channel plays on"
    assert got["cur"] == S[1] and got["playing"] == "1"
    assert got["current"] == "http://192.0.2.1/live/u/p/1.ts"
    [q] = got["choice"]
    assert q["title"] == _tr("hsw_full_title")
    who = _tr("onb_list_sep").join([_tr("hsw_h_server_title", title="News"),
                                    _tr("hsw_h_channel", device="Living room TV", channel="C3")])
    assert q["body"] == _tr("hsw_full_body", who=who)
    assert q["options"] == [_tr("hsw_join", channel="C3"),
                            _tr("hsw_stop", device="Living room TV"), _tr("common_cancel")]
    assert _tr("hsw_play_anyway") not in q["options"], "never play anyway over a refusal"


def test_join_is_offered_only_for_a_channel_the_lists_show_and_plays_it_as_they_do(seen):
    [q] = seen["refused_hidden"]["choice"]
    assert q["options"] == [_tr("hsw_stop", device="Living room TV"), _tr("common_cancel")]
    got = seen["join"]
    assert got["joined"] == [3], "the lists' own row, through play_live_channel"
    assert got["stopped"] == 0 and got["cur"] == S[1]


def test_who_holds_a_full_account_in_the_words_the_server_may_say():
    pytest.importorskip("PyQt6.QtCore")
    from dopeiptv.core import server_watch as sw
    from dopeiptv.ui.mw_home_watch import _HomeWatchMixin
    holders = sw.read_holders({"holders": [
        {"device": "the server"}, {"device": "the server", "recording": "News"},
        {"device": "the server", "private": True}, {"taken": True},
        {"device": "Tab", "private": True, "channel": "Secret"},
        {"device": "Mac", "direct": True, "title": "Film"}, {"device": "Mac2", "direct": True}]})
    got = _HomeWatchMixin._hsw_who(None, holders)
    assert got == _tr("onb_list_sep").join([
        _tr("hsw_h_server"), _tr("hsw_h_server_title", title="News"), _tr("hsw_h_server"),
        _tr("hsw_h_taken"), _tr("hsw_h_private", device="Tab"),
        _tr("hsw_h_direct_title", device="Mac", title="Film"), _tr("hsw_h_direct", device="Mac2")])
    assert "Secret" not in got, "a private playback is named by its device alone"
    assert _tr("hsw_h_server") == "the server", "never that it records unless it says what"
    assert _HomeWatchMixin._hsw_who(None, []) == _tr("hsw_h_taken")


def test_a_reconnect_over_a_full_account_asks_nothing(seen):
    got = seen["reconnect_full"]
    assert got["choice"] == [] and got["plays"] == [] and got["stopped"] == 0
    assert _tr("hsw_full_status") in got["status"]


def test_a_private_channel_without_memory_there_is_played_here_only_when_asked(seen):
    got = seen["private"]
    [q] = got["choice"]
    assert q["body"] == _tr("hsw_private_body")
    assert q["options"] == [_tr("common_cancel"), _tr("hsw_play_here")], "Cancel first, the default"
    assert got["plays"] == [] and got["stopped"] == 0
    rc = seen["private_reconnect"]
    assert rc["choice"] == [] and _tr("hsw_private_status") in rc["status"]


def test_a_server_that_does_not_answer(seen):
    got = seen["unanswered"]
    assert got["calls"] == [] and got["jobs"] == 0, "remembered: not asked again"
    [q] = got["choice"]
    assert q["body"] == _tr("hsw_unanswered_body") and got["plays"] == []
    rc = seen["unanswered_reconnect"]
    assert rc["choice"] == [] and _tr("hsw_unanswered_status") in rc["status"]
    assert rc["plays"] == [] and rc["stopped"] == 0, "a reconnect holds"
    room = seen["unanswered_room"]
    assert room["choice"] == []
    [p] = room["plays"]
    assert p["url"] == "http://192.0.2.1/live/u/p/2.ts" and p["source"] is None
    assert ["hold", "p1", False, "C2"] in room["calls"], "told as a direct hold"
    assert ["end", S[1]] in room["calls"], "the channel read through the server ended"


def test_stop_while_the_server_is_asked_plays_nothing(seen):
    before, after = seen["stop_wait"]["before"], seen["stop_wait"]["after"]
    assert before["plays"] == [] and before["jobs"] >= 1
    assert after["plays"] == [] and after["stopped"] == 1
    assert ["end", S[4]] in after["calls"], "the session that came too late ended there"
    assert ["end", "s_" + "d" * 20] in after["calls"], "Stop ends the direct hold"
    assert after["playing"] is None
    assert seen["profile_bumps"] and seen["source_bumps"]


def test_a_session_made_ready_is_the_play_s_or_let_go_and_never_the_provider_instead(seen):
    no = seen["guard_no"]
    assert no["plays"] == [] and not no["pending"]
    assert no["calls"] == [["open", "p1", "5", False, ""], ["end", "s_" + "b" * 20]]
    go_on = seen["guard_stop"]
    [p] = go_on["plays"]
    assert p["source"].startswith("http://127.0.0.1:9/w_") and go_on["cur"] == "s_" + "c" * 20
    assert go_on["stopped"] == 1, "the guard's own Stop on the way"
    assert seen["promised"] == "refused"


def test_the_list_s_auto_preview_goes_through_the_server_too(seen):
    wait = seen["preview_wait"]
    assert wait["plays"] == [] and wait["jobs"] == 1
    got = seen["preview"]
    assert got["calls"] == [["open", "p1", "6", False, ""]]
    [p] = got["plays"]
    assert p["key"] == "live:6" and p["source"].startswith("http://127.0.0.1:9/w_")


def test_a_channel_the_server_let_go_of_is_asked_for_again_once(seen):
    room = seen["lost_room"]
    assert ["renew", S[5]] in room["calls"] and ["open", "p1", "1", False, ""] in room["calls"]
    assert [room["alias"], S[6]] in room["pointed"], "the same address reads the new session"
    assert room["stopped"] == 0 and room["toast"] == [] and room["cur"] == S[6]
    down = seen["lost_unreachable"]
    assert down["stopped"] == 0 and down["toast"] == [] and down["cur"] == S[6]
    nxt = seen["lost_unreachable_next"]
    assert ["renew", S[6]] in nxt["calls"], "asked again at the next renewal"
    assert nxt["cur"] == S[7] and nxt["stopped"] == 0
    gone = seen["lost_full"]
    assert gone["stopped"] == 1 and gone["playing"] is None, "Stop's own path"
    who = _tr("onb_list_sep").join([_tr("hsw_h_server_title", title="News"),
                                    _tr("hsw_h_channel", device="Living room TV", channel="C3")])
    assert gone["toast"] == [_tr("hsw_lost", who=who)]


def test_a_session_the_player_cannot_take_never_opens_another_way(seen):
    for case, sid in (("no_relay", S[8]), ("no_adopt", S[2])):
        got = seen[case]
        assert {"url": got["plays"][0]["url"], "refused": True} == got["plays"][0], case
        assert got["error"] == [_tr("hsw_not_played")], case
        assert got["launched"] == [] and got["dvr_started"] == [], case
        assert ["end", sid] in got["calls"], case
    [opened] = seen["no_adopt"]["pool_open"]
    assert opened[0].startswith("http://127.0.0.1:9/w_") and opened[1] == "srv:live:3"
    assert opened[2] == "p1" and opened[4], "its own buffer, read from the relay"


def test_a_film_is_told_as_a_direct_hold_and_asked_about_over_a_full_account(seen):
    got = seen["film_full"]
    [q] = got["choice"]
    count = _tr("hsw_direct_count", n=2, limit=2)
    assert q["body"] == _tr("hsw_direct_body", count=count)
    assert q["options"] == [_tr("common_cancel"), _tr("hsw_play_anyway")]
    assert got["plays"] == [] and got["calls"] == []
    anyway = seen["film_anyway"]
    assert [p["url"] for p in anyway["plays"]] == ["http://192.0.2.1/movie/u/p/9001.mp4"]
    assert anyway["calls"] == [["hold", "p1", False, "Film"]]
    assert seen["film_room_wait"]["plays"] == [] and seen["film_room_wait"]["jobs"] == 1, \
        "the server told before the film opens: its idle channels give way first"
    room = seen["film_room"]
    assert room["choice"] == [] and room["calls"] == [["hold", "p1", False, "Film"]]
    assert room["direct"] == "s_" + "d" * 20
    assert seen["film_stopped"]["calls"] == [["end", "s_" + "d" * 20]]
    assert not seen["film_stopped"]["direct"]
    assert seen["external_no"] is False and seen["external_yes"] is True
    assert seen["external"]["calls"] == [["hold", "p1", False, "Film"]] and seen["external"]["until"]


def test_a_film_in_place_of_a_channel_through_the_server_ends_it_only_to_play(seen):
    wait = seen["film_for_channel_wait"]
    assert wait["choice"] == [] and wait["calls"] == [] and wait["stopped"] == 0
    got = seen["film_for_channel"]
    assert got["calls"] == [["end", "s_" + "f" * 20], ["hold", "p1", False, "Film"]], \
        "the channel ends there before the server is told and the film opens"
    assert [p["url"] for p in got["plays"]] == ["http://192.0.2.1/movie/u/p/9001.mp4"]
    assert got["cur"] is None
    cancel = seen["film_for_channel_cancel"]
    assert len(cancel["choice"]) == 1 and cancel["calls"] == [] and cancel["plays"] == []
    assert cancel["stopped"] == 0 and cancel["cur"] == "s_" + "a" * 20, "Cancel: it plays on"


def test_private_viewing_asks_for_a_private_session_and_a_hold_that_names_nothing(seen):
    assert seen["private_on"]["calls"] == [["open", "p1", "4", True, ""]]
    assert seen["private_film"]["calls"] == [["hold", "p1", True, ""]]


def test_the_account_s_connections_are_counted_with_the_server_s(seen):
    # 3 in use there, 1 idle (gives way), this computer's channel among them.
    assert seen["uses_live"] == [["home", "p1"], ["home", "p1"]]
    # ...and this computer's own direct hold, counted as its player.
    assert seen["uses_direct"] == [["home", "p1"]]
    assert seen["uses_stale"] == [["home", "p1"]], "counts older than five minutes are not used"


def test_the_relay_is_kept_while_a_channel_is_read_through_it(seen):
    assert seen["relay_kept"] and seen["relay_let_go"]


def test_the_window_s_close_never_waits_on_the_server(seen):
    took = seen["close"]["took"]
    assert len(took) == 1 and took[0] < 0.5, took
    assert seen["close"]["thread"], "ended on a thread of its own"


#: Functions that start an external player past the home server's gate
#: already, with the reason.
PAST_THE_GATE = {
    "_start_playback": "its first step is the home server's gate (_hs_gate): a direct hold told",
    "_play_open": "called by _start_playback alone, after its gate; a channel through the "
                  "server never reaches its fallback (the player's refusal)",
}
#: ...and those that start one on what is no source's.
NO_SOURCE_S = {
    "_hs_rec_play": "the home server's own recording, through its relay",
    "_podcast_play": "a podcast's episode",
    "_radio_play": "a station",
    "_web_activate": "a web page of the person's own",
    "_play_web": "a web page of the person's own",
}


def test_every_external_player_on_a_source_s_address_is_told_to_the_home_server():
    import ast
    from pathlib import Path
    seen = 0
    for path in sorted((Path(ROOT) / "dopeiptv").rglob("*.py")):
        if path.name == "players.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            calls = [c for c in ast.walk(fn) if isinstance(c, ast.Call)]

            def named(c, name):
                f = c.func
                return (f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")) == name
            launches = [c for c in calls if named(c, "launch_player")]
            told = [c.lineno for c in calls if named(c, "_hsw_external")]
            for c in launches:
                seen += 1
                if fn.name in PAST_THE_GATE or fn.name in NO_SOURCE_S:
                    continue
                address = c.args[1] if len(c.args) > 1 else None
                if isinstance(address, ast.Name) and address.id == "path":
                    continue                    # a file of this computer's
                assert any(t < c.lineno for t in told), (
                    f"{path.name}:{c.lineno} starts an external player in {fn.name}() "
                    "without telling the home server (_hsw_external)")
    assert seen >= 10


_PLAYER = r"""
import json, os, sys, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tempfile.mkdtemp())
from PyQt6.QtWidgets import QApplication
app = QApplication.instance() or QApplication([])
from dopeiptv.i18n import tr
from dopeiptv.media.dvr_player import LiveHookRefused
from dopeiptv.media.embedded import EmbeddedPlayer

ops = []


class FakeMpv(dict):
    def __setitem__(self, k, v):
        super().__setitem__(k, v)

    def __getattr__(self, n):
        return None

    def command(self, *a):
        ops.append(["command"] + [str(x) for x in a])

    def play(self, url):
        ops.append(["play", url])


p = EmbeddedPlayer()
p.video.mpv = FakeMpv()
started = []
p._dvr_start = lambda url, key=None: started.append(url) or "http://127.0.0.1:1/dvr.ts"
p._live_rewind_minutes = lambda: 5
URL = "http://192.0.2.1/live/u/p/1.ts"
out = {}


def run(label, hook, break_core=False):
    ops.clear()
    started.clear()
    p.live_hook = hook
    real = p._play_core
    if break_core:
        def broken():
            raise RuntimeError("no core")
        p._play_core = broken
    ok = p.play(URL, "One", local_buffer=True, buffer_key="live:1")
    p._play_core = real
    loaded = [o for o in ops if o[0] == "play" or (o[0] == "command" and o[1] == "loadfile")]
    out[label] = {"ok": ok, "refusal": p.refusal, "started": list(started),
                  "loaded": loaded, "stopped": ["command", "stop"] in ops}


def refuse(url, key):
    raise LiveHookRefused("no relay")


run("refused", refuse)
run("one_way", lambda url, key: "http://127.0.0.1:9/w_" + "0" * 20 + "/x.ts")
run("one_way_fails", lambda url, key: "http://127.0.0.1:9/w_" + "0" * 20 + "/x.ts",
    break_core=True)
run("none", lambda url, key: None)
print("RESULT" + json.dumps(out), flush=True)
os._exit(0)
"""


@pytest.fixture(scope="module")
def player_seen(tmp_path_factory):
    return _child(_PLAYER, tmp_path_factory)


def test_the_player_plays_the_hook_s_one_way_or_nothing(player_seen):
    refused = player_seen["refused"]
    assert refused["ok"] is False and refused["refusal"] == _tr("hsw_not_played")
    assert refused["started"] == [] and refused["loaded"] == [], \
        "neither its own rewind buffer nor the provider's address"
    assert refused["stopped"], "the stream before ends with it"
    one = player_seen["one_way"]
    assert one["ok"] is True and one["started"] == [] and one["refusal"] == ""
    assert any("127.0.0.1:9/w_" in " ".join(x) for x in one["loaded"])
    assert not any("192.0.2.1" in " ".join(x) for x in one["loaded"])
    fails = player_seen["one_way_fails"]
    assert fails["ok"] is False and fails["refusal"] == _tr("hsw_not_played"), \
        "said on the video - never handed to another player"
    none = player_seen["none"]
    assert none["ok"] is True and none["started"] == ["http://192.0.2.1/live/u/p/1.ts"], \
        "no session of the server's: played as it always was"
