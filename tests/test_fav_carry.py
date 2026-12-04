"""Favourite channels carried to a source that has none (services/fav_carry.py,
ui/mw_fav_carry.py): found by failover's rule, folder by folder, and the
window's card asked once per source."""
from __future__ import annotations

import json

from dopeiptv.services import fav_carry

PIRAT = {
    "all": [{"stream_id": 1, "name": "SE| SVT1 HD", "epg_channel_id": "svt1.se"},
            {"stream_id": 2, "name": "TV4 FHD"}],
    "Sport": [{"stream_id": 3, "name": "Eurosport 1", "epg_channel_id": "eurosport1.se"},
              {"stream_id": 4, "name": "Viaplay Sport 9"}],
    "Kids": [{"stream_id": 1, "name": "SE| SVT1 HD", "epg_channel_id": "svt1.se"}],
}
NORDIC = [
    {"stream_id": 101, "name": "SVT 1", "epg_channel_id": "SVT1.se", "category_id": "5"},
    {"stream_id": 102, "name": "SE: TV4", "category_id": "5"},
    {"stream_id": 103, "name": "Eurosport", "epg_channel_id": "eurosport1.se",
     "category_id": "7"},
    {"stream_id": 104, "name": "TV4 HD", "category_id": "5"},       # the same name again
    {"name": "No id"},
]


def test_favourites_are_found_by_guide_id_else_name_folder_by_folder():
    plan = fav_carry.plan(PIRAT, NORDIC)
    assert {f: [r["stream_id"] for r in rows] for f, rows in plan.found.items()} == {
        "all": [101, 102], "Sport": [103], "Kids": [101]}
    # SVT1 in two folders is one channel; Viaplay Sport 9 is not there.
    assert (plan.matched, plan.total) == (3, 4)
    # This source's own row, as its lists have it.
    assert plan.found["all"][0]["name"] == "SVT 1"
    assert plan.found["all"][0] is not NORDIC[0]


def test_nothing_found_and_junk_tell_nothing():
    assert fav_carry.plan({}, NORDIC) == fav_carry.Plan()
    assert fav_carry.plan(PIRAT, []).matched == 0
    assert fav_carry.plan(PIRAT, []).total == 4
    junk = {"x": [None, "s", {"name": ""}, {"stream_id": 9}], "y": None}
    assert fav_carry.plan(junk, ["row", None, {"stream_id": None, "name": "a"}]) \
        == fav_carry.Plan()


def test_one_channel_is_never_filed_twice_in_a_folder():
    groups = {"all": [{"name": "TV4"}, {"name": "TV4 HD"}, {"name": "tv4 fhd"}]}
    plan = fav_carry.plan(groups, [{"stream_id": 5, "name": "TV4"}])
    assert [r["stream_id"] for r in plan.found["all"]] == [5]
    assert (plan.matched, plan.total) == (1, 1)


def test_the_source_with_the_most_favourites_is_offered():
    assert fav_carry.pick_source([("a", 3), ("b", 9), ("c", 9)]) == "b"
    assert fav_carry.pick_source([("a", 0)]) is None
    assert fav_carry.pick_source([]) is None


def test_the_sources_asked_about_are_kept_as_from_outside():
    raw = fav_carry.with_offered("", "nordic")
    assert fav_carry.offered(raw) == {"nordic"}
    raw = fav_carry.with_offered(raw, "pirat")
    assert fav_carry.offered(fav_carry.with_offered(raw, "nordic")) == {"nordic", "pirat"}
    for bad in (None, 5, "{", "{}", "[[1]]", json.dumps(["a", {"b": 1}, None, ""]),
                "[" * 5000):
        got = fav_carry.offered(bad)
        assert isinstance(got, set) and got <= {"a"}
    many = json.dumps([str(i) for i in range(fav_carry.OFFERED_MAX * 2)])
    assert len(fav_carry.offered(fav_carry.with_offered(many, "new"))) <= fav_carry.OFFERED_MAX
    assert "new" in fav_carry.offered(fav_carry.with_offered(many, "new"))


