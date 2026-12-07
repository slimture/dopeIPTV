"""Start with the computer in the Flatpak: the XDG Background portal
(``org.freedesktop.portal.Background``'s ``RequestBackground``) over QtDBus
- the Flatpak's sandbox writes nothing of the host's, so the desktop is
asked (core/server_autostart.py does it outside the Flatpak;
ui/nerd_autostart.py asks).

``request`` - from a worker thread, never the window's: the person may be
asked, and the answer comes when they give it - asks with ``autostart``
true or false, ``commandline`` ``["dopeiptv", "--server"]`` (a string array,
``as``, as the portal reads it: core/server_autostart.PORTAL_COMMAND) and
``dbus-activatable`` false. The answer is the Request object's ``Response``
signal: watched before the call at the path the portal will use
(``handle_path``: its sender and our ``handle_token``), and at the one an
older portal hands back when that is another (``_handle_of``). It is
received on the application's thread and handed to the waiting worker; the
wait ends with it, after ``WAIT_S``, or as the application quits
(``QCoreApplication.aboutToQuit``) - a request never holds the app's exit.
A subscription the bus refuses before the call ends the request at once
(FAILED, nothing asked): an answer that could not be heard is never waited
for. One refused at the path an older portal hands back comes after the
call was made: the desktop was asked and may do it, so that is UNKNOWN -
the answer not heard -, as is no answer within the wait. The listener is
kept (``_KEPT``) until its deleteLater has run on the application's thread.

What it says (``read_response``, read as from outside): ``ALLOWED`` (with
whether it starts at login now), ``REFUSED`` (the desktop or the person
said no, or allowed the background but not the start), ``CANCELLED`` (the
person closed the question), ``NO_PORTAL`` (no portal, or one without the
Background interface), ``FAILED`` (nothing changed: an error, nothing
asked), ``UNKNOWN`` (asked, its answer not heard: what was known before
still stands as far as the app can tell) or ``QUIT``.
What it last said is kept by the caller in core/server_autostart.KEY -
this computer's alone, never synced or in a backup. The request carries
nothing secret: the command, a reason in words, our token.
"""
from __future__ import annotations

import re
import secrets
import threading
from dataclasses import dataclass
from typing import Any

from ..core.log import log
from ..core.server_autostart import PORTAL_COMMAND

SERVICE = "org.freedesktop.portal.Desktop"
PATH = "/org/freedesktop/portal/desktop"
INTERFACE = "org.freedesktop.portal.Background"
REQUEST = "org.freedesktop.portal.Request"
REQUEST_BASE = PATH + "/request/"

ALLOWED, REFUSED, CANCELLED, NO_PORTAL, FAILED, QUIT, UNKNOWN = (
    "allowed", "refused", "cancelled", "no-portal", "failed", "quit", "unknown")
#: How long the person may take to answer the desktop's question.
WAIT_S = 300.0
#: How long the call itself may take (the portal answers it at once).
CALL_MS = 25_000
#: The errors that say there is no portal to ask.
_NO_PORTAL = frozenset({
    "org.freedesktop.DBus.Error.ServiceUnknown", "org.freedesktop.DBus.Error.NameHasNoOwner",
    "org.freedesktop.DBus.Error.UnknownMethod", "org.freedesktop.DBus.Error.UnknownInterface",
    "org.freedesktop.DBus.Error.UnknownObject", "org.freedesktop.DBus.Error.NotSupported",
})
_OBJECT_PATH = re.compile(r"/(?:[A-Za-z0-9_]+(?:/[A-Za-z0-9_]+)*)?")
_PATH_MAX = 512


@dataclass(frozen=True)
class Answer:
    """What the portal said: ``outcome``, whether the server starts at
    login now (``on``; None when not known) and, for the log, ``detail``."""
    outcome: str
    on: bool | None = None
    detail: str = ""


def handle_path(base_service: str, token: str) -> str:
    """The Request object's path the portal uses (since 0.9): the caller's
    unique name without its colon, dots made underscores, and the token."""
    sender = str(base_service or "").lstrip(":").replace(".", "_")
    return f"{REQUEST_BASE}{sender}/{token}"


def _handle_of(args: Any) -> str:
    """The object path the call answered with, "" for anything else."""
    try:
        first = list(args)[0]
    except (TypeError, IndexError):
        return ""
    path = first.path() if hasattr(first, "path") and callable(first.path) else first
    if not isinstance(path, str) or len(path) > _PATH_MAX or not _OBJECT_PATH.fullmatch(path):
        return ""
    return path


def read_response(args: Any, wanted: bool) -> Answer:
    """The Response signal's arguments - ``u`` response, ``a{sv}`` results -
    for a request with ``autostart`` *wanted*. Never raises."""
    try:
        items = list(args)
    except TypeError:
        return Answer(FAILED, detail="no answer")
    if len(items) != 2 or type(items[0]) is not int or not isinstance(items[1], dict):
        return Answer(FAILED, detail="an answer of another form")
    code, results = items
    if code == 1:
        return Answer(CANCELLED)
    if code != 0:
        return Answer(REFUSED, detail=f"response {code}" if 0 <= code < 1 << 32 else "response")
    starts = results.get("autostart")
    if type(starts) is not bool:
        starts = None
    if wanted:
        return Answer(ALLOWED, True) if starts is True else Answer(REFUSED, False)
    return Answer(ALLOWED, bool(starts) if starts is not None else False)


def _strings(values: list[str]) -> Any:
    from PyQt6.QtCore import QMetaType
    from PyQt6.QtDBus import QDBusArgument
    arg = QDBusArgument()
    arg.add(list(values), QMetaType.Type.QStringList.value)  # type: ignore[arg-type]
    return arg


