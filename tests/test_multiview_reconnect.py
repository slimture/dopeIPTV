"""A multiview cell's live channel opened again by itself after its stream
dropped (ui/multiview_reconnect.py): the old stream let go of first, one try
waiting at most, longer waits, nothing without room on the account."""
import os
import subprocess
import sys

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_CHILD = r"""
import time
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication, QMainWindow
from dopeiptv.core import connections, offline
from dopeiptv.ui import multiview_reconnect as mr
from dopeiptv.ui.mw_connections import _ConnectionsMixin
from dopeiptv.ui.mw_multiview import _MultiviewMixin

app = QApplication.instance() or QApplication([])
clock = [1000.0]
mr.time = type("T", (), {"monotonic": staticmethod(lambda: clock[0])})


class Mpv(dict):
    idle_active = seeking = False
    def __init__(self):
        self.did = []
        self.pause, self.eof_reached, self.core_idle, self.time_pos = False, None, True, None
        self.duration, self.seekable = None, False
    def play(self, url):
        self.did.append(("play", url))
        self.eof_reached, self.core_idle, self.time_pos = None, True, None
    def command(self, *a, **k):
        self.did.append(a)
        if a[0] == "stop":
            self.eof_reached, self.core_idle, self.time_pos = None, True, None
    def going(self):
        self.core_idle, self.time_pos = False, 1.0
    def ended(self):            # keep-open: paused on the last picture, no end-file
        self.eof_reached, self.pause, self.core_idle = True, True, True
    def plays(self):
        return [a for a in self.did if a[0] == "play"]


class Host(QMainWindow, _MultiviewMixin, _ConnectionsMixin):
    def __init__(self):
        super().__init__()
        self.settings = QSettings("dopeiptv-test", "mvagain")
        self.settings.clear()
        self.settings.setValue("mv_info_seen", "true")
        self.client = None
        self.cap = None
        self.extra = []
        self.wake = type("W", (), {"acquire": lambda *a: None, "release": lambda *a: None})()
        self._multiview_win = None
    def _conn_source(self): return "p1"
    def _conn_cap(self, account): return self.cap
    def _conn_ok_multiview(self, *a): return True
    def _conn_uses(self, **k): return super()._conn_uses(**k) + list(self.extra)
    def _tuner_verdict(self, *a): return None


h = Host()


def open_cell(n, live=True):
    h.add_to_multiview("http://x.example/live/%d.ts" % n, "C%d" % n, n, live=live, source="p1")
    c = h._multiview_win.cells[n]
    if c.video.mpv is None:
        c.video.mpv = Mpv()
        c.play(c.url, c.title, live=live)
    m = c.video.mpv
    tick(c, 2)
    m.going()
    tick(c, 2)
    return c, m


def tick(c, secs):
    clock[0] += secs
    c.refresh_state()


def drop(c, m):
    m.ended()
    tick(c, 2)


a, ma = open_cell(0)
a._again._timer.start = lambda ms: waits.append(ms)   # fired by hand
waits = []
assert len(ma.plays()) == 1

# -- a drop: let go of at once, the spinner, one try waiting ---------------------
# The player's own try for it, while it stands still: the spinner, till it goes on.
from dopeiptv.ui import multiview_cell as mc
mc.STALL_S = 0.0
ma.paused_for_cache, ma.core_idle = True, True
tick(a, 2)
assert not a._loading.isHidden() and not a._again.waiting
ma.paused_for_cache = False; ma.going(); tick(a, 2)
assert a._loading.isHidden() and len(ma.plays()) == 1
mc.STALL_S = 60.0
ma.paused_for_cache = True; tick(a, 2)
assert a._loading.isHidden()                   # a hiccup shows nothing
ma.paused_for_cache = False
# Tracks picked in the cell are that channel's alone.
a.set_audio(3); a.set_sub(None)
assert (ma["aid"], ma["sid"]) == (3, "no")
a._forget_tracks()
assert (ma["aid"], ma["sid"], a._want_aid, a._want_sid) == ("auto", "auto", None, None)
drop(a, ma)
assert a._again.waiting and ma.did[-1] == ("stop",), ma.did
assert waits == [1000] and not a._loading.isHidden()
a._on_eof(); a._on_error("late"); tick(a, 2)
assert waits == [1000], waits                  # never two
assert a.title == "C0"
a._again._due()
assert ma.plays()[-1] == ("play", "http://x.example/live/0.ts") and len(ma.plays()) == 2
assert ma.pause is False                       # keep-open's pause taken off
assert not a._again.waiting

# -- it fails again: longer each time, half a minute at most ----------------------
waits.clear()
for _ in range(7):
    a._on_error("refused")
    assert a._again.waiting
    a._again._due()
assert waits == [2000, 4000, 8000, 15000, 30000, 30000, 30000], waits
ma.going(); tick(a, 2); tick(a, 25)            # well again: from the start
waits.clear(); drop(a, ma)
assert waits == [1000]

# -- paused by the person: no more tries; play again: one now ---------------------
n = len(ma.plays())
a.toggle_pause()
assert not a._again.waiting and a._again.held and ma.pause is True
a._again._due(); tick(a, 60)
assert len(ma.plays()) == n
a.toggle_pause()
assert a._again.waiting and waits[-1] == 0
a._again._due()
assert len(ma.plays()) == n + 1

# -- offline mode, and Settings' switch --------------------------------------------
ma.going(); tick(a, 2); drop(a, ma)
offline.set_mode(offline.HAND, "test")
n = len(ma.plays()); a._again._due()
assert len(ma.plays()) == n and a._again.waiting
offline.reset()
h.settings.setValue("auto_reconnect_live", "false")
a._again._due()
assert len(ma.plays()) == n and not a._again.waiting
h.settings.setValue("auto_reconnect_live", "true")
a.play(a.url, "C0", live=True); a.source_id = "p1"
tick(a, 2); ma.going(); tick(a, 2)

# -- one connection: nothing opened beside what holds the account ------------------
h.cap = 1
drop(a, ma)
h.extra = [connections.Use("player", "p1", "http://x.example/live/9.ts")]
n = len(ma.plays()); a._again._due()
assert len(ma.plays()) == n and a._again.waiting
h.cap = None                                   # no limit known: the same
a._again._due()
assert len(ma.plays()) == n and a._again.waiting
h.extra = [connections.Use("player", "p2", "http://y.example/live/9.ts")]
h.cap = 1; a._again._due()                     # another account's: no matter
assert len(ma.plays()) == n + 1
h.extra = []

# -- two cells dropped on one connection: one opened, the other waits --------------
h.cap = None
b, mb = open_cell(1)
b._again._timer.start = lambda ms: None
ma.going(); tick(a, 2)
drop(a, ma); drop(b, mb)
h.cap = 1
na, nb = len(ma.plays()), len(mb.plays())
a._again._due(); b._again._due()
assert len(ma.plays()) == na + 1 and len(mb.plays()) == nb and b._again.waiting
h.cap = None

# -- a cell that waits keeps waiting in its new place, given another it stops ------
h._multiview_win._swap_cells(a, b)
assert a._again.waiting and a.title == "C1" and not b._again.waiting
a.play("http://x.example/live/5.ts", "Five", live=True)
assert not a._again.waiting
tick(a, 2); ma.going(); tick(a, 2); drop(a, ma)
assert a._again.waiting
a.clear()
assert not a._again.waiting
n = len(ma.plays()); a._again._due()
assert len(ma.plays()) == n

# -- a film that ended has ended; a channel that never played says so --------------
f, mf = open_cell(2, live=False)
drop(f, mf); f._on_eof()
assert not f._again.waiting and len(mf.plays()) == 1 and mf.did[-1] != ("stop",)
d, md = open_cell(2)
d.play("http://x.example/live/6.ts", "Six", live=True)
d._on_error("404")
assert not d._again.waiting and "Six" in d._title.text()
# ... on its title strip alone: the channel keeps its name, for the next try,
# the docked player, a layout kept and the phone.
from dopeiptv.i18n import tr
said = d._title.text()
assert said == tr("mv_cell_error", title="Six") and d.title == "Six"
d.show_overlays(True); d.refresh_state()
assert d._title.text() == said and not d._title.isHidden()
d._on_error("404 again")
assert d._title.text() == said, "never the error of an error"
d._ts_capable = True; d.refresh_state()         # a channel with an archive says it too
assert d._title.text().startswith(said)
d._ts_capable = False
d._item, d._scramble_url = {"name": "Six HD"}, d._live_url
d._scramble_said(True)
assert d.title == "Six" and d._title.text() == tr("mv_cell_scrambled", title="Six HD")
assert d.reopen("http://x.example/live/6.ts")
assert md["force-media-title"] == d._title.text() == "Six"

# -- the grid closed while one waits ------------------------------------------------
tick(b, 2); mb.going(); tick(b, 2); drop(b, mb)
assert b._again.waiting
n = len(mb.plays())
h._close_multiview()
b._again._due(); b._on_error("late")
assert not b._again.waiting and len(mb.plays()) == n
print("AGAIN_OK", flush=True)
import os
os._exit(0)
"""


def test_a_dropped_live_cell_is_opened_again():
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    proc = subprocess.run([sys.executable, "-c", _CHILD], capture_output=True, text=True,
                          env=env, cwd=_REPO_ROOT, timeout=110)
    assert "AGAIN_OK" in proc.stdout, proc.stdout + proc.stderr[-3000:]
