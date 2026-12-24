"""The window's side of a home server that is slow, gone or asked for much at
once (ui/mw_home_watch.py): one change of channel at a time, the newest only;
a server whose program ended never waited for; no look at the archive beside a
channel on the account's one connection."""
from __future__ import annotations

from tests.test_home_watch import _PRE, _child

_TURNS = _PRE + r"""
reset()
answers["open"] = [opened(1)]
start(1); run_jobs()
assert w._hsw_cur.sid == opened(1).session, state()
reset()
# Three quick changes: the first is asked, of the two waiting the newest alone.
answers["open"] = [opened(2), opened(4, opened(2).session)]
start(2); start(3); start(4)
assert len(jobs) == 1, state()
run_jobs()
asked = [c for c in calls if c[0] == "open"]
assert [c[2] for c in asked] == ["2", "4"], state()
assert asked[1][4] == opened(2).session, "in place of the one opened for nothing"
assert [p["key"] for p in plays] == ["live:4"] and w._hsw_cur.sid == opened(4).session, state()
assert w._hsw_turn is None

# The server's program is not running: played here at once, nothing asked of
# the person - and the next change of channel does not wait either.
def gone():
    e = sl.LinkError(sl.UNREACHABLE, detail=sl.UNMADE)
    e.gone = True
    return e
def no_hold(*a, **k):
    raise gone()
told_hold, sw.hold_direct = sw.hold_direct, no_hold
reset()
answers["open"] = [gone()]
start(5); run_jobs()
assert [p["url"] for p in plays] == [URL[5]] and w._hsw_cur is None and not said["choice"], state()
reset()
start(6); run_jobs()
assert plays and plays[-1]["url"] == URL[6] and not w._hsw_cur, state()
# What plays here meanwhile is kept, untold: the server is told of it once it
# answers again - its counts hold this computer's connection from then on -
d = w._hsw_direct
assert d is not None and d.sid == "" and d.key == "6" and w._hsw_timer.isActive(), state()
sw.hold_direct = told_hold
answers["counts"] = sw.Counts(time.monotonic(), (sw.SourceCount("p1", 0, 1),))
calls.clear()
tick()
assert ["hold", "p1", False, ""] in calls and w._hsw_direct is d and d.sid, state()
assert not w._hsw_gone and w._hsw_lost_at is None and not w._hsw_reach_now().down()
# - and a channel asked of it then stops this computer's own connection first.
reset()
answers["open"] = [opened(1)]
start(1)
assert len(stopped) == 1 and jobs and not plays, state()
run_jobs()
assert [p["key"] for p in plays] == ["live:1"] and w._hsw_cur is not None, state()
w._hsw_moot()

# Its program ends under the channel: the buffer gives up on the second
# refusal - not beside a recording, nor with the reconnect off.
class Buf:
    closed = recording = held = False
    def __init__(self): self.ingest, self.given = self, 0
    def give_up(self): self.given += 1
def watching():
    reset(); w._hsw_answered()
    answers["open"] = [opened(1)]
    w._hsw_reach_now().note(True)
    start(1); run_jobs()
    assert w._hsw_cur is not None, state()
    w._hsw_cur.dvr = Buf()
    return w._hsw_cur
cur = watching()
w._hsw_program_gone("another"); w._hsw_program_gone(cur.alias)
assert not cur.dvr.given
w._hsw_program_gone(cur.alias)
assert cur.dvr.given == 1 and w._hsw_gone
w._hsw_cur = None
w.settings.setValue("auto_reconnect_live", "false")
cur = watching()
for _ in range(4): w._hsw_program_gone(cur.alias)
assert not cur.dvr.given
w.settings.setValue("auto_reconnect_live", "true")
print("RESULT" + json.dumps(True), flush=True)
os._exit(0)
"""

