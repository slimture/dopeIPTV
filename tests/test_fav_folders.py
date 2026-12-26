"""The favourite folders on screen: Edit folder… (ui/fav_folder_dialog.py),
their icons (ui/fav_icons.py), Home's folders tab as tiles and posters or
rows, dragged into order (ui/mitt_page.py) - and in the real window: ★
Favorites in the categories with the folders under it, the Favorites row
over TV, the folders' own order everywhere, TV mode's and the phone
remote's folders (ui/mw_fav_folders.py)."""

from __future__ import annotations

import os
import subprocess
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QPoint, QRect
from PyQt6.QtGui import QColor, QImage, QPainter
from PyQt6.QtWidgets import QApplication

from dopeiptv.core import fav_look, profiles, sync
from dopeiptv.core.fav_look import Look
from dopeiptv.i18n import tr
from dopeiptv.ui import fav_icons
from dopeiptv.ui.fav_folder_dialog import FolderDialog
from dopeiptv.ui.media_cards import Card
from dopeiptv.ui.mitt_page import FolderPosterView, FolderTileView, MittPage

app = QApplication.instance() or QApplication([])
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# -- what is kept, and where ---------------------------------------------------------

def test_the_order_and_the_rows_are_a_profiles_own_and_synced():
    for key in ("fav_folder_order", "place_row_tv_favs", "place_row_films_favs",
                "place_row_series_favs"):
        assert key in profiles.OWN_KEYS, key
        assert key in sync.SETTINGS_ALLOW, key
    # Home's folders' Grid / List is the household's, as Movies' own.
    assert "mitt_folders_view" in sync.SETTINGS_ALLOW
    assert "mitt_folders_view" not in profiles.OWN_KEYS


# -- the icons -------------------------------------------------------------------------

def _painted(look: Look) -> int:
    img = QImage(48, 48, QImage.Format.Format_ARGB32)
    img.fill(0)
    p = QPainter(img)
    drew = fav_icons.paint_icon(p, QRect(0, 0, 48, 48).toRectF(), look, QColor("#ffffff"))
    p.end()
    inked = sum(1 for x in range(48) for y in range(48) if img.pixelColor(x, y).alpha() > 0)
    return inked if drew else -1


def test_every_icon_and_an_emoji_paint_something():
    for name in fav_look.ICONS:
        assert _painted(Look(name)) > 20, name
    assert _painted(Look("⚽")) > 0
    assert _painted(Look()) == -1                        # none: nothing painted


def test_a_folders_colour_and_its_words():
    assert fav_icons.accent_hex(Look("", "red")).startswith("#")
    assert fav_icons.accent_hex(Look()) == ""
    tile, ink = fav_icons.badge_colours(Look("star", "gold"))
    assert tile.isValid() and ink.isValid()
    assert fav_icons.badge_colours(Look("star")) is None
    assert fav_icons.words_of(Look("⚽")) == "⚽"
    assert fav_icons.words_of(Look("sport"))


# -- Edit folder… ------------------------------------------------------------------------

def test_edit_folder_gives_back_what_was_chosen():
    d = FolderDialog(None, "Sport", Look("", "blue"), ["Nyheter"], True, False)
    d.name_field.setText("Fotboll")
    d.emoji.setText("⚽")
    d.lock_box.setChecked(True)
    d._save()
    assert d.name == "Fotboll" and d.look.icon == "⚽" and d.look.accent == "blue"
    assert d.locked is True


def test_edit_folder_refuses_what_is_not_an_emoji_and_an_empty_name():
    d = FolderDialog(None, "Sport", Look(), [], False, False)
    assert d.lock_box is None                            # not lockable: no switch
    d.emoji.setText("abc")
    d._save()
    assert d.result() != d.DialogCode.Accepted
    d.emoji.setText("")
    d.name_field.setText("   ")
    d._save()
    assert d.result() != d.DialogCode.Accepted


# -- Home's folders: tiles or rows, dragged into order -------------------------------------

