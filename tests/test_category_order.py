"""The order of a source's own categories (core/category_order.py, #72):
"Sort categories by" orders the provider's categories by the name each is
shown with - the app's own rows above them never move, Uncategorized stays
last; the column's right-click "Sort categories" is the same setting. And
Popular right now's heading names the category it shows (Movies, Series)."""
from __future__ import annotations

import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from dopeiptv.core import category_order as co
from dopeiptv.core.source_load import NO_CATEGORY

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CATS = [{"category_id": 1, "category_name": "tablo"},
        {"category_id": 2, "category_name": "Doms"},
        {"category_id": NO_CATEGORY, "category_name": "Uncategorized"},
        {"category_id": 3, "category_name": "rakutenUK"},
        {"category_id": 4, "category_name": "doms"},
        {"category_id": 5, "category_name": "  Apsat   localnow "}]


def _ids(rows):
    return [r["category_id"] for r in rows]


def test_the_providers_order_by_default_with_uncategorized_last():
    assert _ids(co.ordered(CATS, co.DEFAULT)) == [1, 2, 3, 4, 5, NO_CATEGORY]
    assert _ids(co.ordered(CATS, "nonsense")) == [1, 2, 3, 4, 5, NO_CATEGORY]


def test_a_to_z_and_z_to_a_ignore_case_and_keep_equal_names_in_order():
    assert _ids(co.ordered(CATS, co.AZ)) == [5, 2, 4, 3, 1, NO_CATEGORY]
    assert _ids(co.ordered(CATS, co.ZA)) == [1, 3, 2, 4, 5, NO_CATEGORY]


def test_the_name_shown_decides_a_renamed_category():
    renamed = {3: "Aardvark TV"}

    def shown(c):
        return renamed.get(c["category_id"], c["category_name"])
    assert _ids(co.ordered(CATS, co.AZ, shown))[0] == 3


def test_what_is_kept_is_read_as_from_outside():
    for good in co.ORDERS:
        assert co.order_of(good) == good
    for bad in (None, "", 5, "ALPHA_ASC", "recent", ["alpha_asc"]):
        assert co.order_of(bad) == co.DEFAULT
    assert co.ordered([None, "x", 3, {"category_id": 9}], co.AZ) == [{"category_id": 9}]


def test_the_setting_syncs_as_sort_lists_by_does():
    from dopeiptv.core import sync
    assert co.KEY in sync.SETTINGS_ALLOW and "sort_order" in sync.SETTINGS_ALLOW


def test_popular_right_now_names_a_providers_category_alone():
    from dopeiptv.i18n import tr
    from dopeiptv.ui.mw_place_films import _PlaceFilmsMixin
    from dopeiptv.ui.mw_place_series import _PlaceSeriesMixin

    films = SimpleNamespace(_current_cat=None, _raw_categories=[
        {"category_id": "7", "category_name": "Drama"}],
        overrides=SimpleNamespace(display_name=lambda _m, _c, name: name))
    title = _PlaceFilmsMixin._pf_popular_title
    films._pf_popular_cat = lambda: _PlaceFilmsMixin._pf_popular_cat(films)
    films._pf_cat_name = lambda: _PlaceFilmsMixin._pf_cat_name(films)
    for cat in (None, "__continue__", "__recent__", "__fav__", "__fav__:Sport"):
        films._current_cat = cat
        assert title(films) == tr("card_popular"), cat
    films._current_cat = "7"
    assert title(films) == tr("card_popular_in", category="Drama")

    item = SimpleNamespace(text=lambda: " Drama ")
    series = SimpleNamespace(cat_list=SimpleNamespace(currentItem=lambda: item))
    stitle = _PlaceSeriesMixin._place_series_popular_title
    for cat in (None, "__continue__", "__recent__", "__followed__", "__fav__", "__fav__:x"):
        assert stitle(series, cat) == tr("card_popular"), cat
    assert stitle(series, "7") == tr("card_popular_in", category="Drama")


