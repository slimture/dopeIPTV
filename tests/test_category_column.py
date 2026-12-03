"""The category column of TV, Movies and Series (ui/mw_lists.py ``_own_row``,
ui/channel_list.py ``CategoryColorDelegate``): every row keeps an icon's
place - a drawn mark, a flag, or empty - so every row's words begin on one
line; the app's own rows are marked with icons the app draws, never an emoji
in their words (Every source's layers, Recently added's sparkle, Continue
watching, the series followed, ★ Favorites' star in gold); a folder's icon
stands right under Favorites' words. The order: All, Every source, Continue
watching, Recently added, Following, ★ Favorites and its folders - then a
hairline, then the provider's categories. A theme changed draws the marks in
its ink; the star reads on every theme's sidebar."""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

from dopeiptv.core import fav_look

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.mark.parametrize("name", list(fav_look.MARKS))
def test_every_mark_parses_and_stays_on_its_grid(name):
    shapes = fav_look.shapes(name)
    assert shapes
    for shape in shapes:
        if shape[0] == "p":
            ops = fav_look.path_ops(shape[1])
            assert ops and ops[0][0] == "M"
            points = [v for op in ops for v in op[1:]]
            assert all(0.5 <= v <= 23.5 for v in points), (name, shape[1])
        else:
            _k, cx, cy, r = shape
            assert 0.5 <= cx - r and cx + r <= 23.5 and 0.5 <= cy - r and cy + r <= 23.5


def test_a_mark_is_never_a_folders_icon():
    # The app's marks are its own rows'; a folder's icon is one of ICONS.
    assert not set(fav_look.MARKS) & set(fav_look.ICONS)
    for name in fav_look.MARKS:
        assert fav_look.clean_icon(name) == ""
        assert not fav_look.look_of({"icon": name}).drawn


def test_the_star_reads_on_every_themes_sidebar():
    pytest.importorskip("PyQt6")
    from dopeiptv.ui import fav_icons, theme
    try:
        for key in theme.THEMES:
            theme.apply_theme(theme=key)
            ink = fav_icons.mark_ink("star")
            assert theme.contrast(ink, theme.P["side"]) >= fav_icons.STAR_CONTRAST, (key, ink)
            assert fav_icons.mark_ink("layers") == theme.P["text2"]
        # On a dark sidebar the gold itself.
        theme.apply_theme(theme="graphite")
        assert fav_icons.mark_ink("star") == theme.ACCENTS["gold"][1]
    finally:
        theme.apply_theme()


