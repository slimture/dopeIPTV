"""Movies and Series filters on the existing list, including its favorites.

Only the rules persist. Each use starts with this list's permitted rows,
so normal selection, ordering, playback and favorite actions still apply.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from PyQt6 import sip
from PyQt6.QtCore import QTimer

from ..core import privacy, profiles
from ..core.num import number
from ..core.optional_tools import enabled
from ..core.series_view import Progress
from ..core.workers import run_async
from ..i18n import tr
from .mw_fav_folders import fav_cat_group

if TYPE_CHECKING:
    from ..core import smart_folders as sf


def origin(w) -> tuple | None:
    """Identify a loaded list, including a reload of the same category."""
    source = getattr(w, "_own_source_id", lambda: None)()
    if not getattr(w, "_items_gen", 0):
        return None                     # the start on Series: no list asked for yet
    if not source or w.mode not in ("vod", "series") or getattr(w, "series_ctx", None):
        return None
    cat = getattr(w, "_current_cat", None)
    if cat is not None and type(cat) not in (int, str):
        return None
    return (str(source), w.mode, None if cat is None else str(cat), profiles.active_id(),
            id(w.client), w._load_gen, w._items_gen)


def _stamp(w) -> tuple | None:
    current = origin(w)
    if (not current or getattr(w, "_smart_origin", None) != (current, id(w.all_items))
            or w._profile_locked() or w._profile_kids() or privacy.keeping_nothing()):
        return None
    opened = w.parental.session_unlocked
    excluded = w.overrides.excluded_ids(w.mode, include_locked=not opened)
    group = fav_cat_group(w._current_cat)
    if group is not None:
        if group and (not opened and w._fav_cat_locked(w._current_cat)
                      or group not in w._fav_cat_store().custom_groups()):
            return None
    elif current[2] in excluded:
        return None
    version = w._fav_cat_store().version if group is not None else None
    return (current, id(w.all_items), opened, version, frozenset(excluded))


def _folder_stamp(w) -> tuple | None:
    return _stamp(w) if enabled(w.settings, "folders") else None


def _status_of(w):
    """Snapshot the current profile's marks and source's resume points
    once. The TMDB lookup reads its in-memory id cache only."""
    mode = w.mode
    films = mode == "vod"
    watched = w.watched
    seen = watched.movies if films else set(watched.local_shows)
    partial = set() if films else {key for key, eps in watched.episodes.items() if eps}
    # Old stream marks have no source. Never attribute them across lists.
    local = set()
    if len(w.playlist_store.items) == 1:
        local = {str(k) for k in (watched.local_movie_streams if films
                                  else watched.local_series_streams)}
    if films:
        started = {str(k) for k, pos, dur, _ in w.resume.positions("vod")
                   if Progress(pos, dur).started}
    else:
        started = {str(ctx["series_id"]) for row in w.resume.continue_watching()
                   if isinstance(ctx := row.get("_series_ctx"), dict)
                   and ctx.get("series_id") is not None}
    resolver = w.tmdb

    def status(row: dict) -> str:
        key = str(row.get("stream_id" if films else "series_id") or "")
        tid = row.get("_tmdb_id")
        if type(tid) is not int:
            title = row.get("name") or row.get("title")
            tid = resolver.tmdb_id_for(title, mode) if resolver and isinstance(title, str) else None
        if row.get("_played") or key in local or tid in seen:
            return "seen"
        if key in started or tid in partial:
            return "started"
        for pos, dur in (("_resume_pos", "_resume_dur"), ("_server_pos", "_server_dur")):
            if row.get(pos) and Progress(number(row[pos], 0.0), number(row.get(dur), 0.0)).started:
                return "started"
        return "unseen"

    return status


class _SmartFoldersMixin:
    _smart_active: sf.Rule | None = None
    _smart_missing = 0
    _smart_job = 0

    def _smart_connect(self, header) -> None:
        from .local_tips import show_tips
        header.sort_command.connect(self._smart_open)
        header.sort_extra_command.connect(lambda: show_tips(self) if _stamp(self) else None)

    def _smart_header(self, header) -> None:
        from .local_tips import allowed
        ready = bool(_stamp(self))
        folders = ready and enabled(self.settings, "folders")
        header.set_sort_command(tr("smart_menu") if folders else "",
                                tr("local_tips") if ready and allowed(self) else "")
        if not folders:
            return
        words = tr("smart_sort", order=header.sort_btn.text())
        header.sort_btn.setToolTip(words)
        header.sort_btn.setAccessibleName(words)
        if self._smart_active:
            title = self._smart_active.name or tr("mitt_filter_a11y")
            header.set_title(f"{title} · {header.title_text()}")
            if self._smart_missing:
                note = tr("smart_missing", n=self._smart_missing)
                header.set_count(" · ".join(filter(None, (header.accessibleDescription(), note))))

    def _smart_tools_changed(self) -> None:
        """Refresh this menu. Turning off folders leaves the saved rules alone."""
        if self._smart_active and not enabled(self.settings, "folders"):
            self._smart_active = None
            self._smart_job += 1
            self._smart_missing = 0
            if _stamp(self):
                self._apply_filter()
        if self.mode == "vod":
            self._pf_header()
        elif self.mode == "series":
            self._place_series_head()

    def _smart_open(self) -> None:
        stamp = _folder_stamp(self)
        if not stamp:
            return
        from ..core import smart_folders as sf
        from .smart_folder_dialog import SmartFolderDialog
        scope = sf.scope(*stamp[0][:3])
        item = self.cat_list.currentItem()
        title = item.text() if item is not None else tr("nav_movies" if self.mode == "vod" else "nav_series")
        box = SmartFolderDialog(self, scope, title, self.mode, sf.load(self.settings), self._smart_active)
        guard = QTimer(box)
        guard.timeout.connect(lambda: None if _folder_stamp(self) == stamp else box.reject())
        guard.start(250)
        ok = box.exec()
        guard.stop()
        box.deleteLater()
        if not ok or _folder_stamp(self) != stamp:
            return
        if box.write and not sf.change(self.settings, box.original, box.rule):
            from . import message_box
            message_box.warning(self, tr("smart_title"), tr("smart_save_error"))
            return
        self._smart_active = box.rule
        self._smart_missing = 0
        self._smart_job += 1
        self._apply_filter()

    def _smart_marks_changed(self) -> None:
        """A single refresh after marking one title or a whole selection."""
        if getattr(self, "_smart_pending", False):
            return
        self._smart_pending = True

        def refresh():
            if sip.isdeleted(self):
                return
            self._smart_pending = False
            if self._smart_active and self._smart_active.status and _folder_stamp(self):
                self._apply_filter()

        QTimer.singleShot(0, refresh)

    def _smart_filter(self, rows: list[dict]) -> None:
        from ..core import smart_folders as sf
        stamp = _stamp(self)
        rule = self._smart_active
        self._smart_job += 1
        job = self._smart_job
        mode = self.mode
        if not stamp or not rule or rule.scope != sf.scope(*stamp[0][:3]):
            self._smart_active = None
            self._show_filtered([], mode)
            return
        if not enabled(self.settings, "folders"):
            self._smart_active = None
            self._smart_missing = 0
            self._show_filtered(self._sorted(rows), mode)
            return
        status = _status_of(self) if rule.status else None
        excluded = stamp[-1]

        def work():
            items = rows
            if excluded:
                items = [r for r in rows if r.get("category_id") is not None
                         and str(r["category_id"]) not in excluded]
            return sf.filter_rows(rule, items, mode, status)

        def done(result):
            if (sip.isdeleted(self) or job != self._smart_job or rule != self._smart_active
                    or stamp != _folder_stamp(self)):
                return
            found, self._smart_missing = result
            self._show_filtered(self._sorted(found), mode)

        if len(rows) <= 400:
            done(work())
        else:
            run_async(self.pool, work, done, lambda _error: done(([], 0)))
