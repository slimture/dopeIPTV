"""A stand-in for xdg-desktop-portal's Background portal on a private
session bus (tests/test_background_portal.py runs it under
dbus-run-session): RequestBackground answered as the mode in the file
$STANDIN_MODE says - allow, refuse (the background but no start), deny
(response 2), cancel (response 1), old (a handle path of its own, the answer
there), silent (no answer) - each request's options written as a JSON line
to $STANDIN_LOG. Prints "ready" once it holds the portal's name."""
from __future__ import annotations

import json
import os
import sys

from PyQt6.QtCore import QCoreApplication, QMetaType, QObject, QTimer, pyqtClassInfo, pyqtSlot
from PyQt6.QtDBus import (QDBusAbstractAdaptor, QDBusArgument, QDBusConnection, QDBusMessage,
                          QDBusObjectPath)

app = QCoreApplication([])
bus = QDBusConnection.sessionBus()


def _u32(value: int) -> QDBusArgument:
    arg = QDBusArgument()
    arg.add(int(value), QMetaType.Type.UInt.value)
    return arg


def _plain(value):
    return value if isinstance(value, (str, bool, int, list)) else repr(value)


@pyqtClassInfo("D-Bus Interface", "org.freedesktop.portal.Background")
class Background(QDBusAbstractAdaptor):
    @pyqtSlot(str, "QVariantMap", QDBusMessage, result=QDBusObjectPath)
    def RequestBackground(self, parent, options, msg):
        with open(os.environ["STANDIN_MODE"], encoding="utf-8") as fh:
            mode = fh.read().strip()
        token = str(options.get("handle_token", ""))
        path = ("/org/freedesktop/portal/desktop/request/%s/%s"
                % (msg.service().lstrip(":").replace(".", "_"), token))
        if mode == "old":
            path = "/org/freedesktop/portal/desktop/request/older/%d" % os.getpid()
        with open(os.environ["STANDIN_LOG"], "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"mode": mode, "parent": parent, "signature": msg.signature(),
                                 "options": {k: _plain(v) for k, v in options.items()}}) + "\n")
        wanted = bool(options.get("autostart"))
        answer = {"allow": (0, {"background": True, "autostart": wanted}),
                  "old": (0, {"background": True, "autostart": wanted}),
                  "refuse": (0, {"background": True, "autostart": False}),
                  "deny": (2, {}), "cancel": (1, {})}.get(mode)
        if answer is not None:
            def send() -> None:
                sig = QDBusMessage.createSignal(path, "org.freedesktop.portal.Request", "Response")
                sig.setArguments([_u32(answer[0]), answer[1]])
                bus.send(sig)
            QTimer.singleShot(150, send)
        return QDBusObjectPath(path)


root = QObject()
Background(root)
if not (bus.registerObject("/org/freedesktop/portal/desktop", root,
                           QDBusConnection.RegisterOption.ExportAdaptors)
        and bus.registerService("org.freedesktop.portal.Desktop")):
    sys.exit(3)
print("ready", flush=True)
sys.exit(app.exec())