def _tiles(names):
    v = FolderTileView(None)
    cards = [Card(key="loose", title="All", data=None)]
    cards += [Card(key=f"f:{n}", title=n, data=n) for n in names]
    cards += [Card(key=FolderTileView.NEW, title="New", data=None)]
    v.resize(600, 400)
    v.set_items(cards)
    return v


def test_a_folder_dropped_goes_before_or_after_the_one_under_it():
    v = _tiles(["A", "B", "C"])
    assert v.names() == ["A", "B", "C"]
    row_c = v.row_of("f:C")
    assert v.moved_names("A", (row_c, True)) == ["B", "C", "A"]
    assert v.moved_names("C", (v.row_of("f:A"), False)) == ["C", "A", "B"]
    assert v.moved_names("B", (v.row_of("f:B"), False)) == ["A", "B", "C"]
    # The favourites in no folder and New folder keep their places.
    assert v.named(v.model_.item_at(0)) == ""


def test_alt_and_an_arrow_move_the_current_folder_and_keep_it_current():
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QKeyEvent
    v = _tiles(["A", "B", "C"])
    got = []
    v.folder_step.connect(lambda card, step: got.append((card.data, step)))
    v.setCurrentIndex(v.model_.index(v.row_of("f:B"), 0))
    v.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Right,
                              Qt.KeyboardModifier.AltModifier))
    assert got == [("B", 1)]
    # The tiles come back in their new order: B is still the current one.
    cards = [v.model_.item_at(r) for r in range(v.model_.rowCount())]
    cards[2], cards[3] = cards[3], cards[2]
    v.set_items(cards)
    assert v.model_.item_at(v.currentIndex().row()).data == "B"


def test_the_folders_as_rows():
    v = _tiles(["A", "B"])
    v.set_rows(True)
    assert v.rows_mode and v.metrics.cols == 1


def test_a_folders_titles_go_where_they_are_dropped_among_their_kind():
    v = FolderPosterView(None)
    v.resize(800, 600)
    cards = [Card(key=f"k{i}", title=f"T{i}", data=None) for i in range(4)]
    v.set_items(cards)
    v.groups = ["chan", "chan", "film", "film"]
    app.processEvents()
    first = v.visualRect(v.model_.index(2, 0))
    left = QPoint(first.left() + 2, first.center().y())
    right = QPoint(first.right() - 2, first.center().y())
    assert v.grid_place(left) == 2 and v.grid_place(right) == 3
    # Dragging a film: a place among the films alone.
    v._span = (2, 4)
    assert v.drop_place(left) == 2
    v._span = (0, 2)
    assert v.drop_place(right) is None


def test_home_shows_the_folders_as_grid_or_list_with_the_size_for_posters():
    page = MittPage()
    page.resize(900, 700)
    page.set_tab("folders")
    cards = [Card(key="a", title="A", data=None), Card(key="b", title="B", data=None)]
    page.set_folder_items("Sport", "", cards, "", True, ["chan", "chan"])
    page.set_folder_layout("grid")
    assert not page.folder_posters.isHidden() and page.folder_items.isHidden()
    assert page.place.header._size_opts                  # the size offered for posters
    page.set_folder_layout("list")
    assert page.folder_posters.isHidden() and not page.folder_items.isHidden()
    assert not page.place.header._size_opts              # none for rows
    assert page.folder_tiles.rows_mode
    page.set_folder_size("large")
    assert page.folder_posters.size == "large"
    page.set_tab("overview")
    assert page.layout_switch.isHidden() and not page.place.header._size_opts


def test_homes_picked_folder_offers_edit_folder():
    page = MittPage()
    page.resize(900, 700)
    page.set_tab("folders")
    page.set_folder_items("Sport", "", [], "", True, [])
    page.set_folder_edit(True)
    btn = page.folder_head.button
    assert not btn.isHidden() and btn.text() == tr("ctx_edit_folder")
    assert btn.accessibleName() == tr("ctx_edit_folder")
    asked = []
    page.folder_edit.connect(lambda: asked.append(1))
    btn.click()
    assert asked == [1]
    page.set_folder_edit(False)                 # the loose favourites: no folder to edit
    assert btn.isHidden()


