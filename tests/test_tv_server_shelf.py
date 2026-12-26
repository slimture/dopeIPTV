"""What the paired home server plays, on TV mode's Home (ui/mw_home_tv.py,
ui/tv_mode.py's HomeScreen): only what this computer may join, never for a
kids profile or offline, OK joins through the window's own path while TV
mode is on - from a remote, a pad or the phone remote's keys alike -, and
the shelf asked again only while Home shows, laid out again only when what
it holds changed.
"""
from __future__ import annotations

import os
import subprocess
import sys
from types import SimpleNamespace

from dopeiptv.core import server_link as sl
from dopeiptv.i18n import tr
from dopeiptv.ui import mw_home_tv
from dopeiptv.ui.mw_home_tv import _HomeTvMixin, tv_key

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _ch(name, stream, **kw):
    kw.setdefault("viewers", 1)
    kw.setdefault("devices", ("Kitchen",))
    return sl.Watching(name=name, stream=stream, source="a1b2c3d4", **kw)


class _Win(_HomeTvMixin):
    def __init__(self, rows, *, kids=False, offline=False, joinable=None):
        self.p = SimpleNamespace(name="NAS", kids=kids, may=lambda s: s == "watch")
        self.rows = rows
        self.offline = offline
        self.joinable = joinable
        self.asked = 0
        self.stamp = (1, 1, 1)
        self.player = object()
        self._hsw_cur = None
        self._tv_on = True
        self.joined = []

    def _hs_paired(self):
        return self.p

    def _offline(self):
        return self.offline

    def _hs_activity_allowed(self, p):
        return not p.kids

    def _hsw_stamp(self):
        return self.stamp

    def _hsw_same(self, stamp):
        return stamp == self.stamp

    def _hsw_owns_player(self):
        return self._hsw_cur is not None

    def _hs_can_join(self, p, ch, **_k):
        return self.joinable is None or ch.name in self.joinable

    def _hsw_job(self, work, done, failed):
        self.asked += 1
        try:
            done(work())
        except Exception as e:  # noqa: BLE001 - as the window's
            failed(e)

    def _hs_join_channel(self, p, ch, current, *a, **k):
        self.joined.append((p, ch, current))


def _answer(rows):
    return lambda w: (lambda p: sl.Status(channels=tuple(rows)))


def _rows_of(w):
    got = []
    w._hs_tv_rows(got.append)
    return got[-1]


def test_only_what_this_computer_may_join(monkeypatch):
    rows = [_ch("SVT1", "1", programme="Rapport"),
            _ch("Secret", "2", private=True),
            _ch("Nobody", "3", viewers=0, devices=()),
            _ch("Kanal 5", "5", devices=(), shared=True),
            _ch("TV4", "4")]
    w = _Win(rows, joinable={"SVT1", "Kanal 5"})
    monkeypatch.setattr(sl, "activity", lambda p: sl.Status(channels=tuple(rows)))
    title, out = _rows_of(w)
    assert title == f"{tr('hs_title')} · NAS"
    assert [ch.name for ch, _l, _s in out] == ["SVT1", "Kanal 5"]
    svt, k5 = out
    # The programme on the tile, the programme and who watches said.
    assert svt[1] == "Rapport" and "Kitchen" in svt[2] and "Rapport" in svt[2]
    # Nothing on: who watches is the line.
    assert k5[1] and k5[1] == k5[2]


def test_what_this_computer_plays_of_the_server_is_left_out(monkeypatch):
    rows = [_ch("SVT1", "1"), _ch("SVT2", "2")]
    w = _Win(rows)
    w._hsw_cur = SimpleNamespace(source="a1b2c3d4", stream="1")
    monkeypatch.setattr(sl, "activity", lambda p: sl.Status(channels=tuple(rows)))
    assert [ch.name for ch, _l, _s in _rows_of(w)[1]] == ["SVT2"]


def test_nothing_asked_for_a_kids_profile_offline_or_unpaired(monkeypatch):
    monkeypatch.setattr(sl, "activity", lambda p: (_ for _ in ()).throw(AssertionError("asked")))
    for w in (_Win([], kids=True), _Win([], offline=True)):
        assert _rows_of(w) is None and w.asked == 0
    w = _Win([])
    w.p = None
    assert _rows_of(w) is None and w.asked == 0
    w = _Win([])
    w.player = None
    assert _rows_of(w) is None and w.asked == 0


