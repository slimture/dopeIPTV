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

from dopeiptv.core import server_link as sl

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_PRE = r"""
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


class _Choice:
    # One of the choices behind the server's pill (the window's _hs_choices).
    def __init__(self, key):
        self.key = key

    def _row(self):
        return next((row for row in w._hs_choices() if row[0] == self.key), None)

    def isVisible(self):
        return self._row() is not None

    def isHidden(self):
        return self._row() is None

    def text(self):
        row = self._row()
        return row[1] if row else ""

    def click(self):
        row = self._row()
        if row and row[2]:
            row[3]()


class Bar:
    # What the window says of the server's stream in the picture: the pill in
    # its corner - or the waiting line - and the choices in its menu.
    here, host, screen = _Choice("leave"), _Choice("stop"), _Choice("screen")

    def __init__(self, _w=None):
        self.origin = self

    def isVisible(self):
        return bool(w.player.origin_name() or w.player.origin_waiting())

    def isHidden(self):
        return not self.isVisible()

    def text(self):
        if w.player.origin_waiting():
            return w.player.origin_wait.words.text()
        return w.player.origin_btn.toolTip() if w.player.origin_name() else ""


paired = sl.Paired("0" * 32, "Home", "192.0.2.50", 3676, b"\0" * 32, "d_" + "0" * 16,
                   ("admin",), False, token="dpt1_x")
w._hs_paired = lambda: paired
w._hs_served = lambda: {"p1"}
w._hs_sources_soon = lambda force=False: None
w._hs_learn_soon = lambda p: None
sl._answering = lambda sid, everywhere: []      # no search of this machine's own network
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


def _open(p, source, stream, private=False, replaces="", follow=""):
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
sw.end = lambda p, sid, at_once=False: (calls.append(["end", sid]), True)[1]
sl.host_playback = lambda p: sl.host_channel(p)
sw.hold_direct = lambda p, source, private=False, title="", external=False: (
    calls.append(["hold", source, bool(private), title] + (["external"] if external else [])),
    "s_" + "d" * 20)[1]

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
mw.launch_window = lambda *a, **k: launched.append(a[0])
w.wake.acquire = lambda *a, **k: None
w.wake.release = lambda *a, **k: None
joined = []
w.play_live_channel = lambda it: joined.append(it.get("stream_id"))

player = w.player
plays, stopped, dvr_started = [], [], []
player.stopped.connect(lambda: stopped.append(1))
player._live_rewind_minutes = lambda: 0
player._dvr_start = lambda url, key=None: dvr_started.append(url)


core_fails = [False]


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
    if core_fails[0]:
        # The core could not start (embedded.py's generic failure): no
        # refusal - the window's external player takes it.
        plays.append({"url": url, "source": src, "core_failed": True})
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
    w._hsw_asking = 0           # the gate's asks reset() threw away unanswered
    w._hsw_held = None
    w._hs_unmade_at = None      # no way to the server found by a scene before


def opened(n, replaced=""):
    return sw.Opened("s_" + str(n) * 20, replaced=replaced)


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


def tick():
    w._hsw_tick()
    wait_for(lambda: not w._hsw_ticking)


r = {}
"""

_WINDOW = _PRE + r"""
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
sl.watching = lambda p: sl.Status(channels=(sl.Watching("C3", 1, source="p1", stream="3",
                                                       follow="a" * 24),))
start(2)
run_jobs()
wait_for(lambda: jobs)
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
# A server that answers it is busy is up and its account taken right now:
# counts held that say there is room are not taken - asked.
reset()
w._hsw_reach = None
w._hsw_counts = sw.Counts(time.monotonic(), (sw.SourceCount("p1", 1, 4, 0),))
answers["open"] = [sl.LinkError(sl.BUSY, 503)]
start(2)
run_jobs()
r["busy_room"] = state()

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
real_ask = w._guard_stream_ask
w._guard_stream_ask = lambda *a, **k: None
start(5)
run_jobs()
r["guard_no"] = dict(state(), pending=w._hsw_pending is not None)


def guard_stop(*a, **k):
    # What the answer asks (Stop the recording and switch) done once the
    # play goes ahead - after the server opened it.
    return lambda: (r.setdefault("guard_stop_at", list(calls)), player.stop_btn.click())


reset()
answers["open"] = [opened("c")]
w._guard_stream_ask = guard_stop
start(5)
run_jobs()
r["guard_stop"] = state()
w._guard_stream_ask = real_ask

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
wait_for(lambda: said["toast"])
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
answers["counts"] = sw.Counts(time.monotonic(), (sw.SourceCount("p1", 0, 1, 0),))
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
r["external"] = dict(state(), until=w._hsw_ext is not None and w._hsw_ext.until is not None,
                     direct=w._hsw_direct is not None)
w._hsw_direct = w._hsw_ext = w._hsw_ext_wait = None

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
# server's other devices and its idle channels (they give way only to what is
# told to the server), this computer's own direct hold left out of them.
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


def test_one_connection_switch_confirm_cancel_and_join_across_local_ids(tmp_path_factory):
    result = _child(_PRE + r"""
from dataclasses import replace
paired = replace(paired, scopes=("record", "control"))
shown = {str(n): row for n, row in ROW.items()}
w._hsw_shown = lambda source, cb: cb(shown)
host = sl.Watching("C1", source="p1", stream="1", shared=True, follow="host")
sl.host_channel = lambda p: host
limit = 1
sw.counts = lambda p: sw.Counts(time.monotonic(), (sw.SourceCount("p1", 1, limit),))
switched, sessions = [], []

def take(item):
    n = item["stream_id"]
    w._start_playback(URL[n], item["name"], None, n, "live", item=item)

def change(p, source, stream, answers):
    global host
    assert p.may("control") and not answers
    switched.append((source, stream))
    host = replace(host, stream=stream, name="C" + stream)
    return host

def connect(p, source, stream, private=False, replaces="", follow=""):
    sessions.append((source, stream, follow))
    if limit == 1 and not follow:
        raise sl.LinkError(sl.FULL, 409, error={"holders": [
            {"device": "the server", "channel": host.name, "source": "p1", "stream": host.stream}]})
    return opened(int(stream), replaces)

sl.play_on_host = change
sw.open_session = connect
w.play_live_channel = take
# No cached card yet. Even then a full account offers to change the host.
start(2)
run_jobs()
question, = said["choice"]
assert question["options"] == [tr("common_cancel"), tr("hs_switch_server")], state()
assert "C1" in question["body"] and "C2" in question["body"]
assert not switched and not plays

# The same playlist added separately. A dismissed prompt binds no source.
reset()
sessions.clear()
w._conn_source = lambda: "local-copy"
w._hs_activity_rows = (host,)
assert w._hs_can_join(paired, host)
w._hs_join_channel(paired, replace(host, name="Different"), lambda: True)
assert not jobs and not plays
answer[0] = 0
start(2)
run_jobs()
assert not plays and not switched and not sessions and said["choice"]
assert w._hs_live_source("local-copy") == "local-copy"
real_counts = sw.counts
sw.counts = _counts
start(2)
run_jobs()
assert not plays and not switched and not sessions and said["toast"]
sw.counts = real_counts

# Stop or a change of channel during the question makes the answer stale.
answer[0] = 1
start(2)
w._hsw_moot()
run_jobs()
assert not plays and not switched and not sessions
start(2)
work, done, _ = jobs.pop(0)
done(work())
assert jobs
w._hsw_moot()
run_jobs()
assert not switched and not plays and not sessions
start(2)
work, done, _ = jobs.pop(0)
done(work())
before = host
host = replace(host, name="C3", stream="3")
run_jobs()
assert not switched and not plays and not sessions
host = before
start(2)
run_jobs()
assert switched == [("p1", "2")] and sessions == [("p1", "2", "host")], (switched, sessions, state())
assert len(plays) == 1 and plays[0]["source"] and w._hsw_cur.follow == "host"
w._hs_activity_rows = ()
reset()
answer[0] = 0
start(3)
run_jobs()
assert not plays and len(switched) == 1 and w._hsw_cur.stream == "2"
assert said["toast"] and not said["choice"], "no automatic retune without a window version"

# Even with a free slot, do not split off from a host with no version.
reset()
limit = 2
start(3)
run_jobs()
assert not said["choice"] and len(switched) == 1 and sessions[-1] == ("p1", "2", "host"), state()
assert w._hsw_cur.stream == "2" and not launched
w._hsw_moot()

# Watching alone never grants control. The original Join option is safe.
reset()
limit = 1
w._conn_source = lambda: "p1"
paired = replace(paired, scopes=("watch",))
start(4)
run_jobs()
assert said["choice"][0]["options"] == [tr("hsw_join", channel="C2"), tr("common_cancel")], state()
assert len(switched) == 1 and not plays
print("RESULT" + json.dumps(switched), flush=True)
os._exit(0)
""", tmp_path_factory)
    assert result == [["p1", "2"]]


@pytest.mark.parametrize("lost", [sl.UNREACHABLE, sl.BUSY])
def test_shared_switch_recovers_lost_reply_and_ignores_old_eof(tmp_path_factory, lost):
    result = _child(_PRE + f"\nLOST = {lost!r}\n" + r"""
from dataclasses import replace
shown = {str(n): row for n, row in ROW.items()}
w._hsw_shown = lambda source, cb: cb(shown)
w._conn_source = lambda: "local-copy"
w._conn_cap = lambda account: 1
host = sl.Watching("C1", source="p1", stream="1", shared=True, follow="host", version=1)
# The status answered but the more detailed host query did not.
w._hs_activity_rows = (replace(host, follow=""),)
commands, sessions = [], []

def take(item):
    n = item["stream_id"]
    w._start_playback(URL[n], item["name"], None, n, "live", item=item)

def connect(p, source, stream, private=False, replaces="", follow=""):
    sessions.append((source, stream, follow))
    return opened(int(stream), replaces)

def change(p, source, stream, answers, **kw):
    global host
    commands.append(stream)
    assert kw == {"version": host.version}
    host = replace(host, stream=stream, name="C" + stream, version=host.version + 1)
    raise sl.LinkError(LOST)  # command applied, reply lost

def read_host(p):
    if not reads:
        reads.append(1)
        raise sl.LinkError(LOST)
    return host

reads = []
sl.host_channel = read_host
sl.play_on_host = change
sw.open_session = connect
w.play_live_channel = take
start(1)
run_jobs()
assert sessions == [("p1", "1", "host")] and len(plays) == 1, state()
answer[0] = 1
start(2)
run_jobs()
assert commands == ["2"] and w._hs_switch_pending(), state()
w._reconnect_live("eof")
w._retry_last_stream()
w._hs_follow_check()
assert not jobs and player.current_url == URL[1]
wait_for(lambda: jobs, secs=2)
run_jobs()
assert w._hsw_cur.stream == "2" and not w._hs_switch_pending(), state()
assert len(plays) == 2 and not said["toast"] and not said["error"]
assert sessions[-1] == ("p1", "2", "host") and commands == ["2"]
assert all(p["source"] for p in plays) and not launched
# Stop during the recovery cancels it. A click before the idle card has
# loaded again still goes to the verified source, with no control grant.
start(3)
run_jobs()
assert w._hs_switch_pending()
w._hsw_moot()
w._hs_activity_rows = ()
player.current_url = None
wait_for(lambda: jobs, secs=0.5)
run_jobs()
assert not w._hsw_cur and len(plays) == 2
start(4)
run_jobs()
assert sessions[-1] == ("p1", "4", "") and not w._hsw_cur.control
assert plays[-1]["source"] and not launched
print("RESULT" + json.dumps(commands), flush=True)
os._exit(0)
""", tmp_path_factory)
    assert result == ["2", "3"]


def test_host_commands_for_movie_series_episode_and_view_only(tmp_path_factory):
    result = _child(_PRE + r"""
from dataclasses import replace
from PyQt6.QtWidgets import QMenu
from dopeiptv.services.server_vod import Title
from tests.test_server_vod import FakeClient
from dopeiptv.core import series_view
client = FakeClient("http://provider.invalid")
w.client = client
series = client.series_list(None)[0]
seasons = series_view.seasons(client.series_info("10")["episodes"])
ep = series_view.flow(seasons)[0]
host = None
sl.host_playback = lambda p: host
posted = []
sl.play_on_host = lambda p,source,stream,answers,**kw: posted.append((source,stream,kw))
def menu(row,kind,ctx=None):
    m = QMenu(w)
    w._hs_host_action(m,row,kind,ctx)
    m.aboutToShow.emit()
    run_jobs()
    return m
for row,kind,ctx in ((FILM,"movie",None),(series,"series",None),(ep,"episode",series)):
    m = menu(row,kind,ctx)
    a = m.actions()[0]
    assert a.isEnabled() and a.text().startswith(tr("hs_play_on_server")), a.text()
    if kind=="series":
        assert "Pilot" in a.text()
    a.trigger()
    run_jobs()
assert posted == [("p1","9001",{"idle":True,"media":"film","series":""}),
                  ("p1","100",{"idle":True,"media":"episode","series":"10"}),
                  ("p1","100",{"idle":True,"media":"episode","series":"10"})], posted
host = sl.Watching("Show", media="episode", stream="m_"+"b"*24, media_id="100",
                   series_id="10", media_source="p1", version=8, shared=True, joinable=True)
assert menu(series,"series").actions()[0].text()==tr("hs_stop_server")
assert menu(ep,"episode",series).actions()[0].text()==tr("hs_stop_server")
paired = replace(paired, scopes=("watch",))
assert not menu(series,"series").actions() and not menu(FILM,"movie").actions()
assert not menu(ep,"episode",series).actions()
assert not plays and not launched
# The host uses its own profile, resume point and existing playlist path.
accepted=[]
w._pb_play_movie = lambda row: accepted.append(row["name"]) or True
w._play_series_episode = lambda s,q,e,at: accepted.append(e["id"]) or True
for title in (Title("p1","film","9001",item=FILM),
              Title("p1","episode","100",series="10",ctx=series,seasons=seasons)):
    assert w._server_do("host_title", {"title":title})["ok"]
assert accepted==["Film","100"], accepted
print("RESULT"+json.dumps(True),flush=True)
os._exit(0)
""", tmp_path_factory)
    assert result


def test_watch_only_here_reserves_first_and_keeps_server_controls_separate(tmp_path_factory):
    result = _child(_PRE + r"""
from dataclasses import replace
host = sl.Watching("C1", source="p1", stream="1", shared=True, follow="host", version=1)
sl.activity = lambda p: sl.Status(channels=(host,))
sl.host_channel = lambda p: host
relay.url = lambda sid,fmt: "http://127.0.0.1:9/"+sid+"."+fmt
w.playlist_store.add(dict(id="copy",server="http://provider.invalid",username="one"))
w._conn_source=lambda:"copy"
sl.match_live_account=lambda p,tag:({"p1"},{"p1"})
w._hsw_counts=sw.Counts(time.monotonic(),(sw.SourceCount("p1",1,0,0),))
busy = [True]
def reserve(p,source,ident,series,private,replaces):
    calls.append(["file",source,ident,series,replaces])
    if busy[0]:
        raise full(1)
    return opened(2 if series else 1).session
sw.open_title = reserve
def stop(p,version):
    calls.append(["stop",version])
    busy[0] = False
sl.stop_on_host = stop
def play_title(ep=False):
    if ep:
        item = {"name":"Episode","id":"17"}
        w._hs_here_item = item
        w._start_playback("http://192.0.2.1/series/u/p/17.mkv", "Episode", None,17,"episode",
                          item=item)
    else:
        w._hs_here_item = FILM
        w._start_playback(FILM_URL, "Film",None,9001,"movie",item=FILM)
    w.series_ctx = None
    run_jobs()

reset()
live = hw._Live(opened(3).session,"","p1","1","live:1",URL[1],False,time.monotonic(),follow="host")
w._hsw_cur = live
player.current_url = URL[1]
play_title()
assert not plays and len(said["choice"])==1 and busy[0]
assert w._hsw_cur is live and not stopped and player.current_url==URL[1]
assert not any(c[0]=="end" for c in calls)
assert "C1" in said["choice"][0]["body"] and "Film" in said["choice"][0]["body"]
reset()
answer[0]=2
play_title()
assert not busy[0] and len(plays)==1 and relay.owns(player.current_url)
assert ["end",live.sid] in calls and w._hsw_cur is None
assert w._hs_media_current() and w._hsw_direct.file
assert w._last_playback["url"]==FILM_URL
bar = Bar(w)
for place in ("tv","films","series"):
    w._place_entered(place)
    assert bar.isVisible() and bar.here.isVisible() and bar.host.isHidden()
    assert "Film" in bar.origin.text() and "Home" in bar.origin.text()
reset()
w.series_ctx = {"series_id": "77"}
play_title(True)
assert w._last_playback["series_ctx"]["series_id"] == "77"
assert calls[0]==["file","p1","17","77",opened(1).session]
assert "Episode" in bar.origin.text()
assert not launched and relay.owns(player.current_url)
bar.here.click()
run_jobs()

assert ["end",opened(2).session] in calls
reset()
busy[0] = True
controller = paired
paired = replace(paired, scopes=("watch",))
answer[0] = 1
play_title()
assert not plays and not launched and not said["choice"] and busy[0]
assert w._hsw_viewer_direct("copy") and not w._hsw_external(FILM_URL,"Film","movie",9001,FILM)
reset()
paired = controller
answer[0] = 2
hosts = iter([host, replace(host, version=2)])
sl.host_channel = lambda p: next(hosts)
play_title()
assert not plays and not launched and busy[0] and len(said["choice"])==1
print("RESULT" + json.dumps(True), flush=True)
os._exit(0)
""", tmp_path_factory)
    assert result


def test_server_stays_visible_when_browsing_over_a_local_file(tmp_path_factory):
    result = _child(_PRE + r"""
host = sl.Watching("C1", source="p1", stream="1", shared=True, follow="host", version=1)
sl.activity = lambda p: sl.Status(channels=(host,))
player.current_url = "/music.flac"
w._playing_group = "local"
player.show()
w._hs_activity_sync()
card = w._hs_card
for place in ("music", "tv", "films", "series", "music"):
    w._place_entered(place)
    if place == "music":
        assert card.isHidden()
    else:
        def shown():
            run_jobs()
            return card.isVisible() and card.join.isVisible()
        wait_for(shown)
        assert shown() and card.channel.text() == "C1"
    assert player.isVisible() and player.current_url == "/music.flac"
assert not plays and not launched
for group in ("live", "movie", "episode"):
    w._playing_group = group
    player.current_url = FILM_URL
    for place in ("tv", "films", "series"):
        w._place_entered(place)
        wait_for(shown)
        assert shown() and card.channel.text() == "C1"
        assert player.current_url == FILM_URL
print("RESULT" + json.dumps(True), flush=True)
os._exit(0)
""", tmp_path_factory)
    assert result


def test_join_card_excludes_our_live_stream_on_play_join_and_refresh(tmp_path_factory):
    result = _child(_PRE + r"""
from dataclasses import replace
def take(item):
    n = item["stream_id"]
    w._start_playback(URL[n], item["name"], None, n, "live", item=item)
w.play_live_channel = take
w._hsw_shown = lambda source, cb: cb({str(k): v for k,v in ROW.items()})
w._place_entered("tv")
row = sl.Watching("C1", source="p1", stream="1", viewers=1, follow="live")
rows = ()
sl.host_channel = lambda p: None
sl.activity = lambda p: sl.Status(channels=rows, window_idle=True)
w._hs_activity_sync()
card = w._hs_card
def pump():
    for _ in range(3):
        app.processEvents()
        run_jobs()
def refresh():
    w._hs_activity_refresh()
    pump()
pump()
answers["open"] = [opened(1), opened(1), opened(1)]
start(1)
pump()
# The server lists our new session even when nobody else is watching.
rows = (row,)
refresh()
assert w._hsw_owns_player() and card.isHidden() and Bar(w).isVisible()
for place in ("films", "series", "tv"):
    w._place_entered(place)
    refresh()
    assert card.isHidden() and Bar(w).isVisible()
# Other broadcasts, including the same number on another source, remain.
rows = (row, replace(row, name="Other", source="p2"), replace(row, name="C2",stream="2"))
refresh()
assert card.isVisible() and card.channel.text()=="Other"
w._hs_activity_step(1)
assert card.channel.text()=="C2"
refresh()
assert card.channel.text()=="C2"
rows = (row,)
refresh()
assert card.isHidden()
for follow in ("live", "host"):
    rows = (replace(row, follow=follow, shared=True, version=4),)
    sl.host_channel = lambda p: rows[0] if rows[0].follow=="host" else None
    Bar(w).here.click()
    refresh()
    assert not player.current_url and card.isVisible() and card.join.isVisible()
    card.join.click()
    pump()
    assert w._hsw_owns_player() and w._hsw_cur.follow==follow
    assert card.isHidden() and Bar(w).isVisible()
    refresh()
    assert card.isHidden() and not card.join.isVisible()
assert len(plays)==3 and not launched
print("RESULT" + json.dumps(True), flush=True)
os._exit(0)
""", tmp_path_factory)
    assert result


def test_join_movie_uses_current_server_position_never_live_or_provider(tmp_path_factory):
    result = _child(_PRE + r"""
from dataclasses import replace
row = sl.Watching("The Film", stream="m_" + "a"*24, media="film", shared=True,
                  position=30, fmt="mkv")
sl.activity = lambda p: sl.Status(channels=(row,))
w._hs_activity_sync()
card = w._hs_card
def ready():
    run_jobs()
    return card.isVisible() and card.join.isVisible()
wait_for(ready)
assert ready() and card.channel.text() == row.name and tr("nav_movies") in card.live.text()
assert not card.here.isVisible()
relay.url = lambda key, fmt: "http://127.0.0.1:9/" + key + "." + fmt
started = []
w._start_playback = lambda *a, **k: started.append((a, k))
w._hs_hold_relay = lambda: None
card.join.click()
old = row
row = replace(row, stream="m_" + "b"*24)
run_jobs()
assert not started and not joined and not calls
row = replace(old, position=91.25, indexed=True)
card.join.click()
run_jobs()
assert not joined and not calls and not launched
(args, opts), = started
assert args[0].endswith(row.stream+".mkv?indexed=1") and args[4]=="recording"
assert opts["start_at"] == 91.25 and not opts["to_cast"]
print("RESULT" + json.dumps(True), flush=True)
os._exit(0)
""", tmp_path_factory)
    assert result


_SERVER_SELECTION = _PRE + r"""
from dataclasses import replace
w._hsw_shown = lambda source, cb: cb({str(k): v for k,v in ROW.items()})
relay.url=lambda key,fmt:"http://127.0.0.1:9/"+key+"."+fmt
w._hs_hold_relay=lambda:None
w._hs_account_sources=lambda local:({"p1"},{"p1"})
w._conn_cap=lambda account:1
def take(item):
    n=item["stream_id"]
    w._start_playback(URL[n],item["name"],None,n,"live",item=item)
w.play_live_channel=take
movie=sl.Watching("The Film", stream="m_"+"a"*24, media="film", shared=True, position=100, fmt="mkv",media_source="p1",media_id="42",version=4)
live=sl.Watching("C2",source="p1",stream="2",shared=True,follow="host",version=5)
host=movie
sl.host_playback=lambda p:host
sl.host_channel=lambda p:host if host and not host.media else None
sl.activity=lambda p:sl.Status(channels=(host,) if host else (),window_idle=host is None)
def connect(p,source,stream,private=False,replaces="",follow=""):
    calls.append(["session",stream,follow])
    if not follow:
        raise sl.LinkError(sl.FULL,409,error={"holders":[{"device":"the server"}]})
    return opened(int(stream), replaces)
sw.open_session=connect
"""


def test_ordinary_play_uses_the_window_before_join_with_one_or_many_slots(tmp_path_factory):
    result = _child(_SERVER_SELECTION + r"""
episode=replace(movie, media="episode",media_id="17",series_id="77",stream="m_"+"b"*24,name="Episode")
other=replace(live,stream="1",name="C1")
def change(p,source,stream,answers,**kw):
    global host
    assert p.may("control") and source=="p1"
    assert kw.get("version")==host.version if host else kw.get("idle") is True
    calls.append(["change",stream])
    host=replace({"2":live,"17":episode,"42":movie}[stream],version=host.version+1 if host else 1)
    return host
sl.play_on_host=change
def reserve(*a,**kw):
    calls.append(["file"])
    return opened(8).session
sw.open_title=reserve
def tick():
    for _ in range(3):
        run_jobs()
        app.processEvents()
def choose(target):
    if not target.media:
        start(2)
    elif target.media=="film":
        w._start_playback(FILM_URL,"Film",None,42,"movie",item=dict(FILM,stream_id=42))
    else:
        w._start_playback("http://192.0.2.1/series/u/p/17.mkv","Episode",None,17,"episode",
                          item={"id":"17","series_id":"77","name":"Episode"})
    tick()
w._place_entered("tv")
w._hs_activity_sync()
tick()
for limit in (1,3):
    w._conn_cap=lambda account:limit
    for initial in (None,other,live,movie,episode):
        for target in (live,movie,episode):
            w._hsw_moot()
            player.current_url=None
            tick()
            host=initial
            w._hs_activity_rows=()
            reset()
            choose(target)
            assert w._hs_media_current() and len(plays)==1 and not launched,state()
            assert not said["choice"] and not said["error"] and not said["toast"],state()
            assert [r for r in calls if r[0]=="change"]==(
                [] if initial==target else [["change", target.media_id or target.stream]]),state()
            assert [r for r in calls if r[0] in ("session","file","hold")]==(
                [] if target.media else [["session","2","host"]]),state()
            w._hs_activity_refresh()
            tick()
            assert w._hs_card.isHidden() and Bar(w).isVisible()
            assert w._hs_movie_follow if target.media else w._hsw_cur.follow=="host"
# A viewer can join the exact same programme, never choose a new one.
w._hsw_moot()
player.current_url=None
paired=replace(paired,scopes=("watch",))
host=movie
reset()
choose(live)
assert not calls and not plays and host==movie,state()
choose(movie)
assert w._hs_movie_follow and len(plays)==1 and not calls
print("RESULT"+json.dumps(True),flush=True)
os._exit(0)
""", tmp_path_factory)
    assert result


def test_a_window_that_cannot_take_the_play_leaves_it_to_this_computer(tmp_path_factory):
    """The server's window looks idle to this device while it plays what the
    device is told nothing of (its own file, music, a private title), or its
    lists show another source: an idle start is refused there. Ordinary Play
    then plays through the server as a session of this computer's own (docs/
    design/server-api.md 9.4, Ordinary Play 4) - nothing said, and no start
    asked of the window again for each channel while it stays as it is."""
    result = _child(_SERVER_SELECTION + r"""
from dopeiptv.ui import mw_home_activity as ha
host = None
version = [7]
def activity(p):
    calls.append(["activity"])
    return sl.Status(channels=(host,) if host else (), window_idle=host is None,
                     window_version=version[0])
sl.activity = activity
refusal = [("conflict", "the server player has changed")]
def refuse(p, source, stream, answers, **kw):
    calls.append(["change", stream, kw.get("idle")])
    code, message = refusal[0]
    status = sl.SCOPE if code == "scope" else sl.CONFLICT
    raise sl.LinkError(status, 409, error={"code": code, "message": message})
sl.play_on_host = refuse
def connect(p, source, stream, private=False, replaces="", follow=""):
    calls.append(["session", stream, follow, replaces])
    return opened(int(stream), replaces)
sw.open_session = connect
forced = []
w._hs_sources_soon = lambda force=False: forced.append(force)
def tick():
    for _ in range(4):
        run_jobs()
        app.processEvents()
def play(n):
    start(n)
    tick()
def asked(kind):
    return [c for c in calls if c[0] == kind]

# Something this device is told nothing of plays there: the start is refused,
# the window read again, and the channel plays as this computer's own.
reset()
play(2)
assert asked("change") == [["change", "2", True]] and len(asked("activity")) == 2, state()
assert asked("session") == [["session", "2", "", ""]], state()
assert len(plays) == 1 and relay.owns(plays[0]["source"]) and not launched, state()
assert not said["toast"] and not said["choice"] and not said["error"], state()
cur = w._hsw_cur
assert cur.sid == opened(2).session and not cur.follow and not cur.solo, \
    "its own session, and no 'only here' of a window that could not take the picture"

# The next channel while the window stays as it is: no start asked of it, the
# channel changed in one ask - what plays never ended first.
reset()
play(3)
assert not asked("change") and not asked("end"), state()
assert asked("session") == [["session", "3", "", opened(2).session]], state()
assert w._hsw_cur.sid == opened(3).session and len(plays) == 1 and not said["toast"]

# The window changed (its version): asked again - and it takes the play.
def accept(p, source, stream, answers, **kw):
    global host
    calls.append(["change", stream, kw.get("idle")])
    host = replace(live, stream=stream, name="C" + stream, version=version[0] + 1)
    return host
sl.play_on_host = accept
version[0] = 8
reset()
play(4)
assert asked("change") == [["change", "4", True]], state()
assert ["end", opened(3).session] in calls, "its own slot given up for the window's start"
assert asked("session")[-1][:3] == ["session", "4", "host"], state()
assert w._hsw_cur.follow == "host" and not said["toast"], state()

# Its lists show another source. This computer's own channel was given up for
# the start: stopped before the new one opens, never asked for again.
w._hsw_moot()
player.current_url = None
tick()
host = None
sl.play_on_host = refuse
refusal[0] = ("other_source", "the window's lists show another source: a channel of that one alone")
version[0] = 20
reset()
play(1)
assert asked("change") == [["change", "1", True]] and len(asked("activity")) == 1, state()
assert w._hsw_cur.sid == opened(1).session and not said["toast"], state()
w._hs_window_busy = (*w._hs_window_busy[:3], 0.0)       # its while is over
reset()
play(2)
assert asked("change") == [["change", "2", True]], state()
assert ["end", opened(1).session] in calls and stopped, state()
assert asked("session") == [["session", "2", "", ""]], state()
assert w._hsw_cur.sid == opened(2).session and player.current_url == URL[2], state()
assert [x["url"] for x in plays] == [URL[2]] and relay.owns(plays[0]["source"]), \
    "the channel given up is not played again beside the new one"
assert not said["toast"] and not said["error"], state()
assert w._last_playback["key"] == 2

# Any other refusal: said in the app's own words - the window's own only where
# it gave them -, and nothing played instead.
for code, message, words in (
        ("no_window", "no window of dopeIPTV runs on the server", tr("hs_screen_failed")),
        ("refused", "Kanalen finns inte", "Kanalen finns inte"),
        ("scope", "this device may not change this computer's channel", tr("hs_err_scope"))):
    w._hsw_moot()
    player.current_url = None
    tick()
    refusal[0] = (code, message)
    version[0] += 1
    forced.clear()
    reset()
    play(5)
    assert said["toast"] == [words] and not plays and not asked("session"), (code, state())
    assert (True in forced) == (code == "scope"), "what it may do there asked again at once"
assert ha.WINDOW_AGAIN_S >= 60
print("RESULT" + json.dumps(True), flush=True)
os._exit(0)
""", tmp_path_factory)
    assert result


def test_explicit_here_is_one_selection_and_cannot_silently_change_the_host(tmp_path_factory):
    result = _child(_SERVER_SELECTION + r"""
from PyQt6.QtWidgets import QMenu
def only_here():
    m=QMenu(w)
    w._hs_host_action(m,ROW[2])
    a,=[action for action in m.actions() if action.text()==tr("hs_here")]
    a.trigger()
    run_jobs()
def stop(p,expected):
    global host
    assert expected==host
    calls.append(["stop"])
    host=None
sl.stop_host_media=stop
def play(p,source,stream,answers,**kw):
    global host
    calls.append(["change",stream])
    host=live
    return live
sl.play_on_host=play
answer[0]=0
only_here()
assert said["choice"][0]["options"]==[tr("common_cancel"),tr("hs_play_on_server"),tr("hs_vod_start")]
assert host==movie and not plays and not launched
assert not player._ld_waiting, "Cancel: nothing is waited for any more"
reset()
# The third answer: the window changes to it and this computer follows.
answer[0]=1
only_here()
assert [c[0] for c in calls].count("change")==1 and "stop" not in [c[0] for c in calls],state()
assert host==live and len(said["choice"])==1 and not launched,state()
assert w._hsw_cur.follow=="host" and len(plays)==1,state()
w._hsw_cur=None
host=movie
reset()
def independent(*a,**kw):
    if host:
        return connect(*a,**kw)
    calls.append(["here"])
    return opened(2)
sw.open_session=independent
answer[0]=2
only_here()
assert host is None and len(plays)==1 and not w._hsw_cur.follow,state()
assert [c[0] for c in calls]==["session","stop","here"],state()
reset()
host=movie
sw.open_session=connect
start(2)
run_jobs()
assert w._hsw_cur.follow=="host" and host==live and not said["choice"],state()
print("RESULT"+json.dumps(True),flush=True)
os._exit(0)
""", tmp_path_factory)
    assert result


def test_unavailable_server_and_lost_replies_are_not_the_same(tmp_path_factory):
    result = _child(_SERVER_SELECTION + r"""
def unavailable(*args):
    raise sl.LinkError(sl.UNREACHABLE,detail=sl.UNMADE)
def lost(*args):
    raise sl.LinkError(sl.UNREACHABLE)
w.playlist_store.add(dict(id="p1",server="http://provider.invalid",username="test"))
sl.match_live_account=lost
start(2)
run_jobs()
assert not plays and not launched
reset()
w._hs_activity_rows=(live,)
sl.match_live_account=unavailable
start(2)
run_jobs()
assert not plays and not launched
w._hs_activity_rows=()
reset()
start(2)
run_jobs()
assert len(plays)==1 and not plays[0]["source"] and not said["choice"],state()
reset()
sl.match_live_account=lambda *a:({"p1"},{"p1"})
sl.activity=lost
start(1)
run_jobs()
assert not plays and not launched and not calls,state()
print("RESULT"+json.dumps(True),flush=True)
os._exit(0)
""", tmp_path_factory)
    assert result


def test_a_server_no_way_reaches_is_not_waited_for_at_every_channel(tmp_path_factory):
    """Paired, the server switched off or out of reach from away (mobile
    data): the first channel waits for the account check with the loading
    indicator up; the next ones play here at once, the server asked behind
    them; the app's own reconnect and the archive play here too, never "the
    home server's channel could not be played here". Past UNMADE_S a channel
    waits ACCOUNT_QUICK_MS at most; a server that answers is asked first."""
    result = _child(_SERVER_SELECTION + r"""
from dopeiptv.ui import mw_home_activity as ha
w.playlist_store.add(dict(id="p1",server="http://provider.invalid",username="test"))
asked=[]
def unavailable(*args):
    asked.append(1)
    raise sl.LinkError(sl.UNREACHABLE,detail=sl.UNMADE)
sl.match_live_account=unavailable
sl.activity=unavailable
def untold(*args, **kw):       # what plays here meanwhile is not told either
    raise sl.LinkError(sl.UNREACHABLE,detail=sl.UNMADE)
