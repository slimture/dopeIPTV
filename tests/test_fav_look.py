"""A favourites folder's look and place (core/fav_look.py) and how a store
keeps them (core/stores.FavoriteStore)."""

from __future__ import annotations

import json
import re

import pytest

from dopeiptv.core import fav_look
from dopeiptv.core.fav_look import Look
from dopeiptv.core.stores import FavoriteStore


class _Settings:
    def __init__(self, data=None):
        self.data = dict(data or {})

    def value(self, key, default=""):
        return self.data.get(key, default)

    def setValue(self, key, value):  # noqa: N802 - Qt's name
        self.data[key] = value

    def remove(self, key):
        self.data.pop(key, None)


# -- the icons ---------------------------------------------------------------------

def test_about_twenty_icons_each_with_its_words():
    assert 18 <= len(fav_look.ICONS) <= 24
    for name in ("star", "heart", "sport", "news", "kids", "film", "music", "camera",
                 "globe", "flag"):
        assert name in fav_look.ICONS
    assert set(fav_look.ICON_WORDS) == set(fav_look.ICONS)


@pytest.mark.parametrize("name", list(fav_look.ICONS))
def test_every_icon_parses_and_stays_on_its_grid(name):
    shapes = fav_look.shapes(name)
    assert shapes
    for shape in shapes:
        kind = shape[0]
        assert kind in ("p", "c", "r", "d")
        if kind == "p":
            ops = fav_look.path_ops(shape[1])
            assert ops and ops[0][0] == "M"
            points = [v for op in ops for v in op[1:]]
            assert all(0.5 <= v <= 23.5 for v in points), (name, shape[1])
        elif kind in ("c", "d"):
            _k, cx, cy, r = shape
            assert 0.5 <= cx - r and cx + r <= 23.5 and 0.5 <= cy - r and cy + r <= 23.5
        else:
            _k, x, y, w, h, _r = shape
            assert 0 < x and x + w < 24 and 0 < y and y + h < 24


def test_path_ops_reads_relative_steps_and_shorthands():
    ops = fav_look.path_ops("M2 3h4v5l-2 1zM10 10c1 1 2 1 3 0s2-1 3 0q1 1 2 0t2 0")
    assert ops[0] == ("M", 2.0, 3.0)
    assert ops[1] == ("L", 6.0, 3.0)
    assert ops[2] == ("L", 6.0, 8.0)
    assert ops[3] == ("L", 4.0, 9.0)
    assert ops[4] == ("Z",)
    assert ops[5] == ("M", 10.0, 10.0)
    assert ops[6] == ("C", 11.0, 11.0, 12.0, 11.0, 13.0, 10.0)
    # S mirrors the last control point about where the curve ended.
    assert ops[7] == ("C", 14.0, 9.0, 15.0, 9.0, 16.0, 10.0)
    assert ops[8] == ("Q", 17.0, 11.0, 18.0, 10.0)
    assert ops[9] == ("Q", 19.0, 9.0, 20.0, 10.0)


def test_path_ops_stops_at_data_cut_short_and_never_hangs():
    assert fav_look.path_ops("M1 1 L2") == [("M", 1.0, 1.0)]
    assert fav_look.path_ops("") == []
    assert fav_look.path_ops("garbage") == []
    assert len(fav_look.path_ops("M0 0" + " 1 1" * 5000)) == 5001


def test_svg_is_our_own_shapes_in_current_colour():
    out = fav_look.svg("sport")
    assert out.startswith("<svg ") and out.endswith("</svg>")
    assert 'stroke="currentColor"' in out
    assert fav_look.svg("nothing") == ""
    assert fav_look.svg("<script>") == ""
    # Nothing but tags and numbers of its own: no script, no event, no URL.
    for name in fav_look.ICONS:
        text = fav_look.svg(name)
        assert not re.search(r"script|on\w+=|href|url\(|javascript", text, re.I)


# -- what a folder looks like ---------------------------------------------------------

