"""Appearance sections and per-profile tool visibility. Built on first use."""
from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QHBoxLayout, QPushButton, QWidget

from ..core import optional_tools
from ..i18n import tr
from .profiles_ui import ProfileAvatar
from .settings_ui import SettingsPage, ToggleSwitch, _muted, page_icon
from .theme import P

if TYPE_CHECKING:
    from .mw_settings import SettingsContext

COLORS, LISTS, SIDEBAR, TOOLS, APP_ICON = range(1, 6)

# Tool ids and settings keys stay the same as the earlier checkable chips.
_LABELS = {
    "sport": ("genre_sport", "trophy"),
    "channels": ("variants_review", "channels"),
    "subtitles": ("tools_subtitles", "subtitles"),
    "recording": ("tools_recording", "clock"),
    "folders": ("smart_title", "folder_o"),
    "tips": ("local_tips", "star"),
    "virtual": ("virtual_channels", "tv"),
    "multiview": ("tools_multiview", "gridview"),
}


def header(ctx: SettingsContext, page: SettingsPage) -> None:
    page.sections([
        tr("appearance_colors"), tr("set_card_lists"), tr("appearance_sidebar"),
        tr("appearance_tools"), tr("set_card_app_icon")])
    profile = ctx.win._profile()
    if profile is None:
        return
    line = QHBoxLayout()
    line.setSpacing(8)
    at = page._col.indexOf(page.heading)
    page._col.removeWidget(page.heading)
    line.addWidget(page.heading, 1)
    avatar = ProfileAvatar(profile, 27)
    line.addWidget(avatar)
    name = _muted(tr("profile_now", name=profile.name))
    name.setMinimumWidth(min(192, name.fontMetrics().horizontalAdvance(name.text()) + 6))
    name.setMaximumWidth(192)
    line.addWidget(name)
    page._col.insertLayout(at, line)


class _ToolIcon(QWidget):
    """Use the current palette even when changing themes with Settings open."""

    def __init__(self, base, kind: str) -> None:
        super().__init__()
        self.base = base
        self.kind = kind
        self.setFixedSize(20, 20)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt
        from PyQt6.QtGui import QPainter
        painter = QPainter(self)
        page_icon(self.kind, self.base, 20, tint=P["accent_hi"]).paint(painter, self.rect())
        painter.end()


def tools(ctx: SettingsContext, page: SettingsPage) -> None:
    count = _muted("")
    count.setObjectName("ToolsCount")
    count.setWordWrap(False)
    card = page.card(tr("optional_tools"), section=TOOLS, caption=count)
    switches: dict[str, ToggleSwitch] = {}
    reset = QPushButton(tr("tools_restore"))
    reset.setObjectName("SettingsLink")
    reset.setAutoDefault(False)
    reset.setFlat(True)
    reset.setCursor(Qt.CursorShape.PointingHandCursor)

    def refresh() -> None:
        shown = sum(s.isChecked() for s in switches.values())
        count.setText(tr("tools_visible", n=shown, total=len(switches)))
        reset.setEnabled(shown < len(switches))

    for name in optional_tools.NAMES:
        key, kind = _LABELS[name]
        title = tr(key).rstrip("….")
        hint = tr(f"tools_{name}_hint")
        switch = card.toggle(title, optional_tools.enabled(ctx.win.settings, name), hint)
        switch.setText(title)
        switch.setAccessibleDescription(hint)
        switch.setProperty("optionalTool", name)
        row = card.rows[-1][0]
        row.layout().insertWidget(0, _ToolIcon(ctx.win._action_pixmap, kind))
        switches[name] = switch
        if ctx.tool_changed is not None:
            switch.toggled.connect(partial(ctx.tool_changed, name))
        switch.toggled.connect(refresh)
    refresh()

    # Search for Sport must always explain the impact on existing bookings.
    info = page.card(tr("optional_tools"), bare=True, section=TOOLS)
    info.title_if = lambda: False
    info.note(tr("optional_tools_hint"))
    info.set_search(info.rows[0][0], " ".join(
        [tr("optional_tools_hint"), tr("genre_sport"), tr("tools_sport_hint")]))
    info.refresh()

    def restore() -> None:
        if not ctx.current_profile():
            return
        if not switches["sport"].isChecked():
            from ..core import sport_watch
            from . import message_box
            prefs = sport_watch.load(ctx.win.settings)
            if any(w.record or w.remind for w in prefs.watches):
                if not message_box.confirm(ctx.dialog, tr("tools_restore"),
                                           tr("tools_restore_sport"), default_yes=False):
                    return
                if not ctx.current_profile():
                    return
        for switch in switches.values():
            switch.setChecked(True)

    reset.clicked.connect(restore)
    footer = ctx.shared["footer"]
    footer.insertWidget(0, reset)
    scope = _muted(tr("tools_profile"))
    scope.setMinimumWidth(min(190, scope.fontMetrics().horizontalAdvance(scope.text()) + 6))
    footer.insertWidget(footer.count() - 1, scope)

    def footer_for_page() -> None:
        active = ctx.shell.stack.currentWidget() is page and page.active_section() == TOOLS
        reset.setVisible(active)
        scope.setVisible(active)

    ctx.shell.stack.currentChanged.connect(footer_for_page)
    page.tabs.currentChanged.connect(footer_for_page)
    footer_for_page()
