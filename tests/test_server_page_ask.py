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


def _pressed(w) -> None:
    """Open in the browser, as _server_open_page arms it (no browser started)."""
    w._home.page_keys.expect(hs.ASK_S)
    w._page_armed = time.monotonic() + hs.ASK_S


def test_only_the_first_local_browser_after_the_press_is_asked_about_at_once(window):
    """Another program or account of this computer asks from loopback too.
    Asking after the person's browser it took that one's place (one ask per
    address): the question then showed its code, or allowed nothing. The
    browser opened from here is the first to ask after the press - it keeps
    its place and its question, which says a second one asked; the second
    waits on the card like a browser on the network."""
    from dopeiptv.i18n import tr
    w, asked = window
    keys = w._home.page_keys
    stale_request, _stale = keys.ask("127.0.0.1", here=True)   # from before the press
    _pressed(w)
    mine_request, mine = keys.ask("127.0.0.1", here=True)      # the browser just opened
    assert keys.wait(stale_request) is None, "one from before the press gave way, as ever"
    other_request, other = keys.ask("127.0.0.1", here=True)    # another program, a moment later
    assert keys.wait(mine_request) == "", "not pushed out by the second"
    assert [(a.code, a.opened) for a in keys.pending()] == [(mine, True), (other, False)]
    w._server_page_asked()
    assert len(asked) == 1 and mine in asked[0][0] and other not in asked[0][0]
    assert tr("srv_allow_second") in asked[0][1], "it says a second one asked"
    assert keys.wait(mine_request), "the browser opened from here is in"
    assert keys.wait(other_request) == "", "the second still waits, unanswered"
    assert len(w.cards) == 1, "on a card, asked about on a click"
    # A third, later still: it takes the second's place, never the question.
    _third_request, third = keys.ask("127.0.0.1", here=True)
    w._server_page_asked()
    assert len(asked) == 1 and [a.code for a in keys.pending()] == [third]
    # A forwarded ask from loopback (a proxy's) is never the one opened here.
    _pressed(w)
    keys.ask("127.0.0.1", here=False)
    assert not any(a.opened for a in keys.pending())
    # Alone, the question says nothing of a second.
    keys2 = w._home.page_keys = hs.PageKeys()
    _pressed(w)
    _r, only = keys2.ask("127.0.0.1", here=True)
    w._server_page_asked()
    assert only in asked[-1][0] and tr("srv_allow_second") not in asked[-1][1]


def test_open_in_the_browser_asks_at_once_only_about_this_computer_s_browser(window):
    """The person pressed Open in the browser here: the question that pops
    up is about the browser they opened - never about a device on the
    network that was already waiting, or asks in those two minutes, whose
    code would be the first they are shown and Allow one click away."""
    w, asked = window
    keys = w._home.page_keys
    _r, theirs = keys.ask("192.168.1.66")       # a device at home, waiting already
    _pressed(w)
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


def test_local_approval_is_independent_of_settings_but_network_review_stays_attached(window, monkeypatch):
    w, _ = window
    parents = []
    monkeypatch.setattr(message_box, "confirm",
                        lambda parent, *a, **k: parents.append((parent, k["default_yes"])) or False)
    keys = w._home.page_keys
    _pressed(w)
    request, _code = keys.ask("127.0.0.1", here=True)
    w._server_page_asked()
    assert keys.wait(request) is None
    keys.ask("192.168.1.66")
    w._server_page_review()
    assert parents == [(None, False), (w, False)]


def test_a_device_s_ask_alone_never_pops_a_question(window):
    w, asked = window
    w._home.page_keys.ask("192.168.1.66")
    w._server_page_asked()
    assert asked == [] and len(w.cards) == 1
