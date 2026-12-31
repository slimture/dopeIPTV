"""A favourite film's or series' mark on the places' cards (ui/media_cards.py:
``item_marks``, ``paint_marks``, ``marks_width``, ``card_a11y``) is its
folder's look as the TV rows have it (mw_fav_folders' ``favorite_look``):
the folder's icon in its colour, a colour alone tinting the star, the plain
warm star for a favourite in no folder of its own, of a folder locked (in
any store) while the lock is shut or of another source - its title cut to
leave room for it, mirrored right to left, said to a screen reader, its ink
made to read at 3:1 on what each painter paints under it in every theme
(the cards, the TV rows, the channel list's rows and badges: one painter),
a poster's badge's warm star at 7:1; in the real window the Movies and
Series places' cards carry it, and every list of favourites follows the
lock as it is shut or opened, whatever does it."""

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
    # The TV rows measure by the same rule: the star's place as wide as the
    # icon needs, where the star itself is narrower.
    from dopeiptv.ui import tv_place
    assert tv_place._mark_w(narrow, tv_place.STAR, look) == 16
    assert tv_place._mark_w(narrow, tv_place.STAR, Look("", "blue")) == 5
    assert tv_place._mark_w(narrow, tv_place.STAR) == 5
    assert tv_place._mark_w(narrow, tv_place.ARCHIVE, look) == tv_place.ARCHIVE_W


def test_a_card_in_a_view_paints_its_marks_look(app):
    blue = fav_icons.accent_hex(Look("", "blue"))
    for layout in ("poster", "list"):
        counts, images = [], []
        for marks in ((), (Look("film", "blue"),)):
            view = mc.CardView(None, layout)
            view.set_items([mc.Card(key="a", title="Dune", marks=marks)])
            view.resize(520, 420)
            view.show()
            for _ in range(5):
                app.processEvents()
            img = view.viewport().grab().toImage()
            counts.append(_count(img, blue))
            images.append(img)
            view.close()
        # The icon is a few pixels of the folder's colour at a poster's title
        # size: 8 more with DejaVu Sans (CI's), more with Inter.
        assert images[0] != images[1], layout
        assert counts[1] - counts[0] > 4, (layout, counts)


def test_a_screen_reader_hears_the_marks(app):
    card = mc.Card(key="a", title="Dune", marks=(Look("sport", "blue"), mc.MARK_LATER))
    words = mc.card_a11y(card)
    assert tr("sp_favorite") in words and fav_icons.words_of(Look("sport")) in words
    assert tr("sp_watch_later") in words
    plain = mc.card_a11y(mc.Card(key="b", title="Dune", marks=(mc.MARK_FAV,)))
    assert plain == f"Dune, {tr('sp_favorite')}"
    assert mc.card_a11y(mc.Card(key="c", title="Dune")) == "Dune"


def test_an_icon_mark_sits_on_whole_pixels(app):
    """A box centred on half a pixel drew the icon's strokes soft: its
    corner is rounded to a whole pixel."""
    got = []
    real = fav_icons.paint_icon
    fav_icons.paint_icon = lambda p, r, look, ink: got.append(r) or True
    try:
        img = QImage(40, 40, QImage.Format.Format_ARGB32)
        p = QPainter(img)
        fm = QFontMetrics(mc.px_font(mc.TITLE_PX, mc.BOLD))
        side = mc.fav_icon_side(fm)
        mc.paint_fav_mark(p, QRect(0, 0, side + 1, side + 3), Look("sport", "blue"), fm)
        p.end()
    finally:
        fav_icons.paint_icon = real
    assert got and got[0].x() == int(got[0].x()) and got[0].y() == int(got[0].y()), got


# -- readable on every theme -----------------------------------------------------------

def _grounds(th, tv_place) -> set[str]:
    """What a favourite's mark is painted on in this theme: the page, a
    card's hover and selection, a row's surface, hover, selection and the
    one playing - and a row in a colour of its own, any accent's."""
    return {th.P["bg"], th.P["sel"], th.P["hover"], mc.playing_fill().name(),
            *(mc.surface(level).name() for level in (1.0, 1.4, 2.0, tv_place.SELECTED_LEVEL)),
            *(entry[1] for entry in th.ACCENTS.values())}


def _over(top, under: str) -> str:
    """*top* (a colour with alpha) laid over *under*, worked out here - not
    with media_cards.flat, which is what is tested."""
    from PyQt6.QtGui import QColor
    a, u = top.alpha() / 255, QColor(under)
    rgb = ((top.red(), u.red()), (top.green(), u.green()), (top.blue(), u.blue()))
    return "#" + "".join(f"{round(t * a + b * (1 - a)):02x}" for t, b in rgb)