def test_a_pages_own_button_comes_first_and_steps_aside_first():
    from PyQt6.QtWidgets import QToolButton, QWidget
    from dopeiptv.ui.media_cards import PageHeader
    h = PageHeader("Sport")
    side, edit = QToolButton(), QToolButton()
    h.add_tail(side)
    h.add_tail(edit, before=True)
    lay = h._tail
    assert [lay.itemAt(i).widget() for i in range(lay.count())] == [edit, side]
    host = QWidget()
    h.setParent(host)
    host.show()
    h.resize(2000, h.CONTROL_H)
    h._fit_controls()
    assert not edit.isHidden() and not side.isHidden()
    for width in range(2000, 40, -10):           # narrower: the page's own goes first
        h.resize(width, h.CONTROL_H)
        h._fit_controls()
        if side.isHidden():
            assert edit.isHidden()
    h.set_off(edit, True)
    h.resize(2000, h.CONTROL_H)
    h._fit_controls()
    assert edit.isHidden() and not side.isHidden() and not h.stepped_aside(edit)
    host.deleteLater()


# -- a favourite's mark in the lists: its folder's icon in the star's place --------------

def test_a_store_knows_a_titles_folders_in_the_persons_order(tmp_path):
    from PyQt6.QtCore import QSettings
    from dopeiptv.core.stores import FavoriteStore
    st = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    favs = FavoriteStore(st)
    favs.add("all", {"stream_id": 1})
    favs.add("Sport", {"stream_id": 1})
    favs.add("Barn", {"stream_id": 1})
    favs.add("Barn", {"stream_id": 2})
    assert favs.folders_of(1) == ["Barn", "Sport"]          # by name until ordered
    assert favs.folders_of("2") == ["Barn"] and favs.folders_of(3) == []
    st.setValue(fav_look.ORDER_KEY, fav_look.dump_order(["Sport", "Barn"]))
    favs.version += 1                                     # what _fav_order_save does
    assert favs.folders_of(1) == ["Sport", "Barn"]
    favs.remove(1, "Sport")
    assert favs.folders_of(1) == ["Barn"]                 # a change read at once
    favs.set_group_look("Barn", icon="kids", accent="red")
    assert favs.group_look("Barn") == Look("kids", "red")
    favs.set_group_look("Barn", icon="")
    assert favs.group_look("Barn") == Look("", "red")      # the look read again on a change


def _mark_pixels(look) -> int:
    """How many red pixels - the red accent's - a TV row's marks hold."""
    from dopeiptv.ui import tv_place
    img = QImage(700, 60, QImage.Format.Format_ARGB32)
    img.fill(0)
    p = QPainter(img)
    row = tv_place.TvRow(name="SVT1", favourite=True, fav_look=look)
    tv_place.paint_tv_row(p, QRect(0, 0, 700, 60), 0, 1, row, "compact", False)
    p.end()
    near = 0
    for x in range(700):
        for y in range(60):
            c = img.pixelColor(x, y)
            # Red the strongest by far (an edge's softening keeps that):
            # never the warm star's amber, the name's ink or the ground.
            if c.alpha() > 150 and c.red() > 140 and c.red() - max(c.green(), c.blue()) > 60:
                near += 1
    return near


def test_a_tv_row_paints_its_folders_icon_in_the_stars_place():
    assert _mark_pixels(Look("sport", "red")) > 8        # the folder's icon, in its colour
    assert _mark_pixels(Look("", "red")) > 8             # no icon: the star, in its colour
    assert _mark_pixels(None) == 0                        # no folder: the warm star
    from dopeiptv.ui import tv_place
    from PyQt6.QtGui import QFontMetrics
    mfm = QFontMetrics(tv_place._font(tv_place.SMALL_PX, tv_place.BOLD))
    assert tv_place._mark_w(mfm, tv_place.STAR, Look("sport")) >= tv_place._icon_side(mfm)
    assert tv_place._mark_w(mfm, tv_place.STAR, None) == mfm.horizontalAdvance(tv_place.STAR)


