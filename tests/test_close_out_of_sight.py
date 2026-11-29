"""Closing the window on Linux: it leaves the screen once closing is
decided, before the teardown that can take seconds - a compositor that
heard nothing from the window meanwhile took it for hung, and KDE's offer to
end it aborted the app mid-teardown (crash report of 1.6.12). On Wayland the
hide is sent at once through the event loop's own wake-up. How long the close
took, and in which part, is said in the log."""
from __future__ import annotations

import ast
import inspect
import logging
import os
import sys
import textwrap

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_APP = None


def _app():
    from PyQt6.QtWidgets import QApplication
    global _APP
    _APP = QApplication.instance() or QApplication([])   # kept alive
    return _APP


class _Win:
    def __init__(self):
        self.hidden = 0

    def hide(self):
        self.hidden += 1


def _woken():
    from PyQt6.QtCore import QAbstractEventDispatcher
    _app()
    seen: list[int] = []
    QAbstractEventDispatcher.instance().awake.connect(lambda: seen.append(1))
    return seen


def test_on_linux_the_window_is_hidden_and_the_hide_sent_at_once(monkeypatch):
    from dopeiptv.ui.main_window import MainWindow
    seen = _woken()
    monkeypatch.setattr(sys, "platform", "linux")
    w = _Win()
    MainWindow._close_out_of_sight(w)
    assert w.hidden == 1
    assert seen, "the event loop's wake-up (QtWayland's flush) was not asked"


def test_not_on_macos_nor_windows(monkeypatch):
    from dopeiptv.ui.main_window import MainWindow
    seen = _woken()
    for plat in ("darwin", "win32"):
        monkeypatch.setattr(sys, "platform", plat)
        w = _Win()
        MainWindow._close_out_of_sight(w)
        assert w.hidden == 0
    assert not seen


def test_a_window_that_cannot_hide_does_not_stop_the_close(monkeypatch):
    from dopeiptv.ui.main_window import MainWindow
    monkeypatch.setattr(sys, "platform", "linux")

    class Gone:
        def hide(self):
            raise RuntimeError("wrapped C/C++ object has been deleted")
    MainWindow._close_out_of_sight(Gone())       # no exception


def _calls_in_order(fn) -> list[str]:
    """Every call's name in closeEvent, in the order of its source."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    calls = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
            owner = f.value.attr if isinstance(f, ast.Attribute) \
                and isinstance(f.value, ast.Attribute) else ""
            calls.append((node.lineno, node.col_offset, f"{owner}.{name}" if owner else name))
    return [n for _, _, n in sorted(calls)]


def test_hidden_after_the_questions_and_the_layout_before_the_teardown():
    from dopeiptv.ui.main_window import MainWindow
    order = _calls_in_order(MainWindow.closeEvent)
    at = order.index("_close_out_of_sight")
    for before in ("_rec_close_go_on", "_exit_popout_if_active",
                   "_close_multiview_if_active", "_save_layout"):
        assert order.index(before) < at, before
    for after in ("_save_resume_position", "_ms_close", "_sync_on_close",
                  "_server_stop", "rec.shutdown", "player.shutdown",
                  "waitForDone"):
        assert at < order.index(after), after


def test_the_close_says_how_long_it_took_and_where(caplog):
    from dopeiptv.ui.main_window import _CloseClock
    t = [100.0]
    clock = _CloseClock(now=lambda: t[0])
    t[0] += 0.1
    clock.mark("saving")
    t[0] += 4.2
    clock.mark("player")
    t[0] += 1.5
    clock.mark("workers")
    assert clock.words() == "close: 5.8 s (player 4.2 s, workers 1.5 s)"
    with caplog.at_level(logging.DEBUG, logger="dopeiptv"):
        clock.say()
    rec = [r for r in caplog.records if "close:" in r.getMessage()]
    assert rec and rec[-1].levelno == logging.INFO


def test_a_quick_close_is_said_at_debug_only(caplog):
    from dopeiptv.ui.main_window import _CloseClock
    t = [0.0]
    clock = _CloseClock(now=lambda: t[0])
    t[0] += 0.4
    clock.mark("player")
    assert clock.words() == "close: 0.4 s (player 0.4 s)"
    with caplog.at_level(logging.DEBUG, logger="dopeiptv"):
        clock.say()
    rec = [r for r in caplog.records if "close:" in r.getMessage()]
    assert rec and rec[-1].levelno == logging.DEBUG
