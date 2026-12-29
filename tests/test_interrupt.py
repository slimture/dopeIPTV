"""Ctrl+C in the terminal, SIGTERM and SIGHUP close the window as its close button does; a
KeyboardInterrupt is never a crash to report."""
from __future__ import annotations

import os
import signal
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PyQt6.QtWidgets import QApplication, QWidget  # noqa: E402

from dopeiptv import app as app_mod  # noqa: E402


def _qapp():
    return QApplication.instance() or QApplication([])


SIGNALS = [s for s in ("SIGINT", "SIGTERM", "SIGHUP") if hasattr(signal, s)]


@pytest.fixture
def signals_kept():
    before = {name: signal.getsignal(getattr(signal, name)) for name in SIGNALS}
    yield
    for name, handler in before.items():
        signal.signal(getattr(signal, name), handler)


@pytest.mark.parametrize("name", SIGNALS)
def test_a_signal_closes_the_window_and_a_second_one_ends_at_once(name, signals_kept):
    """SIGTERM and SIGHUP ended the process at once: the rewind buffer's
    files, what was watched, stayed on the disk."""
    qa = _qapp()
    sig = getattr(signal, name)
    signal.signal(sig, signal.SIG_DFL)
    w = QWidget()
    w.show()
    assert app_mod._close_on_interrupt(w)
    assert w._interrupt_tick.isActive()
    handler = signal.getsignal(sig)
    assert callable(handler), "ends the process at once"
    handler(sig, None)
    for _ in range(5):
        qa.processEvents()
    assert not w.isVisible()
    assert w._close_forced
    assert signal.getsignal(sig) is signal.SIG_DFL


@pytest.mark.skipif(not hasattr(signal, "SIGHUP"), reason="no SIGHUP here")
def test_a_session_that_ends_sends_two_signals_and_the_window_still_closes_in_order(signals_kept):
    qa = _qapp()
    signal.signal(signal.SIGHUP, signal.SIG_DFL)
    closes = []

    class Window(QWidget):
        def closeEvent(self, e):
            closes.append(1)
            super().closeEvent(e)
    w = Window()
    w.show()
    assert app_mod._close_on_interrupt(w)
    for sig in (signal.SIGTERM, signal.SIGHUP):
        handler = signal.getsignal(sig)
        assert callable(handler), "the second ends the process halfway"
        handler(sig, None)
    for _ in range(5):
        qa.processEvents()
    assert closes == [1]


@pytest.mark.skipif(not hasattr(signal, "SIGHUP"), reason="no SIGHUP here")
def test_a_sighup_nohup_ignores_stays_ignored(signals_kept):
    _qa = _qapp()
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    w = QWidget()
    assert app_mod._close_on_interrupt(w)
    assert signal.getsignal(signal.SIGHUP) is signal.SIG_IGN


def test_a_keyboard_interrupt_is_not_reported_as_a_crash(monkeypatch):
    from dopeiptv.core import report
    sent = []
    monkeypatch.setattr(report, "notify_error", lambda text: sent.append(text))
    saved = (sys.excepthook, sys.unraisablehook)
    import threading
    saved_thread = threading.excepthook
    import faulthandler
    was = faulthandler.is_enabled()
    try:
        app_mod._install_crash_hooks()
        try:
            raise KeyboardInterrupt
        except KeyboardInterrupt:
            sys.excepthook(*sys.exc_info())
        assert sent == []
        try:
            raise ValueError("a real one")
        except ValueError:
            sys.excepthook(*sys.exc_info())
        assert len(sent) == 1 and "a real one" in sent[0]
    finally:
        sys.excepthook, sys.unraisablehook = saved
        threading.excepthook = saved_thread
        if not was:
            faulthandler.disable()


def test_a_cut_connection_is_routine_and_a_real_fault_is_still_offered(monkeypatch):
    """The list of routine faults named the built-in ones without their module,
    so a connection reset on a thread was offered as a crash to report."""
    import faulthandler
    import socket
    import threading

    from dopeiptv.core import report
    sent = []
    monkeypatch.setattr(report, "notify_error", lambda text: sent.append(text))
    saved = (sys.excepthook, sys.unraisablehook, threading.excepthook)
    was = faulthandler.is_enabled()

    def on_a_thread(exc):
        def run():
            raise exc
        sent.clear()
        t = threading.Thread(target=run)
        t.start()
        t.join()
        return len(sent)

    try:
        app_mod._install_crash_hooks()
        for routine in (ConnectionResetError(104, "reset"), ConnectionRefusedError(), BrokenPipeError(),
                        TimeoutError("timed out"), socket.gaierror(-3, "try again")):
            assert on_a_thread(routine) == 0, routine
        for real in (OSError(28, "No space left on device"), PermissionError(13, "denied"),
                     FileNotFoundError(2, "gone"), ValueError("a real one")):
            assert on_a_thread(real) == 1, real
    finally:
        sys.excepthook, sys.unraisablehook, threading.excepthook = saved
        if not was:
            faulthandler.disable()


def test_a_window_closed_while_the_app_starts_ends_the_app():
    """Closed before Qt's loop ran, the quit was forgotten: the app stayed
    without a window (one start in 48, asked to close at once)."""
    from types import SimpleNamespace

    from dopeiptv import app as app_mod
    ran: list[int] = []
    app = SimpleNamespace(exec=lambda: ran.append(1) or 7)
    assert app_mod._run_until_closed(app, SimpleNamespace(_quit_asked=True)) == 0
    assert not ran
    assert app_mod._run_until_closed(app, SimpleNamespace()) == 7
    # The window says so before it asks Qt, and main runs the loop through it.
    folder = os.path.dirname(app_mod.__file__)
    with open(os.path.join(folder, "ui", "main_window.py"), encoding="utf-8") as fh:
        close = fh.read().split("def closeEvent", 1)[1]
    assert close.index("self._quit_asked = True") < close.index("QApplication.instance().quit()")
    with open(app_mod.__file__, encoding="utf-8") as fh:
        assert "rc = _run_until_closed(app, w)" in fh.read()