sw.hold_direct=untold
waits=[]
real_wait=player.show_waiting
player.show_waiting=lambda title, reconnect=False, pixmap=None: (
    waits.append([title,reconnect]), real_wait(title, reconnect, pixmap))[1]
reset()
start(2)
assert not plays and waits==[["C2",False]] and player._ld_waiting and len(jobs)==1,state()
run_jobs()
assert len(plays)==1 and not plays[0]["source"] and not player._ld_waiting,state()
for n in (3,4):
    reset()
    w._hs_unmade_at=time.monotonic()
    start(n)
    assert len(plays)==1 and not plays[0]["source"] and len(waits)==1,state()
    before=len(asked)
    run_jobs()
    assert len(asked)==before+1 and len(plays)==1 and not said["toast"],state()
reset()
w._hs_unmade_at=time.monotonic()
w._reconnect_key=4
start(4)
run_jobs()
assert len(plays)==1 and not said["toast"] and not said["error"],state()
reset()
w._hs_unmade_at=time.monotonic()
start(5,catchup=True)
run_jobs()
assert len(plays)==1 and not said["toast"] and not said["error"],state()
# Long since the server was last asked: a moment at most, then here.
ha.ACCOUNT_QUICK_MS=50
reset()
w._hs_unmade_at=time.monotonic()-ha.UNMADE_S-1
waits.clear()
start(6)
assert not plays and waits==[["C6",False]],state()
wait_for(lambda: bool(plays),5)
assert len(plays)==1 and not plays[0]["source"],state()
run_jobs()
assert len(plays)==1 and not said["toast"],state()
# The server answers: asked first, as ever - nothing plays before its answer.
sl.match_live_account=lambda *a:(asked.append(1),({"p1"},{"p1"}))[1]
reset()
start(1)
assert not plays and jobs,state()
run_jobs()
assert w._hs_unmade_at is None
# The activity poll finding no way to it says so too.
w._hs_reached(sl.LinkError(sl.UNREACHABLE,detail=sl.UNMADE))
assert w._hs_unmade_fresh()
w._hs_reached(sl.LinkError(sl.UNREACHABLE))
assert w._hs_unmade_at is None, "a lost reply is no server out of reach"
print("RESULT"+json.dumps(True),flush=True)
os._exit(0)
""", tmp_path_factory)
    assert result


@pytest.mark.parametrize("matched", [False, True])
def test_unreachable_server_plays_first_episode_without_a_queue(tmp_path_factory, matched):
    result = _child(_SERVER_SELECTION + f"matched={matched!r}\n" + r"""
w.playlist_store.add(dict(id="p1",server="http://provider.invalid",username="test"))
def unavailable(*args):
    raise sl.LinkError(sl.UNREACHABLE,detail=sl.UNMADE)
sl.match_live_account=(lambda *a:({"p1"},{"p1"})) if matched else unavailable
sl.activity=unavailable
w._start_playback("http://192.0.2.1/series/u/p/17.mkv","Episode",None,17,"episode",
                  item={"id":"17","series_id":"77","name":"Episode"})
run_jobs()
assert len(plays)==1 and not plays[0]["source"] and not said["choice"],state()
assert w._last_playback["ep_index"] == -1 and w._ep_index_override == -1
assert not any(c[0] in ("session","file","change") for c in calls),state()
print("RESULT"+json.dumps(True),flush=True)
os._exit(0)
""", tmp_path_factory)
    assert result


def test_ordinary_play_waits_for_movie_identity_and_never_reserves_a_second_copy(tmp_path_factory):
    result = _child(_SERVER_SELECTION + r"""
def reserve(*a):
    calls.append(["file"])
    return opened(8).session
sw.open_title=reserve
w._conn_cap=lambda account:3
host=replace(movie, media_source="",media_id="",stream="media",joinable=False)
item=dict(FILM,stream_id=42)
def play():
    w._start_playback(FILM_URL,"Film",None,42,"movie",item=item)
    run_jobs()
play()
assert not calls and not plays and w._hs_switch_pending()
host=movie
wait_for(lambda:(run_jobs() or bool(w._hs_movie_follow)),2)
assert w._hs_movie_follow and len(plays)==1 and not calls
play()
assert len(plays)==1 and not calls, "the current film keeps its position"
w._hs_here_item=item
answer[0]=0
play()
assert said["choice"] and not calls and w._hs_movie_follow and len(plays)==1
print("RESULT"+json.dumps(True),flush=True)
os._exit(0)
""", tmp_path_factory)
    assert result


def test_server_movie_context_menu_then_tv_double_click(tmp_path_factory):
    result = _child(_SERVER_SELECTION + r"""
from PyQt6.QtWidgets import QMenu
from PyQt6.QtCore import QPoint
def change(p,source,stream,answers,**kw):
    global host
    calls.append(["change",stream,kw])
    assert kw.get("version")==host.version
    if stream=="42":
        host=replace(movie,version=host.version+1)
        return None   # the shared movie buffer isn't in the reply yet
    host=replace(live,version=host.version+1)
    return host
sl.play_on_host=change
host=live
w.mode="vod"
def trigger(m,*args):
    m.aboutToShow.emit()
    run_jobs()
    action,=[a for a in m.actions() if a.text()==tr("hs_play_on_server")]
    assert action.isEnabled()
    action.trigger()
    run_jobs()
QMenu.exec=trigger
w._context_menu(None,item=dict(FILM,stream_id=42),at=QPoint(10,10))
assert host.media=="film",calls
w.mode="live"
w.play_live_channel=mw.MainWindow.play_live_channel.__get__(w)
w._live_stream_address=lambda n,fmt:URL[int(n)]
w.list_model.set_items([ROW[2]],"live")
idx=w.list_model.index(0,0)
w.listw.setCurrentIndex(idx)
reads=[None]
sl.host_playback=lambda p:reads.pop() if reads else host
w.listw.doubleClicked.emit(idx)
run_jobs()

def joined():
    run_jobs()
    return w._hsw_cur and w._hsw_cur.follow=="host"
wait_for(joined, 3)
assert joined() and player.current_url==URL[2],state()
assert [r for r in calls if r[0] in ("change","session")]==[
    ["change","42",{"version":5,"media":"film","series":""}],
    ["change","2",{"version":6}],
    ["session","2","host"]],calls
assert not launched and not said["choice"]
print("RESULT"+json.dumps(True),flush=True)
os._exit(0)
""", tmp_path_factory)
    assert result


def test_controller_switches_between_server_movie_tv_and_episodes(tmp_path_factory):
    result = _child(_SERVER_SELECTION + r"""
episode=replace(movie, media="episode",media_id="17",series_id="77",stream="m_"+"b"*24,name="Episode",version=6)
def change(p,source,stream,answers,**kw):
    global host
    calls.append(["change",stream,kw])
    assert kw.get("version")==host.version
    host=replace({"2":live,"17":episode,"42":movie}[stream],version=host.version+1)
    return host
sl.play_on_host=change
w._hs_play_media(paired,host)
run_jobs()
reset()
def tick():
    run_jobs()
    app.processEvents()
    run_jobs()
def select(id):
    if id=="2":
        start(2)
    elif id=="17":
        w.series_ctx={"series_id":"77"}
        w._start_playback("http://192.0.2.1/series/u/p/17.mkv","Episode",None,17,"episode",item={"id":"17","name":"Episode"})
        w.series_ctx=None
    else:
        w._start_playback(FILM_URL,"The Film",None,42,"movie",item=dict(FILM,stream_id=42))
    tick()
for id in ("2","17","42","17","2","42"):
    select(id)
    assert (host.media_id or host.stream)==id
    assert w._hs_media_current()
    if id=="2":
        assert w._hsw_cur.follow=="host" and player.current_url==URL[2]
    else:
        assert w._hs_movie_follow and w._hs_movie_follow[3].media_id==id
    assert not said["choice"] and not launched

assert [r[1] for r in calls if r[0]=="change"] == ["2","17","42","17","2","42"]
assert [r for r in calls if r[0]=="session"] == [["session","2","host"]]*2
assert not any(r[0]=="hold" for r in calls)
# A preview and a stale choice must never retune the window.
reset()
w._hs_gate(URL[2],"C2",2,"live",ROW[2],False,True,True,False,lambda:None,quiet=True)
tick()
assert not calls
start(2)
host=replace(episode,version=host.version+1)
tick()
assert not calls and not w._hs_switch_pending()
w._hs_follow_check()
tick()
assert w._hs_movie_follow[3].media_id=="17"
# A delayed reply may precede the new shared DVR. Do not retry the command.
original=change
def delayed(*args,**kw):
    original(*args,**kw)
    w._playback_error("old film ended")
    raise sl.LinkError(sl.UNREACHABLE)
sl.play_on_host=delayed
reset()
start(2)
tick()
assert w._hs_switch_pending()
wait_for(lambda:(tick() or player.current_url==URL[2]),2)
assert player.current_url==URL[2] and w._hsw_cur.follow=="host"
assert [r[0] for r in calls if r[0] in ("change","session")]==["change","session"]
# Stop here while checking the current item cancels the command.
sl.play_on_host=original
select("42")
assert w._hs_movie_follow and w._hs_media_current(), (state(), host, w._hs_media_context)
reset()
start(2)
w._hs_media_leave()
tick()
assert not player.current_url and not w._hs_switch_pending(), (state(),w._hs_switch_stamp,w._hsw_stamp(),player.current_url)
assert not any(c[0] in ("change","session") for c in calls), calls
print("RESULT"+json.dumps(True),flush=True)
os._exit(0)
""", tmp_path_factory)
    assert result


def test_the_window_changed_shows_the_loading_indicator_with_the_logo(tmp_path_factory):
    result = _child(_SERVER_SELECTION + r"""
from PyQt6.QtGui import QPixmap
from dopeiptv.ui import mw_home_activity as ha
ha.SWITCH_WAIT_MS = 60
logo = QPixmap(8, 8)
logo.fill()
ROW[2]["stream_icon"] = "http://logo.invalid/c2.png"
w.logos.cache["http://logo.invalid/c2.png"] = logo
waits = []
real_wait = player.show_waiting
def show_waiting(title, reconnect=False, pixmap=None):
    waits.append([title, reconnect, bool(pixmap is not None and not pixmap.isNull())])
    real_wait(title, reconnect, pixmap)
player.show_waiting = show_waiting
real_play = player.play
def taking(*a, **k):
    player._ld_clear(keep_shown=True)       # play() takes the indicator over
    return real_play(*a, **k)
player.play = taking
asks = []
def change(p, source, stream, answers, **kw):
    global host
    calls.append(["change", stream])
    if fail[0]:
        raise sl.LinkError(sl.BAD_ANSWER)
    if ask[0] and not answers:
        raise sl.LinkError(sl.CONFLICT, 409, error={"code": "question", "question": {
            "q": "0123456789abcdef", "title": "Recording", "text": "Change it?",
            "choices": [{"label": "Change"}, {"label": "Cancel"}]}})
    host = replace(live, stream=stream, name="C" + stream, version=host.version + 1)
    return host
fail, ask = [False], [False]
sl.play_on_host = change
def under(*a, **k):
    asks.append(bool(player._ld_waiting))
    return choice(*a, **k)
w._choice_dialog = under
def settle(secs=0.2):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        run_jobs()
        app.processEvents()
        time.sleep(0.01)
def back_to_the_film():
    global host
    w._hsw_moot()
    player.current_url = None
    host = movie
    w._hs_play_media(paired, host)
    run_jobs()
    reset()
    waits.clear()
    asks.clear()
r = {}
back_to_the_film()
# The window plays the film: picking a channel changes the window, the
# indicator up at once, with the channel's logo - before anything is asked.
start(2)
r["at_once"] = [waits[:], player._ld_waiting, bool(jobs)]
settle()
r["played"] = [len(plays), player.current_url == URL[2], [c[1] for c in calls if c[0] == "change"]]
r["after"] = [player._ld_waiting, waits[-1][2]]
# Its rows never come: the indicator goes by itself.
back_to_the_film()
real_shown = w._hsw_shown
looks = []
def only_once(source, cb):
    looks.append(1)
    if len(looks) == 1:
        real_shown(source, cb)          # the switch's own look; the join's never comes
w._hsw_shown = only_once
start(2)
settle(0.01)
r["going_on"] = player._ld_waiting
settle()
r["gone"] = [player._ld_waiting, len(plays)]
# A newer ask's indicator stays: only the switch's own goes.
back_to_the_film()
looks.clear()
start(2)
settle(0.01)
w._hsw_wait_title("Other", False, ("newer",))
settle()
r["newer_kept"] = player._ld_waiting
w._hsw_wait_hide()
w._hsw_shown = real_shown
# The window refuses: gone, and said.
back_to_the_film()
fail[0] = True
start(2)
settle()
r["refused"] = [player._ld_waiting, bool(said["toast"]), len(plays)]
fail[0] = False
# The window's own question is never asked under it; it is back after.
back_to_the_film()
ask[0] = True
answer[0] = 0
start(2)
settle()
r["asked"] = [asks, len(waits), len(plays), player.current_url == URL[2]]
ask[0] = False
print("RESULT" + json.dumps(r), flush=True)
os._exit(0)
""", tmp_path_factory)
    assert result["at_once"] == [[["C2", False, True]], True, True], result
    assert result["played"] == [1, True, ["2"]], result
    assert result["after"] == [False, True], result
    assert result["going_on"] is True and result["gone"] == [False, 0], result
    assert result["newer_kept"] is True, result
    assert result["refused"] == [False, True, 0], result
    asked, shown, played, on = result["asked"]
    assert asked == [False] and shown >= 2 and played == 1 and on, result

def test_server_movie_holder_and_client_file_handover(tmp_path_factory):
    result = _child(_SERVER_SELECTION + r"""
def change(p,source,stream,answers,**kw):
    global host
    calls.append(["change",stream,kw])
    host=live
    return host
sl.play_on_host=change

# No active follow and no cached card. Look up the host before reserving
# anything, even when it is a movie without a channel ID.
reset()
start(2)
run_jobs()
assert not said["choice"] and host is live and len(plays)==1
assert calls[-2:]==[["change","2",{"version":4}],["session","2","host"]],calls
assert len([c for c in calls if c[0]=="session"])==1
w._hsw_moot()
run_jobs()
host=None
sw.open_title=lambda *a,**kw:opened(8).session
w._hs_here_item=FILM
w._start_playback(FILM_URL,"Film",None,9001,"movie",item=FILM)
run_jobs()
assert w._hsw_direct.file
reset()
start(2)
run_jobs()
steps = [c for c in calls if c[0] in ("end","change","session")]
assert steps==[["end",opened(8).session],["change","2",{"idle":True}],["session","2","host"]],calls
assert not said["choice"] and not launched
w._hsw_moot()
run_jobs()
# Watching access never gives control, even on a joined film.
paired=replace(paired,scopes=("watch",))
host=movie
w._hs_play_media(paired,host)
run_jobs()
reset()
start(2)
run_jobs()
assert not any(r[0]=="change" for r in calls)
assert not plays and host is movie and not launched
print("RESULT"+json.dumps(True),flush=True)
os._exit(0)
""", tmp_path_factory)
    assert result


def test_follow_the_server_across_phone_stop_tv_film_episode_and_local_stop(tmp_path_factory):
    result = _child(_PRE + r"""
from dataclasses import replace
w._hsw_shown = lambda source, cb: cb({str(k): v for k, v in ROW.items()})
relay.url = lambda key, fmt: "http://127.0.0.1:9/" + key + "." + fmt
w._hs_hold_relay = lambda: None
w._hs_account_sources = lambda local: ({"p1"}, {"p1"})
def take(item):
    n = item["stream_id"]
    w._start_playback(URL[n], item["name"], None, n, "live", item=item)
w.play_live_channel = take
sessions = []
def connect(p, source, stream, private=False, replaces="", follow=""):
    sessions.append((stream, follow))
    return opened(int(stream), replaces)
sw.open_session = connect
def check():
    w._hs_follow_check()
    run_jobs()
    app.processEvents()
    run_jobs()
live = sl.Watching("C1", 1, False, ("TV",), "p1", "1", follow="host", version=1)
host = live
sl.host_playback = lambda p: host
sl.activity = lambda p: sl.Status(channels=(host,) if host else (), window_idle=host is None)
w._hs_join_channel(paired, live, lambda: True)
run_jobs()
app.processEvents()
assert w._hsw_cur.follow == "host" and player.current_url == URL[1]
bar = Bar(w)
assert not bar.isHidden() and "C1" in bar.origin.text() and paired.name in bar.origin.text()
assert not bar.host.isHidden()
from PyQt6.QtWidgets import QMenu
menu = QMenu(w)
w._hs_host_action(menu, ROW[1])
assert menu.actions()[0].text() == tr("hs_stop_server")
w._last_stream_error_ts = time.time()
w._stream_retries = w.MAX_STREAM_RETRIES - 1
w._reconnect_live("eof")
assert w._stream_retries == w.MAX_STREAM_RETRIES
host = None
w._retry_last_stream()   # EOF races a Stop from another controller
run_jobs()
assert w._hs_wait_host and not player.current_url and w._hsw_cur is None, state()
assert bar.here.isVisible() and sessions == [("1", "host")]
check()
assert w._hs_wait_host and not player.current_url
host = replace(live, name="C2", stream="2", version=3)
check()
assert player.current_url == URL[2] and w._hsw_cur.follow == "host", state()
assert w._stream_retries == 0
assert "C2" in bar.origin.text() and not w._hs_wait_host
film = sl.Watching("The Film", stream="m_" + "a"*24, media="film", shared=True,
                   position=100, fmt="mkv", media_source="p1", media_id="42", version=4)
host = film
check()
assert player.current_url.endswith(film.stream+".mkv") and w._hs_movie_follow
assert w._now_playing().group == "vod" and w._now_playing().key == "42"
assert "The Film" in bar.origin.text() and not bar.host.isHidden()
seen = []
w._np_reveal_soon = seen.append
w.switch_mode = lambda mode: seen.append(mode)
w._jump_to_now_playing()
assert seen == ["42","vod"] and not said["toast"], (seen, said)
w._hs_account_sources = lambda local: ({"p1"}, set())
w._jump_to_now_playing()
assert "The Film" in said["toast"][-1] and seen == ["42","vod"]
w._hs_account_sources = lambda local: ({"p1"}, {"p1"})
host = replace(film, stream="m_" + "b"*24, name="Series", programme="Pilot",
               media="episode", series_id="5", media_id="64", version=5)
w._playback_error("old film buffer withdrawn")
run_jobs()
assert w._now_playing().series_ctx["series_id"] == "5"
assert "Pilot" in bar.origin.text() and player.current_url.endswith(host.stream+".mkv")
host = None
check()
assert w._hs_wait_host and not player.current_url
host = replace(live, name="C3", stream="3")
check()
assert player.current_url == URL[3] and w._hsw_cur.follow == "host", state()
host = None
check()
host = live
w._hs_follow_check()
bar.here.click()                 # cancel while the answer is in flight
run_jobs()
assert not w._hs_wait_host and not w._hs_follow_timer.isActive() and not player.current_url
assert sessions == [("1", "host"), ("2", "host"), ("3", "host")] and not launched
print("RESULT" + json.dumps(True), flush=True)
os._exit(0)
""", tmp_path_factory)
    assert result


def test_stop_the_host_from_the_channel_menu_and_idle_card_without_joining(tmp_path_factory):
    result = _child(_PRE + r"""
from dataclasses import replace
from PyQt6.QtWidgets import QMenu
live = sl.Watching("C1", source="p1", stream="1", shared=True, follow="host", version=1)
host = live
sent = []
def stop(p, row):
    global host
    sent.append(row)
    host = None
sl.stop_host_channel = stop
sl.host_channel = lambda p: host
sl.activity = lambda p: sl.Status(channels=(host,) if host else (), window_idle=host is None)
w._hs_activity_sync()
card = w._hs_card
run_jobs()
wait_for(lambda: (run_jobs() or card.isVisible()))
assert card.stop.isVisible() and card.join.isVisible()
menu = QMenu(w)
w._hs_host_action(menu, ROW[1])
w._hs_host_action(menu, ROW[2])
assert [a.text() for a in menu.actions()] == [tr("hs_stop_server"), tr("hs_here"),
                                            tr("hs_play_on_server"), tr("hs_here")]
answer[0] = 0
card.stop.trigger()
assert not sent
answer[0] = 1
menu.actions()[0].trigger()
run_jobs()
assert sent == [live] and not plays and not launched and not card.stop.isVisible()
host = live
other = QMenu(w)
w._hs_host_action(other, ROW[1])
other.aboutToShow.emit()
run_jobs()
assert other.actions()[0].text() == tr("hs_stop_server")
w._hs_activity_refresh()
run_jobs()
card.stop.trigger()
run_jobs()
assert sent == [live, live] and not plays
host = live
paired = replace(paired, scopes=("watch",))
w._hs_activity_sync()
run_jobs()
assert not card.stop.isVisible()
w._hs_activity_stop()
run_jobs()
assert len(sent) == 2 and not plays
print("RESULT" + json.dumps(True), flush=True)
os._exit(0)
""", tmp_path_factory)
    assert result


def test_a_play_before_the_server_answered_a_stop_leaves_nothing_busy(tmp_path_factory):
    """Stop on the server from the card, and something played here before the
    server's answer came: the command was left as on its way for good, so the
    window followed nothing and asked nothing of the server until Stop was
    pressed. A later command's own busy mark is not the old answer's to end."""
    result = _child(_PRE + r"""
live = sl.Watching("C1", source="p1", stream="1", shared=True, follow="host", version=1)
sent = []
sl.stop_host_channel = lambda p, row: sent.append(row)
sl.host_channel = lambda p: live
sl.activity = lambda p: sl.Status(channels=(live,))
w._hs_activity_sync()
card = w._hs_card
run_jobs()
wait_for(lambda: (run_jobs() or card.isVisible()))
answer[0] = 1
card.stop.trigger()
assert w._hs_screen_busy and jobs
w._hsw_gen += 1                  # a play here, before the answer
run_jobs()
assert sent == [live] and not w._hs_screen_busy, w._hs_screen_busy
# The same, with a command of its own begun meanwhile: that one's mark stays.
w._hs_activity_refresh()
run_jobs()
card.stop.trigger()
assert w._hs_screen_busy and jobs
w._hsw_gen += 1
w._hs_controls_clear()
w._hs_screen_busy = True         # another command's
run_jobs()
assert w._hs_screen_busy
print("RESULT" + json.dumps(True), flush=True)
os._exit(0)
""", tmp_path_factory)
    assert result


def test_joined_film_stop_here_does_not_send_stop_and_only_control_can_stop_host(tmp_path_factory):
    result = _child(_PRE + r"""
from dataclasses import replace
relay.url = lambda key, fmt: "http://127.0.0.1:9/" + key + "." + fmt
w._hs_hold_relay = lambda: None
row = sl.Watching("Cinema", stream="m_" + "c"*24, media="film", shared=True,
                  position=100, fmt="mkv", version=4)
sent = []
sl.stop_host_media = lambda p, current: sent.append(current.stream)
w._hs_play_media(paired, row)
bar = Bar(w)
assert not bar.host.isHidden() and "Cinema" in bar.origin.text()
player.stop_btn.click()
run_jobs()
assert not sent and not player.current_url and not w._hs_movie_follow and bar.isHidden()
w._hs_play_media(paired, row)
answer[0] = 0
bar.host.click()
assert not sent and player.current_url
answer[0] = 1
bar.host.click()
run_jobs()
assert sent == [row.stream] and not player.current_url and not w._hs_wait_host
paired = replace(paired, scopes=("watch",))
w._hs_play_media(paired, row)
assert bar.host.isHidden()
w._hs_media_stop_host()
run_jobs()
assert sent == [row.stream] and player.current_url
player.stop_btn.click()
assert bar.isHidden() and not w._hs_movie_follow
print("RESULT" + json.dumps(True), flush=True)
os._exit(0)
""", tmp_path_factory)
    assert result


def test_the_pill_its_menu_the_options_menu_and_tv_mode_s_tiles_are_one_set_of_choices(tmp_path_factory):
    """What plays from the server is said by a pill in the picture's corner.
    Its menu, the player's options menu (the keyboard's way) and TV mode's
    Options all read the window's one list of choices, so none of them can
    offer what another would refuse. Waiting for the server to play again
    is one line over the picture with Stop waiting."""
    result = _child(_PRE + r"""
from dataclasses import replace
from PyQt6.QtWidgets import QMenu
relay.url = lambda key, fmt: "http://127.0.0.1:9/" + key + "." + fmt
w._hs_hold_relay = lambda: None
w._hs_account_sources = lambda local: ({"p1"}, {"p1"})
w._hsw_shown = lambda source, cb: cb({str(k): v for k, v in ROW.items()})
def take(item):
    n = item["stream_id"]
    w._start_playback(URL[n], item["name"], None, n, "live", item=item)
w.play_live_channel = take
sw.open_session = lambda p, source, stream, private=False, replaces="", follow="": \
    opened(int(stream), replaces)
sent = []
sl.stop_host_media = lambda p, current: sent.append(current.stream)


def menu_rows():
    m = QMenu()
    w._hs_pill_menu(m)
    rows = ["-" if a.isSeparator() else (a.text().replace("&&", "&"), a.isEnabled())
            for a in m.actions()]
    m.deleteLater()
    return rows


def options():
    return [text for text, _ in player.extras_by_group().get("elsewhere", [])]


def tiles():
    return [(words, sub, on) for words, sub, on, _ in w._tv_server_tiles()]


told = []
class Page:
    def refresh_server(self):
        told.append(tiles())
w._tv_page = Page()
w._tv_guide_in = lambda: None        # a guide in just now: this page is a stand-in, no widget

# Nothing from the server: no pill, no line, no entry, no tile.
pill, line = player.origin_btn, player.origin_wait
assert not player.origin_name() and not player.origin_waiting()
assert pill.isHidden() and line.isHidden() and tiles() == [] and menu_rows() == []
base = options()
assert not {tr("hs_stop_server"), tr("hs_show"), tr("hs_here")} & set(base)

# A film joined from it, by a device that controls the server.
row = sl.Watching("Cinema", stream="m_" + "c" * 24, media="film", shared=True,
                  position=100, fmt="mkv", version=4)
w._hs_play_media(paired, row)
app.processEvents()
said_of_it = tr("hs_stream_from", name="Home") + " · Cinema"
assert player.origin_name() == "Home" == pill.name() and pill.has_menu() and not pill.isHidden()
assert pill.accessibleName() == said_of_it == pill.toolTip()
assert menu_rows() == [(tr("hs_stop_here"), True), "-", (tr("hs_stop_server"), True)], menu_rows()
assert options() == base + [tr("hs_stop_server")], options()
assert tiles() == [(tr("hs_stop_server"), "Home", True)] == told[-1]

# The options menu's entry asks as the pill's does; No leaves all as it was.
answer[0] = 0
dict(player.extras_by_group()["elsewhere"])[tr("hs_stop_server")]()
run_jobs()
assert not sent and player.current_url and len(said["choice"]) == 1
# TV mode's tile, answered yes: stopped there, and here as Stop does.
answer[0] = 1
w._tv_server_tiles()[0][3]()
run_jobs()
assert sent == [row.stream] and not player.current_url
assert not player.origin_name() and pill.isHidden()
assert tiles() == [] == told[-1] and options() == base and menu_rows() == []

# A device that may only watch: the pill, with Stop here alone - and no
# entry or tile, since the Stop key is that already.
paired = replace(paired, scopes=("watch",))
w._hs_play_media(paired, row)
app.processEvents()
assert pill.name() == "Home" and not pill.isHidden()
assert menu_rows() == [(tr("hs_stop_here"), True)] and options() == base and tiles() == []
player.stop_btn.click()
run_jobs()
assert pill.isHidden() and not player.origin_name()

# The server's channel followed by a device that controls it: where the
# picture is said first, then the three choices.
paired = replace(paired, scopes=("admin",))
live = sl.Watching("C1", 1, False, ("TV",), "p1", "1", follow="host", version=1)
host = live
sl.host_playback = lambda p: host
sl.activity = lambda p: sl.Status(channels=(host,) if host else (), window_idle=host is None)
w._hs_join_channel(paired, live, lambda: True)
run_jobs()
app.processEvents()
assert w._hsw_cur.follow == "host" and player.current_url == URL[1], state()
rows = menu_rows()
assert rows[0] == (w._hs_state_words(), False) and rows[0][0] in (tr("hs_rec_where"), tr("hs_controlling"))
assert rows[1:] == [(tr("hs_here"), True), (tr("hs_stop_here"), True), "-",
                    (tr("hs_stop_server"), True)], rows
assert options() == base + [tr("hs_here"), tr("hs_stop_server")], options()
assert tiles() == [(tr("hs_here"), "Home", True), (tr("hs_stop_server"), "Home", True)]
assert pill.name() == "Home" and "C1" in pill.accessibleName()
# While one of them is on its way neither can be pressed again - anywhere.
w._hs_screen_busy = True
assert [on for _, _, on in tiles()] == [False, False] and options() == base
assert [r[1] for r in menu_rows() if r != "-"] == [False, False, True, False]
w._hs_screen_busy = False

# It stops there while this computer follows it: one line in the picture's
# middle, Stop waiting its only choice - the line's button, and a tile.
host = None
w._hs_follow_check()
run_jobs()
app.processEvents()
run_jobs()
assert w._hs_wait_host and not player.current_url, state()
assert player.origin_waiting() and not player.origin_name() and pill.isHidden()
assert not line.isHidden() and not player.isHidden()
assert line.words.text() == tr("hs_wait_for_host", name="Home")
assert line.leave.text() == tr("hs_stop_waiting") == line.leave.accessibleName()
assert line.leave.accessibleDescription() == line.words.text()
assert menu_rows() == [(tr("hs_stop_waiting"), True)] and options() == base
assert tiles() == [(tr("hs_stop_waiting"), "Home", True)] == told[-1]
line.leave.click()
run_jobs()
assert not w._hs_wait_host and not player.origin_waiting() and line.isHidden()
assert tiles() == [] == told[-1] and menu_rows() == []
print("RESULT" + json.dumps(True), flush=True)
os._exit(0)
""", tmp_path_factory)
    assert result


def test_the_pill_names_the_server_while_the_parental_lock_is_shut(tmp_path_factory):
    """A channel the person picked from their own lists plays through the
    server: the pill says so whether or not a parental PIN is set and the
    lock open this session (it was there only after the lock had been
    opened once - "sometimes not there"). With the lock shut it names the
    server alone - no title, nothing to act on - and a kids profile none."""
    result = _child(_PRE + r"""
def take(item):
    n = item["stream_id"]
    w._start_playback(URL[n], item["name"], None, n, "live", item=item)
w.play_live_channel = take
w._hsw_shown = lambda source, cb: cb({str(k): v for k, v in ROW.items()})
sw.open_session = lambda p, source, stream, private=False, replaces="", follow="": \
    opened(int(stream), replaces)
pill = player.origin_btn
plain = tr("hs_stream_from", name="Home")

w.parental.set_pin("1234")
assert w.parental.has_pin() and not w.parental.session_unlocked
reset()
start(1)
run_jobs()
app.processEvents()
assert w._hsw_cur is not None and player.current_url == URL[1], state()
assert player.origin_name() == "Home" and not pill.isHidden(), "no pill with the lock shut"
assert pill.toolTip() == plain and not pill.has_menu() and w._hs_choices() == []

# The lock opened: the title and the choices too; shut again: the name alone.
w.parental.session_unlocked = True
w._hs_activity_sync()
assert player.origin_name() == "Home" and pill.toolTip() == plain + " · C1" and pill.has_menu()
w.parental.session_unlocked = False
w._hs_activity_sync()
assert player.origin_name() == "Home" and pill.toolTip() == plain and not pill.has_menu()
# A zap with the lock shut: the next channel said too.
start(2)
run_jobs()
app.processEvents()
assert player.current_url == URL[2] and player.origin_name() == "Home" and not pill.isHidden()

# A kids profile: no pill.
w._profile_kids = lambda: True
w._hs_activity_sync()
assert player.origin_name() == "" and pill.isHidden()
print("RESULT" + json.dumps(True), flush=True)
os._exit(0)
""", tmp_path_factory)
    assert result


def test_stop_here_is_the_stop_button_and_a_server_stop_lets_the_screen_sleep(tmp_path_factory):
    """Stop here is the player's own Stop - the button, which also ends a
    recording riding the player and the wake lock. The server stopping while
    this computer follows it leaves the stream and keeps the follow: the same
    housekeeping, but the button not pressed (the pop-out stays)."""
    result = _child(_PRE + r"""
relay.url = lambda key, fmt: "http://127.0.0.1:9/" + key + "." + fmt
w._hs_hold_relay = lambda: None
w._hs_account_sources = lambda local: ({"p1"}, {"p1"})
w._hsw_shown = lambda source, cb: cb({str(k): v for k, v in ROW.items()})
def take(item):
    n = item["stream_id"]
    w._start_playback(URL[n], item["name"], None, n, "live", item=item)
w.play_live_channel = take
sw.open_session = lambda p, source, stream, private=False, replaces="", follow="": \
    opened(int(stream), replaces)
pressed, slept, ended = [], [], []
player.stop_btn.clicked.connect(lambda *_: pressed.append(1))
w.wake.release = lambda *a, **k: slept.append(1)
w.rec.finish_all_inplayer = lambda reason="": ended.append(reason)

row = sl.Watching("Cinema", stream="m_" + "c" * 24, media="film", shared=True,
                  position=100, fmt="mkv", version=4)
sent = []
sl.stop_host_media = lambda p, current: sent.append(current.stream)
w._hs_play_media(paired, row)
bar = Bar(w)
assert w._hs_media_current() and player.current_url
pressed.clear(); slept.clear(); ended.clear()
bar.here.click()
run_jobs()
assert pressed == [1] and slept and ended == ["playback stopped"], (pressed, slept, ended)
assert not player.current_url and bar.isHidden() and not sent

# Stop on the server, confirmed: it stops there, and here as Stop does.
w._hs_play_media(paired, row)
pressed.clear(); slept.clear(); ended.clear()
answer[0] = 1
bar.host.click()
run_jobs()
assert sent == [row.stream] and pressed == [1] and slept and not player.current_url

