"""Sort-order mixin for MainWindow.

The list sort controls: name / recently-added keys, the per-mode sort setting,
the sort combo sync, and the _sorted() that orders a list of items. Pure logic
moved out of main_window.py; behaviour is identical.
"""
from __future__ import annotations

from datetime import datetime
from typing import Callable

from ..core import category_order
from ..i18n import tr
from .mw_fav_folders import FAV_CAT, FAV_CAT_PREFIX, fav_cat_group
from .widgets import submenu

#: The orders a list can be in, as their words name them (the sort button
#: and its menu, every place alike).
ORDER_WORDS = {"default": "sort_provider", "alpha_asc": "sort_az",
               "alpha_desc": "sort_za", "recent": "option_sort_recent"}
#: What a list's own choice may be: one of them, or what every list follows.
CHOICES = ("global", *ORDER_WORDS)


def order_words(order: str, updated: bool = False, own: bool = False) -> str:
    """An order's words; *updated* for series, whose newest are the
    recently updated ones; *own* for favourites, which have no provider's
    order - theirs is the person's own."""
    if order == "recent" and updated:
        return tr("place_sort_updated")
    if order == "default" and own:
        return tr("sort_own")
    return tr(ORDER_WORDS.get(order, "sort_provider"))


def kept_choice(settings, key: str) -> str:
    """A list's own choice as kept under *key*, read as from outside:
    anything but one of ``CHOICES`` follows every list."""
    raw = settings.value(key, "global")
    return raw if isinstance(raw, str) and raw in CHOICES else "global"


def folder_sort_key(group: str) -> str:
    """A favourites folder's order, one for every list that shows it - TV's,
    Movies' and Series' ★ folder and Home's Favorite folders (#75): by its
    name, "" for the favourites themselves (★ Favorites; Home's in no
    folder). Not synced, as every list's own order (``sort::``)."""
    return f"sort::folder::{group!r}"


def folder_choice(settings, group: str) -> str:
    """A favourites folder's own choice (`folder_sort_key`) - one kept for
    TV's, Movies' or Series' ★ row of it by 1.7.3 (``sort::<mode>::<its
    row>``) carried over the first time, so it is neither lost nor left to
    one list alone."""
    key = folder_sort_key(group)
    if not settings.contains(key):
        row = FAV_CAT if group == "" else FAV_CAT_PREFIX + group
        for mode in ("live", "vod", "series"):
            old = kept_choice(settings, f"sort::{mode}::{row!r}")
            if old != "global":
                settings.setValue(key, old)
                return old
    return kept_choice(settings, key)


