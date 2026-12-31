"""Desktop TV's review and comparison of loaded lists. No tuning or fetching for review.

The model owns the grouping for this display only. All other views, and
filtering by name (including a hidden variant's name), keep the real rows.
"""

from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass
from typing import Any, Callable

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QMenu

from ..core import channel_variants as variants
from ..core import health, privacy, profiles, stream_info
from ..core.every_source import CATEGORY as XS_CATEGORY
from ..core.guide_rows import section_heading
from ..core.optional_tools import enabled
from ..core.workers import run_async
from ..i18n import tr
from ..providers.epg import channel_key
from .mw_fav_folders import is_fav_row
from .widgets import submenu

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
    if (w.mode != "live" or not enabled(getattr(w, "settings", None), "channels")
            or getattr(w, "_profile_must_pick", False)
            or getattr(w, "_profile_kids", lambda: False)() or privacy.keeping_nothing()):
        return None
    cat = getattr(w, "_current_cat", None)
    if is_fav_row(cat) or cat in (XS_CATEGORY, "__recent__") or w.search.text().strip():
        return None
    stamp = origin(w)
    if not stamp or getattr(w, "_variant_origin", None) != (stamp, id(w.all_items)):
        return None
    return Scope(stamp[0], stamp[1], (*stamp[2:], id(w.all_items), cat, getattr(w, "_profile_gen", 0)),
                 w.parental.session_unlocked)


def _observations(w: Any, source: str) -> variants.Evidence:
    """Diagnostics are household caches, not profile stores. Use them only
    for an original sole viewer whose own live history still has the row.
    Never expose errors, playback times, deleted history or a private play.
    """
    result = variants.Evidence()
    if privacy.playing_private() or privacy.keeping_nothing():
        return result
    store = getattr(w, "profiles", None)
    history = getattr(w, "history", None)
    if (store is None or profiles.active_id() != profiles.MAIN_ID or w._profile_kids()
            or [p.id for p in store.profiles()] != [profiles.MAIN_ID] or store.removed()
            or getattr(history, "key", None) != f"history_{source}" or ":" in source):
        return result
    info_on, health_on = stream_info.enabled(w.settings), health.enabled()
    if not (info_on or health_on):
        return result
    now = time.time()
    for entry in history.entries:
        if entry.get("_kind") != "live":
            continue
        key_value = entry.get("_key")
        if not isinstance(key_value, (int, str)):
            continue
        sid = str(key_value)
        if not sid or len(sid) > 64 or not sid.isascii() or ":" in sid or "/" in sid:
            continue
        key = health.channel_key(source, sid)
        info = w._stream_info_store().data.get(key, {}) if info_on else {}
        entry_health = (w.health.entry(key) or {}) if health_on else {}
        seen = variants.observation(info, entry_health, now)
        if seen.height or seen.starts:
            result.observations[sid] = seen
    return result


def _category_names(w: Any) -> dict[str, str]:
    """The provider's own names of the loaded categories. Never fetched."""
    result = {}
    for cat in getattr(w, "_raw_categories", None) or ():
        name = cat.get("category_name")
        if isinstance(name, str) and "://" not in name:
            result[str(cat.get("category_id"))] = name[:200]
    return result


