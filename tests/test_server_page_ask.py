"""The window's question for a browser that asks to open the server's page
(ui/mw_server.py): which browser it asks about, and when."""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from dopeiptv.services import home_server as hs
from dopeiptv.ui import message_box, mw_server, notices


class Window(mw_server._ServerMixin):
    def __init__(self) -> None:
        self._home = SimpleNamespace(page_keys=hs.PageKeys())
        self.cards: list[str] = []

    def _profile_kids(self) -> bool:
        return False

    def _show_action_toast(self, text, _ms, _act, **kw):
        self.cards.append(text)


@pytest.fixture
def window(monkeypatch):
    w = Window()
    monkeypatch.setattr(notices, "hub_of", lambda _w: SimpleNamespace(dismiss_key=lambda _k: None))
    asked: list[tuple[str, str]] = []
    monkeypatch.setattr(message_box, "confirm",
                        lambda _p, title, text, **_kw: asked.append((title, text)) or True)
    return w, asked


def test_open_in_the_browser_asks_at_once_only_about_this_computer_s_browser(window):
    """The person pressed Open in the browser here: the question that pops
    up is about the browser they opened - never about a device on the
    network that was already waiting, or asks in those two minutes, whose
    code would be the first they are shown and Allow one click away."""
    w, asked = window
    keys = w._home.page_keys
    _r, theirs = keys.ask("192.168.1.66")       # a device at home, waiting already
    w._page_armed = time.monotonic() + hs.ASK_S
    w._server_page_asked()
    assert asked == [], "no question pops up for a device's ask"
    assert len(w.cards) == 1 and "192.168.1.66" in w.cards[0], "it gets the card"
    mine_request, mine = keys.ask("127.0.0.1", here=True)
    w._server_page_asked()
    assert len(asked) == 1 and mine in asked[0][0] and theirs not in asked[0][0]
    assert keys.wait(mine_request), "this computer's browser is in"
    assert [a.code for a in keys.pending()] == [theirs], "the device still waits, unanswered"
    assert len(w.cards) == 2 and "192.168.1.66" in w.cards[1]
    # Its card, clicked: asked about then - by its address.
    w._server_page_review()
    assert len(asked) == 2 and theirs in asked[1][0] and "192.168.1.66" in asked[1][1]


def test_a_device_s_ask_alone_never_pops_a_question(window):
    w, asked = window
    w._home.page_keys.ask("192.168.1.66")
    w._server_page_asked()
    assert asked == [] and len(w.cards) == 1
