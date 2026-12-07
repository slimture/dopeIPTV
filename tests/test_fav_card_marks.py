"""A favourite film's or series' mark on the places' cards (ui/media_cards.py:
``item_marks``, ``paint_marks``, ``marks_width``, ``card_a11y``) is its
folder's look as the TV rows have it (mw_fav_folders' ``favorite_look``):
the folder's icon in its colour, a colour alone tinting the star, the plain
warm star for a favourite in no folder of its own, of a folder locked while
the lock is shut or of another source - its title cut to leave room for
it, mirrored right to left, said to a screen reader; and in the real window
the Movies and Series places' cards carry it."""

from __future__ import annotations

import os
import subprocess
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import QRect
from PyQt6.QtGui import QFontMetrics, QImage, QPainter
from PyQt6.QtWidgets import QApplication

from dopeiptv.core.fav_look import Look
from dopeiptv.i18n import tr
from dopeiptv.ui import fav_icons
from dopeiptv.ui import media_cards as mc

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(scope="module")
def app():
    a = QApplication.instance() or QApplication([])
    from dopeiptv.ui import theme as th
    th.apply_theme(theme="graphite")
    return a


class _Window:
    """What item_marks asks of the window."""

    def __init__(self, looks: dict, later=(), with_look: bool = True):
        self.looks, self.later = looks, set(later)
        if not with_look:
            self.favorite_look = None

    def favorite_look(self, row, kind):
        return self.looks.get(row.get("stream_id") or row.get("series_id"))

    def is_favorite_item(self, row, kind):
        return (row.get("stream_id") or row.get("series_id")) in self.looks

    def is_item_on_watchlist(self, row, kind):
        return (row.get("stream_id") or row.get("series_id")) in self.later


def test_item_marks_carry_the_folders_look():
    w = _Window({1: Look("sport", "red"), 2: Look("", "red"), 3: Look(), 4: Look("⚽")},
                later={3})
    assert mc.item_marks(w, {"stream_id": 1}, "vod") == (Look("sport", "red"),)
    assert mc.item_marks(w, {"series_id": 2}, "series") == (Look("", "red"),)
    assert mc.item_marks(w, {"stream_id": 3}, "vod") == (mc.MARK_FAV, mc.MARK_LATER)
    assert mc.item_marks(w, {"stream_id": 4}, "vod") == (Look("⚽"),)
    assert mc.item_marks(w, {"stream_id": 5}, "vod") == ()            # no favourite
    # A window that knows no folders: the plain star, as before.
    plain = _Window({1: Look("sport", "red")}, with_look=False)
    assert mc.item_marks(plain, {"stream_id": 1}, "vod") == (mc.MARK_FAV,)


def test_a_favourites_mark_says_which_look_it_carries():
    assert mc.fav_look_of(mc.MARK_FAV) == Look()
    assert mc.fav_look_of(Look("film", "blue")) == Look("film", "blue")
    assert mc.fav_look_of(mc.MARK_LATER) is None and mc.fav_look_of("bogus") is None


# -- painted ---------------------------------------------------------------------------

def _near(c, hexv: str, tol: int = 40) -> bool:
    from PyQt6.QtGui import QColor
    t = QColor(hexv)
    return (c.alpha() > 200 and abs(c.red() - t.red()) < tol
            and abs(c.green() - t.green()) < tol and abs(c.blue() - t.blue()) < tol)


def _title_image(marks, rtl=False, title="Inception", width=320):
    """A card's title line with *marks* painted; (image, the text shown, the
    title font's metrics)."""
    img = QImage(width, 40, QImage.Format.Format_ARGB32)
    img.fill(0)
    p = QPainter(img)
    f = mc.px_font(mc.TITLE_PX, mc.BOLD)
    p.setFont(f)
    p.setPen(mc.colour("text"))
    align = mc._aligned(rtl)
    shown = mc._title_with_marks(p, QRect(0, 0, width, 40), title, marks, QFontMetrics(f),
                                 int(align), rtl)
    p.end()
    return img, shown, QFontMetrics(f)


def _count(img, hexv) -> int:
    return sum(1 for x in range(img.width()) for y in range(img.height())
               if _near(img.pixelColor(x, y), hexv))


