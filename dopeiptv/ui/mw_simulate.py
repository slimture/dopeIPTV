"""The test version's own menu, Simulate: a bad network and a slow computer,
turned on and off while watching (core/simulate.py). Not there at all in any
other version of the app."""
from __future__ import annotations

import random
from typing import Any

from PyQt6.QtCore import QTimer
from PyQt6.QtGui import QAction, QActionGroup

from ..core import simulate, slow_computer
from ..i18n import tr
from .widgets import submenu


def add_menu(window: Any) -> None:
    """The menu in *window*'s menu bar, last."""
    if not simulate.available():
        return
    old = getattr(window, "_simulate_menu", None)
    menu = submenu(window.menuBar(), tr("sim_menu"))
    window._simulate_menu = menu
    if old is not None:
        old.deleteLater()

    def group(title: str, names: tuple[str, ...], now: str, choose: Any) -> None:
        if menu.actions():
            menu.addSeparator()
        head = menu.addAction(tr(title))    # a section's title is not drawn in our style
        assert head is not None
        head.setEnabled(False)
        actions = QActionGroup(menu)
        for name in ("", *names):
            act = QAction(tr(f"sim_{name}") if name else tr(f"{title}_off"), menu)
            act.setCheckable(True)
            act.setChecked(name == now)
            act.setData(name)
            act.triggered.connect(lambda _on, name=name: choose(name))
            actions.addAction(act)
            menu.addAction(act)

    group("sim_network", simulate.NETWORKS, simulate.network()[0], lambda name: simulate.use_network(name, simulate.network()[1]))
    again = QAction(tr("sim_other"), menu)
    again.setToolTip(tr("sim_other_tip"))

    def other() -> None:
        simulate.use_network(simulate.network()[0] or "train", random.randint(2, 999))
        name = simulate.network()[0]
        for act in menu.actions():
            if act.isCheckable() and act.data() == name:
                act.setChecked(True)

    again.triggered.connect(other)
    menu.addAction(again)
    if slow_computer.available():
        group("sim_computer", simulate.COMPUTERS, simulate.computer(), simulate.use_computer)
    menu.addSeparator()
    card = QAction(tr("sim_no_card") + " " + tr("sim_next_channel"), menu)
    card.setCheckable(True)
    card.setChecked(simulate.no_card())
    card.triggered.connect(simulate.use_no_card)
    menu.addAction(card)
    menu.setToolTipsVisible(True)
    if getattr(window, "_simulate_timer", None) is None:
        # Threads begun since keep to the few cores of their own accord; this
        # is for the rare one that something else had moved.
        timer = window._simulate_timer = QTimer(window)
        timer.setInterval(5000)
        timer.timeout.connect(slow_computer.hold)
        timer.start()