def test_a_failed_or_late_answer_is_no_shelf(monkeypatch):
    w = _Win([_ch("SVT1", "1")])

    def gone(p):
        raise OSError("away")
    monkeypatch.setattr(sl, "activity", gone)
    assert _rows_of(w) is None

    def changed(p):
        w.stamp = (2, 1, 1)       # another source or profile meanwhile
        return sl.Status(channels=(_ch("SVT1", "1"),))
    monkeypatch.setattr(sl, "activity", changed)
    assert _rows_of(w) is None


def test_ok_joins_through_the_windows_path_while_tv_mode_is_on():
    ch = _ch("SVT1", "1")
    w = _Win([ch])
    w._hs_tv_join(ch)
    p, got, current = w.joined[-1]
    assert p is w.p and got is ch and current()
    w._tv_on = False
    assert not current(), "TV mode left: nothing starts behind it"
    w._tv_on = True
    w.stamp = (2, 1, 1)
    assert not current()
    w.joinable = set()
    w._hs_tv_join(ch)
    assert len(w.joined) == 1, "nothing for what may not be joined"


def test_the_same_broadcast_is_the_same_tile():
    a = _ch("SVT1", "1", programme="Rapport")
    b = _ch("SVT1", "1", programme="Sportnytt", viewers=3)
    assert tv_key(a) == tv_key(b)
    assert tv_key(a) != tv_key(_ch("SVT1", "2"))
    assert mw_home_tv.__doc__ and "phone remote" in mw_home_tv.__doc__


_CHILD = r"""
from types import SimpleNamespace
from dopeiptv.core import server_link as sl
from dopeiptv.ui import tv_mode as tvm
from dopeiptv.ui.tv_widgets import TvTile
answers = {"rows": [sl.Watching(name="SVT1", stream="1", source="a", viewers=1,
                                devices=("Kitchen",), programme="Rapport")]}
asked = []
joined = []

def rows(done):
    asked.append(1)
    rs = answers["rows"]
    done(("Home server · NAS", [(ch, ch.programme or "Kitchen", "said") for ch in rs]) if rs else None)

w._hs_tv_rows = rows
w._hs_tv_join = joined.append
w._hs_tv_logo = lambda ch, then: None
home = page.screens["home"]
home.rebuild()
spin(0.2)
shelf = home._server
assert shelf is home.shelves[0], "first on Home"
assert not shelf.isHidden() and shelf.title.text() == "Home server · NAS"
tiles = shelf.tiles()
assert [t.title for t in tiles] == ["SVT1"] and tiles[0].sub == "Rapport"
assert tiles[0].accessibleName() == tr("hsw_join", channel="SVT1")
assert tiles[0] in home.focusables()
# Asked again only while Home shows.
assert home._server_timer.isActive()
page.set_focus(tiles[0])
# OK - from the phone remote's keys, as from a remote or a pad.
assert w.tv_command("tv_key", "ok")["ok"]
spin(0.1)
assert joined and joined[-1].name == "SVT1"
# Its words change in place: the same tile, the focus where it was.
answers["rows"] = [sl.Watching(name="SVT1", stream="1", source="a", viewers=2,
                               devices=("Kitchen",), programme="Sportnytt")]
home._fetch_server()
spin(0.1)
assert shelf.tiles() == tiles and tiles[0].sub == "Sportnytt"
assert page.focus_widget() is tiles[0]
# Another broadcast beside it: laid out again, the focus kept in the shelf.
answers["rows"] = answers["rows"] + [sl.Watching(name="TV4", stream="4", source="a", viewers=1,
                                                 devices=("Hall",))]
home._fetch_server()
spin(0.1)
now = shelf.tiles()
assert [t.title for t in now] == ["SVT1", "TV4"] and page.focus_widget() is now[0]
w.tv_command("tv_key", "right")
spin(0.05)
assert page.focus_widget() is now[1]
# Nothing to join any more: the shelf goes, the focus stays on Home.
answers["rows"] = []
home._fetch_server()
spin(0.1)
assert shelf.isHidden() and not shelf.tiles()
fw = page.focus_widget()
assert fw is not None and fw not in now
# Another screen: the server is not asked any more.
page.show_screen("channels")
spin(0.1)
assert not home._server_timer.isActive()
print("SHELF_OK", flush=True)
os._exit(0)
"""


def test_the_shelf_in_tv_mode_on_a_real_window():
    from tests.test_tv_mode import _CHILD as TV
    code = TV.split("# -- every element reached")[0] + _CHILD
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONPATH=_REPO_ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""))
    out = subprocess.run([sys.executable, "-c", code], cwd=_REPO_ROOT, env=env,
                         capture_output=True, text=True, timeout=240)
    text = out.stdout + out.stderr
    if "TV_SKIP" in text:
        return
    assert "SHELF_OK" in text, text[-4000:]
