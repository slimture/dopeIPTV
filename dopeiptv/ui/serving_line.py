"""Who watches through this computer, said in its own window.

This computer is the home server and a phone or a TV watches through it:
nothing of that has to show in this window - the device has a stream of its
own, or this window is minimised or plays something else. So the window says
it: ``ServingIcon``, the server's mark in green at the sidebar's foot beside
Settings and the bell, there only while a device watches, with a count when it
is more than one. Resting on it says every channel and its devices; a click
opens a menu with the same and the way to Home server.

A shared film or song of this computer, or a recording, that a device plays
(core/file_watch.py) is said as a channel is.

``lines`` is what it says, as plain values: a channel watched privately has
no name and no device (core/restream.py's status hands none on), and where
*named* is False - a kids profile here, a parental lock that is shut, a
profile still to be picked - only how many devices watch is said.
"""
from __future__ import annotations

from typing import Any, Callable

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QFont, QPainter, QPixmap
from PyQt6.QtWidgets import QMenu, QPushButton, QWidget

from ..i18n import tr
from .notice_widgets import paint_badge
from .theme import P
from .widgets import plain_text

SEP = " · "


def _key(v: dict[str, Any]) -> str:
    """What tells viewer *v*'s device from the others - never shown nor
    logged: two TVs by DLNA have one name (core/file_watch.py's ``key``)."""
    return str(v.get("key") or v.get("device") or v.get("client") or "")


def devices(status: dict[str, Any] | None) -> int:
    """How many devices watch through this computer."""
    return len({_key(v)
                for ch in (status or {}).get("channels") or [] for v in ch.get("viewers") or []})


def lines(status: dict[str, Any] | None, named: bool) -> list[str]:
    """A line for each channel or title a device gets through this computer
    now: what it is, then who watches. Nothing nobody watches."""
    watched = [ch for ch in (status or {}).get("channels") or [] if ch.get("viewers")]
    if not watched:
        return []
    if not named:
        n = devices(status)
        return [tr("srv_head_watch_one") if n == 1 else tr("srv_head_watch", n=n)]
    out: list[str] = []
    for ch in watched:
        if ch.get("private"):
            out.append(tr("private_menu"))
            continue
        names = list(dict.fromkeys(str(v.get("device") or "") for v in ch["viewers"]))
        who = [d for d in names if d] + ([tr("hsw_h_taken")] if "" in names else [])
        out.append(SEP.join(p for p in (str(ch.get("name") or ""),
                                        tr("onb_list_sep").join(who)) if p))
    return out


def watching(status: dict[str, Any] | None) -> dict[str, tuple[str, str]]:
    """Each named device by its ``_key``: its name and the channel it
    watches - none that is private, nor one nothing is known of."""
    return {_key(v): (str(v["device"]), str(ch["name"]))
            for ch in (status or {}).get("channels") or []
            if ch.get("name") and not ch.get("private")
            for v in ch.get("viewers") or [] if v.get("device")}


def songs(status: dict[str, Any] | None) -> set[str]:
    """The names among them that are songs: heard, not watched."""
    return {str(ch.get("name")) for ch in (status or {}).get("channels") or [] if ch.get("song")}


def tip(said: list[str]) -> str:
    return "\n".join([tr("srv_through_here"), *said])


def menu(parent: QWidget, said: list[str], settings: Callable[[], Any]) -> QMenu:
    """Every channel in full, and the way to Home server's settings."""
    m = QMenu(parent)
    m.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
    m.addAction(tr("srv_through_here")).setEnabled(False)
    m.addSeparator()
    for text in said:
        m.addAction(text.replace("&", "&&")).setEnabled(False)
    m.addSeparator()
    m.addAction(tr("hs_title")).triggered.connect(lambda _on=False: settings())
    return m


class ServingIcon(QPushButton):
    """The server's mark at the sidebar's foot, hidden while nobody watches."""

    GLYPH = 18

    def __init__(self, size: int, icon: Callable[[str], QPixmap],
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("SideIcon")
        self.setFixedSize(size, size)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._icon = icon
        self._count = 0
        self._small = QFont(self.font())
        self._small.setPixelSize(10)
        self._small.setWeight(QFont.Weight.Bold)
        self.setAccessibleName(tr("srv_through_here"))
        self.hide()

    def badge(self) -> int:
        """The count on its dot: none for a single device."""
        return self._count if self._count > 1 else 0

    def set_said(self, said: list[str], count: int) -> None:
        self._count = count
        whole = tip(said)
        self.setToolTip(plain_text(whole))
        self.setAccessibleName(whole.replace("\n", "; "))
        self.setVisible(bool(said))
        self.update()

    def paintEvent(self, e) -> None:                  # noqa: N802 - Qt hook
        super().paintEvent(e)           # its background, from the style sheet
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            g = float(self.GLYPH)
            r = QRectF((self.width() - g) / 2, (self.height() - g) / 2, g, g)
            pm = self._icon(P["ok"])
            p.drawPixmap(r, pm, QRectF(pm.rect()))
            if self.badge():
                rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
                at = QPointF(r.left() + 2 if rtl else r.right() - 2, r.top() + 3)
                paint_badge(p, at, str(self.badge()), "info", self._small)
        finally:
            p.end()