def test_flat_lays_a_veil_over_a_colour(app):
    """A hover's veil over a row's colour as the one colour it makes."""
    from PyQt6.QtGui import QColor
    assert mc.flat(QColor(0, 0, 0, 40), "#ffffff") == "#d7d7d7"      # 255 * 215/255
    assert mc.flat(QColor(255, 255, 255, 40), "#000000") == "#282828"
    assert mc.flat(QColor(255, 255, 255, 40), "#4c8dff") == "#689fff"
    assert mc.flat(QColor(10, 20, 30), "#ffffff") == "#0a141e"       # opaque: itself


def _hue_apart(a, b) -> int:
    d = abs(a.hslHue() - b.hslHue()) % 360
    return min(d, 360 - d)


def test_the_mark_reads_on_every_theme_and_accent(app):
    """The mark's ink - its folder's colour, else the warm one - reads at
    STAR_CONTRAST:1 on whatever it is painted on, in every theme with every
    accent: gold or mint on a light theme moved toward the text until it
    does, as ★ Favorites' star is. A poster's badge has a solid dark disc
    of its own, the same whatever the poster: every folder colour reads on
    it as it is - its own colour, its hue kept, moved no more than needed
    should one ever fall short."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QColor
    from dopeiptv.ui import theme as th
    from dopeiptv.ui import tv_place
    white = QColor(Qt.GlobalColor.white).name()
    looks = [None, Look(), *(Look("", name) for name in th.ACCENTS),
             *(Look("sport", name) for name in th.ACCENTS)]
    need = fav_icons.STAR_CONTRAST
    try:
        for theme_name in th.THEMES:
            for accent in th.ACCENTS:
                th.apply_theme(theme=theme_name, accent=accent)
                for ground in _grounds(th, tv_place):
                    for look in looks:
                        ink = mc.fav_mark_ink(look, ground).name()
                        assert th.contrast(ink, ground) >= need, (
                            theme_name, accent, look, ground, ink)
            disc = mc.badge_disc()
            assert QColor(disc).alpha() == 255 and th.contrast(disc, white) >= mc.BADGE_DEPTH
            for look in looks:
                ink = mc.fav_mark_ink(look, disc, white).name()
                assert th.contrast(ink, disc) >= need, (theme_name, look, disc, ink)
            for name, entry in th.ACCENTS.items():
                own = QColor(entry[1])
                ink = mc.fav_mark_ink(Look("sport", name), disc, white)
                assert _hue_apart(ink, own) <= 4, (theme_name, name, disc, ink.name())
                # As the palette is, every folder colour as it is on the badge.
                assert ink.name() == own.name(), (theme_name, name, disc, ink.name())
    finally:
        th.apply_theme(theme="graphite")


def test_the_mark_is_judged_on_the_surface_under_it(app, monkeypatch):
    """Each painter hands the mark the colour it painted under it: a TV
    row's surface, hover, selection, the one playing or its own colour
    (veiled on hover); a card's page, hover or selection tile; a list row's
    surface; the channel list's row likewise."""
    from PyQt6.QtCore import QModelIndex
    from PyQt6.QtGui import QColor
    from PyQt6.QtWidgets import QStyle
    from dopeiptv.ui import theme as th
    from dopeiptv.ui import tv_place
    from dopeiptv.ui.channel_list import ChannelDelegate
    seen: list[str] = []

    def record(p, box, look, fm, ground="", *a, **k):
        seen.append(ground)
    monkeypatch.setattr(tv_place, "paint_fav_mark", record)
    monkeypatch.setattr(mc, "paint_fav_mark", record)
    look = Look("sport", "gold")
    tint = th.ACCENTS["teal"][1]
    rows = [({}, {}, mc.surface(1.0).name()),
            ({}, {"hover": True}, mc.surface(2.0).name()),
            ({}, {"selected": True}, mc.surface(tv_place.SELECTED_LEVEL).name()),
            ({"playing": True}, {}, mc.playing_fill().name()),
            ({"tint_bg": tint}, {}, QColor(tint).name()),
            ({"tint_bg": tint}, {"hover": True}, _over(tv_place._veil(tint), tint))]
    # A wide pane (the name in its column) and a narrow one (the name over
    # what is on, beside=True), compact and airy (two lines) alike.
    assert 400 < tv_place.NARROW_FROM < 900
    for width in (900, 400):
        for density in ("compact", "airy"):
            height = tv_place.tv_row_height(density, False)
            for fields, state, want in rows:
                seen.clear()
                img = QImage(width, height, QImage.Format.Format_ARGB32)
                p = QPainter(img)
                row = tv_place.TvRow(name="Kanal Ett", number="1", favourite=True,
                                     fav_look=look, **fields)
                tv_place.paint_tv_row(p, QRect(0, 0, width, height), 1, 3, row, density,
                                      False, **state)
                p.end()
                assert seen == [want], (width, density, fields, state, seen, want)
    # The cards: the page under a poster's title, the tile once it is chosen;
    # a list's row its surface.
    for layout, plain, chosen in (("poster", th.P["bg"], mc.surface(2.0).name()),
                                  ("list", mc.surface(1.0).name(), mc.colour("sel").name())):
        view = mc.CardView(None, layout)
        view.set_items([mc.Card(key="a", title="Dune", marks=(look,))])
        view.resize(520, 420)
        view.move(700, 600)                     # not under the pointer: no hover
        view.show()
        for _ in range(3):
            app.processEvents()
        seen.clear()
        view.viewport().repaint()
        assert [QColor(g).name() for g in seen] == [QColor(plain).name()], (layout, seen, plain)
        view.setCurrentIndex(view.model_.index(0, 0))
        view.selectionModel().select(view.model_.index(0, 0),
                                     view.selectionModel().SelectionFlag.ClearAndSelect)
        seen.clear()
        view.viewport().repaint()
        assert [QColor(g).name() for g in seen] == [QColor(chosen).name()], (layout, seen, chosen)
        view.setCurrentIndex(QModelIndex())
        view.close()
    # The channel list's rows: a film's row painted, plain and chosen.
    from types import SimpleNamespace
    from PyQt6.QtWidgets import QStyleOptionViewItem, QWidget
    from dopeiptv.ui import channel_list
    from dopeiptv.ui.channel_list import ChannelListModel

    class _Settings(dict):
        def value(self, key, default=None):
            return self.get(key, default)

    monkeypatch.setattr(channel_list, "paint_fav_mark", record)
    host = QWidget()
    host.settings = _Settings()
    host._playing_key = host._playing_group = None
    host.item_tint = lambda *a: (None, tint)
    host.channel_display_name = lambda it: it["name"]
    host.channel_stream_info = lambda *a: ""
    host.cover = SimpleNamespace(cover_url=lambda *a: "", should_fetch=lambda *a: False)
    host.watched_source = lambda *a: None
    host.is_item_on_watchlist = lambda *a: False
    host.is_favorite_item = lambda *a: True
    host.favorite_look = lambda *a: look
    host._timeshift_days = lambda *a: 0
    host.xmltv = SimpleNamespace(now_for=lambda *a: None)
    host._chno_shown = lambda it: "7"
    delegate = ChannelDelegate(host, "medium")
    sel, hover = QStyle.StateFlag.State_Selected, QStyle.StateFlag.State_MouseOver
    none = QStyle.StateFlag.State_None
    # (the row's colour, what it is painted as, that with a hover's veil):
    # "#fff" and "red" as Qt reads them, one it does not read painted black.
    tints = ((tint, QColor(tint).name(), _over(ChannelDelegate._hover_overlay(tint), tint)),
             ("#fff", "#ffffff", "#d7d7d7"), ("red", "#ff0000", "#ff2828"),
             ("zzz", "#000000", "#282828"), ("", th.P["bg"], th.P["hover"]))
    for kind, row in (("vod", {"name": "Dune", "stream_id": 1}),
                      ("fav", {"name": "Kanal Ett", "stream_id": 2})):
        model = ChannelListModel()
        model.set_items([row], kind)
        for colour_of, painted, veiled in tints:
            host.item_tint = lambda *a, t=colour_of: (None, t)
            for state, want in ((none, painted), (hover, veiled), (sel, th.P["sel"])):
                option = QStyleOptionViewItem()
                option.rect = QRect(0, 0, 600, delegate.row_h)
                option.state = state
                img = QImage(option.rect.size(), QImage.Format.Format_ARGB32)
                p = QPainter(img)
                seen.clear()
                delegate.paint(p, option, model.index(0, 0))
                p.end()
                assert [QColor(g).name() for g in seen] == [QColor(want).name()], (
                    kind, colour_of, state, seen, want)
                assert ChannelDelegate._row_ground(delegate, colour_of, state) == want, (
                    colour_of, state)
    host.close()


