"""The favourites' folders as the person arranges them (MainWindow mixin):
Edit folder - its name, icon, colour and lock in one window
(ui/fav_folder_dialog.py) - and the folders' own order (core/fav_look.py),
the same everywhere they are listed.

A folder is a name: what is changed here is changed in every store that
holds it - every source's channels, films and series, the stations' and web
streams' (Home's ``_Stores``; a kids profile the source in use alone) - all
of them or none (``_mitt_change``), as Home's folders have always acted. The
look goes beside each store's favourites (``FavoriteStore.set_group_look``);
the order is the profile's own setting (``fav_look.ORDER_KEY``), so a source
that does not hold a folder keeps its place for it all the same.

``_edit_fav_folder(name)`` opens the window; ``_fav_folder_step(name, step,
names)`` moves a folder one place among those a view lists (the menus' Move
up / Move down, Alt+Up / Alt+Down on Home's folders); ``_fav_folders_placed
(shown, names)`` keeps the order a drag left; ``_fav_folders_changed()`` shows
every list of folders again."""

from __future__ import annotations

from functools import partial
from typing import Any, Sequence

from ..core import fav_look, mitt
from ..core.fav_look import Look
from ..core.log import log
from ..core.stores import FAV_DEFAULT_GROUP, FavoriteStore
from ..i18n import tr


#: The ★ Favourites row's data in a category column, and a folder's under
#: it ("__fav__:" + its name) - TV's channels, Movies' films, Series' series.
FAV_CAT = "__fav__"
FAV_CAT_PREFIX = FAV_CAT + ":"
#: The "+ New folder…" row under them: a button, not a category - a click
#: or Enter asks for the new folder's name (``_fav_new_folder_here``).
FAV_NEW = "__fav_new__"
#: A list mode -> the favourites section its ★ Favourites are of.
MODE_SECTION = {"live": "chan", "vod": "movie", "series": "series"}
#: The list modes whose ★ block is folded - its folders and "+ New folder…"
#: out of sight, the ★ row saying how many (each profile's own:
#: core/profiles.OWN_KEYS), as "live,vod". Unfolded by default.
FOLD_KEY = "fav_cat_folded"


def fav_cat_group(data: Any) -> str | None:
    """The folder a ★ row stands for: "" for ★ Favourites itself, the
    folder's name for one under it, None for any other row."""
    if data == FAV_CAT:
        return ""
    if isinstance(data, str) and data.startswith(FAV_CAT_PREFIX):
        return data[len(FAV_CAT_PREFIX):]
    return None


def is_fav_row(data: Any) -> bool:
    """Whether a category column's row is one of the ★ block's: ★ Favourites,
    a folder under it, or "+ New folder…"."""
    return data == FAV_NEW or fav_cat_group(data) is not None


def _looked(name: str, icon: str | None, accent: str | None, store: Any) -> None:
    if name in store.groups:
        store.set_group_look(name, icon=icon, accent=accent)


