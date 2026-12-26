"""A favourites folder's order, one and the same everywhere (#75): Home's
Favorite folders sort as the lists do - mw_sort's choices and words, "As
in all categories (…)" first, the person's own order where a list's is the
provider's -, one order per folder for TV's, Movies' and Series' ★ folder
and Home (mw_sort.folder_sort_key, read as from outside); sorted, Home's
titles keep each kind's band and are not dragged into a new order (the
sort's tooltip says so, the window refuses such a reorder), a drop on a
folder still taken; a renamed channel sorted by its new name in TV and on
Home alike (ui/mitt_page.py, ui/mw_mitt.py, ui/mw_sort.py)."""

from __future__ import annotations

import os
import subprocess
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QMimeData, QPoint, QPointF, QSettings, Qt
from PyQt6.QtGui import QDragMoveEvent, QDropEvent
from PyQt6.QtWidgets import QApplication

from dopeiptv.core import sync
from dopeiptv.i18n import tr
from dopeiptv.ui.media_cards import Card
from dopeiptv.ui.mitt_page import MIME, MittPage
from dopeiptv.ui.mw_sort import CHOICES, _SortMixin, folder_sort_key, order_words

app = QApplication.instance() or QApplication([])
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# -- the order's key and words --------------------------------------------------------------

class _Lists(_SortMixin):
    def __init__(self, settings, mode: str, cat) -> None:
        self.settings = settings
        self.mode = mode
        self._current_cat = cat
        self.series_ctx = None


def test_a_folder_has_one_order_for_every_list_that_shows_it(tmp_path):
    s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    tv = _Lists(s, "live", "__fav__:Sport")
    films = _Lists(s, "vod", "__fav__:Sport")
    assert tv._sort_setting_key() == films._sort_setting_key() == folder_sort_key("Sport")
    assert _Lists(s, "series", "__fav__")._sort_setting_key() == folder_sort_key("")
    # Any other category keeps its own, as before.
    assert _Lists(s, "live", "12")._sort_setting_key() == "sort::live::'12'"
    # Not synced, as every list's own order.
    assert folder_sort_key("Sport").startswith(sync.SETTINGS_DENY_PREFIX[-1])
    s.setValue(folder_sort_key("Sport"), "alpha_desc")
    assert tv._current_sort_raw() == "alpha_desc" == films._current_sort_raw()
    # Read as from outside: anything else follows every list.
    for junk in ("sideways", "", "ALPHA_ASC", "3"):
        s.setValue(folder_sort_key("Sport"), junk)
        assert tv._current_sort_raw() == "global", junk
    assert set(CHOICES) == {"global", "default", "alpha_asc", "alpha_desc", "recent"}


def test_series_star_folder_and_home_share_one_order_out_of_the_box(tmp_path):
    """Series recently updated first while "Sort lists by" was never set -
    but never a ★ folder, whose one order Home shows too: the person's own."""
    from dopeiptv.ui.mw_sort import folder_choice
    s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    assert _Lists(s, "series", "12")._global_sort_order() == "recent"
    for mode in ("live", "vod", "series"):
        lst = _Lists(s, mode, "__fav__:Kids")
        assert lst._current_sort_order() == "default", mode
    home = _Lists(s, "mitt", None)
    assert folder_choice(s, "Kids") == "global" and home._global_sort_order() == "default"


def test_a_folder_order_chosen_in_1_7_3_is_carried_over_once(tmp_path):
    """1.7.3 kept a ★ row's order under the list's own key; the folder's one
    order takes it the first time, for TV, Movies, Series and Home alike."""
    from dopeiptv.ui.mw_sort import folder_choice
    s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    s.setValue("sort::live::'__fav__'", "alpha_asc")
    s.setValue("sort::vod::'__fav__:Kids'", "alpha_desc")
    assert _Lists(s, "series", "__fav__")._current_sort_raw() == "alpha_asc"
    assert s.value(folder_sort_key("")) == "alpha_asc"
    assert folder_choice(s, "Kids") == "alpha_desc"
    assert _Lists(s, "live", "__fav__:Kids")._current_sort_raw() == "alpha_desc"
    # Chosen since: the folder's own wins, the old one never again.
    s.setValue(folder_sort_key("Kids"), "global")
    assert folder_choice(s, "Kids") == "global"
    assert folder_choice(s, "Other") == "global"


def test_a_favourites_list_names_its_order_the_persons_own(tmp_path):
    s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    fav = dict(_Lists(s, "live", "__fav__:Sport")._sort_options())
    plain = dict(_Lists(s, "live", "12")._sort_options())
    assert fav["default"] == tr("sort_own") and plain["default"] == tr("sort_provider")
    assert fav["global"] == tr("sort_as_all", order=tr("sort_own"))
    assert plain["global"] == tr("sort_as_all", order=tr("sort_provider"))
    assert fav["alpha_asc"] == plain["alpha_asc"] == tr("sort_az")
    assert order_words("default", own=True) == tr("sort_own")
    assert order_words("default") == tr("sort_provider")