@pytest.mark.parametrize("value,kept", [
    ("sport", "sport"), (" star ", "star"), ("⚽", "⚽"), ("🇸🇪", "🇸🇪"),
    ("👨‍👩‍👧", "👨‍👩‍👧"), ("❤️", "❤️"), ("🏳️‍🌈", "🏳️‍🌈"),
    ("Sport", ""), ("abc", ""), ("a⚽", ""), ("⚽ ⚽", ""), ("‮⚽", ""),
    ("⚽" * 17, ""), ("", ""), (None, ""), (5, ""), (["star"], ""), ("Ä", ""),
    ("<b>", ""), ("\x00⚽", ""),
])
def test_an_icon_is_ours_or_one_emoji(value, kept):
    assert fav_look.clean_icon(value) == kept


def test_an_accent_is_one_the_theme_knows():
    from dopeiptv.ui import theme
    assert set(fav_look.ACCENTS) == set(theme.ACCENTS)
    for hexv, name in fav_look.OLD_COLOURS.items():
        assert theme.ACCENTS[name][1].lower() == hexv
    assert fav_look.clean_accent("blue") == "blue"
    assert fav_look.clean_accent("#4C8DFF") == ""
    assert fav_look.clean_accent("nope") == ""


def test_look_of_reads_the_old_colours_as_their_accent():
    assert fav_look.look_of({"bgcolor": "#4C8DFF"}) == Look("", "blue")
    assert fav_look.look_of({"color": "#FF5C5C"}) == Look("", "red")
    assert fav_look.look_of({"bgcolor": "#123456"}) == Look()
    assert fav_look.look_of({"icon": "film", "accent": "gold", "bgcolor": "#4C8DFF"}) \
        == Look("film", "gold")
    assert fav_look.look_of({"icon": "javascript:", "accent": 3}) == Look()
    assert fav_look.look_of("not a dict") == Look()
    assert not Look()
    assert Look("star").drawn and not Look("⚽").drawn and Look("⚽").emoji == "⚽"


def test_first_look_takes_each_part_from_the_first_store_that_gives_it():
    got = fav_look.first_look([{"accent": "mint"}, {"icon": "news", "accent": "red"}])
    assert got == Look("news", "mint")


# -- where a folder stands ------------------------------------------------------------

def test_in_order_puts_the_known_first_and_the_rest_by_name():
    assert fav_look.in_order(["b", "Sport", "a", "News"], ["News", "b"]) == \
        ["News", "b", "a", "Sport"]
    assert fav_look.in_order(["b", "B", "a"], []) == ["a", "b", "B"]


def test_placed_moves_only_the_folders_a_view_shows():
    order = ["A", "B", "C", "D"]
    # A view of one source's folders (B, D) swaps them; A and C keep theirs.
    assert fav_look.placed(order, ["B", "D"], ["D", "B"]) == ["A", "D", "C", "B"]
    # A folder the order did not know is placed among the rest by the drag.
    assert fav_look.placed(order, ["A", "E"], ["E", "A"]) == ["E", "B", "C", "D", "A"]


def test_stepped_moves_a_folder_one_place_among_those_shown():
    order = ["A", "B", "C"]
    assert fav_look.stepped(order, ["A", "C"], "C", -1) == ["C", "B", "A"]
    assert fav_look.stepped(order, ["A", "C"], "A", -1) == order
    assert fav_look.stepped(order, ["A", "B", "C"], "B", 1) == ["A", "C", "B"]
    assert fav_look.stepped(order, ["A"], "Z", 1) == order


def test_renamed_and_without_and_kept():
    assert fav_look.renamed(["A", "B"], "A", "Z") == ["Z", "B"]
    assert fav_look.renamed(["A", "B"], "A", "B") == ["B"]
    assert fav_look.renamed(["A", "B"], "A", "Z", keep_old=True) == ["Z", "A", "B"]
    assert fav_look.renamed(["A", "B"], "Q", "Z") == ["A", "B"]
    assert fav_look.without(["A", "B"], "A") == ["B"]
    assert fav_look.kept(["A", "gone", "B"], {"A", "B"}) == ["A", "B"]