def display(w: Any, rows: list[dict], done: Callable) -> None:
    """Finish filtering with the user's choices. A late result cannot
    replace another list, a new sort or the results of a typed filter."""
    scope = _scope(w)
    choices = variants.load(w.settings, scope.source) if scope else {}
    mode = variants.load_mode(w.settings, scope.source) if scope else variants.MANUAL
    token = w._variants_request = object()

    def make():
        grouped: dict[str, variants.Group] = {}
        groups = variants.candidates(rows)
        if excluded:
            groups = [group for group in groups
                      if str(group.rows[0].get("category_id")) not in excluded]
        # Looked for only when a choice is not of a strict group.
        if any(sid != variants.SEPARATE for sid in choices.values()) and (
                not {k for k, sid in choices.items() if sid != variants.SEPARATE}
                <= {group.key for group in groups}):
            open_rows = ([r for r in rows if str(r.get("category_id")) not in excluded]
                         if excluded else rows)
            groups += variants.proposals(open_rows, groups, categories)
        shown = variants.collapse(rows, choices, grouped, groups=groups, mode=mode, evidence=evidence)
        return shown, grouped

    def apply(result):
        if token is not w._variants_request or _scope(w) != scope:
            return
        shown, grouped = result
        if evidence.observations and privacy.playing_private():
            shown, grouped = rows, {}
        done(shown, "live", scope, grouped)

    if not scope or not rows or (mode == variants.MANUAL
                                 and not any(s != variants.SEPARATE for s in choices.values())):
        done(rows, "live", scope, {})
        return
    excluded = w.overrides.excluded_ids("live", include_locked=not scope.unlocked)
    categories = _category_names(w)
    evidence = (_observations(w, scope.source) if mode in (variants.PICTURE, variants.STABLE)
                else variants.Evidence())
    if len(rows) <= _INLINE:
        apply(make())
    else:
        w.list_model.variant_scope = None
        w._show_busy(tr("status_loading_channels"))
        run_async(w.pool, make, apply, lambda _msg: apply((rows, {})))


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


def _run(dialog, model, current) -> bool:
    """A profile, source or lock can change while a modal window is open."""
    guard = QTimer(dialog)
    guard.timeout.connect(lambda: None if current() else dialog.reject())
    guard.start(150)
    model.modelAboutToBeReset.connect(dialog.reject)
    model.rowsAboutToBeInserted.connect(dialog.reject)
    try:
        return bool(dialog.exec() and current())
    finally:
        guard.stop()
        model.modelAboutToBeReset.disconnect(dialog.reject)
        model.rowsAboutToBeInserted.disconnect(dialog.reject)
        dialog.deleteLater()


def can_compare(w: Any) -> bool:
    """Every source is open for a grown-up on a real playlist."""
    return bool(getattr(w, "_xs_showing", lambda: False)()
                and enabled(getattr(w, "settings", None), "channels")
                and len(getattr(w, "_xs_names", None) or {}) >= 2
                and w._own_source_id() and not privacy.keeping_nothing()
                and not w._profile_kids() and not getattr(w, "_profile_must_pick", False))


def compare(w: Any) -> None:
    """Compare visible real rows without changing the source or resolving URLs."""
    if not can_compare(w):
        return
    from .channel_review import ChannelReview

    rules = w._xs_made_for

    def source_rules():
        # The list itself survives guide offset changes. A comparison
        # depends on them, so check again before offering and using it.
        plans = w._sa_plans()
        if w._sa_made_key(plans) != rules:
            return None
        out = {}
        for priority, plan in enumerate(plans):
            live = plan.shown.get("live")
            renamed = frozenset(live.names) if live else frozenset()
            out[plan.source.id] = (priority, plan.guide_delay, renamed)
        return out

    sources = source_rules()
    if sources is None:
        return
    model = w.list_model
    shown = model.items()
    rows = tuple(shown)
    active = w._xs_active_id()
    who = w._sa_who()
    generation = w._profile_gen
    sections = dict(w._xs_sections or {})
    names = dict(w._xs_names)
    token = w._review_request = object()

    def current():
        return (w._review_request is token and can_compare(w)
                and w._xs_active_id() == active and w._xs_made_for == rules
                and w._profile_gen == generation and w._sa_who() == who
                and model.items() is shown and model.rowCount() == len(rows))

    def visible():
        for item in rows:
            if item.get("_header"):
                continue
            pid = item.get("_xs") or active
            if (not isinstance(pid, str) or pid not in sections or pid not in names
                    or pid not in sources):
                continue
            catalogue, here, section = sections[pid]
            if (here and item.get("_xs")) or (not here and not item.get("_xs")):
                continue
            row = item if here else section.originals.get(str(item.get("_key") or ""))
            if row:
                priority, delay, renamed = sources[pid]
                # The catalogue uses the viewer's names. A rename can hide
                # a region, so rely solely on provider metadata in that case.
                category = ("" if str(row.get("category_id")) in renamed
                            else catalogue.category("channels", row))
                yield variants.SourceRow(priority, names[pid], category, row, item, delay)

    def show(result):
        if not current() or sources != source_rules():
            return
        groups, evidence, actual = result
        dialog = ChannelReview(w, list(actual.values()), groups, {}, None, tr("cat_every_source"),
                               mode=variants.ORDER, evidence=evidence, findings={}, compare=True)
        if not _run(dialog, model, current) or not dialog.picked or sources != source_rules():
            return
        item = actual.get(dialog.picked["stream_id"])
        if item is not None and (item.get("_xs") or w._catalog_filter("live")(item)):
            w.play_item(item)

    if len(rows) <= _INLINE:
        show(variants.compare(visible()))
    else:
        run_async(w.pool, lambda: variants.compare(visible()), show)