def test_the_lists_sort_by_the_name_shown(tmp_path):
    s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    lists = _Lists(s, "live", "12")
    renamed = {"2": "Alfa"}
    lists._display_name_fn = lambda: (lambda it: renamed.get(it["id"], it["name"]))
    rows = [{"id": "1", "name": "Beta"}, {"id": "2", "name": "Zulu"}, {"id": "3", "name": "Gamma"}]
    assert [r["id"] for r in lists._sorted(rows, "alpha_asc")] == ["2", "1", "3"]
    assert [r["id"] for r in lists._sorted(rows, "alpha_desc")] == ["3", "1", "2"]
    assert lists._sorted(rows, "default") is rows


# -- the page -----------------------------------------------------------------------------

def _cards():
    return [Card(key=f"k{i}", title=t) for i, t in enumerate(["b", "a", "c"])]


def test_the_header_offers_the_folders_sort_and_says_when_titles_are_not_dragged():
    page = MittPage()
    page.resize(900, 700)
    page.show()
    h = page.place.header
    picked = []
    page.folder_sort_changed.connect(picked.append)
    opts = [("global", "As all (Your own order)"), ("default", "Your own order"),
            ("alpha_asc", "A→Z")]
    page.set_folder_sort(opts, "global", "Your own order", True)
    page.set_tab("overview")
    assert not h.sort_btn.isVisibleTo(page)               # the overview: no sort
    page.set_tab("folders")
    assert h.sort_btn.isVisibleTo(page)
    assert [a.text() for a in h._sort_menu.actions() if a.text()] == [w for _k, w in opts]
    assert h.sort_key() == "global"
    assert tr("mitt_sort_no_drag") not in h.sort_btn.toolTip()
    assert h.sort_btn.accessibleName() and h.sort_btn.accessibleDescription() == ""
    # Picked: said once the menu is done with.
    h._sort_picked("alpha_asc")
    assert picked == []
    app.processEvents()
    assert picked == ["alpha_asc"]
    # Sorted by the window: the tooltip and a screen reader say the titles
    # are not dragged into a new order.
    page.set_folder_sort(opts, "alpha_asc", "A→Z", False)
    assert h.sort_key() == "alpha_asc"
    assert tr("mitt_sort_no_drag") in h.sort_btn.toolTip()
    assert h.sort_btn.accessibleDescription() == tr("mitt_sort_no_drag")
    page.set_folder_sort(opts, "default", "Your own order", True)
    assert tr("mitt_sort_no_drag") not in h.sort_btn.toolTip()
    page.set_tab("overview")
    assert not h.sort_btn.isVisibleTo(page)
    h._sort_picked("alpha_asc")                           # not while the overview shows
    app.processEvents()
    assert picked == ["alpha_asc"]
    page.close()
    page.deleteLater()
    app.processEvents()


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
    page.close()
    page.deleteLater()
    app.processEvents()


# -- in the real window -------------------------------------------------------------------