@pytest.mark.parametrize("raw", [
    "", "x", "{}", "[1, 2]", json.dumps(["a"] * 3), "[" * 100000, 42, None,
    json.dumps(["n" * 201, "ok"]), "a" * (fav_look.ORDER_TEXT_MAX + 1),
])
def test_parse_order_reads_only_a_list_of_names(raw):
    got = fav_look.parse_order(raw)
    assert isinstance(got, list) and all(isinstance(n, str) for n in got)
    assert len(got) == len(set(got)) and all(len(n) <= fav_look.NAME_MAX for n in got)


def test_dump_order_keeps_at_most_its_bound():
    names = [f"f{i}" for i in range(fav_look.ORDER_MAX + 20)]
    assert len(json.loads(fav_look.dump_order(names))) == fav_look.ORDER_MAX
    assert fav_look.parse_order(fav_look.dump_order(["Ä", "⚽"])) == ["Ä", "⚽"]


# -- how a store keeps them -------------------------------------------------------------

def test_a_store_lists_its_folders_in_the_persons_order():
    s = _Settings()
    fav = FavoriteStore(s)
    for g in ("Sport", "news", "Barn"):
        fav.ensure_group(g)
    assert fav.custom_groups() == ["Barn", "news", "Sport"]
    s.setValue(fav_look.ORDER_KEY, json.dumps(["Sport", "Barn"]))
    assert fav.custom_groups() == ["Sport", "Barn", "news"]
    # A hand-edited order is read as from outside.
    s.setValue(fav_look.ORDER_KEY, "{not json")
    assert fav.custom_groups() == ["Barn", "news", "Sport"]


def test_a_folders_look_is_kept_carried_and_dropped():
    s = _Settings()
    fav = FavoriteStore(s)
    fav.ensure_group("Sport")
    fav.set_group_color("Sport", bgcolor="#4C8DFF")
    assert fav.group_look("Sport") == Look("", "blue")
    fav.set_group_look("Sport", icon="sport")
    assert fav.group_look("Sport") == Look("sport", "blue")
    assert fav.group_color("Sport").get("bgcolor") == "#4C8DFF"   # the rows keep their tint
    fav.set_group_look("Sport", accent="gold")
    assert fav.group_look("Sport") == Look("sport", "gold")
    assert "bgcolor" not in fav.group_color("Sport")              # a new colour takes its place
    fav.set_group_look("Sport", icon="<script>")
    assert fav.group_look("Sport") == Look("", "gold")
    fav.set_group_look("Sport", icon="⚽")
    fav.rename_group("Sport", "Fotboll")
    assert fav.group_look("Fotboll") == Look("⚽", "gold")
    assert fav.group_look("Sport") == Look()
    fav.remove_group("Fotboll")
    assert json.loads(s.value("favorites_colors")) == {}
    fav.ensure_group("x")
    fav.set_group_look("x", icon="", accent="")
    assert "x" not in json.loads(s.value("favorites_colors"))


def test_a_folders_look_from_outside_never_breaks_the_store():
    s = _Settings({"favorites": json.dumps({"A": []}),
                   "favorites_colors": json.dumps({"A": "nonsense", "B": [1]})})
    fav = FavoriteStore(s)
    assert fav.group_look("A") == Look()
    assert fav.group_color("A") == {}
    fav.set_group_look("A", icon="star")
    assert fav.group_look("A") == Look("star")


def test_an_older_app_reading_the_new_look_sees_its_colours_or_none():
    """What an older app reads of the dict: its own two colours, nothing it
    cannot take (core/mitt's reader keeps to them)."""
    from dopeiptv.core import mitt
    got = mitt._colour({"A": {"icon": "film", "accent": "gold"}}, "A")
    assert got == {}
