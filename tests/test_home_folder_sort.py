"""Home's Favorite folders sorted by name (#75): the person's own order, or
A-Z and Z-A by the name each title is shown with, within each kind's band
(core/mitt.in_name_order); the header's sort while the folders show, its
tooltip saying that, sorted, no title is dragged into a new order
(ui/mitt_page.py); the choice the household's, read as from outside, and
in the real window the titles sorted, a renamed channel by its new name, a
reorder refused while sorted and a drop on a folder still taken
(ui/mw_mitt.py)."""

from __future__ import annotations

import os
import subprocess
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QMimeData, QPoint, QPointF, Qt
from PyQt6.QtGui import QDragMoveEvent, QDropEvent
from PyQt6.QtWidgets import QApplication

from dopeiptv.core import mitt, profiles, sync
from dopeiptv.i18n import tr
from dopeiptv.ui.media_cards import Card
from dopeiptv.ui.mitt_page import MIME, MittPage

app = QApplication.instance() or QApplication([])
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# -- the order ----------------------------------------------------------------------------

def _band(t: tuple[str, str]) -> str:
    return t[0]


def _name(t: tuple[str, str]) -> str:
    return t[1]


ITEMS = [("chan", "svt1"), ("chan", "Ärlig TV"), ("chan", "Barn"), ("chan", "arte"),
         ("chan", "SVT1"), ("movie", "Zorro"), ("movie", "alien"), ("radio", "P2"),
         ("radio", "p1")]


def test_by_name_within_each_kind_case_and_accents_aside():
    az = mitt.in_name_order(ITEMS, mitt.SORT_AZ, _name, _band)
    assert az == [("chan", "Ärlig TV"), ("chan", "arte"), ("chan", "Barn"),
                  ("chan", "svt1"), ("chan", "SVT1"),          # equal: their own order
                  ("movie", "alien"), ("movie", "Zorro"), ("radio", "p1"), ("radio", "P2")]
    za = mitt.in_name_order(ITEMS, mitt.SORT_ZA, _name, _band)
    assert za == [("chan", "svt1"), ("chan", "SVT1"), ("chan", "Barn"), ("chan", "arte"),
                  ("chan", "Ärlig TV"), ("movie", "Zorro"), ("movie", "alien"),
                  ("radio", "P2"), ("radio", "p1")]
    # The bands stay where they were, whichever way.
    assert [b for b, _ in az] == [b for b, _ in ITEMS] == [b for b, _ in za]


def test_the_own_order_and_anything_unknown_leave_them_as_they_came():
    for order in (mitt.SORT_OWN, "", "default", "alpha", None, 3, ["alpha_asc"], "ALPHA_ASC"):
        assert mitt.sort_of(order) == mitt.SORT_OWN, order
        assert mitt.in_name_order(ITEMS, order, _name, _band) == ITEMS   # type: ignore[arg-type]
    assert mitt.sort_of("alpha_asc") == mitt.SORT_AZ
    assert mitt.sort_of("alpha_desc") == mitt.SORT_ZA


def test_the_sort_is_the_households_and_synced():
    assert mitt.SORT_KEY in sync.SETTINGS_ALLOW
    assert mitt.SORT_KEY not in profiles.OWN_KEYS
    with open(os.path.join(_REPO_ROOT, "docs", "SETTINGS_MAP.md"), encoding="utf-8") as f:
        assert mitt.SORT_KEY in f.read()


# -- the page -----------------------------------------------------------------------------

def _cards():
    return [Card(key=f"k{i}", title=t) for i, t in enumerate(["b", "a", "c"])]


def test_the_header_offers_the_sort_while_the_folders_show_and_says_no_drag():
    page = MittPage()
    page.resize(900, 700)
    page.show()
    h = page.place.header
    picked = []
    page.folder_sort_changed.connect(picked.append)
    page.set_tab("overview")
    assert not h.sort_btn.isVisibleTo(page)               # the overview: no sort
    page.set_tab("folders")
    assert h.sort_btn.isVisibleTo(page)
    words = [a.text() for a in h._sort_menu.actions() if a.text()]
    assert words == [tr("mitt_sort_own"), tr("sort_az"), tr("sort_za")], words
    assert h.sort_key() == mitt.SORT_OWN
    assert tr("mitt_sort_no_drag") not in h.sort_btn.toolTip()
    assert h.sort_btn.accessibleName()
    # Picked in the header: said, and the tooltip (and a screen reader) told
    # that the titles are not dragged while sorted.
    h._sort_picked(mitt.SORT_AZ)
    assert picked == [mitt.SORT_AZ] and page.folder_sort == mitt.SORT_AZ
    assert tr("mitt_sort_no_drag") in h.sort_btn.toolTip()
    assert h.sort_btn.accessibleDescription() == tr("mitt_sort_no_drag")
    h._sort_picked(mitt.SORT_OWN)
    assert picked[-1] == mitt.SORT_OWN
    assert tr("mitt_sort_no_drag") not in h.sort_btn.toolTip()
    assert h.sort_btn.accessibleDescription() == ""
    # Set from the window (as kept), anything unknown the own order.
    page.set_folder_sort("alpha_desc")
    assert h.sort_key() == mitt.SORT_ZA and tr("mitt_sort_no_drag") in h.sort_btn.toolTip()
    page.set_folder_sort("sideways")
    assert page.folder_sort == mitt.SORT_OWN and h.sort_key() == mitt.SORT_OWN
    page.set_tab("overview")
    assert not h.sort_btn.isVisibleTo(page)