_CHILD = r"""
import os, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings, Qt
from PyQt6.QtWidgets import QApplication, QMenu

_tmp = tempfile.mkdtemp()
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, _tmp)

from dopeiptv.core import category_order as co
from dopeiptv.core.source_load import NO_CATEGORY
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.i18n import tr
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import main_window as mw_mod
from dopeiptv.ui.channel_list import OWN_ROLE
from dopeiptv.ui.main_window import MainWindow

app = QApplication.instance() or QApplication([])
settings = QSettings(os.path.join(_tmp, "s.ini"), QSettings.Format.IniFormat)
store = PlaylistStore(settings)
store.add({"id": "pa", "name": "Pirat", "kind": "xtream", "server": "http://pa.invalid",
           "username": "u", "password": "p", "epg_url": "", "refresh": "never"})
store.set_active("pa")
mw_mod.launch_window = lambda *a, **k: None
w = MainWindow(DemoClient(), settings, store)
w.cover.resolver = None
cats = [{"category_id": "1", "category_name": "tablo"},
        {"category_id": "2", "category_name": "doms"},
        {"category_id": "3", "category_name": "rakutenUK"},
        {"category_id": "4", "category_name": "apsat_localnow"},
        {"category_id": NO_CATEGORY, "category_name": "Uncategorized"}]
w.client.live_categories = lambda: [dict(c) for c in cats]

def idle(secs):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)

def provider_rows():
    cl = w.cat_list
    out = []
    for i in range(cl.count()):
        it = cl.item(i)
        if it.data(OWN_ROLE):
            continue
        out.append(str(it.data(Qt.ItemDataRole.UserRole)))
    return out

def settled(want):
    # Given time on a busy computer.
    end = time.time() + 15
    while provider_rows() != want and time.time() < end:
        idle(0.05)
    return provider_rows()

w.resize(1200, 800)
w.show()
idle(0.8)
w._show_place("tv")
idle(0.5)
w._load_categories()
idle(0.6)
assert settled(["1", "2", "3", "4", NO_CATEGORY]) == ["1", "2", "3", "4", NO_CATEGORY], provider_rows()
own_before = [w.cat_list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(w.cat_list.count())
              if w.cat_list.item(i).data(OWN_ROLE)]

# A category picked stays picked as the order changes.
row = next(i for i in range(w.cat_list.count())
           if w.cat_list.item(i).data(Qt.ItemDataRole.UserRole) == "3")
w.cat_list.setCurrentRow(row)
idle(0.3)

# The right-click menu: the setting itself, its three orders, the one in force checked.
menu = QMenu()
w._cat_sort_menu(menu)
sub = menu.actions()[0].menu()
assert menu.actions()[0].text() == tr("ctx_sort_categories")
acts = sub.actions()
assert [a.text() for a in acts] == [tr("sort_provider"), tr("option_sort_az"), tr("option_sort_za")]
assert [a.isChecked() for a in acts] == [True, False, False]
acts[1].trigger()
idle(0.6)
assert settings.value(co.KEY) == co.AZ
assert settled(["4", "2", "3", "1", NO_CATEGORY]) == ["4", "2", "3", "1", NO_CATEGORY], provider_rows()
assert w.cat_list.currentItem().data(Qt.ItemDataRole.UserRole) == "3"
own_after = [w.cat_list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(w.cat_list.count())
             if w.cat_list.item(i).data(OWN_ROLE)]
assert own_after == own_before, (own_before, own_after)

# Renamed: by the name shown. Z to A from Settings' key.
w.overrides.update("live", "1", name="Aardvark")
settings.setValue(co.KEY, co.ZA)
w._cat_order_changed()
idle(0.6)
assert settled(["3", "2", "4", "1", NO_CATEGORY]) == ["3", "2", "4", "1", NO_CATEGORY], provider_rows()
menu2 = QMenu()
w._cat_sort_menu(menu2)
assert [a.isChecked() for a in menu2.actions()[0].menu().actions()] == [False, False, True]

# The flags turned off in Settings: read again at once, the column drawn again.
from dopeiptv.ui import category_flags
assert category_flags.shown()
settings.setValue(category_flags.SHOW_KEY, "false")
w._cat_flags_changed()
assert not category_flags.shown()
assert category_flags.category_flag("SE | Sport") == (None, "SE | Sport")
settings.setValue(category_flags.SHOW_KEY, "true")
w._cat_flags_changed()
assert category_flags.shown()
print("CATEGORY_ORDER_OK", flush=True)
os._exit(0)
"""


def test_the_category_column_in_the_order_chosen(tmp_path):
    pytest.importorskip("PyQt6")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", XDG_CONFIG_HOME=str(tmp_path))
    proc = subprocess.run([sys.executable, "-c", _CHILD], capture_output=True, text=True,
                          env=env, cwd=_REPO_ROOT, timeout=300)
    assert "CATEGORY_ORDER_OK" in proc.stdout, (
        f"stdout={proc.stdout[-3000:]!r}\nstderr={proc.stderr[-5000:]!r}")


def test_the_categories_flags_can_be_turned_off():
    """Settings > Appearance > Lists: "Show flags in the categories" - off,
    no flag for any category and each named as the provider wrote it; a
    radio country's flag is drawn as before (it is the row)."""
    pytest.importorskip("PyQt6.QtGui")
    from types import SimpleNamespace

    from dopeiptv.core import sync
    from dopeiptv.ui import category_flags as cf
    values = {}
    settings = SimpleNamespace(value=lambda k, d=None: values.get(k, d))
    try:
        cf.settle(settings)
        assert cf.shown() and cf.shown_in(None)
        assert cf.category_flag("SE | Sport")[0] == "se"
        assert cf.category_flag("\U0001F1E9\U0001F1EA News") == ("de", "News")
        values[cf.SHOW_KEY] = "false"
        cf.settle(settings)
        assert not cf.shown()
        for name in ("SE | Sport", "\U0001F1E9\U0001F1EA News", "Sweden"):
            assert cf.category_flag(name) == (None, name)
        assert not cf.flag_icon("se").isNull()
        values[cf.SHOW_KEY] = "true"
        cf.settle(settings)
        assert cf.category_flag("SE | Sport")[0] == "se"
    finally:
        cf.settle(None)
    assert cf.SHOW_KEY in sync.SETTINGS_ALLOW
