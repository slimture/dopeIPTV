"""Rows a provider lists under no category (#62): a category of their own,
Uncategorized (core/source_load.NO_CATEGORY), that can be hidden, locked
and shown like any - and is hidden by "Hide all others".

Before, every filter read a row of no category's id as "None", which no
hidden or locked category ever was: 464 channels, 230 films and 7 series of
one provider stayed in All, Recently added, the guide and search after
"Hide all other categories", one of them a film for adults."""
from __future__ import annotations

import pytest

pytest.importorskip("PyQt6.QtWidgets")

from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtWidgets import QApplication, QListWidget  # noqa: E402

from dopeiptv.core import source_load  # noqa: E402
from dopeiptv.core.source_load import NO_CATEGORY  # noqa: E402
from dopeiptv.core.stores import CategoryOverrides, lock_hides  # noqa: E402
from dopeiptv.providers import client as client_mod  # noqa: E402

ROWS = [{"stream_id": 1, "name": "News 24", "category_id": "1"},
        {"stream_id": 2, "name": "Cartoons", "category_id": "8"},
        {"stream_id": 3, "name": "Loose one", "category_id": None},
        {"stream_id": 4, "name": "Empty one", "category_id": ""}]
CATS = [{"category_id": "1", "category_name": "News"},
        {"category_id": "8", "category_name": "Kids"}]


class Settings:
    def __init__(self) -> None:
        self.d: dict = {}

    def value(self, key, default=None):
        return self.d.get(key, default)

    def setValue(self, key, value) -> None:  # noqa: N802
        self.d[key] = value


@pytest.fixture(autouse=True)
def _clean():
    source_load.forget()
    yield
    source_load.forget()


@pytest.fixture()
def app():
    return QApplication.instance() or QApplication([])


def _shown(rows, excluded):
    """What every list's filter does: str() of the row's category."""
    return [r["stream_id"] for r in rows if str(r.get("category_id")) not in excluded]


# --- the rule ------------------------------------------------------------------

def test_a_row_of_no_category_is_uncategorized_s():
    assert source_load.no_category({"category_id": None})
    assert source_load.no_category({"category_id": ""})
    assert source_load.no_category({})
    assert not source_load.no_category({"category_id": 0})
    assert not source_load.no_category({"category_id": "None"})
    assert source_load.category_of({"category_id": None}) == NO_CATEGORY
    assert source_load.category_of({"category_id": 5}) == "5"
    assert source_load.in_category({"category_id": ""}, NO_CATEGORY)
    assert source_load.in_category({"category_id": 5}, "5")
    assert not source_load.in_category({"category_id": "5"}, NO_CATEGORY)
    assert source_load.with_none({"1"}) == {"1"}
    assert source_load.with_none({"1", NO_CATEGORY}) == {"1", NO_CATEGORY, "None", ""}


def test_hidden_uncategorized_leaves_its_rows_out_of_every_filter():
    ov = CategoryOverrides(Settings(), "category_overrides_p1")
    assert _shown(ROWS, ov.excluded_ids("live")) == [1, 2, 3, 4]
    ov.update("live", NO_CATEGORY, hidden=True)
    assert _shown(ROWS, ov.excluded_ids("live")) == [1, 2]
    # Kept nowhere as the lists arrive, as a hidden category's rows are.
    drop = source_load.hidden("p1", "live")
    assert [r["stream_id"] for r in source_load.without_hidden(ROWS, drop)] == [1, 2]
    # Another kind is its own.
    assert _shown(ROWS, ov.excluded_ids("vod")) == [1, 2, 3, 4]


