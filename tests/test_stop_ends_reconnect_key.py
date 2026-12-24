"""Stop ends a reconnect that waited for its address: the key it left
behind made the next click on that channel a "reconnect" ("Reconnecting…"
over the picture, the pane not following)."""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

pytest.importorskip("PyQt6")

from dopeiptv.ui.main_window import MainWindow  # noqa: E402


def test_stop_forgets_the_reconnect_key():
    w = MagicMock()
    w._reconnect_key = 7
    MainWindow._on_player_stopped(w)
    assert w._reconnect_key is None and w._reconnect_off is True
