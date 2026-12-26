"""A grid lays itself out once (#75).

A grid's columns worked out from the room that changes with its scroll bar
- the viewport's own width, or a page's while its bar comes and goes - and
one pixel off Qt's own rule for when a row wraps, flipped between two
layouts for ever at some widths: two columns without the bar, one with it,
the pictures drawn again each time (the TV grid at Extra large showed it on
macOS, whose style counts the frame beside the bar too; Movies, Series and
Home's folders in their page too).

Each grid here is laid out at every width where its number of columns
changes, at every size step, with content that needs the scroll bar at one
of the two counts and not at the other, and laying it out again must
change nothing: not its columns, not its cells, not the scroll bar. In
Qt's own style and in one that, as macOS's, frames the contents alone.
"""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_CHILD = r'''
import os, sys
os.environ["QT_QPA_PLATFORM"] = "offscreen"
from PyQt6.QtCore import QAbstractListModel, QModelIndex, QSize, Qt
from PyQt6.QtWidgets import (QApplication, QListView, QProxyStyle, QStyle,
                             QStyledItemDelegate)
app = QApplication([])
MAC = sys.argv[1] == "mac"
if MAC:
    class MacLike(QProxyStyle):
        """The contents framed alone, as macOS's style does."""
        def styleHint(self, h, o=None, w=None, r=None):
            if h == QStyle.StyleHint.SH_ScrollView_FrameOnlyAroundContents:
                return 1
            return super().styleHint(h, o, w, r)
        def pixelMetric(self, m, o=None, w=None):
            if m == QStyle.PixelMetric.PM_DefaultFrameWidth:
                return 1
            return super().pixelMetric(m, o, w)
    app.setStyle(MacLike("Fusion"))
from dopeiptv.ui.theme import build_style
app.setStyleSheet(build_style())
from dopeiptv.core import view_size
from dopeiptv.ui import media_cards as mc
from dopeiptv.ui.channel_list import ChannelDelegate, ChannelListView

bad = []

# -- the TV list's grid ------------------------------------------------------------

class Model(QAbstractListModel):
    def __init__(self, n):
        super().__init__()
        self.n = n
    def rowCount(self, p=QModelIndex()):
        return self.n
    def data(self, i, r=Qt.ItemDataRole.DisplayRole):
        return str(i.row()) if r == Qt.ItemDataRole.DisplayRole else None

def tv_state(v):
    first = [v.visualRect(v.model().index(i, 0)) for i in range(v.model().rowCount())]
    cols = sum(1 for r in first if r.y() == first[0].y())
    return (cols, v.gridSize().width(), v.viewportMargins().left(),
            v.verticalScrollBar().isVisible())

def tv_pass(v):
    t = getattr(v, "_justify_timer", None)
    if t is not None:
        t.stop()
    v._justify_pending = False
    v._justify_grid()
    v.doItemsLayout()
    app.processEvents()
    return tv_state(v)

def settles(lay):
    """Laid out three times after a resize: the first may still come to
    rest, the next two must be alike - the old loop flipped on each."""
    seen = [lay() for _ in range(3)]
    return seen if seen[1] != seen[2] else None

for level, (cw, ch, _logo, _pt) in ChannelDelegate.GRID.items():
    cell = QSize(cw, ch)
    class D(QStyledItemDelegate):
        def sizeHint(self, o, i, cell=cell):
            return cell
    # Room for *rows* rows and not one more: *cols* columns need no bar,
    # a column less does - every width round where that count comes.
    for n, rows, cols in ((4, 2, 2), (9, 3, 3)):
        v = ChannelListView()
        v.setModel(Model(n))
        v.setItemDelegate(D(v))
        v.setViewMode(QListView.ViewMode.IconMode)
        v.setFlow(QListView.Flow.LeftToRight)
        v.setWrapping(True)
        v.setResizeMode(QListView.ResizeMode.Adjust)
        v.setUniformItemSizes(True)
        v.set_grid_cell(cell)
        h = rows * ch + 2 * v.frameWidth() + ch // 2
        v.resize(cols * cw, h)
        v.show()
        app.processEvents()
        for w in range(cols * cw, cols * cw + 4 * cols + 90):
            v.resize(w, h)
            seen = settles(lambda: tv_pass(v))
            if seen:
                bad.append(("tv", level, n, w, seen))
        v.close()
        v.deleteLater()
        app.processEvents()

# -- the cards in a page that scrolls (Movies, Series, Home's folders, ...) ------

def card_pass(page, view):
    view._remeasure()
    view.doItemsLayout()
    app.processEvents()
    return (view.metrics.cols, view.metrics.slot_w, view.metrics.cell_h, view._fit_h,
            page.area.verticalScrollBar().isVisible())

N = 6
for picture in ("poster", "wide"):
    for size in view_size.SIZES:
        least = view_size.card_min(size, picture)
        page = mc.PlacePage("x")
        view = mc.CardView(None, picture)
        view.set_size(size)
        page.set_content(view)
        view.set_items([mc.Card(key=str(i), title=f"t{i}") for i in range(N)])
        page.resize(1000, 3000)
        page.show()
        card_pass(page, view)
        card_pass(page, view)
        th, lh = view.text_heights()
        bar = mc.area_bar_room(page.area)
        assert bar > 0
        # The page's width beyond the grid's, and its content's height
        # beyond the cards' - neither has a bar here.
        beside = page.width() - view.maximumViewportSize().width()
        extra = page.area.widget().minimumSizeHint().height() - view._fit_h
        frame = page.height() - page.area.viewport().height()
        def grid(width):
            return mc.grid_metrics(width, picture, th, lh, min_card=least)
        # Every width where the cards take one more column, from one to N.
        counts = []
        for width in range(least, N * (least + 40) + 200):
            if grid(width).cols > grid(width - 1).cols:
                counts.append(width)
        for at in counts[:N - 1]:
            for width in list(range(at - bar - 3, at + 4)) + [at + 40]:
                narrow, wide = grid(width), grid(width + bar)
                need = (narrow.height(N) + 2, wide.height(N) + 2)
                if need[0] == need[1]:
                    continue
                # The bar is needed for the cards as wide as they are without
                # it, and not for them as narrow as it leaves them.
                vh = (need[0] + need[1]) // 2 + extra
                page.resize(width + bar + beside, vh + frame)
                seen = settles(lambda: card_pass(page, view))
                if seen:
                    bad.append(("cards", picture, size, width, seen))
        page.close()
        page.deleteLater()
        app.processEvents()

print("BAD", len(bad))
for b in bad[:12]:
    print(b)
print("GRID_LOOP_OK" if not bad else "GRID_LOOP_BAD", flush=True)
os._exit(0)
'''