# -- the window's side (ui/mw_fav_carry.py) ---------------------------------------------

class _Overrides:
    def excluded_ids(self, mode, include_locked=True):
        assert mode == "live" and include_locked is False
        return {"9"}


class _Client:
    def __init__(self, rows):
        self.rows = rows
        self.asked = 0

    def live_streams(self, cat):
        assert cat is None
        self.asked += 1
        return self.rows


class _Playlists:
    def playlists(self):
        return [{"id": "pirat", "name": "Pirat"}, {"id": "nordic", "name": "Nordic"}]


def _window(tmp_path, monkeypatch, rows=NORDIC, kids=False, active="nordic"):
    from PyQt6.QtCore import QObject, QSettings

    from dopeiptv.core.stores import FavoriteStore
    from dopeiptv.ui import mw_fav_carry

    monkeypatch.setattr(mw_fav_carry, "run_async",
                        lambda _pool, fn, done, _fail=None: done(fn()))
    s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    pirat = FavoriteStore(s, "favorites_pirat")
    for folder, items in PIRAT.items():
        for it in items:
            pirat.add(folder, it)
    pirat.set_group_look("Sport", icon="sport", accent="green")
    pirat.set_group_locked("Kids", True)

    class W(QObject, mw_fav_carry._FavCarryMixin):
        pass

    w = W()
    w.settings = s
    w.client = _Client(rows)
    w.overrides = _Overrides()
    w.playlist_store = _Playlists()
    w.pool = None
    w.favs = FavoriteStore(s, f"favorites_{active}")
    w.movie_favs = FavoriteStore(s, f"movie_favorites_{active}", "stream_id")
    w.series_favs = FavoriteStore(s, f"series_favorites_{active}", "series_id")
    w.cards, w.notes, w.shown = [], [], 0
    w._own = lambda st: st
    w._own_source_id = lambda: active
    w._profile_kids = lambda: kids
    w._load_off = lambda: frozenset()
    w._mitt_other_ids = lambda: [p for p in ("pirat", "nordic") if p != active]
    w._channel_hidden = lambda it, kind: it.get("stream_id") == 104
    w._show_action_toast = lambda text, ms, act, **kw: w.cards.append((text, act, kw))
    w._flash_status = lambda text, ms: w.notes.append(text)

    def changed():
        w.shown += 1
    w._fav_folders_changed = changed
    w.list_model = type("M", (), {"refresh_all": lambda self: None})()
    return w


def test_a_source_with_no_favourites_is_offered_anothers_once(tmp_path, monkeypatch):
    from dopeiptv.i18n import tr
    w = _window(tmp_path, monkeypatch)
    w._fav_carry_look("nordic", w._fav_carry_gen)
    assert len(w.cards) == 1
    text, act, kw = w.cards[0]
    assert text == tr("fav_carry_offer", source="Nordic", found=3, total=4, other="Pirat")
    assert kw["decide"] and kw["label"] == tr("fav_carry_copy")
    # Asked once, whatever the answer.
    w._fav_carry_look("nordic", w._fav_carry_gen)
    assert len(w.cards) == 1
    act()
    assert {f: [r["stream_id"] for r in rows] for f, rows in w.favs.groups.items()} == {
        "all": [101, 102], "Sport": [103], "Kids": [101]}
    from dopeiptv.core.stores import FavoriteStore
    pirat_look = FavoriteStore(w.settings, "favorites_pirat").group_look("Sport")
    assert pirat_look.icon == "sport" and pirat_look.accent == "green"
    assert w.favs.group_look("Sport") == pirat_look
    assert w.favs.is_locked("Kids")
    assert w.shown == 1 and w.notes == [tr("fav_carry_done", n=4)]