class _SortMixin:
    """MainWindow mixin: per-category and global list sort order."""
    @staticmethod
    def _sort_key_name(it):
        return (it.get("name") or it.get("title") or "").lower()

    def _fav_sort_group(self) -> str | None:
        """The favourites folder TV's, Movies' or Series' list shows - ""
        for ★ Favorites, a folder's name -, None for any other list."""
        if getattr(self, "mode", "") not in ("live", "vod", "series") \
                or getattr(self, "series_ctx", None):
            return None
        return fav_cat_group(getattr(self, "_current_cat", None))

    def _sort_setting_key(self) -> str:
        """Per-category sort key, so each category can keep its own order -
        a favourites folder one for every list that shows it."""
        group = _SortMixin._fav_sort_group(self)
        if group is not None:
            return folder_sort_key(group)
        return f"sort::{self.mode}::{getattr(self, '_current_cat', None)!r}"

    def _current_sort_raw(self) -> str:
        """The current category's own choice: 'global' (follow the app-wide
        default) unless it has been overridden."""
        group = _SortMixin._fav_sort_group(self)
        if group is not None:
            return folder_choice(self.settings, group)
        return kept_choice(self.settings, self._sort_setting_key())

    def _sort_options(self, own: bool | None = None) -> list[tuple[str, str]]:
        """The sort menu: first what every category follows - named with
        the order that is - then each order a category can have of its own.
        *own*: a list of favourites, whose provider's order is the person's
        own (the list's own by default)."""
        series = getattr(self, "mode", "") == "series"
        if own is None:
            own = _SortMixin._fav_sort_group(self) is not None
        return ([("global", tr("sort_as_all",
                               order=order_words(self._global_sort_order(), series, own)))]
                + [(k, order_words(k, own=own))
                   for k in ("default", "alpha_asc", "alpha_desc", "recent")])

    def _sync_sort_box(self) -> None:
        """Point the toolbar sort dropdown at the current category's order, so
        it never carries a stale value into _inline_view_changed (which would
        write that order onto whatever category is showing now) - and its
        first entry at the order every category follows now."""
        if not hasattr(self, "sort_box"):
            return
        self.sort_box.blockSignals(True)
        for i, (key, words) in enumerate(self._sort_options()):
            if i < self.sort_box.count() and self.sort_box.itemData(i) == key:
                self.sort_box.setItemText(i, words)
        i = self.sort_box.findData(self._current_sort_raw())
        if i >= 0:
            self.sort_box.setCurrentIndex(i)
        self.sort_box.blockSignals(False)

    def _global_sort_order(self) -> str:
        """The order a category that has none of its own is in: Settings'
        - the Series place recently updated first while none was chosen
        (where the source says when - rows that say nothing keep theirs);
        never a ★ folder, whose one order Home shares (the person's own)."""
        if (getattr(self, "mode", "") == "series" and not getattr(self, "series_ctx", None)
                and not self.settings.contains("sort_order")
                and _SortMixin._fav_sort_group(self) is None):
            return "recent"
        order = str(self.settings.value("sort_order", "default") or "default")
        return order if order in ORDER_WORDS else "default"

    def _current_sort_order(self) -> str:
        """The effective sort order for the current category - its own
        override, or the global default when it is set to follow global."""
        raw = self._current_sort_raw()
        if raw == "global":
            return self._global_sort_order()
        return raw

    def _sort_button_words(self, updated: bool = False) -> str:
        """What the sort button says: the order the list is in now."""
        return order_words(self._current_sort_order(), updated,
                           _SortMixin._fav_sort_group(self) is not None)

    @staticmethod
    def _recency_key(it) -> int:
        # Newest-first key that works across views: provider "added" (a
        # series' "last_modified": when it was last updated), else the
        # history "_watched_at" ISO timestamp.
        for field in ("added", "last_modified"):
            a = it.get(field)
            if a:
                try:
                    return int(a)
                except (TypeError, ValueError):
                    pass
        wa = it.get("_watched_at")
        if wa:
            try:
                return int(datetime.fromisoformat(wa).timestamp())
            except (TypeError, ValueError):
                pass
        return 0

    # -- the categories' own order (#72) ---------------------------------------------

    def _cat_order_now(self) -> str:
        """Settings > Appearance > Lists' "Sort categories by"
        (core/category_order.py)."""
        return category_order.order_of(self.settings.value(category_order.KEY, ""))

    def _ordered_categories(self, cats: list, mode: str | None = None) -> list:
        """The source's categories of *mode* (the list's own by default) in
        the order chosen, each by the name it is shown with."""
        mode = mode or self.mode

        def shown(c) -> str:
            return str(self.overrides.display_name(mode, c.get("category_id"),
                                                   c.get("category_name", "")))
        return category_order.ordered(cats, self._cat_order_now(), shown)

    def _cat_sort_menu(self, menu) -> None:
        """The category column's "Sort categories" with its three orders -
        the setting itself, never a copy of it."""
        from PyQt6.QtGui import QActionGroup
        sub = submenu(menu, tr("ctx_sort_categories"))
        group = QActionGroup(sub)
        group.setExclusive(True)
        now = self._cat_order_now()
        for order, key in ((category_order.DEFAULT, "sort_provider"),
                           (category_order.AZ, "option_sort_az"),
                           (category_order.ZA, "option_sort_za")):
            act = sub.addAction(tr(key))
            act.setCheckable(True)
            act.setChecked(order == now)
            group.addAction(act)
            act.triggered.connect(lambda _c=False, o=order: self._cat_order_set(o))

    def _cat_order_set(self, order: str) -> None:
        if category_order.order_of(order) == self._cat_order_now():
            return
        self.settings.setValue(category_order.KEY, category_order.order_of(order))
        self._cat_order_changed()

    def _cat_order_changed(self) -> None:
        """The categories shown again in their new order, the one picked
        kept picked."""
        if getattr(self, "mode", None) in ("live", "vod", "series"):
            self._cats_again()

    def _cats_again(self) -> None:
        """The category column read again - another order, another language -,
        the row picked kept picked."""
        from PyQt6.QtCore import Qt
        cur = self.cat_list.currentItem()
        if cur is not None and self.mode in ("live", "vod", "series"):
            self._pending_cat_select = cur.data(Qt.ItemDataRole.UserRole)
        self._load_categories()

    def _cat_flags_changed(self) -> None:
        """Settings turned the categories' flags on or off: read again, and
        the column, TV's header and the channel card drawn again."""
        from . import category_flags
        category_flags.settle(self.settings)
        cl = getattr(self, "cat_list", None)
        if cl is not None:
            cl.doItemsLayout()
            cl.viewport().update()
        sync = getattr(self, "_place_tv_sync", None)
        if callable(sync):
            sync()

    def _sorted(self, items: list, order: str | None = None,
                name: Callable[[dict], str] | None = None) -> list:
        """*items* in *order* (the current list's by default), by the name
        each is shown with - a renamed channel by its new name (*name*, the
        list's own by default)."""
        order = order or self._current_sort_order()
        if order in ("alpha_asc", "alpha_desc"):
            if name is None:
                shown = getattr(self, "_display_name_fn", None)
                name = shown() if callable(shown) else None
            key = self._sort_key_name if name is None else \
                (lambda it: (name(it) or "").lower())
            return sorted(items, key=key, reverse=order == "alpha_desc")
        if order == "recent":
            return sorted(items, key=self._recency_key, reverse=True)
        return items
