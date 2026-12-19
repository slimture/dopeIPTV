"""An on-demand, text-only list. No poster lookups or additional catalogue requests."""
from __future__ import annotations

from PyQt6 import sip
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import QDialog, QHBoxLayout, QLabel, QListWidget, QPushButton, QVBoxLayout

from ..core import local_tips, privacy, profiles
from ..core.optional_tools import enabled
from ..core.workers import run_async
from ..i18n import tr
from .mw_fav_folders import fav_cat_group


def allowed(w) -> bool:
    return bool(getattr(w, "mode", "") in ("vod", "series") and not getattr(w, "series_ctx", None)
                and fav_cat_group(getattr(w, "_current_cat", None)) is None
                and enabled(getattr(w, "settings", None), "tips")
                and not getattr(w, "_profile_locked", lambda: True)()
                and not privacy.withheld() and not privacy.keeping_nothing()
                and not getattr(w, "_profile_kids", lambda: True)()
                and getattr(getattr(w, "playlist_store", None), "active_id", None))


def show_tips(w) -> None:
    if not allowed(w):
        return
    mode = w.mode
    source = str(w.playlist_store.active_id)
    rows = w.list_model.items()
    store = w.movie_favs if mode == "vod" else w.series_favs
    locked = () if w.parental.session_unlocked else tuple(w._fav_locks())
    favorites = store.items(exclude_groups=locked)
    history = w.history.items()
    resume = w.resume.continue_watching()
    keep = w._catalog_filter(mode)
    excluded = w.overrides.excluded_ids(mode, include_locked=not w.parental.session_unlocked)

    def permitted(row: dict) -> bool:
        return (not excluded or row.get("category_id") is not None) and keep(row)

    def stamp() -> tuple:
        return (profiles.active_id(), str(w.playlist_store.active_id), w.mode,
                w.parental.session_unlocked, w.history, id(w.history.entries), len(w.history.entries),
                store.version, w.overrides.excluded_ids(mode, include_locked=True))

    started = stamp()
    box = QDialog(w)
    box.setWindowTitle(tr("local_tips"))
    box.resize(540, 430)
    layout = QVBoxLayout(box)
    message = QLabel(tr("common_loading"))
    message.setWordWrap(True)
    message.setTextFormat(Qt.TextFormat.PlainText)
    layout.addWidget(message)
    titles = QListWidget()
    titles.setAccessibleName(tr("local_tips"))
    titles.setWordWrap(True)
    layout.addWidget(titles)
    buttons = QHBoxLayout()
    buttons.addStretch()
    close = QPushButton(tr("common_close"))
    close.clicked.connect(box.reject)
    buttons.addWidget(close)
    go = QPushButton(tr("common_open"))
    go.setEnabled(False)
    go.setDefault(True)
    go.clicked.connect(box.accept)
    titles.itemActivated.connect(lambda *_: box.accept())
    buttons.addWidget(go)
    layout.addLayout(buttons)
    items: list[dict] = []

    def current() -> bool:
        return (not sip.isdeleted(w) and allowed(w) and w.list_model.items() is rows
                and stamp() == started and all(permitted(row) for row in items))

    def ready(got: list) -> None:
        if sip.isdeleted(box) or not box.isVisible():
            return
        if not current():
            box.reject()
            return
        names = set()
        for tip in got:
            row = tip.row
            if (not permitted(row) or (w.is_movie_watched(row) if mode == "vod"
                                       else w.show_watched_count(row))):
                continue
            name = w.channel_display_name(row)
            if not isinstance(name, str) or not name.strip() or name.casefold() in names:
                continue
            names.add(name.casefold())
            reason = {"genre": "local_tips_genre", "director": "local_tips_director",
                      "category": "local_tips_category"}[tip.reason]
            titles.addItem(name + "\n" + tr(reason, name=tip.label))
            items.append(row)
            if len(items) == 10:
                break
        message.setText(tr("local_tips_hint") if items else tr("local_tips_none"))
        if items:
            titles.setCurrentRow(0)
            titles.setFocus()
            go.setEnabled(True)

    timer = QTimer(box)
    timer.timeout.connect(lambda: None if current() else box.reject())
    timer.start(200)
    run_async(w.pool, lambda: local_tips.picks(rows, mode, favorites, history, resume, permitted,
                                             source), ready, lambda *_: ready([]))
    opened = box.exec()
    timer.stop()
    idx = titles.currentRow()
    box.deleteLater()
    if not opened or not 0 <= idx < len(items) or not current():
        return
    if mode == "series":
        w._open_series_page(items[idx])
    else:
        w._current_key = w._item_key(items[idx])
        w._show_detail(items[idx])