def test_every_painter_paints_the_readable_ink(app):
    """The cards, the TV rows and the channel list's rows all paint the mark
    in that ink - gold on a light theme moved, never the raw gold that all
    but vanished on it - and a poster's badge the folder's own gold on its
    solid disc."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QColor
    from dopeiptv.ui import theme as th
    from dopeiptv.ui import tv_place
    from dopeiptv.ui.channel_list import ChannelDelegate
    gold_look = Look("", "gold")
    try:
        th.apply_theme(theme="light")
        raw = fav_icons.accent_hex(gold_look)
        assert th.contrast(raw, th.P["bg"]) < fav_icons.STAR_CONTRAST, "a case that needs it"

        def check(img, ground, what):
            ink = mc.fav_mark_ink(gold_look, ground).name()
            assert not _near(QColor(ink), raw), "the ink was moved"
            assert _count(img, ink) > 4, (what, ink)
            assert _count(img, raw) == 0, (what, "the raw gold")

        # A card's title line, on the page.
        img, _shown, _fm = _title_image((gold_look,))
        check(img, th.P["bg"], "card")
        # A TV row, on the rows' surface.
        img = QImage(900, 56, QImage.Format.Format_ARGB32)
        img.fill(QColor(th.P["bg"]))
        p = QPainter(img)
        row = tv_place.TvRow(name="Kanal Ett", number="1", favourite=True, fav_look=gold_look)
        tv_place.paint_tv_row(p, QRect(0, 0, 900, 56), 1, 3, row, "compact", False)
        p.end()
        check(img, mc.surface(1.0).name(), "TV row")
        # The channel list's row, selected.
        img = QImage(40, 30, QImage.Format.Format_ARGB32)
        img.fill(QColor(th.P["sel"]))
        p = QPainter(img)
        ChannelDelegate._paint_fav_mark(None, p, QRect(0, 0, 30, 30), gold_look, 14, th.P["sel"])
        p.end()
        check(img, th.P["sel"], "list row")
        # A poster's badge: the folder's own gold on a solid disc, the same
        # over a white poster and a black one.
        for poster in (Qt.GlobalColor.white, Qt.GlobalColor.black):
            img = QImage(48, 48, QImage.Format.Format_ARGB32)
            img.fill(QColor(poster))
            p = QPainter(img)
            ChannelDelegate._paint_fav_star(ChannelDelegate, p, QRect(0, 0, 48, 48), 28,
                                            gold_look)
            p.end()
            # The disc at x = y = 47 - 28 - 3: above the mark, inside it.
            assert img.pixelColor(30, 18).name() == mc.badge_disc(), (poster, "a solid disc")
            assert _count(img, raw) > 4, (poster, "the folder's own colour")
    finally:
        th.apply_theme(theme="graphite")


def test_a_posters_badge(app, monkeypatch):
    """A poster's badge (the channel list's tiles and posters): its disc the
    theme's darkest colour - the page on a dark theme, the text on a light
    one -, deep enough against white; the warm star - a favourite whose
    folder has no colour - moved toward white until it stands out at
    BADGE_STAR:1 there, its warm hue kept (3:1 left it a dull brown on a
    light theme); a folder's colour as it is; a folder's icon on whole
    pixels in the disc's middle."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QColor
    from dopeiptv.ui import theme as th
    from dopeiptv.ui.channel_list import ChannelDelegate
    white = QColor(Qt.GlobalColor.white).name()
    inks: list = []
    real_ink = mc.fav_mark_ink

    def ink_of(*a, **k):
        inks.append(real_ink(*a, **k))
        return inks[-1]
    monkeypatch.setattr(mc, "fav_mark_ink", ink_of)
    boxes: list = []
    monkeypatch.setattr(fav_icons, "paint_icon", lambda p, r, look, ink: boxes.append(r) or True)

    def badge(look, size=28):
        inks.clear()
        boxes.clear()
        img = QImage(48, 48, QImage.Format.Format_ARGB32)
        img.fill(QColor(Qt.GlobalColor.white))
        p = QPainter(img)
        ChannelDelegate._paint_fav_star(ChannelDelegate, p, QRect(0, 0, 48, 48), size, look)
        p.end()
        assert len(inks) == 1, inks
        return inks[0]

    as_deep = 0
    try:
        for theme_name, pal in th.THEMES.items():
            th.apply_theme(theme=theme_name)
            disc = mc.badge_disc()
            darkest = pal["text"] if pal.get("light") else pal["bg"]
            if th.contrast(darkest, white) >= mc.BADGE_DEPTH:
                assert disc == QColor(darkest).name(), (theme_name, disc, darkest)
                as_deep += bool(pal.get("light"))
            assert th.contrast(disc, white) >= mc.BADGE_DEPTH, (theme_name, disc)
            warm = mc.colour("warn")
            for look in (None, Look(), Look("sport", "")):
                ink = badge(look)
                assert th.contrast(ink.name(), disc) >= mc.BADGE_STAR, (theme_name, look, ink.name())
                assert ink.name() == QColor(fav_icons.readable(
                    warm.name(), disc, white, mc.BADGE_STAR)).name(), (theme_name, look)
                assert _hue_apart(ink, warm) <= 6 and ink.hslSaturationF() > 0.2, (
                    theme_name, "its warm hue kept", ink.name())
            if pal.get("light"):
                assert th.contrast(warm.name(), disc) < mc.BADGE_STAR, (theme_name, "a case")
                assert ink.lightness() > warm.lightness(), (theme_name, "toward white")
            for name, entry in th.ACCENTS.items():
                assert badge(Look("", name)).name() == QColor(entry[1]).name(), (theme_name, name)
        assert as_deep, "a light theme whose text is the disc as it is"
        for size in (18, 23, 28, 31):
            badge(Look("sport", "blue"), size)
            r = boxes[0]
            assert r.width() == int(r.width()) and r.x() == int(r.x()), (size, r)
            centre = 47 - size - 3 + size / 2
            assert (r.center().x(), r.center().y()) == (centre, centre), (size, r)
    finally:
        th.apply_theme(theme="graphite")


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
mw_mod.launch_window = lambda *a, **k: None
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

