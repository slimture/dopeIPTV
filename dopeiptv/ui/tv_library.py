"""TV mode's Library (core/tv_library.py says what is in it, the window's
ui/mw_tv_library.py reads and plays it): this computer's films, series,
other videos, music, recordings, downloads and radio - and, while a home
server is paired that this computer may watch, the server's own, in a
library of their own that never mixes with this computer's.

Laid out as Movies and Series are: the categories in a column on the left
- over them the two libraries, This computer and the home server, as two
tabs while there are two - and on the right what the category holds, in
posters or in a big list. OK on a series or an album opens it (its
episodes, its songs), OK on a title plays it through the window's own
path; Back goes up a step, then to the categories, then out. Every way in
is the remote's, a game controller's and the phone remote's alike.
"""

from __future__ import annotations

from typing import Any

from PyQt6 import sip
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QHBoxLayout, QStackedWidget, QVBoxLayout, QWidget

from ..core import tv_library as tl
from ..core import view_size
from ..i18n import tr
from .tv_mode import TvPage, TvScreen
from .tv_widgets import TvGrid, TvList, TvTile, px

#: The categories a big list shows better than posters - a logo or a
#: recording's channel beside a line - and those of logos alone.
LISTED = {tl.RECORDINGS, tl.RADIO}


class LibraryScreen(TvScreen):
    """The Library tab (the module's docstring)."""

    key = "library"

    def __init__(self, page: TvPage) -> None:
        super().__init__(page)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(px(30))
        left = QVBoxLayout()
        left.setSpacing(px(12))
        libs = QHBoxLayout()
        libs.setSpacing(px(6))
        self.lib_tiles: list[TvTile] = []
        for where, words in ((tl.HERE, "set_card_this_computer"), (tl.SERVER, "hs_title")):
            # As wide as its words, as the page's own tabs are.
            tile = TvTile(tr(words), w=150, h=64, kind="tab")
            tile.setMinimumWidth(px(80))
            tile.payload = ("library", where)
            tile.clicked.connect(self._lib_clicked)
            libs.addWidget(tile)
            self.lib_tiles.append(tile)
        libs.addStretch(1)
        self.libs_row = QWidget()
        self.libs_row.setLayout(libs)
        self.libs_row.setFixedHeight(px(64 + 2 * TvTile.RING))
        left.addWidget(self.libs_row)
        self.left_title = self._title(tr("tv_categories"))
        left.addWidget(self.left_title)
        self.cats = TvList(logos=False, row_h=78)
        self.cats.setAccessibleName(tr("tv_categories"))
        left.addWidget(self.cats, 1)
        lay.addLayout(left, 3)
        right = QVBoxLayout()
        self.head = self._title("")
        right.addWidget(self.head)
        self.stack = QStackedWidget()
        self.grid = TvGrid(self.w.poster_art, self._art)
        self.list = TvList(loader=self.w.logos, sub_fn=self._sub, row_h=96)
        # A series' episodes, an album's songs: words alone, as Series' own.
        self.plain = TvList(loader=None, logos=False, sub_fn=self._sub, row_h=84)
        self.views = (self.grid, self.list, self.plain)
        for view in self.views:
            self.stack.addWidget(view)
            view.setAccessibleName(tr("local_place_library"))
        right.addWidget(self.stack, 1)
        self.note = self._note("")
        self.note.hide()
        right.addWidget(self.note)
        lay.addLayout(right, 8)
        self.where = tl.HERE
        self.opened: dict | None = None     # a series or an album open
        self.rows: list[dict] = []
        self._gen = 0
        self._entered = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(300)
        self._timer.timeout.connect(self.load_items)
        self.cats.selectionModel().currentChanged.connect(self._cat_moved)
        self._sync_libs()

    # -- what it shows ---------------------------------------------------------------------
    @staticmethod
    def _art(it: dict) -> Any:
        return it.get("stream_icon") or None

    @staticmethod
    def _sub(it: dict) -> tuple[str, float | None]:
        return str(it.get("_sub") or ""), it.get("_frac")

    def _server_label(self) -> str:
        fn = getattr(self.w, "_tvl_server", None)
        return str(fn() or "") if callable(fn) else ""

    def _sync_libs(self) -> None:
        """The two libraries' tabs while the server's is to be had, else
        none - and this computer's then."""
        server = self._server_label()
        if not server and self.where == tl.SERVER:
            self.where = tl.HERE
        words = {tl.HERE: tr("set_card_this_computer"), tl.SERVER: server}
        for tile in self.lib_tiles:
            where = tile.payload[1]
            if words[where] and tile.title != words[where]:
                tile.set_text(words[where])
            tile.current = where == self.where
            tile.update()
        self.libs_row.setVisible(bool(server))
        self.left_title.setVisible(not server)

    def enter(self) -> None:
        self.grid.set_scale(view_size.tv_mode_scale(
            view_size.tv_mode_size(getattr(self.w, "settings", None))))
        before = self.where
        self._sync_libs()
        if not self._entered or before != self.where:
            self._entered = True
            self._load_categories()
        elif self.opened is None:
            self.load_items(keep=True)

    def rebuild(self) -> None:
        """Another profile or source: read again from the top."""
        self._gen += 1
        self._timer.stop()
        self._entered = False
        self.opened = None
        self.cats.set_items([], "cat")
        for view in self.views:
            view.set_items([], "rec")
        self.head.setText("")
        self.note.hide()
        if self.page.current == self.key:
            self.enter()

    def _load_categories(self, row: int = 0) -> None:
        fn = getattr(self.w, "_tvl_categories", None)
        cats = fn(self.where) if callable(fn) else []
        rows = [{"name": tr(tl.WORDS[c]), "_cat": c} for c in cats]
        self.cats.set_items(rows, "cat", row)
        self.opened = None
        if not rows:
            self.head.setText("")
            for view in self.views:
                view.set_items([], "rec")
            self.note.setText(tr("tv_nothing_here"))
            self.note.show()
            return
        self.load_items()

    def _cat_moved(self, *_a) -> None:
        self._timer.start()

    def category(self) -> str:
        cat = self.cats.current_item() or {}
        return str(cat.get("_cat") or "")

    def load_items(self, keep: bool = False) -> None:
        """The category picked, read - or the series or album open in it."""
        self._timer.stop()
        cat = self.category()
        if not cat:
            return
        self._gen += 1
        gen = self._gen
        opened = self.opened
        if opened is None:
            self.head.setText(tr(tl.WORDS[cat]))
        if not keep:
            self._show([], cat, "")
            self.note.setText(tr("local_scanning"))
            self.note.show()
        ask = getattr(self.w, "_tvl_rows", None)
        if not callable(ask):
            return
        where = self.where

        def done(rows: list, note: str = "", gen=gen, cat=cat) -> None:
            if gen != self._gen or sip.isdeleted(self) or where != self.where:
                return
            self._show(list(rows or []), cat, note, keep=keep)

        ask(where, cat, opened, done)

    def _view_for(self, cat: str) -> TvGrid | TvList:
        if self.opened is not None:
            return self.plain       # a series' episodes, an album's songs
        return self.list if cat in LISTED else self.grid

    def _show(self, rows: list[dict], cat: str, note: str, keep: bool = False) -> None:
        view = self._view_for(cat)
        old, self.rows = self.rows, rows
        at = view.row() if keep and view.count() else 0
        if keep and rows and all(r.get("_id") for r in rows) \
                and self.stack.currentWidget() is view:
            ids = [r["_id"] for r in rows]
            if ids == [r.get("_id") for r in old] and view.items() == old:
                # The same titles, further on: drawn again where they stand.
                for a, b in zip(old, rows, strict=True):
                    a.clear()
                    a.update(b)
                self.rows = old
                view.viewport().update()
                return
            # The focus stays on its title - a download that is done becomes
            # its film or its series -, else where it was.
            cur = old[at] if 0 <= at < len(old) else {}
            at = next((ids.index(i) for i in (cur.get("_id"), cur.get("_done_id"))
                       if i in ids), min(at, len(rows) - 1))
        self.stack.setCurrentWidget(view)
        if isinstance(view, TvList):
            view.set_items(rows, "rec", at)
        else:
            view.set_items(rows, "vod")
            if at and at < len(rows):
                view.set_row(at)
        self.note.setVisible(not rows)
        self.note.setText(note or tr("tv_nothing_here"))
        if keep and not rows and self.page.current == self.key \
                and self.page.focus_widget() in (None, *self.views):
            self.page.set_focus(self.cats)      # its last title is gone

    def downloads_changed(self) -> None:
        """A download moved on, was added or is gone (the window's beat):
        Downloads read again where it shows, the focus kept."""
        if self.page.current != self.key or self.where != tl.HERE \
                or self._timer.isActive() or self.category() != tl.DOWNLOADS:
            return
        self.load_items(keep=True)
        if self.opened is not None and not self.rows:
            self.opened = None                  # the series' last episode deleted
            self.load_items(keep=True)
            shown = self.shown()
            if isinstance(shown, (TvGrid, TvList)) and shown.count():
                self.page.set_focus(shown)

    def download_target(self, cur: QWidget | None) -> tuple | None:
        if cur not in self.views:
            return None
        it = cur.current_item()      # type: ignore[union-attr]
        if not isinstance(it, dict):
            return None
        if it.get("_dl_job"):
            return ("job", it["_dl_job"])
        if it.get("_dl") is not None:
            return ("item", it["_dl"])
        if it.get("_dl_series"):
            return ("items", it["_dl_series"], str(it.get("name") or ""))
        return ("server", it) if self.where == tl.SERVER and it.get("_srvlib") else None

    def open_folder(self, row: dict) -> None:
        """A series' episodes or an album's songs, in place of the posters."""
        self.opened = row
        self.head.setText(str(row.get("name") or ""))
        self.load_items()
        if self.page.current == self.key:
            self.page.set_focus(self.plain)

    # -- the remote ------------------------------------------------------------------------
    def _lib_clicked(self) -> None:
        tile = self.sender()
        if not isinstance(tile, TvTile) or not isinstance(tile.payload, tuple):
            return
        where = str(tile.payload[1])
        if where == self.where:
            if self.cats.count():
                self.page.set_focus(self.cats)
            return
        self.where = where
        self._sync_libs()
        self._load_categories()
        if self.cats.count():
            self.page.set_focus(self.cats)

    def shown(self) -> QWidget:
        return self.stack.currentWidget()

    def focusables(self) -> list[QWidget]:
        out: list[QWidget] = []
        if not self.libs_row.isHidden():
            out.extend(self.lib_tiles)
        out.append(self.cats)
        shown = self.shown()
        if isinstance(shown, (TvGrid, TvList)) and shown.count():
            out.append(shown)
        return out

    def first_focus(self) -> QWidget | None:
        return self.cats if self.cats.count() else super().first_focus()

    def activate(self, cur: QWidget) -> None:
        if cur is self.cats:
            if self._timer.isActive() or self.opened is not None:
                self.opened = None
                self.load_items()
            shown = self.shown()
            if isinstance(shown, (TvGrid, TvList)) and shown.count():
                self.page.set_focus(shown)
            return
        if cur not in self.views:
            return
        it = cur.current_item()      # type: ignore[union-attr]
        if not isinstance(it, dict):
            return
        if it.get("_open"):
            self.open_folder(it)
            return
        play = getattr(self.w, "_tvl_play", None)
        if callable(play):
            play(self.where, self.category(), it, list(self.rows), self.opened)

    def back(self, cur: QWidget | None) -> bool:
        if self.opened is not None and cur in self.views:
            self.opened = None
            self.load_items()
            shown = self.shown()
            self.page.set_focus(shown if isinstance(shown, (TvGrid, TvList))
                                and shown.count() else self.cats)
            return True
        if cur in self.views:
            self.page.set_focus(self.cats)
            return True
        return False

    def focused_item(self, cur: QWidget | None) -> dict | None:
        return None                 # the red key's favourite is a channel's

    def server_changed(self) -> None:
        """The paired server came, went, changed or may do something else
        here (mw_tv_library's _tvl_server_changed): the tabs again, and its
        library read anew where it shows - nothing kept open of the server
        before."""
        before = self.where
        self._sync_libs()
        if before == self.where != tl.SERVER:
            return                      # this computer's own is what shows
        if self.page.current != self.key:
            self._entered, self.opened = False, None    # read as it is next opened
            return
        self._load_categories(max(0, self.cats.row()))
        if self.page.focus_widget() not in (*self.focusables(), *self.page.tabs):
            self.page.set_focus(self.first_focus())