class _Move(QDragMoveEvent):
    """A drag over the view from itself (Qt's own source() needs a real
    drag under way)."""

    def __init__(self, view, pos: QPoint, data: QMimeData) -> None:
        super().__init__(pos, Qt.DropAction.MoveAction, data, Qt.MouseButton.LeftButton,
                         Qt.KeyboardModifier.NoModifier)
        self._from = view

    def source(self):
        return self._from


class _Drop(QDropEvent):
    def __init__(self, view, pos: QPoint, data: QMimeData) -> None:
        super().__init__(QPointF(pos), Qt.DropAction.MoveAction, data,
                         Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        self._from = view

    def source(self):
        return self._from


def _drag_events(view, pos: QPoint):
    data = QMimeData()
    data.setData(MIME, b"1")
    return _Move(view, pos, data), _Drop(view, pos, data), data


def test_sorted_neither_view_offers_a_place_in_the_folder():
    page = MittPage()
    page.resize(900, 900)
    page.show()
    page.set_tab("folders")
    for layout, view in (("list", page.folder_items), ("grid", page.folder_posters)):
        page.set_folder_layout(layout)
        page.set_folder_items("Sport", "", _cards(), "", False, ["chan"] * 3)
        app.processEvents()
        assert view.can_reorder is False
        moved = []
        view.reordered.connect(lambda cards, at, m=moved: m.append(at))
        view._dragging = [view.items()[0]]
        view._span = (0, 3)
        view.drop_at = None
        rect = view.visualRect(view.model_.index(1, 0))
        mv, drop, _data = _drag_events(view, rect.center())
        view.dragMoveEvent(mv)
        assert not mv.isAccepted() and view.drop_at is None, layout
        view.dropEvent(drop)
        assert moved == [], layout
        # In the own order the same drag is offered its place.
        page.set_folder_items("Sport", "", _cards(), "", True, ["chan"] * 3)
        assert view.can_reorder is True
        view._dragging = [view.items()[0]]
        view._span = (0, 3)
        mv, drop, _data = _drag_events(view, rect.center())
        view.dragMoveEvent(mv)
        assert mv.isAccepted() and view.drop_at is not None, layout
        view.dropEvent(drop)
        assert len(moved) == 1, layout
        view._dragging, view._span = [], None


# -- in the real window -------------------------------------------------------------------

_CHILD = r"""
import faulthandler, json, os, tempfile, time
faulthandler.dump_traceback_later(240, exit=True)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication, QMenu

_tmp = tempfile.mkdtemp()
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, _tmp)

from dopeiptv import i18n
from dopeiptv.core import mitt
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.providers import epg as epgmod
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import main_window as mw_mod
from dopeiptv.ui.mw_mitt import LOOSE

i18n.set_language("en")
QMenu.exec = lambda self, *a, **k: None
app = QApplication.instance() or QApplication([])
epgmod.XmltvGuide.PARSE_ELSEWHERE = False
epgmod.XmltvGuide._download = lambda self: (_ for _ in ()).throw(OSError("offline"))
mw_mod.launch_player = lambda *a, **k: None

settings = QSettings(os.path.join(_tmp, "s.ini"), QSettings.Format.IniFormat)
store = PlaylistStore(settings)
store.add({"id": "pa", "name": "Pirat", "kind": "xtream", "server": "http://pa.invalid",
           "username": "u", "password": "p", "epg_url": "", "refresh": "never"})
store.add({"id": "pb", "name": "Nordic", "kind": "xtream", "server": "http://pb.invalid",
           "username": "u", "password": "p", "epg_url": "", "refresh": "never"})
store.set_active("pa")
settings.setValue(mitt.SORT_KEY, "upside-down")            # not one of ours: the own order
w = mw_mod.MainWindow(DemoClient(), settings, store)
w.cover.resolver = None
w._choice_dialog = lambda *a, **k: 0
w.player.play = lambda *a, **k: True

def settle(cond, secs=15, what=""):
    end = time.time() + secs
    while not cond() and time.time() < end:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()
    assert cond(), "timed out: " + what

w.resize(1440, 900)
w.show()
settle(lambda: w.list_model.rowCount() > 0 or w.mode != "live", what="the window")
own = w._own(w.settings)
w.favs.add("Sport", {"stream_id": 3, "name": "Zeta Sport", "category_id": "1"})
w.favs.add("Sport", {"stream_id": 4, "name": "beta sport", "category_id": "1"})
w.favs.add("Sport", {"stream_id": 5, "name": "Mitt Sport", "category_id": "1"})
w.channel_ov.update("live", "5", name="Alfa Sport")         # renamed: by its new name
w.movie_favs.add("Sport", {"stream_id": 40, "name": "Örnen", "category_id": "m1"})
w.movie_favs.add("Sport", {"stream_id": 41, "name": "Anden", "category_id": "m1"})
own.setValue("favorites_pb", json.dumps({
    "Sport": [{"stream_id": 77, "name": "Nordic Sport", "category_id": "n"},
              {"stream_id": 78, "name": "Ändå Sport", "category_id": "n"}]}))

w._show_place("tv")
assert w._mitt_show() is True
page = w._mitt_page
settle(lambda: w._mitt_data is not None and w._mitt_data.folders is not None, what="Home read")
page.set_tab("folders")
w._mitt_render()
tile = next(c for c in page.folder_tiles.items() if c.data == "Sport")
w._mitt_folder_picked(tile)

def titles():
    return [c.title for c in page.folder_items.items()]

def kinds():
    return [mitt.section_of(c.data) for c in page.folder_items.items()]

own_order = titles()
assert page.folder_sort == mitt.SORT_OWN, page.folder_sort
assert page.place.header.sort_key() == mitt.SORT_OWN
assert own_order == ["Zeta Sport", "beta sport", "Alfa Sport", "Nordic Sport", "Ändå Sport",
                     "Örnen", "Anden"], own_order
assert page.folder_items.can_reorder and page.folder_posters.can_reorder

# -- A-Z: within each kind, the renamed channel by its new name -------------------------------
page.place.header._sort_picked(mitt.SORT_AZ)
settle(lambda: titles() != own_order, what="sorted")
assert titles() == ["Alfa Sport", "Ändå Sport", "beta sport", "Nordic Sport", "Zeta Sport",
                    "Anden", "Örnen"], titles()
assert kinds() == ["chan"] * 5 + ["movie"] * 2
assert settings.value(mitt.SORT_KEY) == mitt.SORT_AZ
assert not page.folder_items.can_reorder and not page.folder_posters.can_reorder
page.place.header._sort_picked(mitt.SORT_ZA)
settle(lambda: titles()[0] == "Zeta Sport", what="Z-A")
assert titles() == ["Zeta Sport", "Nordic Sport", "beta sport", "Ändå Sport", "Alfa Sport",
                    "Örnen", "Anden"], titles()

# -- a reorder while sorted changes nothing in any store -------------------------------------
before = (json.dumps(w.favs.groups, sort_keys=True), own.value("favorites_pb"),
          own.value(mitt.FOLDER_ORDER_KEY))
first = page.folder_items.items()[0]
w._mitt_folder_reorder([first], 3)
app.processEvents()
assert (json.dumps(w.favs.groups, sort_keys=True), own.value("favorites_pb"),
        own.value(mitt.FOLDER_ORDER_KEY)) == before
# A drop on a folder's tile still moves the title there.
w._mitt_folder_drop([first], LOOSE)
settle(lambda: "Zeta Sport" not in titles(), what="dropped on the loose favourites")
assert 3 in [r["stream_id"] for r in w.favs.groups.get("all", [])]

# -- the own order again: as it was dragged, and dragged again ----------------------------------
page.place.header._sort_picked(mitt.SORT_OWN)
settle(lambda: titles()[0] == "beta sport", what="own order")
assert titles() == ["beta sport", "Alfa Sport", "Nordic Sport", "Ändå Sport", "Örnen", "Anden"]
assert page.folder_items.can_reorder
w._mitt_folder_reorder([page.folder_items.items()[1]], 0)
settle(lambda: titles()[0] == "Alfa Sport", what="reordered")
assert settings.value(mitt.SORT_KEY) == mitt.SORT_OWN

# -- kept: a window made again opens sorted as it was left ----------------------------------------
page.place.header._sort_picked(mitt.SORT_ZA)
assert mitt.sort_of(settings.value(mitt.SORT_KEY)) == mitt.SORT_ZA
assert w._mitt_folder_sort() == mitt.SORT_ZA
print("HOME_SORT_OK", flush=True)
os._exit(0)
"""


def test_the_sort_in_the_real_window():
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONPATH=_REPO_ROOT)
    r = subprocess.run([sys.executable, "-c", _CHILD], cwd=_REPO_ROOT, env=env,
                       capture_output=True, text=True, timeout=240)
    assert "HOME_SORT_OK" in r.stdout, (r.stdout[-3000:], r.stderr[-6000:])