# A folder locked in any store is locked everywhere, as Home reads it: one
# locked in the channels' store alone hides its look on a film's and a
# series' card, and Favorites first over Movies and Series leaves its titles
# out - as it does a folder locked in their own store (Kino, Serier).
series2 = {"series_id": 78, "name": "Hemlig serie", "category_id": "20"}
w.movie_favs.add("Hemligt", dict(films[3]))
w.movie_favs.set_group_look("Hemligt", icon="film", accent="red")
w.series_favs.add("Hemligt", dict(series2))
w.series_favs.set_group_look("Hemligt", icon="⚽", accent="blue")
w.favs.ensure_group("Hemligt")
w.favs.set_group_locked("Hemligt", True)
assert not w.movie_favs.is_locked("Hemligt") and not w.series_favs.is_locked("Hemligt")
w.parental.session_unlocked = True
assert item_marks(w, films[3], "vod") == (Look("film", "red"),)
assert item_marks(w, series2, "series") == (Look("⚽", "blue"),)
open_films = {c.key for c in w._pf_fav_cards()}
open_series = {c.key for c in w._place_series_fav_cards()}
assert {"300", "303"} <= open_films, open_films
assert {"77", "78"} <= {k.split(":")[-1] for k in open_series}, open_series
w.parental.session_unlocked = False
assert item_marks(w, films[3], "vod") == (MARK_FAV,)
assert item_marks(w, series2, "series") == (MARK_FAV,)
shut_films = {c.key for c in w._pf_fav_cards()}
shut_series = {k.split(":")[-1] for k in (c.key for c in w._place_series_fav_cards())}
assert "303" not in shut_films and "300" not in shut_films, shut_films
assert "301" in shut_films, shut_films                 # an open folder's still there
assert "78" not in shut_series and "77" not in shut_series, shut_series