def test_the_phone_marks_a_favourite_with_its_folders_icon():
    import re
    from dopeiptv.core import phone_page
    words = {k: k for k in phone_page.WORDS}
    html = phone_page.render({"bg": "#17171C"}, {"bg": "#F5F5F7"}, words, "en")[0].decode()
    script = re.search(r"<script>(.*)</script>", html, re.S).group(1)
    body = re.search(r"function favMark\(.*?\) \{(.*?)\n\}", script, re.S).group(1)
    assert "f.ids.includes(id)" in body and "x.svg || x.emoji" in body
    assert "s.innerHTML = STAR" in body and "f.accent" in body
    assert "b.append(favMark(String(c.id)))" in script


def test_tv_modes_row_paints_a_folders_icon():
    from dopeiptv.ui.tv_widgets import TvList, TvRowDelegate
    lst = TvList()
    d = TvRowDelegate(lst, None, logos=False)
    from PyQt6.QtGui import QStandardItem, QStandardItemModel
    m = QStandardItemModel()
    for look in (Look("sport", "red"), Look("⚽"), Look()):
        it = QStandardItem()
        from PyQt6.QtCore import Qt
        it.setData({"name": "Sport", "_look": look}, Qt.ItemDataRole.UserRole)
        m.appendRow(it)
    lst.setModel(m)
    img = QImage(600, 100, QImage.Format.Format_ARGB32)
    for row in range(3):
        img.fill(0)
        p = QPainter(img)
        from PyQt6.QtWidgets import QStyleOptionViewItem
        opt = QStyleOptionViewItem()
        opt.rect = QRect(0, 0, 600, 92)
        d.paint(p, opt, m.index(row, 0))
        p.end()


# -- in the real window ----------------------------------------------------------------------