def test_the_cards_mark_is_the_folders_icon_in_its_colour(app):
    blue = fav_icons.accent_hex(Look("", "blue"))
    warn = mc.colour("warn").name()
    img, _shown, _fm = _title_image((Look("sport", "blue"),))
    assert _count(img, blue) > 8, "the folder's icon, in its colour"
    img, _shown, _fm = _title_image((Look("", "blue"),))
    assert _count(img, blue) > 8, "a colour alone: the star in it"
    assert _count(img, warn) == 0
    img, _shown, _fm = _title_image((mc.MARK_FAV,))
    assert _count(img, blue) == 0 and _count(img, warn) > 4, "no folder: the warm star"
    # The icon's shape, not the star: the two marks differ.
    icon, _s, _f = _title_image((Look("sport", "blue"),))
    star, _s, _f = _title_image((Look("", "blue"),))
    assert icon.copy(QRect(0, 0, 320, 40)) != star.copy(QRect(0, 0, 320, 40))


def test_the_mark_goes_after_the_title_mirrored_right_to_left(app):
    blue = fav_icons.accent_hex(Look("", "blue"))
    for rtl in (False, True):
        img, shown, fm = _title_image((Look("sport", "blue"),), rtl=rtl)
        xs = [x for x in range(img.width()) for y in range(img.height())
              if _near(img.pixelColor(x, y), blue)]
        used = fm.horizontalAdvance(shown)
        if rtl:
            assert xs and max(xs) < img.width() - used, "before the title's start, on its left"
        else:
            assert xs and min(xs) >= used, "after the title"


def test_the_title_is_cut_to_leave_room_for_an_icon_mark(app):
    fm = QFontMetrics(mc.px_font(mc.TITLE_PX, mc.BOLD))
    look = Look("sport", "blue")
    assert mc.marks_width(fm, (look,)) == mc.fav_mark_width(fm, look) + mc.MARK_GAP
    assert mc.marks_width(fm, (look,)) >= mc.fav_icon_side(fm) + mc.MARK_GAP
    assert mc.marks_width(fm, (Look("", "blue"),)) == mc.marks_width(fm, (mc.MARK_FAV,))

    class Narrow:
        """A font whose star is narrower than a folder's icon needs."""

        def horizontalAdvance(self, text):  # noqa: N802 - QFontMetrics'
            return 5

        def height(self):
            return 20

    narrow = Narrow()
    assert mc.fav_icon_side(narrow) == 16
    assert mc.marks_width(narrow, (look,)) == 16 + mc.MARK_GAP
    assert mc.marks_width(narrow, (mc.MARK_FAV,)) == 5 + mc.MARK_GAP
    long_title = "The Lord of the Rings: The Return of the King, Extended Edition"
    for marks in ((look,), (look, mc.MARK_LATER)):
        img, shown, fm = _title_image(marks, title=long_title, width=260)
        assert shown != long_title, "cut"
        assert fm.horizontalAdvance(shown) + mc.marks_width(fm, marks) <= 260
    # The TV rows measure by the same rule.
    from dopeiptv.ui import tv_place
    mfm = QFontMetrics(tv_place._font(tv_place.SMALL_PX, tv_place.BOLD))
    assert tv_place._mark_w(mfm, tv_place.STAR, look) == mc.fav_mark_width(mfm, look)


def test_a_card_in_a_view_paints_its_marks_look(app):
    blue = fav_icons.accent_hex(Look("", "blue"))
    for layout in ("poster", "list"):
        counts = []
        for marks in ((), (Look("film", "blue"),)):
            view = mc.CardView(None, layout)
            view.set_items([mc.Card(key="a", title="Dune", marks=marks)])
            view.resize(520, 420)
            view.show()
            for _ in range(5):
                app.processEvents()
            img = view.viewport().grab().toImage()
            counts.append(_count(img, blue))
            view.close()
        assert counts[1] - counts[0] > 8, (layout, counts)


def test_a_screen_reader_hears_the_marks(app):
    card = mc.Card(key="a", title="Dune", marks=(Look("sport", "blue"), mc.MARK_LATER))
    words = mc.card_a11y(card)
    assert tr("sp_favorite") in words and fav_icons.words_of(Look("sport")) in words
    assert tr("sp_watch_later") in words
    plain = mc.card_a11y(mc.Card(key="b", title="Dune", marks=(mc.MARK_FAV,)))
    assert plain == f"Dune, {tr('sp_favorite')}"
    assert mc.card_a11y(mc.Card(key="c", title="Dune")) == "Dune"


# -- in the real window ----------------------------------------------------------------