def test_nothing_is_offered_where_it_should_not_be(tmp_path, monkeypatch):
    # A kids profile, the demo (no source of one's own), a source not loading
    # TV, one that has a favourite already: no card, and no list read.
    for kw, tweak in (({"kids": True}, None), ({}, "demo"), ({}, "no_tv"), ({}, "has")):
        w = _window(tmp_path / str(len(str(kw)) + len(str(tweak))), monkeypatch, **kw)
        if tweak == "demo":
            w._own_source_id = lambda: None
        elif tweak == "no_tv":
            w._load_off = lambda: frozenset({"live"})
        elif tweak == "has":
            w.movie_favs.add("all", {"stream_id": 7, "name": "A film"})
        w._fav_carry_look("nordic", w._fav_carry_gen)
        assert not w.cards and w.client.asked == 0, (kw, tweak)


def test_a_list_not_read_asks_another_time_and_none_found_says_nothing(tmp_path, monkeypatch):
    from dopeiptv.services import fav_carry as fc
    w = _window(tmp_path, monkeypatch, rows=[])
    w._fav_carry_look("nordic", w._fav_carry_gen)
    assert not w.cards
    assert "nordic" not in fc.offered(w.settings.value(fc.KEY, ""))
    w.client.rows = [{"stream_id": 1, "name": "Something else"}]
    w._fav_carry_look("nordic", w._fav_carry_gen)
    assert not w.cards


def test_a_hidden_channel_or_category_is_never_copied(tmp_path, monkeypatch):
    rows = [{"stream_id": 201, "name": "SVT1", "category_id": "9"},       # hidden category
            {"stream_id": 104, "name": "TV4"},                            # hidden by hand
            {"stream_id": 202, "name": "Eurosport 1", "category_id": "7"}]
    w = _window(tmp_path, monkeypatch, rows=rows)
    w._fav_carry_look("nordic", w._fav_carry_gen)
    text, act, _kw = w.cards[0]
    act()
    assert [r["stream_id"] for rows in w.favs.groups.values() for r in rows] == [202]


def test_a_card_answered_after_a_switch_fills_that_source_not_the_one_in_use(tmp_path, monkeypatch):
    from dopeiptv.core.stores import FavoriteStore
    w = _window(tmp_path, monkeypatch)
    w._fav_carry_look("nordic", w._fav_carry_gen)
    _text, act, _kw = w.cards[0]
    w._own_source_id = lambda: "pirat"
    act()
    nordic = FavoriteStore(w.settings, "favorites_nordic")
    assert [r["stream_id"] for r in nordic.groups["Sport"]] == [103]
    assert w.shown == 0


def test_the_cards_words_follow_the_count():
    from dopeiptv.i18n import tr
    from dopeiptv.ui.mw_fav_carry import offer_text
    one = fav_carry.Plan({"all": [{}]}, 1, 1)
    every = fav_carry.Plan({"all": [{}]}, 5, 5)
    assert offer_text(one, "N", "P") == tr("fav_carry_offer_one", source="N", other="P")
    assert offer_text(every, "N", "P") == tr("fav_carry_offer_all", source="N", total=5,
                                              other="P")


def test_add_all_files_each_row_once_and_saves_once(tmp_path):
    from PyQt6.QtCore import QSettings

    from dopeiptv.core.stores import FavoriteStore
    s = QSettings(str(tmp_path / "a.ini"), QSettings.Format.IniFormat)
    st = FavoriteStore(s, "favorites_x")
    st.add("all", {"stream_id": 1, "name": "A"})
    v = st.version
    n = st.add_all({"all": [{"stream_id": 1}, {"stream_id": 2}, {"stream_id": 2}, {"x": 1}],
                    "News": [{"stream_id": 1}]})
    assert n == 2 and st.version == v + 1
    assert [r["stream_id"] for r in st.groups["all"]] == [1, 2]
    assert FavoriteStore(s, "favorites_x").groups["News"] == [{"stream_id": 1}]


def test_the_key_is_each_profiles_own_and_never_synced():
    from dopeiptv.core import profiles, sync
    assert fav_carry.KEY in profiles.OWN_KEYS
    assert fav_carry.KEY not in sync.SETTINGS_ALLOW