# Every favourite at once (Favourites' All) and a kind's every favourite
# leave the same folders out while the lock is shut - films, series,
# channels, stations and web streams alike.
w.favs.add("Hemligt", {"stream_id": 9001, "name": "Hemlig kanal"})
w.favs.add("Öppen", {"stream_id": 9002, "name": "Öppen kanal"})
w.favs.add("Kino", {"stream_id": 9003, "name": "Kinokanal"})   # locked in the films' store
w.radio_favs.add("Hemligt", {"stationuuid": "st-1", "name": "Hemlig radio",
                             "url": "https://radio.example/1"})
w.radio_favs.add("Öppen", {"stationuuid": "st-2", "name": "Öppen radio",
                           "url": "https://radio.example/2"})
w.web_favs.add("Hemligt", {"url": "https://www.youtube.com/watch?v=abc", "name": "Hemlig"})
grouped = {}
w._show_grouped = lambda sections, kind, empty=None: grouped.update(
    {key: rows for key, _e, _k, rows in sections})


def ids(rows, field):
    return {str(r.get(field)) for r in rows}


w._load_favorites_all()
assert ids(grouped["fav_movies"], "stream_id") == {"301", "302"}, grouped["fav_movies"]
assert ids(grouped["fav_series"], "series_id") == set(), grouped["fav_series"]
assert ids(grouped["fav_channels"], "stream_id") == {"9002"}, grouped["fav_channels"]
assert ids(grouped["fav_radio"], "stationuuid") == {"st-2"}, grouped["fav_radio"]
assert grouped["fav_web"] == [], grouped["fav_web"]
mode_was = w.mode
w.mode = "fav"
for section, field, want in (("movie", "stream_id", {"301", "302"}),
                             ("series", "series_id", set()),
                             ("chan", "stream_id", {"9002"}),
                             ("radio", "stationuuid", {"st-2"}),
                             ("web", "url", set())):
    w._load_items((section, None))
    assert ids(w.all_items, field) == want, (section, w.all_items)

# Every other list of favourites leaves the same folders out: the Radio
# place's My stations row and its list, the phone remote's My stations, the
# guide's favourite channels and Home's sections.
from dopeiptv.ui.mw_mitt import _build
from dopeiptv.ui.mw_radio import FAVS


def other_lists():
    out = {}
    cat_was = w._current_cat
    w._current_cat, w._radio_group = "__a_list_of_stations__", None
    out["my_stations_row"] = {c.key for c in w._rap_fav_cards()}
    w.mode = "radio"
    w._load_radio_items(FAVS)
    out["my_stations"] = ids(w.all_items, "stationuuid")
    w._current_cat = FAVS
    w._radio_toggle_fav({"stationuuid": "st-3", "name": "Ny radio",
                         "url": "https://radio.example/3"})
    out["my_stations_after_add"] = ids(w.all_items, "stationuuid")
    w.radio_favs.remove("st-3")
    w._current_cat = cat_was
    w.mode = "fav"
    out["phone"] = ids(w._pb_snapshot("radio")["favs"], "stationuuid")
    out["guide"] = ids(w._guide_scope(True)[2], "stream_id")
    out["guide_fav"] = ids(w._favorite_channels_for_guide(), "stream_id")
    data = _build(w._mitt_snapshot())
    out["home_live"] = {e.ident for e in data.live}
    out["home_favs"] = {e.ident for e in data.favs}
    return out