# Following its channel when it stops there.
live = sl.Watching("C1", 1, False, ("TV",), "p1", "1", follow="host", version=1)
host = live
sl.host_playback = lambda p: host
sl.activity = lambda p: sl.Status(channels=(host,) if host else (), window_idle=host is None)
w._hs_join_channel(paired, live, lambda: True)
run_jobs()
app.processEvents()
assert w._hsw_cur.follow == "host" and player.current_url == URL[1], state()
pressed.clear(); slept.clear(); ended.clear()
host = None
w._hs_follow_check()
run_jobs()
app.processEvents()
run_jobs()
assert w._hs_wait_host and not player.current_url, state()
assert slept and ended == ["playback stopped"] and not pressed, (pressed, slept, ended)
print("RESULT" + json.dumps(True), flush=True)
os._exit(0)
""", tmp_path_factory)
    assert result


def test_rights_changed_on_the_server_are_this_computer_s_and_a_follow_goes_on(tmp_path_factory):
    """What the server says this computer may do there is kept with the
    pairing as it is learnt (core/server_link.learn) - no pairing again. A
    film followed meanwhile plays on, its Stop on the server button as the
    rights say now; another pairing's answer is none of this one's."""
    result = _child(_PRE + r"""
from dataclasses import replace
relay.url = lambda key, fmt: "http://127.0.0.1:9/" + key + "." + fmt
w._hs_hold_relay = lambda: None
w._hs_account_sources = lambda local: ({"p1"}, {"p1"})
kept = []
def keep(settings, new):
    global paired
    kept.append(new)
    paired = new
sl.save = keep
paired = replace(paired, scopes=("watch",))
row = sl.Watching("Cinema", stream="m_" + "c" * 24, media="film", shared=True,
                  position=100, fmt="mkv", version=4)
w._hs_play_media(paired, row)
bar = Bar(w)
url = player.current_url
assert w._hs_media_current() and bar.host.isHidden() and w._hs_movie_follow

w._hs_keep_learnt(None)
w._hs_keep_learnt(paired)
w._hs_keep_learnt(replace(paired, device="d_" + "1" * 16, scopes=("admin",)))
w._hs_keep_learnt(replace(paired, token="dpt1_y", scopes=("admin",)))
assert not kept and paired.scopes == ("watch",), "another pairing's answer is not this one's"

old = paired
# Which of the server's accounts a channel followed is on, as it was asked.
w._hs_accounts = ((old, ("x",), "p1", "tag"), 0.0, {"p1"}, {"p9"})
w._hs_live_link = (old, ("x",), "p1", "p9")
w._hs_keep_learnt(replace(paired, scopes=("watch", "control")))
assert kept == [paired] and paired.may("control") and paired != old and sl.same_pairing(paired, old)
assert relay.paired is paired
assert w._hs_accounts == ((paired, ("x",), "p1", "tag"), 0.0, {"p1"}, {"p9"}), w._hs_accounts
assert w._hs_live_link == (paired, ("x",), "p1", "p9"), w._hs_live_link
assert w._hs_media_current() and player.current_url == url and not stopped, state()
assert w._hs_movie_follow[0] == paired and w._hs_media_context[0] == paired
assert not bar.host.isHidden(), "it may stop the server now"

w._hs_keep_learnt(replace(paired, scopes=("watch",)))
assert not paired.may("control") and w._hs_media_current() and player.current_url == url
assert bar.host.isHidden() and not stopped

# Only how it is reached from away changed: kept, nothing drawn again.
kept.clear()
away = sl.Away("0123456789abcdef" + sl.remote_find.NAME_SUFFIX, (("ipv4", "81.2.69.160", 40000),))
w._hs_keep_learnt(replace(paired, away=away))
assert len(kept) == 1 and paired.away == away and w._hs_media_current()

# A child's device from now on: nothing of the server's activity is its.
w._hs_keep_learnt(replace(paired, kids=True))
assert paired.kids and not w._hs_media_current()
print("RESULT" + json.dumps(True), flush=True)
os._exit(0)
""", tmp_path_factory)
    assert result


def test_a_viewer_whose_account_the_window_took_is_stopped_and_offered_the_join(tmp_path_factory):
    """The server's window began to play on the account a viewer without
    control watched a channel of its own on: its session ends there and
    none is opened in its place (``409 host_playing``). Whichever notices
    first - the tick's renewal, or the stream's end and its reconnect -,
    the picture is stopped as Stop does, so nothing reconnects; why is said
    on the video in the words a refused start gets, and the server's card,
    with Join, asked for at once."""
    result = _child(_PRE + r"""
from dataclasses import replace
paired = replace(paired, scopes=("watch",))
HOST = sl.LinkError(sl.CONFLICT, 409, error={"code": "host_playing",
                                             "message": "join the server player on this account"})
later, ended = [], []
w._hs_activity_later = lambda: later.append(1)
w.rec.finish_all_inplayer = lambda why: ended.append(why)


def counts():
    answers["counts"] = sw.Counts(time.monotonic(), (sw.SourceCount("p1", 1, 2, 0),))


def clear():
    calls.clear()
    later.clear()
    ended.clear()
    stopped.clear()
    for v in said.values():
        v.clear()


# The tick's renewal notices first: the session is no more, and asking
# for the channel again is refused.
reset()
counts()
answers["open"] = [opened(5)]
start(1)
run_jobs()
assert w._hsw_cur is not None and player.current_url == URL[1], state()
counts()
clear()
answers["renew"]["s_" + "5" * 20] = False
answers["open"] = [HOST]
tick()
wait_for(lambda: said["error"], 3.0)
got = state()
assert got["stopped"] == 1 and got["cur"] is None and got["playing"] is None, got
assert got["current"] is None and got["error"] == [tr("hs_join_only")] and not got["toast"], got
assert set(ended) == {"playback stopped"}, "Stop's own path"
assert later, "the server's card, with Join, at once"
assert ["open", "p1", "1", False, ""] in got["calls"], got
calls.clear()
w._retry_last_stream()
run_jobs()
assert not calls and len(plays) == 1, "nothing reconnects"

# The stream's end comes first: its reconnect is refused.
reset()
counts()
answers["open"] = [opened(6)]
start(2)
run_jobs()
assert w._hsw_cur is not None and player.current_url == URL[2], state()
counts()
clear()
answers["open"] = [HOST]
w._reconnect_key = 2
start(2)
run_jobs()
wait_for(lambda: said["error"], 3.0)
got = state()
assert got["stopped"] == 1 and got["cur"] is None and got["current"] is None, got
assert got["error"] == [tr("hs_join_only")] and not got["toast"] and later, got
assert "playback stopped" in ended, "Stop's own path"
assert tr("hs_join_only") not in got["status"], "on the video, not lost in the status line"
calls.clear()
w._retry_last_stream()
run_jobs()
assert not [c for c in calls if c[0] == "open"], "nothing reconnects"

# Another channel picked while the window holds the account is no drop:
# what plays plays on, and it is said beside it as before.
reset()
counts()
answers["open"] = [opened(3)]
start(3)
run_jobs()
assert player.current_url == URL[3], state()
counts()
clear()
answers["open"] = [HOST]
start(4)
run_jobs()
got = state()
assert got["stopped"] == 0 and got["current"] == URL[3] and got["cur"] == "s_" + "3" * 20, got
assert got["toast"] == [tr("hs_join_only")] and not got["error"], got
print("RESULT" + json.dumps(True), flush=True)
os._exit(0)
""", tmp_path_factory)
    assert result


def test_the_server_changing_under_a_follow_is_said_in_the_picture_s_corner(tmp_path_factory):
    """The server's window goes on to another channel, a film or an episode
    while this computer follows it: the picture changes by itself, and why
    is said where a typed channel number shows - in the words the card has.
    Not for the same channel joined again, a provider's title in another
    buffer of its own, a device followed that is not the server, the change
    this computer asked for itself, nor over a number being typed."""
    result = _child(_PRE + r"""
from dataclasses import replace
from PyQt6.QtWidgets import QMenu
from dopeiptv.ui import mw_home_activity as ha
w._hsw_shown = lambda source, cb: cb({str(k): v for k, v in ROW.items()})
relay.url = lambda key, fmt: "http://127.0.0.1:9/" + key + "." + fmt
w._hs_hold_relay = lambda: None
shown = []
w._chan_entry_show = lambda text, ms: shown.append([text, ms])


def take(item):
    n = item["stream_id"]
    w._start_playback(URL[n], item["name"], None, n, "live", item=item)


w.play_live_channel = take
sw.open_session = lambda p, source, stream, private=False, replaces="", follow="": opened(int(stream), replaces)


def words(name):
    return [tr("hsw_h_channel", device="Home", channel=name), ha.SWITCHED_MS]


def look():
    w._hs_follow_check()
    run_jobs()
    run_jobs()


# A channel followed: the server zaps.
paired = replace(paired, scopes=("watch",))
play = sl.Watching("C1", 1, False, ("TV",), "p1", "1", follow="host", version=3)
now = [play]
sl.host_channel = lambda p: now[0] if now[0] is not None and not now[0].media else None
sl.host_playback = lambda p: now[0]
w._hs_join_channel(paired, play, lambda: True)
run_jobs()
assert w._hsw_cur.follow == "host" and not shown, state()
look()
assert not shown, "nothing changed there"
now[0] = replace(play, name="C2", stream="2", version=4)
look()
assert shown == [words("C2")] and w._hsw_cur.stream == "2", (shown, state())
look()
assert len(shown) == 1, "said once"
w._hsw_cur.follow_retry = True          # its session asked for again: the same channel
look()
assert len(shown) == 1 and w._hsw_cur.stream == "2", shown

# A number being typed keeps the corner.
w._chan_buffer = "1"
now[0] = replace(play, name="C3", stream="3", version=5)
look()
assert len(shown) == 1 and w._hsw_cur.stream == "3", (shown, state())
w._chan_buffer = ""

# It goes on to a film, the film to another buffer of its own, then to an
# episode, then back to a channel.
film = sl.Watching("Cinema", stream="m_" + "c" * 24, media="film", shared=True, position=100,
                   fmt="mkv", version=6, media_source="p1", media_id="42")
now[0] = film
look()
assert shown[1:] == [words("Cinema")] and w._hs_movie_follow, (shown, state())
now[0] = replace(film, stream="m_" + "d" * 24, version=7)
look()
assert len(shown) == 2 and w._hs_movie_follow[3].stream == "m_" + "d" * 24, "the same film"
now[0] = sl.Watching("Show", stream="m_" + "e" * 24, media="episode", shared=True, fmt="mkv",
                     version=8, media_source="p1", media_id="100", series_id="10",
                     programme="S1 E1")
look()
assert shown[2:] == [words("Show · S1 E1")], shown
now[0] = replace(play, name="C4", stream="4", version=9)
look()
assert shown[3:] == [words("C4")] and w._hsw_cur and w._hsw_cur.stream == "4", (shown, state())

# The change this computer asked for itself is said by its own note alone.
paired = replace(paired, scopes=("watch", "control"))
s.setValue(sl.K_WATCH, "true")
w._hs_follow_context = w._hsw_stamp()[1:]
del shown[:]
said["toast"].clear()


def change(p, source, stream, answers, **guard):
    now[0] = replace(play, name="C5", stream=stream, version=10)
    return now[0]


sl.play_on_host = change
menu = QMenu(w)
w._hs_host_action(menu, ROW[5])
act = next(a for a in menu.actions() if a.text() == tr("hs_play_on_server"))
act.trigger()
run_jobs()
run_jobs()
assert said["toast"] == [tr("hsw_h_channel", device="Home", channel="C5")], said
assert not shown, shown
print("RESULT" + json.dumps(True), flush=True)
os._exit(0)
""", tmp_path_factory)
    assert result


def test_a_dead_channel_on_the_server_never_ends_the_zapping(tmp_path_factory):
    """A zap through the server's window to a channel whose provider sends
    the server no picture is no dead end (#123): nothing said in a toast,
    the window waits for that channel with its name in the picture, and the
    channel up and down - the phone's, TV mode's, the media keys' - go on
    from it, never from the channel that played before it, each press from
    where the last went. Tried again by itself no sooner than DOWN_RETRY_S
    and joined once the server has its picture, the server told nothing
    again; a window that took a channel and never shares it is waited for
    the same, joined at once when it does. Stop waiting ends it all."""
    result = _child(_PRE + r"""
from dataclasses import replace
from dopeiptv.ui import mw_commands as mc, mw_home_activity as ha
ha.DOWN_RETRY_S = 3.0
paired = replace(paired, scopes=("watch", "control"))
s.setValue(sl.K_WATCH, "true")
relay.url = lambda key, fmt: "http://127.0.0.1:9/" + key + "." + fmt
w._hs_hold_relay = lambda: None
w._hs_account_sources = lambda local: ({"p1"}, {"p1"})
w._conn_cap = lambda account: 1
w._hsw_shown = lambda source, cb: cb({str(n): row for n, row in ROW.items()})
host = [sl.Watching("C1", 1, False, ("TV",), "p1", "1", shared=True, follow="host", version=1)]
sl.host_channel = lambda p: host[0] if host[0] is not None and not host[0].media else None
sl.host_playback = lambda p: host[0]
sl.activity = lambda p: sl.Status(channels=(host[0],) if host[0] else (),
                                  window_idle=host[0] is None)
dead, unshared, changes = {"2"}, set(), []
rows = [ROW[n] for n in range(1, 7)]


def change(p, source, stream, answers, **kw):
    changes.append(stream)
    host[0] = replace(host[0], stream=stream, name="C" + stream, version=host[0].version + 1,
                      joinable=stream not in unshared)
    return host[0]


def connect(p, source, stream, private=False, replaces="", follow=""):
    calls.append(["session", stream, follow])
    if not follow:
        raise sl.LinkError(sl.FULL, 409, error={"holders": [{"device": "the server"}]})
    if stream in dead:
        raise sl.LinkError(sl.NO_DATA, 503)
    return opened(int(stream), replaces)


def take(item):
    n = item["stream_id"]
    w._start_playback(URL[n], item["name"], None, n, "live", item=item)


sl.play_on_host = change
sw.open_session = connect
w.play_live_channel = take
mc._rows_job = lambda self, client: (lambda: rows)


def pump(secs, until=None):
    end = time.monotonic() + secs
    while time.monotonic() < end and not (until and until()):
        run_jobs()
        app.processEvents()
        time.sleep(0.02)


def words():
    return w.player.origin_wait.words.text() if w.player.origin_waiting() else ""


def down(n):
    return tr("hs_wait_channel_down", channel="C%s" % n, name="Home")


def sessions():
    return [c[1] for c in calls if c[0] == "session"]


w._place_entered("tv")
w._hs_activity_sync()
pump(0.3)
start(1)
pump(3, lambda: player.current_url)
assert w._hsw_cur and w._hsw_cur.follow == "host" and player.current_url == URL[1], state()
w.mode = "vod"      # the list shows no channels: a step goes through the whole source

# The zap: the server's window takes C2, its provider sends no picture.
reset()
start(2)
pump(4, lambda: words())
assert changes == ["2"] and sessions() == ["2"], state()
assert words() == down(2) and not player.current_url and w._hsw_cur is None, state()
assert not said["toast"] and not said["error"], said
assert w._hs_zap_anchor() == "2"

# Channel up from it: C3 - not C2 again from C1, which played last.
reset()
assert w._play_channel_step(1)
pump(4, lambda: player.current_url)
assert changes[-1] == "3" and player.current_url == URL[3] and w._hsw_cur.stream == "3", state()
assert w._hs_zap_anchor() is None, "something plays: the steps go from it"

# Two dead ones: each press goes on from where the last one went - the
# phone's, then the media keys', then TV mode's.
reset()
dead.update({"4", "5"})
assert w._play_channel_step(1)
pump(4, lambda: words() == down(4))
assert words() == down(4) and w._hs_zap_anchor() == "4", state()
w.mpris_command("next")
pump(4, lambda: words() == down(5))
assert changes[-2:] == ["4", "5"] and words() == down(5), (changes, state())
w._tv_lineup = rows
w._tv_zap(-1)
pump(4, lambda: words() == down(4))
assert changes[-1] == "4" and words() == down(4), (changes, state())
assert not said["toast"] and not said["error"], said

# C4's provider comes back: joined by itself, not at once after the try,
# and the server is told nothing again.
reset()
dead.discard("4")
told = len(changes)
pump(1.5)
assert not sessions(), "not tried again at once"
pump(8, lambda: player.current_url)
assert player.current_url == URL[4] and w._hsw_cur.follow == "host", state()
assert len(changes) == told, changes

# A window that takes the channel and never shares it: waited for the
# same, and joined at once when it does.
reset()
unshared.add("6")
start(6)
pump(12, lambda: words())
assert changes[-1] == "6" and words() == down(6) and not sessions(), state()
assert not said["toast"], said
unshared.discard("6")
host[0] = replace(host[0], joinable=True, version=host[0].version + 1)
pump(4, lambda: player.current_url)
assert player.current_url == URL[6] and sessions() == ["6"], state()

# Stop waiting ends it: the steps have nothing to go on from.
reset()
dead.add("1")
start(1)
pump(4, lambda: words())
assert words() == down(1), state()
w._hs_media_leave()
assert not w._hs_wait_host and w._hs_zap_anchor() is None and not words()
assert not w._play_channel_step(1)
print("RESULT" + json.dumps(changes), flush=True)
os._exit(0)
""", tmp_path_factory)
    assert result == ["2", "3", "4", "5", "4", "6", "1"]


def test_a_device_followed_that_is_not_the_server_changes_without_the_server_s_words(tmp_path_factory):
    """A paired leader's channel followed (not the server's window): its
    change is not the server's to be named for."""
    result = _child(_PRE + r"""
from dataclasses import replace
paired = replace(paired, scopes=("watch",))
w._hsw_shown = lambda source, cb: cb({str(k): v for k, v in ROW.items()})
shown = []
w._chan_entry_show = lambda text, ms: shown.append([text, ms])


def take(item):
    n = item["stream_id"]
    w._start_playback(URL[n], item["name"], None, n, "live", item=item)


w.play_live_channel = take
sw.open_session = lambda p, source, stream, private=False, replaces="", follow="": opened(int(stream), replaces)
leader = "a" * 24
play = sl.Watching("C1", 1, False, ("TV",), "p1", "1", follow=leader)
w._hs_join_channel(paired, play, lambda: True)
run_jobs()
assert w._hsw_cur.follow == leader, state()
new = replace(play, name="C2", stream="2")
sl.status = lambda p: sl.Status(channels=(new,))
w._hs_follow_check()
run_jobs()
run_jobs()
assert w._hsw_cur.stream == "2" and not shown, (shown, state())
print("RESULT" + json.dumps(True), flush=True)
os._exit(0)
""", tmp_path_factory)
    assert result


def test_play_on_the_server_computer_asks_before_replacing_what_it_is_not_shown(tmp_path_factory):
    """The menu's Play on the server computer with nothing shown playing
    there is sent for an idle window alone. A window that is not idle after
    all plays what this device is told nothing of: asked first, Cancel what
    Enter answers, and sent then for the window as it was when asked - one
    changed meanwhile is left alone. What the window shows is replaced as
    before, now for the window as it is."""
    result = _child(_PRE + r"""
from dataclasses import replace
from PyQt6.QtWidgets import QMenu
from dopeiptv.ui import message_box
paired = replace(paired, scopes=("watch", "control"))
sl.host_channel = lambda p: None
sent = []
busy = [True]
status = [sl.Status(window_idle=True, window_version=7)]
asked = []
sl.activity = lambda p: (asked.append(1), status[0])[1]
CONFLICT = sl.LinkError(sl.CONFLICT, 409, error={"code": "conflict",
                                                 "message": "the server player has changed"})


def change(p, source, stream, answers, **guard):
    sent.append([source, stream, guard])
    if guard.get("idle") and busy[0]:
        raise CONFLICT
    if "version" in guard and guard["version"] != status[0].window_version:
        raise CONFLICT
    return None


sl.play_on_host = change


def play(n=2):
    del sent[:], asked[:]
    for v in said.values():
        v.clear()
    menu = QMenu(w)
    w._hs_host_action(menu, ROW[n])
    act = next(a for a in menu.actions() if a.text() == tr("hs_play_on_server"))
    act.trigger()
    run_jobs()
    run_jobs()
    run_jobs()


QUESTION = {"title": tr("hs_play_on_server"), "body": tr("hs_busy_body", target="C2"),
            "options": [tr("common_cancel"), tr("hs_play_on_server")]}
assert message_box.enter_index([(tr("common_cancel"), "normal"),
                                (tr("hs_play_on_server"), "primary")]) == 0

# An idle window takes it, nothing asked.
busy[0] = False
play()
assert sent == [["p1", "2", {"idle": True}]] and not said["choice"] and not asked, (sent, said)
assert said["toast"] == [tr("hsw_h_channel", device="Home", channel="C2")], said

# It plays what this computer is shown nothing of: asked - Cancel, or the
# question closed, sends nothing more.
busy[0] = True
for reply in (0, None):
    answer[0] = reply
    play()
    assert sent == [["p1", "2", {"idle": True}]] and said["choice"] == [QUESTION], (sent, said)
    assert not said["toast"], said

# Yes: for the window as it was when asked.
answer[0] = 1
play()
assert sent == [["p1", "2", {"idle": True}], ["p1", "2", {"version": 7}]], sent
assert said["choice"] == [QUESTION]
assert said["toast"] == [tr("hsw_h_channel", device="Home", channel="C2")], said

# It changed while the question was up: left alone, and said.
real_choice = w._choice_dialog


def slow(*a, **k):
    got = real_choice(*a, **k)
    status[0] = replace(status[0], window_version=8)
    return got


w._choice_dialog = slow
play()
w._choice_dialog = real_choice
assert sent == [["p1", "2", {"idle": True}], ["p1", "2", {"version": 7}]], sent
assert said["toast"] == [tr("hs_screen_failed")], said

# Meanwhile it began something this computer is shown: replaced as what
# is shown always was, for the window as it is - no question.
film = sl.Watching("Cinema", stream="m_" + "c" * 24, media="film", shared=True, fmt="mkv",
                   version=8, media_source="p1", media_id="42")
status[0] = sl.Status(window_idle=False, window_version=8, channels=(film,))
play()
assert sent == [["p1", "2", {"idle": True}], ["p1", "2", {"version": 8}]] and not said["choice"], sent

# Its lists show another source, or a server that says no version: said, not asked.
status[0] = sl.Status(window_idle=True, window_version=0)
play()
assert sent == [["p1", "2", {"idle": True}]] and not said["choice"], sent
assert said["toast"] == [tr("hs_screen_failed")], said
status[0] = sl.Status(window_idle=True, window_version=9)
CONFLICT = sl.LinkError(sl.CONFLICT, 409, error={"code": "other_source", "message": "x"})
play()
assert sent == [["p1", "2", {"idle": True}]] and not said["choice"] and not asked, (sent, asked)
assert said["toast"] == [tr("hs_screen_failed")], said
print("RESULT" + json.dumps(True), flush=True)
os._exit(0)
""", tmp_path_factory)
    assert result


def test_movie_follows_new_provider_buffers_and_explicit_seeks_but_not_drift(tmp_path_factory):
    result = _child(_PRE + r"""
from dataclasses import replace
row = sl.Watching("The Film", stream="m_" + "a"*24, media="film", shared=True,
                  position=100, fmt="mkv", media_source="host", media_id="42")
sl.activity = lambda p: sl.Status(channels=(row,) if row else ())
sl.host_playback = lambda p: row
relay.url = lambda key, fmt: "http://127.0.0.1:9/" + key + "." + fmt
w._hs_hold_relay = lambda: None
def take(url, name, *args, **kw):
    player.current_url = url
    started.append((name, kw["start_at"]))
started = []
w._start_playback = take
w._hs_join_channel(paired, row, lambda: True)
run_jobs()
assert started == [("The Film", 100)] and w._hs_follow_timer.isActive()
player.playback_position = lambda: 83
player.playback_duration = lambda: 3600
w._hs_account_sources = lambda local: ({"host"}, set())
w._hs_movie_save()
assert not w.resume.saved_position("42", "movie")
w._hs_account_sources = lambda local: ({"host"}, {"host"})
w._hs_movie_save()
assert w.resume.saved_position("42", "movie") == 83
seeks = []
player.follow_movie_seek = seeks.append
old = row
for row in (replace(old, position=191), replace(old, stream="media", joinable=False)):
    w._hs_follow_check()
    run_jobs()
assert len(started) == 1 and not seeks
for serial, position in [(1, 270), (1, 271), (2, 0), (1, 272)]:
    row = replace(old, seek=serial, position=position)
    w._hs_follow_check()
    run_jobs()
assert seeks == [270, 0] and len(started) == 1
row = replace(old, stream="m_"+"b"*24, media="episode", media_id="72", series_id="5",
              name="Show", programme="Pilot", position=27)
w._hs_follow_check()
run_jobs()
assert started == [("The Film", 100), ("Show · Pilot", 27)]
w._hs_movie_save()
assert w.resume.saved_position("72", "episode") == 83
row = old
w._hs_follow_check()
w._hsw_moot()
run_jobs()
assert len(started) == 2 and not w._hs_follow_timer.isActive() and not calls and not joined
print("RESULT" + json.dumps(True), flush=True)
os._exit(0)
""", tmp_path_factory)
    assert result


def test_a_followed_film_reaching_its_end_on_the_server_first_is_left_to_end_here(tmp_path_factory):
    """The server's window is idle once its film has played to its end -
    a moment before this computer, which reads its buffer a second behind.
    That is no Stop: the last seconds are not cut, and the follow is kept
    for what the server plays next. Idle in the middle of the film is a
    Stop: the old stream is left and this computer waits."""
    result = _child(_PRE + r"""
row = sl.Watching("The Film", stream="m_" + "a"*24, media="film", shared=True,
                  position=100, fmt="mkv", media_source="host", media_id="42")
sl.activity = lambda p: sl.Status(channels=(row,) if row else ())
sl.host_playback = lambda p: row
relay.url = lambda key, fmt: "http://127.0.0.1:9/" + key + "." + fmt
w._hs_hold_relay = lambda: None
started, stopped = [], []
def take(url, name, *args, **kw):
    player.current_url = url
    started.append((name, kw["start_at"]))
w._start_playback = take
def stop():
    stopped.append(player.current_url)
    player.current_url = None
player.stop = stop
player.playback_duration = lambda: 3600
out = {}

def idle_at(position, ended=False):
    global row
    row = sl.Watching("The Film", stream="m_" + "a"*24, media="film", shared=True,
                      position=100, fmt="mkv", media_source="host", media_id="42")
    del started[:], stopped[:]
    w._hs_follow_stop()
    player.current_url = None
    player._eof_seen = False
    w._hs_join_channel(paired, row, lambda: True)
    run_jobs()
    assert len(started) == 1 and w._hs_movie_follow, state()
    player.playback_position = lambda: position
    player._eof_seen = ended
    row = None                              # the window: nothing plays
    w._hs_follow_check()
    run_jobs()
    return bool(stopped), bool(w._hs_wait_host)

out["last seconds"] = idle_at(3598)
out["on its last frame"] = idle_at(3600, ended=True)
out["the middle"] = idle_at(1200)
# What the server plays next is followed from the last frame, too.
idle_at(3600, ended=True)
row = sl.Watching("Next", stream="m_" + "b"*24, media="film", shared=True,
                  position=5, fmt="mp4", media_source="host", media_id="43")
w._hs_follow_check()
run_jobs()
out["next"] = started[-1]
print("RESULT" + json.dumps(out), flush=True)
os._exit(0)
""", tmp_path_factory)
    assert result["last seconds"] == [False, False], result
    assert result["on its last frame"] == [False, False], result
    assert result["the middle"] == [True, True], result
    assert result["next"] == ["Next", 5], result


def test_a_joined_film_s_seek_moves_the_server_s_player_or_says_why_it_cannot(tmp_path_factory):
    """The copy a follower reads holds only what the server's window read.
    With control a seek moves the window's own player - one request at a
    time, the newest place alone after it - and this computer follows that
    seek. Without control, or with a server that knows no seek, the player
    moves within what it holds, and a seek that lands short says why."""
    result = _child(_PRE + r"""
from dopeiptv.core.local_buffer import BufferWindow
from dopeiptv.ui.mw_home_activity import SEEK_SHORT_S
row = sl.Watching("The Film", stream="m_" + "a"*24, media="film", shared=True,
                  position=100, fmt="mkv", media_source="host", media_id="42")
sl.activity = lambda p: sl.Status(channels=(row,))
sl.host_playback = lambda p: row
relay.url = lambda key, fmt: "http://127.0.0.1:9/" + key + "." + fmt
w._hs_hold_relay = lambda: None
def take(url, name, *args, **kw):
    player.current_url = url
w._start_playback = take
sought, corner, here = [], [], []
answer_seek = [None]
def seek(p, ident, seconds):
    sought.append([ident, seconds])
    if answer_seek[0] is not None:
        raise answer_seek[0]
sl.seek_on_host = seek
w._chan_entry_show = lambda text, ms: corner.append(text)
player.seek_joined_here = lambda seconds: (here.append(seconds), 110.0)[1]
held = BufferWindow(90.0, 112.0)
why = tr("hs_seek_server", name="Home")
out = {}

def join(p):
    w._hs_follow_stop()
    player.current_url = None
    w._hs_paired = lambda: p
    w._hs_join_channel(p, row, lambda: True)
    run_jobs()
    assert w._hs_movie_follow and player.joined_seek_hook is not None, state()
    del sought[:], corner[:], here[:]
    return player.joined_seek_hook

# -- with control: the server's player is asked, this one waits for its seek
hook = join(paired)
first = hook(1800.0, held)
more = [hook(1900.0, held), hook(2000.0, held)]      # asked while the first is on its way
out["controller"] = [first, more, list(sought)]
run_jobs()
out["sent"] = list(sought)
out["corner"] = list(corner)
out["never here"] = list(here)

# -- the film changed there meanwhile: nothing moves here either
del sought[:], corner[:]
answer_seek[0] = sl.LinkError(sl.CONFLICT, 409)
taken = hook(600.0, held)
run_jobs()
out["conflict"] = [taken, list(here), why in corner]

# -- a server that knows no seek: within what this copy holds, said, and not asked again
answer_seek[0] = sl.LinkError(sl.NOT_FOUND, 404)
del sought[:], corner[:]
taken = hook(1800.0, held)
run_jobs()
again = hook(1800.0, held)
out["older server"] = [taken, list(here), why in corner, again, len(sought)]

# -- without control: its own copy alone
viewer = sl.Paired("0" * 32, "Home", "192.0.2.50", 3676, b"\0" * 32, "d_" + "1" * 16,
                   ("watch",), False, token="dpt1_y")
answer_seek[0] = None
hook = join(viewer)
out["viewer far"] = [hook(1800.0, held), list(corner)]
del corner[:]
out["viewer near"] = [hook(111.0, held), hook(100.0 + SEEK_SHORT_S, held), list(corner)]
out["viewer nothing held"] = [hook(95.0, None), list(corner)]
out["viewer asked the server"] = list(sought)
print("RESULT" + json.dumps(out), flush=True)
os._exit(0)
""", tmp_path_factory)
    key = "m_" + "a" * 24
    assert result["controller"] == [True, [True, True], []], result
    assert result["sent"] == [[key, 1800.0], [key, 2000.0]], "one at a time, then the newest alone"
    assert result["corner"] == ["30:00", "31:40", "33:20"], result
    assert result["never here"] == [], "its own reader waits for the server's seek"
    assert result["conflict"] == [True, [], False], result
    assert result["older server"] == [True, [1800.0], True, False, 1], result
    why = result["viewer far"][1]
    assert result["viewer far"][0] is False and len(why) == 1 and "Home" in why[0], result
    assert result["viewer near"] == [False, False, []], "a step within what it holds says nothing"
    assert result["viewer nothing held"][0] is False and len(result["viewer nothing held"][1]) == 1
    assert result["viewer asked the server"] == [], result


def test_failed_follow_returns_to_the_visible_card_and_does_not_probe_the_provider(tmp_path_factory):
    result = _child(_PRE + r"""
def take(item):
    n = item["stream_id"]
    w._start_playback(URL[n], item["name"], None, n, "live", item=item)

def pump_until(test):
    def ready():
        run_jobs()
        return test()
    wait_for(ready, secs=3)
    assert test(), state()

host = sl.Watching("C1", source="p1", stream="1", shared=True, follow="host", version=1)
sl.host_channel = lambda p: host
sl.activity = lambda p: sl.Status(channels=(host,))
w._hsw_shown = lambda source, cb: cb({str(n): row for n, row in ROW.items()})
w.play_live_channel = take
w._hs_activity_sync()
card = w._hs_card
pump_until(lambda: card.isVisible() and card.join.isVisible())
answers["open"] = [opened(1), sl.LinkError(sl.NO_DATA, 503), opened(2)]
card.join.click()
run_jobs()
assert w._hsw_cur and w._hsw_cur.follow == "host", state()
host = sl.Watching("C2", source="p1", stream="2", shared=True, follow="host", version=2)
w._hs_follow_check()
run_jobs()
pump_until(lambda: not player.current_url and card.isVisible() and card.channel.text() == "C2")
assert tr("hsw_h_server") in card.devices.text().lower() and card.join.isVisible()
assert w._hsw_cur is None and not launched and len(plays) == 1, state()
card.join.click()
run_jobs()
assert w._hsw_cur.stream == "2" and len(plays) == 2, state()
probes = []
w._early_probe_definitive = lambda *a: probes.append("early")
w._try_failover = lambda *a: probes.append("fallback")
w._diagnose_stream_failure = lambda *a: probes.append("diagnosis")
w._playback_error("lost relay")
w._stream_retries = w.MAX_STREAM_RETRIES
w._playback_error("lost relay")
pump_until(lambda: card.isVisible() and card.join.isVisible())
assert not w._hsw_cur and not probes and not launched and all(x["source"] for x in plays)
print("RESULT" + json.dumps(card.channel.text()), flush=True)
os._exit(0)
""", tmp_path_factory)
    assert result == "C2"


def test_a_different_login_with_the_same_channels_plays_independently(tmp_path_factory):
    result = _child(_PRE + r"""
from dopeiptv.core.connections import account_tag
host = sl.Watching("C1", source="p1", stream="1", shared=True, follow="host", version=1)
w._hs_activity_rows = (host,)
pl = w.playlist_store.add(dict(id="copy", server="http://provider.invalid", username="one"))
w._conn_source = lambda: "copy"
same = account_tag(pl, paired.token)
sl.match_live_account = lambda p, tag: ({"p1"}, {"p1"} if tag == same else set())
assert w._hs_check_account(paired)
run_jobs()
assert w._hs_can_join(paired, host) and w._hs_live_source("copy") == "p1"
w.playlist_store.update("copy", username="two")
w._hsw_shown = lambda source, cb: cb({str(k): v for k, v in ROW.items()})
start(2)
run_jobs()
assert not w._hs_can_join(paired, host) and w._hs_live_source("copy") == "copy"
assert not calls and not said["choice"] and len(plays) == 1 and not plays[0]["source"], state()
w.playlist_store.add(dict(id="p1", server="http://provider.invalid", username="two"))
w._conn_source = lambda: "p1"
assert w._hs_check_account(paired)
run_jobs()
assert not w._hs_can_join(paired, host) and not w._hs_live_source("p1")
w._conn_source = lambda: "copy"
w.playlist_store.update("copy", username="three")
start(1)
w._hsw_moot()
run_jobs()
assert len(plays) == 1 and not calls
print("RESULT" + json.dumps(True), flush=True)
os._exit(0)
""", tmp_path_factory)
    assert result


