"""A menu's submenu, made the safe way (``submenu``): the player's menus and
the window's alike."""
from __future__ import annotations

from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QMenu, QMenuBar


def submenu(menu: QMenu | QMenuBar, title: str, icon: QIcon | None = None) -> QMenu:
    """A menu under *menu*. Made here rather than by Qt's own
    addMenu(title): PyQt is not told when one that Qt made is deleted, and
    its next menu at the same address now and then crashed the app."""
    if not isinstance(menu, (QMenu, QMenuBar)):
        return menu.addMenu(title) if icon is None else menu.addMenu(icon, title)
    sub = QMenu(title, menu)
    if icon is not None:
        sub.setIcon(icon)
    menu.addMenu(sub)
    return sub