_ARCHIVE = _PRE + r"""
w._timeshift_days = lambda it: 3
w._effective_ts_minutes = lambda it: 3 * 1440
w.client.timeshift_urls = lambda *a: ["http://192.0.2.1/a.ts", "http://192.0.2.1/b.ts"]
probed, started, marked = [], [], []
w._probe_ts_candidates = lambda urls: (probed.append(list(urls)), (None, True))[1]
w._mark_ts_broken = lambda it: marked.append(it)
w._start_playback = lambda url, *a, **k: started.append((url, k.get("catchup")))
room = [None]
w._hsw_owns_player = lambda: True
w._hsw_room = lambda plan, keep_player=False, leaving=None: room[0]
w._conn_cap = lambda account: 3         # the account's own count has room (_ts_may_look)
from types import SimpleNamespace as N
from PyQt6.QtCore import QThreadPool
def past():
    probed.clear(); started.clear()
    w._play_timeshift(ROW[1], back_min=30)
    for _ in range(200):
        app.processEvents()
        if probed or started: break
        time.sleep(0.01)
w._hsw_cur = N(source="p1", alias="", sid="", key="live:1")
past()
assert not probed and started == [("http://192.0.2.1/a.ts", True)], (probed, started)
assert w._ts_candidates == ["http://192.0.2.1/a.ts", "http://192.0.2.1/b.ts"] and not marked
room[0] = True
past()
assert probed and not started, "room beside it: looked at as before"
w._hsw_cur, room[0] = None, None
past()
assert probed, "nothing of the server's in it"
print("RESULT" + json.dumps(True), flush=True)
os._exit(0)
"""


_UNTOLD = _PRE + r"""
# A source with an account: the account check comes first, and with no way to
# the server the channel plays here (mw_home_activity._hs_check_account).
w.playlist_store.add(dict(id="p1", server="http://provider.invalid", username="test"))
def no_way(*a, **k):
    raise sl.LinkError(sl.UNREACHABLE, detail=sl.UNMADE)
sl.match_live_account = sl.activity = no_way
told_hold, sw.hold_direct = sw.hold_direct, no_way
reset()
start(2); run_jobs()
assert [p["url"] for p in plays] == [URL[2]] and not plays[0]["source"], state()
d = w._hsw_direct
assert d is not None and d.sid == "" and d.key == "2" and w._hsw_timer.isActive(), state()
# The next channel is not kept waiting by that untold play.
reset()
w._hs_unmade_at = time.monotonic()
start(3)
assert [p["url"] for p in plays] == [URL[3]], state()
run_jobs()
d = w._hsw_direct
assert d is not None and d.sid == "" and d.key == "3" and not said["toast"], state()
# The server answers again: told by the tick.
sw.hold_direct = told_hold
answers["counts"] = sw.Counts(time.monotonic(), (sw.SourceCount("p1", 0, 1),))
calls.clear()
tick()
assert ["hold", "p1", False, ""] in calls and w._hsw_direct is d and d.sid, state()
print("RESULT" + json.dumps(True), flush=True)
os._exit(0)
"""


def test_a_play_here_past_a_server_out_of_reach_is_told_once_it_answers(tmp_path_factory):
    assert _child(_UNTOLD, tmp_path_factory)


_LATE = _PRE + r"""
# A source with an account, its channel through the server; a minute later
# (the account's answer no longer fresh) the server's program ends and the
# app's reconnect asks the account first: gone - played here, never the dead
# session handed back by the player's hook.
w.playlist_store.add(dict(id="p1", server="http://provider.invalid", username="test"))
import dataclasses
paired = dataclasses.replace(paired, scopes=("watch",))     # a device that only watches
sl.match_live_account = lambda *a: ({"p1"}, {"p1"})         # the server is on the same account
sl.host_channel = lambda p: None                            # its own window plays nothing
sl.activity = lambda p: sl.Status(channels=())
reset()
answers["open"] = [opened(1)]
start(1); run_jobs()
cur = w._hsw_cur
assert cur is not None and plays[-1]["source"] and w._hs_accounts, state()
w._hs_accounts = (w._hs_accounts[0], 0.0, *w._hs_accounts[2:])
def gone(*a, **k):
    e = sl.LinkError(sl.UNREACHABLE, detail=sl.UNMADE)
    e.gone = True
    raise e
sl.match_live_account = sl.activity = sw.hold_direct = gone
reset()
w._reconnect_key = 1
start(1); run_jobs()
assert [p["url"] for p in plays] == [URL[1]] and not plays[0]["source"], state()
assert not plays[0].get("refused") and w._hsw_cur is None and cur.alias in relay.forgot, state()
print("RESULT" + json.dumps(True), flush=True)
os._exit(0)
"""


def test_the_server_ending_a_minute_into_a_channel_is_played_here(tmp_path_factory):
    assert _child(_LATE, tmp_path_factory)


def test_one_change_of_channel_at_a_time_and_a_server_that_is_gone(tmp_path_factory):
    assert _child(_TURNS, tmp_path_factory)


def test_the_archive_is_not_looked_at_beside_the_one_connection(tmp_path_factory):
    assert _child(_ARCHIVE, tmp_path_factory)