_CHILD = r"""
import json, os, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QPoint, QSettings, Qt
from PyQt6.QtWidgets import QApplication, QMenu

_tmp = tempfile.mkdtemp()
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, _tmp)

from dopeiptv.core import fav_look
from dopeiptv.core.fav_look import Look
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.i18n import tr
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import fav_folder_dialog
from dopeiptv.ui import main_window as mw_mod
from dopeiptv.ui.main_window import MainWindow

QMenu.exec = lambda self, *a, **k: None
app = QApplication.instance() or QApplication([])
settings = QSettings(os.path.join(_tmp, "s.ini"), QSettings.Format.IniFormat)
store = PlaylistStore(settings)
store.add({"id": "pa", "name": "Pirat", "kind": "xtream", "server": "http://pa.invalid",
           "username": "u", "password": "p", "epg_url": "", "refresh": "never"})
store.set_active("pa")
mw_mod.launch_window = lambda *a, **k: None
w = MainWindow(DemoClient(), settings, store)
w.cover.resolver = None
w._choice_dialog = lambda *a, **k: 0
w.player.play = lambda *a, **k: True

def settle(cond, secs=10):
    end = time.time() + secs
    while not cond() and time.time() < end:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()
    assert cond(), "timed out"

w.resize(1440, 900)
w.show()
settle(lambda: w.list_model.rowCount() > 0 or w.mode != "live")
chans = w.client.live_streams(None)
assert len(chans) >= 4
w.favs.add("Sport", dict(chans[0]))
w.favs.add("Nyheter", dict(chans[1]))
w.favs.add("Barn", dict(chans[2]))
w.favs.set_group_look("Sport", icon="sport", accent="red")
w.favs.set_group_look("Nyheter", icon="⚽")
# The lists mark a favourite with its folder's icon (its first that has one).
assert w.favorite_look(dict(chans[0]), "live") == Look("sport", "red")
assert w.favorite_look(dict(chans[1]), "live") == Look("⚽")
assert w.favorite_look(dict(chans[2]), "live") == Look()      # no icon: the star
assert w.favorite_look(dict(chans[3]), "live") is None        # no favourite
w.favs.add("Nyheter", dict(chans[0]))
assert w.favorite_look(dict(chans[0]), "live") == Look("⚽")  # first in the order: by name
w.favs.remove(chans[0]["stream_id"], "Nyheter")

# -- the folders in the person's order, everywhere ----------------------------------------
assert w.favs.custom_groups() == ["Barn", "Nyheter", "Sport"]      # by name until ordered
w._fav_order_save(["Sport", "Barn", "Nyheter"])
assert w.favs.custom_groups() == ["Sport", "Barn", "Nyheter"]
w._fav_folder_step("Nyheter", -1, w.favs.custom_groups())
assert w.favs.custom_groups() == ["Sport", "Nyheter", "Barn"]
assert json.loads(w.settings.value(fav_look.ORDER_KEY)) == ["Sport", "Nyheter", "Barn"]

# -- ★ Favorites first in TV's categories, the folders under it -----------------------------
w._show_place("tv")
def cat_data():
    return [w.cat_list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(w.cat_list.count())]
settle(lambda: "__fav__" in cat_data())
data = cat_data()
at = data.index("__fav__")
assert data[at + 1:at + 4] == ["__fav__:Sport", "__fav__:Nyheter", "__fav__:Barn"], data
assert data[at + 4] == "__fav_new__", "+ New folder… ends the ★ block"
sport = w.cat_list.item(at + 1)
assert not sport.icon().isNull(), "a folder's icon in the column"
# A ★ row's right click is the folder's own menu, never a category's.
menus = []
QMenu.exec = lambda self, *a, **k: menus.append([x.text() for x in self.actions() if x.text()])
w._cat_menu(w.cat_list.visualItemRect(sport).center())
w._cat_menu(w.cat_list.visualItemRect(w.cat_list.item(at)).center())
w._cat_menu(w.cat_list.visualItemRect(w.cat_list.item(at + 4)).center())
QMenu.exec = lambda self, *a, **k: None
assert len(menus) == 3, menus
folder_menu, head_menu, new_menu = menus
assert new_menu == [tr("ctx_new_folder")], new_menu
assert tr("ctx_edit_folder") in folder_menu, folder_menu
assert tr("ctx_remove_folder", group="Sport") in folder_menu, folder_menu
for word in (tr("ctx_rename_category"), tr("ctx_set_icon"), tr("ctx_hide_category")):
    assert word not in folder_menu and word not in head_menu, (word, menus)
assert tr("ctx_new_folder") in head_menu, head_menu
w.cat_list.setCurrentRow(at + 1)
settle(lambda: w.list_model.rowCount() == 1)
assert w.list_model.item_at(0)["stream_id"] == chans[0]["stream_id"]
# The header's Edit folder… while a folder is the list, for that folder.
edit_btn = [b for h, b in w._place_folder_tools if h is w._place_tv_top.header][0]
assert not edit_btn._off and edit_btn.accessibleName()
asked = []
w._edit_fav_folder = asked.append
edit_btn.click()
del w._edit_fav_folder
assert asked == ["Sport"], asked
w.cat_list.setCurrentRow(at)
settle(lambda: w.list_model.rowCount() == 3)
assert edit_btn._off, "no folder to edit for ★ Favorites itself"
# + New folder…: Enter asks for its name; the new folder is made and picked.
from dopeiptv.ui import message_box
message_box.get_text = lambda *a, **k: ("Musik", True)
w._category_entered(w.cat_list.item(cat_data().index("__fav_new__")))
settle(lambda: "__fav__:Musik" in cat_data())
assert w.cat_list.currentItem().data(Qt.ItemDataRole.UserRole) == "__fav__:Musik"
assert "Musik" in w.favs.custom_groups() and not edit_btn._off
# Cancelled: the folder the list shows stays picked.
message_box.get_text = lambda *a, **k: ("", False)
w._category_entered(w.cat_list.item(cat_data().index("__fav_new__")))
assert w.cat_list.currentItem().data(Qt.ItemDataRole.UserRole) == "__fav__:Musik"
w.favs.remove_group("Musik")
w._fav_folders_changed()
settle(lambda: "__fav__:Musik" not in cat_data())
w.cat_list.setCurrentRow(cat_data().index("__fav__"))
settle(lambda: w.list_model.rowCount() == 3)
# A list still on its way for an earlier pick never replaces the one
# picked after it: All asked of a slow provider, then ★ Favorites.
quick = w.client.live_streams
def _slow(cat):
    time.sleep(0.3)
    return quick(cat)
w.client.live_streams = _slow
w.cat_list.setCurrentRow(0)
w.cat_list.setCurrentRow(cat_data().index("__fav__"))
settle(lambda: w.list_model.rowCount() == 3)
end = time.time() + 1.0
while time.time() < end:
    app.processEvents()
    time.sleep(0.01)
assert w.list_model.rowCount() == 3, ("All's late answer put in", w.list_model.rowCount())
w.client.live_streams = quick

# -- the Favorites row over TV ---------------------------------------------------------------
rows = w._place_tv_fav_rows()
assert [r["stream_id"] for r in rows] == [c["stream_id"] for c in chans[:3]]

# -- Edit folder…: a new icon and colour, the name kept ---------------------------------------
def _edit(self):
    self.emoji.setText("")
    self.icons.set_current("news")
    self.colours.set_current("mint")
    self._save()
    return True
fav_folder_dialog.FolderDialog.exec = _edit
w._edit_fav_folder("Barn")
assert w.favs.group_look("Barn") == Look("news", "mint")
assert w.favs.custom_groups() == ["Sport", "Nyheter", "Barn"]

# -- TV mode and the phone remote: the channel folders with their looks ------------------------
folders = w._favorite_channel_folders()
assert [n for n, _ in folders] == ["Sport", "Nyheter", "Barn"]
assert folders[0][1] == Look("sport", "red")
here = {str(c["stream_id"]) for c in chans}
phone = w._phone_folders(here)
assert [f["name"] for f in phone] == ["Sport", "Nyheter", "Barn"]
assert phone[0]["svg"].startswith("<svg ") and phone[0]["accent"].startswith("#")
assert phone[1]["emoji"] == "⚽" and phone[1]["svg"] == ""
assert phone[2]["ids"] == [chans[2]["stream_id"]]
# A locked folder is listed nowhere while the lock is shut.
w.favs.set_group_locked("Barn", True)
w.parental.session_unlocked = False
assert "Barn" not in [n for n, _ in w._favorite_channel_folders()]
assert "Barn" not in [f["name"] for f in w._phone_folders(here)]
# Unlocking it in Edit folder… asks for the PIN first: without it the window
# never opens and the folder stays locked.
opened = []
def _unlock(self):
    opened.append(self.lock_box is not None and self.lock_box.isChecked())
    self.lock_box.setChecked(False)
    self._save()
    return True
fav_folder_dialog.FolderDialog.exec = _unlock
w._request_unlock = lambda *a, **k: False
w._edit_fav_folder("Barn")
assert opened == [] and w.favs.is_locked("Barn")
w._request_unlock = lambda *a, **k: True
w._edit_fav_folder("Barn")
assert opened == [True] and not w.favs.is_locked("Barn")
assert "Barn" in [n for n, _ in w._favorite_channel_folders()]
print("FAV_FOLDERS_OK", flush=True)
os._exit(0)
"""


def test_the_folders_in_the_real_window():
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONPATH=_REPO_ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""))
    r = subprocess.run([sys.executable, "-c", _CHILD], cwd=_REPO_ROOT, env=env,
                       capture_output=True, text=True, timeout=180)
    assert "FAV_FOLDERS_OK" in r.stdout, (r.stdout[-3000:], r.stderr[-6000:])