shut = other_lists()
assert shut["my_stations_row"] == {"radio:st-2"}, shut
assert shut["my_stations"] == {"st-2"}, shut
assert shut["my_stations_after_add"] == {"st-2", "st-3"}, shut
assert shut["phone"] == {"st-2"}, shut
assert shut["guide"] == {"9002"}, shut
assert shut["guide_fav"] == {"9002"}, shut
assert shut["home_live"] == {"9002", "radio:st-2"}, shut
assert shut["home_favs"] == {"301", "302"}, shut
w.parental.session_unlocked = True
both = other_lists()
assert both["my_stations_row"] == {"radio:st-1", "radio:st-2"}, both
assert both["my_stations"] == both["phone"] == {"st-1", "st-2"}, both
assert both["guide"] == both["guide_fav"] == {"9001", "9002", "9003"}, both
assert both["home_live"] == {"9001", "9002", "9003", "radio:st-1", "radio:st-2"}, both
assert both["home_favs"] >= {"300", "301", "302", "303", "77", "78",
                             "https://www.youtube.com/watch?v=abc"}, both
w._load_favorites_all()
assert ids(grouped["fav_movies"], "stream_id") == {"300", "301", "302", "303"}
assert ids(grouped["fav_series"], "series_id") == {"77", "78"}
assert ids(grouped["fav_channels"], "stream_id") == {"9001", "9002", "9003"}
assert ids(grouped["fav_radio"], "stationuuid") == {"st-1", "st-2"}
assert len(grouped["fav_web"]) == 1
w._load_items(("movie", None))
assert ids(w.all_items, "stream_id") == {"300", "301", "302", "303"}
del w._show_grouped
w.mode = mode_was

# A folder's look changed: the cards drawn again, not only where a window lay -
# the Movies place's, the Series place's and the channel list's.
asked = []
port = view.viewport()
real = port.update
port.update = lambda *a: asked.append(1) or real(*a)
w._fav_after_change()
assert asked, "the Movies place's cards drawn again"
assert w._show_place("series") is True
settle(lambda: w._place_series is not None, what="the Series place")
drawn = {"list": [], "series": []}
ports = {"list": w.listw.viewport(), "series": w._place_series.grid.viewport()}
for name, vp in ports.items():
    vp.update = (lambda name, real: lambda *a: drawn[name].append(1) or real(*a))(name, vp.update)
w._fav_after_change()
assert drawn["list"], "the channel list drawn again"
assert drawn["series"], "the Series place's cards drawn again"

# Home's sections leave a locked folder's titles out of every source's -
# another source's films in a folder of a name locked here too.
from dopeiptv.core.stores import FavoriteStore, PlaylistStore
if w.playlist_store is None:                  # the demo alone: a list of sources
    w.playlist_store = PlaylistStore(settings)
w.playlist_store.add({"id": "pa", "name": "Pirat", "kind": "xtream",
                      "server": "http://pa.invalid", "username": "u", "password": "p",
                      "epg_url": "", "refresh": "never"})
w.playlist_store.set_active("pa")
w.playlist_store.add({"id": "pb", "name": "Nordic", "kind": "xtream",
                      "server": "http://pb.invalid", "username": "u", "password": "p",
                      "epg_url": "", "refresh": "never"})
pb_films = FavoriteStore(w._own(w.settings), "movie_favorites_pb", id_key="stream_id")
pb_films.add("Hemligt", {"stream_id": 5001, "name": "Annan film"})
pb_films.add("Öppen", {"stream_id": 5002, "name": "Öppen film"})
w.parental.session_unlocked = False
home = {(e.source, e.ident) for e in _build(w._mitt_snapshot()).favs}
assert ("pb", "5002") in home and ("pb", "5001") not in home, home
w.parental.session_unlocked = True
home = {(e.source, e.ident) for e in _build(w._mitt_snapshot()).favs}
assert {("pb", "5001"), ("pb", "5002")} <= home, home
print("FAV_CARD_MARKS_OK", flush=True)
os._exit(0)
"""


def test_the_places_cards_carry_the_folders_look_in_the_window():
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONPATH=_REPO_ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""))
    r = subprocess.run([sys.executable, "-c", _CHILD], cwd=_REPO_ROOT, env=env,
                       capture_output=True, text=True, timeout=180)
    assert "FAV_CARD_MARKS_OK" in r.stdout, (r.stdout[-3000:], r.stderr[-6000:])


# -- the lock shut or opened, whatever does it ------------------------------------------

_LOCK_CHILD = r"""
import json, os, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings, Qt
from PyQt6.QtWidgets import QApplication

_tmp = tempfile.mkdtemp()
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, _tmp)

