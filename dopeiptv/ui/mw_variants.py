"""Desktop TV's review of one source's list. No tuning or fetching for review.

The model owns the grouping for this display only. All other views, and
filtering by name (including a hidden variant's name), keep the real rows.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QMenu

from ..core import channel_variants as variants
from ..core import profiles
from ..core.every_source import CATEGORY as XS_CATEGORY
from ..core.guide_rows import section_heading
from ..core.workers import run_async
from ..i18n import tr
from ..providers.epg import channel_key
from .mw_fav_folders import is_fav_row

# Scanning thousands of station names belongs on a worker, not in a key event.
_INLINE = 400


@dataclass(frozen=True)
class Scope:
    source: str
    profile: str
    generation: tuple
    unlocked: bool


def origin(w: Any) -> tuple | None:
    """Stamp the request, not the filter. A previous list may still be
    present when a new source's categories are on their way."""
    source = getattr(w, "_own_source_id", lambda: None)()
    if not source or not getattr(w, "_items_gen", 0):
        return None
    return (str(source), profiles.active_id(), w._load_gen, w._items_gen)


def _scope(w: Any) -> Scope | None:
    if w.mode != "live":
        return None
    cat = getattr(w, "_current_cat", None)
    if is_fav_row(cat) or cat in (XS_CATEGORY, "__recent__") or w.search.text().strip():
        return None
    stamp = origin(w)
    if not stamp or getattr(w, "_variant_origin", None) != (stamp, id(w.all_items)):
        return None
    return Scope(stamp[0], stamp[1], (*stamp[2:], id(w.all_items), cat),
                 w.parental.session_unlocked)


def display(w: Any, rows: list[dict], done: Callable) -> None:
    """Finish filtering with the user's choices. A late result cannot
    replace another list, a new sort or the results of a typed filter."""
    scope = _scope(w)
    choices = variants.load(w.settings, scope.source) if scope else {}
    token = w._variants_request = object()

    def apply(groups):
        if token is not w._variants_request or _scope(w) != scope:
            return
        grouped: dict[str, variants.Group] = {}
        shown = variants.collapse(rows, choices, grouped, groups=groups)
        done(shown, "live", scope, grouped)

    if not choices or not rows:
        done(rows, "live", scope, {})
    elif len(rows) <= _INLINE:
        apply(variants.candidates(rows))
    else:
        w.list_model.variant_scope = None
        w._show_busy(tr("status_loading_channels"))
        run_async(w.pool, lambda: variants.candidates(rows), apply, lambda _msg: apply([]))


def _current(w, scope: Scope) -> bool:
    return (not getattr(w, "_profile_must_pick", False)
            and _scope(w) == scope and w.list_model.variant_scope is scope)


def _missing(rows, tables):
    """The guide already loaded, including its name fallback. Never ensure it."""
    if tables is None:
        return None
    by_id, by_name = tables
    missing = []
    for row in rows:
        item = {"name": row["name"], "epg_channel_id": str(row.get("epg_channel_id") or "")}
        cid = channel_key(item, by_id, by_name)
        if cid is None or not by_id[cid][0]:
            missing.append(row)
    return missing


def review(w: Any) -> None:
    scope = w.list_model.variant_scope
    if not scope or not _current(w, scope):
        return
    from .channel_review import ChannelReview

    # Only the list on screen, expanding previously collapsed groups as well.
    model = w.list_model
    # The model has already applied parental and child filters. Do not
    # run a kids catalogue lookup on the worker (it may fetch categories).
    excluded = w.overrides.excluded_ids("live", include_locked=not scope.unlocked)
    rows = tuple(model.items())
    applied = model.variants
    guide = w.xmltv
    tables = guide.tables() if guide and guide.is_loaded() else None
    token = w._review_request = object()

    def scan():
        channels = []
        for row in rows:
            group = applied.get(str(row.get("stream_id")))
            for member in group.rows if group else (row,):
                name = member.get("name")
                if (not member.get("_header") and isinstance(name, str) and name.strip()
                        and "://" not in name and member.get("stream_id") is not None
                        and str(member.get("category_id")) not in excluded
                        and section_heading(name) is None):
                    channels.append(member)
        return channels, variants.candidates(channels), _missing(channels, tables)

    def show(result):
        if w._review_request is not token or not _current(w, scope):
            return
        channels, groups, missing = result
        choices = variants.load(w.settings, scope.source)
        name = (w._active_source() or {}).get("name") or ""
        if not isinstance(name, str) or "://" in name or not name:
            name = tr("nav_tv")
        dialog = ChannelReview(w, channels, groups, dict(choices), missing, name)
        # A profile can change remotely while the modal event loop runs.
        guard = QTimer(dialog)
        guard.timeout.connect(lambda: None if _current(w, scope) else dialog.reject())
        guard.start(150)
        model.modelAboutToBeReset.connect(dialog.reject)
        try:
            accepted = dialog.exec()
        finally:
            guard.stop()
            model.modelAboutToBeReset.disconnect(dialog.reject)
            dialog.deleteLater()
        if accepted and _current(w, scope) and dialog.choices != choices:
            variants.save(w.settings, scope.source, dialog.choices)
            w._apply_filter()

    if not applied and len(rows) <= _INLINE:
        show(scan())
    else:
        run_async(w.pool, scan, show)


def row_actions(w: Any, menu: QMenu, row: dict) -> None:
    """Offer the actual variants, via the same command as Play on any row."""
    model = w.list_model
    scope = getattr(model, "variant_scope", None)
    if not scope or not _current(w, scope):
        return
    group = model.variants.get(str(row.get("stream_id")))
    if group is None or not any(r is row for r in group.rows):
        return

    def play(member):
        if _current(w, scope) and w._catalog_filter("live")(member):
            w.play_item(member, "mpv")

    def split():
        if _current(w, scope):
            choices = variants.load(w.settings, scope.source)
            choices.pop(group.key, None)
            variants.save(w.settings, scope.source, choices)
            w._apply_filter()

    sub = menu.addMenu(tr("variants_play"))
    # A provider may have thousands of identical rows. Add long menus
    # a screen at a time, when their next page is actually opened.
    def fill(target, start):
        for member in group.rows[start:start + 24]:
            label = w.channel_display_name(member).replace("&", "&&")
            sid = str(member["stream_id"])
            if sid.isdecimal():
                label += f" · #{sid}"
            target.addAction(label, lambda _checked=False, r=member: play(r))
        if start + 24 < len(group.rows):
            more = target.addMenu(tr("sp_more"))
            more.aboutToShow.connect(lambda: more.isEmpty() and fill(more, start + 24))

    fill(sub, 0)
    sub.addSeparator()
    sub.addAction(tr("variants_split"), split)
    sub.addAction(tr("variants_review"), lambda: _current(w, scope) and review(w))