def test_idle_window_can_adopt_a_controllers_client_stream(tmp_path_factory):
    result = _child(_PRE + r"""
sl.activity = lambda p: sl.Status(window_idle=True)
w._hs_activity_sync()
card = w._hs_card
run_jobs()
wait_for(lambda: (run_jobs() or card.isVisible()))
assert card.isVisible() and not card.join.isVisible() and tr("toast_nothing_playing") == card.programme.text()
sl.activity = lambda p: None
w._hs_activity_refresh()
run_jobs()
assert card.isHidden() and not w._hs_window_idle
sl.activity = lambda p: sl.Status(window_idle=True)
w._hs_activity_refresh()
run_jobs()
answers["open"] = [opened(1)]
start(1)
run_jobs()
assert w._hsw_cur and w._hsw_cur.solo and not w._hsw_cur.follow, state()
wait_for(lambda: Bar(w).screen.isVisible())
assert Bar(w).screen.text() == tr("hs_show")
sl.host_channel = lambda p: None
commands = []
def adopt(p, source, stream, answers, *, version=0, idle=False):
    commands.append((source, stream, idle))
    return sl.Watching("C1", source="p1", stream="1", shared=True, follow="host", version=1)
sl.play_on_host = adopt
Bar(w).screen.click()
run_jobs()
assert commands == [("p1", "1", True)] and len(plays) == 1, state()
assert w._hsw_cur.follow == "host" and not w._hsw_cur.solo
print("RESULT" + json.dumps(True), flush=True)
os._exit(0)
""", tmp_path_factory)
    assert result


def test_control_is_per_play_and_the_server_picture_uses_the_same_session(tmp_path_factory):
    result = _child(_PRE + r"""
from dataclasses import replace
host = sl.Watching("C1", source="p1", stream="1", shared=True, follow="host", version=1)
sl.host_channel = lambda p: host
w._conn_cap = lambda account: 1
w._hsw_shown = lambda source, cb: cb({str(k): v for k, v in ROW.items()})
commands, sessions = [], []

def take(item):
    n = item["stream_id"]
    w._start_playback(URL[n], item["name"], None, n, "live", item=item)

def connect(p, source, stream, private=False, replaces="", follow=""):
    sessions.append((stream, follow))
    return opened(int(stream), replaces)

def change(p, source, stream, answers, *, version=0, idle=False):
    global host
    assert p.may("control") and (idle if host is None else host.version == version)
    commands.append(stream)
    host = sl.Watching("C" + stream, source=source, stream=stream, shared=True, follow="host",
                       version=version + 1)
    return host

def stop(p, version):
    global host
    assert p.may("control") and version == host.version
    commands.append("stop")
    host = None

def checked(*args, **kw):
    kw["session_check"][1]()
    return choice(*args, **kw)

w.play_live_channel = take
sw.open_session = connect
sl.play_on_host, sl.stop_on_host = change, stop
w._choice_dialog = checked
w._hs_activity_rows = (host,)
answer[0] = 1
start(2)
run_jobs()
w._hs_activity_rows = ()
assert w._hsw_cur.control and len(said["choice"]) == 1, state()
start(3)
run_jobs()
assert commands == ["2", "3"] and len(said["choice"]) == 1, state()
# A change from another controller does not break the next shared Play.
host = replace(host, stream="4", name="C4", version=4)
w._hs_follow_check()
run_jobs()
assert not w._hsw_cur.control and w._hsw_cur.stream == "4"
start(5)
run_jobs()
assert len(said["choice"]) == 1 and w._hsw_cur.control and w._hsw_cur.stream == "5"
before = w._hsw_cur
w._hs_screen_toggle()
run_jobs()
assert w._hsw_cur is before and before.solo and not before.control and not before.follow
assert commands[-1] == "stop" and len(sessions) == 4
# The channel gone from here before the server answered the next move (a
# play that went past the server took its place): nothing is left busy.
w._hs_screen_toggle()
assert w._hs_screen_busy and jobs
gone, w._hsw_cur = w._hsw_cur, None
run_jobs()
assert not w._hs_screen_busy and commands[-1] == "stop"
w._hsw_cur = gone
start(6)
run_jobs()
assert w._hsw_cur.solo and sessions[-1] == ("6", "")
w._hs_screen_toggle()
run_jobs()
assert not w._hsw_cur.solo and w._hsw_cur.follow == "host"
assert commands[-1] == "6" and len(sessions) == 5
previous, host = host, None
w._hs_follow_check()
run_jobs()
assert w._hsw_cur is None and w._hs_wait_host and not player.current_url
host = previous
w._hs_follow_check()
run_jobs()
assert not w._hsw_cur.solo and not w._hs_wait_host
w._hs_screen_toggle()
paired = replace(paired, scopes=("record",))
run_jobs()
w._hs_screen_toggle()
run_jobs()
assert not w._hs_controls_allowed(w._hsw_cur, paired) and commands[-1] == "6"
w._hsw_moot()
assert not w._hsw_cur and Bar(w).screen.isHidden()
print("RESULT" + json.dumps(commands), flush=True)
os._exit(0)
""", tmp_path_factory)
    assert result == ["2", "3", "5", "stop", "6"]


def test_a_join_follows_the_host_or_the_paired_leader_until_stop(tmp_path_factory):
    result = _child(_PRE + r"""
from dataclasses import replace
from PyQt6.QtWidgets import QMenu
paired = replace(paired, scopes=("record",))
assert not paired.may("admin")
w._hsw_shown = lambda source, cb: cb({str(k): v for k, v in ROW.items()})

def take(item):
    n = item["stream_id"]
    w._start_playback(URL[n], item["name"], None, n, "live", item=item)

w.play_live_channel = take
following = []
def follow_open(p, source, stream, private=False, replaces="", follow=""):
    following.append((stream, follow))
    return opened(int(stream), replaces)
sw.open_session = follow_open
for target in ("host", "a" * 24):
    reset()
    play = sl.Watching("C1", 1, False, ("TV",), "p1", "1", follow=target)
    w._hs_join_channel(paired, play, lambda: True)
    run_jobs()
    assert w._hsw_cur.follow == target and w._hs_follow_timer.isActive(), state()
    new = replace(play, name="C2", stream="2")
    sl.host_channel = lambda p: new
    sl.status = lambda p: sl.Status(channels=(replace(play, follow="b" * 24), new))
    if target == "host":
        w._hs_follow_check()
    else:
        # A renewal can race the leader's channel change.
        w._hsw_lost(w._hsw_cur, None, sl.LinkError(sl.NO_DATA, 503), w._hsw_stamp())
    run_jobs()
    assert following[-2:] == [("1", target), ("2", target)], (following, state())
    assert w._hsw_cur.stream == "2" and len(plays) == 2 and not launched
    w._hs_follow_check()
    run_jobs()
    assert len(plays) == 2, "the same channel stays put"
    new = replace(play, name="C3", stream="3")
    w._hs_follow_check()
    w._hsw_moot()
    run_jobs()
    assert not w._hs_follow_timer.isActive()
    assert len(plays) == 2 and w._hsw_cur is None, "a late answer after Stop"

menu = QMenu(w)
w._hs_host_action(menu, ROW[2])
assert not menu.actions(), "record alone gives no control"
paired = replace(paired, scopes=("record", "control"))
sent = []
def change(p, source, stream, answers, **guard):
    sent.append((source, stream, answers))
    if not answers:
        raise sl.LinkError(sl.CONFLICT, 409, error={"code": "question", "question": {
            "q": "a" * 16, "title": "Stop recording?", "text": "Test",
            "choices": [{"label": "Keep"}, {"label": "Stop", "kind": "danger"}]}})
sl.play_on_host = change
w._hs_host_action(menu, ROW[2])
assert menu.actions()[0].text() == tr("hs_play_on_server")
answer[0] = 1
menu.actions()[0].trigger()
run_jobs()
assert sent == [("p1", "2", []), ("p1", "2", [{"q": "a"*16, "i": 1}])], sent
assert len(plays) == 2 and not launched
print("RESULT" + json.dumps(following), flush=True)
os._exit(0)
""", tmp_path_factory)
    assert len(result) == 4


def test_join_from_status_only_plays_through_the_server(tmp_path_factory):
    result = _child(_PRE + r"""
# The explicit join in Settings must never turn into a direct play.
for code in (sl.NOT_FOUND, sl.UNREACHABLE):
    reset()
    answers["open"] = [sl.LinkError(code)]
    w._start_playback(URL[2], "C2", None, 2, "live",
                      item=dict(ROW[2], _hs_join=(paired.sid, "p1", "2")))
    run_jobs()
    assert [c[0] for c in calls if c[0] in ("open", "hold")] == ["open"], calls
    assert not plays and not launched and not jobs

reset()
answers["open"] = [opened(2)]
w._start_playback(URL[2], "C2", None, 2, "live",
                  item=dict(ROW[2], _hs_join=(paired.sid, "p1", "2")))
run_jobs()
print("RESULT" + json.dumps(state()), flush=True)
os._exit(0)
""", tmp_path_factory)
    assert result["cur"] == S[2]
    assert result["plays"][0]["source"].startswith("http://127.0.0.1:9/w_")
    assert not result["launched"]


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
    # A channel the lists do not show: neither named, joined nor stopped (D9).
    assert q["options"] == [_tr("common_cancel")]
    who = _tr("onb_list_sep").join([_tr("hsw_h_server_title", title="News"), _tr("hsw_h_taken")])
    assert q["body"] == _tr("hsw_full_body", who=who) and "C3" not in q["body"]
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
    class Host:
        def __init__(self, ok):
            self.ok = ok

        def _hsw_titles_ok(self):
            return self.ok
    got = _HomeWatchMixin._hsw_who(Host(True), holders)
    assert got == _tr("onb_list_sep").join([
        _tr("hsw_h_server"), _tr("hsw_h_server_title", title="News"), _tr("hsw_h_server"),
        _tr("hsw_h_taken"), _tr("hsw_h_private", device="Tab"),
        _tr("hsw_h_direct_title", device="Mac", title="Film"), _tr("hsw_h_direct", device="Mac2")])
    assert "Secret" not in got, "a private playback is named by its device alone"
    assert _tr("hsw_h_server") == "the server", "never that it records unless it says what"
    assert _HomeWatchMixin._hsw_who(Host(True), []) == _tr("hsw_h_taken")
    # N10: a film another device plays is named only while the lists here
    # show everything - never with a parental PIN set and the lock shut.
    shut = _HomeWatchMixin._hsw_who(Host(False), holders)
    assert "Film" not in shut and _tr("hsw_h_direct", device="Mac") in shut


def test_a_title_another_device_plays_is_named_only_with_the_lock_open():
    pytest.importorskip("PyQt6.QtCore")
    from dopeiptv.ui.mw_home_watch import _HomeWatchMixin

    class Lock:
        def __init__(self, pin, unlocked):
            self.pin, self.session_unlocked = pin, unlocked

        def has_pin(self):
            return self.pin

    class Host:
        def __init__(self, kids, lock):
            self.kids, self.parental = kids, lock

        def _profile_kids(self):
            return self.kids
    ok = _HomeWatchMixin._hsw_titles_ok
    assert ok(Host(False, Lock(False, False))), "no PIN: nothing hidden"
    assert ok(Host(False, Lock(True, True))), "the lock open"
    assert not ok(Host(False, Lock(True, False))), "the lock shut"
    assert not ok(Host(True, Lock(False, False))), "a kids profile"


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
    busy = seen["busy_room"]
    [q] = busy["choice"]
    assert q["body"] == _tr("hsw_unanswered_body") and busy["plays"] == [], \
        "a busy server: counts held are no room"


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
    assert no["calls"] == [], "the stream switch's guards are asked before the server (D5)"
    go_on = seen["guard_stop"]
    [p] = go_on["plays"]
    assert p["source"].startswith("http://127.0.0.1:9/w_") and go_on["cur"] == "s_" + "c" * 20
    assert go_on["stopped"] == 1, "the guard's own Stop on the way"
    assert seen["guard_stop_at"] == [["open", "p1", "5", False, ""]], \
        "what the answer asks is done once the server opened the play (N7)"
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
    assert seen["external"]["calls"] == [["hold", "p1", False, "Film", "external"]]
    assert seen["external"]["until"] and not seen["external"]["direct"], \
        "an external player's hold of its own, never the player's"


def test_a_film_in_place_of_a_channel_through_the_server_ends_it_only_to_play(seen):
    wait = seen["film_for_channel_wait"]
    assert wait["choice"] == [] and wait["calls"] == [] and wait["stopped"] == 0
    got = seen["film_for_channel"]
    assert got["calls"] == [["end", "s_" + "f" * 20], ["counts"], ["hold", "p1", False, "Film"]], \
        "the channel ends there, the counts asked again, the server told, the film opens"
    assert [p["url"] for p in got["plays"]] == ["http://192.0.2.1/movie/u/p/9001.mp4"]
    assert got["cur"] is None
    cancel = seen["film_for_channel_cancel"]
    assert len(cancel["choice"]) == 1 and cancel["calls"] == [] and cancel["plays"] == []
    assert cancel["stopped"] == 0 and cancel["cur"] == "s_" + "a" * 20, "Cancel: it plays on"


def test_private_viewing_asks_for_a_private_session_and_a_hold_that_names_nothing(seen):
    assert seen["private_on"]["calls"] == [["open", "p1", "4", True, ""]]
    assert seen["private_film"]["calls"] == [["hold", "p1", True, ""]]