from dopeiptv.core.stores import FavoriteStore, PlaylistStore
from dopeiptv.i18n import tr
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import main_window as mw_mod
from dopeiptv.ui import message_box
from dopeiptv.ui.main_window import MainWindow
from dopeiptv.ui.mw_mitt import LOOSE

app = QApplication.instance() or QApplication([])
settings = QSettings(os.path.join(_tmp, "s.ini"), QSettings.Format.IniFormat)
mw_mod.launch_window = lambda *a, **k: None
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


def spin(secs=0.3):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


asked = []
answer = [("", False)]
message_box.get_text = lambda *a, **k: (asked.append(1), answer[0])[1]
c = w.client
c.vod_categories = lambda: [{"category_id": "10", "category_name": "Drama"}]
films = [{"stream_id": 300 + i, "name": f"Film {i}", "category_id": "10",
          "container_extension": "mkv"} for i in range(4)]
c.vod_streams = lambda cat=None: [f for f in films if cat in (None, "10")]
w.parental.set_pin("123456")
# "Hemligt" locked in the films' store alone: a film, a channel and a
# station in it all locked (a folder locked in any store is locked everywhere).
w.movie_favs.add("Hemligt", dict(films[0]))
w.movie_favs.set_group_locked("Hemligt", True)
w.movie_favs.add("Öppen", dict(films[1]))
live = c.live_streams()
ch, ch2 = dict(live[0]), dict(live[1])
w.favs.add("Hemligt", ch)
w.favs.add("Öppen", ch2)
w.radio_favs.add("Hemligt", {"stationuuid": "st-1", "name": "Hemlig radio",
                             "url": "https://radio.example/1"})
w.radio_favs.add("Öppen", {"stationuuid": "st-2", "name": "Öppen radio",
                           "url": "https://radio.example/2"})
w.resize(1440, 900)
w.show()
settle(lambda: w.list_model.rowCount() > 0, what="first list")
cl = w.cat_list


def row_of(data):
    for i in range(cl.count()):
        if cl.item(i).data(Qt.ItemDataRole.UserRole) == data:
            return i
    return -1


def lock_now():          # Settings > Parental lock > Lock now (set_system)
    w.parental.lock_session()
    w._load_categories()


def ha():
    return set(w._events_favs or {})


# Home Assistant's list follows the lock - shut by itself, with nothing
# else read again, and opened with the PIN.
w.parental.session_unlocked = True
spin()
w._events_favorites()
assert ha() == {ch["name"], ch2["name"]}, ha()
w.parental.lock_session()
settle(lambda: ha() == {ch2["name"]}, what="Home Assistant's list, shut")
answer[0] = ("123456", True)
assert w._request_unlock()
settle(lambda: ha() == {ch["name"], ch2["name"]}, what="Home Assistant's list, opened")
answer[0] = ("", False)

# Home's Overview follows it too.
assert w._show_place("mitt") is True
page = w._mitt_page
drawn = {}
real_section = page.set_section


def record(name, items, *a, **k):
    drawn[name] = {getattr(getattr(i, "data", None), "ident", None) for i in items}
    return real_section(name, items, *a, **k)


page.set_section = record
w._mitt_refresh()
settle(lambda: str(ch["stream_id"]) in drawn.get("live", set())
       and "300" in drawn.get("favorites", set()), what="Home open")
drawn.clear()
w.parental.lock_session()
settle(lambda: "live" in drawn and "favorites" in drawn, what="Home drawn again")
assert str(ch["stream_id"]) not in drawn["live"] and "radio:st-1" not in drawn["live"], drawn
assert str(ch2["stream_id"]) in drawn["live"], drawn
assert "300" not in drawn["favorites"] and "301" in drawn["favorites"], drawn

# Home's Favorite folders tab with the folder open: Lock now leaves it for
# Favorites, the folder's titles gone from the page and the sidebar's list.
w.parental.session_unlocked = True
spin()
row = row_of(("movie", "Hemligt"))
assert row > 0 and not cl.item(row).text().endswith(tr("cat_locked_suffix"))
cl.setCurrentRow(row)
w._mitt_category_clicked(cl.item(row))      # the row clicked
settle(lambda: w._mitt_folder == "Hemligt" and page.tab() == "folders", what="the folder open")
settle(lambda: [c.title for c in page.folder_items.items()] == ["Film 0"], what="its titles")
asked.clear()
lock_now()
settle(lambda: w._mitt_folder == LOOSE, what="the folder left")
spin(0.5)
for view in (page.folder_items, page.folder_posters):
    assert "Film 0" not in [c.title for c in view.items()], view
assert "300" not in {str(r.get("stream_id")) for r in w.all_items}, w.all_items
# The folder still offered, marked locked, and its PIN asked of every kind's.
row = row_of(("movie", "Hemligt"))
assert row > 0 and cl.item(row).text().endswith(tr("cat_locked_suffix")), cl.item(row).text()
asked.clear()
cl.setCurrentRow(row)
spin()
assert asked, "the PIN asked for a locked folder of films"
assert "300" not in {str(r.get("stream_id")) for r in w.all_items}, w.all_items