_CHILD = r"""
import faulthandler, json, os, tempfile, time
faulthandler.dump_traceback_later(240, exit=True)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings, Qt
from PyQt6.QtWidgets import QApplication, QMenu

_tmp = tempfile.mkdtemp()
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, _tmp)

from dopeiptv import i18n
from dopeiptv.core import mitt
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.i18n import tr
from dopeiptv.providers import epg as epgmod
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import main_window as mw_mod
from dopeiptv.ui.mw_mitt import LOOSE
from dopeiptv.ui.mw_sort import folder_sort_key

i18n.set_language("en")
QMenu.exec = lambda self, *a, **k: None
app = QApplication.instance() or QApplication([])
epgmod.XmltvGuide.PARSE_ELSEWHERE = False
epgmod.XmltvGuide._download = lambda self: (_ for _ in ()).throw(OSError("offline"))
mw_mod.launch_window = lambda *a, **k: None

settings = QSettings(os.path.join(_tmp, "s.ini"), QSettings.Format.IniFormat)
store = PlaylistStore(settings)
store.add({"id": "pa", "name": "Pirat", "kind": "xtream", "server": "http://pa.invalid",
           "username": "u", "password": "p", "epg_url": "", "refresh": "never"})
store.add({"id": "pb", "name": "Nordic", "kind": "xtream", "server": "http://pb.invalid",
           "username": "u", "password": "p", "epg_url": "", "refresh": "never"})
store.set_active("pa")
settings.setValue(folder_sort_key("Sport"), "upside-down")   # not one of ours: as every list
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
w.movie_favs.add("Sport", {"stream_id": 40, "name": "Ugglan", "category_id": "m1"})
w.movie_favs.add("Sport", {"stream_id": 41, "name": "Anden", "category_id": "m1"})
own.setValue("favorites_pb", json.dumps({
    "Sport": [{"stream_id": 77, "name": "Nordic Sport", "category_id": "n"},
              {"stream_id": 78, "name": "Delta Sport", "category_id": "n"}]}))

# -- TV's ★ Sport: the person's own order is named so; picked A-Z there ---------------------
w._show_place("tv")
w._fav_folders_changed()
def cat_data():
    return [w.cat_list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(w.cat_list.count())]
settle(lambda: "__fav__:Sport" in cat_data(), what="the folder in TV's categories")
w.cat_list.setCurrentRow(cat_data().index("__fav__:Sport"))
settle(lambda: w.list_model.rowCount() == 3, what="TV's ★ Sport")
box = w.sort_box
words = {box.itemData(i): box.itemText(i) for i in range(box.count())}
assert words["default"] == tr("sort_own"), words
assert words["global"] == tr("sort_as_all", order=tr("sort_own")), words
assert w._current_sort_raw() == "global"                    # the junk: as every list
tv_names = lambda: [w.channel_display_name(w.list_model.item_at(r)) for r in range(w.list_model.rowCount())]
assert tv_names() == ["Zeta Sport", "beta sport", "Alfa Sport"], tv_names()
w._place_tv_sort("alpha_asc")
settle(lambda: tv_names()[0] == "Alfa Sport", what="TV sorted")
assert tv_names() == ["Alfa Sport", "beta sport", "Zeta Sport"], tv_names()
assert settings.value(folder_sort_key("Sport")) == "alpha_asc"
# Another category keeps its own order as before.
w.cat_list.setCurrentRow(0)
settle(lambda: w._current_cat != "__fav__:Sport", what="All")
assert w._current_sort_raw() == "global"
assert dict((box.itemData(i), box.itemText(i)) for i in range(box.count()))["default"] \
    == tr("sort_provider")

# -- Home's Sport: the same order, each kind's band kept --------------------------------------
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
h = page.place.header
assert h.sort_key() == "alpha_asc"
assert [a.text() for a in h._sort_menu.actions() if a.text()][:2] == [
    tr("sort_as_all", order=tr("sort_own")), tr("sort_own")]
assert titles() == ["Alfa Sport", "beta sport", "Delta Sport", "Nordic Sport", "Zeta Sport",
                    "Anden", "Ugglan"], titles()
assert kinds() == ["chan"] * 5 + ["movie"] * 2
assert not page.folder_items.can_reorder and not page.folder_posters.can_reorder
assert tr("mitt_sort_no_drag") in h.sort_btn.toolTip()

# -- a reorder while sorted changes nothing; a drop on a folder still moves ------------------
before = (json.dumps(w.favs.groups, sort_keys=True), own.value("favorites_pb"),
          own.value(mitt.FOLDER_ORDER_KEY))
w._mitt_folder_reorder([page.folder_items.items()[0]], 3)
app.processEvents()
assert (json.dumps(w.favs.groups, sort_keys=True), own.value("favorites_pb"),
        own.value(mitt.FOLDER_ORDER_KEY)) == before

# -- Z-A on Home is Z-A in TV too -------------------------------------------------------------
h._sort_picked("alpha_desc")
settle(lambda: titles()[0] == "Zeta Sport", what="Z-A")
assert titles() == ["Zeta Sport", "Nordic Sport", "Delta Sport", "beta sport", "Alfa Sport",
                    "Ugglan", "Anden"], titles()
assert settings.value(folder_sort_key("Sport")) == "alpha_desc"
zeta = page.folder_items.items()[0]
w._mitt_folder_drop([zeta], LOOSE)
settle(lambda: "Zeta Sport" not in titles(), what="dropped on the loose favourites")
assert 3 in [r["stream_id"] for r in w.favs.groups.get("all", [])]

# -- the person's own order: as it was dragged, and dragged again -----------------------------
h._sort_picked("default")
settle(lambda: titles()[0] == "beta sport", what="own order")
assert titles() == ["beta sport", "Alfa Sport", "Nordic Sport", "Delta Sport", "Ugglan", "Anden"]
assert page.folder_items.can_reorder and tr("mitt_sort_no_drag") not in h.sort_btn.toolTip()
w._mitt_folder_reorder([page.folder_items.items()[1]], 0)
settle(lambda: titles()[0] == "Alfa Sport", what="reordered")
# What every list follows (Settings' order) where the folder has none of its own.
h._sort_picked("global")
settings.setValue("sort_order", "alpha_desc")
w._mitt_folders_fill()
settle(lambda: titles()[0] == "Nordic Sport", what="as every list")
assert h.sort_key() == "global"
print("HOME_SORT_OK", flush=True)
os._exit(0)
"""


def test_the_sort_in_the_real_window():
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONPATH=_REPO_ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""))
    r = subprocess.run([sys.executable, "-c", _CHILD], cwd=_REPO_ROOT, env=env,
                       capture_output=True, text=True, timeout=240)
    assert "HOME_SORT_OK" in r.stdout, (r.stdout[-3000:], r.stderr[-6000:])