@pytest.mark.parametrize("style", ["plain", "mac"])
def test_a_grid_lays_itself_out_once(style):
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONPATH=_REPO_ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""))
    r = subprocess.run([sys.executable, "-c", _CHILD, style], cwd=_REPO_ROOT, env=env,
                       capture_output=True, text=True, timeout=600)
    assert "GRID_LOOP_OK" in r.stdout, (r.stdout[-3000:], r.stderr[-3000:])


def test_every_place_grid_lays_out_by_the_one_rule():
    """Movies, Series, Local files, Recordings, Radio, Downloaded and Home's
    tiles and folders are cards of one kind: the width they lay out in is
    the one worked out above, none of their own."""
    from dopeiptv.ui import media_cards as mc
    from dopeiptv.ui.downloads_place import DownloadsCardView
    from dopeiptv.ui.local_place import LocalCardView
    from dopeiptv.ui.mitt_page import FolderPosterView, FolderTileView, TileView
    from dopeiptv.ui.mw_place_films import FilmCardView
    from dopeiptv.ui.radio_place import RadioCardView
    from dopeiptv.ui.rec_place import RecCardView
    from dopeiptv.ui.series_place import SeriesGrid
    for cls in (FilmCardView, SeriesGrid, LocalCardView, RecCardView, RadioCardView,
                DownloadsCardView, TileView, FolderTileView, FolderPosterView):
        assert issubclass(cls, mc.CardView), cls
        assert cls.layout_width is mc._PaintedView.layout_width, cls