# The guide's favourite channels: none of a folder picked that the lock shut
# since (the sidebar left on it).
w.parental.session_unlocked = True
spin()
cl.setCurrentRow(row_of(("chan", "Hemligt")))
spin()
assert {str(r.get("stream_id")) for r in w._favorite_channels_for_guide()} == {str(ch["stream_id"])}
w.parental.lock_session()
assert w._favorite_channels_for_guide() == []

# Stations and web streams listed only while there are some to show: those
# in a locked folder alone, no section while the lock is shut - and Radio
# opens on its next list, not on My stations.
w.radio_favs.remove("st-2")
w.web_favs.add("Hemligt", {"url": "https://www.youtube.com/watch?v=abc", "name": "Hemlig"})
w._load_categories()
spin()
assert row_of(("radio", None)) == -1, "no Stations while all of them are locked"
assert row_of(("web", None)) == -1, "no web streams while all of them are locked"


class _Radio:
    def __getattr__(self, name):
        return lambda *a, **k: []


from dopeiptv.ui.mw_radio import FAVS
w._radio = lambda: _Radio()
mode_was = w.mode
w._last_cat.pop("radio", None)
w.switch_mode("radio")
spin()
opened_on = cl.currentItem().data(Qt.ItemDataRole.UserRole)
w.switch_mode(mode_was)
spin()
assert opened_on != FAVS, "Radio does not open on My stations it cannot show"
w.parental.session_unlocked = True
spin()
w._load_categories()
spin()
assert row_of(("radio", None)) > 0, "Stations once they can be shown"
assert row_of(("web", None)) > 0, "web streams once they can be shown"
w.radio_favs.add("Öppen", {"stationuuid": "st-2", "name": "Öppen radio",
                           "url": "https://radio.example/2"})

# The folders' locks read once, again only after a change - of a store's
# (this source's or another's, its value written as Home puts one back),
# of the lock, or of the sources.
reads = []
real_union = w._mitt_lock_union
w._mitt_lock_union = lambda: reads.append(1) or real_union()
w.parental.lock_session()
first = w._fav_locks()
assert "Hemligt" in first and reads == [1], (first, reads)
assert w._fav_locks() == first and w._fav_shut() == tuple(first) and reads == [1], reads
w.movie_favs.set_group_locked("Ny", True)
assert "Ny" in w._fav_locks() and len(reads) == 2, reads
if w.playlist_store is None:
    w.playlist_store = PlaylistStore(settings)
w.playlist_store.add({"id": "pa", "name": "Pirat", "kind": "xtream",
                      "server": "http://pa.invalid", "username": "u", "password": "p",
                      "epg_url": "", "refresh": "never"})
w.playlist_store.set_active("pa")
w.playlist_store.add({"id": "pb", "name": "Nordic", "kind": "xtream",
                      "server": "http://pb.invalid", "username": "u", "password": "p",
                      "epg_url": "", "refresh": "never"})
pb_series = FavoriteStore(w._own(w.settings), "series_favorites_pb", id_key="series_id")
pb_series.add("Fjärran", {"series_id": 9, "name": "Annan serie"})
n = len(reads)
assert "Fjärran" not in w._fav_locks() and len(reads) == n + 1, reads
pb_series.set_group_locked("Fjärran", True)
assert "Fjärran" in w._fav_locks(), "another source's store, seen at once"
pb_films = FavoriteStore(w._own(w.settings), "movie_favorites_pb", id_key="stream_id")
w._own(w.settings).setValue("movie_favorites_pb_locked", json.dumps(["Direkt"]))
pb_films.version += 1                  # as Home puts a store back (mw_mitt._put_back)
assert "Direkt" in w._fav_locks(), "a value put back, seen at once"
n = len(reads)
w.parental.session_unlocked = True
assert w._fav_shut() == () and "Direkt" in w._fav_locks() and len(reads) == n + 1, reads
print("FAV_LOCK_FOLLOWS_OK", flush=True)
os._exit(0)
"""


def test_the_lock_shut_or_opened_is_followed_everywhere_in_the_window():
    """ParentalControl's lock shut or opened, whatever did it (Lock now, a
    PIN given): Home Assistant's list of favourite channels, Home's Overview
    and its Favorite folders tab - a folder open there that is locked now
    left for Favorites - follow; a locked folder of films marked and asked
    for in Home's sidebar as a channel folder is; the guide's channels none
    of a folder picked that is locked now; Stations only while some can be
    shown; and the folders' locks read once, again after any change."""
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONPATH=_REPO_ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""))
    r = subprocess.run([sys.executable, "-c", _LOCK_CHILD], cwd=_REPO_ROOT, env=env,
                       capture_output=True, text=True, timeout=180)
    assert "FAV_LOCK_FOLLOWS_OK" in r.stdout, (r.stdout[-3000:], r.stderr[-6000:])