_CHILD = r"""
import os, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings, Qt
from PyQt6.QtWidgets import QApplication, QStyle, QStyleOptionViewItem

_tmp = tempfile.mkdtemp()
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, _tmp)

from dopeiptv.core import every_source as es
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import main_window as mw_mod, theme
from dopeiptv.ui.channel_list import INDENT_ROLE, OWN_ROLE
from dopeiptv.ui.main_window import MainWindow
from dopeiptv.ui.mw_fav_folders import FAV_NEW

app = QApplication.instance() or QApplication([])
settings = QSettings(os.path.join(_tmp, "s.ini"), QSettings.Format.IniFormat)
theme.apply_theme(settings)
app.setStyleSheet(theme.build_style())
store = PlaylistStore(settings)
for sid, name in (("pa", "Pirat"), ("pb", "Nordic")):     # two sources: Every source
    store.add({"id": sid, "name": name, "kind": "xtream", "server": f"http://{sid}.invalid",
               "username": "u", "password": "p", "epg_url": "", "refresh": "never"})
store.set_active("pa")
mw_mod.launch_player = lambda *a, **k: None                  # never a real mpv
w = MainWindow(DemoClient(), settings, store)
w.cover.resolver = None
w.client.lists_recent = True

def idle(secs):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)

w.resize(1440, 900)
w.show()
idle(1.0)
chans = w.client.live_streams(None)
for c in chans[:2]:
    w.favs.add("all", dict(c))
w.favs.add("Sport", dict(chans[0]))
w.favs.set_group_look("Sport", icon="trophy", accent="purple")
w._show_place("tv")
idle(0.6)
w._load_categories()
idle(0.5)

cl = w.cat_list
delegate = cl.itemDelegate()
items = [cl.item(i) for i in range(cl.count())]
data = [it.data(Qt.ItemDataRole.UserRole) for it in items]

# The order: the app's own rows, then the provider's.
assert data[:6] == [None, es.CATEGORY, "__recent__", "__fav__", "__fav__:Sport", FAV_NEW], data
assert len(data) > 6, data
own = [bool(it.data(OWN_ROLE)) for it in items]
assert own == [True] * 6 + [False] * (len(items) - 6), own

# Drawn marks, never an emoji or a star in the words.
for it in items:
    assert not any(ch in it.text() for ch in "★📺🆕🔔▶"), it.text()
assert [items[i].data(OWN_ROLE) for i in (1, 2, 3)] == ["layers", "sparkle", "star"]
assert all(not items[i].icon().isNull() for i in (1, 2, 3))
assert items[0].icon().isNull()                              # All: an empty place

def rects(i):
    index = cl.model().index(i, 0)
    opt = QStyleOptionViewItem()
    opt.initFrom(cl)
    opt.rect = cl.visualRect(index)
    delegate.initStyleOption(opt, index)
    style = cl.style()
    deco = style.subElementRect(QStyle.SubElement.SE_ItemViewItemDecoration, opt, cl)
    text = style.subElementRect(QStyle.SubElement.SE_ItemViewItemText, opt, cl)
    return deco, text

# Every row's words on one line - the folders' set in under Favorites'.
tops = [i for i, it in enumerate(items) if not it.data(INDENT_ROLE)]
lefts = {rects(i)[1].left() for i in tops}
assert len(lefts) == 1, [(items[i].text(), rects(i)[1].left()) for i in tops]
fav_text = rects(3)[1].left()
sport = 4
indent = items[sport].data(INDENT_ROLE)
icon_left = rects(sport)[0].left() + indent
assert abs(icon_left - fav_text) <= 1, (icon_left, fav_text)

# The hairline under the last of the app's own rows alone.
ruled = [i for i in range(cl.count()) if delegate._ruled(cl.model().index(i, 0))]
assert ruled == [5], ruled
h_ruled = delegate.sizeHint(QStyleOptionViewItem(), cl.model().index(5, 0)).height()
h_plain = delegate.sizeHint(QStyleOptionViewItem(), cl.model().index(4, 0)).height()
assert h_ruled > h_plain, (h_ruled, h_plain)
# Folded: under ★ Favorites itself.
w._fav_fold(True)
idle(0.3)
ruled = [i for i in range(cl.count()) if delegate._ruled(cl.model().index(i, 0))]
assert ruled == [3], ruled
w._fav_fold(False)
idle(0.3)

# A theme changed: the marks drawn again, in its ink.
before = {i: cl.item(i).icon().cacheKey() for i in (1, 3)}
w.settings.setValue("theme", "light")
w._apply_theme_now()
idle(0.3)
after = {i: cl.item(i).icon().cacheKey() for i in (1, 3)}
assert all(before[i] != after[i] for i in before), (before, after)
assert cl.item(3).data(OWN_ROLE) == "star"

# Movies: no Every source, no ★ block without a film favourite; the
# hairline under Recently added.
w._show_place("films")
idle(0.6)
mdata = [cl.item(i).data(Qt.ItemDataRole.UserRole) for i in range(cl.count())]
assert mdata[:2] == [None, "__recent__"], mdata
ruled = [i for i in range(cl.count()) if delegate._ruled(cl.model().index(i, 0))]
assert ruled == ([1] if len(mdata) > 2 else []), (ruled, mdata)
print("CATEGORY_COLUMN_OK", flush=True)
os._exit(0)
"""


def test_the_category_column_in_the_window(tmp_path):
    pytest.importorskip("PyQt6")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", XDG_CONFIG_HOME=str(tmp_path))
    proc = subprocess.run([sys.executable, "-c", _CHILD], capture_output=True, text=True,
                          env=env, cwd=_REPO_ROOT, timeout=300)
    assert "CATEGORY_COLUMN_OK" in proc.stdout, (
        f"stdout={proc.stdout[-3000:]!r}\nstderr={proc.stderr[-5000:]!r}")