def options(autostart: bool, token: str, reason: str) -> dict[str, Any]:
    """RequestBackground's options, ``a{sv}``: the command a string array."""
    out: dict[str, Any] = {"handle_token": token, "autostart": bool(autostart),
                           "commandline": _strings(list(PORTAL_COMMAND)),
                           "dbus-activatable": False}
    if reason:
        out["reason"] = str(reason)[:500]
    return out


_LISTENER: Any = None
#: Each request's listener, kept until its deleteLater has run on the
#: application's thread (its ``destroyed``): the worker that made it never
#: holds the last reference, so Python never deletes it from there.
_KEPT: dict[int, Any] = {}
_KEPT_LOCK = threading.Lock()


def _keep(listener: Any) -> None:
    from PyQt6.QtCore import Qt
    key = id(listener)
    with _KEPT_LOCK:
        _KEPT[key] = listener

    def gone(*_: Any) -> None:
        with _KEPT_LOCK:
            _KEPT.pop(key, None)
    listener.destroyed.connect(gone, Qt.ConnectionType.DirectConnection)


def _listener_class() -> Any:
    """The receiver of the answer, made once: a QObject on the application's
    thread whose slots hand what came to the waiting worker."""
    global _LISTENER
    if _LISTENER is None:
        from PyQt6.QtCore import QObject, pyqtSlot
        from PyQt6.QtDBus import QDBusMessage

        class Listener(QObject):
            def __init__(self) -> None:
                super().__init__()
                self.answered = threading.Event()
                self.args: list | None = None
                self.quit = False

            @pyqtSlot(QDBusMessage)
            def response(self, msg: Any) -> None:
                if self.args is None:
                    self.args = list(msg.arguments())
                self.answered.set()

            @pyqtSlot()
            def quitting(self) -> None:
                self.quit = True
                self.answered.set()
        _LISTENER = Listener
    return _LISTENER


def request(autostart: bool, reason: str = "", wait_s: float = WAIT_S, _bus: Any = None) -> Answer:
    """(on a worker thread) Ask the desktop to start ``dopeiptv --server``
    at login (*autostart*) or no longer; its answer. FAILED at once, nothing
    asked, when the answer could not be listened for (a subscription the bus
    refused); UNKNOWN when it was asked and its answer not heard (an older
    portal's path the bus would not let it listen at, no answer within
    *wait_s*). *_bus* stands in for the session bus in the tests."""
    try:
        from PyQt6.QtCore import QCoreApplication
        from PyQt6.QtDBus import QDBus, QDBusConnection, QDBusMessage
    except Exception as e:      # noqa: BLE001 - no QtDBus: no portal to ask
        return Answer(NO_PORTAL, detail=f"QtDBus: {e}")
    from PyQt6.QtCore import QThread
    app = QCoreApplication.instance()
    if app is None or QCoreApplication.closingDown():
        return Answer(QUIT)
    if QThread.currentThread() is app.thread():
        # Its answer comes on this very thread, which would be waiting.
        return Answer(FAILED, detail="asked on the application's thread")
    bus = QDBusConnection.sessionBus() if _bus is None else _bus
    if not bus.isConnected():
        return Answer(NO_PORTAL, detail="no session bus")
    listener = _listener_class()()
    # Its slots run on the application's thread, which spins while this
    # one waits: the answer and the quit reach it there.
    listener.moveToThread(app.thread())
    _keep(listener)
    token = "dopeiptv_" + secrets.token_hex(8)
    paths = [handle_path(bus.baseService(), token)]
    app.aboutToQuit.connect(listener.quitting)
    try:
        if not bus.connect(SERVICE, paths[0], REQUEST, "Response", listener.response):
            # Its answer would never be heard: nothing asked.
            log.info("autostart: the background portal's answer could not be listened for")
            return Answer(FAILED, detail="no subscription")
        msg = QDBusMessage.createMethodCall(SERVICE, PATH, INTERFACE, "RequestBackground")
        msg.setArguments(["", options(autostart, token, reason)])
        reply = bus.call(msg, QDBus.CallMode.Block, CALL_MS)
        if reply.type() == QDBusMessage.MessageType.ErrorMessage:
            name = reply.errorName()
            outcome = NO_PORTAL if name in _NO_PORTAL else FAILED
            log.info("autostart: the background portal: %s", name)
            return Answer(outcome, detail=f"{name}: {reply.errorMessage()}"[:300])
        handle = _handle_of(reply.arguments())
        if handle and handle not in paths:
            # An older portal's own path: its answer comes there.
            paths.append(handle)
            if not bus.connect(SERVICE, handle, REQUEST, "Response", listener.response):
                # Asked already: the desktop may do it, its answer unheard.
                log.info("autostart: an older background portal's answer could not be listened for")
                return Answer(UNKNOWN, detail="no subscription")
        if not listener.answered.wait(wait_s):
            log.info("autostart: the background portal's answer did not come")
            return Answer(UNKNOWN, detail="no answer")
        if listener.quit and listener.args is None:
            return Answer(QUIT)
        answer = read_response(listener.args, autostart)
        log.info("autostart: the background portal said %s (starts at login: %s)",
                 answer.outcome, answer.on)
        return answer
    finally:
        for p in paths:
            bus.disconnect(SERVICE, p, REQUEST, "Response", listener.response)
        try:
            app.aboutToQuit.disconnect(listener.quitting)
        except (TypeError, RuntimeError):
            pass
        listener.deleteLater()
