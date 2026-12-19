"""Find programmes in the open guide without reading other sources or tuning."""

from __future__ import annotations

import time
from threading import Event

from PyQt6 import sip
from PyQt6.QtCore import QEvent, Qt, QThreadPool, QTimer
from PyQt6.QtWidgets import QLineEdit

from ..core.guide_rows import title_hits
from ..core.search_all import window
from ..core.workers import run_async
from ..i18n import tr


def _search(token, guide, channels, text, start, delay_s):
    # Rank against XMLTV's clock, then jump to the card's air time.
    now = time.time() - delay_s
    try:
        hits = title_hits(guide, channels, text, start - delay_s, window(now)[1], now, token.is_set)
        if delay_s:
            hits = [(i, stamp + delay_s, title) for i, stamp, title in hits]
    except (ValueError, IndexError, TypeError, KeyError):
        # A broken schedule must not take the channel-name filter with it.
        hits = []
    return token, hits


class GuideFilter(QLineEdit):
    """Names filter immediately. Title matches arrive together, in airing order."""

    def __init__(self, grid):
        super().__init__(grid)
        self.grid = grid
        self.normal = (grid._start, grid._stop)
        self._key = None
        self._pending: Event | None = None
        self._hits: list[tuple[int, float, str]] = []
        self._rows: dict[int, int] = {}
        self.reveal: tuple[int, float, str] | None = None
        self._next = 0
        self._jump_pending = False
        self._delay = QTimer(self)
        self._delay.setSingleShot(True)
        self._delay.setInterval(140)
        self._delay.timeout.connect(self._start_search)
        self.set_sport(False)

    def set_sport(self, on: bool) -> None:
        label = tr("epg_filter_channels" if on else "epg_filter_programmes")
        self.setPlaceholderText(label)
        self.setAccessibleName(label)
        self.setToolTip("" if on else tr("epg_filter_jump"))
        self.setAccessibleDescription(self.toolTip())
        if on:
            self.cancel()

    def cancel(self) -> None:
        self._delay.stop()
        if self._pending is not None:
            self._pending.set()
            self._pending = None
        self._jump_pending = False
        self._key = None
        self._hits.clear()
        self._rows.clear()
        self.reveal = None
        self._next = 0

    def _context(self):
        g = self.grid
        w = g.window
        text = self.text().strip()
        if not text or g.sport_on() or not g._epg_ready():
            return None
        guide = getattr(w, "xmltv", None)
        if not callable(getattr(guide, "schedule", None)):
            return None
        src = getattr(w, "_active_source", lambda: None)()
        if (getattr(w, "_profile_must_pick", False)
                or g._guide_profile != getattr(w, "_profile_gen", 0)
                or g._guide_source != str((src or {}).get("id") or "")):
            return None
        return (text, id(guide), getattr(guide, "revision", None), id(getattr(guide, "_by_id", None)),
                getattr(w, "_kids_ver", 0), g._delay_s)

    def stale(self) -> bool:
        """A new guide needs fresh hits. A new delay changes even unfiltered rows."""
        return self.grid._delay_s != self.grid._guide_delay() or self._key != self._context()

    def prepare(self) -> bool:
        """Run before choosing rows. Restore the board when the query changes."""
        key = self._context()
        if key == self._key:
            return self._frame() if key is None else False
        self.cancel()
        self._key = key
        if key is not None:
            self._pending = Event()
            self._delay.start()
        return self._frame()

    def _start_search(self) -> None:
        if self._pending is None or self._key is None:
            return
        if self.stale():
            self.grid._build()
            return
        g = self.grid
        pool = getattr(g.window, "pool", None) or QThreadPool.globalInstance()
        run_async(pool, _search, self._results, None, self._pending, g.window.xmltv,
                  tuple(g._all_channels), self._key[0], self.normal[0], g._delay_s)

    def _results(self, result) -> None:
        token, hits = result
        if sip.isdeleted(self) or token is not self._pending:
            return
        self._pending = None
        g = self.grid
        if self.stale():
            g._build()
            return
        jump, self._jump_pending = self._jump_pending, False
        if not hits:
            if not g._rows and not g._refresh_pending:
                g.info.setText(tr("tv_no_results"))
            return
        # A channel-name match can already have been chosen while the
        # worker was searching. Only an explicit Return takes precedence.
        chosen, focus = g._selected, g._focus
        self._hits = hits
        if not chosen or jump:
            self._frame(hits[0][1])
        g._build()
        if not self._hits:  # prepare() saw a newer guide during the rebuild
            return
        if chosen and not jump:
            g._reselect(chosen, focus, after_search=True)
        else:
            self._show_hit(select=jump)

    def combine(self, names: list) -> list:
        if not self._hits:
            return names
        indices = dict.fromkeys(i for i, _, _ in self._hits)
        self._rows = {i: row for row, i in enumerate(indices)}
        first = [self.grid._all_channels[i] for i in indices]
        seen = {id(ch) for ch in first}
        return first + [ch for ch in names if id(ch) not in seen]

    def empty_message(self) -> str:
        if not self.text().strip():
            return ""
        if not self.grid._epg_ready():
            return tr("status_loading_programme_guide")
        return tr("sa_searching" if self._pending else "tv_no_results")

    def _frame(self, stamp: float | None = None) -> bool:
        # Draw one window around a distant result instead of a week of cards
        # on every channel. The ordinary board returns on Clear or Now.
        g = self.grid
        start, stop = self.normal
        if stamp is not None and stamp >= stop:
            start = int(stamp // 1800) * 1800 - 1800
            stop = start + g.FUTURE_HOURS * 3600
        if (g._start, g._stop) == (start, stop):
            return False
        g._start, g._stop = start, stop
        g._grid_w = int((stop - start) / 60 * g._ppm)
        return True

    def restore(self) -> None:
        if self._frame():
            self.grid._build()

    def _show_hit(self, select: bool) -> None:
        g = self.grid
        index, stamp, title = self._hits[self._next]
        if select:
            self._next = (self._next + 1) % len(self._hits)
        target = (id(g._all_channels[index]), stamp, title)
        restore = self.reveal is not None and self.reveal != target
        if restore:
            self.reveal = None
        if self._frame(stamp) or restore:
            g._build()
            if not self._hits:  # a refresh invalidated the row numbers
                return
        if not self._focus_card(index, stamp, title, select):
            # The normal board omits covered or very short broadcasts.
            # Give just this hit priority until the next jump or Clear.
            self.reveal = target
            g._build()
            if self._hits:
                self._focus_card(index, stamp, title, select)

    def _focus_card(self, index: int, stamp: float, title: str, select: bool) -> bool:
        g = self.grid
        row = self._rows[index]
        g._ensure_row(row)
        for col, block in enumerate(g._rows[row][1]):
            p = block["data"]["prog"]
            if p and p["start_timestamp"] == stamp and p.get("title") == title:
                if select:
                    g._select_block(row, col)
                else:
                    g._ensure_block_visible(block["item"])
                    if not g._refresh_pending:
                        g.info.setText(tr("epg_filter_jump"))
                return True
        return False

    def event(self, event) -> bool:
        # A dialog's default Play button must never receive this Return.
        if (event.type() in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress)
                and event.key() in (Qt.Key.Key_Enter, Qt.Key.Key_Return)
                and not self.grid.sport_on()):
            event.accept()
            if event.type() == QEvent.Type.KeyPress:
                if self.stale():
                    self.grid._build()
                if self._pending:
                    self._jump_pending = True
                elif self._hits:
                    self._show_hit(select=True)
            return True
        return super().event(event)