class _FavFoldersMixin:
    """MainWindow mixin: Edit folder and the folders' own order."""

    # -- the order ------------------------------------------------------------------

    def _fav_order(self) -> list[str]:
        """The folders' order as the profile in use keeps it."""
        return fav_look.parse_order(self.settings.value(fav_look.ORDER_KEY, ""))

    def _fav_order_save(self, order: Sequence[str]) -> None:
        """The order kept - and every list of folders told (each store's
        version moves on, so what stamps them reads again)."""
        text = fav_look.dump_order(list(order))
        if text == str(self.settings.value(fav_look.ORDER_KEY, "") or ""):
            return
        self.settings.setValue(fav_look.ORDER_KEY, text)
        for attr in ("favs", "movie_favs", "series_favs", "radio_favs", "web_favs"):
            store = getattr(self, attr, None)
            if store is not None:
                store.version += 1
        self._fav_folders_changed()

    def _fav_folder_step(self, name: str, step: int, names: Sequence[str]) -> None:
        """Folder *name* one place up (-1) or down (+1) among *names* (the
        folders the view it was asked from lists)."""
        self._fav_order_save(fav_look.stepped(self._fav_order(), names, name, step))

    def _fav_folders_placed(self, shown: Sequence[str], names: Sequence[str]) -> None:
        """The order a drag left: *shown* the folders in their new order,
        *names* every folder the view lists."""
        self._fav_order_save(fav_look.placed(self._fav_order(), names, shown))

    def _fav_step_can(self, name: str, step: int, names: Sequence[str]) -> bool:
        shown = fav_look.in_order(names, self._fav_order())
        if name not in shown:
            return False
        j = shown.index(name) + (1 if step > 0 else -1)
        return 0 <= j < len(shown)

    def _fav_folders_changed(self) -> None:
        """Every list of folders shown again: the category column, Home's
        folders, the ★ Favourites of TV, Movies and Series."""
        try:
            self._mitt_after_folders()
        except Exception:
            log.exception("favourites: the folders were not shown again")
        self._fav_after_change()

    # -- a folder's look ---------------------------------------------------------------

    def _fav_folder_look(self, name: str) -> Look:
        """Folder *name*'s look: each part the first store's that gives it
        (the source in use's first)."""
        try:
            from .mw_mitt import _Stores
            every = _Stores(self).every()
        except Exception:
            every = []
        return fav_look.first_look(st.group_color(name) for _src, _sec, st in every
                                   if name in st.groups)

    def _fav_folder_looks(self, store: Any, names: Sequence[str]) -> dict[str, Look]:
        """The looks of a store's folders, each as every source has it (one
        read of the stores for all of them)."""
        try:
            from .mw_mitt import _Stores
            every = _Stores(self).every()
        except Exception:
            every = []
        others = [st for _src, _sec, st in every if st is not store]
        out = {}
        for n in names:
            raws = [store.group_color(n)] + [st.group_color(n) for st in others
                                             if n in st.groups]
            out[n] = fav_look.first_look(raws)
        return out

    # -- a favourite's mark in the lists ------------------------------------------------

    #: A list kind -> the favourites section it marks (History's by its row's kind).
    _MARK_SECTION = {"live": "chan", "fav": "chan", "vod": "movie", "series": "series",
                     "radio": "radio", "web": "web"}
    _MARK_IDENT = {"chan": "stream_id", "movie": "stream_id", "series": "series_id",
                   "radio": "stationuuid", "web": "url"}

    def favorite_look(self, item: dict, kind: str) -> Look | None:
        """How a favourite is marked where its list paints the star: the
        look of its first folder (in the person's order) that has an icon -
        else of its first folder, for its colour -, a plain one for a
        favourite in no folder of its own, None for a title that is no
        favourite. A folder locked while the lock is shut never shows - one
        locked in any store is locked everywhere (``_fav_locks``)."""
        if not item or not self.is_favorite_item(item, kind):
            return None
        if item.get("_xs"):
            return Look()               # another source's: its own star
        if kind == "history":
            hk = item.get("_kind")
            kind = {"movie": "vod", "series": "series"}.get(hk, hk)
        section = self._MARK_SECTION.get(kind)
        store = self._fav_store(section) if section else None
        if store is None:
            return Look()
        names = store.folders_of(item.get(self._MARK_IDENT[section]))
        if not names:
            return Look()
        if not getattr(self.parental, "session_unlocked", False):
            shut = self._fav_locks()
            names = [n for n in names if n not in shut]
        looks = [store.group_look(n) for n in names]
        for look in looks:
            if look.icon:
                return look
        return looks[0] if looks else Look()

    # -- a folder's row in the category column -----------------------------------------

    #: How far a folder's row is set in under its heading where the style
    #: cannot be asked (_folder_indent).
    FOLDER_INDENT = 14

    def _fav_folder_item(self, data: Any, title: str, look: Look, locked: bool = False):
        """A folder's row in the category column: its icon in its colour (a
        plain folder in the muted ink for one with none), set in under its
        heading, its name - with the lock's mark while it is locked."""
        from PyQt6.QtCore import QRectF, Qt
        from PyQt6.QtGui import QColor, QIcon, QPainter, QPixmap
        from PyQt6.QtWidgets import QListWidgetItem
        from . import fav_icons
        from .channel_list import INDENT_ROLE
        from .theme import P
        text = f"{title}  {tr('cat_locked_suffix')}" if locked else title
        it = QListWidgetItem(text)
        it.setData(Qt.ItemDataRole.UserRole, data)
        indent = self._folder_indent()
        dpr = self.devicePixelRatioF() if hasattr(self, "devicePixelRatioF") else 1.0
        pm = QPixmap(round((16 + indent) * dpr), round(16 * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        try:
            rtl = self.cat_list.layoutDirection() == Qt.LayoutDirection.RightToLeft
            box = QRectF(0 if rtl else indent, 0, 16, 16)
            ink = QColor(fav_icons.accent_hex(look) or P.get("muted", "#8B8B96"))
            if not fav_icons.paint_icon(p, box, look, ink):
                fav_icons.paint_drawn(p, box, fav_look.DEFAULT_ICON, ink)
        finally:
            p.end()
        it.setIcon(QIcon(pm))
        it.setData(INDENT_ROLE, indent)
        words = fav_icons.words_of(look)
        if words:
            it.setData(Qt.ItemDataRole.AccessibleTextRole, f"{text}, {words}")
        return it

    # -- ★ Favourites in TV, Movies and Series ------------------------------------------

    def _fav_cat_store(self) -> Any:
        """The favourites the list mode's ★ rows are of (None elsewhere)."""
        return self._fav_store(MODE_SECTION.get(self.mode))

    def _fav_cat_items(self) -> list:
        """The ★ Favourites row and its folders' for the category column of
        TV, Movies or Series - none while there are no favourites of that
        kind. A locked folder says so (a kids profile does not see it).
        Folded (``FOLD_KEY``), the ★ row alone, saying how many folders it
        holds - unless the row remembered for this list is one of them: the
        block unfolds for it."""
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QListWidgetItem
        from .channel_list import FOLD_ROLE, OWN_ROLE
        store = self._fav_cat_store()
        if store is None:
            return []
        groups = store.custom_groups()
        if not store.items() and not groups:
            return []
        head = QListWidgetItem(tr("nav_favorites"))
        head.setData(Qt.ItemDataRole.UserRole, FAV_CAT)
        self._own_mark(head, "star")        # mw_lists: the drawn star, in gold
        kids = bool(getattr(self, "_profile_kids", lambda: False)())
        unlocked = bool(getattr(self.parental, "session_unlocked", False))
        locks = self._fav_locks()
        shown = [g for g in groups if not (kids and g in locks and not unlocked)]
        folded = bool(shown) and self.mode in self._fav_folded_modes()
        if folded and getattr(self, "_last_cat", {}).get(self.mode) in \
                {FAV_CAT_PREFIX + g for g in shown}:
            folded = False                  # a folder of it is the list to show
            self._fav_set_folded(self.mode, False)
        if shown:
            head.setData(FOLD_ROLE, (folded, len(shown)))
            state = tr("fav_folded") if folded else tr("fav_unfolded")
            words = f"{tr('nav_favorites')}, {state}"
            if folded:
                words += ", " + tr("local_n_folders", n=len(shown))
            head.setData(Qt.ItemDataRole.AccessibleTextRole, words)
        out = [head]
        if not folded:
            looks = self._fav_folder_looks(store, shown)
            for g in shown:
                locked = g in locks and not unlocked
                out.append(self._fav_folder_item(FAV_CAT_PREFIX + g, g, looks[g], locked))
            out.append(self._fav_new_item())
        for item in out[1:]:
            item.setData(OWN_ROLE, True)     # the app's own rows (the hairline under them)
        return out

    def _folder_indent(self) -> int:
        """How far a folder's icon is set in under ★ Favourites: right under
        its words, wherever the style puts them."""
        from .channel_list import icon_text_offset
        try:
            return icon_text_offset(self.cat_list)
        except Exception:
            return self.FOLDER_INDENT

    # -- folding the ★ block away --------------------------------------------------------

    def _fav_folded_modes(self) -> set[str]:
        raw = str(self.settings.value(FOLD_KEY, "") or "")
        return {m for m in raw.split(",") if m in MODE_SECTION}

    def _fav_set_folded(self, mode: str, folded: bool) -> None:
        modes = self._fav_folded_modes()
        if (mode in modes) == folded:
            return
        if folded:
            modes.add(mode)
        else:
            modes.discard(mode)
        self.settings.setValue(FOLD_KEY, ",".join(m for m in MODE_SECTION if m in modes))

    def _fav_fold(self, want: Any = None) -> None:
        """The ★ block of the list shown folded (*want* True), unfolded
        (False) or the other way (None) - its chevron, Left / Right on its
        row. A folder picked as it folds: ★ Favourites picked in its place."""
        from PyQt6.QtCore import Qt
        if self.mode not in MODE_SECTION or getattr(self, "series_ctx", None):
            return
        folded = self.mode in self._fav_folded_modes()
        fold = (not folded) if want is None else bool(want)
        if fold == folded:
            return
        self._fav_set_folded(self.mode, fold)
        cl = self.cat_list
        cur = cl.currentItem()
        picked = cur.data(Qt.ItemDataRole.UserRole) if cur is not None else None
        if fold and (picked == FAV_NEW or fav_cat_group(picked)):
            for i in range(cl.count()):
                if cl.item(i).data(Qt.ItemDataRole.UserRole) == FAV_CAT:
                    cl.setCurrentRow(i)     # every favourite of the kind
                    break
        self._fav_cat_refresh(reload=False)

    def _fav_unfold_for(self, store: Any) -> None:
        """A folder made in *store*: its list's ★ block unfolded, so the
        new folder is in sight."""
        for mode, section in MODE_SECTION.items():
            if self._fav_store(section) is store:
                self._fav_set_folded(mode, False)

    def _fav_new_item(self):
        """The "+ New folder…" row at the end of the ★ block: a plus where a
        folder has its icon, set in as the folders are, in the muted ink."""
        from PyQt6.QtCore import QPointF, Qt
        from PyQt6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
        from PyQt6.QtWidgets import QListWidgetItem
        from .channel_list import INDENT_ROLE
        from .theme import P
        text = tr("ctx_new_folder")
        it = QListWidgetItem(text)
        it.setData(Qt.ItemDataRole.UserRole, FAV_NEW)
        it.setData(Qt.ItemDataRole.AccessibleTextRole, text)
        ink = QColor(P.get("muted", "#8B8B96"))
        it.setData(Qt.ItemDataRole.ForegroundRole, ink)
        indent = self._folder_indent()
        dpr = self.devicePixelRatioF() if hasattr(self, "devicePixelRatioF") else 1.0
        pm = QPixmap(round((16 + indent) * dpr), round(16 * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            pen = QPen(ink)
            pen.setWidthF(1.6)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            rtl = self.cat_list.layoutDirection() == Qt.LayoutDirection.RightToLeft
            cx = (8 if rtl else indent + 8)
            p.drawLine(QPointF(cx - 5, 8), QPointF(cx + 5, 8))
            p.drawLine(QPointF(cx, 3), QPointF(cx, 13))
        finally:
            p.end()
        it.setIcon(QIcon(pm))
        it.setData(INDENT_ROLE, indent)
        return it

    def _fav_new_folder_here(self) -> None:
        """"+ New folder…" under ★ Favourites: a folder of the list mode's
        kind made with the name typed, and picked - an empty folder says how
        to fill it. Cancelled: the category the list shows picked again."""
        from PyQt6.QtCore import Qt
        from . import message_box
        store = self._fav_cat_store()
        if store is None:
            return
        name, ok = message_box.get_text(self, tr("ctx_new_folder"), tr("prompt_folder_name"))
        name = (name or "").strip()
        cl = self.cat_list
        if ok and name and name != FAV_DEFAULT_GROUP:
            store.ensure_group(name)
            log.info("favourites: a folder made under ★ Favourites")
            self._fav_unfold_for(store)
            self._fav_folders_changed()
            want = FAV_CAT_PREFIX + name
        else:
            want = getattr(self, "_current_cat", None)
        for i in range(cl.count()):
            if cl.item(i).data(Qt.ItemDataRole.UserRole) == want:
                if want == getattr(self, "_current_cat", None):
                    # What the list shows already: only the row picked again.
                    cl.blockSignals(True)
                    cl.setCurrentRow(i)
                    cl.blockSignals(False)
                else:
                    cl.setCurrentRow(i)
                return

    def _fav_edit_picked(self) -> None:
        """The header's Edit folder: the ★ folder the list shows."""
        group = fav_cat_group(getattr(self, "_current_cat", None))
        if group:
            self._edit_fav_folder(group)

    def _fav_edit_tool_sync(self) -> None:
        """The headers' Edit folder shown only while a ★ folder is the list
        shown in TV, Movies or Series."""
        from PyQt6 import sip
        group = fav_cat_group(getattr(self, "_current_cat", None)) \
            if getattr(self, "mode", None) in MODE_SECTION else None
        off = not group
        live = []
        for header, btn in getattr(self, "_place_folder_tools", None) or ():
            if sip.isdeleted(btn) or sip.isdeleted(header):
                continue
            live.append((header, btn))
            if getattr(btn, "_off", None) != off:
                header.set_off(btn, off)
        self._place_folder_tools = live

    def _fav_locks(self) -> set[str]:
        """Every folder locked, whether the lock is shut or not: a folder of
        a name is locked when any store that holds it keeps it so, as Home's
        folders read it (``_mitt_lock_union``) - read again once any store
        changed or the lock, the profile or the sources did."""
        key = (FavoriteStore.edits, self._mitt_made_for())
        kept = getattr(self, "_fav_locks_kept", None)
        if kept is not None and kept[0] == key:
            return set(kept[1])
        try:
            got = set(self._mitt_lock_union())
            self._fav_locks_kept = (key, frozenset(got))
            return got
        except Exception:
            log.exception("favourites: the folders' locks could not be read")
            favs = getattr(self, "favs", None)
            return favs.locked_groups() if favs is not None else set()

    def _fav_shut(self) -> tuple[str, ...]:
        """The folders whose favourites the lists leave out now: every one
        locked in any store (``_fav_locks``) while the lock is shut, none
        once it is open."""
        if getattr(self.parental, "session_unlocked", False):
            return ()
        return tuple(self._fav_locks())

    def _lock_changed(self) -> None:
        """ParentalControl.on_change: the lock shut or opened, whatever did
        it (Lock now, a PIN given, a profile switched, the PIN set or
        cleared) - followed once that is done (``_lock_followed``)."""
        from PyQt6.QtCore import QTimer
        if getattr(self, "_hs_card", None) is not None:
            self._hs_activity_sync()
        t = getattr(self, "_lock_timer", None)
        if t is None:
            t = self._lock_timer = QTimer(self)
            t.setSingleShot(True)
            t.setInterval(0)
            t.timeout.connect(self._lock_followed)
        t.start()

    def _lock_followed(self) -> None:
        """What holds favourites outside the category column, which its own
        path reads again, follows the lock: Home read again - a folder its
        page shows that is locked now left for Favorites - and Home
        Assistant's list sent again."""
        try:
            from .mw_mitt import LOOSE
            if self._mitt_folder != LOOSE and self._mitt_locked(self._mitt_folder):
                self._mitt_folder = LOOSE
            self._mitt_refresh()
            self._events_favorites()
        except Exception:
            log.exception("favourites: the lock not followed")

    def _fav_cat_locked(self, data: Any) -> bool:
        """Whether the ★ folder *data* is locked (in any store, as Home's
        folders keep it)."""
        group = fav_cat_group(data)
        return bool(group) and group in self._fav_locks()

    def _fav_cat_rows(self, data: Any) -> list[dict]:
        """What a ★ row lists: the favourites of the list mode's kind - every
        folder's for ★ Favourites, one folder's for a folder - as the lists
        may show them (hidden and locked categories, a kids profile's), none
        of a folder that is locked while the lock is shut."""
        group = fav_cat_group(data)
        store = self._fav_cat_store()
        if store is None or group is None:
            return []
        unlocked = bool(getattr(self.parental, "session_unlocked", False))
        locked = () if unlocked else tuple(self._fav_locks())
        if group and group in locked:
            return []
        rows = store.items(group or None, exclude_groups=locked)
        keep = self._catalog_filter(self.mode)
        return [r for r in rows if keep(r)]

    def _fav_stores_changed(self) -> None:
        """A store's favourites changed: the ★ rows follow once it settles."""
        from PyQt6.QtCore import QTimer
        t = getattr(self, "_fav_cat_timer", None)
        if t is None:
            t = self._fav_cat_timer = QTimer(self)
            t.setSingleShot(True)
            t.setInterval(200)
            t.timeout.connect(self._fav_after_change)
        t.start()

    def _fav_after_change(self) -> None:
        """What lists favourites shown again: the ★ rows, the Favourites
        rows over TV, Movies and Series, a favourite's mark where the lists
        draw one (``_fav_marks_redraw``)."""
        for name in ("_fav_cat_refresh", "_place_tv_favs", "_pf_rows_refresh",
                     "_ps_rows_refresh", "_fav_marks_redraw"):
            fn = getattr(self, name, None)
            if callable(fn):
                try:
                    fn()
                except Exception:
                    log.exception("favourites: %s did not follow", name)

    def _fav_marks_redraw(self) -> None:
        """A favourite's mark drawn again where the lists draw one - the
        channel list, the Movies and Series places' cards: a folder's look
        changed (Edit folder…) shows on every card, not only those a window
        lay over."""
        from PyQt6 import sip
        place = getattr(self, "_place_series", None)
        for view in (getattr(self, "listw", None), getattr(self, "_pf_view", None),
                     getattr(place, "grid", None)):
            if view is not None and hasattr(view, "viewport") and not sip.isdeleted(view):
                view.viewport().update()

    def _fav_cat_refresh(self, reload: bool = True) -> None:
        """The ★ rows of the category column made again in place - the row
        picked stays picked (a folder renamed: the one it became), the list
        shown again when it is one of them (not for a fold: *reload*
        False, the list is as it was)."""
        from PyQt6.QtCore import Qt
        if self.mode not in MODE_SECTION or getattr(self, "series_ctx", None):
            return
        cl = self.cat_list
        rows = [i for i in range(cl.count())
                if is_fav_row(cl.item(i).data(Qt.ItemDataRole.UserRole))]
        cur = cl.currentItem()
        picked = cur.data(Qt.ItemDataRole.UserRole) if cur is not None else None
        at = rows[0] if rows else self._fav_cat_place()
        if at < 0:
            return
        new = self._fav_cat_items()
        cl.blockSignals(True)
        try:
            for i in reversed(rows):
                cl.takeItem(i)
            for k, item in enumerate(new):
                cl.insertItem(at + k, item)
            if fav_cat_group(picked) is not None:
                keys = [it.data(Qt.ItemDataRole.UserRole) for it in new]
                if picked in keys:
                    cl.setCurrentRow(at + keys.index(picked))
        finally:
            cl.blockSignals(False)
        if fav_cat_group(picked) is not None:
            keys = [it.data(Qt.ItemDataRole.UserRole) for it in new]
            if picked not in keys:
                cl.setCurrentRow(0)         # the folder went: back to All
            elif reload:
                self._load_items(picked)

    def _fav_cat_place(self) -> int:
        """Where the ★ rows go in the column: after All and the other ways
        to see the whole source - Every source, Continue watching, Recently
        added, the series followed."""
        from PyQt6.QtCore import Qt
        cl = self.cat_list
        if cl.count() == 0:
            return -1
        from ..core import every_source
        views = {every_source.CATEGORY, "__continue__", "__recent__", "__followed__"}
        at = 1
        while at < cl.count() and cl.item(at).data(Qt.ItemDataRole.UserRole) in views:
            at += 1
        return at

    # -- Edit folder -------------------------------------------------------------------

    def _edit_fav_folder(self, name: str) -> None:
        """Edit folder *name*: its name, icon, colour and - for one of
        channels - its lock, in every source that holds it."""
        if not name or name == FAV_DEFAULT_GROUP:
            return
        from .fav_folder_dialog import FolderDialog
        from .mw_mitt import _lock_off, _lock_on, _move_lock, _renamed, _Stores
        locked = self._mitt_lock_real(name)
        if locked and not getattr(self.parental, "session_unlocked", False) \
                and not self._request_unlock():
            return
        stores = _Stores(self)
        every = stores.every()
        holding = [(src, sec, st) for src, sec, st in every if name in st.groups]
        look = fav_look.first_look(st.group_color(name) for _src, _sec, st in holding)
        others = sorted({g for _src, _sec, st in every for g in st.groups
                         if g not in (name, FAV_DEFAULT_GROUP)}, key=str.casefold)
        lockable = locked or any(sec == "chan" for _src, sec, _st in holding)
        dlg = FolderDialog(self, name, look, others, lockable, locked)
        if not dlg.exec():
            return
        new, want_look, want_locked = dlg.name, dlg.look, dlg.locked
        if want_locked and not locked and not self._ensure_pin_configured():
            return
        renaming = new not in (name, FAV_DEFAULT_GROUP)
        target = new if renaming else name
        steps: list = []
        if renaming:
            steps += [(st, partial(_renamed, name, new)) for _src, _sec, st in every
                      if name in st.groups]
            steps += [(st, partial(_move_lock, name, new)) for _src, _sec, st in every
                      if name in st.locked_groups()]
        icon = want_look.icon if want_look.icon != look.icon else None
        accent = want_look.accent if want_look.accent != look.accent else None
        if icon is not None or accent is not None:
            steps += [(st, partial(_looked, target, icon, accent)) for _src, _sec, st in holding]
        if want_locked != locked:
            if want_locked:
                owners: list = []
                for src, sec, _st in holding:
                    owner = stores.owner(src, sec)
                    if owner is not None and all(o is not owner for o in owners):
                        owners.append(owner)
                steps += [(o, partial(_lock_on, target)) for o in owners]
            else:
                steps += [(st, partial(_lock_off, target)) for _src, _sec, st in every
                          if target in st.locked_groups() or name in st.locked_groups()]
        if not steps or not self._mitt_change(steps):
            return
        if renaming:
            kids = bool(getattr(self, "_profile_kids", lambda: False)())
            self._fav_order_save(fav_look.renamed(self._fav_order(), name, new, keep_old=kids))
            self._mitt_orders_edit(lambda o: mitt.order_renamed(o, name, new))
            if getattr(self, "_mitt_folder", None) == name:
                self._mitt_folder = new
        if want_locked and not locked:
            self.parental.lock_session()
        log.info("favourites: a folder edited%s", " (renamed)" if renaming else "")
        self._fav_folders_changed()

    def _fav_folder_menu_items(self, menu: Any, name: str, names: Sequence[str]) -> None:
        """A folder's own entries on a menu: Edit folder…, Move up, Move
        down (each only where it can)."""
        menu.addAction(tr("ctx_edit_folder"), partial(self._edit_fav_folder, name))
        up = menu.addAction(tr("ctx_folder_up"), partial(self._fav_folder_step, name, -1,
                                                         list(names)))
        up.setEnabled(self._fav_step_can(name, -1, names))
        down = menu.addAction(tr("ctx_folder_down"), partial(self._fav_folder_step, name, 1,
                                                             list(names)))
        down.setEnabled(self._fav_step_can(name, 1, names))