def review(w: Any) -> None:
    scope = w.list_model.variant_scope
    if not scope or not _current(w, scope):
        return
    from .channel_review import ChannelReview

    # Only the list on screen, expanding previously collapsed groups as well.
    model = w.list_model
    # The model has already applied parental filters. Do not run any
    # catalogue lookup on the worker (it may fetch categories).
    excluded = w.overrides.excluded_ids("live", include_locked=not scope.unlocked)
    rows = tuple(model.items())
    categories = _category_names(w)
    applied = model.variants
    guide = w.xmltv
    tables = guide.tables() if guide and guide.is_loaded() else None
    evidence = _observations(w, scope.source)
    history = w.history.entries if evidence.observations else None
    token = w._review_request = object()

    def current():
        return (w._review_request is token and _current(w, scope)
                and (history is None or (not privacy.playing_private()
                                         and w.history.entries is history)))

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
        if evidence.observations:
            ids = Counter(str(r.get("stream_id")) for r in channels)
            evidence.observations = {k: v for k, v in evidence.observations.items() if ids[k] == 1}
        groups = variants.candidates(channels)
        groups += variants.proposals(channels, groups, categories)
        return channels, groups, _missing(channels, tables), variants.checks(channels, groups, evidence)

    def show(result):
        if not current():
            return
        channels, groups, missing, findings = result
        choices = variants.load(w.settings, scope.source)
        mode = variants.load_mode(w.settings, scope.source)
        name = (w._active_source() or {}).get("name") or ""
        if not isinstance(name, str) or "://" in name or not name:
            name = tr("nav_tv")
        dialog = ChannelReview(w, channels, groups, dict(choices), missing, name,
                               mode=mode, evidence=evidence, findings=findings,
                               categories={cid: w.overrides.display_name("live", cid, name)
                                           for cid, name in categories.items()})
        if _run(dialog, model, current) and (dialog.choices != choices or dialog.mode != mode):
            if dialog.choices != choices:
                variants.save(w.settings, scope.source, dialog.choices)
            if mode != dialog.mode:
                variants.save_mode(w.settings, scope.source, dialog.mode)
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
            w.play_item(member)

    def split():
        if _current(w, scope):
            choices = variants.load(w.settings, scope.source)
            if variants.automatic(group, variants.load_mode(w.settings, scope.source)):
                if group.key not in choices and len(choices) >= variants.MAX_CHOICES:
                    w._show_toast(tr("variants_limit", count=variants.MAX_CHOICES), 4000)
                    return
                choices[group.key] = variants.SEPARATE
            else:
                choices.pop(group.key, None)
            variants.save(w.settings, scope.source, choices)
            w._apply_filter()

    sub = submenu(menu, tr("variants_play"))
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
            more = submenu(target, tr("sp_more"))
            more.aboutToShow.connect(lambda: more.isEmpty() and fill(more, start + 24))

    fill(sub, 0)
    sub.addSeparator()
    sub.addAction(tr("variants_split"), split)
    sub.addAction(tr("variants_review"), lambda: _current(w, scope) and review(w))