_CHILD = r"""
import os, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings, Qt
from PyQt6.QtWidgets import QApplication

_tmp = tempfile.mkdtemp()
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, _tmp)

from dopeiptv.core.fav_look import Look
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import main_window as mw_mod
from dopeiptv.ui.main_window import MainWindow
from dopeiptv.ui.media_cards import MARK_FAV, item_marks
from dopeiptv.ui.series_place import SeriesCard

app = QApplication.instance() or QApplication([])
settings = QSettings(os.path.join(_tmp, "s.ini"), QSettings.Format.IniFormat)
mw_mod.launch_player = lambda *a, **k: None
w = MainWindow(DemoClient(), settings)
w.cover.resolver = None
if w.player is not None:
    w.player.play = lambda *a, **k: True


def settle(cond, secs=10, what=""):
    end = time.time() + secs
    while not cond() and time.time() < end:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()
    assert cond(), "timed out: " + what


c = w.client
c.vod_categories = lambda: [{"category_id": "10", "category_name": "Drama"}]
films = [{"stream_id": 300 + i, "name": f"Film {i}", "category_id": "10",
          "container_extension": "mkv"} for i in range(4)]
c.vod_streams = lambda cat=None: [f for f in films if cat in (None, "10")]
w.movie_favs.add("Kino", dict(films[0]))
w.movie_favs.set_group_look("Kino", icon="film", accent="red")
w.movie_favs.add("Rött", dict(films[1]))
w.movie_favs.set_group_look("Rött", accent="red")
w.movie_favs.add("all", dict(films[2]))
series = {"series_id": 77, "name": "Serien", "category_id": "20"}
w.series_favs.add("Serier", dict(series))
w.series_favs.set_group_look("Serier", icon="⚽", accent="blue")

# The marks the cards are given: the folder's look, as the TV rows'.
assert item_marks(w, films[0], "vod") == (Look("film", "red"),)
assert item_marks(w, films[1], "vod") == (Look("", "red"),)          # a colour alone
assert item_marks(w, films[2], "vod") == (MARK_FAV,)                 # no folder: the star
assert item_marks(w, films[3], "vod") == ()
assert item_marks(w, series, "series") == (Look("⚽", "blue"),)

# The Movies place's cards carry it as they paint.
w.resize(1440, 900)
w.show()
settle(lambda: w.list_model.rowCount() > 0, what="first list")
assert w._show_place("films") is True
view = w._pf_view
settle(lambda: view.model_.rowCount() == 4, what="the films")
view.viewport().repaint()
app.processEvents()
by_key = {card.key: card for card in view.items()}
assert by_key["300"].marks == (Look("film", "red"),), by_key["300"].marks
assert by_key["301"].marks == (Look("", "red"),), by_key["301"].marks
assert by_key["302"].marks == (MARK_FAV,), by_key["302"].marks
assert by_key["303"].marks == (), by_key["303"].marks

# The Series place's cards likewise.
card = SeriesCard(key="77", title="Serien", data=dict(series))
w._place_series_fill(card, False)
assert card.marks == (Look("⚽", "blue"),), card.marks

# A folder locked while the lock is shut: the plain star, never its look.
w.movie_favs.set_group_locked("Kino", True)
w.series_favs.set_group_locked("Serier", True)
w.parental.session_unlocked = False
assert item_marks(w, films[0], "vod") == (MARK_FAV,)
card = SeriesCard(key="77", title="Serien", data=dict(series))
w._place_series_fill(card, False)
assert card.marks == (MARK_FAV,), card.marks
view.viewport().repaint()
app.processEvents()
assert {c.key: c for c in view.items()}["300"].marks == (MARK_FAV,)
w.parental.session_unlocked = True
assert item_marks(w, films[0], "vod") == (Look("film", "red"),)

# Another source's row: its own source's plain star, never this one's folder.
w._xs_is_favorite = lambda it: True
assert item_marks(w, dict(films[0], _xs="pb"), "vod") == (MARK_FAV,)

# A folder's look changed: the cards drawn again, not only where a window lay.
asked = []
port = view.viewport()
real = port.update
port.update = lambda *a: asked.append(1) or real(*a)
w._fav_after_change()
assert asked, "the Movies place's cards drawn again"
print("FAV_CARD_MARKS_OK", flush=True)
os._exit(0)
"""


def test_the_places_cards_carry_the_folders_look_in_the_window():
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONPATH=_REPO_ROOT)
    r = subprocess.run([sys.executable, "-c", _CHILD], cwd=_REPO_ROOT, env=env,
                       capture_output=True, text=True, timeout=180)
    assert "FAV_CARD_MARKS_OK" in r.stdout, (r.stdout[-3000:], r.stderr[-6000:])