def test_the_account_s_connections_are_counted_with_the_server_s(seen):
    # 3 in use there, 1 idle - counted: it gives way only to what is told to
    # the server, never to a connection of this computer's own -, this
    # computer's channel among them.
    assert seen["uses_live"] == [["home", "p1"]] * 3
    # ...and this computer's own direct hold, counted as its player.
    assert seen["uses_direct"] == [["home", "p1"]] * 2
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
}
#: ...and those that start one on what is no source's.
NO_SOURCE_S = {
    "_hs_rec_play": "the home server's own recording, through its relay",
    "_hs_lib_play": "a file of the home server's library, through its relay",
    "_podcast_play": "a podcast's episode",
    "_radio_play": "a station",
    "_web_activate": "a web page of the person's own",
    "_web_resolved": "a web page of the person's own",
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
            launches = [c for c in calls if named(c, "launch_window")]
            told = [c.lineno for c in calls if named(c, "_hsw_external")]
            for c in launches:
                seen += 1
                if fn.name in PAST_THE_GATE or fn.name in NO_SOURCE_S:
                    continue
                address = c.args[0]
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
    assert fails["ok"] is False and fails["refusal"] == "", \
        "a core that cannot start: the window's external player takes it, told (D12)"
    assert fails["started"] == [] and not any("192.0.2.1" in " ".join(x) for x in fails["loaded"])
    none = player_seen["none"]
    assert none["ok"] is True and none["started"] == ["http://192.0.2.1/live/u/p/1.ts"], \
        "no session of the server's: played as it always was"


# -- the review's second round (D1-D14): each scenario fails without its fix ----------------

_WINDOW_D = _PRE + r"""
S1 = "s_" + "1" * 20
FILM2_URL = "http://192.0.2.1/movie/u/p/9002.mp4"
FILM2 = {"name": "Film 2", "stream_id": 9002, "container_extension": "mp4"}
w._conn_player_source = lambda: "p1"


def drain():
    # An ask of the counts still on its thread from the scenario before
    # (a slow machine): answered before this one begins, never into it.
    a = w._hsw_counts_asked
    if a is not None:
        a.wait(10.0)
    for _ in range(5):
        app.processEvents()


def clean():
    reset()
    player.stop_btn.click()
    run_jobs()
    drain()
    reset()
    w._hsw_cur = w._hsw_direct = w._hsw_ext_wait = w._hsw_ext = None
    w._hsw_sweep = False
    w._hsw_bypass = w._hsw_ready = w._hsw_pending = w._hsw_retried = None
    w._hsw_reach = None
    w._hsw_counts = None
    w._hsw_said_here = False
    w._hsw_counts_tried = -1e9
    w._hsw_counts_asked = w._hsw_stale = w._hsw_ending = None
    answers["open"] = []
    answers["counts"] = None
    answers["renew"] = {}
    relay.pointed.clear()
    relay.forgot.clear()


def counts(in_use, limit, idle=0, ago=0.0):
    return sw.Counts(time.monotonic() - ago, (sw.SourceCount("p1", in_use, limit, idle),))


# D1: the channel already playing asked for again - the server answers its
# own session: the alias kept, nothing ended.
clean()
answers["open"] = [opened(1)]
start(1)
run_jobs()
first = w._hsw_cur.alias
reset()
answers["open"] = [sw.Opened(S1)]
start(1)
run_jobs()
run_jobs()
r["d1"] = dict(state(), alias=w._hsw_cur.alias if w._hsw_cur else None, first=first,
               forgot=list(relay.forgot), pointed=list(relay.pointed))

# D2: what the change was to replace is gone there (a 404): asked once
# without it; a 404 again is the channel's own - played here, the channel
# through the server ended there first and counted out (N3): no question.
clean()
answers["open"] = [opened(1)]
start(1)
run_jobs()
reset()
answers["open"] = [sl.LinkError(sl.NOT_FOUND, 404), opened(2)]
start(2)
run_jobs()
run_jobs()
r["d2_retry"] = state()
reset()
w._hsw_counts = counts(1, 1)
answers["counts"] = counts(0, 1)
answers["open"] = [sl.LinkError(sl.NOT_FOUND, 404), sl.LinkError(sl.NOT_FOUND, 404)]
start(3)
run_jobs()
run_jobs()
r["d2_direct"] = state()
answers["counts"] = None

# D3: a film in place of a channel another device watches too: ending it
# frees nothing - the counts asked again say so, the channel taken back
# before the question, Cancel leaves it playing.
clean()
answers["open"] = [opened("f")]
start(1)
run_jobs()
reset()
w._hsw_counts = counts(1, 1)
answers["counts"] = counts(1, 1)
answers["open"] = [opened("g")]
w._start_playback(FILM_URL, "Film", None, 9001, "movie", item=FILM)
run_jobs()
r["d3"] = dict(state(), pointed=list(relay.pointed))

# D4: the player plays the server's channel again itself (the picture's
# fallback): the same session's way, never None; a take that raises is
# refused and its session ended.
clean()
answers["open"] = [opened(1)]
start(1)
run_jobs()
reset()
ok = player.play(URL[1], "C1", local_buffer=True, buffer_key="live:1")
run_jobs()
r["d4_again"] = dict(state(), ok=ok)
reset()


def broken_watch(sid):
    raise RuntimeError("the relay broke")


relay.watch = broken_watch
answers["open"] = [opened(2)]
start(2)
run_jobs()
run_jobs()
del relay.watch
r["d4_raise"] = state()

# D5: a guard that says no to a film: nothing ended or told there.
clean()
w._hsw_counts = counts(0, 2)
real_ask = w._guard_stream_ask
w._guard_stream_ask = lambda *a, **k: None
w._start_playback(FILM_URL, "Film", None, 9001, "movie", item=FILM)
run_jobs()
w._guard_stream_ask = real_ask
r["d5"] = state()

# D6: a direct hold outlives nothing - the tick drops one for what no longer
# plays; a play of nothing of the server's ends it once the path ran; an
# external player's hold ends with its process, or at once when none started.
clean()
w._hsw_direct = hw._Direct("s_" + "e" * 20, "p1", time.monotonic(), key="9001")
answers["counts"] = counts(1, 2)
tick()
run_jobs()
r["d6_tick"] = dict(state(), direct=w._hsw_direct is not None)

clean()
w._hsw_counts = counts(0, 2)
w._start_playback(FILM_URL, "Film", None, 9001, "movie", item=FILM)
run_jobs()
for _ in range(10):
    app.processEvents()         # the path's own look once it ran: the film plays, kept
had = w._hsw_direct.sid if w._hsw_direct else None
reset()
real_served = w._hs_served
w._hs_served = lambda: set()
start(2)
wait_for(lambda: jobs, 3.0)
run_jobs()
w._hs_served = real_served
r["d6_other"] = dict(state(), had=had, direct=w._hsw_direct is not None)


class Proc:
    def __init__(self):
        self.rc = None

    def poll(self):
        return self.rc


clean()
d = hw._Direct("s_" + "7" * 20, "p1", time.monotonic(), until=time.monotonic() + 3600)
w._hsw_ext = w._hsw_ext_wait = d
proc = Proc()
w._external_launched(proc)
answers["counts"] = counts(1, 2)
tick()
kept = w._hsw_ext is d
proc.rc = 0
tick()
run_jobs()
r["d6_proc"] = dict(state(), kept=kept, direct=w._hsw_ext is not None)

clean()
d = hw._Direct("s_" + "8" * 20, "p1", time.monotonic(), until=time.monotonic() + 3600)
w._hsw_ext = w._hsw_ext_wait = d
w._external_launched(None)
run_jobs()
r["d6_none"] = dict(state(), direct=w._hsw_ext is not None)

# D7: the tick while a play is being asked for: the channel it replaces is
# that ask's - neither renewed nor asked for again beside it.
clean()
answers["open"] = [opened(1)]
start(1)
run_jobs()
reset()
answers["open"] = [opened(2)]
answers["counts"] = counts(1, 2)
answers["renew"] = {S1: False}
start(2)
asking = w._hsw_asking
tick()
r["d7"] = dict(state(), asking=asking)
run_jobs()

# D8: Play here kept while the server does not answer, a Stop between; room
# from counts older than a minute said in the status line.
clean()
w._hsw_reach_now().note(False)
answer[0] = 1
start(2)
run_jobs()
d8_first = state()
reset()
player.stop_btn.click()
run_jobs()
reset()
start(3)
run_jobs()
r["d8_kept"] = dict(state(), first=d8_first)
clean()
w._hsw_reach_now().note(False)
w._hsw_counts = counts(0, 4, ago=150)
start(4)
run_jobs()
r["d8_old"] = state()

# D9: a kids profile hears only that a device at home holds it - no Stop.
clean()
answers["open"] = [opened(1)]
start(1)
run_jobs()
reset()
answers["open"] = [full(3)]
real_kids = (w._profile_kids, w._kids_ok, w._kids_may_play)
w._profile_kids = lambda *a, **k: True
w._kids_ok = lambda *a, **k: True
w._kids_may_play = lambda *a, **k: True
start(2)
run_jobs()
wait_for(lambda: said["choice"], 3.0)
w._profile_kids, w._kids_ok, w._kids_may_play = real_kids
r["d9"] = state()

# D10: the auto-preview asks nothing over a full account; a next film in
# place of this computer's own told one is no connection more - not asked.
clean()
w.list_model.item_at = lambda row: ROW[6]
w._content_kind = lambda: "live"
w._stream_for = lambda it: (URL[it["stream_id"]], it["name"])
w.series_ctx = None
w.playback_mode = lambda: "embedded"
answers["open"] = [full(3)]
w._play_preview()
run_jobs()
wait_for(lambda: said["choice"], 2.0)
r["d10_preview"] = state()
clean()
w._hsw_counts = counts(0, 2)
w._start_playback(FILM_URL, "Film", None, 9001, "movie", item=FILM)
run_jobs()
reset()
w._hsw_counts = counts(2, None)
w._start_playback(FILM2_URL, "Film 2", None, 9002, "movie", item=FILM2)
run_jobs()
r["d10_next"] = state()

# D11: a held reconnect tried again once the server answers with room; one
# that stays held said on the video in the end.
clean()
answers["open"] = [opened(2)]
start(2)
run_jobs()
reset()
hw.HELD_EVERY_MS = 50
w._hsw_reach_now().note(False)
w._reconnect_key = 2
start(2)
d11_held = w._hsw_held is not None
answers["counts"] = counts(1, 4)
answers["open"] = [opened(3)]
wait_for(lambda: jobs, 3.0)
run_jobs()
run_jobs()
run_jobs()
r["d11_retry"] = dict(state(), held=d11_held)
reset()
hw.HELD_MAX_S = 0.0
w._hsw_retried = None
w._hsw_counts = None
w._hsw_reach_now().note(False)
answers["counts"] = None
w._reconnect_key = 2
start(2)
wait_for(lambda: jobs, 3.0)
run_jobs()
wait_for(lambda: said["error"], 3.0)
r["d11_given_up"] = state()
hw.HELD_EVERY_MS, hw.HELD_MAX_S = 15_000, 120.0

# D12: a core that cannot start the server's channel: its session ended
# there, and nothing else opened in its place.
clean()
w._hsw_counts = counts(0, 4)
answers["open"] = [opened(4)]
core_fails[0] = True
start(4)
run_jobs()
run_jobs()
core_fails[0] = False
r["d12"] = state()

# D13: before a cast's question, counts over a minute old asked again -
# the question asked with what they say now (a slow machine waits longer).
clean()
asked = []
real_conn = (w._conn_ask, w._conn_cap)
real_wait = hw.COUNTS_NOW_S
hw.COUNTS_NOW_S = 20.0
w._conn_ask = lambda v, what, *a, **k: (asked.append(
    [what, w._hsw_counts.of("p1").in_use, v.after if v else None]), False)[1]
w._conn_cap = lambda account: 2
w._hsw_counts = counts(0, 2, ago=120)
answers["counts"] = counts(2, 2)
ok = w._conn_ok_cast(URL[1], "p1")
w._conn_ask, w._conn_cap = real_conn
hw.COUNTS_NOW_S = real_wait
r["d13"] = dict(state(), asked=asked, ok=ok)

# D14.
clean()
now = time.monotonic()
w._hsw_counts = sw.Counts(now, (sw.SourceCount("p1", 1, 4, 0),))
w._hsw_direct = hw._Direct("s_" + "b" * 20, "p1", now - 5)
r["d14_uses"] = {"kept": [u.source for u in w._hsw_home_uses()],
                 "free": [u.source for u in w._hsw_home_uses(True)],
                 "conn_free": [u.kind for u in w._conn_uses(free_player=True)
                               if u.kind == "home"]}
w._hsw_direct = None

clean()
r["d14_unknown"] = w._hsw_external(FILM_URL, "Film", "movie", 9001, FILM)
r["d14_unknown_said"] = state()

clean()
w._hsw_counts = counts(0, 2)
w._start_playback(FILM_URL, "Film", None, 9001, "movie", item=FILM)
run_jobs()
reset()
w._hsw_counts = counts(1, 1)
r["d14_beside"] = w._hsw_external(FILM2_URL, "Film 2", "movie", 9002, FILM2)
r["d14_beside_said"] = state()

clean()
w._hsw_counts = counts(0, 2)
real_extras = w._extras_gate
n_extras = [0]


def extras_after_first(*a, **k):
    n_extras[0] += 1
    return n_extras[0] > 1


w._extras_gate = extras_after_first
w._start_playback(FILM_URL, "Film", None, 9001, "movie", item=FILM)
run_jobs()
wait_for(lambda: jobs, 2.0)
run_jobs()
r["d14_bypass"] = dict(state(), bypass=w._hsw_bypass is not None,
                       direct=w._hsw_direct is not None)
clean()
n_extras[0] = 0
answers["open"] = [opened(5)]
start(5)
run_jobs()
run_jobs()
w._extras_gate = real_extras
r["d14_ready"] = dict(state(), ready=w._hsw_ready is not None)

clean()
answers["open"] = [opened(6)]
start(6)
d14_waiting = bool(getattr(player, "_ld_waiting", False))
run_jobs()
r["d14_loading"] = {"waiting": d14_waiting, "after": bool(getattr(player, "_ld_waiting", False))}

clean()
d = hw._Direct("s_" + "c" * 20, "p1", time.monotonic(), "9001", private=True)
player.current_url, w._playing_key = FILM_URL, 9001     # the film it is for plays
w._hsw_direct = d
answers["counts"] = counts(1, 2)
answers["renew"] = {"s_" + "c" * 20: False}
tick()
r["d14_rehold"] = dict(state(), sid=d.sid)
w._hsw_direct = None
player.current_url = w._playing_key = None
print("RESULT" + json.dumps(r), flush=True)
os._exit(0)
"""


@pytest.fixture(scope="module")
def seen_d(tmp_path_factory):
    return _child(_WINDOW_D, tmp_path_factory)


RELAY = "http://127.0.0.1:9/w_"


def test_d1_the_channel_already_playing_asked_for_again_keeps_its_session(seen_d):
    got = seen_d["d1"]
    assert got["calls"] == [["open", "p1", "1", False, S[1]]], "nothing ended"
    assert got["alias"] == got["first"] and got["first"] not in got["forgot"]
    assert got["cur"] == S[1] and got["plays"][0]["source"].startswith(RELAY)


def test_d2_a_change_whose_old_session_is_gone_is_asked_again_without_it(seen_d):
    got = seen_d["d2_retry"]
    assert got["calls"][:2] == [["open", "p1", "2", False, S[1]], ["open", "p1", "2", False, ""]]
    assert got["cur"] == S[2] and got["plays"][0]["source"].startswith(RELAY)
    direct = seen_d["d2_direct"]
    assert direct["calls"] == [["open", "p1", "3", False, S[2]], ["open", "p1", "3", False, ""],
                               ["end", S[2]], ["counts"], ["hold", "p1", False, "C3"]], \
        "the channel through the server ends there before the play here is told (N3)"
    assert direct["choice"] == [], "no question for what takes the place of its own channel"
    assert [p["url"] for p in direct["plays"]] == ["http://192.0.2.1/live/u/p/3.ts"]
    assert direct["cur"] is None


def test_d3_a_film_in_place_of_a_shared_channel_asks_again_and_takes_it_back(seen_d):
    got = seen_d["d3"]
    assert got["calls"] == [["end", "s_" + "f" * 20], ["counts"], ["open", "p1", "1", False, ""]]
    assert len(got["choice"]) == 1 and got["plays"] == [] and got["stopped"] == 0
    assert got["cur"] == "s_" + "g" * 20, "taken back: it plays on, Cancel the answer"
    assert [p[1] for p in got["pointed"]] == ["s_" + "g" * 20], "the same address reads it"


def test_d4_the_player_s_own_replay_and_a_failing_take_never_reach_the_provider(seen_d):
    again = seen_d["d4_again"]
    assert again["ok"] and again["plays"][0]["source"].startswith(RELAY)
    assert again["calls"] == [] and again["cur"] == S[1]
    raised = seen_d["d4_raise"]
    assert raised["plays"][0].get("refused") and ["end", S[2]] in raised["calls"]
    assert raised["error"] == [_tr("hsw_not_played")] and raised["launched"] == []


def test_d5_the_guards_are_asked_before_the_server(seen_d):
    got = seen_d["d5"]
    assert got["calls"] == [] and got["plays"] == []


def test_d6_a_direct_hold_ends_with_what_it_was_for(seen_d):
    tick = seen_d["d6_tick"]
    assert not tick["direct"] and ["end", "s_" + "e" * 20] in tick["calls"]
    other = seen_d["d6_other"]
    assert other["had"] == "s_" + "d" * 20 and not other["direct"]
    assert ["end", "s_" + "d" * 20] in other["calls"]
    assert [p["url"] for p in other["plays"]] == ["http://192.0.2.1/live/u/p/2.ts"]
    proc = seen_d["d6_proc"]
    assert proc["kept"], "kept while its process runs"
    assert not proc["direct"] and ["end", "s_" + "7" * 20] in proc["calls"]
    none = seen_d["d6_none"]
    assert not none["direct"] and ["end", "s_" + "8" * 20] in none["calls"]


def test_d6_the_window_s_process_is_told_to_the_window(monkeypatch):
    import io
    pytest.importorskip("PyQt6.QtCore")
    from types import SimpleNamespace
    from dopeiptv.media import players
    told: list = []
    shown: list = []
    parent = SimpleNamespace(_external_launched=told.append)
    proc = SimpleNamespace(stdin=io.BytesIO(), poll=lambda: 0)
    monkeypatch.setattr(players.subprocess, "Popen", lambda cmd, **k: proc)
    monkeypatch.setattr(players.message_box, "warning", lambda *a, **k: shown.append(a[2]))
    assert players.launch_window("http://192.0.2.1/1.ts", "T", parent) is proc
    # Refused before anything starts: no stream's address.
    assert players.launch_window("--log-file=/tmp/x", "T", parent) is None

    def boom(cmd, **k):
        raise OSError("no exec")
    monkeypatch.setattr(players.subprocess, "Popen", boom)
    assert players.launch_window("http://192.0.2.1/1.ts", "T", parent) is None
    assert shown == [players.tr("open_address_bad"), players.tr("own_window_failed")]
    # A guard that fails tells it as well.
    parent._vpn_guard_blocks = lambda url: 1 / 0
    with pytest.raises(ZeroDivisionError):
        players.launch_window("http://192.0.2.1/1.ts", "T", parent)
    assert told == [proc, None, None, None], "none started is told too: the hold ends at once"


def test_d7_the_tick_leaves_the_channel_an_ask_replaces_to_it(seen_d):
    got = seen_d["d7"]
    assert got["asking"] == 1
    assert got["calls"] == [["counts"]], "neither renewed nor asked for again beside the ask"


def test_d8_play_here_is_kept_while_the_server_does_not_answer(seen_d):
    got = seen_d["d8_kept"]
    assert len(got["first"]["choice"]) == 1
    assert got["choice"] == [] and [p["url"] for p in got["plays"]] == [URL3]
    old = seen_d["d8_old"]
    assert old["choice"] == [] and _tr("hsw_counts_old", n=2) in old["status"]


def test_d9_a_kids_profile_hears_only_that_a_device_holds_it(seen_d):
    [q] = seen_d["d9"]["choice"]
    assert q["body"] == _tr("hsw_full_body", who=_tr("hsw_h_taken"))
    assert q["options"] == [_tr("common_cancel")], "no Stop, nothing named"


def test_d10_the_preview_and_a_next_film_ask_nothing(seen_d):
    pv = seen_d["d10_preview"]
    assert pv["choice"] == [] and pv["calls"] == [["open", "p1", "6", False, ""]]
    assert _tr("hsw_full_status") in pv["error"] + pv["status"]
    nxt = seen_d["d10_next"]
    assert nxt["choice"] == [] and nxt["calls"] == [["hold", "p1", False, "Film 2"]]
    assert [p["url"] for p in nxt["plays"]] == ["http://192.0.2.1/movie/u/p/9002.mp4"]


def test_d11_a_held_reconnect_is_tried_again_or_said_in_the_end(seen_d):
    got = seen_d["d11_retry"]
    assert got["held"] and ["counts"] in got["calls"]
    assert ["open", "p1", "2", False, S[2]] in got["calls"]
    assert [p["source"][:len(RELAY)] for p in got["plays"]] == [RELAY]
    gone = seen_d["d11_given_up"]
    assert gone["plays"] == [] and gone["error"] == [_tr("hsw_unanswered_status")]


def test_d12_a_core_that_cannot_start_lets_the_session_go(seen_d):
    got = seen_d["d12"]
    assert got["launched"] == [], "no other player instead"
    assert ["end", S[4]] in got["calls"]
    assert not [c for c in got["calls"] if c[0] == "hold"]
    assert got["cur"] is None


def test_d13_counts_asked_fresh_before_a_cast_s_question(seen_d):
    got = seen_d["d13"]
    # Asked (once or more - never anything else), and the question asked
    # with the counts the server gave now: 2 in use of 2, the cast a third.
    assert got["calls"] and all(c == ["counts"] for c in got["calls"])
    assert got["asked"] == [["conn_what_cast", 2, 3]]
    assert got["ok"] is False


def test_d14_the_smaller_fixes(seen_d):
    uses = seen_d["d14_uses"]
    # The player's own direct hold is the player's connection: counted as
    # the player - and with the player counted as gone, gone with it.
    assert uses["kept"] == [] and uses["free"] == [] and uses["conn_free"] == []
    assert seen_d["d14_unknown"] is False
    [q] = seen_d["d14_unknown_said"]["choice"]
    assert q["body"] == _tr("hsw_direct_body", count=_tr("hsw_direct_not_known"))
    assert seen_d["d14_beside"] is False and len(seen_d["d14_beside_said"]["choice"]) == 1, \
        "an external player beside a direct film is one more: asked"
    bp = seen_d["d14_bypass"]
    assert not bp["bypass"] and not bp["direct"] and bp["plays"] == []
    assert ["end", "s_" + "d" * 20] in bp["calls"], "the hold for what never opened ended"
    rd = seen_d["d14_ready"]
    assert not rd["ready"] and ["end", S[5]] in rd["calls"] and rd["plays"] == []
    assert seen_d["d14_loading"]["waiting"] and not seen_d["d14_loading"]["after"]
    rh = seen_d["d14_rehold"]
    assert ["hold", "p1", True, ""] in rh["calls"] and rh["sid"] == "s_" + "d" * 20


URL3 = "http://192.0.2.1/live/u/p/3.ts"
URL4 = "http://192.0.2.1/live/u/p/4.ts"


# -- the second review's round (N1-N10) ----------------------------------------------------------

_WINDOW_N = _PRE + r"""
import threading
S1 = "s_" + "1" * 20
w._conn_player_source = lambda: "p1"


def clean():
    reset()
    player.stop_btn.click()
    run_jobs()
    reset()
    player._eof_seen = False
    w._hsw_cur = w._hsw_direct = w._hsw_ext_wait = w._hsw_ext = None
    w._hsw_sweep = False
    w._hsw_bypass = w._hsw_ready = w._hsw_pending = w._hsw_retried = None
    w._hsw_reach = None
    w._hsw_counts = None
    w._hsw_said_here = False
    w._hsw_counts_tried = -1e9
    w._hsw_counts_asked = w._hsw_stale = w._hsw_ending = None
    answers["open"] = []
    answers["counts"] = None
    answers["renew"] = {}
    relay.pointed.clear()
    relay.forgot.clear()


def counts(in_use, limit, idle=0, ago=0.0):
    return sw.Counts(time.monotonic() - ago, (sw.SourceCount("p1", in_use, limit, idle),))


HOLD = "s_" + "d" * 20

# N1: a channel the server answers 404 for plays here with a hold; its
# reconnect plays here again at once - the hold kept, nothing asked.
clean()
w._hsw_counts = counts(0, 2)
answers["open"] = [sl.LinkError(sl.NOT_FOUND, 404)]
start(3)
run_jobs(); run_jobs(); run_jobs()
had = w._hsw_direct.sid if w._hsw_direct else None
reset()
answers["open"] = [sl.LinkError(sl.NOT_FOUND, 404)]
w._reconnect_key = 3
player.current_url = None
start(3)
run_jobs(); run_jobs(); run_jobs()
r["n1"] = dict(state(), had=had, direct=w._hsw_direct.sid if w._hsw_direct else None)
# A live direct hold is never ended by the end of a stream (that is the
# reconnect's).
player._eof_seen = True
w._hsw_direct_check()
r["n1_eof_live"] = bool(w._hsw_direct)
player._eof_seen = False
# The same reconnect once the server serves the channel but its own hold
# takes the room: the hold ended there, asked once more - through the server.
reset()
answers["open"] = [full(3), opened(3)]
w._reconnect_key = 3
player.current_url = None
start(3)
run_jobs(); run_jobs(); run_jobs()
r["n1_full"] = dict(state(), direct=bool(w._hsw_direct))

# N2: a held reconnect whose counts were on their way when another channel
# was picked: that answer replaces nothing.
clean()
answers["open"] = [opened(2)]
start(2); run_jobs(); reset()
hw.HELD_EVERY_MS = 50
w._hsw_reach_now().note(False)
w._reconnect_key = 2
start(2)
held = w._hsw_held is not None
answers["counts"] = counts(0, 4)
wait_for(lambda: jobs, 3.0)
held_job = jobs.pop(0)
w._hsw_reach = None
answers["open"] = [opened(4)]
start(4)
cleared = w._hsw_held is None
run_jobs()
answers["open"] = [opened(5)]
work, done, failed = held_job
done(work())
run_jobs(); run_jobs()
r["n2"] = dict(state(), held=held, cleared=cleared)
# The same once another profile came while its counts were on their way.
clean()
answers["open"] = [opened(2)]
start(2); run_jobs(); reset()
w._hsw_reach_now().note(False)
w._reconnect_key = 2
start(2)
answers["counts"] = counts(0, 4)
wait_for(lambda: jobs, 3.0)
held_job = jobs.pop(0)
w._hsw_reach = None
w._profile_gen = getattr(w, "_profile_gen", 0) + 1
answers["open"] = [opened(5)]
work, done, failed = held_job
done(work())
run_jobs(); run_jobs()
r["n2_profile"] = dict(state(), held=w._hsw_held is not None)
hw.HELD_EVERY_MS = 15_000

# N3: the server has no memory for a private channel, Play here: the channel
# read through it ends there before the play here is told.
clean()
answers["open"] = [opened(1)]
start(1); run_jobs(); reset()
answers["open"] = [sl.LinkError(sl.PRIVATE, 409)]
answer[0] = 1
start(2)
run_jobs(); run_jobs(); run_jobs()
r["n3_private"] = state()

# N4: a recorder's tick never waits for the server's counts; a question waits
# COUNTS_NOW_S at most - and an answer that comes later is kept.
clean()
slow = threading.Event()


def slow_counts(p):
    calls.append(["counts"])
    slow.wait(5)
    r = answers["counts"]
    if r is None:
        raise sl.LinkError(sl.UNREACHABLE)
    return r


sw.counts = slow_counts
answers["counts"] = counts(1, 2)
t0 = time.monotonic()
w._rec_held_why({"id": "n4", "url": URL[1], "source": "p1", "status": "scheduled"})
tick_s = time.monotonic() - t0
late_before = w._hsw_counts is not None
slow.set()
wait_for(lambda: w._hsw_counts is not None, 3.0)
tick_kept = w._hsw_counts is not None and w._hsw_counts.of("p1").in_use == 1
slow.clear()
w._hsw_counts = None
w._hsw_counts_tried = -1e9
answers["counts"] = None
t0 = time.monotonic()
w._hsw_counts_now("p1")
asked_s = time.monotonic() - t0
slow.set()
wait_for(lambda: w._hsw_reach_now().down(), 3.0)
r["n4"] = {"tick_s": tick_s, "late_before": late_before, "tick_kept": tick_kept,
           "asked_s": asked_s, "down": w._hsw_reach_now().down(),
           "most": hw.COUNTS_NOW_S}
sw.counts = _counts
slow.set()

# N6: an ask gone stale takes its loading indicator with it - never one a
# newer ask put up.
clean()
answers["open"] = [opened(1)]
start(1)
w._hsw_counts = None
answers["counts"] = counts(1, 1)
answer[0] = 0
w._start_playback(FILM_URL, "Film", None, 9001, "movie", item=FILM)
run_jobs(); run_jobs(); run_jobs()
r["n6_stale"] = bool(player._ld_waiting)
# Another profile while the server opens it: its answer, or its refusal,
# takes the indicator with it.
stale = []
for answer_is in (opened(1), full(1)):
    clean()
    answers["open"] = [answer_is]
    start(1)
    shown = bool(player._ld_waiting)
    w._profile_gen = getattr(w, "_profile_gen", 0) + 1
    run_jobs()
    stale.append([shown, bool(player._ld_waiting)])
r["n6_profile"] = stale
# A film's question over a channel's ask still on its way: never asked under
# that channel's loading indicator.
clean()
answers["open"] = [opened(1)]
start(1)
w._hsw_counts = None
answers["counts"] = counts(1, 1)
answer[0] = 0
under = []
w._choice_dialog = lambda *a, **k: (under.append(bool(player._ld_waiting)), choice(*a, **k))[1]
w._start_playback(FILM_URL, "Film", None, 9001, "movie", item=FILM)
jobs.reverse()
run_jobs(); run_jobs()
w._choice_dialog = choice
r["n6_under"] = under
clean()
answers["open"] = [opened(1), opened(2)]
start(1)
start(2)
first = jobs.pop(0)
work, done, failed = first
done(work())
r["n6_newer"] = bool(player._ld_waiting)
run_jobs()
r["n6_played"] = [p["url"] for p in plays]

# N7: what the guards' answers ask is done once the play goes ahead - never
# for a play the server refuses; a recording begun meanwhile asked about.
clean()
applied, asks = [], []
real_ask = w._guard_stream_ask


def ask_once(url, title):
    asks.append(url)
    return (lambda: applied.append(url)) if len(asks) == 1 else None


w._guard_stream_ask = ask_once
real_switch = w._guard_stream_switch


def switch_asked(url, title):        # the path's own guards, asked again: no
    asks.append(url)
    return False


w._guard_stream_switch = switch_asked
answers["open"] = [full(5)]
answer[0] = None
start(1)
run_jobs()
r["n7_refused"] = dict(state(), applied=list(applied), asks=list(asks))
reset()
applied.clear(); asks.clear()
answers["open"] = [opened(1)]
start(1)
w.rec.jobs.append({"id": "n7", "status": "recording", "title": "News", "inplayer": True})
run_jobs()
w.rec.jobs.remove(w.rec.jobs[-1])
r["n7_meanwhile"] = dict(state(), applied=list(applied), asks=list(asks),
                         pending=w._hsw_pending is not None)
reset()
applied.clear(); asks.clear()
answers["open"] = [opened(1)]
start(1)
r["n7_before"] = list(applied)
run_jobs()
r["n7_played"] = dict(state(), applied=list(applied))
w._guard_stream_ask, w._guard_stream_switch = real_ask, real_switch

# N8: a play here told while the server did not answer: told by the tick
# once it answers again.
clean()
w._hsw_counts = counts(0, 2)
real_hold = sw.hold_direct


def no_hold(p, source, private=False, title=""):
    calls.append(["hold", source, bool(private), title])
    raise sl.LinkError(sl.UNREACHABLE)


sw.hold_direct = no_hold
w._start_playback(FILM_URL, "Film", None, 9001, "movie", item=FILM)
run_jobs(); run_jobs()
d = w._hsw_direct
untold = dict(state(), sid=d.sid if d else None,
              timer=bool(w._hsw_timer is not None and w._hsw_timer.isActive()))
sw.hold_direct = real_hold
answers["counts"] = counts(1, 2)
reset()
tick()
r["n8"] = dict(state(), untold=untold, sid=w._hsw_direct.sid if w._hsw_direct else None)

# N9: a tick on its way that finds the channel gone there: the zap's ask
# waits for it, and the tick asks for the old channel again only while no
# play is asked for.
clean()
answers["open"] = [opened(1)]
start(1); run_jobs(); reset()
gate = threading.Event()
real_renew = sw.renew


def blocked_renew(p, sid):
    calls.append(["renew", sid])
    gate.wait(5)
    return False


sw.renew = blocked_renew
answers["counts"] = counts(1, 2)
w._hsw_tick()
wait_for(lambda: ["renew", S1] in calls, 3.0)
answers["open"] = [opened(2)]
start(2)
queued = len(jobs)
gate.set()
wait_for(lambda: not w._hsw_ticking, 3.0)
after_tick = len(jobs)
run_jobs(); run_jobs()
sw.renew = real_renew
r["n9"] = dict(state(), queued=queued, after_tick=after_tick)

# N9: one that asked for it again just before the zap: that session ended
# there before the zap's ask.
clean()
answers["open"] = [opened(1)]
start(1); run_jobs(); reset()
gate.clear()
reopen = threading.Event()


def lost_renew(p, sid):
    calls.append(["renew", sid])
    return False


def slow_open(p, source, stream, private=False, replaces=""):
    if stream == "1":
        calls.append(["open", source, str(stream), bool(private), replaces])
        reopen.set()
        gate.wait(5)
        return sw.Opened("s_" + "7" * 20)
    return _open(p, source, stream, private, replaces)


sw.renew = lost_renew
sw.open_session = slow_open
answers["counts"] = counts(1, 2)
w._hsw_tick()
wait_for(reopen.is_set, 3.0)
answers["open"] = [opened(2)]
start(2)
gate.set()
wait_for(lambda: not w._hsw_ticking, 3.0)
run_jobs(); run_jobs()
sw.renew = real_renew
sw.open_session = _open
r["n9_reopened"] = state()

# N10: the relay let go of the alias of the session asked for again: a fresh
# one for it, nothing ended there.
clean()
answers["open"] = [opened(1)]
start(1); run_jobs()
first = w._hsw_cur.alias
reset()
relay.point = lambda a, sid: False
answers["open"] = [sw.Opened(S1)]
start(1)
run_jobs(); run_jobs()
del relay.point
r["n10_alias"] = dict(state(), alias=w._hsw_cur.alias if w._hsw_cur else None, first=first)

# N10: a core that cannot start in TV mode lets the server's session go too.
clean()
answers["open"] = [opened(2)]
w._tv_on = True
real_tv_refused = w._tv_refused
w._tv_refused = lambda: None
core_fails[0] = True
start(2)
run_jobs(); run_jobs()
core_fails[0] = False
w._tv_on = False
w._tv_refused = real_tv_refused
r["n10_tv"] = state()

# N10: a film played to its end: its direct hold ended (mpv's end-file).
clean()
w._hsw_counts = counts(0, 2)
w._start_playback(FILM_URL, "Film", None, 9001, "movie", item=FILM)
run_jobs(); run_jobs()
wait_for(lambda: False, 0.2)            # what the play left for the event loop
had = bool(w._hsw_direct)
reset()
player._eof_seen = True
player.finished.emit()
wait_for(lambda: w._hsw_direct is None, 3.0)
run_jobs()
r["n10_eof"] = dict(state(), had=had, direct=bool(w._hsw_direct))
player._eof_seen = False

print("RESULT" + json.dumps(r), flush=True)
os._exit(0)
"""


@pytest.fixture(scope="module")
def seen_n(tmp_path_factory):
    return _child(_WINDOW_N, tmp_path_factory)


def test_n1_the_reconnect_of_a_channel_played_here_after_a_404_plays_again(seen_n):
    got = seen_n["n1"]
    assert got["had"] == "s_" + "d" * 20
    assert got["calls"] == [["open", "p1", "3", False, ""]], "its hold neither ended nor told again"
    assert [p["url"] for p in got["plays"]] == [URL3], "played here again at once"
    assert got["direct"] == got["had"] and got["choice"] == [] and got["error"] == []
    assert seen_n["n1_eof_live"], "a live channel's end is its reconnect's: the hold stays"
    full = seen_n["n1_full"]
    assert full["calls"] == [["open", "p1", "3", False, ""], ["end", "s_" + "d" * 20],
                             ["open", "p1", "3", False, ""]], \
        "its own hold gave its room to the channel, asked once more"
    assert full["cur"] == S[3] and not full["direct"]
    assert full["plays"][0]["source"].startswith(RELAY)


def test_n2_a_held_reconnect_never_replaces_a_channel_picked_meanwhile(seen_n):
    got = seen_n["n2"]
    assert got["held"] and got["cleared"], "a play that is no reconnect lets the held one go"
    assert [p["url"] for p in got["plays"]] == [URL4] and got["playing"] == "4"
    assert not any(c[0] == "open" and c[2] in ("2", "5") for c in got["calls"])
    other = seen_n["n2_profile"]
    assert not any(c[0] == "open" for c in other["calls"]) and other["plays"] == []
    assert not other["held"]


def test_n3_play_here_after_a_private_refusal_ends_the_channel_first(seen_n):
    got = seen_n["n3_private"]
    assert got["calls"][0] == ["open", "p1", "2", False, S[1]]
    assert got["calls"][1:] == [["end", S[1]], ["hold", "p1", False, "C2"]], \
        "the channel read through the server ends before the hold: one connection"
    assert [p["url"] for p in got["plays"]] == ["http://192.0.2.1/live/u/p/2.ts"]
    assert got["cur"] is None


def test_n4_the_recorder_never_waits_and_a_late_answer_is_kept(seen_n):
    got = seen_n["n4"]
    assert got["most"] <= 0.5
    assert got["tick_s"] < 0.25 and not got["late_before"], "the recorder's tick waits for nothing"
    assert got["tick_kept"], "its answer kept once it came"
    assert got["asked_s"] < got["most"] + 0.4, "a question waits a moment at most"
    assert got["down"], "a late 'not answering' remembered too"


def test_n6_a_stale_ask_takes_its_loading_indicator_with_it(seen_n):
    assert seen_n["n6_stale"] is False
    assert seen_n["n6_profile"] == [[True, False], [True, False]]
    assert seen_n["n6_under"] == [False], "the film's question is not asked under it"
    assert seen_n["n6_newer"] is True, "a newer ask's indicator stays"
    assert seen_n["n6_played"] == ["http://192.0.2.1/live/u/p/2.ts"]


def test_n7_the_guards_answers_are_done_only_once_the_play_goes_ahead(seen_n):
    refused = seen_n["n7_refused"]
    assert refused["asks"] == [URL1] and refused["applied"] == [], \
        "a play the server refuses leaves the recording as it was"
    assert refused["plays"] == []
    meanwhile = seen_n["n7_meanwhile"]
    assert meanwhile["asks"] == [URL1, URL1], "a recording begun meanwhile is asked about"
    assert meanwhile["applied"] == [] and meanwhile["plays"] == []
    assert ["end", S[1]] in meanwhile["calls"] and not meanwhile["pending"]
    assert seen_n["n7_before"] == [], "nothing done before the server answered"
    played = seen_n["n7_played"]
    assert played["applied"] == [URL1] and played["plays"][0]["source"].startswith(RELAY)


def test_n8_a_play_told_while_the_server_did_not_answer_is_told_later(seen_n):
    got = seen_n["n8"]
    untold = got["untold"]
    assert untold["sid"] == "" and untold["timer"], "kept untold, the tick started"
    assert [p["url"] for p in untold["plays"]] == ["http://192.0.2.1/movie/u/p/9001.mp4"]
    assert ["counts"] in got["calls"] and ["hold", "p1", False, ""] in got["calls"]
    assert got["sid"] == "s_" + "d" * 20


def test_n9_a_tick_in_flight_never_asks_for_the_old_channel_beside_a_zap(seen_n):
    got = seen_n["n9"]
    assert got["queued"] == 0 and got["after_tick"] == 1, "the zap's ask waited for the tick"
    assert ["open", "p1", "1", False, ""] not in got["calls"], "the old channel not asked again"
    assert ["open", "p1", "2", False, S[1]] in got["calls"]
    reopened = seen_n["n9_reopened"]
    ends = [i for i, c in enumerate(reopened["calls"]) if c == ["end", "s_" + "7" * 20]]
    opens = [i for i, c in enumerate(reopened["calls"]) if c[:3] == ["open", "p1", "2"]]
    assert ends and opens and ends[0] < opens[0], \
        "what the tick asked for again ended there before the zap's ask"


def test_n10_the_smaller_ones(seen_n):
    alias = seen_n["n10_alias"]
    assert alias["alias"] and alias["alias"] != alias["first"], "a fresh alias for its session"
    assert not any(c[0] == "end" for c in alias["calls"]), "the session itself kept"
    tv = seen_n["n10_tv"]
    assert ["end", S[2]] in tv["calls"] and tv["launched"] == []
    assert tv["error"] == [_tr("tv_play_refused")]
    eof = seen_n["n10_eof"]
    assert eof["had"] and not eof["direct"] and ["end", "s_" + "d" * 20] in eof["calls"]


URL1 = "http://192.0.2.1/live/u/p/1.ts"


# -- the third review's round, against a small model of the server -----------------------

_WINDOW_R = _PRE + r"""
import threading
from dopeiptv.core.recording import RecordingManager
w._conn_player_source = lambda: "p1"
LIMIT = [1]
NOT_FOUND = {3}
live = {}
seq = [0]


def nid():
    seq[0] += 1
    return "s_" + format(seq[0], "020x")


def m_open(p, source, stream, private=False, replaces=""):
    calls.append(["open", str(stream), replaces])
    if answers["open"]:
        got = answers["open"].pop(0)
        if isinstance(got, BaseException):
            raise got
    if int(stream) in NOT_FOUND:
        raise sl.LinkError(sl.NOT_FOUND, 404)
    if len([k for k in live if k != replaces]) >= LIMIT[0]:
        raise full(stream)
    live.pop(replaces, None)
    sid = nid()
    live[sid] = "ch" + str(stream)
    return sw.Opened(sid, replaced=replaces)


def m_end(p, sid, at_once=False):
    calls.append(["end", sid])
    return live.pop(sid, None) is not None


def m_hold(p, source, private=False, title="", external=False):
    calls.append(["hold", title] + (["external"] if external else []))
    kind = "hold:ext" if external else "hold"
    for k in [k for k, v in live.items() if v == kind]:
        del live[k]                     # one per device and kind: the older replaced
    sid = nid()
    live[sid] = kind
    return sid


def m_counts(p):
    calls.append(["counts", len(live)])
    return sw.Counts(time.monotonic(), (sw.SourceCount("p1", len(live), LIMIT[0], 0),))


def m_renew(p, sid):
    calls.append(["renew", sid])
    return sid in live


sw.open_session, sw.end, sw.hold_direct, sw.counts, sw.renew = (
    m_open, m_end, m_hold, m_counts, m_renew)


def rj():
    for _ in range(8):
        run_jobs()


def clean():
    reset()
    player.stop_btn.click()
    rj()
    wait_for(lambda: not w._hsw_ticking, 3.0)
    rj()
    reset()
    player._eof_seen = False
    w._hsw_cur = w._hsw_direct = w._hsw_ext_wait = w._hsw_ext = None
    w._hsw_sweep = False
    w._hsw_bypass = w._hsw_ready = w._hsw_pending = w._hsw_retried = None
    w._hsw_reach = None
    w._hsw_counts = None
    w._hsw_said_here = False
    w._hsw_counts_tried = -1e9
    w._hsw_counts_asked = None
    w._hsw_ending = None
    w._hsw_stale = None
    answers["open"] = []
    live.clear()
    LIMIT[0] = 1
    NOT_FOUND.clear()
    NOT_FOUND.add(3)
    relay.pointed.clear()
    relay.forgot.clear()
    w._conn_cap = lambda account: None


def film(n=9001):
    w._start_playback(f"http://192.0.2.1/movie/u/p/{n}.mp4", f"Film {n}", None, n, "movie",
                      item={"name": f"Film {n}", "stream_id": n, "container_extension": "mp4"})


def now():
    return dict(state(), live=sorted(live.values()), choices=len(said["choice"]),
                direct=(w._hsw_direct.sid if w._hsw_direct else None))


# D3: a channel the server answers 404 for plays here, told; its slow
# reconnect - the player's address still set - and the same channel picked
# again by hand while it plays never stop it first.
clean()
start(3)
rj()
first = now()
reset()
w._reconnect_key = 3                    # the player still has its address
start(3)
rj()
r["d3_slow"] = dict(now(), first=first)
reset()
start(3)                                # picked again by hand
rj()
r["d3_again"] = now()
# The server serves it now, but its own hold is the account's one connection:
# played here again as its own, nothing asked.
NOT_FOUND.clear()
reset()
start(3)
rj()
r["d3_full"] = now()

# The 404 half of N3: a channel through the server, a zap to one the server
# answers 404 for - the first ended there before the play here is told.
clean()
start(1)
rj()
reset()
start(3)
rj()
r["n3_404"] = now()

# D2: a film with its hold (room for two), a zap to a channel the server
# cannot open: the film plays on - and is told again.
clean()
LIMIT[0] = 2
film()
rj()
reset()
answers["open"] = [sl.LinkError(sl.NO_DATA, 502)]
start(2)
rj()
wait_for(lambda: not w._hsw_ticking and w._hsw_direct is not None and w._hsw_direct.sid, 5.0)
r["d2"] = now()

# D5: counts that counted this computer's own hold or channel, which it
# then ended: the next film is not asked about it.
clean()
film()
rj()
w._hsw_tick()
wait_for(lambda: not w._hsw_ticking, 3.0)
rj()
counted = w._hsw_counts.of("p1").in_use
reset()
player.stop_btn.click()
rj()
reset()
film(9002)
rj()
r["d5_film"] = dict(now(), counted=counted)
clean()
start(1)
rj()
w._hsw_tick()
wait_for(lambda: not w._hsw_ticking, 3.0)
rj()
reset()
player.stop_btn.click()
rj()
reset()
film()
rj()
r["d5_channel"] = now()

# D4: "Switch, keep recording on a new connection" for a recording that
# ended while the server opened the channel: nothing carried on.
clean()
recs = []
real_rec = (w.rec.finish_all_inplayer, w.rec.add_job, w.rec.buffer_recording)
w.rec.finish_all_inplayer = lambda reason="": recs.append(["finish_all", reason])
w.rec.add_job = lambda url, title, *a, **k: recs.append(["add_job", title])
w.rec.buffer_recording = lambda j: False
start(1)
rj()
reset()
job = {"id": "r4", "status": "recording", "inplayer": True, "url": URL[1], "title": "R",
       "stop": None}
w.rec.jobs.append(job)
answer[0] = 1                           # Switch, keep recording on a new connection
start(2)
job["status"], job["inplayer"] = "done", False      # it ends meanwhile
rj()
w.rec.jobs.remove(job)
r["d4"] = dict(now(), recs=list(recs))
w.rec.finish_all_inplayer, w.rec.add_job, w.rec.buffer_recording = real_rec
answer[0] = None

# D1: a scheduled recording due while nothing of the served source plays
# here and its counts are on their way: it waits for them, quietly; their
# answer ticks the recorder; another device holds the one connection: held.
clean()
w._conn_cap = lambda account: 1
live["s_" + "7" * 20] = "ch7"           # another device at home
gate = threading.Event()
real_counts = sw.counts


def slow_counts(p):
    gate.wait(5.0)
    return real_counts(p)


sw.counts = slow_counts
ticked, noted = [], []
real_tick, real_note = w.rec.tick, w._rec_note_held
w.rec.tick = lambda: ticked.append(1)
w._rec_note_held = lambda j: noted.append(j.get("id"))
rjob = {"id": "d1", "status": "scheduled", "url": URL[5], "title": "News", "source": "p1",
        "start": time.time() - 1, "stop": time.time() + 600}
first_answer = w._rec_may_open(rjob)
first_noted = list(noted)
gate.set()
wait_for(lambda: ticked, 5.0)
second_answer = w._rec_may_open(rjob)
r["d1"] = {"first": first_answer, "first_noted": first_noted, "ticked": len(ticked),
           "second": second_answer, "noted": list(noted), "HOLD": RecordingManager.HOLD,
           "OPEN": RecordingManager.OPEN}
# ... and counts that came back before the recorder looked at them: judged
# by them, never by what was at hand when it asked.
clean()
live["s_" + "7" * 20] = "ch7"
sw.counts = real_counts
noted.clear()
real_why = w._rec_held_why


def why_then_back(j, *a, **k):
    out = real_why(j, *a, **k)
    asked = w._hsw_counts_asked
    if asked is not None:
        asked.wait(5.0)                 # the ask's thread done before the look
    return out


w._rec_held_why = why_then_back
r["d1_fast"] = {"answer": w._rec_may_open(dict(rjob, id="d1f")), "noted": list(noted)}
w._rec_held_why = real_why
sw.counts = real_counts
w.rec.tick, w._rec_note_held = real_tick, real_note

# D8: a tick while a hold is on its way to the server tells it once.
clean()
plan = hw._Plan("p1", "", 9001, "movie", "http://192.0.2.1/movie/u/p/9001.mp4", "Film",
                False, False)
player.current_url, w._playing_key = plan.url, 9001     # the film it is for plays
w._hsw_hold_soon(plan)
w._hsw_tick()
wait_for(lambda: not w._hsw_ticking, 3.0)
rj()
r["d8"] = dict(now(), holds=sum(1 for c in calls if c[0] == "hold"))
player.current_url = w._playing_key = None

print("RESULT" + json.dumps(r), flush=True)
os._exit(0)
"""


@pytest.fixture(scope="module")
def seen_r(tmp_path_factory):
    return _child(_WINDOW_R, tmp_path_factory)


def test_r_d3_a_404_channel_s_slow_reconnect_or_its_pick_again_never_stops_it(seen_r):
    slow = seen_r["d3_slow"]
    assert slow["first"]["live"] == ["hold"] and slow["first"]["stopped"] == 0
    assert slow["calls"] == [["open", "3", ""]], "its hold kept: nothing ended, nothing asked"
    assert slow["stopped"] == 0 and slow["choices"] == 0 and slow["plays"][-1]["url"] == URL3
    assert slow["direct"] == slow["first"]["direct"]
    again = seen_r["d3_again"]
    assert again["stopped"] == 0 and again["choices"] == 0, "never stopped, never asked"
    assert again["plays"][-1]["url"] == URL3 and again["live"] == ["hold"]
    full = seen_r["d3_full"]
    assert full["calls"][0] == ["open", "3", ""] and full["choices"] == 0 and full["stopped"] == 0
    assert full["plays"][-1]["url"] == URL3 and full["live"] == ["hold"] and full["toast"] == []


def test_r_n3_a_zap_from_a_server_channel_to_a_404_one_ends_it_before_the_hold(seen_r):
    got = seen_r["n3_404"]
    assert got["choices"] == 0, "it takes the place of this computer's own channel: not asked"
    ends = [i for i, c in enumerate(got["calls"]) if c[0] == "end"]
    holds = [i for i, c in enumerate(got["calls"]) if c[0] == "hold"]
    assert ends and holds and ends[0] < holds[0], "ended there before the play here is told"
    assert got["live"] == ["hold"] and got["plays"][-1]["url"] == URL3


def test_r_d2_a_film_that_plays_on_after_a_refused_zap_is_told_again(seen_r):
    got = seen_r["d2"]
    assert got["current"].endswith("9001.mp4") and got["playing"] == "9001"
    assert got["direct"], "its hold told again"
    assert got["live"] == ["hold"], "the server holds the film's connection again"


def test_r_d5_a_connection_this_computer_ended_is_not_asked_about(seen_r):
    film_ = seen_r["d5_film"]
    assert film_["counted"] == 1, "the counts counted its own hold"
    assert film_["choices"] == 0 and film_["plays"][-1]["url"].endswith("9002.mp4")
    channel = seen_r["d5_channel"]
    assert channel["choices"] == 0 and channel["plays"][-1]["url"].endswith("9001.mp4")


def test_r_d4_an_answer_about_a_recording_that_ended_meanwhile_is_not_carried_out(seen_r):
    got = seen_r["d4"]
    assert not any(x[0] == "add_job" for x in got["recs"]), got["recs"]
    assert got["plays"][-1]["url"].endswith("/2.ts")


def test_r_d1_a_due_recording_waits_for_the_counts_on_their_way(seen_r):
    got = seen_r["d1"]
    assert got["first"] == got["HOLD"] and got["first_noted"] == [], "held quietly"
    assert got["ticked"] >= 1, "their answer ticks the recorder"
    assert got["second"] == got["HOLD"] and got["noted"] == ["d1"], \
        "another device holds the one connection: held, and said"


def test_r_d1_counts_back_before_the_recorder_looked_are_used(seen_r):
    got = seen_r["d1_fast"]
    assert got["answer"] == seen_r["d1"]["HOLD"] and got["noted"] == ["d1f"], \
        "the counts that came say another device holds the connection: held, said"


def test_r_d8_a_hold_on_its_way_is_not_told_twice_by_the_tick(seen_r):
    got = seen_r["d8"]
    assert got["holds"] == 1 and got["live"] == ["hold"] and got["direct"]


def test_an_ask_of_the_server_waits_for_this_computer_s_ends_on_their_way(monkeypatch):
    # An end on its way and the next ask on another of the pool's threads:
    # the ask (counts, an open, a hold) waits for the end, so the server's
    # answer never counts what this computer already let go.
    import threading
    import time as _time
    from dopeiptv.ui import mw_home_watch as hw

    class Host:
        _hsw_ending = None

        def __init__(self):
            self.jobs = []

        def _hs_paired(self):
            return object()

        def _hsw_job(self, work, done, failed):
            self.jobs.append(work)
    order: list[str] = []
    monkeypatch.setattr(hw, "_end_all", lambda paired, sids: order.append("ended"))
    h = Host()
    hw._HomeWatchMixin._hsw_end_soon(h, ["s_" + "1" * 20])
    [end] = h.jobs
    ask = hw._HomeWatchMixin._hsw_after_ends(h, lambda: order.append("asked"))
    t = threading.Thread(target=ask)
    t.start()
    _time.sleep(0.2)
    assert order == [], "the ask waits"
    end()
    t.join(3)
    assert order == ["ended", "asked"]
    nothing = [lambda: None]
    assert hw._HomeWatchMixin._hsw_after_ends(h, nothing[0]) is nothing[0], \
        "no end on its way: asked at once"


# -- the fourth review's round: no arithmetic on the server's counts -----------------------

_SERVER = r"""
import threading
from dopeiptv.core.recording import RecordingManager
w._conn_player_source = lambda: "p1"
LIMIT = [1]
NOT_FOUND = {3}
IDLE = [0]                              # the server's channels nobody watches (a Stop's grace)
OPENS_LATE = [False]                    # an open that answers too late: opened there all the same
GRACE = [False]                         # a channel ended unwatched kept its grace there (IDLE)
mine = set()                            # the sessions on channels this computer opened there
live = {}                               # sid -> what it holds: "chN" (shared) or "hold:sid"
seq = [0]
gate = [None]                           # an Event the counts wait for, when set
SRC = {}                                # sid -> its source, where not p1
SERVED = ["p1"]                         # the sources the server counts
LIMITS = {}                             # a source's limit where not p1's (LIMIT)


def nid():
    seq[0] += 1
    return "s_" + format(seq[0], "020x")


def conns():
    return len(set(live.values()))      # devices on one channel share its connection


def src_of(sid):
    return SRC.get(sid, "p1")


def limit_of(source):
    return LIMIT[0] if source == "p1" else LIMITS.get(source, 1)


def conns_of(source):
    return len({v for k, v in live.items() if src_of(k) == source})


def ch(source, stream):
    return "ch" + str(stream) if source == "p1" else source + ":ch" + str(stream)


def m_open(p, source, stream, private=False, replaces=""):
    calls.append(["open", str(stream), replaces])
    if answers["open"]:
        got = answers["open"].pop(0)
        if isinstance(got, BaseException):
            raise got
    if int(stream) in NOT_FOUND:
        raise sl.LinkError(sl.NOT_FOUND, 404)
    c = ch(source, stream)
    after = {k: v for k, v in live.items() if k != replaces and src_of(k) == source}
    if c not in after.values() and len(set(after.values())) >= limit_of(source):
        raise full(stream)
    live.pop(replaces, None)
    sid = nid()
    shared = c in live.values()
    live[sid] = c
    if source != "p1":
        SRC[sid] = source
    mine.add(sid)
    if OPENS_LATE[0]:
        raise sl.LinkError(sl.UNREACHABLE)  # its answer never came
    return sw.Opened(sid, replaced=replaces, shared=shared)


def m_end(p, sid, at_once=False):
    calls.append(["end", sid] + (["at_once"] if at_once else []))
    v = live.pop(sid, None)
    if v is not None and GRACE[0] and not at_once and v.startswith("ch") \
            and v not in live.values():
        live["g_" + sid] = v            # nobody watches it: in its grace there, still held
        if sid in SRC:
            SRC["g_" + sid] = SRC[sid]
        IDLE[0] += 1
    return v is not None


def m_hold(p, source, private=False, title="", external=False):
    calls.append(["hold", title] + (["external"] if external else []))
    kind = "ext:" if external else "hold:"
    for k in [k for k, v in live.items() if v.startswith(kind) and src_of(k) == source]:
        del live[k]                     # one per device, kind and source: the older replaced
    sid = nid()
    live[sid] = kind + sid
    if source != "p1":
        SRC[sid] = source
    return sid


def m_counts(p):
    g = gate[0]
    if g is not None:
        g.wait(5.0)
    calls.append(["counts", conns()])
    # Stamped as it is answered - the window's own stamp is the ask's start.
    return sw.Counts(time.monotonic(), tuple(
        sw.SourceCount(x, conns_of(x), limit_of(x), IDLE[0] if x == "p1" else 0)
        for x in SERVED))


def m_renew(p, sid):
    calls.append(["renew", sid])
    if sid not in live:
        return False
    v = live[sid]
    if not v.startswith("ch"):
        return sw.Renewed()             # a direct hold shares nothing
    return sw.Renewed(sum(1 for x in live.values() if x == v) > 1)


def m_own(p):
    calls.append(["own"])
    return [(sid, src_of(sid)) for sid in live if sid in mine]


sw.open_session, sw.end, sw.hold_direct, sw.counts, sw.renew, sw.own_sessions = (
    m_open, m_end, m_hold, m_counts, m_renew, m_own)


def rj():
    for _ in range(8):
        run_jobs()


def clean():
    gate[0] = None
    reset()
    player.stop_btn.click()
    rj()
    wait_for(lambda: not w._hsw_ticking, 3.0)
    rj()
    # An ask of the counts the scenario before left on its way answered
    # before the next one begins.
    for _ in range(5):
        app.processEvents()
    wait_for(lambda: w._hsw_counts_asked is None, 3.0)
    for _ in range(5):
        app.processEvents()
    reset()
    player._eof_seen = False
    w._hsw_idle_out = False
    w._hsw_cur = w._hsw_direct = w._hsw_ext_wait = w._hsw_ext = w._hsw_ext_others = None
    w._hsw_sweep = False
    w._hsw_bypass = w._hsw_ready = w._hsw_pending = w._hsw_retried = None
    w._hsw_reach = None
    w._hsw_counts = None
    w._hsw_said_here = False
    w._hsw_counts_tried = -1e9
    w._hsw_counts_asked = w._hsw_ending = w._hsw_stale = None
    answers["open"] = []
    live.clear()
    mine.clear()
    SRC.clear()
    SERVED[:] = ["p1"]
    LIMITS.clear()
    w._hs_served = lambda: set(SERVED)
    w._conn_source = lambda: "p1"
    IDLE[0] = 0
    OPENS_LATE[0] = False
    GRACE[0] = False
    LIMIT[0] = 1
    NOT_FOUND.clear()
    NOT_FOUND.add(3)
    relay.pointed.clear()
    relay.forgot.clear()
    w._conn_cap = limit_of
    for j in list(w.rec.jobs):
        w.rec.jobs.remove(j)


def film(n=9001):
    w._start_playback(f"http://192.0.2.1/movie/u/p/{n}.mp4", f"Film {n}", None, n, "movie",
                      item={"name": f"Film {n}", "stream_id": n, "container_extension": "mp4"})


def now():
    c = w._hsw_counts
    return dict(state(), live=sorted(live.values()), conns=conns(), choices=len(said["choice"]),
                direct=(w._hsw_direct.sid if w._hsw_direct else None),
                counted=(c.of("p1").in_use if c is not None and c.of("p1") else None))


def tick_now():
    w._hsw_tick()
    wait_for(lambda: not w._hsw_ticking, 5.0)
    rj()
"""

_WINDOW_E = _PRE + _SERVER + r"""
# E1: the TV watches channel 1 through the server, this computer joins it (one
# connection, shared), the counts say 1; Stop here - the TV still watches.
# A film then is asked about (limit 1), never played on counts made 0 here.
clean()
live["s_" + "7" * 20] = "ch1"           # the TV
start(1)
rj()
tick_now()
on1 = now()
reset()
player.stop_btn.click()
rj()
stopped_ = now()
reset()
film()
rj()
r["e1"] = dict(now(), on1=on1, stopped=stopped_)
# ...limit 2: a film in place of the shared channel - 2 of 2 in use after it.
clean()
LIMIT[0] = 2
live["s_" + "7" * 20] = "ch1"
start(1)
rj()
tick_now()
reset()
film()
rj()
r["e1_two"] = dict(now(), uses=sorted([u.kind, u.source] for u in w._conn_uses()))

# E5: limit 3 - its own film (told) and another device's hold. A zap whose ask
# is on its way, Stop, and the ask fails: the counts held never fall below
# what is there; the next film asks them again and plays (1 of 3).
clean()
LIMIT[0] = 3
film()
rj()
live["s_" + "8" * 20] = "hold:tv"
tick_now()
reset()
answers["open"] = [sl.LinkError(sl.NO_DATA, 502)]
start(2)
player.stop_btn.click()
rj()
after_stop = now()
reset()
film(9002)
rj()
r["e5"] = dict(now(), after=after_stop)

# E6: the minute's counts asked before Stop and answered after it - stamped
# by the server's answer after Stop's end: not taken to know of that end, so
# the next film asks them again (none in use then) - never "1 of 1".
clean()
film()
rj()
tick_now()
reset()
gate[0] = threading.Event()
w._hsw_tick()                           # its counts wait at the gate
time.sleep(0.05)
player.stop_btn.click()                 # Stop: its hold's end queued, not yet sent
gate[0].set()
wait_for(lambda: not w._hsw_ticking, 5.0)
gate[0] = None
rj()                                    # the end goes now
mid = now()
reset()
film(9002)
rj()
r["e6"] = dict(now(), mid=mid)

# E3: a channel played here after a 404 (told); the server then does not
# answer and its stream drops: the reconnect plays here again at once, its
# hold kept - known down, and the open that times out alike.
clean()
start(3)
rj()
held_sid = w._hsw_direct.sid if w._hsw_direct else None
reset()
w._hsw_counts = None
w._hsw_reach_now().note(False)
w._reconnect_key = 3
start(3)
rj()
r["e3_down"] = dict(now(), first=held_sid)
clean()
start(3)
rj()
held_sid = w._hsw_direct.sid if w._hsw_direct else None
reset()
w._hsw_counts = None
answers["open"] = [sl.LinkError(sl.UNREACHABLE)]
w._reconnect_key = 3
start(3)
rj()
r["e3_timeout"] = dict(now(), first=held_sid)

# E2 / E4: a recording due while another device holds the one connection.
noted, toasts, spawned = [], [], []
real_note, real_spawn = w._rec_note_held, w.rec._spawn
w._rec_note_held = lambda j: (noted.append(j.get("title")), real_note(j))[1]
w._show_action_toast = lambda *a, **k: toasts.append([str(a[0])[:40], bool(k.get("decide"))])
w.rec._spawn = lambda j: spawned.append(j.get("title"))


def due(title, extra=None):
    return w.rec.add_job(URL[5], title, time.time() - 1, time.time() + 600,
                         extra=dict({"source": "p1"}, **(extra or {})))


def looked(job):
    return {"held": bool(job.get("_held")), "noted": list(noted), "toasts": list(toasts),
            "spawned": list(spawned), "status": job.get("status"), "wait": job.get("_hsw_wait")}


for label, extra in (("e2_scheduled", None), ("e2_by_hand", {"by_hand": True})):
    clean()
    noted.clear(); toasts.clear(); spawned.clear()
    live["s_" + "7" * 20] = "ch7"
    gate[0] = threading.Event()         # its counts on their way at the first look
    job = due("News", extra)
    w.rec.tick()
    first = looked(job)
    gate[0].set()
    wait_for(lambda: w._hsw_counts is not None, 5.0)
    wait_for(lambda: noted or spawned, 3.0)
    gate[0] = None
    r[label] = dict(looked(job), first=first)

# E4: counts held (90 s old) say another device holds it; asking again gets a
# bad answer: what is at hand decides - held, said, Record anyway.
clean()
noted.clear(); toasts.clear(); spawned.clear()
live["s_" + "7" * 20] = "ch7"
w._hsw_counts = sw.Counts(time.monotonic() - 90, (sw.SourceCount("p1", 1, 1, 0),))


def bad(p):
    calls.append(["counts", "bad"])
    if gate[0] is not None:
        gate[0].wait(5.0)
    raise sl.LinkError(sl.BAD_ANSWER)


sw.counts = bad
gate[0] = threading.Event()             # the bad answer still on its way at the first look
job = due("Late")
w.rec.tick()
first = looked(job)
gate[0].set()
wait_for(lambda: noted or spawned, 3.0)
gate[0] = None
r["e4_known"] = dict(looked(job), first=first, asks=sum(1 for c in calls if c[0] == "counts"))
# ...nothing known, the same bad answer: as before the server - opened.
clean()
noted.clear(); toasts.clear(); spawned.clear()
live["s_" + "7" * 20] = "ch7"
sw.counts = bad
job = due("Blind")
w.rec.tick()
wait_for(lambda: spawned or noted, 3.0)
r["e4_unknown"] = looked(job)
sw.counts = m_counts
w._rec_note_held, w.rec._spawn = real_note, real_spawn

# E7: the counts' thread that cannot start leaves nothing on its way.
clean()
real_ask = w._hsw_counts_ask


def no_thread(paired, asked):
    raise RuntimeError("can't start new thread")


w._hsw_counts_ask = no_thread
w._hsw_counts_now("p1", wait=False)
r["e7"] = {"asked": w._hsw_counts_asked is not None,
           "pending": w._hsw_counts_pending("p1")}
w._hsw_counts_ask = real_ask

# E8: the server's channel nobody watches (in its grace) holds the connection
# for a recording of this computer's own - held; counts naming one asked again
# after IDLE_AGAIN_S.
clean()
w._hsw_counts = sw.Counts(time.monotonic(), (sw.SourceCount("p1", 1, 1, 1),))
w._hsw_counts_tried = time.monotonic()      # not asked again now
job = {"id": "e8", "status": "scheduled", "url": URL[5], "title": "Idle", "source": "p1",
       "start": time.time() - 1, "stop": time.time() + 600}
r["e8_why"] = w._rec_held_why(job) is not None
w._hsw_counts_tried = -1e9
w._hsw_counts = sw.Counts(time.monotonic() - hw.IDLE_AGAIN_S - 1,
                          (sw.SourceCount("p1", 1, 1, 1),))
w._hsw_counts_now("p1", wait=False)
r["e8_asked"] = w._hsw_counts_asked is not None
wait_for(lambda: w._hsw_counts_asked is None, 3.0)

# The external player's hold is never what a zap here replaces: it plays on.
clean()
LIMIT[0] = 2


class Proc:
    def poll(self):
        return None


assert w._hsw_external(f"http://192.0.2.1/movie/u/p/9005.mp4", "Ext", "movie", 9005,
                       {"name": "Ext", "stream_id": 9005, "container_extension": "mp4"})
rj()
w._external_launched(Proc())
ext = w._hsw_ext.sid if w._hsw_ext else None
reset()
start(2)
rj()
r["ext_zap"] = dict(now(), ext=ext, ext_now=(w._hsw_ext.sid if w._hsw_ext else None),
                    uses=[[u.kind, u.source] for u in w._conn_uses(free_player=False)
                          if u.kind == "player"])

print("RESULT" + json.dumps(r), flush=True)
os._exit(0)
"""


@pytest.fixture(scope="module")
def seen_e(tmp_path_factory):
    return _child(_WINDOW_E, tmp_path_factory)


def _film_q(n, limit):
    return _tr("hsw_direct_body", count=_tr("hsw_direct_count", n=n, limit=limit))


def test_e1_ending_its_own_shared_channel_takes_nothing_out_of_the_counts(seen_e):
    got = seen_e["e1"]
    assert got["on1"]["conns"] == 1 and got["on1"]["counted"] == 1, "one connection, shared"
    assert got["stopped"]["counted"] == 1, "nothing taken out: the TV keeps the connection"
    assert got["choices"] == 1 and got["choice"][0]["body"] == _film_q(1, 1), \
        "the film is asked about: 1 of 1 in use"
    assert got["plays"] == [] and got["live"] == ["ch1"], "never a second connection"
    two = seen_e["e1_two"]
    assert two["choices"] == 0 and two["plays"][-1]["url"].endswith("9001.mp4")
    assert two["conns"] == 2 and len(two["uses"]) == 2, \
        "the TV's channel and the film: 2 of 2 counted, as there are"


def test_e5_a_stop_during_an_ask_that_fails_never_counts_below_what_is_there(seen_e):
    got = seen_e["e5"]
    assert got["after"]["counted"] >= got["after"]["conns"], got["after"]
    assert got["choices"] == 0 and got["plays"][-1]["url"].endswith("9002.mp4")
    assert ["counts", 1] in got["calls"], "asked again before the film: 1 of 3"


def test_e6_counts_asked_before_an_end_never_stand_for_after_it(seen_e):
    got = seen_e["e6"]
    assert got["mid"]["counted"] == 1, "the minute's counts counted the hold"
    assert got["choices"] == 0 and got["plays"][-1]["url"].endswith("9002.mp4"), \
        "asked again - nothing in use - never '1 of 1'"
    assert ["counts", 0] in got["calls"]


def test_e3_the_reconnect_of_a_channel_played_here_never_waits_on_a_server_down(seen_e):
    for name in ("e3_down", "e3_timeout"):
        got = seen_e[name]
        assert got["first"], name
        assert got["plays"] and got["plays"][-1]["url"] == URL3, name
        assert got["choices"] == 0 and got["error"] == [] and got["stopped"] == 0, name
        assert got["direct"] == got["first"], f"{name}: its hold kept, nothing told again"
        assert not any(c[0] == "hold" for c in got["calls"]), name


def test_e2_a_quiet_wait_that_ends_in_a_hold_is_said(seen_e):
    for name, card in (("e2_scheduled", False), ("e2_by_hand", True)):
        got = seen_e[name]
        assert got["first"]["held"] and got["first"]["noted"] == [], f"{name}: waits quietly"
        assert got["held"] and got["noted"] == ["News"] and got["spawned"] == [], name
        assert got["toasts"] and got["toasts"][0][1] is card, \
            f"{name}: Record anyway offered ({'a card' if card else 'a message'})"
        assert not got["wait"], name


def test_e4_a_server_that_answers_badly_is_one_that_does_not_answer(seen_e):
    known = seen_e["e4_known"]
    assert known["first"]["held"] and known["first"]["noted"] == [], "waits for it quietly"
    assert known["held"] and known["noted"] == ["Late"] and known["spawned"] == []
    assert known["toasts"], "Record anyway"
    assert known["asks"] == 1, "a bad answer not asked again at once"
    unknown = seen_e["e4_unknown"]
    assert unknown["spawned"][:1] == ["Blind"] and unknown["noted"] == [], \
        "nothing known: counted as before the server"


def test_e7_a_counts_thread_that_cannot_start_leaves_nothing_on_its_way(seen_e):
    assert seen_e["e7"] == {"asked": False, "pending": False}


def test_e8_the_server_s_idle_channels_hold_the_connection_for_a_recording(seen_e):
    assert seen_e["e8_why"] is True, "held: the idle channel gives way only to what is told"
    assert seen_e["e8_asked"] is True, "counts naming an idle channel asked again soon"


def test_an_external_player_s_hold_plays_on_beside_a_zap(seen_e):
    got = seen_e["ext_zap"]
    assert got["ext"] and ["end", got["ext"]] not in got["calls"]
    assert got["ext_now"] == got["ext"], "still told while its process lives"
    assert sorted(got["live"])[0] == "ch2" and any(v.startswith("ext:") for v in got["live"])


# -- the review's sixth round (F1-F10): each scenario fails without its fix -----------------
_WINDOW_F = _PRE + _SERVER + r"""
import types
from dopeiptv.core import downloads as dl
from dopeiptv.core.recording import RecordingManager
from dopeiptv.ui import message_box
w._conn_player_source = lambda: "p1"
w._dl_born = time.monotonic() - 1e4         # past the app's own start
TV = "s_" + "7" * 20
EXT_URL = "http://192.0.2.1/movie/u/p/9005.mp4"
EXT = {"name": "Ext", "stream_id": 9005, "container_extension": "mp4"}


def drain():
    for _ in range(5):
        app.processEvents()


def homes():
    return [u.kind for u in w._hsw_home_uses()]


def counted():
    c = w._hsw_counts
    return c.of("p1").in_use if c is not None and c.of("p1") else None


def reason(state):
    return w._dl_hold_reason(types.SimpleNamespace(source="p1", go_ahead=False, state=state))


def bad(p):
    calls.append(["counts", "bad"])
    raise sl.LinkError(sl.BAD_ANSWER)


def held_by_hand(sid="s_" + "8" * 20):
    # Counts held now that count one more than the server has: an end of
    # this computer's own since (its mark).
    w._hsw_counts = sw.Counts(time.monotonic(), (sw.SourceCount("p1", 1, 1, 0),))
    time.sleep(0.01)
    w._hsw_stale = {"p1": time.monotonic()}


# F1: Stop on the account's one connection (limit 1, through the server alone):
# once its end lands the counts that still count it are asked again - nothing
# asked while the end is on its way.
clean()
start(1)
rj()
tick_now()
reset()
player.stop_btn.click()
drain()                                     # its end still on its way
before = w._hsw_counts_asked is not None
rj()                                        # the end lands
mid = homes()
wait_for(lambda: counted() == 0, 5.0)
r["f1_stop"] = dict(now(), before=before, mid=mid, homes=homes())

# ...a reader that asks nothing (a download's beat) waits quietly while they
# are asked again: a running download runs on, a waiting one waits - then
# goes ahead once they say the account is free.
clean()
held_by_hand()
mid = {"quiet": w._hsw_quiet("p1"), "waiting": reason(dl.WAITING),
       "running": reason(dl.RUNNING)}
wait_for(lambda: counted() == 0, 5.0)
drain()
r["f1_quiet"] = dict(mid=mid, quiet=w._hsw_quiet("p1"), waiting=reason(dl.WAITING),
                     crowded=w._dl_crowded("p1"))

# ...a zap (limit 2): the old channel and the new one never both counted, a
# running download never stopped for it.
clean()
LIMIT[0] = 2
start(1)
rj()
tick_now()
reset()
start(2)
rj()
mid = {"running": reason(dl.RUNNING)}
wait_for(lambda: w._hsw_counts_known("p1"), 5.0)
r["f1_zap"] = dict(now(), mid=mid, homes=homes(), crowded=w._dl_crowded("p1"),
                   running=reason(dl.RUNNING))

# ...the tick with nothing playing asks them while a mark stands.
clean()
held_by_hand()
w._hsw_tick()
r["f1_tick"] = {"asked": w._hsw_counts_asked is not None}
wait_for(lambda: w._hsw_counts_asked is None, 3.0)

# F2: what the player holds goes with it. Limit 1, this computer alone on
# channel 1 through the server: a cast of it asks nothing, a due recording
# held only by it gets the 30 s question; another device on it too: asked.
asked = []
real_ask, real_tell, real_win_ask = w._conn_ask, w._rec_win_tell, w._rec_win_ask
w._conn_ask = lambda v, what, *a, **k: (asked.append([what, v.own if v else None]), False)[1]
told = []
w._rec_win_tell = lambda j: told.append(j.get("title"))
w._rec_win_ask = lambda *a, **k: None


def due_dict(title):
    return {"id": "f-" + title, "status": "scheduled", "url": URL[5], "title": title,
            "source": "p1", "start": time.time() - 1, "stop": time.time() + 600}


def f2_case():
    job = due_dict("Due")
    why = w._rec_held_why(job)
    give = w._rec_held_why(job, give_way=True)
    win = w._rec_win(job, why) if why is not None else None
    return {"cast": w._conn_ok_cast(URL[1], "p1"), "asked": list(asked),
            "held": why is not None, "give_way_room": give is None, "win": win,
            "wins_at": "_wins_at" in job, "told": list(told)}


clean()
start(1)
rj()
tick_now()
asked.clear(); told.clear()
r["f2_alone"] = f2_case()
clean()
live[TV] = "ch1"                            # the TV watches channel 1 too
start(1)
rj()
tick_now()
asked.clear(); told.clear()
r["f2_shared"] = dict(f2_case(), shared=bool(w._hsw_cur and w._hsw_cur.shared))
clean()
film()
rj()
tick_now()
asked.clear()
r["f2_film"] = {"cast": w._conn_ok_cast("http://192.0.2.1/movie/u/p/9001.mp4", "p1"),
                "asked": list(asked)}
w._conn_ask, w._rec_win_tell, w._rec_win_ask = real_ask, real_tell, real_win_ask

# F3: limit 2, the TV holds one, channel 1 through the server; the server
# restarts and has it no more - asked for again, it plays on: counted as a
# session of its own from then on, and an external player asked about.
clean()
LIMIT[0] = 2
live["s_" + "8" * 20] = "tv:hold"
start(1)
rj()
tick_now()
first = w._hsw_cur.sid if w._hsw_cur else None
live.pop(first, None)
reset()
tick_now()
f3_homes = homes()
ext = w._hsw_external(EXT_URL, "Ext", "movie", 9005, EXT)
rj()
wait_for(lambda: w._hsw_counts_asked is None, 3.0)
r["f3"] = dict(now(), first=first, again=(w._hsw_cur.sid if w._hsw_cur else None),
               homes=f3_homes, ext=ext)

# F4: counts four minutes old say nothing in use, nothing plays here; the TV
# has opened a channel since: a film asks them again first - and is asked.
clean()
w._hsw_counts = sw.Counts(time.monotonic() - 240, (sw.SourceCount("p1", 0, 1, 0),))
live[TV] = "ch7"
film()
rj()
r["f4"] = now()

# F5: an external player's hold is its own: a film played in the app next
# never replaces it, both are counted, and it ends with its process.
clean()
LIMIT[0] = 3
proc_done = [False]


class ProcF:
    def poll(self):
        return 0 if proc_done[0] else None


ok = w._hsw_external(EXT_URL, "Ext", "movie", 9005, EXT)
rj()
w._external_launched(ProcF())
first_calls = list(calls)
ext_sid = w._hsw_ext.sid if w._hsw_ext else None
reset()
film()
rj()
f5_film = dict(now(), ext_now=(w._hsw_ext.sid if w._hsw_ext else None),
               players=[u.kind for u in w._conn_uses() if u.kind == "player"])
proc_done[0] = True
reset()
tick_now()
r["f5"] = dict(now(), ok=ok, first_calls=first_calls, ext=ext_sid, film=f5_film,
               ext_now=(w._hsw_ext.sid if w._hsw_ext else None),
               players=[u.kind for u in w._conn_uses() if u.kind == "player"])

# F6: a recording due a moment after Stop (limit 1): held only by the
# server's channel nobody watches, in its grace - a quiet wait, then opened
# once it is let go; never "would open one more connection".
noted, spawned = [], []
real_note, real_spawn = w._rec_note_held, w.rec._spawn
w._rec_note_held = lambda j: (noted.append(j.get("title")), real_note(j))[1]
w._show_action_toast = lambda *a, **k: None
w.rec._spawn = lambda j: spawned.append(j.get("title"))


def looked(job):
    return {"held": bool(job.get("_held")), "noted": list(noted), "spawned": list(spawned),
            "wait": bool(job.get("_hsw_wait"))}


clean()
noted.clear(); spawned.clear()
live["s_" + "a" * 20] = "ch1"               # its channel in its grace there
IDLE[0] = 1
w._hsw_counts = sw.Counts(time.monotonic(), (sw.SourceCount("p1", 1, 1, 1),))
w._hsw_counts_tried = time.monotonic()      # not asked again at once
job = w.rec.add_job(URL[5], "Soon", time.time() - 1, time.time() + 600, extra={"source": "p1"})
w.rec.tick()
first = looked(job)
live.clear()                                # let go
IDLE[0] = 0
w._hsw_counts_tried = -1e9
w._hsw_counts = sw.Counts(time.monotonic() - hw.IDLE_AGAIN_S - 1,
                          (sw.SourceCount("p1", 1, 1, 1),))
w.rec.tick()
wait_for(lambda: spawned or noted, 5.0)
r["f6"] = dict(looked(job), first=first)

# F10: a quiet wait that yields to one of a lower priority, then is held after
# all: said.
clean()
noted.clear(); spawned.clear()
live[TV] = "ch7"
w._hsw_counts = sw.Counts(time.monotonic(), (sw.SourceCount("p1", 1, 1, 0),))
w._hsw_counts_tried = time.monotonic()
job = dict(due_dict("Yield"), _held=True, _hsw_wait=True, _yielding=True)
first = [w._rec_may_open(job), list(noted)]
job.pop("_yielding")
second = [w._rec_may_open(job), list(noted)]
r["f10"] = {"first": first, "second": second, "hold": RecordingManager.HOLD}
w._rec_note_held, w.rec._spawn = real_note, real_spawn

# F7: the reconnect of a channel played here (a 404, told) while the server
# does not answer: never past counts held that say there is no room...
clean()
start(3)
rj()
held_sid = w._hsw_direct.sid if w._hsw_direct else None
reset()
w._hsw_counts = sw.Counts(time.monotonic(), (sw.SourceCount("p1", 2, 1, 0),))
w._hsw_reach_now().note(False)
w._reconnect_key = 3
start(3)
rj()
r["f7_full"] = dict(now(), first=held_sid)
# ...nor for a token the server no longer takes.
clean()
start(3)
rj()
reset()
w._hsw_counts = None
answers["open"] = [sl.LinkError(sl.GONE, 401)]
w._reconnect_key = 3
start(3)
rj()
r["f7_gone"] = now()
# An open whose answer never came opened the channel there all the same: its
# session looked for once the server answers again, and ended.
clean()
LIMIT[0] = 2
OPENS_LATE[0] = True
start(1)
rj()
OPENS_LATE[0] = False
late = sorted(mine)
reset()
w._hsw_reach = None                         # it answers again
w._hsw_counts_now("p1", wait=False)
wait_for(lambda: w._hsw_counts_asked is None and w._hsw_counts is not None, 5.0)
for _ in range(3):
    drain()
    rj()
r["f7_sweep"] = dict(now(), late=late, sweep=w._hsw_sweep)

# F8: limit 3, a film plays here (told); the channel asked for ends its hold
# there first - and a play that is nothing of the server's comes meanwhile:
# the hold that ended is no longer named, the counts held asked again.
clean()
LIMIT[0] = 3
film()
rj()
tick_now()
held = w._hsw_direct.sid if w._hsw_direct else None
reset()
start(2)
w._hsw_not_ours()
rj()
mid = dict(now(), marked="p1" in (w._hsw_stale or {}), playing=str(w._playing_key))
tick_now()
r["f8"] = dict(now(), held=held, mid=mid)

# F9: an end slower than ENDS_WAIT_S: counts asked before it lands may count
# it still - its mark stays until counts asked after it come.
clean()
start(1)
rj()
tick_now()
real_wait = hw.ENDS_WAIT_S
hw.ENDS_WAIT_S = 0.2
reset()
player.stop_btn.click()                     # its end on its way, not landed
w._hsw_counts_now("p1", wait=False)
wait_for(lambda: w._hsw_counts_asked is None, 5.0)
mid = {"known": w._hsw_counts_known("p1"), "counted": counted(),
       "open": bool(getattr(w._hsw_counts, "ends_open", False))}
rj()                                        # the end lands
wait_for(lambda: w._hsw_counts_known("p1"), 5.0)
hw.ENDS_WAIT_S = real_wait
r["f9"] = dict(now(), mid=mid, known=w._hsw_counts_known("p1"))

# A direct hold's counting starts at its answer: counts asked before it came
# may not count it.
clean()
LIMIT[0] = 2
w._hsw_hold_soon(hw._Plan("p1", "", 9001, "movie", "", "Film", False, False))
time.sleep(0.02)
live["s_" + "8" * 20] = "tv:hold"
w._hsw_counts = sw.Counts(time.monotonic(), (sw.SourceCount("p1", 1, 2, 0),))
time.sleep(0.02)
rj()                                        # its answer
r["m_since"] = {"homes": homes(), "told": bool(w._hsw_direct and w._hsw_direct.sid)}

# Counts of an older ask that answer late never replace newer ones.
clean()
t = time.monotonic()
w._hsw_counts = sw.Counts(t, (sw.SourceCount("p1", 2, 2, 0),))
w._hsw_counts_in(sw.Counts(t - 5, (sw.SourceCount("p1", 0, 2, 0),)))
r["m_older"] = {"counted": counted(), "kept": w._hsw_counts.at == t}

# Counts a few seconds old asked again before a question for a source with a
# mark since.
clean()
held_by_hand()
w._hsw_counts_now("p1", wait=False)
r["m_marked"] = {"asked": w._hsw_counts_asked is not None}
wait_for(lambda: w._hsw_counts_asked is None, 3.0)

# The marks: a device's channel stopped there (admin), the channel the server
# ended under the player, the channel a film took the place of, and the one
# freed with no counts after it - the counts held not taken as they are.
clean()
real_confirm = message_box.confirm
message_box.confirm = lambda *a, **k: True
w._hsw_counts = sw.Counts(time.monotonic(), (sw.SourceCount("p1", 1, 1, 0),))
answers["open"] = [full(3)]
answer[0] = 1                               # Stop on Living room TV
start(2)
rj()
wait_for(lambda: said["choice"], 5.0)
rj()
message_box.confirm = real_confirm
r["m_stop"] = dict(now(), known=w._hsw_counts_known("p1"))

clean()
LIMIT[0] = 2
start(1)
rj()
cur_sid = w._hsw_cur.sid if w._hsw_cur else ""
w._hsw_counts = sw.Counts(time.monotonic(), (sw.SourceCount("p1", 1, 2, 0),))
reset()
answers["open"] = [sl.LinkError(sl.NO_DATA, 502, error={"ended": cur_sid})]
start(2)
rj()
r["m_gone"] = dict(now(), known=w._hsw_counts_known("p1"))

clean()
LIMIT[0] = 2
start(1)
rj()
w._hsw_counts = sw.Counts(time.monotonic(), (sw.SourceCount("p1", 1, 2, 0),))
reset()
film()
rj()
r["m_hold_then"] = dict(now(), known=w._hsw_counts_known("p1"))

clean()
start(1)
rj()
w._hsw_counts = sw.Counts(time.monotonic(), (sw.SourceCount("p1", 1, 1, 0),))
reset()
sw.counts = bad
answers["open"] = [sl.LinkError(sl.UNREACHABLE)]
film()
rj()
sw.counts = m_counts
r["m_freed"] = dict(now(), known=w._hsw_counts_known("p1"))

print("RESULT" + json.dumps(r), flush=True)
os._exit(0)
"""


@pytest.fixture(scope="module")
def seen_f(tmp_path_factory):
    return _child(_WINDOW_F, tmp_path_factory)


def test_f1_counts_asked_again_once_an_end_of_its_own_lands(seen_f):
    got = seen_f["f1_stop"]
    assert not got["before"], "nothing asked while the end is on its way"
    assert got["mid"] == ["home"], "until then the ended channel still counts - never fewer"
    assert ["counts", 0] in got["calls"] and got["homes"] == [], "asked once it landed: free"
    tick = seen_f["f1_tick"]
    assert tick["asked"], "the tick with nothing playing asks while a mark stands"


def test_f1_a_reader_that_asks_nothing_waits_quietly_for_the_counts(seen_f):
    got = seen_f["f1_quiet"]
    assert got["mid"] == {"quiet": True, "waiting": "connection", "running": ""}, \
        "a running download runs on, a waiting one waits for them"
    assert not got["quiet"] and got["waiting"] == "" and not got["crowded"], \
        "the counts came: the account is free - it goes ahead"
    zap = seen_f["f1_zap"]
    assert zap["mid"]["running"] == "" and zap["running"] == ""
    assert zap["homes"] == ["home"] and not zap["crowded"], \
        "the new channel alone counted after a zap - never the old one beside it"


def test_f2_what_the_player_holds_goes_with_it(seen_f):
    alone = seen_f["f2_alone"]
    assert alone["cast"] is True and alone["asked"] == [], "no question over its own channel"
    assert alone["held"] and alone["give_way_room"], "room once what plays here gives way"
    assert alone["win"] == seen_f["f10"]["hold"] and alone["wins_at"] and alone["told"] == ["Due"], \
        "the 30 s question runs (_rec_win)"
    shared = seen_f["f2_shared"]
    assert shared["shared"], "the server says the TV watches it too"
    assert shared["cast"] is False and [a[0] for a in shared["asked"]] == ["conn_what_cast"]
    assert not shared["give_way_room"] and shared["win"] is None, \
        "the TV keeps the connection: held as before"
    film = seen_f["f2_film"]
    assert film["cast"] is True and film["asked"] == [], "a film's own hold goes with the player"


def test_f3_a_channel_asked_for_again_is_a_session_of_its_own(seen_f):
    got = seen_f["f3"]
    assert got["first"] and got["again"] and got["again"] != got["first"]
    assert got["homes"] == ["home", "home"], "the TV's hold and the channel: 2 of 2"
    assert ["counts", 2] in got["calls"], "the counts held asked again after it"
    assert got["ext"] is False and got["choices"] == 1, "a third asked about, never opened"


def test_f4_the_direct_gate_asks_counts_older_than_a_minute_again(seen_f):
    got = seen_f["f4"]
    assert ["counts", 1] in got["calls"], "asked again: the TV's channel"
    assert got["choices"] == 1 and got["plays"] == [], "asked about, nothing opened unasked"


def test_f5_an_external_player_s_hold_is_kept_beside_a_film(seen_f):
    got = seen_f["f5"]
    assert got["ok"] is True and ["hold", "Ext", "external"] in got["first_calls"]
    film = got["film"]
    assert film["ext_now"] == got["ext"] and ["end", got["ext"]] not in film["calls"]
    assert any(v.startswith("ext:") for v in film["live"]) and \
        any(v.startswith("hold:") for v in film["live"]), "both told there"
    assert film["players"] == ["player", "player"], "both counted as this computer's own"
    assert ["end", got["ext"]] in got["calls"] and got["ext_now"] is None, "gone with its process"
    assert got["players"] == ["player"]


def test_f6_a_recording_held_only_by_idle_channels_waits_quietly(seen_f):
    got = seen_f["f6"]
    assert got["first"]["held"] and got["first"]["noted"] == [] and got["first"]["wait"]
    assert got["spawned"] == ["Soon"] and got["noted"] == [], "opened once they are let go"


def test_f7_the_reconnect_played_here_heeds_the_counts_and_the_token(seen_f):
    full = seen_f["f7_full"]
    assert full["first"] and full["plays"] == [], "no room by the counts held: not played"
    assert full["direct"] == full["first"]
    gone = seen_f["f7_gone"]
    assert gone["plays"] == [], "a token the server no longer takes: not played at once"
    sweep = seen_f["f7_sweep"]
    late = sweep["late"]            # asked once more: its answer lost too
    assert late and ["own"] in sweep["calls"] and all(["end", s] in sweep["calls"] for s in late)
    assert sweep["live"] == [] and not sweep["sweep"], "the open that answered too late ended"


def test_f8_a_hold_ended_for_a_channel_is_dropped_though_the_play_moved_on(seen_f):
    got = seen_f["f8"]
    mid = got["mid"]
    assert got["held"] and mid["direct"] != got["held"], "the ended hold no longer named"
    assert mid["marked"] and mid["playing"] == "9001"
    assert got["direct"] and got["direct"] != got["held"], "what plays on told again"
    assert any(v.startswith("hold:") for v in got["live"])


def test_f9_a_mark_stays_while_its_end_is_on_its_way(seen_f):
    got = seen_f["f9"]
    assert got["mid"] == {"known": False, "counted": 1, "open": True}, \
        "counts asked before the end landed never stand for after it"
    assert got["known"] and got["counted"] == 0


def test_f10_a_quiet_wait_that_yields_is_said_once_held(seen_f):
    got = seen_f["f10"]
    assert got["first"] == [got["hold"], []], "yields: nothing said"
    assert got["second"] == [got["hold"], ["Yield"]], "held after all: said"


def test_a_hold_counts_from_its_answer_and_older_counts_never_replace_newer(seen_f):
    assert seen_f["m_since"] == {"homes": ["home"], "told": True}, \
        "counts asked before the hold's answer count the TV alone"
    assert seen_f["m_older"] == {"counted": 2, "kept": True}
    assert seen_f["m_marked"] == {"asked": True}, "fresh, but marked since: asked again"


def test_every_end_of_this_computer_s_own_marks_the_counts(seen_f):
    stop = seen_f["m_stop"]
    assert ["end", "s_" + "9" * 20] in stop["calls"] and not stop["known"], "a device's channel"
    gone = seen_f["m_gone"]
    assert gone["error"] and gone["cur"] is None and not gone["known"], "ended under the player"
    hold = seen_f["m_hold_then"]
    assert hold["plays"] and hold["plays"][-1]["url"].endswith("9001.mp4") and not hold["known"]
    freed = seen_f["m_freed"]
    assert ["counts", "bad"] in freed["calls"] and not freed["known"], "freed, no counts after"


# -- the review's seventh round (D1-D9): each scenario fails without its fix ----------------
_G_HELPERS = r"""
import types
from dopeiptv.core import downloads as dl
w._dl_born = time.monotonic() - 1e4         # past the app's own start
TV = "s_" + "7" * 20
asked = []
real_ask = w._conn_ask
w._conn_ask = lambda v, what, *a, **k: (asked.append(what), False)[1]


def drain():
    for _ in range(5):
        app.processEvents()


def homes(free_player=False):
    return [u.kind for u in w._hsw_home_uses(free_player=free_player)]


def players():
    return [u.kind for u in w._conn_uses() if u.kind == "player"]


def reason(state):
    return w._dl_hold_reason(types.SimpleNamespace(source="p1", go_ahead=False, state=state))


class Proc:
    def __init__(self):
        self.done = False

    def poll(self):
        return 0 if self.done else None


def external(n):
    ok = w._hsw_external(f"http://192.0.2.1/movie/u/p/{n}.mp4", f"Ext {n}", "movie", n,
                         {"name": f"Ext {n}", "stream_id": n, "container_extension": "mp4"})
    rj()
    proc = Proc()
    w._external_launched(proc)
    return ok, proc
"""

_WINDOW_G = _PRE + _SERVER + _G_HELPERS + r"""
# D2: a cast hands the player's channel over to a connection of this
# computer's own - ended there at once (the server keeps it while another
# device watches it). A plain Stop releases the last connection too.
for label, tv in (("g_cast", False), ("g_cast_shared", True)):
    clean()
    LIMIT[0] = 2
    GRACE[0] = True
    if tv:
        live[TV] = "ch1"
    start(1)
    rj()
    tick_now()
    sid = w._hsw_cur.sid if w._hsw_cur else None
    reset()
    stopped_any = w.stop_local_playback_for_cast()
    rj()
    r[label] = dict(now(), sid=sid, stopped_any=stopped_any, idle=IDLE[0],
                    flag=w._hsw_at_once)
clean()
LIMIT[0] = 2
GRACE[0] = True
start(1)
rj()
tick_now()
sid = w._hsw_cur.sid if w._hsw_cur else None
reset()
player.stop_btn.click()
rj()
r["g_stop"] = dict(now(), sid=sid, idle=IDLE[0])

# ...and a multiview cell the same, the docked player going for it.
clean()
LIMIT[0] = 2
GRACE[0] = True
start(1)
rj()
tick_now()
sid = w._hsw_cur.sid if w._hsw_cur else None
w._hsw_cur.shared_at -= 10                  # the tick's word on it a while ago
reset()
cells = []


class Grid:
    cells = []

    def add_stream(self, url, title, cell, **k):
        cells.append({"url": url, "conns": conns(), "calls": list(calls)})


w._multiview_available = lambda: True
w._ensure_multiview_window = lambda *a, **k: Grid()
w.settings.setValue("mv_stop_docked", "true")
w.add_to_multiview(URL[2], "C2", source="p1")
rj()
del w._multiview_available, w._ensure_multiview_window
r["g_mv"] = dict(now(), sid=sid, cells=cells, idle=IDLE[0], asked=list(asked))

# ...and one whose Stop's own hook did not come: let go there at once all the same.
clean()
LIMIT[0] = 2
GRACE[0] = True
start(1)
rj()
sid = w._hsw_cur.sid if w._hsw_cur else None
reset()
w._hsw_hand_over(lambda: setattr(player, "current_url", None))
rj()
r["g_hand_quiet"] = dict(now(), sid=sid, idle=IDLE[0])

# D1: a recording due on the account the player reads through the server
# (limit 1): Record now stops the player, its channel ended there at once,
# and the recording opens - end to end, the recorder ticked to _spawn.
clean()
GRACE[0] = True
noted, spawned = [], []
real_note, real_spawn = w._rec_note_held, w.rec._spawn
w._rec_note_held = lambda j: noted.append(j.get("title"))
w._show_action_toast = lambda *a, **k: None
w.rec._spawn = lambda j: spawned.append({"title": j.get("title"), "conns": conns(),
                                         "live": sorted(live.values())})
start(1)
rj()
tick_now()
sid = w._hsw_cur.sid if w._hsw_cur else None
reset()
answer[0] = 0                               # Record now
job = w.rec.add_job(URL[5], "News", time.time() - 1, time.time() + 600, extra={"source": "p1"})
until = time.monotonic() + 6.0
while not spawned and time.monotonic() < until:
    w.rec.tick()
    drain()
    rj()
    time.sleep(0.05)
r["g_rec"] = dict(now(), sid=sid, spawned=list(spawned), noted=list(noted),
                  asked=[c["title"] for c in said["choice"]])
w._rec_note_held, w.rec._spawn = real_note, real_spawn
for j in list(w.rec.jobs):
    w.rec.jobs.remove(j)

# D7: the TV joins the player's channel after the tick asked: a cast asks
# about it with the counts - shared, so the cast is asked about (limit 1).
clean()
start(1)
rj()
tick_now()
was = bool(w._hsw_cur and w._hsw_cur.shared)
sid = w._hsw_cur.sid if w._hsw_cur else None
w._hsw_cur.shared_at -= 10                  # the tick's word on it a while ago
live[TV] = "ch1"
reset()
asked.clear()
ok = w._conn_ok_cast(URL[1], "p1")
r["g_shared"] = dict(now(), sid=sid, was=was, ok=ok, asked=list(asked),
                     shared=bool(w._hsw_cur and w._hsw_cur.shared))

# D3: a film's hold replaced there by the next film's (limit 2) while a
# download runs: the counts that counted the old one asked again - it runs on.
clean()
LIMIT[0] = 2
film()
rj()
tick_now()
h1 = w._hsw_direct.sid if w._hsw_direct else None
reset()
film(9002)
rj()
mid = {"marked": "p1" in (w._hsw_stale or {}), "running": reason(dl.RUNNING),
       "waiting": reason(dl.WAITING)}
wait_for(lambda: w._hsw_counts_known("p1"), 5.0)
drain()
r["g_hold_then"] = dict(now(), h1=h1, mid=mid, running=reason(dl.RUNNING),
                        h2=(w._hsw_direct.sid if w._hsw_direct else None))

# D3 + D4: a second external player's hold replaces the first's there (limit
# 2), the first still playing: both counted, the counts asked again (a
# download runs on); the second ends - the hold kept for the first; the first
# ends - the hold ended.
clean()
LIMIT[0] = 2
ok1, p1 = external(9005)
tick_now()
e1 = w._hsw_ext.sid if w._hsw_ext else None
reset()
ok2, p2 = external(9006)
e2 = w._hsw_ext.sid if w._hsw_ext else None
mid = {"marked": "p1" in (w._hsw_stale or {}), "running": reason(dl.RUNNING),
       "players": players()}
wait_for(lambda: w._hsw_counts_known("p1"), 5.0)
drain()
after = {"players": players(), "running": reason(dl.RUNNING), "conns": conns()}
reset()
p2.done = True
second_gone = {"players": players()}
rj()
second_gone.update(calls=list(calls), ext=(w._hsw_ext.sid if w._hsw_ext else None))
reset()
p1.done = True
first_gone = {"players": players()}
rj()
first_gone.update(calls=list(calls), ext=(w._hsw_ext.sid if w._hsw_ext else None),
                  marked="p1" in (w._hsw_stale or {}))
r["g_ext"] = dict(ok=[ok1, ok2], e1=e1, e2=e2, mid=mid, after=after, second=second_gone,
                  first=first_gone)

# D5: the external player's process ended: its hold ended there as soon as
# the account's connections are counted - or a play is asked about - never
# only at the next minute's tick.
clean()
LIMIT[0] = 2
_ok, p1 = external(9005)
e1 = w._hsw_ext.sid if w._hsw_ext else None
reset()
p1.done = True
counted_now = players()
rj()
r["g_ext_dead_uses"] = dict(now(), e1=e1, counted=counted_now,
                            marked="p1" in (w._hsw_stale or {}))
clean()
_ok, p1 = external(9005)
e1 = w._hsw_ext.sid if w._hsw_ext else None
reset()
p1.done = True
start(2)                                    # limit 1: room once the dead hold is gone
rj()
rj()
r["g_ext_dead_gate"] = dict(now(), e1=e1)
# ...and a film whose counts are not known: the dead hold ended before they
# are asked, so they never count it (limit 1).
clean()
_ok, p1 = external(9005)
e1 = w._hsw_ext.sid if w._hsw_ext else None
reset()
p1.done = True
w._hsw_counts = None
film()
rj()
rj()
r["g_ext_dead_direct"] = dict(now(), e1=e1)

# D6: an open whose answer never came opened its channel there all the same:
# the next answer of any kind - a film's hold - looks for it, not only counts.
clean()
LIMIT[0] = 2
OPENS_LATE[0] = True
start(1)
rj()
OPENS_LATE[0] = False
late = sorted(mine)
sweep_before = w._hsw_sweep
reset()
w._hsw_reach = None
w._hsw_counts = sw.Counts(time.monotonic(), (sw.SourceCount("p1", 1, 2, 0),))
w._hsw_stale = None
film()
rj()
drain()
rj()
r["g_sweep_answer"] = dict(now(), late=late, before=sweep_before, sweep=w._hsw_sweep)

# ...and an external player's hold answered: the same.
clean()
LIMIT[0] = 3
OPENS_LATE[0] = True
start(1)
rj()
OPENS_LATE[0] = False
late = sorted(mine)
reset()
w._hsw_reach = None
w._hsw_counts = sw.Counts(time.monotonic(), (sw.SourceCount("p1", 1, 3, 0),))
w._hsw_stale = None
ok, _p = external(9005)
drain()
rj()
r["g_sweep_hold"] = dict(now(), late=late, ok=ok, sweep=w._hsw_sweep)

# D8: a sweep ends only what this computer does not know of.
clean()
LIMIT[0] = 3
start(1)
rj()
known = w._hsw_cur.sid if w._hsw_cur else None
live["s_" + "c" * 20] = "ch9"
mine.add("s_" + "c" * 20)
reset()
w._hsw_sweep = True
w._hsw_sweep_soon()
rj()
r["g_sweep_known"] = dict(now(), known=known)

# D8: the player's channel a recording reads too is kept by the server when
# the player goes - counted still.
clean()
LIMIT[0] = 2
start(1)
rj()
tick_now()
cur = w._hsw_cur
real_dvr = getattr(player, "_dvr", None)
cur.dvr = types.SimpleNamespace(closed=False, recording=True, held=False)
player._dvr = cur.dvr
r["g_rec_reads"] = {"free": homes(free_player=True), "kept": homes()}
cur.dvr.recording = False
r["g_rec_reads"]["free_unread"] = homes(free_player=True)
player._dvr = real_dvr
cur.dvr = None

# D8: a recording waits quietly for the server's idle channels IDLE_WAIT_S at
# most - then it is held and said as any.
clean()
w._hsw_counts = sw.Counts(time.monotonic(), (sw.SourceCount("p1", 1, 1, 1),))
w._hsw_counts_tried = time.monotonic()
j = {"id": "g8", "status": "scheduled", "url": URL[5], "title": "Idle", "source": "p1",
     "start": time.time() - 1, "stop": time.time() + 600}
fresh = w._hsw_idle_wait(j)
j["_hsw_idle_since"] = time.monotonic() - hw.IDLE_WAIT_S - 1
past = w._hsw_idle_wait(j)
j["_hsw_idle_since"] = time.monotonic() + 60
ahead = w._hsw_idle_wait(j)
r["g_idle"] = {"fresh": fresh, "past": past, "ahead": ahead}

# D9: a reader that asks nothing while an end of this computer's own is on its
# way: it waits for that end, which asks as it lands.
clean()
import threading
w._hsw_counts = sw.Counts(time.monotonic(), (sw.SourceCount("p1", 1, 1, 0),))
time.sleep(0.01)
w._hsw_stale = {"p1": time.monotonic()}
w._hsw_ending = [threading.Event()]
quiet = w._hsw_quiet("p1")
r["g_quiet"] = {"quiet": quiet, "asked": w._hsw_counts_asked is not None,
                "calls": list(calls)}
w._hsw_ending = None

w._conn_ask = real_ask
print("RESULT" + json.dumps(r), flush=True)
os._exit(0)
"""


@pytest.fixture(scope="module")
def seen_g(tmp_path_factory):
    return _child(_WINDOW_G, tmp_path_factory)


URL2 = "http://192.0.2.1/live/u/p/2.ts"


def test_d2_a_cast_ends_the_player_s_channel_there_at_once(seen_g):
    got = seen_g["g_cast"]
    assert got["stopped_any"] is True and got["sid"]
    assert ["end", got["sid"], "at_once"] in got["calls"], "handed over: at once"
    assert got["live"] == [] and got["idle"] == 0, "no grace beside the cast's own connection"
    assert got["flag"] is False
    shared = seen_g["g_cast_shared"]
    assert ["end", shared["sid"], "at_once"] in shared["calls"]
    assert shared["live"] == ["ch1"], "the TV watches it still: the server keeps it"
    stop = seen_g["g_stop"]
    assert ["end", stop["sid"], "at_once"] in stop["calls"]
    assert stop["idle"] == 0 and stop["live"] == []


def test_d2_a_multiview_cell_ends_the_player_s_channel_there_at_once(seen_g):
    got = seen_g["g_mv"]
    assert got["asked"] == [] and len(got["cells"]) == 1
    assert ["end", got["sid"], "at_once"] in got["calls"]
    assert got["live"] == [] and got["idle"] == 0
    assert got["cells"][0]["url"] == URL2
    assert ["renew", got["sid"]] in got["calls"], "asked whether another device watches it"
    quiet = seen_g["g_hand_quiet"]
    assert ["end", quiet["sid"], "at_once"] in quiet["calls"] and quiet["cur"] is None
    assert quiet["live"] == [] and quiet["idle"] == 0


def test_d1_a_due_recording_stops_the_player_s_channel_through_the_server(seen_g):
    got = seen_g["g_rec"]
    assert got["asked"] == [_tr("rec_wins_title")], "the 30 s question, Record now"
    assert ["end", got["sid"], "at_once"] in got["calls"], "the player stopped, handed over"
    assert got["spawned"] and got["spawned"][0]["title"] == "News", "the recording opens"
    assert got["spawned"][0]["conns"] == 0, "its channel gone there before it opens"
    assert got["noted"] == []


def test_d7_a_cast_asks_whether_another_device_joined_the_player_s_channel(seen_g):
    got = seen_g["g_shared"]
    assert got["was"] is False and got["shared"] is True
    assert ["renew", got["sid"]] in got["calls"], "asked with the counts"
    assert got["ok"] is False and got["asked"] == ["conn_what_cast"], \
        "the TV keeps the connection: the cast is asked about"


def test_d3_a_hold_replaced_by_the_next_one_marks_the_counts(seen_g):
    got = seen_g["g_hold_then"]
    assert got["h1"] and got["h2"] and got["h1"] != got["h2"]
    assert got["mid"]["marked"], "the counts that counted the old hold asked again"
    assert got["mid"]["running"] == "" and got["mid"]["waiting"] == "connection", \
        "a running download runs on, a waiting one waits for them"
    assert got["running"] == "" and ["counts", 1] in got["calls"]
    ext = seen_g["g_ext"]
    assert ext["ok"] == [True, True] and ext["e1"] != ext["e2"]
    assert ext["mid"]["marked"] and ext["mid"]["running"] == ""


def test_d4_every_external_player_that_plays_is_counted(seen_g):
    got = seen_g["g_ext"]
    assert got["mid"]["players"] == ["player", "player"], "both external players counted"
    assert got["after"]["players"] == ["player", "player"] and got["after"]["conns"] == 1
    second = got["second"]
    assert second["players"] == ["player"] and second["ext"] == got["e2"]
    assert not any(c[0] == "end" for c in second["calls"]), "kept for the first, still playing"
    first = got["first"]
    assert first["players"] == [] and ["end", got["e2"]] in first["calls"]
    assert first["ext"] is None and first["marked"]


def test_d5_a_dead_external_player_s_hold_ends_before_anything_counts_it(seen_g):
    got = seen_g["g_ext_dead_uses"]
    assert got["counted"] == [] and ["end", got["e1"]] in got["calls"] and got["marked"]
    gate = seen_g["g_ext_dead_gate"]
    ends = [i for i, c in enumerate(gate["calls"]) if c == ["end", gate["e1"]]]
    opens = [i for i, c in enumerate(gate["calls"]) if c[0] == "open"]
    assert ends and opens and ends[0] < opens[0], "ended before the channel is asked for"
    assert gate["plays"] and gate["plays"][-1]["url"] == URL2 and gate["choices"] == 0
    direct = seen_g["g_ext_dead_direct"]
    ends = [i for i, c in enumerate(direct["calls"]) if c == ["end", direct["e1"]]]
    counts = [i for i, c in enumerate(direct["calls"]) if c[0] == "counts"]
    assert ends and counts and ends[0] < counts[0], "ended before the counts are asked"
    assert direct["choices"] == 0 and direct["plays"][-1]["url"].endswith("9001.mp4")


def test_d6_any_answer_looks_for_an_open_that_did_not_answer(seen_g):
    got = seen_g["g_sweep_answer"]
    late = got["late"]
    assert late and got["before"] is True
    assert ["own"] in got["calls"] and all(["end", s] in got["calls"] for s in late)
    assert not any(c[0] == "counts" for c in got["calls"]), "no counts were needed for it"
    assert got["sweep"] is False
    hold = seen_g["g_sweep_hold"]
    late = hold["late"]
    assert hold["ok"] is True and ["own"] in hold["calls"] and all(["end", s] in hold["calls"] for s in late)
    assert not any(c[0] == "counts" for c in hold["calls"])
    assert hold["sweep"] is False


def test_d8_the_surviving_mutants(seen_g):
    sweep = seen_g["g_sweep_known"]
    assert ["end", "s_" + "c" * 20] in sweep["calls"]
    assert ["end", sweep["known"]] not in sweep["calls"], "a session it knows of is kept"
    reads = seen_g["g_rec_reads"]
    assert reads["free"] == ["home"], "a recording reads it: the server keeps it"
    assert reads["free_unread"] == [] and reads["kept"] == ["home"]
    assert seen_g["g_idle"] == {"fresh": True, "past": False, "ahead": False}, \
        "a quiet wait IDLE_WAIT_S at most"


def test_d9_the_quiet_reader_asks_nothing_while_an_end_is_on_its_way(seen_g):
    got = seen_g["g_quiet"]
    assert got["quiet"] is True and got["asked"] is False and got["calls"] == []


# -- the eighth review's round: holds per source, the channel's word fresh -----------------

_WINDOW_H = _PRE + _SERVER + _G_HELPERS + r"""
import threading
real_renew = sw.renew


def cast_now(n=1):
    return w._conn_ok_cast(URL[n], "p1")


def watched_with_tv():
    # The player on channel 1 through the server, the tick's word on it a
    # while ago (nobody else then); the TV has joined it since.
    start(1)
    rj()
    tick_now()
    sid = w._hsw_cur.sid if w._hsw_cur else None
    w._hsw_cur.shared_at -= 10
    live[TV] = "ch1"
    reset()
    asked.clear()
    return sid


def settled():
    if gate[0] is not None:
        gate[0].set()
    wait_for(lambda: w._hsw_counts_asked is None, 3.0)
    time.sleep(0.2)
    drain()
    rj()
    gate[0] = None


def brief(**k):
    return dict(now(), asked=list(asked), shared=bool(w._hsw_cur and w._hsw_cur.shared), **k)


def told(n):
    w._hsw_external(f"http://192.0.2.1/movie/u/p/{n}.mp4", f"Ext {n}", "movie", n,
                    {"name": f"Ext {n}", "stream_id": n, "container_extension": "mp4"})
    rj()
    return w._hsw_ext_wait


def film_plan(n=9001):
    return hw._Plan("p1", "", str(n), "movie", f"http://192.0.2.1/movie/u/p/{n}.mp4",
                    f"Film {n}", False, False)


def counting_marks():
    marks = []
    real = w._hsw_mark_stale
    w._hsw_mark_stale = lambda s: (marks.append(s), real(s))[1]
    return marks


# M2: the player's channel counted as kept while the server's word on it was
# wanted fresh and not had - a cast on limit 1, the TV watching it too.
# (D) counts on their way that do not ask the channel: asked beside them.
clean()
sid = watched_with_tv()
gate[0] = threading.Event()
ev = threading.Event()
ev.look, ev.live = True, None
w._hsw_counts_asked = ev
w._hsw_counts_ask(paired, ev)
ok = cast_now()
r["m2_inflight"] = brief(sid=sid, ok=ok)
settled()
# (C) an ask that failed within the minute, or the server known not to answer.
clean()
sid = watched_with_tv()
w._hsw_counts_tried = time.monotonic() - 5
ok = cast_now()
r["m2_tried"] = brief(sid=sid, ok=ok)
settled()
clean()
sid = watched_with_tv()
w._hsw_reach_now().note(False)
ok = cast_now()
r["m2_down"] = brief(sid=sid, ok=ok)
w._hsw_reach_now().note(True)
settled()


# (C2) the counts answered, the channel's word not.
def renew_fails(p, s):
    calls.append(["renew", s])
    raise sl.LinkError(sl.UNREACHABLE)


clean()
sid = watched_with_tv()
sw.renew = renew_fails
ok = cast_now()
r["m2_renew_fails"] = brief(sid=sid, ok=ok)
settled()
sw.renew = real_renew
# (C3) an answer slower than COUNTS_NOW_S.
clean()
sid = watched_with_tv()
gate[0] = threading.Event()
t0 = time.monotonic()
ok = cast_now()
took = time.monotonic() - t0
r["m2_slow"] = brief(sid=sid, ok=ok, took=took)
settled()
r["m2_slow"]["after"] = bool(w._hsw_cur and w._hsw_cur.shared)

# L3: the word asked again both ways - the TV left since the tick: the cast
# needs no question; and a word a moment old taken as it is.
clean()
live[TV] = "ch1"
start(1)
rj()
tick_now()
sid = w._hsw_cur.sid if w._hsw_cur else None
was = bool(w._hsw_cur and w._hsw_cur.shared)
w._hsw_cur.shared_at -= 10
del live[TV]
reset()
asked.clear()
ok = cast_now()
r["l3_left"] = brief(sid=sid, ok=ok, was=was)
settled()
clean()
start(1)
rj()
tick_now()
sid = w._hsw_cur.sid if w._hsw_cur else None
reset()
asked.clear()
ok = cast_now()
r["l3_fresh"] = brief(sid=sid, ok=ok)
settled()
# ...but counts asked before the channel opened - another device's connection
# then, gone since - asked again for a cell that takes the player's place.
clean()
w.settings.setValue("mv_stop_docked", "true")
w._hsw_counts = sw.Counts(time.monotonic(), (sw.SourceCount("p1", 1, 1, 0),))
start(1)
rj()
sid = w._hsw_cur.sid if w._hsw_cur else None
reset()
asked.clear()
ok = w._conn_ok_multiview(None, URL[2], "p1")
r["l3_counts_before"] = brief(sid=sid, ok=ok)
settled()

# D7: a play being asked for: the channel it replaces is not asked about
# (counted as kept); a channel the player does not play: not asked either.
clean()
start(1)
rj()
tick_now()
sid = w._hsw_cur.sid if w._hsw_cur else None
w._hsw_cur.shared_at -= 10
reset()
asked.clear()
w._hsw_asking = 1
ok = cast_now()
r["d7_asking"] = brief(sid=sid, ok=ok, need=w._hsw_cur.shared_need > 0)
w._hsw_asking = 0
settled()
clean()
start(1)
rj()
tick_now()
sid = w._hsw_cur.sid if w._hsw_cur else None
w._hsw_cur.shared_at -= 10
reset()
w._hsw_owns_player = lambda: False
w._hsw_counts_now("p1", shared=True)
r["d7_not_owned"] = brief(sid=sid, need=w._hsw_cur.shared_need)
r["d1_on"] = {"not_owned": w._hsw_player_on("p1")}
del w._hsw_owns_player
settled()

# L1: an external player that ended has its hold ended before the counts are
# asked for the first cast or cell (limit 1, counts older than a minute) -
# the end sent off the window's thread as the app sends it.
queued = w._hsw_job


def threaded(work, done, failed):
    def run():
        try:
            got = work()
        except Exception as e:  # noqa: BLE001
            jobs.append((lambda e=e: (_ for _ in ()).throw(e), done, failed))
        else:
            jobs.append((lambda got=got: got, done, failed))
    threading.Thread(target=run, daemon=True).start()


for label, how in (("l1_cast", "cast"), ("l1_cell", "cell")):
    clean()
    _ok, pe = external(9005)
    tick_now()
    e1 = w._hsw_ext.sid if w._hsw_ext else None
    w._hsw_counts = sw.Counts(time.monotonic() - 90, w._hsw_counts.sources)
    reset()
    asked.clear()
    pe.done = True
    w._hsw_job = threaded
    ok = cast_now(2) if how == "cast" else w._conn_ok_multiview(None, URL[2], "p1")
    w._hsw_job = queued
    r[label] = brief(e1=e1, ok=ok)
    settled()

# L2: the TV joins the player's channel during a recording's countdown (limit
# 1): the server's word asked as what plays would stop - the player plays on,
# the recording held and said.
clean()
GRACE[0] = True
noted, spawned = [], []
real_note, real_spawn = w._rec_note_held, w.rec._spawn
w._rec_note_held = lambda j: noted.append(j.get("title"))
w._show_action_toast = lambda *a, **k: None
w.rec._spawn = lambda j: spawned.append(j.get("title"))
start(1)
rj()
tick_now()
sid = w._hsw_cur.sid if w._hsw_cur else None
reset()
real_win_ask = w._rec_win_ask


def joined_meanwhile(job_id):
    live[TV] = "ch1"
    w._hsw_cur.shared_at -= 10
    real_win_ask(job_id)


w._rec_win_ask = joined_meanwhile
answer[0] = 0                               # Record now
job = w.rec.add_job(URL[5], "News", time.time() - 1, time.time() + 600, extra={"source": "p1"})
until = time.monotonic() + 6.0
while not noted and not spawned and time.monotonic() < until:
    w.rec.tick()
    drain()
    rj()
    time.sleep(0.05)
r["l2_rec"] = brief(sid=sid, noted=list(noted), spawned=list(spawned),
                    playing=bool(player.current_url), q=[c["title"] for c in said["choice"]])
del w._rec_win_ask
w._rec_note_held, w.rec._spawn = real_note, real_spawn
for j in list(w.rec.jobs):
    w.rec.jobs.remove(j)

# L5 + D1: a channel another device watches too is never stopped for a
# recording - the server keeps it; one nobody else watches is, on its account.
clean()
live[TV] = "ch1"
start(1)
rj()
tick_now()
sid = w._hsw_cur.sid if w._hsw_cur else None
reset()
on = w._hsw_player_on("p1")
w._rec_make_way({"id": "l5", "status": "scheduled", "url": URL[5], "title": "News",
                 "source": "p1"})
rj()
r["l5_shared"] = brief(sid=sid, on=on, playing=bool(player.current_url))
clean()
start(1)
rj()
tick_now()
r["d1_on"].update({"p1": w._hsw_player_on("p1"), "other": w._hsw_player_on("p9")})

# D3: a hold whose answer came after Stop, and one after another play: the
# counts asked again, the hold ended there.
clean()
marks = counting_marks()
w._hsw_hold_soon(film_plan())
w._hsw_direct = None                        # Stop came before its answer
rj()
r["d3_notmine"] = {"marks": list(marks), "calls": list(calls), "live": sorted(live.values())}
del w._hsw_mark_stale
clean()
marks = counting_marks()
went = []
w._hsw_hold_then(film_plan(), lambda: went.append(1))
w._hsw_gen += 1                             # another play came before its answer
rj()
r["d3_then_stamp"] = {"marks": list(marks), "went": went, "calls": list(calls),
                      "live": sorted(live.values())}
del w._hsw_mark_stale

# D4: the second external player never started, the first plays on: the hold
# kept for the first.
clean()
LIMIT[0] = 2
_ok, pa = external(9005)
tick_now()
ea = w._hsw_ext.sid if w._hsw_ext else None
told(9006)
eb = w._hsw_ext.sid if w._hsw_ext else None
reset()
w._external_launched(None)
rj()
r["d4_none"] = {"ea": ea, "eb": eb, "calls": list(calls), "players": players(),
                "ext": w._hsw_ext.sid if w._hsw_ext else None,
                "first": w._hsw_ext is not None and w._hsw_ext.key == "9005"}

# D4: a player whose launch is told once a later one's hold took its place:
# its process kept - or none started: no longer counted.
for label, started in (("d4_others_proc", True), ("d4_others_none", False)):
    clean()
    LIMIT[0] = 3
    first = told(9005)
    second = told(9006)
    w._hsw_ext_wait = first
    pa = Proc()
    w._external_launched(pa if started else None)
    w._hsw_ext_wait = second
    w._external_launched(Proc())
    before = players()
    pa.done = True
    r[label] = {"before": before, "after": players(),
                "others": len(w._hsw_ext_others or [])}

# D6: counts that came look for an open whose answer did not come.
clean()
LIMIT[0] = 2
OPENS_LATE[0] = True
start(1)
rj()
OPENS_LATE[0] = False
late = sorted(mine)
reset()
w._hsw_counts_in(sw.Counts(time.monotonic(), (sw.SourceCount("p1", 1, 2, 0),)))
drain()
rj()
r["d6_counts_in"] = {"late": late, "calls": list(calls), "sweep": w._hsw_sweep}

# D5: the external players settled on the window's thread alone.
clean()
LIMIT[0] = 2
_ok, pe = external(9005)
tick_now()
e1 = w._hsw_ext.sid if w._hsw_ext else None
reset()
pe.done = True
t = threading.Thread(target=w._hsw_ext_settle)
t.start()
t.join()
thread = {"ext": w._hsw_ext is not None, "jobs": len(jobs)}
w._hsw_ext_settle()
rj()
r["d5_thread"] = {"e1": e1, "thread": thread, "calls": list(calls), "ext": w._hsw_ext is not None}

# M1: two served sources - an external player of p2, then one of p1; the p1
# one quits: p2's hold stays its own, nothing handed across.
clean()
LIMIT[0] = 2
LIMITS["p2"] = 2
SERVED[:] = ["p1", "p2"]
w._conn_source = lambda: "p2"
okA, pA = external(9005)
tick_now()
eA = w._hsw_ext.sid if w._hsw_ext else None
w._conn_source = lambda: "p1"
okB, pB = external(9006)
tick_now()
eB = w._hsw_ext.sid if w._hsw_ext else None
both = {"p1": conns_of("p1"), "p2": conns_of("p2"), "players": players(), "calls": list(calls)}
reset()
pB.done = True
rj()
tick_now()
gone = {"p1": conns_of("p1"), "p2": conns_of("p2"), "players": players(), "calls": list(calls),
        "ext": [w._hsw_ext.source, w._hsw_ext.sid] if w._hsw_ext else None}
reset()
pA.done = True
players()
rj()
r["m1_ext"] = {"ok": [okA, okB], "eA": eA, "eB": eB, "both": both, "gone": gone,
               "last": {"calls": list(calls), "ext": w._hsw_ext is not None,
                        "live": sorted(live.values())}}
# ...and the player's own hold for a film of p2, then a film of p1: the first
# ended there (the server would keep it beside the second).
clean()
LIMIT[0] = 2
LIMITS["p2"] = 2
SERVED[:] = ["p1", "p2"]
w._conn_source = lambda: "p2"
film()
rj()
tick_now()
h2 = w._hsw_direct.sid if w._hsw_direct else None
w._conn_source = lambda: "p1"
reset()
film(9002)
rj()
r["m1_direct"] = {"h2": h2, "calls": list(calls), "live": sorted(live.values()),
                  "direct": [w._hsw_direct.source, w._hsw_direct.sid] if w._hsw_direct else None}

# ...and the player's own hold of p2 when one of p1 is told after a question,
# or that tell fails: the old one ended either way.
def two_sources():
    clean()
    LIMIT[0] = 2
    LIMITS["p2"] = 2
    SERVED[:] = ["p1", "p2"]
    old = m_hold(paired, "p2")
    w._hsw_direct = hw._Direct(old, "p2", time.monotonic(), key="9100")
    reset()
    return old


def refused(*a, **k):
    raise RuntimeError("not told")


old = two_sources()
w._hsw_hold_soon(film_plan())
rj()
r["m1_soon"] = {"old": old, "calls": list(calls), "live": sorted(live.values()),
                "direct": [w._hsw_direct.source, bool(w._hsw_direct.sid)] if w._hsw_direct else None}
old = two_sources()
real_hold = sw.hold_direct
sw.hold_direct = refused
went = []
w._hsw_hold_then(film_plan(), lambda: went.append(1))
rj()
sw.hold_direct = real_hold
r["m1_then_failed"] = {"old": old, "calls": list(calls), "went": went,
                       "direct": [w._hsw_direct.source, w._hsw_direct.sid] if w._hsw_direct else None}

# D4: the newest external player's tell failed: the tick hands it the hold
# an older one of its source still has there - renewed, nothing told anew.
clean()
LIMIT[0] = 2
_ok, pa = external(9005)
tick_now()
ea = w._hsw_ext.sid if w._hsw_ext else None
sw.hold_direct = refused
_ok, pb = external(9006)
sw.hold_direct = real_hold
mid = {"b": w._hsw_ext.sid if w._hsw_ext else None,
       "others": [o.sid for o in (w._hsw_ext_others or [])]}
reset()
tick_now()
r["ext_hand"] = {"ea": ea, "mid": mid, "calls": list(calls), "players": players(),
                 "b": w._hsw_ext.sid if w._hsw_ext else None,
                 "others": [o.sid for o in (w._hsw_ext_others or [])]}

# L4: no embedded player: the playback path opens nothing and tells nothing;
# windows of their own are counted as D4 counts them (limit 2).
clean()
LIMIT[0] = 2
keep = w.player
w.__dict__["player"] = None
try:
    w._start_playback(FILM_URL, "Film 9001", None, 9001, "movie", item=dict(FILM))
    rj()
    w._external_launched(Proc())
    w._start_playback("http://192.0.2.1/movie/u/p/9002.mp4", "Film 9002", None, 9002, "movie",
                      item={"name": "Film 9002", "stream_id": 9002, "container_extension": "mp4"})
    rj()
    w._external_launched(Proc())
    tick_now()
    j = {"id": "l4", "status": "scheduled", "url": URL[5], "title": "News", "source": "p1",
         "start": time.time() - 1, "stop": time.time() + 600}
    r["l4_path"] = {"launched": list(launched), "uses": sorted(u.kind for u in w._conn_uses()),
                    "held": w._rec_held_why(j) is not None, "direct": w._hsw_direct is not None,
                    "calls": list(calls), "live": sorted(live.values())}
    clean()
    LIMIT[0] = 2
    w.__dict__["player"] = None
    external(9005)
    external(9006)
    tick_now()
    r["l4_external"] = {"uses": sorted(u.kind for u in w._conn_uses()),
                        "held": w._rec_held_why(j) is not None, "direct": w._hsw_direct is not None,
                        "live": sorted(live.values())}
finally:
    w.__dict__["player"] = keep

# The window closes: every external player's hold ended there, the older
# ones' too (of another source), none kept.
clean()
LIMIT[0] = 3
LIMITS["p2"] = 2
SERVED[:] = ["p1", "p2"]
w._conn_source = lambda: "p2"
_ok, pa = external(9005)
ea = w._hsw_ext.sid if w._hsw_ext else None
w._conn_source = lambda: "p1"
_ok, pb = external(9006)
eb = w._hsw_ext.sid if w._hsw_ext else None
ended = []
real_end_all = hw._end_all
hw._end_all = lambda p, sids: ended.extend(sids)
others = len(w._hsw_ext_others or [])
w._hsw_close()
wait_for(lambda: ended, 3.0)
hw._end_all = real_end_all
r["x_close"] = {"ea": ea, "eb": eb, "ended": sorted(ended), "others": others,
                "after": w._hsw_ext_others is None and w._hsw_ext is None}

w._conn_ask = real_ask
print("RESULT" + json.dumps(r), flush=True)
os._exit(0)
"""


@pytest.fixture(scope="module")
def seen_h(tmp_path_factory):
    return _child(_WINDOW_H, tmp_path_factory)


def _ends(got, sid):
    return [c for c in got["calls"] if c[:2] == ["end", sid]]


@pytest.mark.parametrize("case", ["m2_inflight", "m2_tried", "m2_down", "m2_renew_fails",
                                  "m2_slow"])
def test_m2_the_player_s_channel_is_kept_unless_the_server_said_so_just_now(seen_h, case):
    got = seen_h[case]
    assert got["ok"] is False and got["asked"] == ["conn_what_cast"], \
        "the TV watches it too: the cast is asked about, never a second connection unasked"
    if case in ("m2_inflight", "m2_renew_fails"):
        assert ["renew", got["sid"]] in got["calls"], "the channel asked about beside the counts"
    if case in ("m2_tried", "m2_down"):
        assert ["renew", got["sid"]] not in got["calls"], "a server that did not answer: not asked"
    if case == "m2_slow":
        assert got["took"] < 1.5 and got["after"] is True


def test_l3_the_channel_s_word_is_asked_again_both_ways_unless_it_is_fresh(seen_h):
    left = seen_h["l3_left"]
    assert left["was"] is True and ["renew", left["sid"]] in left["calls"]
    assert left["shared"] is False and left["ok"] is True and left["asked"] == [], \
        "the TV left since: the player's channel goes with the cast - nothing to ask"
    fresh = seen_h["l3_fresh"]
    assert ["renew", fresh["sid"]] not in fresh["calls"], "a word a moment old: no round trip"
    assert fresh["ok"] is True and fresh["asked"] == []
    before = seen_h["l3_counts_before"]
    assert ["renew", before["sid"]] not in before["calls"] and ["counts", 1] in before["calls"], \
        "counts from before the channel opened asked again - its word is fresh"
    assert before["ok"] is True and before["asked"] == []


def test_d7_the_word_is_not_asked_for_a_channel_being_replaced_or_not_played(seen_h):
    asking = seen_h["d7_asking"]
    assert ["renew", asking["sid"]] not in asking["calls"], "the play asked for decides"
    assert asking["need"] is True and asking["ok"] is False, "not had: counted as kept"
    owned = seen_h["d7_not_owned"]
    assert ["renew", owned["sid"]] not in owned["calls"] and owned["need"] == 0.0


def test_l1_a_dead_external_player_s_hold_ends_before_the_counts_are_asked(seen_h):
    for case in ("l1_cast", "l1_cell"):
        got = seen_h[case]
        ends = [i for i, c in enumerate(got["calls"]) if c == ["end", got["e1"]]]
        counts = [i for i, c in enumerate(got["calls"]) if c[0] == "counts"]
        assert ends and counts and ends[0] < counts[0], case
        assert got["ok"] is True and got["asked"] == [], case


def test_l2_a_recording_asks_the_channel_s_word_before_it_stops_what_plays(seen_h):
    got = seen_h["l2_rec"]
    assert got["q"] == [_tr("rec_wins_title")]
    assert ["renew", got["sid"]] in got["calls"], "the server's word asked at the stop"
    assert got["playing"] is True and not _ends(got, got["sid"]), "the player plays on"
    assert got["spawned"] == [] and got["noted"] == ["News"], "held and said as before"


def test_l5_a_shared_channel_s_player_is_never_stopped_for_a_recording(seen_h):
    got = seen_h["l5_shared"]
    assert got["shared"] is True and got["on"] is False
    assert got["playing"] is True and not _ends(got, got["sid"])
    on = seen_h["d1_on"]
    assert on == {"p1": True, "other": False, "not_owned": False}


def test_d3_a_hold_answered_too_late_is_ended_and_the_counts_marked(seen_h):
    for case in ("d3_notmine", "d3_then_stamp"):
        got = seen_h[case]
        assert got["marks"] == ["p1"], case
        held = [c[1] for c in got["calls"] if c[0] == "end"]
        assert held and got["live"] == [], case
    assert seen_h["d3_then_stamp"]["went"] == []


def test_d4_launches_told_late_or_not_at_all(seen_h):
    got = seen_h["d4_none"]
    assert got["eb"] and got["ea"] != got["eb"]
    assert not any(c[0] == "end" for c in got["calls"]), "kept for the first, still playing"
    assert got["ext"] == got["eb"] and got["first"] and got["players"] == ["player"]
    proc = seen_h["d4_others_proc"]
    assert proc["before"] == ["player", "player"] and proc["after"] == ["player"]
    none = seen_h["d4_others_none"]
    assert none["before"] == ["player"] and none["others"] == 0


def test_d6_counts_that_came_look_for_an_open_that_did_not_answer(seen_h):
    got = seen_h["d6_counts_in"]
    late = got["late"]
    assert ["own"] in got["calls"] and all(["end", s] in got["calls"] for s in late) and got["sweep"] is False


def test_d5_the_external_players_are_settled_on_the_window_s_thread_alone(seen_h):
    got = seen_h["d5_thread"]
    assert got["thread"] == {"ext": True, "jobs": 0}
    assert ["end", got["e1"]] in got["calls"] and got["ext"] is False


def test_m1_an_external_player_s_hold_is_never_handed_to_another_source(seen_h):
    got = seen_h["m1_ext"]
    assert got["ok"] == [True, True] and got["eA"] and got["eB"] and got["eA"] != got["eB"]
    both = got["both"]
    assert both["p1"] == 1 and both["p2"] == 1, "one hold per source there"
    assert both["players"] == ["player", "player"]
    assert not any(c[:2] == ["end", got["eA"]] for c in both["calls"])
    gone = got["gone"]
    assert ["end", got["eB"]] in gone["calls"], "p1's player quit: its hold ended"
    assert not any(c[:2] == ["end", got["eA"]] for c in gone["calls"])
    assert gone["ext"] == ["p2", got["eA"]] and gone["players"] == ["player"]
    assert gone["p1"] == 0 and gone["p2"] == 1
    last = got["last"]
    assert ["end", got["eA"]] in last["calls"] and last["ext"] is False and last["live"] == []
    direct = seen_h["m1_direct"]
    assert direct["h2"] and ["end", direct["h2"]] in direct["calls"], \
        "the film of p2 is over: its hold ended, not left beside the next"
    assert direct["direct"] and direct["direct"][0] == "p1" and len(direct["live"]) == 1


def test_m1_the_player_s_own_hold_of_another_source_ends_with_its_play(seen_h):
    soon = seen_h["m1_soon"]
    assert ["end", soon["old"]] in soon["calls"] and soon["old"] not in str(soon["live"])
    assert soon["direct"] == ["p1", True] and len(soon["live"]) == 1
    failed = seen_h["m1_then_failed"]
    assert ["end", failed["old"]] in failed["calls"] and failed["went"] == [1]
    assert failed["direct"] == ["p1", ""], "kept untold: the tick tells it"


def test_d4_an_untold_player_takes_on_its_source_s_hold_there(seen_h):
    got = seen_h["ext_hand"]
    assert got["mid"] == {"b": "", "others": [got["ea"]]}
    assert ["renew", got["ea"]] in got["calls"]
    assert not any(c[0] == "hold" for c in got["calls"]), "nothing told anew"
    assert got["b"] == got["ea"] and got["others"] == [""]
    assert got["players"] == ["player", "player"]


def test_l4_without_a_player_nothing_is_told_and_every_window_is_counted(seen_h):
    path = seen_h["l4_path"]
    assert path["launched"] == [] and path["direct"] is False
    assert path["uses"] == [] and not [c for c in path["calls"] if c[0] == "hold"]
    ext = seen_h["l4_external"]
    assert ext["uses"] == ["player", "player"] and ext["held"] is True and ext["direct"] is False


def test_the_window_closing_ends_every_external_player_s_hold(seen_h):
    got = seen_h["x_close"]
    assert got["others"] == 1 and got["after"] is True
    assert got["ended"] == sorted([got["ea"], got["eb"]])


_WINDOW_I = _PRE + _SERVER + _G_HELPERS + r"""
real_counts, real_renew, real_hold = sw.counts, sw.renew, sw.hold_direct
noted, spawned = [], []
real_note, real_spawn = w._rec_note_held, w.rec._spawn
w._rec_note_held = lambda j: noted.append(j.get("title"))
w._show_action_toast = lambda *a, **k: None
w.rec._spawn = lambda j: spawned.append(j.get("title"))


def settle():
    time.sleep(0.2)
    wait_for(lambda: w._hsw_counts_asked is None, 3.0)
    drain()
    rj()
    drain()


def slow(p):
    time.sleep(0.6)
    return real_counts(p)


def rec_job():
    w.rec.add_job(URL[5], "News", time.time() - 1, time.time() + 600, extra={"source": "p1"})
    return w.rec.jobs[-1]


def loop(secs, stop=lambda: False, tick=True):
    t0 = time.monotonic()
    while time.monotonic() - t0 < secs and not stop():
        if tick:
            w.rec.tick()
        drain()
        rj()
        time.sleep(0.05)
    return round(time.monotonic() - t0, 1)


def clear_jobs():
    for k in list(w.rec.jobs):
        w.rec.jobs.remove(k)
    noted.clear()
    spawned.clear()


# D-M3: counts held AGE s old say room; the TV opened channel 5 since; the
# server answers in 0.6 s, past the 0.4 s wait. Older than a minute they are
# not known: every question that asks the counts is asked.
JOB = types.SimpleNamespace(state="queued", source="p1", id="dl1")
for age in (30, 100):
    for what in ("cast", "mv", "set", "ext", "test", "buffer", "dl", "rec"):
        clean()
        asked.clear()
        LIMIT[0] = 3 if what in ("set", "buffer") else 1     # room for both by the count
        w._hsw_counts = sw.Counts(time.monotonic() - age, (sw.SourceCount("p1", 0, LIMIT[0], 0),))
        live[TV] = "ch5"
        sw.counts = slow
        if what == "cast":
            ok = w._conn_ok_cast(URL[1], "p1")
        elif what == "mv":
            ok = w._conn_ok_multiview(None, URL[1], "p1")
        elif what == "set":
            ok = w._conn_ok_set([0, 1]) == set()
        elif what == "ext":
            ok = w._hsw_external("http://192.0.2.1/movie/u/p/9005.mp4", "Ext", "movie", 9005,
                                 {"name": "Ext", "stream_id": 9005, "container_extension": "mp4"})
        elif what == "test":
            ok = w._conn_ok_test("p1")
        elif what == "buffer":
            ok = w._conn_ok_cast_buffer(URL[1], "p1")
        elif what == "dl":
            ok = w._dl_ask_room([JOB])
        else:
            why = w._rec_held_why({"id": "m3", "status": "scheduled", "url": URL[2],
                                   "source": "p1"}, wait=True)
            ok = why is None or not why[2]
        sw.counts = real_counts
        r[f"m3_{what}_{age}"] = {"ok": ok, "asked": list(asked),
                                 "choices": [c["body"] for c in said["choice"]]}
        settle()
# ...an ordinary evening: old counts, the server answering at once, nobody
# else - nothing asked; and a server known not to answer: what is held decides
# as for a film.
for label in ("m3_answers", "m3_down"):
    clean()
    asked.clear()
    w._hsw_counts = sw.Counts(time.monotonic() - 100, (sw.SourceCount("p1", 0, 1, 0),))
    if label == "m3_down":
        w._hsw_reach_now().note(False)
    ok = w._conn_ok_cast(URL[1], "p1")
    r[label] = {"ok": ok, "asked": list(asked), "calls": [c[0] for c in calls]}
    settle()

# D-M2: an address opened by hand, without libmpv and with a core that fails:
# no source's - nothing told to the server, nothing else started.
ADDR = "http://203.0.113.9:8080/live/x.ts"
clean()
keep = w.player
w.__dict__["player"] = None
try:
    w._start_playback(ADDR, ADDR, None, None, "live", item=None, own_buffer=False)
    rj()
    r["m2_no_libmpv"] = {"launched": list(launched), "holds": [c for c in calls if c[0] == "hold"],
                         "wait": w._hsw_ext_wait is not None}
finally:
    w.__dict__["player"] = keep
clean()
core_fails[0] = True
w._start_playback(ADDR, ADDR, None, None, "live", item=None, own_buffer=False)
core_fails[0] = False
rj()
r["m2_core_fails"] = {"launched": list(launched), "holds": [c for c in calls if c[0] == "hold"],
                      "wait": w._hsw_ext_wait is not None}

# D-M1: a cast of another source on the same account while the player reads
# channel 1 of p1 through the server: the channel's word asked all the same.
clean()
asked.clear()
start(1)
rj()
tick_now()
w._hsw_cur.shared_at -= 10
reset()
need0 = w._hsw_cur.shared_need
w._conn_ok_cast(URL[1], "p2")
settle()
r["m1_other_source"] = {"calls": list(calls), "sid": w._hsw_cur.sid if w._hsw_cur else None,
                        "need": (w._hsw_cur.shared_need > need0) if w._hsw_cur else None}

# D-L6: the tick's word stamped as it was asked, not as it came; a word asked
# before a question needed it never stands for it (``_hsw_shared_now``).
clean()
start(1)
rj()
w._hsw_cur.shared_at -= 10
sw.renew = lambda p, sid: (time.sleep(0.3), real_renew(p, sid))[1]
t0 = time.monotonic()
tick_now()
landed = time.monotonic()
sw.renew = real_renew
cur = w._hsw_cur
r["l6_stamp"] = {"at": cur.shared_at - t0, "landed": landed - t0}
reset()
w._conn_ok_cast(URL[1], "p1")
r["l6_fresh"] = {"renews": [c for c in calls if c[0] == "renew"], "asked": list(asked)}
settle()
cur.shared_need = cur.shared_at + 0.01
r["l6_before_need"] = {"fresh": w._hsw_shared_now("p1")}
settle()
# ...a question's own ask of the word stamped as it was asked too.
clean()
start(1)
rj()
tick_now()
w._hsw_cur.shared_at -= 10
reset()
sw.renew = lambda p, sid: (time.sleep(0.3), real_renew(p, sid))[1]
t0 = time.monotonic()
ok = w._conn_ok_cast(URL[1], "p1")
landed = time.monotonic()
sw.renew = real_renew
cur = w._hsw_cur
r["l6_ask"] = {"ok": ok, "at": cur.shared_at - t0, "landed": landed - t0,
               "renews": len([c for c in calls if c[0] == "renew"])}
settle()
# ...and the channel the server let go of, asked for again: its word fresh.
clean()
start(1)
rj()
tick_now()
del live[w._hsw_cur.sid]
t0 = time.monotonic()
tick_now()
cur = w._hsw_cur
reset()
w._conn_ok_cast(URL[1], "p1")
r["l6_lost"] = {"at": (cur.shared_at - t0) if cur else None,
                "renews": [c for c in calls if c[0] == "renew"]}
settle()

# D-L4: the server let go of this computer's session (the word never comes),
# the counts answer at once: a recording due asks a few times, never a storm.
clean()
clear_jobs()
start(1)
rj()
tick_now()
reset()
w._hsw_cur.shared_at -= 10
n = {"renew": 0, "counts": 0}


def gone(p, sid):
    n["renew"] += 1
    return False


def cnt(p):
    n["counts"] += 1
    return real_counts(p)


sw.renew, sw.counts = gone, cnt
answer[0] = 0
j = rec_job()
t0 = time.monotonic()
last = 0.0
while time.monotonic() - t0 < 4.0 and not (noted or spawned):
    if time.monotonic() - last >= 1.0:
        last = time.monotonic()
        w.rec.tick()
    app.processEvents()
    rj()
    time.sleep(0.002)
sw.renew, sw.counts = real_renew, real_counts
r["l4_storm"] = dict(n, noted=list(noted))
clear_jobs()

# D-L5: the word never comes - held and said once, never for good: once it
# comes (nobody else watches) the recording stops what plays and records.
clean()
start(1)
rj()
tick_now()
reset()
w._hsw_cur.shared_at -= 10
sw.renew = lambda p, sid: (_ for _ in ()).throw(sl.LinkError(sl.UNREACHABLE))
answer[0] = 0
j = rec_job()
took = loop(8, lambda: noted or spawned)
first = {"noted": list(noted), "spawned": list(spawned), "over": bool(j.get("_win_over")),
         "took": took}
sw.renew = real_renew
noted.clear()
loop(6, lambda: spawned)
r["l5_word_late"] = dict(first, later={"spawned": list(spawned), "noted": list(noted),
                                       "playing": bool(player.current_url)})
clear_jobs()
# ...a slow word (3 s in all) waited for quietly, nothing said - and the word's
# arrival looks at the recorder by itself (no tick of the person's or the
# recorder's own timer meanwhile).
clean()
start(1)
rj()
tick_now()
reset()
w._hsw_cur.shared_at -= 10
sw.counts = lambda p: (time.sleep(1.5), real_counts(p))[1]
sw.renew = lambda p, sid: (time.sleep(1.5), real_renew(p, sid))[1]
answer[0] = 0
w.rec._timer.stop()
j = rec_job()
loop(3, lambda: "_win_shared_at" in j or spawned)
started = "_win_shared_at" in j
loop(5, lambda: bool(spawned), tick=False)
w.rec._timer.start()
sw.counts, sw.renew = real_counts, real_renew
r["l5_slow"] = {"noted": list(noted), "spawned": list(spawned), "started": started}
clear_jobs()
# ...a quick word asked as Record now is answered, back before the recorder
# ticks again: its own arrival looks at the recorder (``_hsw_shared_now``).
clean()
start(1)
rj()
tick_now()
reset()
w.rec._timer.stop()
answer[0] = 0
j = rec_job()                           # its countdown begins, its question not yet asked
w._hsw_cur.shared_at -= 10
sw.renew = lambda p, sid: (time.sleep(0.3), real_renew(p, sid))[1]
loop(1, lambda: "_win_shared_at" in j or spawned)
started = "_win_shared_at" in j and not spawned
loop(3, lambda: bool(spawned), tick=False)
w.rec._timer.start()
sw.renew = real_renew
r["l5_quick"] = {"started": started, "noted": list(noted), "spawned": list(spawned)}
clear_jobs()

# D-L7: limit 2. mpv A plays a film of p1 (told); B of p1 never starts while
# its hold is on its way - that hold replaced A's there: A's from then on.
clean()
LIMIT[0] = 2
_ok, pa = external(9005)
tick_now()
reset()
w._hsw_external("http://192.0.2.1/movie/u/p/9006.mp4", "Ext 9006", "movie", 9006,
                {"name": "Ext 9006", "stream_id": 9006, "container_extension": "mp4"})
w._external_launched(None)
rj()
drain()
rj()
r["l7_never_started"] = {"live": sorted(v[:4] for v in live.values()),
                         "a": w._hsw_ext.sid if w._hsw_ext else None,
                         "ends": [c for c in calls if c[0] == "end"]}
# ...and B, told by the tick again, ends while that tick is on its way.
clean()
LIMIT[0] = 3
_ok, pa = external(9005)
_ok, pb = external(9006)
tick_now()
for k in [k for k, v in live.items() if v.startswith("ext:")]:
    del live[k]
reset()


def hold_and_die(*a, **k):
    pb.done = True
    return real_hold(*a, **k)


sw.hold_direct = hold_and_die
tick_now()
sw.hold_direct = real_hold
rj()
r["l7_tick"] = {"live": sorted(v[:4] for v in live.values()),
                "ends": [c for c in calls if c[0] == "end"]}
pa.done = pb.done = True

# D-L8: the core fails on a film of p1 - its direct hold ends with it.
for lim in (1, 2):
    clean()
    LIMIT[0] = lim
    real_launch = mw.launch_window
    mw.launch_window = lambda *a, **k: (launched.append(a[0]), w._external_launched(Proc()))
    core_fails[0] = True
    film()
    rj()
    settle()
    core_fails[0] = False
    mw.launch_window = real_launch
    tick_now()
    r[f"l8_core_fails_{lim}"] = {"direct": w._hsw_direct is not None,
                                 "live": sorted(v[:4] for v in live.values()),
                                 "launched": list(launched)}

# The settle hands a hold on only to a player of its own source; the
# external holds counted are each source's own.
clean()
LIMIT[0] = 3
SERVED[:] = ["p1", "p2"]
_ok, pa = external(9005)
tick_now()
w._conn_source = lambda: "p2"
sw.hold_direct = lambda *a, **k: (_ for _ in ()).throw(sl.LinkError(sl.UNREACHABLE))
_ok, pb = external(9006)
rj()
sw.hold_direct = real_hold
w._conn_source = lambda: "p1"
held = {"p1": w._hsw_ext_held("p1"), "p2": w._hsw_ext_held("p2")}
sid_a = next((x.sid for x in [w._hsw_ext, *(w._hsw_ext_others or [])]
              if x is not None and x.source == "p1"), "")
reset()
pa.done = True
w._hsw_ext_settle()
rj()
r["m1_heir"] = {"held": held, "sid_a": sid_a, "ends": [c for c in calls if c[0] == "end"],
                "p2_sid": next((x.sid for x in [w._hsw_ext, *(w._hsw_ext_others or [])]
                                if x is not None and x.source == "p2"), None)}
pb.done = True

# Two asks of the counts at once: the one already on its way waited for
# beside the channel's word - the counts it brings decide.
clean()
asked.clear()
start(1)
rj()
tick_now()
reset()
w._hsw_counts = sw.Counts(time.monotonic() - 100, (sw.SourceCount("p1", 0, 1, 0),))
w._hsw_cur.shared_at -= 10
live[TV] = "ch5"
sw.counts = lambda p: (time.sleep(0.2), real_counts(p))[1]
w._hsw_counts_tried = -1e9
w._hsw_counts_now("p1", wait=False, look=True)
ok = w._conn_ok_cast(URL[1], "p1")
sw.counts = real_counts
r["m2l_beside"] = {"ok": ok, "asked": list(asked)}
settle()

# An external player of this computer's that plays is counted in the
# question's words - counts asked before its hold do not count it yet.
clean()
_ok, pa = external(9005)
w._hsw_counts = sw.Counts(time.monotonic() - 1, (sw.SourceCount("p1", 0, 1, 0),))
reset()
film()
rj()
r["ask_ext"] = {"bodies": [c["body"] for c in said["choice"]]}
pa.done = True

# Something raises in the playback path where there is no player: nothing was
# told of the play, so no hold is left for its four hours.
clean()
keep = w.player
w.__dict__["player"] = None
real_leave = w._play_leave
w._play_leave = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
raised = False
try:
    try:
        film()
    except RuntimeError:
        raised = True
    rj()
    r["raise_ext"] = {"raised": raised, "ext": w._hsw_ext is not None,
                      "calls": [c[0] for c in calls], "launched": list(launched)}
finally:
    w._play_leave = real_leave
    w.__dict__["player"] = keep

w._rec_note_held, w.rec._spawn = real_note, real_spawn
w._conn_ask = real_ask
print("RESULT" + json.dumps(r, default=str), flush=True)
os._exit(0)
"""


@pytest.fixture(scope="module")
def seen_i(tmp_path_factory):
    return _child(_WINDOW_I, tmp_path_factory)


QUESTIONS = ("cast", "mv", "set", "ext", "test", "buffer", "dl", "rec")


@pytest.mark.parametrize("what", QUESTIONS)
def test_d_m3_counts_older_than_a_minute_not_had_in_time_are_asked_about(seen_i, what):
    old = seen_i[f"m3_{what}_100"]
    assert old["ok"] is False, "not known: the person is asked, never a connection unasked"
    # (a recording: held as one on an unknown limit is - Record anyway)
    assert old["asked"] or old["choices"] or what == "rec"
    if what in ("ext", "test", "buffer", "dl"):
        assert any(tr_not_known() in c for c in old["choices"])
    fresh = seen_i[f"m3_{what}_30"]
    assert fresh["ok"] is True and not fresh["asked"] and not fresh["choices"], \
        "within a minute the counts held decide, as for a film"


def tr_not_known():
    from dopeiptv.i18n import tr
    return tr("hsw_direct_not_known")


def test_d_m3_an_ordinary_evening_asks_nothing(seen_i):
    got = seen_i["m3_answers"]
    assert got["ok"] is True and got["asked"] == [] and "counts" in got["calls"]
    down = seen_i["m3_down"]
    assert down["ok"] is True and down["asked"] == [], \
        "a server known not to answer: what is held decides, as for a film"


@pytest.mark.parametrize("case", ["m2_no_libmpv", "m2_core_fails"])
def test_d_m2_an_address_opened_by_hand_is_never_told_as_a_hold(seen_i, case):
    got = seen_i[case]
    assert got["launched"] == [] and got["holds"] == [] and got["wait"] is False


def test_d_m1_the_player_s_channel_is_asked_about_for_another_source(seen_i):
    got = seen_i["m1_other_source"]
    assert ["renew", got["sid"]] in got["calls"] and got["need"] is True


def test_d_l6_a_word_is_stamped_as_it_was_asked(seen_i):
    stamp = seen_i["l6_stamp"]
    assert stamp["landed"] >= 0.3 and 0 <= stamp["at"] <= stamp["landed"] - 0.25
    ask = seen_i["l6_ask"]
    assert ask["ok"] is True and ask["renews"] == 1
    assert ask["landed"] >= 0.3 and 0 <= ask["at"] <= ask["landed"] - 0.25
    assert seen_i["l6_fresh"]["renews"] == [], "the tick's word fresh: not asked again"
    assert seen_i["l6_before_need"]["fresh"] is False
    lost = seen_i["l6_lost"]
    assert lost["at"] is not None and lost["at"] >= 0 and lost["renews"] == []


def test_d_l4_a_recording_due_never_asks_in_a_storm(seen_i):
    got = seen_i["l4_storm"]
    assert got["renew"] <= 4 and got["counts"] <= 4


def test_d_l5_a_word_not_had_holds_and_says_it_and_decides_once_it_comes(seen_i):
    got = seen_i["l5_word_late"]
    assert got["noted"] == ["News"] and got["spawned"] == [] and got["over"] is False
    assert 3.5 <= got["took"] <= 6.0
    assert got["later"]["spawned"] and got["later"]["playing"] is False
    slow = seen_i["l5_slow"]
    assert slow["started"] is True
    assert slow["noted"] == [] and slow["spawned"], "waited for quietly, then recorded"
    quick = seen_i["l5_quick"]
    assert quick["started"] is True
    assert quick["noted"] == [] and quick["spawned"], "the word's arrival looked at the recorder"


def test_d_l7_a_hold_goes_on_for_the_player_it_still_covers(seen_i):
    got = seen_i["l7_never_started"]
    assert got["live"] == ["ext:"] and got["ends"] == [] and got["a"]
    tick = seen_i["l7_tick"]
    assert tick["live"] == ["ext:"] and tick["ends"] == []


@pytest.mark.parametrize("lim", [1, 2])
def test_d_l8_no_hold_is_left_of_a_play_the_core_could_not_start(seen_i, lim):
    got = seen_i[f"l8_core_fails_{lim}"]
    assert got["direct"] is False and got["live"] == [] and got["launched"] == []


def test_a_hold_is_handed_on_only_within_its_source(seen_i):
    got = seen_i["m1_heir"]
    assert got["held"] == {"p1": 1, "p2": 0}
    assert got["sid_a"] and ["end", got["sid_a"]] in got["ends"] and not got["p2_sid"]


def test_the_counts_on_their_way_are_waited_for_beside_the_word(seen_i):
    got = seen_i["m2l_beside"]
    assert got["ok"] is False and got["asked"] == ["conn_what_cast"]


def test_an_external_player_of_this_computer_s_is_counted_in_its_question(seen_i):
    from dopeiptv.i18n import tr
    said = tr("hsw_direct_count", n=1, limit=1)
    assert any(said in b for b in seen_i["ask_ext"]["bodies"])


def test_a_play_that_raises_without_a_player_leaves_no_hold(seen_i):
    got = seen_i["raise_ext"]
    assert got["raised"] is True and got["launched"] == []
    assert "hold" not in got["calls"] and got["ext"] is False


def test_viewer_switches_between_a_server_title_and_catchup_without_a_second_slot(tmp_path_factory):
    assert _child(_PRE + r"""
from dataclasses import replace
paired = replace(paired, scopes=("watch",))
w.playlist_store.add(dict(id="copy", server="http://provider.invalid", username="one"))
w._conn_source=lambda:"copy"
sl.match_live_account=lambda p,tag:({"p1"},{"p1"})
w._hsw_counts=sw.Counts(time.monotonic(),(sw.SourceCount("p1",1,0,0),))
relay.url = lambda sid,fmt: "http://127.0.0.1:9/"+sid+"."+fmt
sw.open_title = lambda *a: (calls.append(["film", player.current_url]), opened(1).session)[1]
sw.hold_direct = lambda *a, **kw: (calls.append(["archive",kw["if_room"]]), opened(2).session)[1]
sl.activity = lambda p: sl.Status(channels=())
def film():
    w._start_playback(FILM_URL, "Film", None, 9001, "movie", item=FILM)
    run_jobs()
reset()
film()
assert w._hsw_direct.file and relay.owns(player.current_url), state()
reset()
start(1, catchup=True)
run_jobs()
assert calls.index(["end",opened(1).session]) < calls.index(["archive",True]), state()
assert not w._hsw_direct.file and player.current_url == URL[1], state()
reset()
w._resume_offset = lambda *a: None
film()
assert player.current_url == URL[1] and not stopped and not calls, state()
w._resume_offset = lambda *a: 42.0
film()
assert calls.index(["end",opened(2).session]) < calls.index(["film",None]), state()
assert stopped and w._hsw_direct.file and relay.owns(player.current_url), state()
assert w._agent_began["start_at"] == 42.0
print("RESULT"+json.dumps(True),flush=True)
os._exit(0)
""", tmp_path_factory)