def test_locked_uncategorized_is_locked_like_any_category():
    ov = CategoryOverrides(Settings(), "category_overrides_p1")
    ov.update("live", NO_CATEGORY, locked=True)
    assert _shown(ROWS, ov.excluded_ids("live", include_locked=True)) == [1, 2]
    assert _shown(ROWS, ov.excluded_ids("live", include_locked=False)) == [1, 2, 3, 4]
    locked = ov.locked_ids("live")
    assert {"None", ""} <= locked
    # What the stores kept: a History row of no category is held back while
    # the lock is shut, a row of a category open is not.
    shut = {"live": locked}
    found = {"live": {"3": "", "1": "1"}}
    assert lock_hides({"_kind": "live", "stream_id": 3}, shut, found) is True
    assert lock_hides({"_kind": "live", "stream_id": 1}, shut, found) is False
    # A locked category's rows stay in memory: the lock checks against them.
    assert source_load.hidden("p1", "live") == frozenset()


# --- the clients ---------------------------------------------------------------

class FakeClient:
    """A provider's client: what it was asked, and its lists."""

    def __init__(self, rows=ROWS, cats=CATS) -> None:
        self.rows, self.cats, self.asked = rows, cats, []

    def live_categories(self):
        return list(self.cats)

    def live_streams(self, category_id=None):
        self.asked.append(category_id)
        if category_id is None:
            return list(self.rows)
        return [r for r in self.rows if str(r.get("category_id")) == str(category_id)]

    def vod_categories(self):
        return []

    def vod_streams(self, category_id=None):
        return []

    def series_categories(self):
        return []

    def series_list(self, category_id=None):
        return []


def test_uncategorized_is_answered_from_the_whole_list_never_asked_of_the_provider():
    c = FakeClient()
    client_mod._no_category(c, {"id": "p1"})
    got = c.live_streams(NO_CATEGORY)
    assert [r["stream_id"] for r in got] == [3, 4]
    assert NO_CATEGORY not in c.asked and c.asked == [None]
    # Any other category as before.
    assert [r["stream_id"] for r in c.live_streams("8")] == [2]
    assert c.asked[-1] == "8"


def test_uncategorized_is_listed_once_a_whole_list_held_rows_of_none(app):
    c = FakeClient()
    client_mod._no_category(c, {"id": "p1"})
    assert c.no_category_found("live") is None
    assert [x["category_id"] for x in c.live_categories()] == ["1", "8"]
    c.live_streams(None)
    assert c.no_category_found("live") is True
    cats = c.live_categories()
    assert [x["category_id"] for x in cats] == ["1", "8", NO_CATEGORY]
    assert cats[-1]["category_name"] == "Uncategorized"
    # Every other client of the source knows it this session.
    other = FakeClient()
    client_mod._no_category(other, {"id": "p1"})
    assert [x["category_id"] for x in other.live_categories()][-1] == NO_CATEGORY
    # A list with none: not listed (nor the films, which have no rows).
    plain = FakeClient(rows=ROWS[:2])
    client_mod._no_category(plain, {"id": "p2"})
    plain.live_streams(None)
    assert plain.no_category_found("live") is False
    assert NO_CATEGORY not in [x["category_id"] for x in plain.live_categories()]
    assert c.vod_categories() == []


def test_uncategorized_is_listed_from_the_start_when_the_settings_name_it():
    CategoryOverrides(Settings(), "category_overrides_p3").update("vod", NO_CATEGORY, seen=True)
    c = FakeClient()
    client_mod._no_category(c, {"id": "p3"})
    assert [x["category_id"] for x in c.vod_categories()] == [NO_CATEGORY]
    assert NO_CATEGORY not in [x["category_id"] for x in c.live_categories()]


def test_a_hidden_uncategorized_stays_listed_so_it_can_be_shown_again():
    ov = CategoryOverrides(Settings(), "category_overrides_p4")
    ov.update("live", NO_CATEGORY, hidden=True)
    c = FakeClient(rows=ROWS[:2])          # its rows left out of memory
    client_mod._no_category(c, {"id": "p4"})
    c.live_streams(None)
    assert [x["category_id"] for x in c.live_categories()][-1] == NO_CATEGORY


def test_a_kind_the_source_does_not_load_still_answers_nothing():
    c = FakeClient()
    client_mod._no_category(c, {"id": "p5"})
    client_mod._load_spar(c, {"id": "p5", "kind": "xtream", "options": {"load_off": ["live"]}})
    assert c.live_streams(NO_CATEGORY) == [] and c.live_categories() == []
    assert c.asked == []


