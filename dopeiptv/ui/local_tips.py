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
from .mw_smart_folders import _status_of


def allowed(w) -> bool:
    return bool(getattr(w, "mode", "") in ("vod", "series") and not getattr(w, "series_ctx", None)
                and fav_cat_group(getattr(w, "_current_cat", None)) is None
                and enabled(getattr(w, "settings", None), "tips")
                and not getattr(w, "_profile_locked", lambda: True)()
                and not privacy.withheld() and not privacy.keeping_nothing()
                and not getattr(w, "_profile_kids", lambda: True)()
                and getattr(getattr(w, "playlist_store", None), "active_id", None))


def _marks(w) -> tuple:
    """Cheap change hint while the dialog is open. Do not copy every
    watched episode or resume point on every tick. A pick is checked
    against a fresh snapshot even for a change that kept the same count."""
    watched = w.watched
    groups = ((watched.local_movies, watched.trakt_movies, watched.local_movie_streams)
              if w.mode == "vod" else
              (watched.local_shows, watched.local_episodes, watched.trakt_episodes,
               watched.local_series_streams))
    return (getattr(w.resume, "_raw", None), *((id(group), len(group)) for group in groups))


def _tip_status(w):
    status = _status_of(w)
    if len(w.playlist_store.items) == 1:
        return status
    # The existing watched badge can be based on a stream id alone. With
    # multiple sources we cannot attribute that mark to a specific film.
    # Keep ambiguous rows out of recommendations without treating them
    # as watched for smart folders or writing any new history.
    films = w.mode == "vod"
    ids = set(w.watched.local_movie_streams if films else w.watched.local_series_streams)

    def checked(row):
        key = row.get("stream_id") if films else row.get("series_id") or row.get("stream_id")
        try:
            if int(key) in ids:
                return "unknown"
        except (ValueError, TypeError, OverflowError):
            pass
        return status(row)

    return checked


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
    status = _tip_status(w)
    marks = _marks(w)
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

    def current(*, picking: bool = False) -> bool:
        nonlocal marks
        if (sip.isdeleted(w) or not allowed(w) or w.list_model.items() is not rows
                or stamp() != started or not all(permitted(row) for row in items)):
            return False
        if items and (picking or marks != _marks(w)):
            latest = _tip_status(w)
            marks = _marks(w)
            return all(latest(row) == "unseen" for row in items)
        return True

    def ready(got: list) -> None:
        if sip.isdeleted(box) or not box.isVisible():
            return
        if not current():
            box.reject()
            return
        latest = _tip_status(w)
        names = set()
        for tip in got:
            row = tip.row
            if not permitted(row) or latest(row) != "unseen":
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
                                             source, status=status), ready, lambda *_: ready([]))
    opened = box.exec()
    timer.stop()
    idx = titles.currentRow()
    box.deleteLater()
    if not opened or not 0 <= idx < len(items) or not current(picking=True):
        return
    if mode == "series":
        w._open_series_page(items[idx])
    else:
        w._current_key = w._item_key(items[idx])
        w._show_detail(items[idx])