def test_make_client_puts_it_inside_the_load_choice():
    import inspect
    src = inspect.getsource(client_mod.make_client)
    assert src.index("_nerd_lists(") < src.index("_no_category(") < src.index("_load_spar(")


# --- Manage categories ---------------------------------------------------------

def test_hide_all_others_hides_uncategorized_too(app, monkeypatch):
    from dopeiptv.ui.dialogs import ContentManagerDialog
    ov = CategoryOverrides(Settings(), "category_overrides_p6")
    cats = [*CATS, {"category_id": NO_CATEGORY, "category_name": "Uncategorized"}]
    dlg = ContentManagerDialog(None, "live", cats, ov)
    asked = []
    monkeypatch.setattr(dlg, "_others_asked", lambda n: asked.append(n) or True)
    lw = dlg.findChildren(QListWidget)[0]
    for i in range(lw.count()):
        if lw.item(i).data(Qt.ItemDataRole.UserRole) == "1":
            lw.item(i).setSelected(True)
    dlg._hide_others()
    assert asked == [2]                      # Kids and Uncategorized
    assert ov.is_hidden("live", NO_CATEGORY) and ov.is_hidden("live", "8")
    assert not ov.is_hidden("live", "1")
    assert _shown(ROWS, ov.excluded_ids("live")) == [1]
    names = [lw.item(i).text() for i in range(lw.count())]
    assert "Uncategorized" in names          # under Hidden, to show again
    dlg.deleteLater()


# --- the window's column -------------------------------------------------------

class _Parental:
    session_unlocked = False


def _window(app, kids=False, found=True):
    from dopeiptv.ui.mw_lists import _ListsMixin

    class Window(_ListsMixin):
        pass

    w = Window()
    w.mode = "live"
    w.cat_list = QListWidget()
    w.overrides = CategoryOverrides(Settings(), "category_overrides_w1")
    w.parental = _Parental()
    w._raw_categories = list(CATS)
    w.client = type("C", (), {"no_category_found": staticmethod(lambda mode: found)})()
    w._profile_kids = lambda: kids
    for c in CATS:
        w.cat_list.addItem(w._category_row(c, kids))
    return w


def _ids(w):
    return [w.cat_list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(w.cat_list.count())]


def test_the_window_keeps_it_seen_and_shows_it_at_once(app):
    w = _window(app)
    w._no_category_note("live")
    assert _ids(w) == ["1", "8", NO_CATEGORY]
    assert w.cat_list.item(2).text() == "Uncategorized"
    assert w.overrides.get("live", NO_CATEGORY) == {"seen": True}
    assert source_load.listed("w1", "live")
    w._no_category_note("live")              # once
    assert _ids(w).count(NO_CATEGORY) == 1


def test_the_window_forgets_it_once_every_row_has_a_category(app):
    w = _window(app, found=False)
    w.overrides.update("live", NO_CATEGORY, seen=True)
    w._no_category_note("live")
    assert w.overrides.get("live", NO_CATEGORY) == {}
    assert not source_load.listed("w1", "live")
    assert NO_CATEGORY not in _ids(w)


def test_hidden_it_is_neither_shown_nor_forgotten(app):
    w = _window(app, found=False)            # its rows not in the list read
    w.overrides.update("live", NO_CATEGORY, hidden=True, seen=True)
    w._no_category_note("live")
    assert w.overrides.get("live", NO_CATEGORY) == {"hidden": True, "seen": True}
    assert NO_CATEGORY not in _ids(w)


def test_locked_it_says_so_like_any_category(app):
    w = _window(app)
    w.overrides.update("live", NO_CATEGORY, locked=True)
    w._no_category_note("live")
    assert w.cat_list.item(2).data(Qt.ItemDataRole.UserRole) == NO_CATEGORY
    assert w.cat_list.item(2).text().startswith("Uncategorized  ")


def test_a_kids_profile_never_sees_it(app):
    from dopeiptv.ui.mw_profiles import KidsFilter, adult_ids
    w = _window(app, kids=True)
    w._kids_cat_ok = lambda mode, cid, name, own="": str(cid) != NO_CATEGORY
    w._no_category_note("live")
    assert NO_CATEGORY not in _ids(w)
    # The kids rule itself: never Uncategorized, never a grown-up's choice.
    kf = KidsFilter.__new__(KidsFilter)
    kf.allowed = {}
    assert not kf.category_ok("live", NO_CATEGORY, "Uncategorized")
    assert kf.category_ok("live", "8", "Kids")
    assert NO_CATEGORY not in adult_ids([*CATS, {"category_id": NO_CATEGORY}], None, "live").known


def test_kids_rows_of_another_source_hold_none_of_no_category():
    from dopeiptv.services import failover
    assert [r["stream_id"] for r in failover.kids_rows(FakeClient(), list(ROWS))] == [1, 2]

    class Broken(FakeClient):
        def live_categories(self):
            raise OSError("down")
    assert failover.kids_rows(Broken(), list(ROWS)) == []


# --- Manage categories offers it from the start for a provider's API ---------

class _ManageWindow:
    """What Manage categories… is given by the window (mw_context)."""

    def __init__(self, kind, kids=False, cats=None):
        from dopeiptv.ui.mw_context import _ContextMenuMixin
        self.mode = "live"
        self.overrides = CategoryOverrides(Settings(), "category_overrides_m1")
        self._raw_categories = list(CATS if cats is None else cats)
        self._kind, self._kids = kind, kids
        self._managed_categories = _ContextMenuMixin._managed_categories.__get__(self)

    def _active_source(self):
        return None if self._kind is None else {"id": "m1", "kind": self._kind}

    def _profile_kids(self):
        return self._kids

    def _kids_cat_ok(self, mode, cid, name, own=""):
        return str(cid) != NO_CATEGORY


def _managed_ids(w):
    return [str(c.get("category_id")) for c in w._managed_categories()]


def test_manage_categories_offers_it_always_for_xtream_and_stalker(app):
    for kind in ("xtream", "stalker", ""):          # "" is Xtream, as a source from before
        w = _ManageWindow(kind)
        assert _managed_ids(w) == ["1", "8", NO_CATEGORY], kind
        assert w._managed_categories()[-1]["category_name"] == "Uncategorized"
    # Once, when the source's own categories already hold it.
    w = _ManageWindow("xtream", cats=[*CATS, {"category_id": NO_CATEGORY, "category_name": "x"}])
    assert _managed_ids(w).count(NO_CATEGORY) == 1
    # Not where every row has a group or a library of its own, nor with no source.
    for kind in ("m3u", "enigma2", "jellyfin", None):
        assert NO_CATEGORY not in _managed_ids(_ManageWindow(kind)), kind
    # Not in a place without categories of a provider's.
    w = _ManageWindow("xtream")
    w.mode = "fav"
    assert NO_CATEGORY not in _managed_ids(w)


def test_a_kids_profile_is_never_offered_it():
    assert NO_CATEGORY not in _managed_ids(_ManageWindow("xtream", kids=True))


def test_hide_all_others_covers_it_before_a_whole_list_was_read(app, monkeypatch):
    """The reporter's way: Hide all others the first thing - the rows of no
    category hidden too, though nothing had read the whole list yet."""
    from dopeiptv.ui.dialogs import ContentManagerDialog
    w = _ManageWindow("xtream")
    dlg = ContentManagerDialog(None, "live", w._managed_categories(), w.overrides)
    monkeypatch.setattr(dlg, "_others_asked", lambda n: True)
    lw = dlg.findChildren(QListWidget)[0]
    for i in range(lw.count()):
        if lw.item(i).data(Qt.ItemDataRole.UserRole) == "8":
            lw.item(i).setSelected(True)
    dlg._hide_others()
    assert _shown(ROWS, w.overrides.excluded_ids("live")) == [2]
    # Hidden, it stays listed for the source's clients - shown again from there.
    assert source_load.listed("m1", "live")
    dlg.deleteLater()
